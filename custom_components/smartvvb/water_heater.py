"""Water heater platform for SmartVVB.

The setpoint comes from the heater's physical potentiometer, so it is shown as
the target temperature but cannot be changed: TARGET_TEMPERATURE is
deliberately left out of supported_features.
"""
from __future__ import annotations

import logging

from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import (
    ExtraStoredData,
    RestoredExtraData,
    RestoreEntity,
)

from .api import SmartVVBApi, SmartVVBApiError
from .const import DOMAIN, MODE_API_VALUES, MODE_HA_VALUES
from .coordinator import SmartVVBCoordinator
from .entity import SmartVVBEntity

_LOGGER = logging.getLogger(__name__)

# Away is exposed through away mode, not as an operation mode.
OPERATION_MODES = [mode for mode in MODE_API_VALUES if mode != "away"]

# Key of the last real operation mode in the entity's restore-state data.
RETURN_MODE_KEY = "return_mode"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    stored = hass.data[DOMAIN][entry.entry_id]
    coordinator: SmartVVBCoordinator = stored["coordinator"]
    async_add_entities(
        SmartVVBWaterHeater(coordinator, stored["api"], serial, stored["device_names"][serial])
        for serial in coordinator.serials
    )


class SmartVVBWaterHeater(SmartVVBEntity, WaterHeaterEntity, RestoreEntity):
    _attr_name = None
    _attr_translation_key = "water_heater"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_operation_list = OPERATION_MODES
    _attr_supported_features = (
        WaterHeaterEntityFeature.OPERATION_MODE | WaterHeaterEntityFeature.AWAY_MODE
    )

    def __init__(
        self, coordinator: SmartVVBCoordinator, api: SmartVVBApi, serial: int, device_name: str
    ) -> None:
        super().__init__(coordinator, serial, device_name)
        self._api = api
        self._attr_unique_id = f"{serial}_water_heater"
        # Last operation mode actually read from the heater, persisted across
        # restarts. Switching away mode off writes exactly this mode back;
        # None means no real mode has been seen, and then nothing is written.
        self._return_mode: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (extra_data := await self.async_get_last_extra_data()) is not None:
            restored = extra_data.as_dict().get(RETURN_MODE_KEY)
            if restored in OPERATION_MODES:
                self._return_mode = restored
        # A mode read now is newer than the restored one.
        self._remember_mode()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        return RestoredExtraData({RETURN_MODE_KEY: self._return_mode})

    @property
    def _mode(self) -> str | None:
        return MODE_HA_VALUES.get(self.device_data.get("mode"))

    def _remember_mode(self) -> None:
        if (mode := self._mode) in OPERATION_MODES:
            self._return_mode = mode

    @property
    def current_temperature(self) -> float | None:
        return self.device_data.get("waterTemperatureEstimated")

    @property
    def target_temperature(self) -> float | None:
        return self.device_data.get("setpoint")

    @property
    def current_operation(self) -> str | None:
        # While away, report the real mode away will return to, or unknown.
        mode = self._mode
        return self._return_mode if mode == "away" else mode

    @property
    def is_away_mode_on(self) -> bool:
        return self._mode == "away"

    def _handle_coordinator_update(self) -> None:
        self._remember_mode()
        super()._handle_coordinator_update()

    async def _set_mode(self, mode: str) -> None:
        try:
            await self._api.set_mode(self._serial, MODE_API_VALUES[mode])
        except SmartVVBApiError as err:
            _LOGGER.error("Failed to set SmartVVB mode: %s", err)
            raise
        await self.coordinator.async_request_refresh()

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        await self._set_mode(operation_mode)

    async def async_turn_away_mode_on(self) -> None:
        await self._set_mode("away")

    async def async_turn_away_mode_off(self) -> None:
        if self._return_mode is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_return_mode",
            )
        await self._set_mode(self._return_mode)

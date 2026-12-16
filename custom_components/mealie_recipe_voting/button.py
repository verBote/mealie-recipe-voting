"""Manual run button for Mealie Recipe Voting."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the button that triggers an unscheduled planning run."""
    async_add_entities([ManualRunButton(entry)])


class ManualRunButton(ButtonEntity):
    """Run today's configured proposal workflow immediately."""

    _attr_has_entity_name = True
    _attr_translation_key = "run_now"
    _attr_icon = "mdi:calendar-sync"

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the config-entry button."""
        self._entry_id = entry.entry_id
        self._entry_title = entry.title
        self._attr_unique_id = f"{entry.entry_id}_run_now"

    @property
    def device_info(self) -> DeviceInfo:
        """Group this control under the integration's configuration entry."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._entry_title,
        )

    async def async_press(self) -> None:
        """Trigger the configured lead-time target without waiting for schedule."""
        manager = self.hass.data.get(DOMAIN, {}).get(self._entry_id)
        if manager is not None:
            await manager.async_run_now()

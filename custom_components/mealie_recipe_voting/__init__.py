"""Mealie Recipe Voting custom integration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .const import CONF_MEALIE_ENTRY_ID, DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a configured voting workflow."""
    from homeassistant.const import Platform
    from homeassistant.exceptions import ConfigEntryNotReady

    mealie_entry_id = entry.data.get(CONF_MEALIE_ENTRY_ID)
    if not mealie_entry_id or hass.config_entries.async_get_entry(mealie_entry_id) is None:
        raise ConfigEntryNotReady("The selected Mealie config entry is unavailable")

    from .manager import RecipeVotingManager

    manager = RecipeVotingManager(hass, entry)
    await manager.async_setup()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager
    try:
        await hass.config_entries.async_forward_entry_setups(entry, [Platform.BUTTON])
    except Exception:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await manager.async_unload()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a configured voting workflow."""
    from homeassistant.const import Platform

    if not await hass.config_entries.async_unload_platforms(entry, [Platform.BUTTON]):
        return False
    manager = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if manager is not None:
        await manager.async_unload()
    return True

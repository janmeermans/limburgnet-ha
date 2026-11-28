"""Limburg.net Afvalophaling integratie voor Home Assistant."""
from __future__ import annotations

import logging
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .api import LimburgNetAPI
from .const import ATTR_MFA_CODE, DOMAIN, SERVICE_SUBMIT_MFA
from .coordinator import LimburgNetCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.CALENDAR]

SERVICE_SUBMIT_MFA_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_MFA_CODE): cv.string,
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stel de integratie in vanuit een config entry."""
    api = LimburgNetAPI(
        username=entry.data[CONF_EMAIL],
        password=entry.data[CONF_PASSWORD],
    )

    coordinator = LimburgNetCoordinator(hass, api, entry)
    await coordinator.async_load_session()
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    # Reload when options (kalenderadres) change
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def async_submit_mfa(call: ServiceCall) -> None:
        code = str(call.data[ATTR_MFA_CODE]).strip()
        if not code:
            raise ValueError("MFA-code is leeg")
        # Prefer the entry that currently waits for MFA; otherwise first loaded entry.
        target: LimburgNetCoordinator | None = None
        for item in hass.data.get(DOMAIN, {}).values():
            if getattr(item, "_pending_mfa", None):
                target = item
                break
        if target is None:
            target = next(iter(hass.data.get(DOMAIN, {}).values()), None)
        if target is None:
            raise ValueError("Geen actieve Limburg.net-integratie gevonden")
        await target.async_submit_mfa_code(code)

    if not hass.services.has_service(DOMAIN, SERVICE_SUBMIT_MFA):
        hass.services.async_register(
            DOMAIN,
            SERVICE_SUBMIT_MFA,
            async_submit_mfa,
            schema=SERVICE_SUBMIT_MFA_SCHEMA,
        )

    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Verwijder de integratie."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data.get(DOMAIN):
            hass.services.async_remove(DOMAIN, SERVICE_SUBMIT_MFA)
            hass.data.pop(DOMAIN, None)
    return unload_ok

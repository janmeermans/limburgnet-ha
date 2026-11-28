"""DataUpdateCoordinator voor Limburg.net."""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import LimburgNetAPI, MfaRequiredError, haal_kalender_events
from .const import (
    CONF_HUISNUMMER,
    CONF_NIS_CODE,
    CONF_STRAAT_NUMMER,
    CONF_TOEVOEGING,
    DOMAIN,
    KALENDER_MONTHS_AHEAD,
    MFA_NOTIFICATION_ID,
    SCAN_INTERVAL_HOURS,
    SERVICE_SUBMIT_MFA,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1


def calendar_config_from_entry(entry: ConfigEntry) -> dict[str, str] | None:
    """Extract calendar address from entry data/options (options win)."""
    merged: dict[str, Any] = {**entry.data, **entry.options}
    nis = merged.get(CONF_NIS_CODE)
    straat = merged.get(CONF_STRAAT_NUMMER)
    huis = merged.get(CONF_HUISNUMMER)
    if not nis or not straat or not huis:
        return None
    return {
        "nis_code": str(nis),
        "straat_nummer": str(straat),
        "huisnummer": str(huis),
        "toevoeging": str(merged.get(CONF_TOEVOEGING) or ""),
    }


class LimburgNetCoordinator(DataUpdateCoordinator):
    """Beheert het periodiek ophalen van data van Limburg.net."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: LimburgNetAPI,
        entry: ConfigEntry,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(hours=SCAN_INTERVAL_HOURS),
        )
        self.api = api
        self.entry = entry
        self._store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.session")
        self._pending_mfa: dict[str, Any] | None = None

    async def async_load_session(self) -> None:
        """Load persisted cookies / pending MFA challenge."""
        data = await self._store.async_load() or {}
        self.api.load_cookies(data.get("cookies") or [])
        pending = data.get("pending_mfa")
        self._pending_mfa = pending if isinstance(pending, dict) else None

    async def _async_save_session(
        self,
        *,
        cookies: list[dict] | None = None,
        pending_mfa: dict[str, Any] | None = None,
        clear_pending: bool = False,
    ) -> None:
        current = await self._store.async_load() or {}
        if cookies is not None:
            current["cookies"] = cookies
        if clear_pending:
            current.pop("pending_mfa", None)
            self._pending_mfa = None
        elif pending_mfa is not None:
            current["pending_mfa"] = pending_mfa
            self._pending_mfa = pending_mfa
        await self._store.async_save(current)

    def _notify_mfa_required(self, mfa_info: str = "") -> None:
        detail = f"\n\n{mfa_info}" if mfa_info else ""
        persistent_notification.async_create(
            self.hass,
            (
                "Limburg.net vraagt een eenmalige MFA-code per e-mail voor account-data "
                "(gewichten, saldo, quota). De ophaalkalender werkt al zonder MFA.\n\n"
                f"Gebruik **Developer Tools → Actions → `{DOMAIN}.{SERVICE_SUBMIT_MFA}`** "
                f"met de 6-cijferige code uit je mailbox.{detail}"
            ),
            title="Limburg.net: MFA-code nodig",
            notification_id=MFA_NOTIFICATION_ID,
        )

    async def async_submit_mfa_code(self, code: str) -> None:
        """Complete a pending MFA challenge and refresh data."""
        pending = self._pending_mfa
        if not pending or not pending.get("token"):
            # Start a fresh password login to (re)trigger the MFA e-mail.
            try:
                await self.hass.async_add_executor_job(self.api._login)
            except MfaRequiredError as err:
                pending = {
                    "web_id": err.web_id,
                    "token": err.token,
                    "mfa_info": err.mfa_info,
                }
                await self._async_save_session(pending_mfa=pending)
            else:
                raise ValueError("Er is geen MFA-uitdaging open — login lukte zonder MFA.")

        session = await self.hass.async_add_executor_job(
            self.api.complete_mfa,
            pending.get("web_id"),
            pending.get("token"),
            code,
        )
        cookies = self.api.export_cookies()
        await self._async_save_session(cookies=cookies, clear_pending=True)
        persistent_notification.async_dismiss(self.hass, MFA_NOTIFICATION_ID)
        _LOGGER.info("Limburg.net MFA voltooid — sessie opgeslagen (%s cookies)", len(cookies))
        # Drop unused local; refresh pulls account data with the new session.
        _ = session
        await self.async_request_refresh()

    async def _async_update_data(self) -> dict:
        """Haal alle data op — wordt automatisch aangeroepen door HA."""
        cal = calendar_config_from_entry(self.entry)
        try:
            data = await self.hass.async_add_executor_job(
                self.api.haal_alle_data_op, cal
            )
        except MfaRequiredError as err:
            await self._async_save_session(
                pending_mfa={
                    "web_id": err.web_id,
                    "token": err.token,
                    "mfa_info": err.mfa_info,
                }
            )
            self._notify_mfa_required(err.mfa_info)
            # Keep calendar available while waiting for the MFA code.
            if err.calendar or cal:
                kalender = err.calendar
                if kalender is None and cal:
                    try:
                        kalender = await self.hass.async_add_executor_job(
                            haal_kalender_events,
                            str(cal["nis_code"]),
                            str(cal["straat_nummer"]),
                            str(cal["huisnummer"]),
                            str(cal.get("toevoeging") or ""),
                            KALENDER_MONTHS_AHEAD,
                        )
                    except Exception as cal_err:
                        raise UpdateFailed(
                            f"MFA vereist en kalender mislukt: {cal_err}"
                        ) from cal_err
                return {
                    "ledigingen": {},
                    "quota": [],
                    "rekenstaat": {},
                    "parkbezoeken": {},
                    "slimme_sorteerpunten": {},
                    "ophaling_overzicht": None,
                    "kalender": kalender,
                    "mfa_required": True,
                }
            raise UpdateFailed(str(err)) from err
        except ValueError as err:
            raise UpdateFailed(f"Fout bij ophalen data: {err}") from err
        except Exception as err:
            raise UpdateFailed(f"Onverwachte fout: {err}") from err

        cookies = self.api.export_cookies()
        if cookies:
            await self._async_save_session(cookies=cookies, clear_pending=True)
            persistent_notification.async_dismiss(self.hass, MFA_NOTIFICATION_ID)
        return data

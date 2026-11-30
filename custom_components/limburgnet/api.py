"""Limburg.net API client."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests

from .const import (
    API_V2,
    BASE_URL,
    HUIDIG_SALDO_URL,
    KALENDER_FRACTIE_SLUGS,
    KALENDER_MONTHS_AHEAD,
    KOHIER_ARTIKEL_URL,
    LEDIGINGEN_URL_TEMPLATE,
    LOGIN_MFA_VALIDATE,
    LOGIN_PAGE,
    LOGIN_SWITCH_WEBID,
    LOGIN_VALIDATE,
    OPHALING_OVERZICHT_URL,
    OPENSTAAND_URL,
    PARKBEZOEK_HISTORIEK_URL,
    PUBLIC_API,
    RECYCLEPARK_QUOTA_URL,
    SALDO_BEWEGINGEN_JAAR_URL,
    SALDO_BEWEGINGEN_URL,
    SALDO_TIMELINE_URL,
    SESSION_PROBE_URL,
    SLIMME_SORTEERPUNTEN_ACTIES_URL,
    SLIMME_SORTEERPUNTEN_HISTORIEK_URL,
    SLIMME_SORTEERPUNTEN_USER_URL,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)


class MfaRequiredError(ValueError):
    """Password ok, but Limburg.net wants the e-mail MFA code."""

    def __init__(
        self,
        web_id,
        token: str,
        mfa_info: str = "",
        calendar: dict | None = None,
    ) -> None:
        self.web_id = web_id
        self.token = token
        self.mfa_info = mfa_info or ""
        self.calendar = calendar
        super().__init__(
            "Limburg.net vraagt een MFA-code per e-mail. "
            "Roep de service limburgnet.submit_mfa_code aan met de code."
        )


def _api_headers(referer: str) -> dict:
    """Browser-like headers for api/v2 (auth is cookie-based)."""
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "nl-NL,nl;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": referer,
        "Origin": BASE_URL,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
    }


def _to_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _pick(item: dict, *keys, default=None):
    for key in keys:
        if key in item and item[key] is not None:
            return item[key]
    return default


class LimburgNetAPI:
    """Client voor de Limburg.net API."""

    def __init__(self, username: str, password: str) -> None:
        self._username = username
        self._password = password
        self._cookie_jar: list[dict] = []
        self._last_session: requests.Session | None = None

    def load_cookies(self, cookies: list[dict] | None) -> None:
        """Restore previously persisted session cookies."""
        self._cookie_jar = list(cookies or [])

    def export_cookies(self) -> list[dict]:
        """Export cookies from the last authenticated session."""
        if self._last_session is None:
            return list(self._cookie_jar)
        exported: list[dict] = []
        for cookie in self._last_session.cookies:
            exported.append(
                {
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain,
                    "path": cookie.path,
                    "secure": bool(cookie.secure),
                    "rest": {"HttpOnly": bool(cookie.has_nonstandard_attr("HttpOnly"))},
                }
            )
        self._cookie_jar = exported
        return exported

    def haal_alle_data_op(self, calendar_config: dict | None = None) -> dict:
        """Login en haal alle gekende account-data op.

        Optioneel ook de publieke ophalingkalender ophalen wanneer
        `calendar_config` nis_code/straat_nummer/huisnummer bevat.

        De publieke kalender wordt ook opgehaald wanneer login faalt, zodat
        ophaalplanning blijft werken zonder account-API.
        """
        resultaat: dict = {
            "ledigingen": {},
            "quota": [],
            "rekenstaat": {},
            "parkbezoeken": {},
            "slimme_sorteerpunten": {},
            "ophaling_overzicht": None,
            "kalender": None,
        }

        if calendar_config:
            try:
                resultaat["kalender"] = haal_kalender_events(
                    nis_code=str(calendar_config["nis_code"]),
                    straat_nummer=str(calendar_config["straat_nummer"]),
                    huisnummer=str(calendar_config["huisnummer"]),
                    toevoeging=str(calendar_config.get("toevoeging") or ""),
                    months_ahead=KALENDER_MONTHS_AHEAD,
                )
                _LOGGER.debug(
                    "✅ kalender: %d events, %d fracties",
                    len((resultaat["kalender"] or {}).get("events") or []),
                    len((resultaat["kalender"] or {}).get("next_by_fractie") or {}),
                )
            except Exception as err:
                _LOGGER.warning("Kalender niet beschikbaar: %s", err)
                resultaat["kalender"] = None

        try:
            session = self._login()
        except MfaRequiredError as err:
            # Attach already-fetched calendar so the coordinator can keep planning online.
            err.calendar = resultaat.get("kalender")
            raise
        except ValueError:
            # Propagate auth errors when there is also no calendar data.
            if not resultaat.get("kalender"):
                raise
            _LOGGER.error(
                "Account-login mislukt; publieke kalender is wel beschikbaar",
                exc_info=True,
            )
            return resultaat

        from .const import FRACTIES

        for fractie in FRACTIES:
            try:
                data = self._haal_ledigingen_op(session, fractie)
                leging = self._parse_laatste_leging(data, fractie)
                resultaat["ledigingen"][fractie] = leging
                _LOGGER.debug(
                    "✅ leging %s: %s kg op %s (%d in historie)",
                    fractie,
                    leging["gewicht_kg"],
                    leging["datum"],
                    len(leging.get("historie") or []),
                )
            except Exception as err:
                _LOGGER.error("Fout bij ophalen leging %s: %s", fractie, err)
                resultaat["ledigingen"][fractie] = None

        try:
            resultaat["quota"] = self._haal_quota_op(session)
            _LOGGER.debug("✅ %d containerpark fracties opgehaald", len(resultaat["quota"]))
        except Exception as err:
            _LOGGER.error("Fout bij ophalen containerpark quota: %s", err)

        resultaat["rekenstaat"] = self._haal_rekenstaat_blok(session)
        resultaat["parkbezoeken"] = self._haal_parkbezoeken(session)
        resultaat["slimme_sorteerpunten"] = self._haal_slimme_sorteerpunten(session)

        try:
            resultaat["ophaling_overzicht"] = self._haal_ophaling_overzicht(session)
        except Exception as err:
            _LOGGER.warning("Ophaling-overzicht niet beschikbaar: %s", err)
            resultaat["ophaling_overzicht"] = None

        return resultaat

    def _haal_rekenstaat_blok(self, session: requests.Session) -> dict:
        blok: dict = {
            "openstaand": None,
            "huidig_saldo": None,
            "bewegingen": [],
            "timeline": [],
            "bewegingen_per_jaar": None,
            "directe_inning": None,
            "kohier": [],
            "aanslagbiljetten": None,
        }
        try:
            blok["openstaand"] = self._parse_openstaand(
                self._get_json(session, OPENSTAAND_URL, f"{BASE_URL}/mijn-limburg/betalingen")
            )
        except Exception as err:
            _LOGGER.warning("totaal-openstaand mislukt: %s", err)

        try:
            blok["huidig_saldo"] = self._parse_huidig_saldo(
                self._get_json(session, HUIDIG_SALDO_URL, f"{BASE_URL}/mijn-limburg/betalingen")
            )
        except Exception as err:
            _LOGGER.warning("huidig-saldo mislukt: %s", err)

        try:
            blok["bewegingen"] = self._parse_bewegingen(
                self._get_json(session, SALDO_BEWEGINGEN_URL, f"{BASE_URL}/mijn-limburg/betalingen")
            )
        except Exception as err:
            _LOGGER.warning("bewegingen mislukt: %s", err)

        try:
            blok["timeline"] = self._parse_bewegingen(
                self._get_json(session, SALDO_TIMELINE_URL, f"{BASE_URL}/mijn-limburg/betalingen")
            )
        except Exception as err:
            _LOGGER.warning("bewegingen-timeline mislukt: %s", err)

        try:
            blok["kohier"] = self._parse_kohier(
                self._get_json(session, KOHIER_ARTIKEL_URL, f"{BASE_URL}/mijn-limburg/afvalbelasting")
            )
        except Exception as err:
            _LOGGER.warning("kohier-artikel mislukt: %s", err)

        # Aanslagbiljetten + saldo-directe-inning hangen aan een kohier-artikel id
        kohier_id = None
        for item in blok.get("kohier") or []:
            if item.get("id") is not None:
                kohier_id = item["id"]
                break

        if kohier_id is not None:
            try:
                list_data = self._get_json(
                    session,
                    f"{API_V2}/afvalbelasting/kohier-artikel/{kohier_id}/aanslagbiljetten",
                    f"{BASE_URL}/mijn-limburg/afvalbelasting",
                )
                blok["aanslagbiljetten"] = self._parse_aanslagbiljetten(list_data)
                blok["aanslagbiljetten"]["kohier_id"] = kohier_id
                detail_id = (blok["aanslagbiljetten"] or {}).get("eerste_id")
                if detail_id is not None:
                    try:
                        detail = self._get_json(
                            session,
                            f"{API_V2}/afvalbelasting/aanslagbiljet/{detail_id}",
                            f"{BASE_URL}/mijn-limburg/afvalbelasting",
                        )
                        blok["aanslagbiljetten"]["detail"] = self._parse_aanslag_detail(detail)
                    except Exception as err:
                        _LOGGER.warning("aanslagbiljet detail %s mislukt: %s", detail_id, err)
            except Exception as err:
                _LOGGER.warning("aanslagbiljetten mislukt: %s", err)

            try:
                blok["directe_inning"] = self._parse_directe_inning(
                    self._get_json(
                        session,
                        f"{API_V2}/afvalbelasting/kohier-artikel/{kohier_id}/saldo-directe-inning",
                        f"{BASE_URL}/mijn-limburg/afvalbelasting",
                    )
                )
            except Exception as err:
                _LOGGER.warning("saldo-directe-inning mislukt: %s", err)
        else:
            _LOGGER.debug("Geen kohier-artikel id — skip aanslagbiljetten/directe inning")

        try:
            jaar_data = self._get_json(
                session, SALDO_BEWEGINGEN_JAAR_URL, f"{BASE_URL}/mijn-limburg/betalingen"
            )
            if isinstance(jaar_data, list):
                blok["bewegingen_per_jaar"] = jaar_data[:20]
            elif isinstance(jaar_data, dict):
                blok["bewegingen_per_jaar"] = jaar_data
        except Exception as err:
            _LOGGER.warning("bewegingen-per-jaar mislukt: %s", err)

        return blok

    def _haal_parkbezoeken(self, session: requests.Session) -> dict:
        try:
            data = self._get_json(session, PARKBEZOEK_HISTORIEK_URL, f"{BASE_URL}/mijn-limburg/historiek-parkbezoeken")
            return self._parse_parkbezoeken(data)
        except Exception as err:
            _LOGGER.warning("parkbezoek-historiek mislukt: %s", err)
            return {"recente": [], "laatste": None, "kosten_dit_jaar": 0.0}

    def _haal_slimme_sorteerpunten(self, session: requests.Session) -> dict:
        out: dict = {"saldo": None, "historiek": [], "acties": [], "raw_user": None}
        try:
            user = self._get_json(
                session, SLIMME_SORTEERPUNTEN_USER_URL, f"{BASE_URL}/mijn-limburg/slimmesorteerpunten/saldo-en-transacties"
            )
            out["raw_user"] = user if isinstance(user, dict) else None
            out["saldo"] = self._parse_punten_saldo(user)
        except Exception as err:
            _LOGGER.warning("slimme-sorteerpunten user-extension mislukt: %s", err)

        try:
            year = datetime.now().year
            params = urlencode({"dateFrom": f"{year}-01-01", "dateTo": f"{year}-12-31"})
            hist = self._get_json(
                session,
                f"{SLIMME_SORTEERPUNTEN_HISTORIEK_URL}?{params}",
                f"{BASE_URL}/mijn-limburg/slimmesorteerpunten/saldo-en-transacties",
            )
            out["historiek"] = hist if isinstance(hist, list) else (hist.get("historiek") if isinstance(hist, dict) else []) or []
        except Exception as err:
            _LOGGER.warning("slimme-sorteerpunten historiek mislukt: %s", err)

        try:
            acties = self._get_json(
                session, SLIMME_SORTEERPUNTEN_ACTIES_URL, f"{BASE_URL}/mijn-limburg/slimmesorteerpunten/mijn-acties"
            )
            out["acties"] = acties if isinstance(acties, list) else (acties.get("acties") if isinstance(acties, dict) else []) or []
        except Exception as err:
            _LOGGER.warning("slimme-sorteerpunten acties mislukt: %s", err)

        return out

    def _haal_ophaling_overzicht(self, session: requests.Session):
        data = self._get_json(session, OPHALING_OVERZICHT_URL, f"{BASE_URL}/mijn-limburg/ophaling-aan-huis-overview")
        if isinstance(data, list):
            return data[:20]
        if isinstance(data, dict):
            for key in ("list", "items", "overzicht", "data"):
                if isinstance(data.get(key), list):
                    return data[key][:20]
            return data
        return None

    def _get_json(self, session: requests.Session, url: str, referer: str):
        resp = session.get(
            url,
            headers=_api_headers(referer),
            timeout=20,
            allow_redirects=True,
        )
        if resp.status_code in (401, 403):
            raise ValueError("Sessie verlopen of geen toegang — opnieuw inloggen")
        if resp.status_code == 404:
            raise ValueError(f"Endpoint niet gevonden: {url}")
        resp.raise_for_status()
        try:
            data = resp.json()
        except json.JSONDecodeError as err:
            raise ValueError(f"Ongeldig JSON van {url}") from err
        # Unauthenticated api/v2 calls often return HTTP 200 with this gateway payload.
        if isinstance(data, dict) and data.get("error") == "Forwarding failed":
            raise ValueError("Niet ingelogd of sessie verlopen (Forwarding failed)")
        return data

    def _new_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "nl-NL,nl;q=0.9,en-US;q=0.8,en;q=0.7",
                "Accept-Encoding": "gzip, deflate, br, zstd",
            }
        )
        return session

    def _apply_cookie_jar(self, session: requests.Session, cookies: list[dict]) -> None:
        for item in cookies:
            if not isinstance(item, dict) or not item.get("name") or item.get("value") is None:
                continue
            session.cookies.set(
                item["name"],
                item["value"],
                domain=item.get("domain") or "limburg.net",
                path=item.get("path") or "/",
                secure=bool(item.get("secure", True)),
            )

    def _auth_form_headers(self) -> dict:
        return {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": BASE_URL,
            "Referer": LOGIN_PAGE,
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        }

    def _session_is_valid(self, session: requests.Session) -> bool:
        try:
            self._get_json(
                session,
                SESSION_PROBE_URL,
                f"{BASE_URL}/mijn-limburg",
            )
            return True
        except Exception as err:
            _LOGGER.debug("Opgeslagen sessie ongeldig: %s", err)
            return False

    def _finalize_session(
        self, session: requests.Session, web_id=None, session_token: str | None = None
    ) -> requests.Session:
        if web_id is not None and session_token:
            try:
                switch = session.post(
                    LOGIN_SWITCH_WEBID,
                    data={"webId": web_id, "token": session_token},
                    headers=self._auth_form_headers(),
                    timeout=20,
                )
                if switch.status_code >= 400:
                    _LOGGER.debug(
                        "switch-webid HTTP %s — ga door op huidige sessie",
                        switch.status_code,
                    )
            except requests.RequestException as err:
                _LOGGER.debug("switch-webid overgeslagen: %s", err)

        if not session.cookies:
            _LOGGER.warning(
                "Login leek te lukken maar er zijn geen sessiecookies; "
                "api/v2-calls kunnen falen"
            )
        self._last_session = session
        self.export_cookies()
        return session

    def complete_mfa(self, web_id, token: str, mfa_code: str) -> requests.Session:
        """Finish login with the e-mail MFA code and return an authenticated session."""
        session = self._new_session()
        session.get(LOGIN_PAGE, allow_redirects=True, timeout=20)
        resp = session.post(
            LOGIN_MFA_VALIDATE,
            data={
                "webId": web_id,
                "email": self._username,
                "token": token,
                "mfaCode": str(mfa_code).strip(),
            },
            headers=self._auth_form_headers(),
            timeout=20,
        )
        if resp.status_code != 200:
            raise ValueError(f"MFA mislukt (HTTP {resp.status_code})")
        try:
            data = resp.json()
        except json.JSONDecodeError as err:
            raise ValueError("Onverwacht MFA-antwoord van server") from err
        if not isinstance(data, dict):
            raise ValueError("Onverwacht MFA-antwoord van server")
        if data.get("error"):
            raise ValueError(f"MFA mislukt: {data['error']}")
        return self._finalize_session(
            session,
            web_id=data.get("webId", web_id),
            session_token=data.get("token") or token,
        )

    def _login(self) -> requests.Session:
        """Log in via cookie reuse or /api/v2/account/wachtwoord-validate.

        Password login may raise ``MfaRequiredError`` (and Limburg.net e-mails a
        code). Callers must not retry password login on every poll — that floods
        the mailbox. Prefer persisted cookies; only password-login when starting
        a new MFA challenge (first expiry / explicit submit_mfa_code).
        """
        if self._cookie_jar:
            session = self._new_session()
            self._apply_cookie_jar(session, self._cookie_jar)
            if self._session_is_valid(session):
                _LOGGER.debug("Hergebruik opgeslagen Limburg.net-sessie")
                self._last_session = session
                return session
            _LOGGER.info("Opgeslagen Limburg.net-sessie verlopen — opnieuw inloggen")
            self._cookie_jar = []

        session = self._new_session()
        # Warm up cookies like the browser does.
        session.get(LOGIN_PAGE, allow_redirects=True, timeout=20)

        _LOGGER.info("Limburg.net password-login (kan MFA-mail triggeren)")
        resp = session.post(
            LOGIN_VALIDATE,
            data={
                "email": self._username,
                "password": self._password,
            },
            headers=self._auth_form_headers(),
            timeout=20,
        )
        if resp.status_code != 200:
            raise ValueError(
                f"Login mislukt (HTTP {resp.status_code}): controleer je e-mail en wachtwoord"
            )
        try:
            data = resp.json()
        except json.JSONDecodeError as err:
            raise ValueError("Onverwacht antwoord van server") from err

        if not isinstance(data, dict):
            raise ValueError("Onverwacht antwoord van server")

        if data.get("error"):
            raise ValueError(f"Login mislukt: {data['error']}")

        if data.get("mfaRequired"):
            raise MfaRequiredError(
                web_id=data.get("webId"),
                token=str(data.get("token") or ""),
                mfa_info=str(data.get("mfaInfo") or ""),
            )

        return self._finalize_session(
            session,
            web_id=data.get("webId"),
            session_token=data.get("token"),
        )

    def _haal_ledigingen_op(self, session: requests.Session, fractie: str) -> list:
        url = LEDIGINGEN_URL_TEMPLATE.format(fractie=fractie)
        data = self._get_json(session, url, f"{BASE_URL}/mijn-limburg/huis-aan-huis-ophalingen")
        return data

    def _extract_ledigingen_lijst(self, data: list | dict, fractie: str) -> list:
        if isinstance(data, list):
            if not data:
                raise ValueError(f"Geen data voor {fractie}")
            ledigingen_obj = data[0].get("ledigingen", {})
            ledigingen = ledigingen_obj.get("ledigingen") or []
            if not ledigingen and isinstance(ledigingen_obj, dict):
                for v in ledigingen_obj.values():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        ledigingen = v
                        break
        else:
            ledigingen = data.get("ledigingen") or []
        if not ledigingen:
            raise ValueError(f"Geen ledigingen voor {fractie}")
        return ledigingen

    def _parse_leging_item(self, item: dict, fractie: str) -> dict:
        datum_raw = item.get("datum") or ""
        try:
            dt = datetime.fromisoformat(datum_raw.replace("Z", "+00:00"))
            datum_str = dt.strftime("%d/%m/%Y %H:%M")
            datum_iso = dt.isoformat()
        except (ValueError, AttributeError):
            datum_str = datum_raw
            datum_iso = datum_raw
        gewicht_kg = _to_float(item.get("opgehaaldeKgs") or item.get("opgehaaldGewicht")) or 0.0
        bedrag_raw = item.get("bedrag")
        if bedrag_raw is None:
            bedrag_raw = item.get("totaalBedrag") or 0
        bedrag = _to_float(bedrag_raw) or 0.0
        prijs_per_kg = _to_float(item.get("prijsPerKgs") or item.get("prijsPerKg")) or 0.0
        return {
            "gewicht_kg": gewicht_kg,
            "datum": datum_str,
            "datum_iso": datum_iso,
            "betaald_bedrag": bedrag,
            "prijs_per_kg": prijs_per_kg,
            "fractie": fractie,
        }

    def _parse_laatste_leging(self, data: list | dict, fractie: str) -> dict:
        ruwe = self._extract_ledigingen_lijst(data, fractie)

        def datum_key(item: dict) -> datetime:
            raw = item.get("datum") or ""
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                return datetime.min.replace(tzinfo=timezone.utc)

        gesorteerd = sorted(ruwe, key=datum_key, reverse=True)
        historie = [self._parse_leging_item(item, fractie) for item in gesorteerd]
        laatste = dict(historie[0])
        laatste["historie"] = historie
        return laatste

    def _haal_quota_op(self, session: requests.Session) -> list[dict]:
        data = self._get_json(session, RECYCLEPARK_QUOTA_URL, f"{BASE_URL}/mijn-limburg/quota")
        resultaat = []
        for item in (data if isinstance(data, list) else []):
            try:
                resterend = float(item.get("resterendAantal") or 0)
                totaal = float(item.get("aantal") or 0)
                resultaat.append({
                    "fractie": item.get("fractie", ""),
                    "quotum_nummer": item.get("quotumNummer", ""),
                    "resterend_aantal": resterend,
                    "totaal_aantal": totaal,
                    "eenheid": item.get("eenheid", "Kg"),
                    "tarief_bedrag": float(item.get("tariefBedrag") or 0),
                })
            except (TypeError, ValueError) as err:
                _LOGGER.warning("Kon quota item niet parsen: %s — %s", item, err)
        return resultaat

    def _parse_openstaand(self, data) -> dict:
        if not isinstance(data, dict):
            data = {}
        rekening = _pick(data, "rekeningNummer", "rekeningnummer", "iban")
        if isinstance(rekening, str):
            rekening = rekening.strip() or None
        return {
            "totaal_bedrag": _to_float(_pick(data, "totaalBedrag", "totaal", "bedrag", "amount", "saldoRekenstaat")),
            "datum_laatste_update": _pick(data, "datumLaatsteUpdate", "laatsteUpdate", "updatedAt"),
            "rekening_nummer": rekening,
        }


    def _parse_huidig_saldo(self, data) -> dict:
        if isinstance(data, list):
            root = {"saldoLijst": data}
            saldo_lijst = data
        elif isinstance(data, dict):
            root = data
            saldo_lijst = data.get("saldoLijst") or data.get("saldi") or []
        else:
            root, saldo_lijst = {}, []

        if not isinstance(saldo_lijst, list):
            saldo_lijst = []

        gekozen = None
        for item in saldo_lijst:
            if isinstance(item, dict) and item.get("eerstGetoond"):
                gekozen = item
                break
        if gekozen is None:
            for item in saldo_lijst:
                if isinstance(item, dict):
                    gekozen = item
                    break

        saldo = None
        rekening = None
        datum = None
        if gekozen:
            saldo = _to_float(_pick(gekozen, "saldoRekenstaat", "saldo", "bedrag", "amount", "value"))
            rekening = _pick(gekozen, "rekeningNummer", "rekeningnummer")
            datum = _pick(gekozen, "datumLaatsteUpdate", "datum")
        if saldo is None:
            saldo = _to_float(_pick(root, "saldo", "huidigSaldo", "bedrag", "amount", "saldoRekenstaat"))
        if isinstance(rekening, str):
            rekening = rekening.strip() or None

        compact_lijst = []
        for item in saldo_lijst:
            if not isinstance(item, dict):
                continue
            rn = item.get("rekeningNummer")
            if isinstance(rn, str):
                rn = rn.strip()
            compact_lijst.append({
                "saldo_rekenstaat": _to_float(_pick(item, "saldoRekenstaat", "saldo")),
                "rekening_nummer": rn,
                "eerst_getoond": bool(item.get("eerstGetoond")),
                "datum_laatste_update": _pick(item, "datumLaatsteUpdate", "datum"),
            })

        return {
            "saldo": saldo,
            "rekening_nummer": rekening,
            "datum_laatste_update": datum or _pick(root, "datumLaatsteUpdate"),
            "saldo_lijst": compact_lijst,
            "minimum_saldo": {
                "rest": _to_float(root.get("minimumSaldoRestLediging")),
                "gft": _to_float(root.get("minimumSaldoGftLediging")),
                "park": _to_float(root.get("minimumSaldoVoorParkbezoek")),
            },
        }


    def _parse_bewegingen(self, data) -> list:
        """Flatten saldo/bewegingen(+timeline) grouped by rekenstaat.

        Timeline items: {datum, omschrijving, bedrag}
        Bewegingen items: {beweging: {datum, bedrag, ...}, details: [{omschrijving, ...}]}
        """
        groups: list = []
        if isinstance(data, list):
            groups = data
        elif isinstance(data, dict):
            if any(k in data for k in ("timeline", "historiek", "bewegingen")):
                groups = [data]
            else:
                groups = data.get("results") or data.get("items") or data.get("data") or []

        result = []
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            rekenstaat = group.get("rekenstaat") if isinstance(group.get("rekenstaat"), dict) else {}
            code = rekenstaat.get("rekenstaatCode") or group.get("rekenstaatCode")
            items = (
                group.get("timeline")
                or group.get("historiek")
                or group.get("bewegingen")
                or group.get("items")
                or []
            )
            if not items and (_pick(group, "datum", "omschrijving", "bedrag", "beweging") is not None):
                items = [group]
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                # /saldo/bewegingen nested shape
                if isinstance(item.get("beweging"), dict):
                    b = item["beweging"]
                    details = item.get("details") if isinstance(item.get("details"), list) else []
                    omschrijving = None
                    for d in details:
                        if isinstance(d, dict) and d.get("omschrijving"):
                            omschrijving = d.get("omschrijving")
                            break
                    result.append({
                        "datum": _pick(b, "datum", "date"),
                        "bedrag": _to_float(_pick(b, "bedrag", "amount", "mutatieSaldo")),
                        "omschrijving": omschrijving or _pick(b, "omschrijving", "activiteit", "type"),
                        "oud_saldo": _to_float(_pick(b, "oudSaldo")),
                        "nieuw_saldo": _to_float(_pick(b, "nieuwSaldo")),
                        "rekenstaat_code": code,
                        "details_count": len(details),
                    })
                else:
                    result.append({
                        "datum": _pick(item, "datum", "date", "datumIso", "datum_iso"),
                        "bedrag": _to_float(_pick(item, "bedrag", "amount", "totaalBedrag", "mutatieSaldo")),
                        "omschrijving": _pick(item, "omschrijving", "beschrijving", "description", "titel", "type"),
                        "rekenstaat_code": code,
                    })
                if len(result) >= 25:
                    return result
        return result


    def _parse_directe_inning(self, data) -> dict:
        if not isinstance(data, dict):
            data = {}
        rekening = _pick(data, "rekeningNummer", "rekeningnummer", "iban", "accountNumber")
        if isinstance(rekening, str):
            rekening = rekening.strip() or None
        return {
            "saldo": _to_float(_pick(
                data,
                "saldoOpDezeRekenstaat",
                "saldo",
                "bedrag",
                "balance",
                "amount",
                "huidigSaldo",
                "saldoRekenstaat",
            )),
            "rekening_nummer": rekening,
            "datum_laatste_update": _pick(data, "datumLaatsteUpdate", "laatsteUpdate"),
            "rekenstaat": _pick(data, "rekenstaat", "rekenstaatNummer", "nummer", "rekenstaatCode"),
        }


    def _parse_kohier(self, data) -> list:
        items = data if isinstance(data, list) else (data.get("items") if isinstance(data, dict) else []) or []
        result = []
        for item in items:
            if not isinstance(item, dict):
                continue
            result.append({
                "id": _pick(item, "id"),
                "year": _pick(item, "year", "jaar", "anslagJaar"),
                "municipality": _pick(item, "municipality", "gemeente", "gemeenteNaam"),
                "article": _pick(item, "article", "artikel", "artikelNummer"),
                "amount": _to_float(_pick(item, "amount", "bedrag", "totaalBedrag")),
                "address": _pick(item, "address", "adres"),
                "status": _pick(item, "status"),
            })
        return result

    def _parse_aanslagbiljetten(self, data) -> dict:
        if isinstance(data, list):
            biljetten = data
            root = {}
        elif isinstance(data, dict):
            root = data
            biljetten = data.get("aanslagbiljetten") or data.get("items") or data.get("list") or []
        else:
            root, biljetten = {}, []
        compact = []
        eerste_id = None
        for item in biljetten if isinstance(biljetten, list) else []:
            if not isinstance(item, dict):
                continue
            item_id = _pick(item, "id", "aanslagbiljetId")
            if eerste_id is None and item_id is not None:
                eerste_id = item_id
            compact.append({
                "id": item_id,
                "year": _pick(item, "year", "jaar"),
                "amount": _to_float(_pick(item, "amount", "bedrag", "totaalBedrag")),
                "status": _pick(item, "status"),
                "reference": _pick(item, "paymentReference", "betalingsreferentie", "referentie"),
            })
            if len(compact) >= 10:
                break
        return {
            "betaald": _pick(root, "betaald", "paid"),
            "onvolledig": _pick(root, "onvolledig", "incomplete"),
            "overgedragen": _pick(root, "overgedragen"),
            "aantal": len(biljetten) if isinstance(biljetten, list) else len(compact),
            "recente": compact,
            "eerste_id": eerste_id,
            "detail": None,
        }

    def _parse_aanslag_detail(self, data) -> dict:
        if not isinstance(data, dict):
            return {}
        return {
            "id": _pick(data, "id"),
            "payment_reference": _pick(data, "paymentReference", "betalingsreferentie", "referentie"),
            "addresses": _pick(data, "addresses", "adressen"),
            "calculation_list": _pick(data, "calculationList", "berekening", "calculations"),
            "household_list": _pick(data, "householdList", "huishoudens", "households"),
            "amount": _to_float(_pick(data, "amount", "bedrag", "totaalBedrag")),
        }

    def _parse_parkbezoeken(self, data) -> dict:
        """Parse /parkbezoek-historiek.

        API returns a list of per-rekening groups:
          [{ rekening: {rekeningNummer}, historiekRecords: [row|group...] }, ...]
        """
        groups: list = []
        if isinstance(data, list):
            groups = data
        elif isinstance(data, dict):
            groups = [data]
        else:
            groups = []

        rekening_nummer = None
        flat: list[dict] = []

        for group in groups:
            if not isinstance(group, dict):
                continue
            rekening = group.get("rekening") if isinstance(group.get("rekening"), dict) else {}
            rn = rekening.get("rekeningNummer") or group.get("rekeningNummer")
            if isinstance(rn, str) and rn.strip():
                if rekening_nummer is None:
                    rekening_nummer = rn.strip()

            records = (
                group.get("historiekRecords")
                or group.get("historiek")
                or group.get("records")
                or group.get("items")
            )
            # If this dict itself looks like a visit row, keep it
            if records is None and any(
                k in group for k in ("datumParkbezoek", "activiteit", "hoeveelheid", "opgehaaldeKgs")
            ):
                records = [group]
            if records is None:
                continue
            if not isinstance(records, list):
                continue

            for entry in records:
                if isinstance(entry, list):
                    for row in entry:
                        if isinstance(row, dict):
                            flat.append(row)
                elif isinstance(entry, dict):
                    # nested historiekRecords inside type groups
                    nested = entry.get("historiekRecords")
                    if isinstance(nested, list) and not any(
                        k in entry for k in ("datumParkbezoek", "activiteit", "hoeveelheid")
                    ):
                        for row in nested:
                            if isinstance(row, dict):
                                flat.append(row)
                    else:
                        flat.append(entry)

        recente = []
        for item in flat:
            gewicht = _to_float(_pick(item, "opgehaaldeKgs", "gewicht", "gewichtKg", "hoeveelheid"))
            recente.append({
                "datum": _pick(item, "datumParkbezoek", "datum", "date", "datumIso"),
                "activiteit": _pick(item, "activiteit", "activity", "event", "rule", "fractie", "omschrijving"),
                "gewicht_kg": gewicht,
                "bedrag": _to_float(_pick(item, "bedrag", "amount", "totaalBedrag")),
                "kaart": _pick(item, "kaart"),
                "eenheid": _pick(item, "eenheid"),
                "event": _pick(item, "eventNummer", "event", "eventType"),
                "raw_keys": sorted(item.keys())[:20],
            })

        def sort_key(item: dict):
            raw = item.get("datum") or ""
            try:
                from datetime import datetime
                return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except Exception:
                return str(raw)

        recente_sorted = sorted(recente, key=sort_key, reverse=True)

        from datetime import datetime
        jaar = datetime.now().year
        kosten = 0.0
        for item in recente_sorted:
            raw = item.get("datum") or ""
            try:
                y = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).year
            except Exception:
                try:
                    y = int(str(raw)[:4])
                except Exception:
                    y = None
            if y == jaar and item.get("bedrag") is not None:
                kosten += float(item["bedrag"])

        # Prefer a "header" row with datum for native_value
        laatste = None
        for item in recente_sorted:
            if item.get("datum") or item.get("gewicht_kg") is not None or item.get("bedrag") is not None:
                laatste = item
                break
        if laatste is None and recente_sorted:
            laatste = recente_sorted[0]

        return {
            "recente": recente_sorted[:12],
            "laatste": laatste,
            "kosten_dit_jaar": round(kosten, 2),
            "aantal": len(recente_sorted),
            "rekening_nummer": rekening_nummer,
            "groepen": len(groups),
        }


    def _parse_punten_saldo(self, data) -> float | None:
        if isinstance(data, (int, float)):
            return float(data)
        if not isinstance(data, dict):
            return None
        user = data.get("user") if isinstance(data.get("user"), dict) else data
        return _to_float(_pick(user, "saldo", "punten", "puntensaldo", "points", "balance"))



# ---------------------------------------------------------------------------
# Publieke ophalingkalender (geen JWT)
# ---------------------------------------------------------------------------

def _public_headers() -> dict:
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
        "Referer": f"{BASE_URL}/afval-kalender",
        "Origin": BASE_URL,
    }


def _public_get(url: str, params: dict | None = None) -> object:
    resp = requests.get(url, params=params or {}, headers=_public_headers(), timeout=30)
    resp.raise_for_status()
    return resp.json()


def search_gemeenten(query: str) -> list[dict]:
    """Zoek gemeenten op naam. Retourneert [{nisCode, naam}, ...]."""
    data = _public_get(
        f"{PUBLIC_API}/afval-kalender/gemeenten/search",
        {"query": query},
    )
    if not isinstance(data, list):
        return []
    return [
        {"nisCode": str(item.get("nisCode", "")), "naam": item.get("naam") or ""}
        for item in data
        if item.get("nisCode")
    ]


def search_straten(nis_code: str, query: str) -> list[dict]:
    """Zoek straten binnen een gemeente. Retourneert [{nummer, naam}, ...]."""
    data = _public_get(
        f"{PUBLIC_API}/afval-kalender/gemeente/{nis_code}/straten/search",
        {"query": query},
    )
    if not isinstance(data, list):
        return []
    return [
        {"nummer": str(item.get("nummer", "")), "naam": item.get("naam") or ""}
        for item in data
        if item.get("nummer") is not None
    ]


def _slug_fractie(label: str) -> str:
    key = (label or "").strip().lower()
    if key in KALENDER_FRACTIE_SLUGS:
        return KALENDER_FRACTIE_SLUGS[key]
    # fallback: ascii-ish slug
    out = []
    for ch in key:
        if ch.isalnum():
            out.append(ch)
        elif ch in (" ", "&", "-", "/"):
            out.append("_")
    slug = "".join(out).strip("_")
    while "__" in slug:
        slug = slug.replace("__", "_")
    return slug or "onbekend"


def _parse_event_date(raw: str):
    """Parse API ISO datetime → date."""
    from datetime import date as date_cls, datetime as dt_cls

    if not raw:
        return None
    text = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        return dt_cls.fromisoformat(text).date()
    except ValueError:
        try:
            return date_cls.fromisoformat(text[:10])
        except ValueError:
            return None


def haal_maand_kalender(
    nis_code: str,
    year: int,
    month: int,
    straat_nummer: str,
    huisnummer: str,
    toevoeging: str = "",
) -> dict:
    """Haal één maandkalender op (events + legende)."""
    url = f"{PUBLIC_API}/kalender/{nis_code}/{year}-{month}"
    params = {
        "straatNummer": straat_nummer,
        "huisNummer": huisnummer,
        "toevoeging": toevoeging or "",
    }
    data = _public_get(url, params)
    return data if isinstance(data, dict) else {}


def haal_kalender_events(
    nis_code: str,
    straat_nummer: str,
    huisnummer: str,
    toevoeging: str = "",
    months_ahead: int = KALENDER_MONTHS_AHEAD,
) -> dict:
    """Fetch and merge collection events for the current and upcoming months.

    Returns a structured dict:
      events: list[{date, date_iso, fractie, fractie_slug, title, type, detail_url}]
      next_by_fractie: {slug: event}
      next_overall: event | None
      legende: {code: omschrijving}
    """
    from datetime import date as date_cls

    today = date_cls.today()
    year, month = today.year, today.month
    merged: list[dict] = []
    legende: dict = {}

    for _ in range(max(1, months_ahead)):
        month_data = haal_maand_kalender(
            nis_code, year, month, straat_nummer, huisnummer, toevoeging
        )
        raw_legende = month_data.get("activiteitenLegende") or {}
        if isinstance(raw_legende, dict):
            for code, info in raw_legende.items():
                if isinstance(info, dict):
                    legende[str(code)] = info.get("omschrijving") or str(code)
                else:
                    legende[str(code)] = str(info)

        for item in month_data.get("events") or []:
            if not isinstance(item, dict):
                continue
            # Prefer house-to-house collection events
            event_type = item.get("type") or ""
            label = item.get("title") or item.get("category") or ""
            raw_date = item.get("date")
            event_date = _parse_event_date(raw_date) if raw_date else None
            if not event_date or not label:
                continue
            merged.append({
                "date": event_date.isoformat(),
                "date_iso": raw_date,
                "fractie": label,
                "fractie_slug": _slug_fractie(label),
                "title": label,
                "type": event_type,
                "category": item.get("category") or label,
                "detail_url": item.get("detailUrl"),
                "description": item.get("description"),
            })

        month += 1
        if month > 12:
            month = 1
            year += 1

    # Sort and de-dupe by (date, slug)
    merged.sort(key=lambda e: (e["date"], e["fractie_slug"]))
    seen: set[tuple[str, str]] = set()
    unique: list[dict] = []
    for event in merged:
        key = (event["date"], event["fractie_slug"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(event)

    upcoming = [e for e in unique if e["date"] >= today.isoformat()]
    next_by: dict[str, dict] = {}
    for event in upcoming:
        slug = event["fractie_slug"]
        if slug not in next_by:
            next_by[slug] = event

    return {
        "events": unique,
        "upcoming": upcoming,
        "next_by_fractie": next_by,
        "next_overall": upcoming[0] if upcoming else None,
        "legende": legende,
        "fracties": sorted({e["fractie_slug"] for e in unique}),
    }

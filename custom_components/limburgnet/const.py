"""Constanten voor de Limburg.net integratie."""

DOMAIN = "limburgnet"

BASE_URL = "https://limburg.net"
LOGIN_PAGE = f"{BASE_URL}/inloggen"

# Auth + authorized data moved to /api/v2 (cookie session, no /api-proxy/login_check).
API_V2 = f"{BASE_URL}/api/v2"
LOGIN_VALIDATE = f"{API_V2}/account/wachtwoord-validate"
LOGIN_MFA_VALIDATE = f"{API_V2}/account/mfa-validate"
LOGIN_SWITCH_WEBID = f"{API_V2}/account/switch-webid"
SESSION_PROBE_URL = f"{API_V2}/account/user-info"

# Persistent notification / service for e-mail MFA
MFA_NOTIFICATION_ID = "limburgnet_mfa_required"
SERVICE_SUBMIT_MFA = "submit_mfa_code"
ATTR_MFA_CODE = "code"

# Public calendar still served via the legacy api-proxy prefix.
API_PROXY = f"{BASE_URL}/api-proxy"
PUBLIC_API = f"{API_PROXY}/public"

# Config keys — account
# CONF_EMAIL / CONF_PASSWORD from homeassistant.const

# Config keys — ophalingkalender (public API, no login)
CONF_NIS_CODE = "nis_code"
CONF_STRAAT_NUMMER = "straat_nummer"
CONF_HUISNUMMER = "huisnummer"
CONF_TOEVOEGING = "toevoeging"
CONF_GEMEENTE_NAAM = "gemeente_naam"
CONF_STRAAT_NAAM = "straat_naam"

# Huis-aan-huis fracties (account / gewicht)
FRACTIES = ["restfractie", "gft"]

FRACTIE_NAMEN = {
    "restfractie": "Restfractie (Huisvuil)",
    "gft": "GFT (Groente, Fruit, Tuin)",
}

# Kalender-fracties: API `category`/`title` → sensor slug
# Labels remain as returned by the API where possible.
KALENDER_FRACTIE_SLUGS = {
    "huisvuil": "huisvuil",
    "restfractie": "huisvuil",
    "keukenafval": "keukenafval",
    "gft": "keukenafval",
    "tuinafval": "tuinafval",
    "pmd": "pmd",
    "papier & karton": "papier",
    "papier": "papier",
    "textiel": "textiel",
}

KALENDER_FRACTIE_ICONS = {
    "huisvuil": "mdi:trash-can",
    "keukenafval": "mdi:food-apple",
    "tuinafval": "mdi:leaf",
    "pmd": "mdi:recycle",
    "papier": "mdi:newspaper",
    "textiel": "mdi:tshirt-crew",
}

# Months of calendar to fetch (current + next N-1)
KALENDER_MONTHS_AHEAD = 3

# Authorized account endpoints (api/v2)
RECYCLEPARK_QUOTA_URL = f"{API_V2}/recyclagepark/quotum/fracties"
HUIDIG_SALDO_URL = f"{API_V2}/huidig-saldo"
SALDO_BEWEGINGEN_URL = f"{API_V2}/saldo/bewegingen"
SALDO_TIMELINE_URL = f"{API_V2}/saldo/bewegingen-timeline"
SALDO_BEWEGINGEN_JAAR_URL = f"{API_V2}/saldo/bewegingen-per-jaar"
OPENSTAAND_URL = f"{API_V2}/afvalbelasting/saldo/totaal-openstaand"
KOHIER_ARTIKEL_URL = f"{API_V2}/afvalbelasting/kohier-artikel"
# Detail endpoints need kohier/aanslag id:
#   /afvalbelasting/kohier-artikel/{id}/aanslagbiljetten
#   /afvalbelasting/kohier-artikel/{id}/saldo-directe-inning
#   /afvalbelasting/aanslagbiljet/{id}

PARKBEZOEK_HISTORIEK_URL = f"{API_V2}/parkbezoek-historiek"
SLIMME_SORTEERPUNTEN_USER_URL = f"{API_V2}/slimme-sorteerpunten/user-extension"
SLIMME_SORTEERPUNTEN_HISTORIEK_URL = f"{API_V2}/slimme-sorteerpunten/list-historiek-puntensaldo"
SLIMME_SORTEERPUNTEN_ACTIES_URL = f"{API_V2}/slimme-sorteerpunten/list-acties"
OPHALING_OVERZICHT_URL = f"{API_V2}/ophaling-aan-huis/overzicht/list"
LEDIGINGEN_URL_TEMPLATE = f"{API_V2}/container/ledigingen/{{fractie}}"

SCAN_INTERVAL_HOURS = 6

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/148.0.0.0 Safari/537.36"
)

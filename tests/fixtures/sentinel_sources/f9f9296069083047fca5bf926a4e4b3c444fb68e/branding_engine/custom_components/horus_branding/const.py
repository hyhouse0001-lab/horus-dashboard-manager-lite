"""Constants for the HORUS Branding Engine."""
DOMAIN = "horus_branding"
VERSION = "1.0.8"
URL_BASE = "/horus_branding"
# Oldest Home Assistant release offering every API we use
# (async_register_static_paths 2024.7; OptionsFlow etc. not used).
MIN_HA_VERSION = (2024, 7)
# Releases this build was reviewed against (frontend template read from GitHub dev, Nov 2026).
REVIEWED_AGAINST = "2026.11"

# HA frontend static URLs we may shadow -> our file (relative to frontend/), and the
# path of the original inside the hass_frontend package used to prove the URL is live.
SHADOW_MAP = {
    "/static/images/home-assistant-logo-loading.svg": ("icons/loading-logo.svg", "static/images/home-assistant-logo-loading.svg"),
    "/static/icons/favicon.ico": ("icons/favicon.ico", "static/icons/favicon.ico"),
    "/static/icons/favicon-192x192.png": ("icons/icon-192.png", "static/icons/favicon-192x192.png"),
    "/static/icons/favicon-512x512.png": ("icons/icon-512.png", "static/icons/favicon-512x512.png"),
    "/static/icons/favicon-apple-180x180.png": ("icons/apple-touch-icon-180-opaque.png", "static/icons/favicon-apple-180x180.png"),
}

# Markers that must exist in the installed frontend's index template for the
# loading-screen integration points to be considered compatible.
INDEX_MARKERS = ("ha-launch-screen", "home-assistant-logo-loading.svg")

DEFAULT_UI = {
    "title": "HORUS HOME OS",
    "tagline": "The All-Seeing Intelligence",
    "household": "Fuller Family Home",
    "disconnect_grace_ms": 2500,
    "settle_timeout_ms": 12000,
    "max_overlay_ms": 20000,
    "awaken_on_load": {"kiosk": "full", "desktop": "glimpse", "mobile": "glimpse"},
}
AWAKEN_MODES = ("full", "glimpse", "none")
ENTITY_GROUPS = ("weather", "climate", "sensors", "cameras", "locks", "doors", "alarm", "core_update")

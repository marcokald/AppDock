"""Constants for AppDock."""

DOMAIN = "appdock"

CONF_SOCKET = "socket_path"
CONF_TOKEN = "token"
CONF_PAIRING_CODE = "pairing_code"
CONF_HA_URL = "ha_url"
CONF_USER_ID = "user_id"

# Where the integration looks for the agent, in order. The first is inside HA's own
# config folder, so the HA container needs no extra mount.
SOCKET_CANDIDATES = [
    "/config/.appdock/agent.sock",
    "/run/homeassistant-appdock-agent/agent.sock",
]

SUBENTRY_APP = "app"

SCAN_INTERVAL_SECONDS = 30
SYSTEM_USER_NAME = "AppDock agent"

# The integration needs at least this agent version (agent image: ghcr.io/marcokald/homeassistant-appdock-agent).
MIN_AGENT_VERSION = "0.1.1"

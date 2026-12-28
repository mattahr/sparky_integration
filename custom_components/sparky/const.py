"""Constants for the Sparky integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from homeassistant.const import CONF_API_KEY, CONF_URL

__all__ = ["CONF_API_KEY", "CONF_URL"]

DOMAIN: Final = "sparky"

CONF_FINGERPRINT: Final = "fingerprint"

DEFAULT_TITLE: Final = "Sparky"
DEFAULT_PORT: Final = 443

# How often the summary is read, and how soon it may be read again when the
# stream says that the status, the bans or the traffic changed.
SUMMARY_INTERVAL: Final = timedelta(seconds=30)
FAST_REFRESH_COOLDOWN: Final = 5.0

# How often the hosts and the key are read.
SLOW_INTERVAL: Final = timedelta(minutes=5)

# How often the figures for a day, a week and a month are read, and the
# versions and the age of what Sparky fetches.
STATISTICS_INTERVAL: Final = timedelta(minutes=15)

# Sparky's names for the periods, and what the sensors call them.
PERIODS: Final = {"1d": "day", "1w": "week", "1m": "month"}

# The stream reconnects after STREAM_BACKOFF_MIN seconds, doubling the wait
# up to STREAM_BACKOFF_MAX seconds.
STREAM_BACKOFF_MIN: Final = 1.0
STREAM_BACKOFF_MAX: Final = 300.0

# A notice fetched afterwards is `replayed` when it is older than this.
REPLAYED_AFTER: Final = timedelta(seconds=120)

# After a 401 the key is tried once more after this many seconds.
AUTH_RETRY_DELAY: Final = 30.0

# A key that Sparky has switched off, bound elsewhere or paused is tried
# again this often.
BLOCKED_RETRY_DELAY: Final = 300.0

# The page size when catching up on notices.
NOTICE_PAGE: Final = 200

# The service that bans an address, and its fields.
SERVICE_BAN_ADDRESS: Final = "ban_address"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_ADDRESS: Final = "address"
ATTR_HOURS: Final = "hours"
ATTR_REASON: Final = "reason"
DEFAULT_BAN_HOURS: Final = 4
MAX_BAN_HOURS: Final = 168
MAX_BAN_REASON: Final = 200

# The level of a key that may only read.
LEVEL_READ: Final = "read"

# Sparky's reasons for refusing a ban; each has a text of its own.
REFUSAL_REASONS: Final = frozenset(
    {
        "private",
        "never_ban",
        "control_address",
        "cloudflare",
        "own_network",
        "sparky_address",
        "session_address",
        "admin_login",
        "seen_via_cloudflare",
        "ipv6",
    }
)

# What Sparky fetches from the internet, by its names in /api/v1/updates.
SOURCES: Final = (
    "crowdsec_rules",
    "country_database",
    "cloudflare_networks",
    "bot_list",
)

# How long after a press the result of a fetch is read, in seconds.
FETCH_RESULT_DELAY: Final = 30.0

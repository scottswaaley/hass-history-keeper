"""Constants for History Keeper."""

from typing import Final

DOMAIN: Final = "history_keeper"
NAME: Final = "History Keeper"
VERSION: Final = "0.1.0"
PLATFORMS: Final = ["binary_sensor", "button", "sensor", "switch"]

STORAGE_KEY: Final = DOMAIN
STORAGE_VERSION: Final = 1
SIGNAL_UPDATE: Final = f"{DOMAIN}_update"
EVENT_RUN: Final = f"{DOMAIN}_run"

DAY: Final = 86400
DEFAULT_STANDARD_DAYS: Final = 30
# clear of the hour DST skips, of Home Assistant's own purge at 04:12 and of its
# automatic backup, which starts somewhere between 04:45 and 05:45
RUN_AT: Final = (3, 15)
WARMUP: Final = 600  # seconds after the start before a run may begin

HOLD_DAYS: Final = 7  # a reading that would suddenly be kept shorter waits this long
FOREVER_NEEDS: Final = 3650  # global purge_keep_days needed while anything is kept forever
MISSING_GRACE: Final = DAY  # a kept reading may be gone this long before an alert
PURGE_BATCH: Final = 100  # names per purge call, well under the 32 KB event limit
RUN_TIMEOUT: Final = 3 * 3600
STALL_TIMEOUT: Final = 1200  # no row deleted for this long: give up for tonight
UNUSUAL_FACTOR: Final = 3
UNUSUAL_FLOOR: Final = 50_000  # fewer rows than this are never "unusual"
LATE_AFTER: Final = 50 * 3600  # two nights without a good run
MIN_FREE: Final = 50 * 1000**3
GROWTH_FACTOR: Final = 2
KEEP_RUNS: Final = 60

NOTIFY_SCRIPT: Final = "notify_phone"
CLEAR_SCRIPT: Final = "clear_phone_notification"

PANEL_URL: Final = "history-keeper"
PANEL_ELEMENT: Final = "history-keeper-panel"
STATIC_URL: Final = f"/api/{DOMAIN}/static"

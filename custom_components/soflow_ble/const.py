"""Constants for the SoFlow BLE (Community Edition) integration."""

DOMAIN = "soflow_ble"

# Options
CONF_FRONT_MAC = "front_mac"
CONF_REAR_MAC = "rear_mac"
CONF_FRONT_MIN = "front_min_bar"
CONF_FRONT_MAX = "front_max_bar"
CONF_REAR_MIN = "rear_min_bar"
CONF_REAR_MAX = "rear_max_bar"
CONF_BATTERY_MIN = "battery_min"
CONF_STALE_HOURS = "stale_hours"
CONF_POLL_MINUTES = "poll_minutes"
# Pair the Bluetooth proxy with the scooter when it answers "insufficient authentication" (as the
# official app does). Off by default: pairing changes the scooter's state.
CONF_ALLOW_PAIRING = "allow_pairing"

DEFAULT_MIN_BAR = 2.2
DEFAULT_MAX_BAR = 3.5
DEFAULT_BATTERY_MIN = 20
DEFAULT_STALE_HOURS = 0  # 0 = off: the sensors sleep while the scooter stands still
DEFAULT_POLL_MINUTES = 30  # 0 = never connect automatically (button only)

NO_SENSOR = "none"

LEARN_TIMEOUT_S = 120
CONNECT_SETTLE_S = 1.5  # the BLE module needs ~1.5 s after connect (BleManager.DISCOVER_DELAY_MS)
REALTIME_TIMEOUT_S = 15.0

FRONT = "front"
REAR = "rear"
CONF_SERIAL = "serial"

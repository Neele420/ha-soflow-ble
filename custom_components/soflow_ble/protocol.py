"""SoFlow BLE protocol (SO One Pro family: SO4 Pro GT / GT2, Core2, SO One Pro).

Pure Python, no Home Assistant imports, so it can be unit-tested on its own. Based on the original
"Laufbursche Edition" Android app by Laufbursche (https://github.com/Laufbursche42/sf-lb-edition) (CommandBuilder / Crypto / FrameParser / TpmsScanner):

* Commands are D7 frames ``[D7][LEN][OP][00][payload...][SUM]`` (LEN = whole frame length,
  SUM = 8-bit sum from LEN to the last payload byte), AES-128-ECB encrypted with key A and
  zero-padded to 16 bytes. Replies arrive in plaintext and start with 0xD7 or 0xD5.
* The realtime frame (opcode 0x1D) carries battery %, voltage, odometer, errors, firmware.
* Both tyre sensors are "ANPC" BLE beacons (service UUID 0x27A5) that broadcast absolute pressure
  in 0.1 PSI and temperature in degrees Celsius; they carry no wheel position.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# ── GATT ──

# KingMeter transport (SO One Pro family). Nordic UART is listed as a fallback for so5base units.
TRANSPORTS: dict[str, tuple[str, str, str]] = {
    "kingmeter": (
        "43480001-f001-4b49-4e47-204d45544552",
        "43480002-f001-4b49-4e47-204d45544552",  # write
        "43480003-f001-4b49-4e47-204d45544552",  # notify
    ),
    "nordic": (
        "6e400001-b5a3-f393-e0a9-e50e24dcca9e",
        "6e400002-b5a3-f393-e0a9-e50e24dcca9e",
        "6e400003-b5a3-f393-e0a9-e50e24dcca9e",
    ),
}

KINGMETER_SERVICE_UUID = TRANSPORTS["kingmeter"][0]

# Advertised-name prefixes of the SO One Pro family (Models.java: proto "soonepro").
SCOOTER_NAME_PREFIXES = ("SFSGT", "SFSOP", "SFSRE")
# Many units (e.g. a GT2) advertise only the generic name "SoFlow"; the model is then known only after
# connecting, from the KingMeter GATT service (BleManager: "classified from KINGMETER service").
GENERIC_NAME = "SoFlow"


def is_model_name(name: str | None) -> bool:
    """True when the advertised name alone identifies the SO One Pro family."""
    return bool(name) and name.upper().startswith(SCOOTER_NAME_PREFIXES)


# The scan response of a "SoFlow" unit carries its serial number as manufacturer data under company
# id 93 (0x005D), ASCII, NUL-padded, e.g. "SFSGT..." for a GT2. The BLE address is a resolvable
# private address that changes every few minutes, so the serial is the only stable identity.
SERIAL_COMPANY_ID = 0x005D
SERIAL_PREFIX_BYTES = b"SFS"


def serial_from_manufacturer(manufacturer_data: dict[int, bytes] | None) -> str | None:
    """The scooter's serial number from its manufacturer data, or None."""
    raw = (manufacturer_data or {}).get(SERIAL_COMPANY_ID)
    if not raw:
        return None
    text = bytes(raw).split(b"\x00", 1)[0]
    try:
        serial = text.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    if len(serial) < 6 or not serial.isalnum() or not is_model_name(serial):
        return None
    return serial.upper()


def model_from_serial(serial: str | None) -> str:
    """Human-readable model family from the serial prefix."""
    if serial and serial.upper().startswith("SFSGT"):
        return "SO4 Pro GT / GT2"
    if serial and serial.upper().startswith("SFSOP"):
        return "SO One Pro"
    return "SO One Pro family"


def is_candidate(
    name: str | None,
    service_uuids: list[str] | None = None,
    manufacturer_data: dict[int, bytes] | None = None,
) -> bool:
    """True for anything that may be a supported scooter (needs a GATT check unless identified)."""
    if is_model_name(name) or serial_from_manufacturer(manufacturer_data):
        return True
    if name and name.strip().lower().startswith(GENERIC_NAME.lower()):
        return True
    return KINGMETER_SERVICE_UUID in [u.lower() for u in (service_uuids or [])]

# ── Crypto (Crypto.java, spec 3.1) ──

KEY_A = bytes.fromhex("30572F52364B3F473050415811632D2B")


def encrypt(data: bytes, key: bytes = KEY_A) -> bytes:
    """AES-128-ECB, zero padding to the next 16-byte multiple (the controller's wire format)."""
    pad = (-len(data)) % 16
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305 - protocol
    return encryptor.update(data + b"\x00" * pad) + encryptor.finalize()


def decrypt(data: bytes, key: bytes = KEY_A) -> bytes:
    """Inverse of :func:`encrypt` over whole 16-byte blocks (used by the self-test)."""
    n = len(data) - len(data) % 16
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()  # noqa: S305 - protocol
    return decryptor.update(data[:n]) + decryptor.finalize()


# ── Frames ──


def build_frame(opcode: int, payload: bytes = b"", byte3: int = 0x00) -> bytes:
    """Plaintext D7 frame (CommandBuilder.buildFrameD7)."""
    body = bytes([(len(payload) + 5) & 0xFF, opcode & 0xFF, byte3 & 0xFF]) + bytes(payload)
    return b"\xD7" + body + bytes([sum(body) & 0xFF])


def after_connect_frames() -> list[bytes]:
    """so5base handshake (CommandBuilder.afterConnect): indicator-light flag, then the live nudge."""
    return [build_frame(0xA6, b"\x01"), build_frame(0x1D)]


class FrameAssembler:
    """Stitches notifications back into frames (BleManager.reassemble).

    A chunk starting with 0xD7/0xD5 begins a new frame, anything else is appended. ``feed`` returns
    the buffer once it holds a whole frame according to its LEN byte, else ``None``.
    """

    MAX_LEN = 64

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes) -> bytes | None:
        if not chunk:
            return None
        if chunk[0] in (0xD7, 0xD5):
            self._buf = bytes(chunk)
        elif self._buf and len(self._buf) < self.MAX_LEN:
            self._buf += bytes(chunk)
        else:
            self._buf = b""
            return None
        if len(self._buf) >= 3 and 5 <= self._buf[1] <= self.MAX_LEN and len(self._buf) >= self._buf[1]:
            frame, self._buf = self._buf[: self._buf[1]], b""
            return frame
        return None

    @property
    def pending(self) -> bytes:
        """Incomplete data so far (the app also decodes a partial realtime frame)."""
        return self._buf


ERROR_NAMES = ("brake", "controller", "motor", "communication", "alarm", "transfer")


@dataclass
class ScooterData:
    """Decoded so5base realtime frame 0x1D (FrameParser.decodeRealtimeSo5)."""

    battery: int | None = None
    voltage: float | None = None
    current: float | None = None
    speed: float | None = None
    trip_km: float | None = None
    total_km: float | None = None
    error_code: int | None = None
    errors: list[str] = field(default_factory=list)
    firmware: str | None = None
    firmware_display: str | None = None
    firmware_cpu: str | None = None
    locked: bool | None = None
    headlight: bool | None = None


def _u16(b: bytes, i: int) -> int:
    return (b[i] << 8) | b[i + 1]


def parse_realtime(frame: bytes) -> ScooterData | None:
    """Decode a 0x1D frame. Needs at least 23 bytes (battery is byte 22); None otherwise."""
    if len(frame) < 23 or frame[0] not in (0xD7, 0xD5) or frame[2] != 0x1D:
        return None
    st = frame[4]
    mask = frame[11] | (frame[12] << 8) | (frame[13] << 16) | (frame[14] << 24)
    faults = mask & 0x3F  # only bits 0-5 are faults (ErrorParser.fromBytes)

    def ver(x: int) -> str:
        return f"{x >> 4}.{x & 0x0F}"

    return ScooterData(
        battery=frame[22],
        voltage=_u16(frame, 7) / 10.0,
        current=_u16(frame, 9) / 10.0,
        speed=_u16(frame, 5) / 10.0,
        trip_km=_u16(frame, 18) / 10.0,
        total_km=float(_u16(frame, 20)),
        error_code=faults,
        errors=[name for i, name in enumerate(ERROR_NAMES) if faults & (1 << i)],
        firmware=ver(frame[15]),
        firmware_display=ver(frame[16]),
        firmware_cpu=ver(frame[17]),
        locked=bool(st & 0x80),
        headlight=bool(st & 0x01),
    )


# ── Tyre sensors (TpmsScanner.java) ──

ANPC_SERVICE_UUID = "000027a5-0000-1000-8000-00805f9b34fb"
ANPC_LOCAL_NAME = "ANPC"
PSI_PER_BAR = 14.5037738
ANPC_AMBIENT_PSI = 14.6  # absolute pressure the sensor reports with no tyre (= 0 bar gauge)
ANPC_STATE_BURST = 0x02  # fast wake burst after a pressure change (unscrew / screw on)


@dataclass
class TpmsReading:
    bar: float
    temperature: int
    state: int

    @property
    def burst(self) -> bool:
        return self.state == ANPC_STATE_BURST


def _reading(state: int, temp: int, press_raw: int) -> TpmsReading:
    bar = max(0.0, press_raw / 10.0 - ANPC_AMBIENT_PSI) / PSI_PER_BAR
    return TpmsReading(bar=round(bar, 2), temperature=temp, state=state)


def parse_anpc_manufacturer(manufacturer_data: dict[int, bytes]) -> TpmsReading | None:
    """Decode the ANPC payload as a BLE stack reports it.

    On air the manufacturer AD is ``FF [state] 20 [tempC] [pHi] [pLo] ...``; the first two bytes are
    taken as the little-endian company id, so it shows up as id ``0x20xx`` (xx = state) with
    ``[tempC][pHi][pLo]...`` as its data.
    """
    for company_id, data in manufacturer_data.items():
        if (company_id >> 8) == 0x20 and len(data) >= 3:
            return _reading(company_id & 0xFF, data[0], (data[1] << 8) | data[2])
    return None


def parse_anpc_raw(raw: bytes) -> TpmsReading | None:
    """Decode raw advertising bytes ``03 03 A5 27 05 09 'ANPC' 08 FF [state] 20 [t] [pHi] [pLo]``."""
    marker = bytes.fromhex("0303a5270509414e504308ff")
    i = raw.find(marker)
    if i < 0 or len(raw) < i + len(marker) + 5:
        return None
    j = i + len(marker)
    return _reading(raw[j], raw[j + 2], (raw[j + 3] << 8) | raw[j + 4])


def anpc_entries(manufacturer_data: dict[int, bytes] | None) -> dict[int, bytes]:
    """The ANPC entries (company id 0x20xx) of a manufacturer-data dict."""
    return {
        cid: bytes(data)
        for cid, data in (manufacturer_data or {}).items()
        if (cid >> 8) == 0x20 and len(data) >= 3
    }


def parse_anpc_current(
    manufacturer_data: dict[int, bytes] | None,
    raw: bytes | None,
    previous: dict[int, bytes] | None = None,
) -> TpmsReading | None:
    """The reading of the packet just received.

    The sensor puts its state byte where the company id belongs, so every state (0x00, 0x02 burst,
    ...) is a separate manufacturer-data key, and Home Assistant keeps the keys of earlier packets:
    {0x2000: now, 0x2002: the 0-bar burst from minutes ago}. The raw advert is the current packet;
    without it, the key that changed since ``previous`` is. Ambiguous -> None rather than a stale value.
    """
    if raw:
        reading = parse_anpc_raw(bytes(raw))
        if reading is not None:
            return reading
    entries = anpc_entries(manufacturer_data)
    if len(entries) == 1:
        cid, data = next(iter(entries.items()))
    else:
        changed = [cid for cid, data in entries.items() if (previous or {}).get(cid) != data]
        if len(changed) != 1:
            return None
        cid = changed[0]
        data = entries[cid]
    return _reading(cid & 0xFF, data[0], (data[1] << 8) | data[2])


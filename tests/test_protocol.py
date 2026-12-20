"""Tests for soflow_ble/protocol.py. Run: python3 -m pytest tests (or run this file)."""

import importlib.util
import pathlib
import sys

_P = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "soflow_ble" / "protocol.py"
_spec = importlib.util.spec_from_file_location("soflow_protocol", _P)
protocol = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = protocol
_spec.loader.exec_module(protocol)


def test_aes_vector_from_app_selftest():
    # Crypto.selfTest(): D7 07 A9 00 00 C8 78 -> key A ciphertext
    enc = protocol.encrypt(bytes.fromhex("D707A90000C878"))
    assert enc.hex().upper() == "69570AC61E3B0F019ABFC5D6BFAC0A7E"
    assert protocol.decrypt(enc)[:7].hex().upper() == "D707A90000C878"


def test_build_frame_matches_app():
    assert protocol.build_frame(0xA9, bytes([0x00, 0xC8])).hex().upper() == "D707A90000C878"
    assert protocol.build_frame(0xA6, b"\x01").hex().upper() == "D706A60001AD"
    assert protocol.build_frame(0x1D).hex().upper() == "D7051D0022"


def _realtime(battery=87, voltage=520, total=1234, errors=0):
    f = bytearray(27)
    f[0], f[1], f[2], f[3] = 0xD7, 27, 0x1D, 0x00
    f[4] = 0x81  # locked + headlight
    f[7:9] = voltage.to_bytes(2, "big")
    f[11:15] = errors.to_bytes(4, "little")
    f[15], f[16], f[17] = 0x61, 0x12, 0x23
    f[18:20] = (57).to_bytes(2, "big")
    f[20:22] = total.to_bytes(2, "big")
    f[22] = battery
    f[26] = sum(f[1:26]) & 0xFF
    return bytes(f)


def test_parse_realtime():
    d = protocol.parse_realtime(_realtime(errors=0b000101))
    assert d.battery == 87
    assert d.voltage == 52.0
    assert d.total_km == 1234.0
    assert d.trip_km == 5.7
    assert d.firmware == "6.1"
    assert d.errors == ["brake", "motor"]
    assert d.locked and d.headlight


def test_assembler_split_frame():
    frame = _realtime()
    asm = protocol.FrameAssembler()
    assert asm.feed(frame[:20]) is None
    assert asm.feed(frame[20:]) == frame


def test_parse_realtime_rejects_short():
    assert protocol.parse_realtime(_realtime()[:20]) is None


# Real ANPC advertisements from the HCI log (btsnoop_hci.log.last, 2026-12-20 13:51).
HCI = {
    "00201400920092": (0.0, 20, 0x00),   # unscrewed: 14.6 PSI absolute
    "02201401f601f6": (2.45, 20, 0x02),  # screwed on, wake burst
    "022013021f021f": (2.74, 19, 0x02),
}


def test_anpc_raw_from_hci_log():
    for tail, (bar, temp, state) in HCI.items():
        raw = bytes.fromhex("0201060303a5270509414e504308ff" + tail)
        r = protocol.parse_anpc_raw(raw)
        assert (r.bar, r.temperature, r.state) == (bar, temp, state), tail


def test_anpc_manufacturer_dict_matches_raw():
    for tail, (bar, temp, state) in HCI.items():
        b = bytes.fromhex(tail)
        company_id = b[0] | (b[1] << 8)  # little-endian, as BlueZ / ESPHome report it
        r = protocol.parse_anpc_manufacturer({company_id: b[2:]})
        assert (r.bar, r.temperature, r.state) == (bar, temp, state), tail
        assert r.burst == (state == 0x02)



def test_scooter_candidates():
    assert protocol.is_model_name("SFSGT12345")
    assert not protocol.is_model_name("SoFlow")
    # a GT2 advertises only the generic name (app log: "name=SoFlow")
    assert protocol.is_candidate("SoFlow")
    assert protocol.is_candidate(None, ["43480001-F001-4B49-4E47-204D45544552"])
    assert not protocol.is_candidate("ANPC")
    assert not protocol.is_candidate(None, [])


def test_anpc_current_ignores_stale_keys():
    # Front sensor as HA reported it: current packet 0x2000 (3.07 bar) plus the stale 0-bar burst
    # 0x2002 from when it was unscrewed. raw = the packet actually received.
    md = {0x2000: bytes.fromhex("17024f024f"), 0x2002: bytes.fromhex("1400920092")}
    raw = bytes.fromhex("0303a5270509414e504308ff002017024f024f")
    r = protocol.parse_anpc_current(md, raw)
    assert (r.bar, r.temperature, r.state) == (3.07, 23, 0x00)
    # Without raw: the entry that changed since the previous packet wins.
    r = protocol.parse_anpc_current(md, None, {0x2002: bytes.fromhex("1400920092")})
    assert r.bar == 3.07 and not r.burst
    # Stale order reversed: the burst is the new one.
    md2 = {0x2000: bytes.fromhex("17024f024f"), 0x2002: bytes.fromhex("1400920093")}
    r = protocol.parse_anpc_current(md2, None, md)
    assert r.burst
    # Two candidates and nothing to tell them apart: no reading instead of a stale one.
    assert protocol.parse_anpc_current(md, None, None) is None
    # A single entry is unambiguous.
    assert protocol.parse_anpc_current({0x2000: bytes.fromhex("17024f024f")}, None).bar == 3.07


def test_serial_from_manufacturer():
    # Made-up serial in the layout a GT2 sends (company 93, ASCII, NUL padded).
    md = {93: b"SFSGT000000123\x00\x00"}
    assert protocol.serial_from_manufacturer(md) == "SFSGT000000123"
    assert protocol.is_candidate(None, None, md)
    assert protocol.model_from_serial("SFSGT000000123") == "SO4 Pro GT / GT2"
    assert protocol.serial_from_manufacturer({93: b"\x00\x00"}) is None
    assert protocol.serial_from_manufacturer({93: b"HELLO123\x00"}) is None
    assert protocol.serial_from_manufacturer({0x20A5: b"SFSGT000000123"}) is None
    assert protocol.serial_from_manufacturer(None) is None

if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as e:
                fails += 1
                print("FAIL", name, e)
    sys.exit(1 if fails else 0)

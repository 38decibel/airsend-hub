"""Packet codec, CC1101 maths and decoders."""

from __future__ import annotations

import pytest
from core.linkbus import cc1101
from core.linkbus.decoders import (
    DecodeOptions,
    bits_of,
    crc8,
    decode_it_plus,
    decode_somfy_rts,
    decode_sync,
)
from core.linkbus.packet import FLAG_ALT_PORT, FLAG_HMAC, Packet
from core.linkbus.rx import BurstCollector, split_trailer


def _shift(data: bytes, shift: int) -> bytes:
    bits = "1" * shift + bits_of(data)
    bits += "0" * ((8 - len(bits) % 8) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def _it_frame(temp_c: float, sensor_id: int = 5) -> bytes:
    tenths = round(temp_c * 10) + 400
    b0 = 0x90 | (sensor_id >> 2)
    b1 = ((sensor_id & 3) << 6) | (tenths // 100)
    b2 = ((tenths // 10 % 10) << 4) | (tenths % 10)
    data = bytes([b0, b1, b2, 0x6A])
    return data + bytes([crc8(data), 0xAB])


def test_packet_roundtrip_with_hmac_and_alt_port() -> None:
    packet = Packet(timestamp=1, seq_send=2, seq_recv=3, opcode=293, flags=0, payload=b"\x01\x02", alt_port=55207)
    raw = packet.serialise(b"secret")
    parsed = Packet.deserialise(raw)
    assert parsed.opcode == 293
    assert parsed.payload == b"\x01\x02"
    assert parsed.alt_port == 55207
    assert parsed.flags & FLAG_HMAC
    assert parsed.flags & FLAG_ALT_PORT


def test_packet_too_short() -> None:
    with pytest.raises(ValueError):
        Packet.deserialise(b"\x00\x01")


def test_builtin_presets_are_47_registers() -> None:
    for preset in cc1101.BUILTIN_PRESETS:
        assert len(cc1101.parse_registers(preset["regs"])) == cc1101.REG_COUNT
    assert len(cc1101.SPI_SET_INTERRUPT) == 78
    assert len(cc1101.build_rx_transfer(bytes(47))) == 4 + 47 + 6


def test_parse_registers_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        cc1101.parse_registers("zz")
    with pytest.raises(ValueError):
        cc1101.parse_registers("00" * 46)


def test_compile_describe_roundtrip_is_stable() -> None:
    for preset in cc1101.BUILTIN_PRESETS:
        regs = bytes.fromhex(preset["regs"])
        params = cc1101.describe_registers(regs)
        # Re-applying the described parameters must not change the frequency/rate/bandwidth fields.
        again = cc1101.describe_registers(cc1101.compile_registers(params, regs))
        assert again.freq_mhz == pytest.approx(params.freq_mhz, abs=0.001)
        assert again.rate_kbaud == pytest.approx(params.rate_kbaud, abs=0.01)
        assert again.bandwidth_khz == params.bandwidth_khz
        assert again.modulation == params.modulation


def test_it_plus_preset_values() -> None:
    preset = next(p for p in cc1101.BUILTIN_PRESETS if p["id"] == "it")
    params = cc1101.describe_registers(bytes.fromhex(preset["regs"]))
    assert params.freq_mhz == pytest.approx(868.3, abs=0.01)
    assert params.rate_kbaud == pytest.approx(17.241, abs=0.05)
    assert params.bandwidth_khz == 325.0
    assert params.modulation == "2fsk"
    assert params.sync_mode == 2
    assert params.sync_word == 0x2DD4
    assert cc1101.is_fixed_packet(bytes.fromhex(preset["regs"]))


def test_continuous_presets_are_not_fixed_packet() -> None:
    for preset_id in ("868p", "433p", "ook"):
        preset = next(p for p in cc1101.BUILTIN_PRESETS if p["id"] == preset_id)
        assert not cc1101.is_fixed_packet(bytes.fromhex(preset["regs"]))


def test_compile_known_frequency_word() -> None:
    params = cc1101.RadioParams(freq_mhz=433.92, rate_kbaud=10, deviation_khz=47.6, bandwidth_khz=812.5)
    regs = cc1101.compile_registers(params)
    assert regs[0x0D:0x10].hex() == "10b071"


@pytest.mark.parametrize("shift", range(8))
@pytest.mark.parametrize("inverted", [False, True])
def test_it_plus_decoder(shift: int, inverted: bool) -> None:
    frame = _it_frame(21.5)
    stream = _shift(bytes.fromhex("aaaaaaaa2dd4") + frame, shift)
    if inverted:
        stream = bytes(b ^ 0xFF for b in stream)
    results = decode_it_plus(stream)
    assert len(results) == 1
    result = results[0]
    assert result["hex"] == frame.hex()
    assert result["crc_ok"] is True
    assert result["polarity"] == ("inverted" if inverted else "normal")
    assert result["values"]["temperature_c"] == 21.5
    assert result["values"]["sensor_id"] == 5
    assert result["values"]["humidity"] is None


def test_it_plus_bad_crc_is_flagged() -> None:
    frame = bytearray(_it_frame(10.0))
    frame[4] ^= 0xFF
    result = decode_it_plus(bytes.fromhex("aaaa2dd4") + bytes(frame))[0]
    assert result["crc_ok"] is False


def test_it_plus_negative_temperature() -> None:
    result = decode_it_plus(bytes.fromhex("2dd4") + _it_frame(-3.5))[0]
    assert result["crc_ok"] is True
    assert result["values"]["temperature_c"] == -3.5


def test_sync_decoder_finds_unaligned_word() -> None:
    stream = _shift(bytes.fromhex("aaaad391") + b"\x01\x02\x03", 3)
    results = decode_sync(stream, DecodeOptions(sync_word="d391", after_bytes=3))
    assert any(r["after_hex"] == "010203" and r["polarity"] == "normal" for r in results)


def test_decode_options_validation() -> None:
    assert DecodeOptions.from_dict({"sync_word": "2D D4", "after_bytes": 6}).sync_word == "2dd4"
    bad_options = (
        {"sync_word": "xyz"},
        {"sync_word": ""},
        {"sync_word": "00" * 5},
        {"after_bytes": 0},
        {"after_bytes": 999},
    )
    for bad in bad_options:
        with pytest.raises(ValueError):
            DecodeOptions.from_dict(bad)


def _somfy_samples(dewhitened: bytes) -> bytes:
    raw = bytearray(dewhitened)
    for i in range(len(dewhitened) - 1, 0, -1):
        raw[i] = dewhitened[i] ^ dewhitened[i - 1]
    bits = "".join(f"{b:08b}" for b in raw)
    symbols = "".join("10" if bit == "1" else "01" for bit in bits)
    samples = "".join(sym * 6 for sym in symbols)
    samples += "0" * ((8 - len(samples) % 8) % 8)
    return int(samples, 2).to_bytes(len(samples) // 8, "big")


def test_somfy_rts_decoder() -> None:
    frame = bytearray([0xA7, 0x20, 0x12, 0x34, 0xAA, 0xBB, 0xCC])
    for low in range(16):
        frame[1] = 0x20 | low
        nibbles = 0
        for byte in frame:
            nibbles ^= (byte >> 4) ^ (byte & 0xF)
        if nibbles == 0:
            break
    results = decode_somfy_rts(bytes.fromhex("d391") + _somfy_samples(bytes(frame)))
    assert results[0]["crc_ok"] is True
    assert results[0]["command"] == "Up"
    assert results[0]["rolling_code"] == 0x1234
    assert results[0]["address"] == "aabbcc"


def test_somfy_without_sync_returns_nothing() -> None:
    assert decode_somfy_rts(b"\x00\x01\x02") == []


def test_burst_collector_groups_by_silence() -> None:
    collector = BurstCollector(silence_threshold=2)
    collector.feed(b"ab")
    collector.feed(b"cd")
    assert collector.tick() is None
    assert collector.tick() == b"abcd"
    assert collector.tick() is None
    collector.feed(b"x")
    assert collector.flush() == b"x"
    assert collector.flush() is None


# Real pushes captured on a box (72 bytes: 54 radio bytes + 18-byte register read-back).
_REAL_IT_REGS = "6f2e004dd391ff00020000060021656a595c0022f847073f18146e474091876bfbb612e92a001f4100597f3f813509"
_REAL_IT_PUSH = (
    "e37a9309b0a0dff6589c227b328a122d5d69e944998d670edac40fadde545d99e569458882f54dc35e2433daa5c1"
    "83e4dc226a204979026b11076b21656a595c00036bd391026bcf"
)
_REAL_868P_PUSH = (
    "ffbbffba7fbffbe7bffeafcfe3acffeebe7f7ee886f7677cefeeefffdabf63f7f1fffdf977deeedb4ef973efbedbbf"
    "fef7f7d77e5dbf026b11076b216bd10a4a00036bd391026be0"
)


def test_split_trailer_on_real_captures() -> None:
    payload, trailer = split_trailer(bytes.fromhex(_REAL_IT_PUSH), bytes.fromhex(_REAL_IT_REGS))
    assert len(payload) == 54
    assert trailer.hex() == "026b11076b21656a595c00036bd391026bcf"
    preset = next(p for p in cc1101.BUILTIN_PRESETS if p["id"] == "868p")
    payload, trailer = split_trailer(bytes.fromhex(_REAL_868P_PUSH), bytes.fromhex(preset["regs"]))
    assert len(payload) == 54
    assert len(trailer) == 18


def test_split_trailer_without_marker_keeps_everything() -> None:
    chunk = bytes(range(40))
    assert split_trailer(chunk, bytes.fromhex(_REAL_IT_REGS)) == (chunk, b"")


def test_it_plus_decoder_accepts_hardware_synced_frame() -> None:
    frame = _it_frame(21.5)
    results = decode_it_plus(frame + bytes(4))
    assert results[0]["polarity"] == "hw_sync"
    assert results[0]["crc_ok"] is True
    assert results[0]["values"]["temperature_c"] == 21.5

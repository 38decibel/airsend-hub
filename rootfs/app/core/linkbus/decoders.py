"""Burst decoders: generic sync-word search, La Crosse IT+ and Somfy RTS.

Every decoder takes the raw FIFO bytes of one burst and returns a list of
JSON-serialisable result dicts. The CC1101 runs without hardware sync
detection, so words are searched bit by bit, in both polarities.
"""

from __future__ import annotations

from dataclasses import dataclass

DECODER_NONE = "none"
DECODER_SYNC = "sync"
DECODER_IT_PLUS = "it_plus"
DECODER_SOMFY_RTS = "somfy_rts"
DECODER_NAMES: tuple[str, ...] = (DECODER_NONE, DECODER_SYNC, DECODER_IT_PLUS, DECODER_SOMFY_RTS)

DEFAULT_SYNC_WORD = "d391"
DEFAULT_AFTER_BYTES = 32
MAX_AFTER_BYTES = 256
MAX_SYNC_BYTES = 4
MAX_RESULTS = 20

_INVERT = str.maketrans("01", "10")
_POLARITY_NORMAL = "normal"
_POLARITY_INVERTED = "inverted"
_POLARITY_HW_SYNC = "hw_sync"  # frame starts right after the hardware-matched sync word

# La Crosse IT+ (frame layout from community decoders, validated by CRC-8 only)
_IT_SYNC = "2dd4"
_IT_CAPTURE_BYTES = 6
_IT_CRC_POLY = 0x31
_IT_CRC_LENGTHS = (4, 5)
_IT_NO_HUMIDITY = 0x6A

# Somfy RTS
_SOMFY_SAMPLES_PER_SYMBOL = 6
_SOMFY_MIN_BYTES = 5
_SOMFY_FRAME_BYTES = 7
_SOMFY_CMDS: dict[int, str] = {
    1: "My", 2: "Up", 4: "My+Up", 5: "Down", 6: "My+Down", 7: "Up+Down", 8: "Prog",
}


@dataclass(frozen=True)
class DecodeOptions:
    """User-selectable decoder options."""

    sync_word: str = DEFAULT_SYNC_WORD
    after_bytes: int = DEFAULT_AFTER_BYTES

    @classmethod
    def from_dict(cls, data: dict | None) -> DecodeOptions:
        """Build validated options from a request body (raises ValueError)."""
        data = data or {}
        word = "".join(str(data.get("sync_word", DEFAULT_SYNC_WORD)).split()).lower()
        try:
            raw = bytes.fromhex(word)
            after = int(data.get("after_bytes", DEFAULT_AFTER_BYTES))
        except (ValueError, TypeError) as exc:
            raise ValueError("invalid decoder options") from exc
        if not raw or len(raw) > MAX_SYNC_BYTES:
            raise ValueError(f"sync word must be 1 to {MAX_SYNC_BYTES} bytes")
        if not 1 <= after <= MAX_AFTER_BYTES:
            raise ValueError(f"after_bytes must be between 1 and {MAX_AFTER_BYTES}")
        return cls(sync_word=word, after_bytes=after)


def bits_of(data: bytes) -> str:
    """Return data as a '0'/'1' string, MSB first."""
    return "".join(f"{b:08b}" for b in data)


def _bytes_of(bits: str) -> bytes:
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def _polarities(data: bytes) -> list[tuple[str, str]]:
    bits = bits_of(data)
    return [(_POLARITY_NORMAL, bits), (_POLARITY_INVERTED, bits.translate(_INVERT))]




def _find_after_sync(bits: str, sync_bits: str, nbytes: int, allow_short: bool) -> list[tuple[int, bytes]]:
    """Return (bit offset, following bytes) for every sync match."""
    found: list[tuple[int, bytes]] = []
    need = nbytes * 8
    pos = bits.find(sync_bits)
    while pos >= 0:
        start = pos + len(sync_bits)
        end = min(start + need, len(bits))
        if allow_short:
            end -= (end - start) % 8
        if end - start == need or (allow_short and end > start):
            found.append((pos, _bytes_of(bits[start:end])))
        pos = bits.find(sync_bits, pos + 1)
    return found


def decode_sync(data: bytes, options: DecodeOptions) -> list[dict]:
    """List every occurrence of the sync word with the bytes that follow."""
    sync_bits = bits_of(bytes.fromhex(options.sync_word))
    results: list[dict] = []
    for polarity, bits in _polarities(data):
        for offset, after in _find_after_sync(bits, sync_bits, options.after_bytes, True):
            results.append(
                {
                    "type": DECODER_SYNC,
                    "polarity": polarity,
                    "bit_offset": offset,
                    "after_hex": after.hex(),
                    "after_len": len(after),
                }
            )
    return results[:MAX_RESULTS]


def crc8(data: bytes, poly: int = _IT_CRC_POLY) -> int:
    """CRC-8, MSB first, init 0."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ poly) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def _it_crc_length(frame: bytes) -> int | None:
    for length in _IT_CRC_LENGTHS:
        if crc8(frame[:length]) == frame[length]:
            return length
    return None


def _it_values(frame: bytes) -> dict | None:
    """Decode the first 4 bytes as IT+ values; None when the BCD digits are invalid."""
    b0, b1, b2, b3 = frame[0], frame[1], frame[2], frame[3]
    digits = (b1 & 0x0F, b2 >> 4, b2 & 0x0F)
    if max(digits) > 9:
        return None
    humidity = b3 & 0x7F
    return {
        "sensor_type": b0 >> 4,
        "sensor_id": ((b0 & 0x0F) << 2) | ((b1 & 0xC0) >> 6),
        "new_battery": bool(b1 & 0x20),
        "weak_battery": bool(b3 & 0x80),
        "temperature_c": (digits[0] * 100 + digits[1] * 10 + digits[2] - 400) / 10,
        "humidity": None if humidity == _IT_NO_HUMIDITY else humidity,
    }


def decode_it_plus(data: bytes, _options: DecodeOptions | None = None) -> list[dict]:
    """Find La Crosse IT+ frames (sync 2DD4) in both polarities, CRC-8 checked.

    A burst that already starts with a CRC-valid frame comes from the hardware sync.
    """
    sync_bits = bits_of(bytes.fromhex(_IT_SYNC))
    seen: dict[bytes, str] = {}
    for polarity, bits in _polarities(data):
        for _offset, frame in _find_after_sync(bits, sync_bits, _IT_CAPTURE_BYTES, False):
            seen.setdefault(frame, polarity)
    hw_frame = data[:_IT_CAPTURE_BYTES]
    if len(hw_frame) == _IT_CAPTURE_BYTES and _it_crc_length(hw_frame) is not None:
        seen.setdefault(hw_frame, _POLARITY_HW_SYNC)
    results: list[dict] = []
    for frame, polarity in list(seen.items())[:MAX_RESULTS]:
        length = _it_crc_length(frame)
        results.append(
            {
                "type": DECODER_IT_PLUS,
                "polarity": polarity,
                "hex": frame.hex(),
                "crc_ok": length is not None,
                "crc_len": length,
                "values": _it_values(frame),
            }
        )
    return results


def _run_lengths(bits: str) -> list[tuple[str, int]]:
    runs: list[tuple[str, int]] = []
    current, count = bits[0], 1
    for bit in bits[1:]:
        if bit == current:
            count += 1
        else:
            runs.append((current, count))
            current, count = bit, 1
    runs.append((current, count))
    return runs


def _somfy_manchester(data: bytes) -> str:
    """Convert raw samples to Manchester decoded bits ('?' for invalid pairs)."""
    runs = _run_lengths(bits_of(data))
    symbols = "".join(v * max(1, round(n / _SOMFY_SAMPLES_PER_SYMBOL)) for v, n in runs)
    pairs = {"10": "1", "01": "0"}
    return "".join(pairs.get(symbols[i:i + 2], "?") for i in range(0, len(symbols) - 1, 2))


def _clean_bytes(bits: str) -> list[int]:
    out: list[int] = []
    for i in range(0, len(bits) - 7, 8):
        chunk = bits[i:i + 8]
        if "?" not in chunk:
            out.append(int(chunk, 2))
    return out


def _somfy_address(frame: bytes) -> str:
    if len(frame) >= _SOMFY_FRAME_BYTES:
        return frame[4:7].hex()
    return f"{frame[4]:02x}????"


def decode_somfy_rts(data: bytes, options: DecodeOptions | None = None) -> list[dict]:
    """Decode a Somfy RTS frame found after the first (byte-aligned) sync word."""
    sync = bytes.fromhex((options or DecodeOptions()).sync_word)
    index = data.find(sync)
    if index < 0:
        return []
    clean = _clean_bytes(_somfy_manchester(data[index + len(sync):])) if data[index + len(sync):] else []
    if len(clean) < _SOMFY_MIN_BYTES:
        return [{"type": DECODER_SOMFY_RTS, "error": "not enough data"}]
    raw = bytes(clean[:_SOMFY_FRAME_BYTES])
    frame = bytearray(raw)
    for i in range(1, len(frame)):
        frame[i] ^= frame[i - 1]
    nibbles = 0
    for byte in frame:
        nibbles ^= (byte >> 4) ^ (byte & 0xF)
    ctrl = (frame[1] >> 4) & 0xF
    return [
        {
            "type": DECODER_SOMFY_RTS,
            "raw": raw.hex(),
            "dewhitened": bytes(frame).hex(),
            "command": _SOMFY_CMDS.get(ctrl, f"0x{ctrl:x}"),
            "rolling_code": (frame[2] << 8) | frame[3],
            "address": _somfy_address(bytes(frame)),
            "crc_ok": (nibbles & 0xF) == 0,
        }
    ]


def decode_burst(name: str, data: bytes, options: DecodeOptions) -> list[dict]:
    """Run the named decoder on one burst."""
    if name == DECODER_SYNC:
        return decode_sync(data, options)
    if name == DECODER_IT_PLUS:
        return decode_it_plus(data, options)
    if name == DECODER_SOMFY_RTS:
        return decode_somfy_rts(data, options)
    return []

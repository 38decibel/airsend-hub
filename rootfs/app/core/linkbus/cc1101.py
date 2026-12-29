"""CC1101 register model, radio parameter maths and built-in RX presets.

The 47 registers 0x00-0x2E are sent in one SPI burst write followed by the RX
strobes. Registers are the source of truth; ``describe_registers`` and
``compile_registers`` translate to and from human-friendly radio parameters.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

XTAL_HZ = 26_000_000
REG_COUNT = 47

REG_NAMES: tuple[str, ...] = (
    "IOCFG2", "IOCFG1", "IOCFG0", "FIFOTHR", "SYNC1", "SYNC0", "PKTLEN", "PKTCTRL1",
    "PKTCTRL0", "ADDR", "CHANNR", "FSCTRL1", "FSCTRL0", "FREQ2", "FREQ1", "FREQ0",
    "MDMCFG4", "MDMCFG3", "MDMCFG2", "MDMCFG1", "MDMCFG0", "DEVIATN", "MCSM2", "MCSM1",
    "MCSM0", "FOCCFG", "BSCFG", "AGCCTRL2", "AGCCTRL1", "AGCCTRL0", "WOREVT1", "WOREVT0",
    "WORCTRL", "FREND1", "FREND0", "FSCAL3", "FSCAL2", "FSCAL1", "FSCAL0", "RCCTRL1",
    "RCCTRL0", "FSTEST", "PTEST", "AGCTEST", "TEST2", "TEST1", "TEST0",
)

_SYNC1 = 0x04
_PKTLEN = 0x06
_PKTCTRL0 = 0x08
_FREQ2 = 0x0D
_MDMCFG4 = 0x10
_MDMCFG3 = 0x11
_MDMCFG2 = 0x12
_DEVIATN = 0x15

# SPI payloads shared by every RX configuration (captured from the official service).
SPI_SET_PARAMS = bytes.fromhex("000000093d00")
SPI_SET_INTERRUPT = bytes.fromhex(
    "2102fb0037ff0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000002f50007cd00000000000003c4000002f400"
)
# [len_tx=4][len_rx=0] SIDLE SFRX SRX SNOP
_STROBES_RX = bytes.fromhex("0400363a343d")
_BURST_WRITE_HEADER = bytes([0x01, 0x30, 0x00, 0x40])

MODULATIONS: dict[str, int] = {"2fsk": 0, "gfsk": 1, "ook": 3, "4fsk": 4, "msk": 7}
_MODULATION_NAMES = {v: k for k, v in MODULATIONS.items()}

_TAIL = "4091876bfbb612e92a001f4100597f3f813509"
_BASE_868P = (
    "6f2e004dd391ff000200000600216bd10a4a0022f847073f18146e47" + _TAIL
)


def parse_registers(value: str | bytes) -> bytes:
    """Return the 47 register bytes from a hex string (spaces allowed) or bytes."""
    if isinstance(value, str):
        cleaned = "".join(value.split()).replace(":", "")
        try:
            raw = bytes.fromhex(cleaned)
        except ValueError as exc:
            raise ValueError("registers must be a hex string") from exc
    else:
        raw = bytes(value)
    if len(raw) != REG_COUNT:
        raise ValueError(f"expected {REG_COUNT} registers, got {len(raw)}")
    return raw


def build_rx_transfer(regs: bytes) -> bytes:
    """Build the opcode=293 payload: burst write of the registers then RX strobes."""
    return _BURST_WRITE_HEADER + parse_registers(regs) + _STROBES_RX


@dataclass
class RadioParams:
    """Human-friendly view of the main CC1101 radio settings."""

    freq_mhz: float = 868.3
    rate_kbaud: float = 17.241
    deviation_khz: float = 47.6
    bandwidth_khz: float = 325.0
    modulation: str = "2fsk"
    manchester: bool = False
    sync_mode: int = 0
    sync_word: int = 0xD391

    def to_dict(self) -> dict:
        data = asdict(self)
        data["sync_word"] = f"{self.sync_word:04x}"
        return data


def _closest(candidates: list[tuple[float, int]], target: float) -> int:
    """Return the register code whose value is closest to the target."""
    return min(candidates, key=lambda c: abs(c[0] - target))[1]


def _rate_candidates() -> list[tuple[float, int]]:
    return [
        ((256 + mant) * 2**exp * XTAL_HZ / 2**28 / 1000, (exp << 8) | mant)
        for exp in range(16)
        for mant in range(256)
    ]


def _bandwidth_candidates() -> list[tuple[float, int]]:
    return [
        (XTAL_HZ / (8 * (4 + mant) * 2**exp) / 1000, (exp << 2) | mant)
        for exp in range(4)
        for mant in range(4)
    ]


def _deviation_candidates() -> list[tuple[float, int]]:
    return [
        (XTAL_HZ / 2**17 * (8 + mant) * 2**exp / 1000, (exp << 4) | mant)
        for exp in range(8)
        for mant in range(8)
    ]


def compile_registers(params: RadioParams, base: bytes | None = None) -> bytes:
    """Apply the radio parameters on top of a base register set."""
    regs = bytearray(parse_registers(base) if base is not None else bytes.fromhex(_BASE_868P))
    word = round(params.freq_mhz * 1e6 * 65536 / XTAL_HZ)
    if not 0 < word < 1 << 22:
        raise ValueError("frequency out of range")
    regs[_FREQ2:_FREQ2 + 3] = word.to_bytes(3, "big")
    rate = _closest(_rate_candidates(), params.rate_kbaud)
    bandwidth = _closest(_bandwidth_candidates(), params.bandwidth_khz)
    regs[_MDMCFG4] = ((bandwidth >> 2) << 6) | ((bandwidth & 3) << 4) | (rate >> 8)
    regs[_MDMCFG3] = rate & 0xFF
    regs[_DEVIATN] = _closest(_deviation_candidates(), params.deviation_khz)
    modulation = MODULATIONS.get(params.modulation)
    if modulation is None:
        raise ValueError(f"unknown modulation: {params.modulation}")
    dcfilt = regs[_MDMCFG2] & 0x80
    regs[_MDMCFG2] = dcfilt | (modulation << 4) | (int(params.manchester) << 3) | (params.sync_mode & 7)
    regs[_SYNC1] = (params.sync_word >> 8) & 0xFF
    regs[_SYNC1 + 1] = params.sync_word & 0xFF
    return bytes(regs)


def describe_registers(regs: bytes) -> RadioParams:
    """Derive the human-friendly parameters from a register set."""
    raw = parse_registers(regs)
    word = int.from_bytes(raw[_FREQ2:_FREQ2 + 3], "big")
    mdmcfg4 = raw[_MDMCFG4]
    rate_exp = mdmcfg4 & 0x0F
    bw_exp = mdmcfg4 >> 6
    bw_mant = (mdmcfg4 >> 4) & 3
    dev_exp = (raw[_DEVIATN] >> 4) & 7
    dev_mant = raw[_DEVIATN] & 7
    mdmcfg2 = raw[_MDMCFG2]
    return RadioParams(
        freq_mhz=round(word * XTAL_HZ / 65536 / 1e6, 3),
        rate_kbaud=round((256 + raw[_MDMCFG3]) * 2**rate_exp * XTAL_HZ / 2**28 / 1000, 3),
        deviation_khz=round(XTAL_HZ / 2**17 * (8 + dev_mant) * 2**dev_exp / 1000, 2),
        bandwidth_khz=round(XTAL_HZ / (8 * (4 + bw_mant) * 2**bw_exp) / 1000, 1),
        modulation=_MODULATION_NAMES.get((mdmcfg2 >> 4) & 7, "other"),
        manchester=bool(mdmcfg2 & 0x08),
        sync_mode=mdmcfg2 & 7,
        sync_word=(raw[_SYNC1] << 8) | raw[_SYNC1 + 1],
    )


def is_fixed_packet(regs: bytes) -> bool:
    """True when the CC1101 receives fixed-length packets after a hardware sync match."""
    raw = parse_registers(regs)
    return (raw[_PKTCTRL0] & 3) == 0 and (raw[_MDMCFG2] & 7) != 0


# La Crosse IT+: hardware sync 2DD4 (16/16 bits) and 10-byte fixed packets, so the FIFO
# only fills on real frames instead of streaming noise until it overflows.
_IT_SYNC_WORD = 0x2DD4
_IT_SYNC_MODE_16_16 = 2
_IT_PACKET_BYTES = 10


def _it_plus_registers() -> str:
    params = RadioParams(
        freq_mhz=868.3,
        rate_kbaud=17.241,
        bandwidth_khz=325.0,
        sync_mode=_IT_SYNC_MODE_16_16,
        sync_word=_IT_SYNC_WORD,
    )
    regs = bytearray(compile_registers(params, bytes.fromhex(_BASE_868P)))
    regs[_PKTLEN] = _IT_PACKET_BYTES
    regs[_PKTCTRL0] = 0x00
    return bytes(regs).hex()


# Built-in presets. ``decoder`` / ``decoder_opts`` are the defaults proposed in the UI.
BUILTIN_PRESETS: tuple[dict, ...] = (
    {"id": "433", "decoder": "sync", "regs": "2f2e004dd391ff00020000060010b09c08933422f847073f18146e8f" + _TAIL},
    {"id": "868", "decoder": "sync", "regs": "6f2e004dd391ff00020000060021663d08933422f847073f18146e47" + _TAIL},
    {"id": "433p", "decoder": "sync", "regs": "6f2e004dd391ff00020000060010b07108930022f847073f18146e8f" + _TAIL},
    {"id": "868p", "decoder": "sync", "regs": _BASE_868P},
    {
        "id": "ook",
        "decoder": "none",
        "regs": "2e2e0d490000ff003200000f0010ab3c07933422f815073c18166c" "c24091876bfb5602e92a001f4100597f3f813509",
    },
    {"id": "somfy", "decoder": "sync", "regs": "6f2e004dd391ff00020000060010ab8508930022f847073f18146e8f" + _TAIL},
    {"id": "rts", "decoder": "somfy_rts", "regs": "2f2e004dd391ff00020000060010abaf08933422f847073f18146e8f" + _TAIL},
    {"id": "it", "decoder": "it_plus", "regs": _it_plus_registers()},
)

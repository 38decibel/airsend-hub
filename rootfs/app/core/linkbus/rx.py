"""RX push handling: extract FIFO bytes and group them into bursts."""

from __future__ import annotations

from core.linkbus.packet import OPCODE_SPI_SET_INTERRUPT, Packet

RX_PUSH_DATA_OFFSET = 5
SILENCE_THRESHOLD = 3

# The box appends a register read-back to every RX push: 5 bytes, then the six
# registers FREQ2..MDMCFG2 (0x0D..0x12), then a few more bytes (18 bytes in total).
_READBACK_FIRST_REG = 0x0D
_READBACK_LAST_REG = 0x13
_READBACK_LEAD_BYTES = 5
_READBACK_MAX_BYTES = 32


def push_data(packet: Packet) -> bytes | None:
    """Return the raw FIFO bytes of an RX push packet, or None for other packets."""
    if packet.opcode != OPCODE_SPI_SET_INTERRUPT or len(packet.payload) < RX_PUSH_DATA_OFFSET:
        return None
    return packet.payload[RX_PUSH_DATA_OFFSET:]


class BurstCollector:
    """Group FIFO chunks into bursts delimited by silence ticks."""

    def __init__(self, silence_threshold: int = SILENCE_THRESHOLD) -> None:
        self._threshold = silence_threshold
        self._chunks: list[bytes] = []
        self._silence = 0

    @property
    def size(self) -> int:
        """Number of bytes in the pending burst."""
        return sum(len(c) for c in self._chunks)

    def feed(self, chunk: bytes) -> None:
        """Add one FIFO chunk to the current burst."""
        self._chunks.append(chunk)
        self._silence = 0

    def tick(self) -> bytes | None:
        """Register one silence tick; return the finished burst when it ends."""
        if not self._chunks:
            return None
        self._silence += 1
        if self._silence < self._threshold:
            return None
        return self.flush()

    def flush(self) -> bytes | None:
        """Return the pending burst (if any) and reset."""
        if not self._chunks:
            return None
        burst = b"".join(self._chunks)
        self._chunks = []
        self._silence = 0
        return burst


def split_trailer(chunk: bytes, regs: bytes) -> tuple[bytes, bytes]:
    """Split a push into (radio bytes, register read-back trailer).

    The trailer is located by the FREQ2..MDMCFG2 values of the configuration in
    use; when it is not found the whole chunk is treated as radio data.
    """
    marker = regs[_READBACK_FIRST_REG:_READBACK_LAST_REG]
    start = chunk.rfind(marker) - _READBACK_LEAD_BYTES
    if start < 0 or len(chunk) - start > _READBACK_MAX_BYTES:
        return chunk, b""
    return chunk[:start], chunk[start:]

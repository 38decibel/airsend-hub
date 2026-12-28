"""SimpleIP / LinkBus UDP packet encoding.

Header layout (8 bytes): [timestamp 4B LE][seq_send 1B][seq_recv 1B][flags|opcode 2B BE].
Optional trailer: [alt_port 2B BE] then [HMAC-SHA1 20B].
"""

from __future__ import annotations

import hashlib
import hmac
import struct
import time
from dataclasses import dataclass, field

HMAC_SIZE = 20
ALT_PORT_SIZE = 2
HEADER_SIZE = 8

OPCODE_MAX = 0x1FFF
OPCODE_OPEN = 0x0000
OPCODE_CHANNEL_OPEN = 0x1FFF

FLAG_ALT_PORT = 0x4000
FLAG_HMAC = 0x2000

OPCODE_SPI_SET_PARAMS = 290
OPCODE_SPI_SET_INTERRUPT = 291
OPCODE_SPI_TRANSFER = 293

_ERROR_BIT = 0x80
_SIMPLE_IP_ERRORS: dict[int, str] = {
    0: "NONE",
    1: "UNKNOWN - an unknown error occurred",
    2: "CONNECTION_LOST - connection lost",
    3: "RESPONSE_LOST - response lost",
    4: "WRONG_PASSWORD - the password is incorrect",
    5: "BUSY - another client locked the device",
    6: "CLOSED - connection is closed",
    7: "DATA_LIMIT - data size limit reached",
    8: "TIMEOUT - connection timeout",
}


def hmac_sha1(key: bytes, data: bytes) -> bytes:
    """Return the HMAC-SHA1 of data."""
    return hmac.new(key, data, hashlib.sha1).digest()


@dataclass
class Packet:
    """One SimpleIP datagram."""

    timestamp: int = field(default_factory=lambda: int(time.time()))
    seq_send: int = 0
    seq_recv: int = 0
    opcode: int = 0
    flags: int = 0
    payload: bytes = b""
    alt_port: int | None = None

    def serialise(self, password: bytes | None = None) -> bytes:
        """Serialise the packet (adds the alt port and HMAC trailers when needed)."""
        flags = self.flags
        if password:
            flags |= FLAG_HMAC
        if self.alt_port is not None:
            flags |= FLAG_ALT_PORT
        flags_opcode = (flags | (self.opcode & OPCODE_MAX)) & 0xFFFF
        body = struct.pack("<IBB", self.timestamp & 0xFFFFFFFF, self.seq_send & 0xFF, self.seq_recv & 0xFF)
        body += struct.pack(">H", flags_opcode) + self.payload
        if self.alt_port is not None:
            body += struct.pack(">H", self.alt_port & 0xFFFF)
        if password:
            body += hmac_sha1(password, body)
        return body

    @classmethod
    def deserialise(cls, data: bytes) -> Packet:
        """Parse raw bytes into a Packet."""
        if len(data) < HEADER_SIZE:
            raise ValueError(f"Packet too short: {len(data)} bytes")
        timestamp, seq_send, seq_recv = struct.unpack_from("<IBB", data, 0)
        (flags_opcode,) = struct.unpack_from(">H", data, 6)
        flags = flags_opcode & ~OPCODE_MAX
        payload = data[HEADER_SIZE:]
        alt_port = None
        if (flags & FLAG_HMAC) and len(payload) >= HMAC_SIZE:
            payload = payload[:-HMAC_SIZE]
        if (flags & FLAG_ALT_PORT) and len(payload) >= ALT_PORT_SIZE:
            alt_port = int.from_bytes(payload[-ALT_PORT_SIZE:], "big")
            payload = payload[:-ALT_PORT_SIZE]
        return cls(
            timestamp=timestamp,
            seq_send=seq_send,
            seq_recv=seq_recv,
            opcode=flags_opcode & OPCODE_MAX,
            flags=flags,
            payload=payload,
            alt_port=alt_port,
        )

    def is_heartbeat(self) -> bool:
        """Return True for a box heartbeat."""
        return self.opcode == OPCODE_OPEN and self.seq_recv == 0

    def error_text(self) -> str | None:
        """Return a readable error when the box flagged this packet as an error."""
        if not self.seq_recv & _ERROR_BIT:
            return None
        return _SIMPLE_IP_ERRORS.get(self.opcode, f"unknown error code {self.opcode}")

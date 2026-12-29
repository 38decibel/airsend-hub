"""Async LinkBus client (handshake, SPI channel, requests, RF push reading)."""

from __future__ import annotations

import contextlib
import logging
from typing import Self

from core.linkbus.cc1101 import SPI_SET_INTERRUPT, SPI_SET_PARAMS, build_rx_transfer
from core.linkbus.packet import (
    FLAG_ALT_PORT,
    OPCODE_CHANNEL_OPEN,
    OPCODE_OPEN,
    OPCODE_SPI_SET_INTERRUPT,
    OPCODE_SPI_SET_PARAMS,
    OPCODE_SPI_TRANSFER,
    Packet,
)
from core.linkbus.transport import DEFAULT_PORT, Transport

_LOGGER = logging.getLogger("airsend.linkbus.client")

_SPI_OPEN_PAYLOAD = bytes([0x01, 0x20])
_SPI_CLOSE_PAYLOAD = bytes([0x00, 0x00])
_HANDSHAKE_TIMEOUT_S = 3.0
_MAX_READS = 8
_HANDSHAKE_SEQ_MIN_LEN = 6


class LinkBusError(OSError):
    """Protocol-level error."""


class LinkBusTimeout(LinkBusError):
    """No response from the box in time."""


class LinkBusClient:
    """Minimal async LinkBus client able to configure the CC1101 in RX mode."""

    def __init__(
        self,
        host: str,
        password: str = "",
        port: int = DEFAULT_PORT,
        scope_id: int = 0,
        timeout_s: float = 5.0,
    ) -> None:
        self._password = password.encode() if password else b""
        self._timeout_s = timeout_s
        self._transport = Transport(host, port, scope_id)
        self._seq_send = 0
        self._seq_recv = 0
        self._connected = False

    async def connect(self) -> None:
        """Open the sockets, run the handshake and open the SPI channel."""
        if self._connected:
            return
        await self._transport.open()
        try:
            await self._handshake()
            await self.request(OPCODE_CHANNEL_OPEN, _SPI_OPEN_PAYLOAD)
        except BaseException:
            self._transport.close()
            raise
        self._connected = True

    async def _handshake(self) -> None:
        packet = self._make_packet(OPCODE_OPEN, b"", FLAG_ALT_PORT)
        self._transport.send(packet.serialise(self._password or None))
        try:
            raw = await self._transport.recv(_HANDSHAKE_TIMEOUT_S)
        except TimeoutError as exc:
            raise LinkBusTimeout("No handshake response from the box") from exc
        resp = Packet.deserialise(raw)
        if len(resp.payload) >= _HANDSHAKE_SEQ_MIN_LEN:
            self._seq_send = resp.payload[4]
            self._seq_recv = resp.payload[5]
        else:
            self._seq_recv = (resp.seq_recv + 1) & 0xFF

    async def disconnect(self) -> None:
        """Close the SPI channel (best effort) and the sockets."""
        if self._connected:
            with contextlib.suppress(OSError):
                await self.request(OPCODE_CHANNEL_OPEN, _SPI_CLOSE_PAYLOAD)
        self._connected = False
        self._transport.close()

    async def request(self, opcode: int, payload: bytes = b"") -> bytes:
        """Send a request and return the response payload."""
        packet = self._make_packet(opcode, payload, 0)
        self._transport.send(packet.serialise(self._password or None))
        for _ in range(_MAX_READS):
            try:
                raw = await self._transport.recv(self._timeout_s)
            except TimeoutError as exc:
                raise LinkBusTimeout(f"No response for opcode {opcode}") from exc
            resp = Packet.deserialise(raw)
            if resp.is_heartbeat():
                continue
            self._seq_recv = (resp.seq_recv + 1) & 0xFF
            error = resp.error_text()
            if error is not None:
                raise LinkBusError(f"Box error: {error}")
            return resp.payload
        raise LinkBusTimeout(f"No response for opcode {opcode}")

    async def start_rx(self, regs: bytes) -> None:
        """Configure the CC1101 with the given registers and start RX."""
        await self.request(OPCODE_SPI_SET_PARAMS, SPI_SET_PARAMS)
        await self.request(OPCODE_SPI_SET_INTERRUPT, SPI_SET_INTERRUPT)
        await self.request(OPCODE_SPI_TRANSFER, build_rx_transfer(regs))

    async def rearm_rx(self, regs: bytes) -> None:
        """Re-send the RX configuration: SIDLE + SFRX + SRX clears a stalled FIFO."""
        await self.request(OPCODE_SPI_TRANSFER, build_rx_transfer(regs))

    async def read_packet(self, timeout_s: float) -> Packet | None:
        """Return the next box packet, or None when nothing arrives in time."""
        try:
            raw = await self._transport.recv(timeout_s)
        except TimeoutError:
            return None
        try:
            return Packet.deserialise(raw)
        except ValueError:
            _LOGGER.debug("Ignoring malformed datagram (%d bytes)", len(raw))
            return None

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.disconnect()

    def _make_packet(self, opcode: int, payload: bytes, flags: int) -> Packet:
        return Packet(
            seq_send=self._seq_send,
            seq_recv=self._seq_recv,
            opcode=opcode,
            flags=flags,
            payload=payload,
            alt_port=self._transport.alt_port,
        )

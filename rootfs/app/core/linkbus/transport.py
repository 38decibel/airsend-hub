"""Asyncio UDP transport for LinkBus.

The box answers on the source port of our command socket and also pushes RF
data there. A second socket on the declared alt port is bound as well and both
feed a single queue.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket

_LOGGER = logging.getLogger("airsend.linkbus.transport")

DEFAULT_PORT = 33863
DEFAULT_PUSH_PORT = 55207


class _QueueProtocol(asyncio.DatagramProtocol):
    """Feed every received datagram into a shared queue."""

    def __init__(self, queue: asyncio.Queue[bytes]) -> None:
        self._queue = queue

    def datagram_received(self, data: bytes, addr: tuple) -> None:  # noqa: ARG002
        self._queue.put_nowait(data)


class Transport:
    """Dual UDP socket transport (IPv4 or IPv6 with scope id)."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, scope_id: int = 0) -> None:
        self._host = host
        self._port = port
        self._scope_id = scope_id
        self._family = socket.AF_INET
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._cmd: asyncio.DatagramTransport | None = None
        self._push: asyncio.DatagramTransport | None = None
        self.src_port = 0
        self.alt_port = 0

    async def open(self) -> None:
        """Open both sockets."""
        if self._cmd is not None:
            return
        self._family = socket.AF_INET6 if ":" in self._host else socket.AF_INET
        loop = asyncio.get_running_loop()
        self._cmd = await self._bind(loop, 0)
        self.src_port = self._cmd.get_extra_info("sockname")[1]
        try:
            self._push = await self._bind(loop, DEFAULT_PUSH_PORT)
        except OSError:
            _LOGGER.debug("Push port %d busy, using an ephemeral one", DEFAULT_PUSH_PORT)
            self._push = await self._bind(loop, 0)
        self.alt_port = self._push.get_extra_info("sockname")[1]

    async def _bind(self, loop: asyncio.AbstractEventLoop, port: int) -> asyncio.DatagramTransport:
        sock = socket.socket(self._family, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setblocking(False)
        if self._family == socket.AF_INET6:
            sock.bind(("::", port, 0, self._scope_id))
        else:
            sock.bind(("", port))
        transport, _ = await loop.create_datagram_endpoint(lambda: _QueueProtocol(self._queue), sock=sock)
        return transport

    def close(self) -> None:
        """Close both sockets."""
        for transport in (self._cmd, self._push):
            if transport is not None:
                with contextlib.suppress(OSError):
                    transport.close()
        self._cmd = None
        self._push = None

    def send(self, data: bytes) -> None:
        """Send a datagram to the box."""
        if self._cmd is None:
            raise OSError("Transport not open")
        if self._family == socket.AF_INET6:
            self._cmd.sendto(data, (self._host, self._port, 0, self._scope_id))
        else:
            self._cmd.sendto(data, (self._host, self._port))

    async def recv(self, timeout_s: float) -> bytes:
        """Wait for the next datagram. Raises TimeoutError when none arrives."""
        return await asyncio.wait_for(self._queue.get(), timeout=timeout_s)

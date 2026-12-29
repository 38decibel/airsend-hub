"""Raw RF capture jobs.

A capture owns the box exclusively: the bind is stopped, commands are refused,
the CC1101 is configured over LinkBus and bursts are collected. Whatever the
outcome, the bind is restarted at the end.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from core.airsend_client import AirSendClient, AirSendError, BoxConfig
from core.bind_manager import BindManager
from core.capture_store import CaptureStore
from core.linkbus import LinkBusClient
from core.linkbus.cc1101 import describe_registers, is_fixed_packet, parse_registers
from core.linkbus.decoders import DECODER_NAMES, DECODER_NONE, DecodeOptions, decode_burst
from core.linkbus.packet import Packet
from core.linkbus.client import LinkBusError
from core.linkbus.rx import BurstCollector, push_data, split_trailer

_LOGGER = logging.getLogger("airsend.capture")

DEFAULT_DURATION_S = 300.0
MIN_DURATION_S = 5.0
MAX_DURATION_S = 3600.0
DEFAULT_MAX_FRAMES = 50
MAX_MAX_FRAMES = 500
MAX_LABEL_LEN = 60
MAX_BURST_BYTES = 8192
MAX_TOTAL_BYTES = 1_000_000
_POLL_S = 1.0
_RECENT_BURSTS = 5
_RECENT_HEAD_BYTES = 48
_BLOCK_REASON = "A raw RF capture is in progress - commands are temporarily refused"

STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_ERROR = "error"
STATUS_STOPPED = "stopped"


class CaptureBusyError(RuntimeError):
    """A capture is already running."""


@dataclass
class CaptureRequest:
    """Validated parameters of a capture."""

    regs: bytes
    decoder: str = DECODER_NONE
    options: DecodeOptions = field(default_factory=DecodeOptions)
    duration_s: float = DEFAULT_DURATION_S
    max_frames: int = DEFAULT_MAX_FRAMES
    label: str = ""
    box_slug: str | None = None


def parse_request(body: dict) -> CaptureRequest:
    """Validate a start request body (raises ValueError with a readable message)."""
    decoder = str(body.get("decoder", DECODER_NONE))
    if decoder not in DECODER_NAMES:
        raise ValueError(f"unknown decoder: {decoder}")
    try:
        duration = float(body.get("duration_s", DEFAULT_DURATION_S))
        max_frames = int(body.get("max_frames", DEFAULT_MAX_FRAMES))
    except (TypeError, ValueError) as exc:
        raise ValueError("duration_s and max_frames must be numbers") from exc
    if not MIN_DURATION_S <= duration <= MAX_DURATION_S:
        raise ValueError(f"duration_s must be between {MIN_DURATION_S:.0f} and {MAX_DURATION_S:.0f}")
    if not 1 <= max_frames <= MAX_MAX_FRAMES:
        raise ValueError(f"max_frames must be between 1 and {MAX_MAX_FRAMES}")
    return CaptureRequest(
        regs=parse_registers(str(body.get("regs", ""))),
        decoder=decoder,
        options=DecodeOptions.from_dict(body.get("decoder_opts")),
        duration_s=duration,
        max_frames=max_frames,
        label=str(body.get("label", ""))[:MAX_LABEL_LEN],
        box_slug=body.get("box") or None,
    )


@dataclass
class CaptureJob:
    """State of one capture."""

    request: CaptureRequest
    box: BoxConfig
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_mono: float = field(default_factory=time.monotonic)
    ended_at: datetime | None = None
    status: str = STATUS_RUNNING
    stop_reason: str | None = None
    error: str | None = None
    bursts: list[dict] = field(default_factory=list)
    bytes_total: int = 0
    trailer: str = ""
    rearms: int = 0
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def elapsed_s(self) -> float:
        return round(time.monotonic() - self.started_mono, 1)

    @property
    def decoded_count(self) -> int:
        return sum(len(b["decoded"]) for b in self.bursts)

    def summary(self) -> dict:
        """Light description used by status and history lists."""
        freq = describe_registers(self.request.regs).freq_mhz
        return {
            "id": self.id,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "status": self.status,
            "stop_reason": self.stop_reason,
            "error": self.error,
            "box": self.box.slug,
            "label": self.request.label,
            "decoder": self.request.decoder,
            "elapsed_s": self.elapsed_s,
            "duration_s": self.request.duration_s,
            "bursts_count": len(self.bursts),
            "bytes_total": self.bytes_total,
            "decoded_count": self.decoded_count,
            "freq_mhz": freq,
        }

    def to_record(self) -> dict:
        """Full record saved in the history."""
        record = self.summary()
        record["regs"] = self.request.regs.hex()
        record["params"] = describe_registers(self.request.regs).to_dict()
        record["decoder_opts"] = {
            "sync_word": self.request.options.sync_word,
            "after_bytes": self.request.options.after_bytes,
        }
        record["max_frames"] = self.request.max_frames
        record["trailer"] = self.trailer
        record["rearms"] = self.rearms
        record["bursts"] = self.bursts
        return record

    def recent(self) -> list[dict]:
        """Last bursts, truncated, for the live view."""
        return [
            {
                "n": b["n"],
                "t": b["t"],
                "size": b["size"],
                "head_hex": b["hex"][: _RECENT_HEAD_BYTES * 2],
                "decoded": b["decoded"],
            }
            for b in self.bursts[-_RECENT_BURSTS:]
        ]


def link_candidates(box: BoxConfig) -> list[tuple[str, int]]:
    """Return (host, scope_id) pairs to try: IPv4 first, then IPv6 link-local per interface."""
    candidates: list[tuple[str, int]] = []
    if box.ipv4:
        candidates.append((box.ipv4, 0))
    if ":" in box.localip:
        candidates.extend((box.localip, idx) for idx, name in socket.if_nameindex() if name != "lo")
    return candidates


class LinkBusUnreachableError(OSError):
    """No address of the box answered the LinkBus handshake."""


async def open_linkbus(box: BoxConfig) -> LinkBusClient:
    """Connect to the box over LinkBus, trying each candidate address in turn."""
    last_error: OSError | None = None
    for host, scope_id in link_candidates(box):
        client = LinkBusClient(host=host, password=box.password, scope_id=scope_id)
        try:
            await client.connect()
        except OSError as exc:
            last_error = exc
            _LOGGER.debug("LinkBus connect to %s (scope %d) failed: %s", host, scope_id, exc)
            continue
        _LOGGER.info("LinkBus connected to box '%s' via %s", box.name, host)
        return client
    raise LinkBusUnreachableError(f"Cannot reach the box over LinkBus: {last_error or 'no address configured'}")


class CaptureManager:
    """Runs one capture at a time."""

    def __init__(
        self,
        client: AirSendClient,
        bind_manager: BindManager,
        boxes_by_slug: dict[str, BoxConfig],
        store: CaptureStore,
        connector=open_linkbus,
    ) -> None:
        self._client = client
        self._bind_manager = bind_manager
        self._boxes = boxes_by_slug
        self._store = store
        self._connector = connector
        self._job: CaptureJob | None = None
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def status(self) -> dict:
        """Current (or last) capture for UI polling."""
        job = self._job
        if job is None:
            return {"running": False, "job": None}
        data = job.summary()
        data["recent"] = job.recent()
        data["remaining_s"] = max(0.0, round(job.request.duration_s - job.elapsed_s, 1)) if self.running else 0.0
        return {"running": self.running, "job": data}

    def start(self, request: CaptureRequest) -> dict:
        """Start a capture (raises CaptureBusyError / KeyError for an unknown box)."""
        if self.running:
            raise CaptureBusyError("a capture is already running")
        slug = request.box_slug or next(iter(self._boxes))
        box = self._boxes[slug]
        self._job = CaptureJob(request=request, box=box)
        self._task = asyncio.create_task(self._run(self._job), name=f"capture-{self._job.id}")
        return self._job.summary()

    def stop(self) -> bool:
        """Ask the running capture to stop; it finishes and saves what it has."""
        if not self.running or self._job is None:
            return False
        self._job.stop_event.set()
        return True

    async def shutdown(self) -> None:
        """Cancel a running capture (addon stopping) and wait for its cleanup."""
        if self._task is None or self._task.done():
            return
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self, job: CaptureJob) -> None:
        handle = self._bind_manager.get_handle(job.box.slug)
        try:
            self._client.set_exclusive(_BLOCK_REASON)
            if handle is not None:
                await handle.stop()
            await self._capture(job)
            job.status = STATUS_STOPPED if job.stop_reason == "user" else STATUS_DONE
        except asyncio.CancelledError:
            job.status = STATUS_STOPPED
            job.stop_reason = "cancelled"
            raise
        except (OSError, ValueError, AirSendError) as exc:
            _LOGGER.warning("Capture %s failed: %s", job.id, exc)
            job.status = STATUS_ERROR
            job.error = str(exc)
        finally:
            self._client.set_exclusive(None)
            if handle is not None:
                handle.start()
            job.ended_at = datetime.now(UTC)
            await self._persist(job)

    async def _persist(self, job: CaptureJob) -> None:
        try:
            await self._store.save(job.to_record())
        except OSError:
            _LOGGER.exception("Could not save capture %s", job.id)

    async def _capture(self, job: CaptureJob) -> None:
        linkbus = await self._connector(job.box)
        try:
            await linkbus.start_rx(job.request.regs)
            await self._collect(job, linkbus)
        finally:
            await linkbus.disconnect()

    def _stop_reason(self, job: CaptureJob) -> str | None:
        if job.stop_event.is_set():
            return "user"
        if job.elapsed_s >= job.request.duration_s:
            return "duration"
        if len(job.bursts) >= job.request.max_frames:
            return "max_frames"
        if job.bytes_total >= MAX_TOTAL_BYTES:
            return "size_limit"
        return None

    async def _collect(self, job: CaptureJob, linkbus: LinkBusClient) -> None:
        collector = BurstCollector()
        fixed_packet = is_fixed_packet(job.request.regs)
        reason = self._stop_reason(job)
        while reason is None:
            packet = await linkbus.read_packet(_POLL_S)
            finished = self._handle_packet(job, collector, packet, fixed_packet)
            if finished and not fixed_packet:
                await self._rearm(job, linkbus)
            reason = self._stop_reason(job)
        pending = collector.flush()
        if pending is not None:
            self._add_burst(job, pending)
        job.stop_reason = reason

    async def _rearm(self, job: CaptureJob, linkbus: LinkBusClient) -> None:
        """Restart RX after a burst: continuous reception stalls when the FIFO overflows."""
        try:
            await linkbus.rearm_rx(job.request.regs)
            job.rearms += 1
        except LinkBusError as exc:
            _LOGGER.warning("Capture %s: RX re-arm failed: %s", job.id, exc)

    def _handle_packet(
        self, job: CaptureJob, collector: BurstCollector, packet: Packet | None, fixed_packet: bool
    ) -> bool:
        """Feed one packet to the collector; return True when a burst was completed."""
        data = None if packet is None or packet.is_heartbeat() else push_data(packet)
        payload = b""
        if data is not None:
            payload, trailer = split_trailer(data, job.request.regs)
            job.trailer = job.trailer or trailer.hex()
        if payload:
            collector.feed(payload)
            burst = collector.flush() if fixed_packet or collector.size >= MAX_BURST_BYTES else None
        else:
            burst = collector.tick()
        if burst is None:
            return False
        self._add_burst(job, burst)
        return True

    def _add_burst(self, job: CaptureJob, data: bytes) -> None:
        request = job.request
        job.bytes_total += len(data)
        job.bursts.append(
            {
                "n": len(job.bursts) + 1,
                "t": job.elapsed_s,
                "size": len(data),
                "hex": data.hex(),
                "decoded": decode_burst(request.decoder, data, request.options),
            }
        )


__all__ = [
    "CaptureBusyError",
    "CaptureManager",
    "CaptureRequest",
    "link_candidates",
    "open_linkbus",
    "parse_request",
]

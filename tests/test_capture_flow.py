"""LinkBus client against a fake UDP box, capture manager lifecycle, store and REST API."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from api.capture_api import CaptureApi
from core.airsend_client import AirSendError, BoxConfig
from core.capture_manager import (
    CaptureBusyError,
    CaptureManager,
    CaptureRequest,
    parse_request,
)
from core.capture_store import CaptureStore
from core.linkbus import LinkBusClient, LinkBusError
from core.linkbus.cc1101 import BUILTIN_PRESETS
from core.linkbus.decoders import DecodeOptions, crc8
from core.linkbus.packet import Packet

IT_REGS = next(p["regs"] for p in BUILTIN_PRESETS if p["id"] == "it")


def _it_stream() -> bytes:
    data = bytes([0x91, 0x46, 0x15, 0x6A])
    return bytes.fromhex("aaaaaaaa2dd4") + data + bytes([crc8(data), 0xAB]) + b"\x00\x00"


class FakeBox(asyncio.DatagramProtocol):
    """Minimal box: handshake, acks, then pushes RF chunks after the SPI transfer."""

    def __init__(self, burst: bytes, burst_count: int = 1) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.opcodes: list[int] = []
        self._burst = burst
        self._burst_count = burst_count
        self._pusher: asyncio.Task | None = None

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        packet = Packet.deserialise(data)
        self.opcodes.append(packet.opcode)
        if packet.opcode == 0:
            payload = b"LB\x00\x02" + bytes([80, 41]) + b"\x00" * 8
            self._send(Packet(seq_send=0, seq_recv=0, opcode=0, payload=payload), addr)
            return
        self._send(Packet(seq_send=80, seq_recv=(packet.seq_recv + 1) & 0x3F, opcode=packet.opcode), addr)
        if packet.opcode == 293 and len(packet.payload) > 40:
            self._pusher = asyncio.create_task(self._push(addr))

    def _send(self, packet: Packet, addr: tuple) -> None:
        assert self.transport is not None
        self.transport.sendto(packet.serialise(), addr)

    async def _push(self, addr: tuple) -> None:
        for _ in range(self._burst_count):
            meta = b"\x02\x01\x40\x37\x01"
            self._send(Packet(seq_send=80, seq_recv=7, opcode=291, payload=meta + self._burst), addr)
            for _ in range(4):
                await asyncio.sleep(0.05)
                self._send(Packet(seq_send=0, seq_recv=0, opcode=0), addr)


async def _start_box(burst: bytes, burst_count: int = 1) -> tuple[FakeBox, asyncio.DatagramTransport, int]:
    loop = asyncio.get_running_loop()
    box = FakeBox(burst, burst_count)
    transport, _ = await loop.create_datagram_endpoint(lambda: box, local_addr=("127.0.0.1", 0))
    return box, transport, transport.get_extra_info("sockname")[1]


def test_linkbus_client_receives_pushes() -> None:
    async def scenario() -> tuple[bytes, list[int]]:
        box, transport, port = await _start_box(b"\x01\x02\x03")
        try:
            async with LinkBusClient("127.0.0.1", "pw", port=port, timeout_s=2) as client:
                await client.start_rx(bytes.fromhex(IT_REGS))
                packet = await client.read_packet(2)
                assert packet is not None
                assert packet.opcode == 291
                return packet.payload[5:], list(box.opcodes)
        finally:
            transport.close()

    chunk, opcodes = asyncio.run(scenario())
    assert chunk == b"\x01\x02\x03"
    assert opcodes[:5] == [0, 0x1FFF, 290, 291, 293]


def test_linkbus_client_timeout_without_box() -> None:
    async def scenario() -> None:
        client = LinkBusClient("127.0.0.1", port=9, timeout_s=0.2)
        with pytest.raises(LinkBusError):
            await client.connect()

    asyncio.run(scenario())


class FakeHandle:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def stop(self) -> None:
        self._events.append("bind_stop")

    def start(self) -> None:
        self._events.append("bind_start")


class FakeBindManager:
    def __init__(self, events: list[str]) -> None:
        self._handle = FakeHandle(events)

    def get_handle(self, _slug: str) -> FakeHandle:
        return self._handle


class FakeClient:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.reason: str | None = None

    def set_exclusive(self, reason: str | None) -> None:
        self.reason = reason
        self._events.append("blocked" if reason else "unblocked")


def _box(port_ip: str = "127.0.0.1") -> BoxConfig:
    return BoxConfig(name="AIRSEND_TEST", localip="fe80::1", ipv4=port_ip, password="pw")


def _request(duration: float = 20.0, **kw) -> CaptureRequest:
    return CaptureRequest(
        regs=bytes.fromhex(IT_REGS), decoder="it_plus", options=DecodeOptions(), duration_s=duration, **kw
    )


def _manager(tmp_path: Path, events: list[str], connector) -> tuple[CaptureManager, CaptureStore, FakeClient]:
    store = CaptureStore(tmp_path)
    client = FakeClient(events)
    boxes = {"airsend_test": _box()}
    manager = CaptureManager(client, FakeBindManager(events), boxes, store, connector=connector)
    return manager, store, client


def _connector_for(port: int):
    async def connector(box: BoxConfig) -> LinkBusClient:
        client = LinkBusClient(box.ipv4, box.password, port=port, timeout_s=2)
        await client.connect()
        return client

    return connector


def test_capture_lifecycle_decodes_and_restores_bind(tmp_path: Path) -> None:
    async def scenario() -> tuple[list[str], dict]:
        events: list[str] = []
        box, transport, port = await _start_box(_it_stream())
        manager, store, client = _manager(tmp_path, events, _connector_for(port))
        try:
            manager.start(_request(duration=20, max_frames=1))
            with pytest.raises(CaptureBusyError):
                manager.start(_request())
            await asyncio.wait_for(manager._task, 10)
            status = manager.status()
            record = await store.get(status["job"]["id"])
            assert record is not None
            return events, record
        finally:
            transport.close()

    events, record = asyncio.run(scenario())
    assert events == ["blocked", "bind_stop", "unblocked", "bind_start"]
    assert record["status"] == "done"
    assert record["stop_reason"] == "max_frames"
    assert record["bursts_count"] == 1
    decoded = record["bursts"][0]["decoded"][0]
    assert decoded["crc_ok"] is True
    assert decoded["values"]["temperature_c"] == 21.5


def test_user_stop_saves_partial_capture(tmp_path: Path) -> None:
    async def scenario() -> dict:
        events: list[str] = []
        box, transport, port = await _start_box(_it_stream(), burst_count=0)
        manager, store, _ = _manager(tmp_path, events, _connector_for(port))
        try:
            manager.start(_request(duration=60))
            await asyncio.sleep(0.5)
            assert manager.stop() is True
            await asyncio.wait_for(manager._task, 10)
            return await store.get(manager.status()["job"]["id"])
        finally:
            transport.close()

    record = asyncio.run(scenario())
    assert record["status"] == "stopped"
    assert record["stop_reason"] == "user"


def test_connection_error_restores_bind(tmp_path: Path) -> None:
    async def failing(_box: BoxConfig) -> LinkBusClient:
        raise OSError("unreachable")

    async def scenario() -> tuple[list[str], dict]:
        events: list[str] = []
        manager, store, _ = _manager(tmp_path, events, failing)
        manager.start(_request())
        await asyncio.wait_for(manager._task, 5)
        return events, await store.get(manager.status()["job"]["id"])

    events, record = asyncio.run(scenario())
    assert events[-1] == "bind_start"
    assert record["status"] == "error"
    assert "unreachable" in record["error"]


def test_cancellation_is_reraised_and_bind_restored(tmp_path: Path) -> None:
    async def scenario() -> list[str]:
        events: list[str] = []
        box, transport, port = await _start_box(_it_stream(), burst_count=0)
        manager, _, _ = _manager(tmp_path, events, _connector_for(port))
        try:
            manager.start(_request(duration=60))
            await asyncio.sleep(0.5)
            task = manager._task
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return events
        finally:
            transport.close()

    events = asyncio.run(scenario())
    assert events[-1] == "bind_start"
    assert "unblocked" in events


def test_parse_request_validation() -> None:
    good = {"regs": IT_REGS, "decoder": "it_plus", "duration_s": 300, "max_frames": 10}
    assert parse_request(good).duration_s == 300
    for bad in (
        {**good, "regs": "00"},
        {**good, "decoder": "nope"},
        {**good, "duration_s": 1},
        {**good, "duration_s": 99999},
        {**good, "max_frames": 0},
        {**good, "duration_s": "abc"},
    ):
        with pytest.raises(ValueError):
            parse_request(bad)


def test_store_keeps_50_most_recent_and_deletes(tmp_path: Path) -> None:
    async def scenario() -> tuple[int, bool, int]:
        store = CaptureStore(tmp_path, max_captures=3)
        for i in range(5):
            await store.save({"id": f"{i:012x}", "status": "done", "bursts": []})
            await asyncio.sleep(0.01)
        rows = await store.list_summaries()
        deleted = await store.delete(rows[0]["id"])
        missing = await store.delete("../etc/passwd")
        cleared = await store.clear()
        return len(rows), deleted and not missing, cleared

    count, deleted, cleared = asyncio.run(scenario())
    assert count == 3
    assert deleted is True
    assert cleared == 2


def test_presets_roundtrip(tmp_path: Path) -> None:
    async def scenario() -> tuple[dict, bool]:
        store = CaptureStore(tmp_path)
        await store.save_preset("mine", {"regs": IT_REGS})
        listed = await store.list_presets()
        return listed, await store.delete_preset("mine")

    listed, deleted = asyncio.run(scenario())
    assert "mine" in listed
    assert deleted is True


def test_rest_api_end_to_end(tmp_path: Path) -> None:
    async def scenario() -> dict:
        events: list[str] = []
        box, transport, port = await _start_box(_it_stream())
        manager, store, _ = _manager(tmp_path, events, _connector_for(port))
        app = web.Application()
        CaptureApi(manager, store, {"airsend_test": _box()}).attach_to(app)
        out: dict = {}
        async with TestClient(TestServer(app)) as http:
            out["config"] = await (await http.get("/api/capture/config")).json()
            body = {"regs": IT_REGS, "decoder": "it_plus", "duration_s": 20, "max_frames": 1}
            out["bad"] = (await http.post("/api/capture/start", json={**body, "duration_s": 1})).status
            out["start"] = (await http.post("/api/capture/start", json=body)).status
            out["busy"] = (await http.post("/api/capture/start", json=body)).status
            await asyncio.wait_for(manager._task, 10)
            status = await (await http.get("/api/capture/status")).json()
            capture_id = status["job"]["id"]
            out["list"] = await (await http.get("/api/captures")).json()
            out["detail"] = await (await http.get(f"/api/captures/{capture_id}")).json()
            out["export"] = (await http.get(f"/api/captures/{capture_id}/export")).headers["Content-Disposition"]
            compiled = await (await http.post("/api/capture/compile", json={
                "regs": IT_REGS, "freq_mhz": 868.35, "rate_kbaud": 17.241, "deviation_khz": 47.6,
                "bandwidth_khz": 325, "modulation": "2fsk", "sync_word": "2dd4", "sync_mode": 2})).json()
            out["described"] = await (await http.post("/api/capture/describe", json={"regs": compiled["regs"]})).json()
            out["preset"] = (await http.post("/api/capture/presets", json={**body, "name": "mine"})).status
            out["delete"] = (await http.delete(f"/api/captures/{capture_id}")).status
            out["delete_again"] = (await http.delete(f"/api/captures/{capture_id}")).status
        transport.close()
        return out

    out = asyncio.run(scenario())
    assert [p["id"] for p in out["config"]["builtin_presets"]][:2] == ["433", "868"]
    assert out["bad"] == 400
    assert out["start"] == 200
    assert out["busy"] == 409
    assert out["list"][0]["bursts_count"] == 1
    assert out["detail"]["bursts"][0]["decoded"][0]["crc_ok"] is True
    assert "capture-" in out["export"]
    assert out["described"]["params"]["freq_mhz"] == pytest.approx(868.35, abs=0.01)
    assert out["described"]["params"]["sync_word"] == "2dd4"
    assert out["described"]["params"]["sync_mode"] == 2
    assert out["preset"] == 200
    assert out["delete"] == 200
    assert out["delete_again"] == 404


def test_client_exclusive_lock_blocks_transfer() -> None:
    from core.airsend_client import AirSendClient

    async def scenario() -> None:
        client = AirSendClient()
        client.start()
        client.set_exclusive("busy")
        try:
            with pytest.raises(AirSendError, match="busy"):
                await client.transfer(_box(), {"id": 1}, {"notes": []})
            with pytest.raises(AirSendError, match="busy"):
                await client.bind(_box(), "http://x")
        finally:
            await client.close()

    asyncio.run(scenario())


def _push_with_trailer(radio: bytes, regs: bytes) -> bytes:
    """A push as the box sends it: radio bytes followed by an 18-byte register read-back."""
    return radio + bytes.fromhex("026b11076b") + regs[0x0D:0x13] + bytes.fromhex("036bd391026bcf")


def test_continuous_mode_strips_trailer_and_rearms_rx(tmp_path: Path) -> None:
    regs = bytes.fromhex(next(p["regs"] for p in BUILTIN_PRESETS if p["id"] == "868p"))

    async def scenario() -> tuple[FakeBox, dict]:
        events: list[str] = []
        box, transport, port = await _start_box(_push_with_trailer(bytes(range(54)), regs))
        manager, store, _client = _manager(tmp_path, events, _connector_for(port))
        try:
            request = CaptureRequest(regs=regs, decoder="none", options=DecodeOptions(), duration_s=30, max_frames=3)
            manager.start(request)
            await asyncio.wait_for(manager._task, 15)
            record = await store.get(manager.status()["job"]["id"])
            assert record is not None
            return box, record
        finally:
            transport.close()

    box, record = asyncio.run(scenario())
    assert record["bursts_count"] == 3
    assert {burst["size"] for burst in record["bursts"]} == {54}
    assert record["trailer"] == "026b11076b21656a595c00036bd391026bcf"[:10] + regs[0x0D:0x13].hex() + "036bd391026bcf"
    assert record["rearms"] >= 2
    assert box.opcodes.count(293) >= 3


def test_fixed_packet_mode_decodes_hardware_sync_without_rearm(tmp_path: Path) -> None:
    regs = bytes.fromhex(IT_REGS)
    frame = bytes([0x91, 0x46, 0x15, 0x6A])
    frame += bytes([crc8(frame)]) + bytes(5)  # 10-byte fixed packet, sync word already stripped

    async def scenario() -> tuple[FakeBox, dict]:
        events: list[str] = []
        box, transport, port = await _start_box(_push_with_trailer(frame, regs))
        manager, store, _client = _manager(tmp_path, events, _connector_for(port))
        try:
            manager.start(_request(duration=20, max_frames=1))
            await asyncio.wait_for(manager._task, 10)
            record = await store.get(manager.status()["job"]["id"])
            assert record is not None
            return box, record
        finally:
            transport.close()

    box, record = asyncio.run(scenario())
    assert record["bursts"][0]["size"] == 10
    decoded = record["bursts"][0]["decoded"][0]
    assert decoded["polarity"] == "hw_sync"
    assert decoded["values"]["temperature_c"] == 21.5
    assert record["rearms"] == 0
    assert box.opcodes.count(293) == 1

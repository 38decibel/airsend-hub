"""REST routes of the raw RF capture page."""

from __future__ import annotations

import json
import logging
from typing import Any

from aiohttp import web
from core.capture_manager import (
    DEFAULT_DURATION_S,
    DEFAULT_MAX_FRAMES,
    MAX_DURATION_S,
    MAX_MAX_FRAMES,
    MIN_DURATION_S,
    CaptureBusyError,
    CaptureManager,
    parse_request,
)
from core.capture_store import MAX_CAPTURES, MAX_PRESET_NAME_LEN, CaptureStore
from core.linkbus.cc1101 import (
    BUILTIN_PRESETS,
    MODULATIONS,
    REG_NAMES,
    RadioParams,
    compile_registers,
    describe_registers,
    parse_registers,
)
from core.linkbus.decoders import DECODER_NAMES, DEFAULT_AFTER_BYTES, DEFAULT_SYNC_WORD

_LOGGER = logging.getLogger("airsend.capture_api")

_ERR_NOT_FOUND = "capture not found"
_ERR_INVALID_JSON = "invalid JSON body"
_ERR_PRESET_NAME = f"preset name must be 1 to {MAX_PRESET_NAME_LEN} characters"


def _error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"message": message}, status=status)


async def _read_body(request: web.Request) -> dict[str, Any]:
    """Return the JSON object body (raises ValueError when invalid)."""
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(_ERR_INVALID_JSON) from exc
    if not isinstance(body, dict):
        raise ValueError(_ERR_INVALID_JSON)
    return body


def _params_from_body(body: dict) -> RadioParams:
    """Build RadioParams from a request body (raises ValueError)."""
    try:
        return RadioParams(
            freq_mhz=float(body["freq_mhz"]),
            rate_kbaud=float(body["rate_kbaud"]),
            deviation_khz=float(body["deviation_khz"]),
            bandwidth_khz=float(body["bandwidth_khz"]),
            modulation=str(body["modulation"]),
            manchester=bool(body.get("manchester", False)),
            sync_mode=int(body.get("sync_mode", 0)),
            sync_word=int(str(body.get("sync_word", DEFAULT_SYNC_WORD)), 16),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid radio parameters") from exc


def _builtin_presets() -> list[dict]:
    rows = []
    for preset in BUILTIN_PRESETS:
        regs = bytes.fromhex(preset["regs"])
        rows.append(
            {
                "id": preset["id"],
                "builtin": True,
                "regs": preset["regs"],
                "decoder": preset["decoder"],
                "decoder_opts": {"sync_word": DEFAULT_SYNC_WORD, "after_bytes": DEFAULT_AFTER_BYTES},
                "params": describe_registers(regs).to_dict(),
            }
        )
    return rows


class CaptureApi:
    """Capture start/stop/status, history and presets."""

    def __init__(self, manager: CaptureManager, store: CaptureStore, boxes_by_slug: dict) -> None:
        self._manager = manager
        self._store = store
        self._boxes = boxes_by_slug

    def attach_to(self, app: web.Application) -> None:
        """Register all routes (must happen before the static catch-all)."""
        router = app.router
        router.add_get("/api/capture/config", self._handle_config)
        router.add_post("/api/capture/compile", self._handle_compile)
        router.add_post("/api/capture/describe", self._handle_describe)
        router.add_post("/api/capture/start", self._handle_start)
        router.add_post("/api/capture/stop", self._handle_stop)
        router.add_get("/api/capture/status", self._handle_status)
        router.add_post("/api/capture/presets", self._handle_save_preset)
        router.add_post("/api/capture/presets/delete", self._handle_delete_preset)
        router.add_get("/api/captures", self._handle_list)
        router.add_post("/api/captures/clear", self._handle_clear)
        router.add_get("/api/captures/{capture_id}", self._handle_get)
        router.add_get("/api/captures/{capture_id}/export", self._handle_export)
        router.add_delete("/api/captures/{capture_id}", self._handle_delete)

    async def _handle_config(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "builtin_presets": _builtin_presets(),
                "user_presets": await self._store.list_presets(),
                "reg_names": list(REG_NAMES),
                "modulations": list(MODULATIONS),
                "decoders": list(DECODER_NAMES),
                "boxes": [{"slug": slug, "name": box.name} for slug, box in self._boxes.items()],
                "limits": {
                    "default_duration_s": DEFAULT_DURATION_S,
                    "min_duration_s": MIN_DURATION_S,
                    "max_duration_s": MAX_DURATION_S,
                    "default_max_frames": DEFAULT_MAX_FRAMES,
                    "max_max_frames": MAX_MAX_FRAMES,
                    "history_max": MAX_CAPTURES,
                },
            }
        )

    async def _handle_compile(self, request: web.Request) -> web.Response:
        try:
            body = await _read_body(request)
            regs = compile_registers(_params_from_body(body), parse_registers(str(body.get("regs", ""))))
        except ValueError as exc:
            return _error(str(exc))
        return web.json_response({"regs": regs.hex()})

    async def _handle_describe(self, request: web.Request) -> web.Response:
        try:
            body = await _read_body(request)
            params = describe_registers(parse_registers(str(body.get("regs", ""))))
        except ValueError as exc:
            return _error(str(exc))
        return web.json_response({"params": params.to_dict()})

    async def _handle_start(self, request: web.Request) -> web.Response:
        try:
            capture = parse_request(await _read_body(request))
            job = self._manager.start(capture)
        except ValueError as exc:
            return _error(str(exc))
        except KeyError:
            return _error("unknown box", 404)
        except CaptureBusyError as exc:
            return _error(str(exc), 409)
        return web.json_response(job)

    async def _handle_stop(self, _request: web.Request) -> web.Response:
        return web.json_response({"stopping": self._manager.stop()})

    async def _handle_status(self, _request: web.Request) -> web.Response:
        return web.json_response(self._manager.status())

    async def _handle_list(self, _request: web.Request) -> web.Response:
        return web.json_response(await self._store.list_summaries())

    async def _handle_get(self, request: web.Request) -> web.Response:
        capture = await self._store.get(request.match_info["capture_id"])
        if capture is None:
            return _error(_ERR_NOT_FOUND, 404)
        return web.json_response(capture)

    async def _handle_export(self, request: web.Request) -> web.Response:
        capture_id = request.match_info["capture_id"]
        capture = await self._store.get(capture_id)
        if capture is None:
            return _error(_ERR_NOT_FOUND, 404)
        return web.Response(
            text=json.dumps(capture, ensure_ascii=False, indent=2),
            content_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="capture-{capture_id}.json"'},
        )

    async def _handle_delete(self, request: web.Request) -> web.Response:
        deleted = await self._store.delete(request.match_info["capture_id"])
        if not deleted:
            return _error(_ERR_NOT_FOUND, 404)
        return web.json_response({"deleted": True})

    async def _handle_clear(self, _request: web.Request) -> web.Response:
        return web.json_response({"cleared": await self._store.clear()})

    async def _handle_save_preset(self, request: web.Request) -> web.Response:
        try:
            body = await _read_body(request)
            name = str(body.get("name", "")).strip()
            if not 1 <= len(name) <= MAX_PRESET_NAME_LEN:
                raise ValueError(_ERR_PRESET_NAME)
            parsed = parse_request(body)
        except ValueError as exc:
            return _error(str(exc))
        preset = {
            "regs": parsed.regs.hex(),
            "decoder": parsed.decoder,
            "decoder_opts": {
                "sync_word": parsed.options.sync_word,
                "after_bytes": parsed.options.after_bytes,
            },
            "duration_s": parsed.duration_s,
            "max_frames": parsed.max_frames,
            "params": describe_registers(parsed.regs).to_dict(),
        }
        if not await self._store.save_preset(name, preset):
            return _error("too many presets", 409)
        return web.json_response({"name": name, "preset": preset})

    async def _handle_delete_preset(self, request: web.Request) -> web.Response:
        try:
            body = await _read_body(request)
        except ValueError as exc:
            return _error(str(exc))
        deleted = await self._store.delete_preset(str(body.get("name", "")))
        return web.json_response({"deleted": deleted})


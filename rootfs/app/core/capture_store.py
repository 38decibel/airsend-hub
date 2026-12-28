"""On-disk history of raw RF captures and user presets."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from pathlib import Path

_LOGGER = logging.getLogger("airsend.capture_store")

MAX_CAPTURES = 50
MAX_PRESETS = 50
MAX_PRESET_NAME_LEN = 40
_CAPTURE_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_JSON_SUFFIX = ".json"
_SUMMARY_KEYS = (
    "id", "started_at", "ended_at", "status", "stop_reason", "error", "box", "label",
    "decoder", "elapsed_s", "duration_s", "bursts_count", "bytes_total", "decoded_count", "freq_mhz",
)


def _write_json(path: Path, data: object) -> None:
    """Write JSON atomically (temp file then rename)."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> object | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _LOGGER.warning("Unreadable capture file ignored: %s", path)
        return None


def summarize(capture: dict) -> dict:
    """Return the light version of a capture used in history lists."""
    return {key: capture.get(key) for key in _SUMMARY_KEYS}


class CaptureStore:
    """Persist captures (50 most recent) and named presets under the data dir."""

    def __init__(self, base_dir: Path, max_captures: int = MAX_CAPTURES) -> None:
        self._dir = base_dir / "captures"
        self._presets_file = base_dir / "capture_presets.json"
        self._max = max_captures
        self._lock = asyncio.Lock()

    @staticmethod
    def valid_id(capture_id: str) -> bool:
        """Return True when the id is safe to use as a file name."""
        return bool(_CAPTURE_ID_RE.match(capture_id))

    def _path(self, capture_id: str) -> Path:
        return self._dir / f"{capture_id}{_JSON_SUFFIX}"

    def _files_oldest_first(self) -> list[Path]:
        if not self._dir.is_dir():
            return []
        return sorted(self._dir.glob(f"*{_JSON_SUFFIX}"), key=lambda p: p.stat().st_mtime)

    def _save_sync(self, capture: dict) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        _write_json(self._path(capture["id"]), capture)
        files = self._files_oldest_first()
        for old in files[: max(0, len(files) - self._max)]:
            with contextlib.suppress(OSError):
                old.unlink()

    def _list_sync(self) -> list[dict]:
        rows = []
        for path in reversed(self._files_oldest_first()):
            data = _read_json(path)
            if isinstance(data, dict):
                rows.append(summarize(data))
        return rows

    def _delete_sync(self, capture_id: str) -> bool:
        try:
            self._path(capture_id).unlink()
        except FileNotFoundError:
            return False
        return True

    def _clear_sync(self) -> int:
        count = 0
        for path in self._files_oldest_first():
            with contextlib.suppress(OSError):
                path.unlink()
                count += 1
        return count

    async def save(self, capture: dict) -> None:
        """Save a finished capture and prune the history."""
        async with self._lock:
            await asyncio.to_thread(self._save_sync, capture)

    async def list_summaries(self) -> list[dict]:
        """Return summaries, newest first."""
        async with self._lock:
            return await asyncio.to_thread(self._list_sync)

    async def get(self, capture_id: str) -> dict | None:
        """Return the full capture or None."""
        if not self.valid_id(capture_id):
            return None
        data = await asyncio.to_thread(_read_json, self._path(capture_id))
        return data if isinstance(data, dict) else None

    async def delete(self, capture_id: str) -> bool:
        """Delete one capture; return True when it existed."""
        if not self.valid_id(capture_id):
            return False
        async with self._lock:
            return await asyncio.to_thread(self._delete_sync, capture_id)

    async def clear(self) -> int:
        """Delete every capture; return the number removed."""
        async with self._lock:
            return await asyncio.to_thread(self._clear_sync)

    # -- presets ---------------------------------------------------------

    def _presets_sync(self) -> dict:
        data = _read_json(self._presets_file) if self._presets_file.is_file() else None
        return data if isinstance(data, dict) else {}

    async def list_presets(self) -> dict[str, dict]:
        """Return the user presets keyed by name."""
        async with self._lock:
            return await asyncio.to_thread(self._presets_sync)

    def _save_preset_sync(self, name: str, preset: dict) -> bool:
        presets = self._presets_sync()
        if name not in presets and len(presets) >= MAX_PRESETS:
            return False
        presets[name] = preset
        self._presets_file.parent.mkdir(parents=True, exist_ok=True)
        _write_json(self._presets_file, presets)
        return True

    async def save_preset(self, name: str, preset: dict) -> bool:
        """Create or replace a preset; False when the preset limit is reached."""
        async with self._lock:
            return await asyncio.to_thread(self._save_preset_sync, name, preset)

    def _delete_preset_sync(self, name: str) -> bool:
        presets = self._presets_sync()
        if name not in presets:
            return False
        del presets[name]
        _write_json(self._presets_file, presets)
        return True

    async def delete_preset(self, name: str) -> bool:
        """Delete a preset; True when it existed."""
        async with self._lock:
            return await asyncio.to_thread(self._delete_preset_sync, name)

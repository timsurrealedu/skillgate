"""Large-output spill-to-file guard for MCP tool and resource payloads."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any

DEFAULT_MAX_OUTPUT_CHARS = 12_000
MAX_SPILL_FILES = 200
MAX_SPILL_AGE_SECONDS = 7 * 24 * 3600


def _sanitize_segment(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", text).strip("_")
    return (cleaned or "item")[:max_len]


def spill_dir_for(db_path: Path) -> Path:
    """Return the output spill directory next to the SQLite index DB."""
    return db_path.parent / "outputs"


def prune_spill_dir(spill_dir: Path) -> None:
    """Best-effort cleanup of old or excess spill files."""
    try:
        if not spill_dir.is_dir():
            return
        now = time.time()
        entries: list[tuple[float, Path]] = []
        for path in spill_dir.iterdir():
            if not path.is_file():
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if now - mtime > MAX_SPILL_AGE_SECONDS:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            entries.append((mtime, path))

        if len(entries) > MAX_SPILL_FILES:
            entries.sort(key=lambda item: item[0])
            for _, old_path in entries[: len(entries) - MAX_SPILL_FILES]:
                try:
                    old_path.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _extract_raw_view(payload: dict[str, Any]) -> tuple[str, str]:
    """Return (raw_text, file_extension) for sizing and spilling."""
    if "content" in payload:
        blocks = payload.get("content") or []
        if isinstance(blocks, list) and len(blocks) == 1 and isinstance(blocks[0], dict):
            if blocks[0].get("type") == "text" and isinstance(blocks[0].get("text"), str):
                text = blocks[0]["text"]
                sc = payload.get("structuredContent")
                redundant_sc = sc is None or (
                    isinstance(sc, dict) and list(sc.keys()) == ["result"] and sc["result"] == text
                )
                if redundant_sc:
                    ext = ".txt"
                    if text.lstrip().startswith(("{", "[")):
                        try:
                            json.loads(text)
                            ext = ".json"
                        except ValueError:
                            pass
                    return text, ext

    if "contents" in payload:
        items = payload.get("contents") or []
        if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict):
            text = items[0].get("text")
            if isinstance(text, str):
                ext = ".txt"
                if text.lstrip().startswith(("{", "[")):
                    try:
                        json.loads(text)
                        ext = ".json"
                    except ValueError:
                        pass
                return text, ext

    return json.dumps(payload, indent=2, ensure_ascii=False), ".json"


def guard_payload_output(
    payload: dict[str, Any],
    *,
    spill_dir: Path,
    label: str,
    max_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    save_to_file: bool = False,
) -> dict[str, Any]:
    """Spill oversized or explicitly saved payloads to disk and return a compact preview."""
    raw_text, ext = _extract_raw_view(payload)
    total_chars = len(raw_text)

    if not save_to_file and (max_chars <= 0 or total_chars <= max_chars):
        return payload

    spill_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    digest = hashlib.sha256(raw_text.encode("utf-8", errors="replace")).hexdigest()[:8]
    filename = f"{ts}_{_sanitize_segment(label)}_{digest}{ext}"
    out_path = spill_dir / filename
    out_path.write_text(raw_text, encoding="utf-8")
    prune_spill_dir(spill_dir)

    budget = max_chars if max_chars > 0 else DEFAULT_MAX_OUTPUT_CHARS
    head_len = min(2000, max(400, budget // 2))
    tail_len = min(800, max(200, budget // 4))
    preview_head = raw_text[:head_len]
    preview_tail = raw_text[-tail_len:] if total_chars > head_len + tail_len else ""

    summary: dict[str, Any] = {}
    for key in ("server", "tool", "uri", "isError"):
        if key in payload:
            summary[key] = payload[key]

    summary["truncated"] = total_chars > max_chars if max_chars > 0 else False
    summary["saved_path"] = str(out_path)
    summary["total_chars"] = total_chars
    summary["preview_head"] = preview_head
    if preview_tail:
        summary["preview_tail"] = preview_tail
    summary["hint"] = "Full output saved to saved_path. Inspect slices or filter with grep/head/jq."
    return summary

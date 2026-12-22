"""Batched observation masking, persistent decisions and exact retrieval.

Only old text Bash/TaskOutput observations are eligible. File reads, model
reasoning, images, errors, Status and explicit scientific evidence are kept.
Raw transcripts stay intact; archive failures leave requests unchanged.
"""
from __future__ import annotations

from .portable import file_lock
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

PREFIX = "[paperexec archived observation "
PROTECTED = re.compile(
    r"agent_status|traceback|\b(?:error|exception|failed|failure)\b|"
    r"task_spec|paper\.pdf|pdftotext|reproduction.report|metric\.json|run\.sh|"
    r"checkpoint|verified|verification|context-read|\bfinal\s+(?:result|metric|evaluation)", re.I,
)


def _text(content) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list) and all(isinstance(c, dict) and c.get("type") == "text" for c in content):
        return "\n".join(str(c.get("text", "")) for c in content)
    return None


def _atomic(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".working-set-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def rewrite(body: bytes, workspace: Path | None, *, keep: int = 8, minimum: int = 16384):
    stats = {"context_clearing_mode": "working-set-v1", "cleared_results": 0,
             "cleared_chars": 0, "newly_cleared_results": 0, "newly_cleared_chars": 0}
    if workspace is None:
        return body, {**stats, "context_error": "workspace_unavailable"}
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return body, stats
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return body, stats
    uses, results = {}, []
    for message in payload["messages"]:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                uses[block.get("id")] = block
            elif block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                results.append(block)
    latest_task = {}
    for block in results:
        use = uses.get(block["tool_use_id"], {})
        if use.get("name", "").lower() == "taskoutput":
            key = json.dumps(use.get("input", {}).get("task_id"), sort_keys=True)
            latest_task[key] = id(block)
    eligible = []
    for block in results[:-max(1, keep)]:
        use = uses.get(block["tool_use_id"], {})
        if use.get("name", "").lower() not in {"bash", "taskoutput"}:
            continue
        text = _text(block.get("content"))
        if text is None or len(text) < 512 or text.startswith(PREFIX) or block.get("is_error") or id(block) in latest_task.values():
            continue
        if PROTECTED.search(text) or PROTECTED.search(json.dumps(use.get("input", {}))):
            continue
        archive = {"tool_use_id": block["tool_use_id"], "tool": use.get("name"),
                   "input": use.get("input", {}), "content": block.get("content")}
        canonical = json.dumps(archive, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        key = hashlib.sha256(canonical.encode()).hexdigest()
        eligible.append((block, key, archive, len(text)))
    if not eligible:
        return body, stats
    folder = workspace / ".reprostate/context/working-set"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with file_lock(folder / ".lock"):
            state = _json(folder / "decisions.json", {"cleared": {}})
            cleared = state["cleared"]
            pending = [entry for entry in eligible if entry[1] not in cleared]
            pending_chars = sum(e[3] for e in pending)
            stats["pending_candidate_chars"] = pending_chars
            if pending_chars >= max(1, minimum):
                for _, key, archive, chars in pending:
                    _atomic(folder / "objects" / f"{key}.json", archive)
                    cleared[key] = chars
                _atomic(folder / "decisions.json", state)
                stats.update(newly_cleared_results=len(pending), newly_cleared_chars=pending_chars)
            selected = []
            for block, key, archive, chars in eligible:
                if key not in cleared:
                    continue
                if _json(folder / "objects" / f"{key}.json", None) != archive:
                    stats["context_error"] = "archive_missing_or_changed"
                    continue
                selected.append((block, key, chars))
            for block, key, chars in selected:
                block["content"] = (
                    f"{PREFIX}{key}; {chars} chars. Exact original: "
                    f"python3 -m paperexec.cli context-read {key} --max-chars 6000]"
                )
                stats["cleared_results"] += 1
                stats["cleared_chars"] += chars
    except (OSError, ValueError, TypeError, KeyError):
        return body, {**stats, "cleared_results": 0, "cleared_chars": 0, "context_error": "archive_write_failed"}
    if not stats["cleared_results"]:
        return body, stats
    stats["original_request_sha256"] = hashlib.sha256(body).hexdigest()
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(), stats


def retrieve(workspace: Path, key: str, *, offset: int = 0, maximum: int = 6000) -> dict:
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("archive id must be a 64-character SHA-256 digest")
    if offset < 0 or not 1 <= maximum <= 32000:
        raise ValueError("offset must be nonnegative; max-chars must be 1..32000")
    folder = workspace / ".reprostate/context/working-set"
    value = _json(folder / "objects" / f"{key}.json", None)
    if not isinstance(value, dict):
        raise ValueError("archived observation is unavailable")
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if hashlib.sha256(canonical.encode()).hexdigest() != key:
        raise ValueError("archived observation failed its content hash check")
    text = _text(value.get("content"))
    if text is None:
        raise ValueError("unsupported archived observation type")
    with (folder / "retrievals.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"id": key, "offset": offset, "max_chars": maximum}) + "\n")
    return {"id": key, "tool": value["tool"], "input": value["input"], "offset": offset,
            "total_chars": len(text), "next_offset": offset + maximum if offset + maximum < len(text) else None,
            "text": text[offset:offset + maximum]}

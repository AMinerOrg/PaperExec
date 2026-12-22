"""Translate supported host events; never interpret tool success as science success."""
from __future__ import annotations

from dataclasses import dataclass
import json


@dataclass(frozen=True)
class Event:
    host: str
    name: str
    kind: str
    session: str
    cwd: str
    source: str
    tool_id: str
    outcome: str
    response: str
    stop_hook_active: bool
    command: str = ""
    tool: str = ""
    arguments: dict | None = None


def normalize(host: str, payload: dict) -> Event | None:
    if host not in {"claude-code", "codex"}:
        raise ValueError("Unsupported host")
    name = payload.get("hook_event_name")
    kinds = {
        "SessionStart": "session_started", "PostToolUse": "tool_finished",
        "PreCompact": "before_compaction", "Stop": "stop_requested",
        "SessionEnd": "session_ended", "UserPromptSubmit": "user_prompt",
    }
    if host == "claude-code":
        kinds.update(PostToolUseFailure="tool_finished", StopFailure="host_failed", PreToolUse="tool_proposed")
    else:
        kinds.update(Interrupt="interrupted")
    if name not in kinds or not isinstance(payload.get("cwd"), str):
        return None
    session = payload.get("session_id")
    if not isinstance(session, str) or not session:
        return None
    outcome = "unknown"
    response = payload.get("tool_response", payload.get("tool_result"))
    if name == "PostToolUseFailure":
        outcome = "interrupted" if payload.get("is_interrupt") else "failed"
        response = payload.get("error", "")
    elif name == "PostToolUse":
        outcome = "returned"
        if payload.get('is_interrupt') or payload.get('is_error') or payload.get('isError'):
            outcome = 'failed'
        elif isinstance(response, dict):
            code = response.get("exit_code", response.get("exitCode"))
            if isinstance(code, int):
                outcome = "success" if code == 0 else "failed"
            elif response.get("isError") is True:
                outcome = "failed"
    return Event(host, str(name), kinds[name], session, payload["cwd"],
                 str(payload.get("source", "startup")), payload['tool_use_id'] if isinstance(payload.get('tool_use_id'), str) else '',
                 outcome, json.dumps(response, ensure_ascii=False),
                 payload.get("stop_hook_active") is True,
                 str((payload.get("tool_input") or {}).get("command", "")) if isinstance(payload.get("tool_input"), dict) else "",
                 str(payload.get("tool_name", "")), payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {})


def context_response(event: Event, text: str) -> dict:
    # Both currently accept this envelope. Failure event names remain host-specific.
    if event.kind not in {"session_started", "tool_finished", "user_prompt"}:
        raise ValueError("This event cannot inject a state snapshot")
    return {"hookSpecificOutput": {"hookEventName": event.name, "additionalContext": text}}


def continue_response(reason: str) -> dict:
    return {"decision": "block", "reason": reason}

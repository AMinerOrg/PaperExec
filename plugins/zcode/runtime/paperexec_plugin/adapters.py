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
    if host not in {"claude-code", "codex", "zcode"}:
        raise ValueError("Unsupported host")
    name = payload.get("hook_event_name", payload.get("hookEventName"))
    kinds = {
        "SessionStart": "session_started", "PostToolUse": "tool_finished",
        "PreCompact": "before_compaction", "Stop": "stop_requested",
        "SessionEnd": "session_ended", "UserPromptSubmit": "user_prompt",
    }
    if host == "claude-code":
        kinds.update(PostToolUseFailure="tool_finished", StopFailure="host_failed", PreToolUse="tool_proposed")
    elif host == "zcode":
        kinds = {"SessionStart": "session_started", "UserPromptSubmit": "user_prompt",
                 "PostToolUse": "tool_finished", "PostToolUseFailure": "tool_finished", "Stop": "stop_requested"}
    else:
        kinds.update(Interrupt="interrupted")
    if name not in kinds or not isinstance(payload.get("cwd"), str):
        return None
    session = payload.get("session_id", payload.get("sessionId"))
    if not isinstance(session, str) or not session:
        return None
    outcome = "unknown"
    response = payload.get("tool_response", payload.get("tool_result"))
    if host == 'zcode':
        response = None
        preview = payload.get('toolResultPreview')
        if isinstance(preview, str):
            try:
                response = json.loads(preview)
            except ValueError:
                response = preview if payload.get('toolName') == 'Skill' else None
    if name == "PostToolUseFailure":
        outcome = "interrupted" if payload.get("is_interrupt") else "failed"
        response = payload.get("error", payload.get("errorMessage", ""))
    elif name == "PostToolUse":
        outcome = "returned"
        if isinstance(response, dict):
            code = response.get("exit_code", response.get("exitCode"))
            if any(response.get(flag) is True for flag in ('timedOut','cancelled','interrupted','isError')):
                outcome = 'failed'
            elif type(code) is int:
                outcome = "success" if code == 0 else "failed"
            elif response.get("isError") is True:
                outcome = "failed"
    arguments = payload.get('tool_input', payload.get('toolInput'))
    arguments = arguments if isinstance(arguments, dict) else {}
    tool_id = payload.get('tool_use_id', payload.get('toolCallId'))
    return Event(host, str(name), kinds[name], session, payload["cwd"],
                 str(payload.get("source", "startup")), tool_id if isinstance(tool_id, str) else '',
                 outcome, json.dumps(response, ensure_ascii=False),
                 payload.get("stop_hook_active", payload.get('stopHookActive')) is True,
                 str(arguments.get('command', '')), str(payload.get("tool_name", payload.get('toolName',''))), arguments)


def context_response(event: Event, text: str) -> dict:
    # Both currently accept this envelope. Failure event names remain host-specific.
    if event.kind not in {"session_started", "tool_finished", "user_prompt"}:
        raise ValueError("This event cannot inject a state snapshot")
    return {"hookSpecificOutput": {"hookEventName": event.name, "additionalContext": text}}


def continue_response(reason: str) -> dict:
    return {"decision": "block", "reason": reason}

"""Native-session continuity and bounded milestone evidence, without replaying tools."""
from pathlib import Path
import re

from .features import STATE, enabled as has_feature, event, preserve
from .storage import read_json


def session_identity(value, host):
    if not isinstance(value, dict) or value.get("parent_tool_use_id"):
        return None
    if host == "claude-code" and (value.get("type"), value.get("subtype")) == ("system", "init"):
        sid = value.get("session_id")
    elif host == "codex" and value.get("type") == "thread.started":
        sid = value.get("thread_id")
    else:
        return None
    return sid if isinstance(sid, str) and re.fullmatch(r"[0-9a-fA-F-]{36}", sid) else None


def activity(value, host):
    if not isinstance(value, dict):
        return False
    return value.get("type") in ({"assistant", "user", "stream_event"} if host == "claude-code" else
                                  {"turn.started", "item.started", "item.completed", "turn.completed"})


def resume_command(primary, host, prompt, turns, sid):
    from .host_adapter import recovery_command
    if not sid or not re.fullmatch(r"[0-9a-fA-F-]{36}", sid):
        return None
    if host == "claude-code":
        if "--no-session-persistence" in primary:
            return None
        return recovery_command(primary, host, prompt, turns) + ["--resume", sid]
    if "--ephemeral" in primary:
        return None
    # Preserve public model, provider and permission options. Unknown argument
    # forms fall back to the old fresh-session adapter rather than being dropped.
    if len(primary) < 4 or primary[1] != "exec":
        return None
    allowed_flags = {"--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
                     "--dangerously-bypass-hook-trust", "--ignore-user-config", "--ignore-rules"}
    valued = {"-c", "--config", "-m", "--model", "-o", "--output-last-message", "--output-schema", "--enable", "--disable"}
    args = primary[2:-1]
    i = 0
    while i < len(args):
        if args[i] in allowed_flags:
            i += 1
        elif args[i] in valued and i + 1 < len(args):
            i += 2
        else:
            return None
    return [primary[0], "exec", "resume", *args, sid, prompt]


def unavailable(result):
    # Only a local lookup/parse rejection with NO observed generation/tool work
    # may fall back inside this same continuation. API errors are never this case.
    text = result.get("stderr_tail", "").lower()
    return (result.get("exit_code") != 0 and not result.get("timed_out") and not result.get("session_activity")
            and not any(s in text for s in ("api error", "http", "rate_limit", "overloaded", "429", "529"))
            and any(s in text for s in ("no conversation found", "no session found", "session not found",
                                        "failed to load rollout", "failed to parse rollout")))


def preserve_pending(root):
    if not has_feature("evidence_preservation"):
        return
    from paperexec.control import active_job_observations
    for observed in active_job_observations(root):
        rid = observed["run_id"]
        job = read_json(root / ".reprostate/runs" / rid / "job.json", {})
        names = job.get("artifacts", [])
        names = [a if isinstance(a, str) else a.get("path") for a in names]
        names = [n for n in names if isinstance(n, str) and (root / n).is_file()]
        if names:
            preserve(root, {"run_id": rid}, names,
                     note="intermediate declared artifact; producer may still be running; inspect before reuse")


def evidence_handoff(root):
    result = []
    for row in read_json(root / STATE / "preserved.json", [])[-6:]:
        result.append({k: row.get(k) for k in ("run_id", "producer_finished", "returncode", "inputs", "files", "note", "next_command")})
    return {"milestones": result,
            "research_state": [".reprostate/contract.json", ".reprostate/claims.jsonl", ".reprostate/mappings.jsonl",
                               ".reprostate/plugin/protocol-notes.json", ".reprostate/plugin/diagnoses.json"],
            "resume_rule": "Verify current job identity and code/config before attach or checkpoint resume. "
                           "A checkpoint reference alone does not prove optimizer/RNG/data-loader state was saved."}

"""Milestone evidence for resuming an interactive ZCode task."""
import re

from .features import STATE, enabled as has_feature, preserve
from .storage import config, read_json, session_path


def native_resume_argv(root, session):
    if not re.fullmatch(r'sess_[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', session):
        raise ValueError('Expected the exact native ZCode sess_UUID, not the plugin task ID')
    task = config(root)
    marker = read_json(session_path(root, 'zcode', session), {})
    if not (task.get('enabled') and marker.get('active') and marker.get('host') == 'zcode'
            and marker.get('session_id') == session and marker.get('task_id') == task['task_id']):
        raise ValueError('No active binding for that ZCode session in this task; not selecting another session')
    return ['zcode', '--cwd', str(root), '--resume', session]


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

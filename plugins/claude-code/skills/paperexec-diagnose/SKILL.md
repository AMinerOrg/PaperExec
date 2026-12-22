---
name: paperexec-diagnose
description: Diagnose a recorded experiment failure before editing code; capture implementation versions and validate a concrete repair within the existing task budget.
---

Distinguish capacity, deadline, unavailable accelerator, missing data, failed transfer and unconfirmed sandbox release from code defects. Replan resource failures instead of repeating fixes. Never change executor silently. Remote repair must explicitly upload only approved changed files. Do not rerun while an earlier instance has unknown status.

Before editing the failing implementation, capture its current versions with
`diagnose --run run-0003 --implementation loader.py --implementation config.json`.
Inspect the error, change a specific hypothesis in those code/config files, then
use `repair --episode run-0003 --changed loader.py --hypothesis "specific cause" --timeout 60 --artifact check.json -- python check_loader.py`.
The check should exercise the affected link and assert a concrete acceptance
condition. A prose note alone is not a code repair. A successful process still
needs its evidence inspected; a timed-out validation is inconclusive. Two bounded
attempts exhaust this branch's repair allowance, not the whole scientific task.
Preserve independent results and continue useful unaffected work.



Use `python3 "<this-skill-directory>/scripts/paperexec.py"` with the actual installed path and the explicit task `--workspace`. This workflow operates in the current scientific session or an existing continuation; it does not restart the host.

Run `diagnose --run run-0003` for a registered failed experiment. Inspect the earliest relevant error and producing configuration. Distinguish interpreter/dependency failures, data errors, resource exhaustion and numerical faults. A metric differing from the paper is not necessarily a software fault; check its definition and method rather than tuning against the reference answer.

Make a relevant correction, then validate only the affected path:

```text
repair --episode run-0003 --hypothesis "loader used the wrong split column" --changed loader.py --timeout 60 --artifact outputs/check.json -- python check_loader.py
```

The shared episode allows at most two repair validations, each at most 120 seconds and bounded by the remaining phase. Repeated identical hypotheses and code are rejected. A retry's changed error text does not create a fresh episode. Check the recorded exit code and actual output; the ledger command succeeding is not the experiment succeeding. After validation, continue the intended experiment with normal `run`, preserving scientific settings and revalidating affected evidence. When the execution-smoke or protocol tools are available, reuse them for the affected link.

Do not retry a deterministic failure unchanged. For OOM, first identify the allocation and preserve effective scientific settings when adapting execution. For NaNs, inspect inputs, loss and gradients with a fixed small case. For anomalous metrics, trace predictions through preprocessing and reduction. Silence during a healthy long job does not establish failure.

When the episode has no supported next hypothesis, is out of diagnostic allowance, or lacks time for meaningful validation, stop that branch. Record an experiment-scoped blocker for affected claims where appropriate; continue independent work and preserve valid outputs. Do not clear blockers or relabel the same failed branch to reset its allowance. Native shell commands remain native; these workflow bounds are not a new security sandbox. Landing packages existing evidence only.

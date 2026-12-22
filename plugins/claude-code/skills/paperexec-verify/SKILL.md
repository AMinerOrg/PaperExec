---
name: paperexec-verify
description: Check reproduction claims and metric meaning; use when implementing or changing evaluation, resolving units/reduction/split ambiguity, or delivering measured results.
---

Record `--basis "paper location, unit and rationale for tolerance"` with each check. `verify-number` inherits preregistered tolerances. Report post hoc comparisons only as differences, never as preregistered passes. For multiple metrics use `batch FILE` with one `verify-number` per pair; inspect `check.pending_metrics` and resume only unfinished checks. File checks show integrity, not numerical agreement. Minimal experiments, exploration, Pilot calibration and intermediate phase reuse are not formal verification.

Check actual sample counts and hashes against the plan, including controls, split, random seed and protocol. Use the producing execution_claim, never the original claim for reduced artifacts. Report the plan ID, executor, observed resources and duration, original versus actual scale, sampling method, uncertainty, deviations and untested claims. Separate recomputation of predictions from inference or training. Pilot, smoke, repair and proxy results do not validate an original paper number. A matching metric alone cannot establish protocol equivalence.

When a report is requested, write each supported result to it as it becomes
available, with its producer, split, units, and relevant configuration or checkpoint.
Keep partial results if time runs out; identify what remains unmeasured.
During handoff, distinguish completed verified scope, preserved but unverified
artifacts, and report-only delivery. At landing, inspect exact retained artifacts
and finish the report; do not restart training or reread the full paper.



Before first evaluation or a relevant implementation change, align the public
source definition with units, split, preprocessing, reduction order and model
selection in code. Check only applicable fields. Record them using, for example,
`protocol-note --claim C1 --field reduction --source paper.md --locator "Eq. 4" --value "source-defined reduction" --implementation evaluate.py`.
Use real source text and implementation paths, not these placeholder values.

For a genuine ambiguity, derive a tiny expected result independently by hand or
from a cited reference formula. Run the actual implementation on the case, saving
a declared JSON artifact with a list of objects containing `actual`, `expected`,
`abs_tol`, and `reference_reason`. Then use:
`protocol-check --claim C1 --run run-0001 --cases checks.json --source paper.md --locator "Eq. 4" --implementation evaluate.py`.
It verifies finite arithmetic and producing-artifact identity; it cannot certify
that your expected value or interpretation is correct. Do not generate expected
and actual using the same function. Fix the implementation when evidence shows
a mismatch; do not tune the definition to improve a benchmark score. Reuse checks
only while their relevant source, implementation, data/config and artifact match.

Use the route ID on a related check when offered. Check the **actual submitted scalar**, not just a toy example. If a public delivery contract specifies a fraction or percentage, cite it in a `protocol-note --field submission_unit --value fraction` (or `percent`) and add `--submission metric.json --metric-key value` to `protocol-check`. This checks a range, not the meaning of the number. If public units are unspecified, document the ambiguity; do not guess a grader convention or silently convert. For normalized vs physical metrics, record the metric space; when the paper provides an Original control, compare evaluator settings and the control before interpreting a model gap. Reuse existing checks rather than training again for this purpose.



Use `python3 "<this-skill-directory>/scripts/paperexec.py"` with the actual installed path; specify `--workspace /absolute/task/root` when necessary.

For a result attributed to a plugin run, inspect its manifest and logs: did the command finish successfully without timing out, and does its declared output contain this specific result for the intended data and method? Match the artifact path and recorded digest when available (`verify-file --sha256` can check it). A matching digest identifies the file, not what its values mean. If evidence is missing or stale, do not report the result as measured. Cite a recorded failure only with its run and error evidence; if no attempt is documented, say so rather than assigning an exit code.

Report three distinct facts: whether the pipeline ran, whether the approved plan finished with the required outputs, settings and counts, and whether the original claim passed its checks. For a completed alternative, give observed and reference values and their difference when comparable, otherwise state why not. A partial checkpoint, successful process, or successful reduced plan never proves the original result. Do not rerun solely to turn a measured difference into a pass.

Examples of numeric and file checks:

```text
verify-number --claim C1 --metric accuracy --actual 0.817 --expected 0.820 --abs-tol 0.005 --evidence outputs/metrics.json
verify-file --claim C2 --path outputs/figure.png --nonempty
check
```

The numbers above are examples, not targets to reuse. Check each registered metric separately with the exact name from `claim --metric NAME=VALUE`, even when reference values coincide. Only use tolerances supported by the task. `--evidence` must identify a real file inside the task; prose descriptions are not evidence. `--deliver-key` writes an incremental value to `outputs.json` only when that is the requested output format.

The runtime archives stage summaries under `reports/01-` through `reports/04-`. Do not rewrite them or substitute them for requested deliverables. Label partial reports as interim and state the actual scope and remaining gaps. Run `check` after writing or updating the report to record its evidence version.

Read both `passed` (numeric tolerance) and `details.evidence_precheck` (source presence). The inherited numeric CLI can return zero with `passed: true` while `evidence_precheck` is `value_not_found`; that result is not supported by the cited artifact. Require `evidence_precheck: verified` before describing a numeric result as evidence-backed. Even then, inspect provenance and method separately.

`check` validates package presence, profile-specific shapes and state hygiene. Its phase diagnostics do not certify every scientific claim. Numeric/file checks are agent-side self-checks; neither those nor `candidate_complete` mean independent evaluation passed. Report result provenance and any method deviations explicitly.

Preserve requested output paths from the task contract. For benchmark profiles, `deliver --scaffold` creates templates and `deliver` can assemble supported benchmark outputs from the ledger; templates and null values are incomplete results. For a generic task, produce the requested report and artifacts directly.

An unsuccessful run already has a failure record; it does not by itself require a blocker. If an external condition prevents further work on one claim, use `block --scope experiment --claim C1 --reason "specific external condition"` with the affected claim ID. Reserve `block --scope task` for conditions that prevent progress on the whole task. Report the affected scope separately from completed work. A Stop hook can request limited delivery repair; it cannot create missing evidence. Do not fabricate data, change a metric, or weaken requirements to satisfy it. Use `pause` when the user wants plugin feedback disabled without terminating experiments.

For a metric at risk of being misinterpreted, query `protocol-note --claim C1`. Notes track the version of the cited task file and implementation; changed inputs invalidate their applicability. Inspect units, split, reduction axes/order, sampling and checkpoint selection as relevant. A tiny hand-computable metric example can resolve a real ambiguity; do not add all checks to every task. Reuse unchanged checks and consult the source selectively. A numerical match or a surprisingly good result does not establish faithful reproduction. Do not change units or definitions to improve an evaluator score.

Use `preserve` for a measured result after checking its producing run and protocol; include code/config inputs. The retained history never replaces task deliverables automatically, and null values are not evidence of recovered science. During landing, use `handoff` and retained artifacts to finish the report and public delivery checks without starting experiments. Distinguish new verified results, preserved partial results and report-only delivery; independent evaluation decides validity.

---
name: paperexec-task-contract
description: Start or resume a scientific code-reproduction task with explicit requested outputs, claims, and durable evidence. Use for paper, figure, table, or experiment reproduction; ordinary coding and architecture discussion do not need task activation.
---

Record the requested claim scope, evidence kind (recompute, inference, training or evaluation), deadline, data cap, selected executor and allowed compromises in the contract. Studio settings are binding. Without settings use auto: prefer full coverage of the selected goal, not necessarily the entire paper. A time limit alone is not consent to change protocol. Explicit full means stop if infeasible. Never spend money, change model, upload private inputs or substitute an easier claim without separate permission. Count setup, transfer, verification and reporting in the total time.

For materials-only requests use paperexec-acquire without activation. For a reproduction in an empty or incomplete workspace, register or resume first as described below, then use paperexec-acquire to resolve the requested title, paper or repository and obtain missing inputs. Read the actual paper and use its workspace-relative path in the contract. Do not equate acquisition with scientific evidence.

For an additional goal requested in chat, append a new `claim` to the active task, map it and plan it without overwriting prior goals. Include repeatable `--metric NAME=VALUE` only for known paper references. Preregister justified `--tolerance NAME=ABS` or `--relative-tolerance NAME=FRACTION` on that same claim before running. Omit unknown values; never pick tolerances from observed results. Registration does not start execution.

After minimal registration and reading the relevant paper, choose the next
workflow by the current uncertainty: repo-map for unknown entry points;
paperexec-plan before costly downloads or formal runs; experiment for a ready plan; verify before implementing or changing
evaluation; diagnose for a recorded failure. Load only the relevant skill.
`route --workspace /absolute/task/root` uses existing records without model calls.
Do not reread all skills at each step or treat a missing registration as evidence
that no work has happened. Register relevant native-tool work as needed.



Activate only when carrying out the user's scientific task. For analysis or a design discussion, explain the approach without creating a task.

Use `python3 "<this-skill-directory>/scripts/paperexec.py"` as the CLI below; resolve the directory from this skill's actual installed path. The script carries its own runtime; no package install or provider configuration is needed. All commands accept `--workspace /absolute/task/root` after the subcommand.

The host session must run from the task root or a subdirectory with no intervening Git/worktree boundary. Hooks discover the task from the host event's working directory. Passing a different `--workspace` to the CLI does not redirect host events or activate that other task; explain this and use a host session rooted at the intended task.

1. At explicit task activation, first run `register` for minimal execution identity; this does not require reading the paper or inventing scientific goals. The optional launcher already performs this step before its first model call. For a newly registered task, `init --objective "requested objective" --output reproduction-report.md` may add user-provided scope; it preserves the registration ID and keeps the scientific contract in draft. Repeat `--output` for requested deliverables. Use `--benchmark paperbench` (or another named profile) only when explicitly selected; pass the same public contract when registering and initializing. Generic tasks do not infer a benchmark from filenames.
   Named benchmarks require the caller's public JSON delivery contract via `--delivery-contract /path/to/contract.json` or `PAPEREXEC_PLUGIN_DELIVERY_CONTRACT`. The plugin does not define dataset filenames or receive private evaluator answers. Preserve caller-supplied requirements; ordinary generic tasks can use `--output` without a dataset contract.
2. For an existing plugin task, run `resume`. It restores session feedback; it does not rerun experiments or clear blockers. When an input is corrected, keep the old run records. If a new run is needed and no blocker applies, retry only the affected work with the corrected input. Do not delete a blocker or create a new claim or workspace to bypass it. An existing non-plugin `.reprostate` is not automatically adopted; explain the conflict and use a separate task workspace if appropriate.
3. Read the paper and relevant task documents, then record scientific scope with `contract --success "observable condition" --constraint "given constraint" --document task.md --ready`. Add claims using `claim --id C1 --description "requested result" --type execution` (or `scalar`, `table`, `figure`, etc.). Do not invent targets, evidence requirements or tolerances before understanding the paper.

For complex quoting, `init --spec task.json` accepts `{"objective":"Fit log(X)^2","outputs":["report.md"]}`. Append a requested deliverable with `contract --output results.json` instead of reinitializing. For multiple goals use `batch steps.json --validate`, then `batch steps.json`, e.g. `[{"command":"claim","id":"C1","description":"Fit the slope","type":"scalar"}]`. Validation checks syntax, not task state; after a partial failure resume only the unexecuted steps.

The init/resume result contains an activation receipt. The next host tool hook binds this conversation to the task and injects a compact state snapshot. Other conversations in the same repository remain inactive until they resume the task. Use `doctor` to inspect bindings and observed push counts; these do not prove that the model used the information.

Continue with the repository-map or experiment workflow as needed. Use an explicit workspace from nested repositories. `pause` disables plugin feedback for this task, without terminating jobs; `resume` re-enables it in the calling session. Normal host permissions and user intent continue to apply.

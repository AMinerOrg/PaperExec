---
name: paperexec-experiment
description: Execute scientific experiments; use before a costly untested path, for background training and evidence reuse, and after a validated repair.
---

### Budgeted execution

Use `run --probe` for small diagnostics (10 s default, 30 s per call maximum; check the separate remaining allowance). Use `run --explore --claim ID --purpose "question"` for metered investigation, never as calibration or verification. For a representative Pilot, bind the script and critical configuration with repeated `--pilot-input PATH`; recalibrate after changes. Prefer `--background` when `background_recommended` or expected duration is at least 30 s; wait for the job then attach. Do not repeatedly poll or relaunch on disconnect. Managed pip setup extends prior package pins and import checks in a new environment. Use `--rebuild-env` only after reviewing a replacement dependency set.

For a reusable phase declare versioned `plan --cost-input` files, emit `PAPEREXEC_PHASE` with a declared artifact, and use `run --reuse-phase RUN:NAME` on the same plan with the unchanged artifact path as a command input (also `--upload` remotely). This never replaces a formal result. For SSH use only approved local uploads, fresh artifact names and the chosen interpreter. Never manage sandbox leases or switch to direct shell access on SSH.

Match the approved settings to the actual command and loaded inputs. Custom `--setting` values document the plan, not command-line substitutions. Where supported, declare a new JSON summary artifact containing `actual_settings` (a flat object with matching parameter names) read from the running experiment, alongside sample counts. Do not copy planned values into observations, guess missing values, or include secrets. Investigate `settings_invalid` or `settings_mismatch` and replan before verification. A proxy or changed protocol can verify only its derived claim, even with all samples.

For sample-based work prefer `--artifact predictions.jsonl --predictions predictions.jsonl` with unique `sample_id` and non-null `prediction` per valid unit, or `status` failed/skipped. Alternatively declare a new JSON result file with integer `valid_samples`, `failed_samples`, `skipped_samples`, and `processed_samples` (sum of all three), or emit one final `PAPEREXEC_COUNTS ` line followed by this JSON. Count independent paired units, not method calls. Never synthesize actual counts from command limits. Inspect `completion` after run/attach, and report unknown or inconsistent counts instead of claiming coverage.

When `planned_epochs` or `planned_batch` is set pass `@epochs` or `@batch` as separate arguments. Verify actual configuration from logs or artifacts. An approved parameter change validates only the derived claim.

For a ready local block plan, use one new aggregate `--artifact all.jsonl --predictions all.jsonl` and a command implementing `--offset @offset --limit @samples --seed @seed --output @output`. Each block must emit exactly one unique prediction per independent unit, without per-block count markers. The wrapper publishes combined predictions after reaching the authorized minimum. On interruption inspect checkpoints, then use `--resume-blocks` with the same command, plan and unchanged inputs while budget remains. This is not training checkpoint recovery. Never use observed accuracy to choose a stopping point.

Use the exact Studio CLI prefix when supplied. Reuse the current ready plan. If missing, not ready or materially outdated, use paperexec-plan before expensive downloads or formal execution. Do not replan an unchanged approved version or approve it yourself. Pilot runs are not formal evidence.

Use `sample --plan PLAN_ID --input data.jsonl --output subset.jsonl --stratum label` for independent JSONL units only. Use the same subset for every control. Run `run --plan PLAN_ID --claim C1 --artifact metrics.json -- python evaluate.py subset.jsonl` or supply a supported limit as `--limit "@samples" --seed "@seed"`. Record actual counts, split, sample hash and limitations in the result. Verify only the returned execution_claim. Do not bypass the plan by omitting claims.

For OpenSandbox use `sandbox status`, `sandbox health`, and when authorized `sandbox probe`. Use `run --setup` for dependency installation only. Use `--upload` per approved local file, `--material` per registered remote dataset/model, and `--artifact` per new output. Work relative to the task directory. Prefer `--background` and attach. Studio automatically retains successful instances for 10 idle minutes; outside Studio use `--keep-sandbox` for successive steps. After expiry reacquire missing remote materials and restore dependencies. On failure inspect partial results, never treat them as verified. Run `sandbox finish` after delivery to release the instance and revoke upload grants. Do not fall back to local execution, send secrets, or retry an unconfirmed remote run.

At an actual milestone, keep a durable versioned checkpoint and measured results;
use `preserve` to register their source/config and the exact next command. If exact
training continuation requires optimizer, scheduler, RNG or loader state, save
that state through the training code as well. A model weight file or path alone
does not establish resumability. Local waits also retain bounded declared
intermediate artifacts; these remain unverified until inspected.

After a session failure, inspect `handoff` and current process identity. Reattach
to surviving jobs before considering a restart. The opted-in launcher may resume
the recorded host session, or use a fresh session when it cannot be loaded. Never
replay the last mutating command without checking its effects. All phases retain
the original deadline; interactive plugin use alone does not restart the host.



Before expensive execution, inspect the mapped path and reuse unchanged evidence.
If a save/load/evaluate/output link is uncertain, test just that link using a real
batch or the beginning of the actual run. `smoke-check` records evidence from a
producing run; it does not itself execute the loop. Do not add a mandatory test
suite or spend the probe budget merely to populate records.

When creating or changing an evaluator, first use
`route --stage evaluation --input evaluate.py --workspace /absolute/task/root`
and load paperexec-verify. For a failed run, load paperexec-diagnose before editing.
After a successful repair probe, continue the intended experiment using `run`;
do not place a full training schedule inside the short repair timeout.



For scripts you control, read optional `REPRO_SAVE_AFTER_SECONDS` and `REPRO_COMPUTE_SECONDS` as durations from process start. Check elapsed monotonic time between batches. Save atomic checkpoints and metrics before the hard cutoff. Never claim full completion based on a partial checkpoint.

For a registered long computation, use `run --background`, then
`wait run-0001 --seconds 60 --workspace /absolute/task/root` when the next useful
action depends on its completion. Set the host tool timeout above the wait.
This command waits locally, finalizes a finished job once, and returns only new
bounded log text. Repeat a bounded wait when needed; do independent work when it
is useful. Immediate `true`, `echo`, repeated `date`, or unchanged `tail` calls
do not wait and cause extra model calls. Neither silence nor elapsed ETA is a
reason to kill healthy training. The original deadline still applies.

If the host already launched a background task, do not launch it a second time just to register it. `jobs` distinguishes plugin run IDs from observed native handles. Use the host's existing completion notification for a native handle, not plugin `wait` or `attach`. If no native handle is exposed, prefer the plugin runner for the next experiment. An initialized workspace alone is not a registered experimental process.



Use `python3 "<this-skill-directory>/scripts/paperexec.py"` with the installed path and the actual task workspace. Choose the cheapest run that resolves the uncertainty. Register material experiments and preserve failed attempts. In Studio, use `materials analyze` and `acquire` rather than experiment runs for inputs.

Inspect `environment DIR` before acquisition. Only OpenSandbox supports `--select auto` for image selection. Review Python constraints, lock files, accelerator needs and non-pip dependencies. Detection is not authorization to execute a build. After preflight, prepare a complete reviewed list of plain package requirements. Use `run --setup --check-import MODULE -- python -m pip install -r requirements.txt` (add `--upload requirements.txt` before `--` remotely). Repeat `--check-import` for mandatory imports. Use `--env-mode isolated` for strict isolation. Every new setup replaces the binding only after verification. Python commands automatically use the verified environment; `--task-env` requires one. Verify minimal data load separately. Never count setup as evidence.

On SSH, if no verified binding exists, use `environment --resolve --upload requirements.txt --check-import MODULE` with reviewed requirements and repeat the import flag for essential modules. Compatible packages are verified and bound without installation, even without ensurepip. Only missing/conflicting requirements need isolation. Use `environment --diagnose` after a prerequisite changes; never cycle setup modes, change system packages or retry identical failures. If remote downloads stall, consider ABI-compatible local Linux wheels with `--offline` and an explicit `--upload` per wheel. If manual repair is necessary, block the affected scope and wait for recovery.

Check `facts` before replanning: inspect active jobs, `plans[].next_action` and existing artifacts. Reuse the approved plan with `run --claim ID --plan current`. If pipeline feasibility is uncertain and no equivalent evidence exists, try a metered minimal experiment: `run --spec tiny.json -- python3 evaluate.py @samples`. Example spec: `{"claim":"C1","artifacts":["tiny-result.json"],"workload":{"samples":2},"mve_metrics":["score"]}`. Require fresh JSON with `valid_samples` and finite named metrics, then inspect `completion.mve_passed`. This is exploration, not calibration or evidence. For formal runs omit `mve_metrics` and match the approved workload. Keep uploads explicit. Declare primary and auxiliary counts separately for controls; a top-level literal `REPRO_WORKLOAD` dictionary in a Python entry script is checked before execution.

For a scalar from a declared prerequisite, prefer `claim --bind-result scale=C1:results/fit.json:scale` then pass `--scale @input:scale` in Pilot and formal commands. Stop on missing or changed evidence; never silently fall back to a paper value or a script default.

On expiry inspect `environment`, then `run --setup --restore-env` (remote: also `--upload environment/packages-IDENT.json` using the actual snapshot and retain the sandbox). Restore is a separate bounded setup, not part of the experiment. Check for version drift, reacquire expired remote inputs, and do not release a live instance to switch images without preserving work. For example, replace these claim IDs, paths and bounds:

```text
run --claim C1 --purpose "evaluate trained model" --artifact outputs/metrics.json --timeout 120 -- python evaluate.py
run --claim C1 --purpose "train requested configuration" --resource gpu --artifact outputs/checkpoint.pt --background --timeout 7200 -- python train.py
```

Follow the background receipt's `next` command with its actual ID. Use `attach RUN_ID --kill` only for an explicit decision to stop that registered experiment. Silence does not imply a failed training run. Do not promise a stopped session will wake itself or a sandbox will keep detached processes. A successful ledger operation does not imply a successful experiment: inspect `returncode`, `timed_out`, artifacts, configuration and scope. `--propagate-exit` propagates the experiment exit code. Revise the hypothesis before retrying. Use the existing budget; do not extend it for monitoring or verification.

When a long computation's feasibility is unclear, `facts` returns caller-supplied remaining phase/total time and observed progress for registered jobs. Reuse real training observations; do not start an extra timing run merely to populate it. ETA requires repeated explicit step/epoch observations; unknown means unknown. It excludes future evaluation, saving and setup. Use actual recorded evaluation durations separately. These are observations, not a directive to stop, shorten the paper's protocol or increase the budget. M can convey materially changed facts; with M off the command remains available. Do not repeatedly poll unchanged facts.

For an untested expensive path, check only uncertain links: a real data batch, forward/backward, save/load, evaluator or requested output. Prefer the first real run. A read-only foreground diagnostic can use `run --probe --timeout 10 --probe-input probe.py --probe-input config.json -- python probe.py`. Include all inputs. This opts into reuse of a successful matching check for 15 minutes, not reuse of experimental results. Omit `--probe-input` for mutable dependencies. Remote reuse requires a verified binding and uploaded inputs. Probes are capped at 30 seconds each and share up to 2% of the time budget (at most 300 seconds). Never run trial workloads outside the runtime or label training/evaluation as diagnostics.

Use `--require-package NAME` for mandatory distributions in the task snapshot. Report stable IDs; put notes outside those fields. A new declared JSON output can supplement `actual_settings` through `metadata.actual_settings`; a field can be `{"value":"fp32","note":"measurement note"}`. Do not edit evidence after execution. Conflicting sources are not a correction. Save each phase before moving on and flush `PAPEREXEC_PHASE` records as described in paperexec-plan. If a later phase fails, inspect the saved artifact, verify its identity and resume when supported, rather than repeating all work.

For instrumented scripts, read `REPRO_PHASE_SECONDS` as a JSON map of estimates, not an authorization. Emit `PAPEREXEC_PROGRESS {"phase":"train","completed":5,"total":20,"seconds":10}` with cumulative elapsed phase seconds. `facts` reports available time after allowance for unfinished stages and saving. At risk, save evidence and report limitations. Never change fixed counts or methods to chase a score.

Record the actual producing run with `smoke-check --run run-0001 --input train.py --input config.json --covers save load evaluate output`. Include all relevant code/config/data-version manifests. Query the same arguments without `--run` to reuse unchanged evidence. Coverage is your assertion; a successful process alone does not prove the loop or science correct. Large or mutable artifacts may prevent reuse.

If a link fails, preserve the failure and repair the affected link in the current session. Use the diagnosis skill when available for nontrivial failures; ordinary debugging remains available without it. Revalidate the changed link before an expensive rerun. No new hypothesis or insufficient budget ends that repair branch, not unrelated work. A skipped or failed probe is not a passed check.

Completed registered runs automatically retain bounded copies of declared artifacts with producer status, including failed runs; no snapshot is certified scientifically valid. At an actual milestone, `preserve --run run-0002 --artifact results.json --artifact checkpoint.pt --input train.py --input config.json --note "step 42000; validation split" --next-command "python evaluate.py --checkpoint checkpoint.pt"` also records an intermediate producer. Keep metric units, split, seed, checkpoint step and deviations in the actual result/config, not just prose. Large checkpoints remain in place with metadata only; use existing durable checkpoint paths rather than repeatedly copying them. Immutable small-file copies preserve older evidence when a working file is overwritten. Do not select a checkpoint using test feedback unless the protocol permits it.

Before continuing after a failure, `handoff` gives recent runs, active job identities and retained result references. Inspect those exact artifacts; avoid rereading the paper or exploring CLI installation paths unless a concrete gap requires it. Reattach to surviving work instead of duplicating it. Saving evidence and completing the research are different outcomes.

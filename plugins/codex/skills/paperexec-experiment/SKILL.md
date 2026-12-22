---
name: paperexec-experiment
description: Execute scientific experiments; use before a costly untested path, for background training and evidence reuse, and after a validated repair.
---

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



For a registered long computation, use `run --background`, then
`wait run-0001 --seconds 60 --workspace /absolute/task/root` when the next useful
action depends on its completion. Set the host tool timeout above the wait.
This command waits locally, finalizes a finished job once, and returns only new
bounded log text. Repeat a bounded wait when needed; do independent work when it
is useful. Immediate `true`, `echo`, repeated `date`, or unchanged `tail` calls
do not wait and cause extra model calls. Neither silence nor elapsed ETA is a
reason to kill healthy training. The original deadline still applies.

If Codex `exec_command` already returned a running session ID, keep that exact ID. Do independent work or use `write_stdin` with empty `chars` on that session for incremental output and exit. Do not relaunch it, start another watcher, infer a PID, or pass a Codex session ID to plugin `wait`/`attach`. The plugin hook sees completed shell output, not that live handle. Prefer the plugin runner for new experiments requiring durable run/artifact records. An initialized workspace alone is not a registered experiment.



Use `python3 "<this-skill-directory>/scripts/paperexec.py"` with the installed path and the actual task workspace. Choose the cheapest run that resolves the uncertainty. Register material experiments and preserve failed attempts. For example, replace these claim IDs, paths and bounds:

```text
run --claim C1 --purpose "evaluate trained model" --artifact outputs/metrics.json --timeout 120 -- python evaluate.py
run --claim C1 --purpose "train requested configuration" --resource gpu --artifact outputs/checkpoint.pt --background --timeout 7200 -- python train.py
```

Follow the background receipt's `next` command with its actual ID. Use `attach RUN_ID --kill` only for an explicit decision to stop that registered experiment. Silence does not imply a failed training run. Do not promise a stopped session will wake itself or a sandbox will keep detached processes. A successful ledger operation does not imply a successful experiment: inspect `returncode`, `timed_out`, artifacts, configuration and scope. `--propagate-exit` propagates the experiment exit code. Revise the hypothesis before retrying. Use the existing budget; do not extend it for monitoring or verification.

When a long computation's feasibility is unclear, `facts` returns caller-supplied remaining phase/total time and observed progress for registered jobs. Reuse real training observations; do not start an extra timing run merely to populate it. ETA requires repeated explicit step/epoch observations; unknown means unknown. It excludes future evaluation, saving and setup. Use actual recorded evaluation durations separately. These are observations, not a directive to stop, shorten the paper's protocol or increase the budget. M can convey materially changed facts; with M off the command remains available. Do not repeatedly poll unchanged facts.

For an untested expensive path, establish the smallest relevant execution loop before committing its full cost. Select only uncertain links: a real data batch, forward/backward, save/load, evaluator and requested output. Reuse the first real run where possible. An optional extra foreground probe can use `run --probe --timeout 60 ...`; these probes share at most min(2% of the caller's total time, 300s). Ordinary experiments and necessary repairs remain within the original task budget. This is not a mandatory test suite.

Record the actual producing run with `smoke-check --run run-0001 --input train.py --input config.json --covers save load evaluate output`. Include all relevant code/config/data-version manifests. Query the same arguments without `--run` to reuse unchanged evidence. Coverage is your assertion; a successful process alone does not prove the loop or science correct. Large or mutable artifacts may prevent reuse.

If a link fails, preserve the failure and repair the affected link in the current session. Use the diagnosis skill when available for nontrivial failures; ordinary debugging remains available without it. Revalidate the changed link before an expensive rerun. No new hypothesis or insufficient budget ends that repair branch, not unrelated work. A skipped or failed probe is not a passed check.

Completed registered runs automatically retain bounded copies of declared artifacts with producer status, including failed runs; no snapshot is certified scientifically valid. At an actual milestone, `preserve --run run-0002 --artifact results.json --artifact checkpoint.pt --input train.py --input config.json --note "step 42000; validation split" --next-command "python evaluate.py --checkpoint checkpoint.pt"` also records an intermediate producer. Keep metric units, split, seed, checkpoint step and deviations in the actual result/config, not just prose. Large checkpoints remain in place with metadata only; use existing durable checkpoint paths rather than repeatedly copying them. Immutable small-file copies preserve older evidence when a working file is overwritten. Do not select a checkpoint using test feedback unless the protocol permits it.

Before continuing after a failure, `handoff` gives recent runs, active job identities and retained result references. Inspect those exact artifacts; avoid rereading the paper or exploring CLI installation paths unless a concrete gap requires it. Reattach to surviving work instead of duplicating it. Saving evidence and completing the research are different outcomes.

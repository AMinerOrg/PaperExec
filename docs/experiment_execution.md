# Experiment execution

English | [简体中文](experiment_execution_CN.md)

This guide covers the **Claude Code distribution and [Studio](../studio/README.md)**. Other hosts may not offer the same execution options. For a short walkthrough, see [First run](../README.md#first-run).

## Choose an environment

Studio runs locally by default after you attach a workspace. Open **Environment** to choose where experiments run. Model service, tool permissions, execution location, and reproduction policy are separate settings. Switching affects future turns only. Running jobs do not move, and remote failures never trigger local execution.

| Option | Best for | Permissions and files |
|---|---|---|
| Local | Small checks, existing hardware | Your local account; files stay in the workspace |
| SSH | An existing Linux research server | Remote account permissions, no sandbox isolation; files persist |
| OpenSandbox | Temporary isolation, reusable environments | Requires a trusted service; retrieve outputs before release |

**Resource readings are not quotas.** Check CPU, memory, disk, and GPU on the target. Detecting a GPU does not mean PyTorch in that Python environment can use it. For `--requires-gpu`, verify acceleration in the experiment environment. Specific CUDA operations may still require a trial run.

### Local

Select **Local** and refresh the resource check. Run reviewed code only in trusted workspaces. Studio dependencies are not the paper's dependencies. Use a task environment rather than installing research packages into Studio or system Python.

### SSH server

1. Choose **SSH** and select a local alias or add a Linux server (remote Python 3.9+). Verify the host fingerprint through a trusted channel and confirm the host in `~/.ssh/known_hosts` from a terminal. Studio reads a subset of explicit SSH settings, not proxy or jump commands.
2. Prefer OpenSSH keys or SSH Agent. Enter passwords only in Studio's dedicated field. Passwords aren't saved. Interactive second factors aren't supported. Reauthenticate after 30 minutes of inactivity or closing Studio.
3. Optionally specify an absolute Python path in advanced settings. The default remote parent is `~/paperexec/tasks`. Use a real absolute Linux path or a path starting with `~/`, without symlinks or `..`. **Create and open** makes a directory immediately.
4. **Test connection** checks resources and directory permissions without starting an experiment. Apply afterward or choose **Test and apply**. Retest after a path change. Old data does not move. Copy the actual directory from **Experiments → Run details**.

Acquire inputs locally, then upload approved files. SSH does not support sandbox snapshots, remote material references, mixed-environment scheduling, or adaptive blocks. After a disconnect, reauthenticate with the original settings and check the existing job before resubmitting. The server user manages cleanup after jobs stop and outputs return. Keep shared caches that are still in use.

### OpenSandbox

Activate the Studio virtual environment at the repository root. Replace the placeholder with a trusted administrator-provided `host:port` without scheme, path, or credentials. Configure it **before** starting Studio or the plugin host:

```bash
python -m pip install -r studio/requirements-sandbox.txt
export PAPEREXEC_SANDBOX_DOMAIN='sandbox.example.invalid:8080'
python studio.py
```

In PowerShell replace the second line with `$env:PAPEREXEC_SANDBOX_DOMAIN = 'sandbox.example.invalid:8080'`. No sandbox connection is made without an endpoint.

- **Credentials:** Configure a dedicated sandbox key, not a model key. After validation it is stored in plaintext in `~/.paperexec/opensandbox.key`. Restrict access to your account. The connection uses HTTP and the service may log commands and files. Use a trusted network and only non-sensitive materials approved for transfer.
- **Validation:** An online service does not prove the key works. **Test and apply** creates a temporary instance, checks the built-in script's result (`45`), and releases it without uploading workspace files. Studio caches success for five minutes. If release is unconfirmed, check the instance before retrying.
- **Cleanup:** Studio can reuse a healthy instance for ten idle minutes. In the standalone CLI, request `--keep-sandbox`. Retrieve files first. `sandbox release` releases only the instance; `sandbox finish` also revokes upload approval. Unretrieved, nonpersistent files will be lost.
- **Optional deployment:** Operators can prepare [images and snapshots](../sandbox/images/README.md). `PAPEREXEC_CACHE_VOLUME` is for a preauthorized volume dedicated to public inputs, not private files or Python packages.

## Inputs and transfers

Inspect local files before searching by title, arXiv ID, or public repository URL. Confirm ambiguous sources. Searching doesn't download files, and preparing materials alone doesn't start a reproduction task. For reproduction, register or resume first and assess requirements before fetching full repositories, models, or large files.

`materials/manifest.json` tracks sources, versions, relative paths, sizes, SHA-256 hashes, status, and related targets. Existing files stay in place. Downloads go under `materials/` and do not run automatically. Repository snapshots pin a commit and omit Git history, submodule contents, and LFS objects. Run `materials check` before reuse. Missing or changed required inputs block the affected experiment.

| Operation | Default scope |
|---|---|
| Standalone CLI acquisition | 100 MiB per item, 500 MiB total |
| Studio acquisition | Shared automatic allowance of 10% of free workspace disk space, bounded to 1 MiB–4 GiB; destination space is checked separately |
| OpenSandbox upload | Ordinary files: 100 MiB each, 500 MiB combined; up to 100 items per batch. Registered datasets or models with matching size and hash may reach 100 GiB per file. |
| SSH retrieval | Declare new outputs with `--artifact`, up to 100 MiB each |

- Use public HTTPS URLs without tokens, signatures, or restricted content. Approving an overage applies to that file only. Unknown sizes, models, paid resources, and substitute sources need separate approval. Hitting a download limit doesn't justify reducing the sample. OpenSandbox can route public downloads through either machine; `--location local` prevents remote relay.
- Declare remote files individually with `--upload` or supply a relative-path array such as `["data/test.csv"]` via `--upload-list inputs.json`. No directories or globs. Pin versions with `plan --input-list inputs.json` and replan after changes.
- **Allow for this task** is specific to the workspace, task, and destination. It lasts up to 24 hours and can be revoked in Overview. It covers reviewed lists, managed scripts, configurations, dependency lists, and public files acquired by the plugin, not the entire workspace. External changes or unknown sources require review.

## Planning and budgets

For example: “Compare the paper's method and baseline in 30 minutes. Keep the official split and metrics. If the full protocol won't fit, propose a paired sample and wait for approval.” Set the enforced cumulative time limit separately in Studio's **Reproduction settings**.

- **Smart plan** prefers the original scale. Request an exact count, cap, or percentage. Review data, methods, scale, estimates, and changes in **Overview → Experiment settings**. Approval covers that plan version only, not tool or file permissions.
- **Full experiment** means the original scale for selected targets, not every experiment in the paper. If resources are insufficient, execution pauses. You may approve a feasible reduction for this run only. A runtime error doesn't trigger automatic reduction. Resolve insufficient fixed costs, minimum sample requirements, or indivisible downloads first.
- **Studio** counts compute time across pilots, formal runs, failures, and retries, including preparation inside experiment scripts. Chat, approvals, standalone acquisition, `run --setup`, and report writing don't count. Changing the limit doesn't reset usage or affect running jobs.
- **Standalone CLI** `--budget-seconds` sets an end-to-end deadline. Replanning doesn't extend it. Only use `--new-budget` for a new window explicitly requested by the user. All applicable limits must be met.

| Requested scale | CLI options |
|---|---|
| Automatic / original | `--scale auto` / `--scale original` |
| Exactly 1,000 or stop | `--scale exact --scale-value 1000` |
| At most 1,000 | `--scale cap --scale-value 1000` |
| 10% of the original, rounded down | `--scale percent --scale-value 10` |

Standalone `--strategy auto` asks first, `full` forbids reductions, and `reduced` permits automatic sample reduction. Choose `--minimum` on scientific grounds. The technical minimum is not a statistical justification. `plan --preflight` is an estimate, not a formal plan.

## CLI examples

**Inputs:** Run these independent Bash commands from the repository root. Set `workspace` to an existing directory. Use `python` instead of `python3` on Windows if appropriate. Only `acquire paper` downloads the paper.

```bash
cli="$PWD/plugins/claude-code/scripts/paperexec.py"
workspace="/path/to/paper"
python3 "$cli" materials inspect --workspace "$workspace"
python3 "$cli" acquire search "MMLU-Pro" --workspace "$workspace"
python3 "$cli" acquire discover https://github.com/TIGER-AI-Lab/MMLU-Pro --workspace "$workspace"
python3 "$cli" acquire paper 2406.01574v6 --workspace "$workspace"
python3 "$cli" materials check --workspace "$workspace"
```

Register an existing paper with `materials register paper.pdf --kind paper`, pin a repository with `acquire repository URL --ref COMMIT`, or get a single file with `acquire file URL --kind predictions`. Append `--workspace "$workspace"` when running from the checkout.

**Experiment:** Keep the variables above. This example assumes a new workspace with `data.jsonl` and `evaluate.py`, which reads a subset and writes `metrics.json`. Replace the example throughput, protocol, and scale. For an existing task, use `resume` rather than registering it again.

```bash
cd "$workspace" || exit 1
python3 "$cli" register
python3 "$cli" claim --id C1 --description 'Compare accuracy' --type scalar
python3 "$cli" sandbox local
python3 "$cli" plan --claim C1 --samples 10000 --methods 2 --minimum 400 --budget-seconds 1800 --setup-seconds 480 --reserve-seconds 120 --rate 2 --protocol 'Paired, official test split'
```

Only for `needs_approval`, the user should review the proposal and run `python3 "$cli" approve-plan PLAN_ID`. Replace `PLAN_ID` and `RUN_ID` with actual IDs. For this reduced plan, run with the original target `C1` and verify against the returned `execution_claim`. Built-in sampling expects independent units, one per JSONL line (≤100 MiB). Both methods use the same subset stratified by `label`.

```bash
python3 "$cli" sample --plan PLAN_ID --input data.jsonl --output subset.jsonl --stratum label
python3 "$cli" run --plan PLAN_ID --claim C1 --artifact metrics.json --background -- python3 evaluate.py subset.jsonl
python3 "$cli" attach RUN_ID --wait 10
```

For remote work, use the same `--executor` for planning, pilots, and formal runs. Declare uploads before the `--` command separator. This example grants no remote permissions.

## Verification and recovery

1. Check `facts`, `jobs`, and `.reprostate/runs/` for the original run before retrying after a disconnect. Use `attach RUN_ID --kill` to stop a specific background job. Retry confirmed failures with new output paths. Recovered `outputs/<run_id>/partial/` files are diagnostic only.
2. Check actual valid counts, splits, methods, seeds, and units. Planned counts are not completed counts. Register tolerances in advance. `verify-number` and `verify-file` check unchanged outputs from successful runs. Post hoc tolerances are comparisons only. File presence cannot replace a numerical check.
3. Report reduced, substituted, or adjusted experiments separately, not as full reproductions. Review stage summaries in `reports/` and document actual coverage, discrepancies, and evidence paths in `reproduction-report.md`.

<details>
<summary>Advanced: dependencies, shared experiments, adaptive blocks, and checkpoints</summary>

- **Dependencies:** Inspect with `environment .`. After review, run `run --setup --check-import numpy -- python -m pip install -r requirements.txt`, substituting the actual module. Prefer trusted wheels. `--offline` prevents package index fallback, not network access. On SSH, `environment --diagnose` checks capabilities and `environment --resolve --upload requirements.txt --check-import numpy` prefers compatible existing Python. Read-only binding is not OS isolation.
- **Restore:** Managed runs starting with `python`, `python3`, or `python.exe` automatically use the bound task environment. `environment/packages-*.json` records versions, not package files, models, or data. After instance expiry, use `run --setup --restore-env` and explicitly upload the matching manifest. Review platform or version drift.
- **Shared runs:** Map outputs with `--goal-output A=results.json:accuracy --goal-output B=results.json:loss` and pass each `--claim` at runtime. Use `--work-unit fixed --fixed-seconds 30` for fixed work instead of inventing counts. Supply per-unit JSONL with `--predictions` or report `valid_samples`, `failed_samples`, and `skipped_samples` in a new JSON artifact.
- **Blocks:** Only supported for compatible local and OpenSandbox scripts. Fix seed and order, implement `@offset`, `@samples`, `@seed`, and `@output`, and approve the range first. `--resume-blocks` is local only. Remote blocks cannot resume across instances. Parallel environments require user review and confirmation of `schedule` from the standalone CLI, not Studio.
- **Training:** Pin inputs with `--cost-input`. The script must save full state, read `@resume`, and write `@checkpoint`. Declare `--checkpoint step1.chk --artifact step1.chk`. Resume with matching plan, command, and inputs, a new output name, and an explicit upload of the recovered checkpoint for remote runs. Unsaved progress cannot be restored.

</details>

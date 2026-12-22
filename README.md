# PaperExec · Research Paper Reproduction Plugin

English | [简体中文](README_CN.md) · [GitHub](https://github.com/AMinerOrg/PaperExec) · v0.0.1

PaperExec is a plugin for **Claude Code, Codex CLI, and ZCode** that helps you reproduce research results. It also offers an optional local web interface, [Studio](#install-and-start-studio).

Describe the result you want to reproduce. The assistant collects the paper and code, checks the evaluation method, then plans and runs experiments. The report identifies failed steps and links measured values to commands, logs, and raw outputs. The plugin uses your host's model, sign-in, and permissions. You provide the local or remote compute.

**Before citing a result:** The assistant can misread a metric, and the plugin has no independent evaluator. Passing a delivery check does not verify a paper's findings. Check the data split and metric units against the paper, and check the reported values against the raw output.

Technical report (PDF): not yet published.

**Contents:** [Install a host](#install-a-host) · [Install the plugin](#install-the-plugin) · [Uninstall the plugin](#uninstall-the-plugin) · [Install and start Studio](#install-and-start-studio) · [First run](#first-run) · [Inputs and outputs](#inputs-and-outputs) · [Benchmarks](#benchmarks) · [More guides](#more-guides) · [Roadmap](#roadmap) · [Citation](#citation)

## Install a host

Already use one of the three hosts? Skip to [Install the plugin](#install-the-plugin). Otherwise, choose one below. The two CLI commands use npm. If you don't have npm, install the LTS version of [Node.js](https://nodejs.org/en/download) first. ZCode does not require Node.js.

**Claude Code**

```bash
npm install -g @anthropic-ai/claude-code@latest
claude --version
```

**Codex CLI**

```bash
npm install -g @openai/codex@latest
codex --version
```

**ZCode:** Install the desktop app from the [official download page](https://zcode.z.ai/en/docs/install). On Windows, you can open your local paper directory directly in the app.

## Install the plugin

**Requirement:** `python3` in the host session must be Python 3.10 or later. If installation succeeds but the plugin reports an older version, run the plugin's `doctor` command inside the host session to see the interpreter path and version. This requirement applies to the plugin, not to the Python environment used by the paper's experiments.

If you already have a local copy of PaperExec, open a terminal in the directory containing `install.py` and skip to the table. Otherwise, clone the repository using the commands for your system.

**Linux / macOS**

```bash
git clone https://github.com/AMinerOrg/PaperExec.git && cd PaperExec
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/AMinerOrg/PaperExec.git
if ($LASTEXITCODE -eq 0) { Set-Location PaperExec }
```

Choose the row for your host. The plugin appears in the host as `paperexec`.

| Host | Install | Verify the installation |
|---|---|---|
| Claude Code | `python3 install.py claude` | Run `claude plugin list` and look for `paperexec@paperexec`. |
| Codex CLI | `python3 install.py codex` | Start a new `codex` session. Look for `paperexec-task-contract` in `/skills`, then review and trust the hooks in `/hooks`. |
| ZCode desktop | `python3 install.py zcode` | Enter the paper directory. User-level CLI hooks are optional and not required for the desktop app. Review workspace hooks under **Settings → Hooks → Workspace**, then start a new session. |
| ZCode CLI | `python3 install.py zcode --cli-hooks --workspace "paper directory"` | Start `zcode` in that directory and ask the assistant to run the plugin's `register` or `resume` as a standalone command. After an experiment, `python3 .zcode/skills/paperexec-task-contract/scripts/paperexec.py doctor` shows the bound session and its `push_count`. |

**ZCode CLI feedback is opt-in.** CLI 0.15.2 ignores workspace hooks. `--cli-hooks` authorizes the installer to register the five bundled hooks in `~/.zcode/cli/config.json`. It does not copy commands from the paper workspace or turn on disabled user hooks. Hooks added by the installer provide feedback only for registered paper tasks. Interactive installation offers this choice after showing the paths. Use `--workspace "paper directory"` without `--cli-hooks` to run experiments and inspect results without changing user settings.

Once installed, [try the plugin](#first-run) in your **paper directory**. If you used the ZCode workspace installer, keep the local copy of the plugin: the workspace links to its skills. The marketplace method below is an alternative, not an additional step.

<details>
<summary>Alternative: Install from GitHub without cloning the repository yourself</summary>

For this method, use the GitHub repository name (`AMinerOrg/PaperExec`), not its full URL. For either CLI, run the commands from your paper directory so the host opens there.

**Claude Code:** Install `paperexec` from the repository's plugin marketplace, then open Claude Code.

```bash
claude plugin install paperexec --marketplace AMinerOrg/PaperExec && claude
```

Windows (PowerShell):

```powershell
claude plugin install paperexec --marketplace AMinerOrg/PaperExec
if ($LASTEXITCODE -eq 0) { claude }
```

**Codex CLI:** Register the repository as a marketplace, install `paperexec@paperexec`, then open Codex.

```bash
codex plugin marketplace add AMinerOrg/PaperExec && \
  codex plugin add paperexec@paperexec && codex
```

Windows (PowerShell):

```powershell
codex plugin marketplace add AMinerOrg/PaperExec
if ($LASTEXITCODE -eq 0) { codex plugin add paperexec@paperexec; if ($LASTEXITCODE -eq 0) { codex } }
```

**ZCode:** Open your paper project in the desktop app. Go to **Plugin Marketplace → Add → Add plugin marketplace**, enter `AMinerOrg/PaperExec`, and verify the source before confirming. In the **Personal** section, find `paperexec`, install and enable it, then start a new session. ZCode uses its [third-party marketplace](https://zcode.z.ai/en/docs/plugin), not a terminal command. If you run experiments over SSH, follow the [remote development guide](https://zcode.z.ai/en/docs/remote-development) to sync the plugin to the remote workspace.

</details>

### Uninstall the plugin

<details>
<summary>Show uninstall instructions</summary>

**Uninstalling does not delete your paper or experiment outputs. The run records in `.reprostate/` are also preserved.** Use the column that matches how you installed the plugin. For a local installation, run the command from the original plugin repository directory.

| Host | Installed from a local copy | Installed from a marketplace |
|---|---|---|
| Claude Code | `python3 install.py claude --remove` | `claude plugin uninstall paperexec@paperexec` |
| Codex CLI | `python3 install.py codex --remove` | `codex plugin remove paperexec@paperexec` |
| ZCode | `python3 install.py zcode --remove`, then enter the original paper directory when prompted. | Select **Uninstall** on the plugin card. |

For ZCode CLI, `python3 install.py zcode --remove --workspace "original paper directory"` unregisters that workspace; `--cli-hooks` is not needed. Use the same plugin checkout. Other registered workspaces keep their feedback. Removing the last registration removes only unchanged user hooks added by the installer, leaving pre-existing entries and other settings intact.

To remove the marketplace itself as well, run `claude plugin marketplace remove paperexec` or `codex plugin marketplace remove paperexec` for the corresponding host.

</details>

## Install and start Studio

PaperExec Studio is an optional local web interface for Claude Code only. Manage workspaces, resume CLI tasks, read experiment logs, check metrics, and preview reports. CLI users can skip Studio. Studio loads the plugin from this checkout, so no separate plugin installation is needed.

We recommend Python 3.12, Node.js 22.12+, and npm. Run the commands below from the repository root (the directory containing `studio.py`). The local Python service serves the frontend, so you don't need a separate development server. Before chatting, sign in to Claude Code or configure API access.

**Windows (PowerShell):**

```powershell
py -3.12 -m venv .studio-venv
.\.studio-venv\Scripts\python.exe -m pip install -r studio/requirements.txt
npm.cmd --prefix studio/frontend ci
npm.cmd --prefix studio/frontend run build
.\start-studio.cmd
```

On subsequent runs, double-click `start-studio.cmd`.

**Linux / macOS:**

```bash
./start-studio.sh --setup
./start-studio.sh
```

Run the first command only to install or update Studio. After that, use the second command or double-click `start-studio.command` on macOS.

Open the URL printed in the terminal (usually `http://127.0.0.1:8765`; Studio chooses another port if needed). Keep the terminal open and press `Ctrl+C` to stop the service. See the [Studio guide](studio/README.md) for more options and troubleshooting.

## First run

Create a workspace outside the plugin checkout. Open it in your host or select it in Studio. Studio runs locally by default. You can also use OpenSandbox or a remote Linux server over SSH. See [Experiment execution](docs/experiment_execution.md).

**1. Collect inputs.** Give the assistant a title, arXiv ID, or public GitHub URL, or supply your own files. Keep credentials and restricted materials out of chat.

> Collect the paper and authors' code for arXiv:2406.01574v6. Check the sources and list available datasets. Don't download models or run experiments yet.

**2. Specify the experiment and budget.** Ask to review the plan first if you prefer.

> Check the Psychology accuracy for Llama-3-70B-Instruct in Table 2. Verify the split and scoring method, record commands, logs, and raw metrics, and write a reproduction report. If the original protocol won't fit in 30 minutes, propose a smaller study and wait for my approval.

**3. Check the result.** Follow `reproduction-report.md` back to the raw metrics and run records. After an interruption, check background jobs before resuming in the same workspace to avoid duplicate runs.

**Optional: [Score MMLU-Pro on a CPU](examples/mmlu-pro/README.md).** Expect **574/818 (70.2%)** from the authors' published predictions. No GPU, model download, or new inference is needed.

## Inputs and outputs

| Workspace files | What to look for |
|---|---|
| Paper, code, and data | Inputs you supply or acquire as needed. Names vary by project. |
| `reproduction-report.md` | Measurements, differences from the paper, and failures |
| `outputs/metrics.json` | Raw metrics in the example. For other experiments, follow the report. |
| `.reprostate/runs/run-*/` | `manifest.json` records the command, exit code, and artifacts. Check `stdout.log` and `stderr.log` for errors. |

## Benchmarks

**Setup:** We compared each host with and without PaperExec. The baseline is the host alone. All runs used GLM-5.3, with two runs per paper per condition. A dash (—) means no result is reported for that host and benchmark. API costs are estimates based on recorded usage and official API pricing, not actual bills. They exclude compute costs such as GPU time. If you use a Coding Plan, actual spending depends on the subscription price, quota, and usage.

Costs are in CNY, with USD equivalents in parentheses using the [December 8, 2026 exchange rate](https://api.frankfurter.dev/v1/2026-12-08?base=USD&symbols=CNY) of 6.6735 CNY per USD, rounded to the nearest cent.

### ReplicationBench

[ReplicationBench](https://github.com/Christine8888/replicationbench-release) asks the assistant to reproduce specific numerical results from a paper and its data. We used 10 astrophysics papers. **Task accuracy ↑** is the fraction of subtasks within tolerance of their reference values, calculated per paper and then averaged over papers and runs. It is not the percentage of papers fully reproduced.

| Metric | Claude Code baseline | Claude Code + plugin | ZCode baseline | ZCode + plugin |
|---|---:|---:|---:|---:|
| **Task accuracy ↑** | **44.67%** | **51.64%** | **33.58%** | **45.19%** |
| Normal exits (papers) | 8.5/10 | 10/10 | 6/10 | 8.5/10 |
| Successful deliveries (papers) | 8.5/10 | 9.5/10 | 6/10 | 8.5/10 |
| Total runtime | 11h30m | 11h24m | 8h54m | 8h22m |
| Total input tokens (M) | 261.41 | 220.03 | 114.84 | 133.26 |
| Of which: cache-read tokens (M) | 257.85 | 216.12 | 112.09 | 130.87 |
| Total output tokens (M) | 1.88 | 2.10 | 1.66 | 1.50 |
| Estimated total API cost | 596.80 ($89.43) | 522.30 ($78.26) | 292.76 ($43.87) | 323.02 ($48.40) |

### AUTOREPRODUCE / ReproduceBench

[ReproduceBench, from AUTOREPRODUCE](https://github.com/AI9Stars/AutoReproduce), compares a reproduced metric with the paper's reference value. We used eight machine learning papers. **PerfGap ↓** measures the relative gap between the two values: the closer to zero, the closer the result is to the reference. It is not an accuracy score.

| Metric | Claude Code baseline | Claude Code + plugin | ZCode baseline | ZCode + plugin |
|---|---:|---:|---:|---:|
| **PerfGap ↓** (after aligning TDGNN units) | **30.00%** | **8.26%** | — | — |
| Normal exits (papers) | 7/8 | 8/8 | — | — |
| Successful deliveries (papers) | 7/8 | 8/8 | — | — |
| Total runtime | 27h32m | 27h12m | — | — |
| Total input tokens (M) | 1526.13 | 553.31 | — | — |
| Of which: cache-read tokens (M) | 1522.35 | 549.21 | — | — |
| Total output tokens (M) | 1.57 | 1.13 | — | — |
| Estimated total API cost | 3118.92 ($467.36) | 1162.74 ($174.23) | — | — |

The table reports PerfGap after expressing TDGNN's percentage and decimal values in the same units. The unadjusted means were **42.37% (baseline)** and **20.60% (with the plugin)**.

**Notes for both tables:** A *normal exit* means the host finished normally. A *successful delivery* means all required files were present and passed the delivery checks. Neither establishes that the numerical result was correct. Paper counts, runtime, token counts, and costs are means over two rounds. Within each round, total runtime is the sum of individual task times. Total input tokens include cache reads (M = million). Where usage records are incomplete, token counts and costs are lower bounds.

## More guides

- [Studio guide](studio/README.md): workspaces, conversations, experiment monitoring, and troubleshooting.
- [Experiment execution](docs/experiment_execution.md): environments, inputs, budgets, verification, and CLI examples.
- [Scientific images](sandbox/images/README.md): build, verify, and clean up snapshots and Docker images.

## Roadmap

- [x] Add a web interface for viewing progress, experiment logs, and reports.
- [x] Support local, OpenSandbox, and SSH execution in Studio.
- [ ] Add Codex and ZCode support to Studio.
- [ ] Evaluate PaperExec on more reproduction benchmarks and language models, and report both result quality and cost.
- [ ] Add reproduction skills for specific research fields, including bioinformatics.

## Citation

If you use PaperExec in your research, cite the repository URL and include the release version or Git commit hash you used. This lets others find the same implementation.

For the 0.0.1 release, use this software citation:

```bibtex
@software{paperexec,
  title   = {PaperExec},
  version = {0.0.1},
  url     = {https://github.com/AMinerOrg/PaperExec}
}
```

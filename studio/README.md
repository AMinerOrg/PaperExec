# PaperExec Studio

English | [简体中文](README_CN.md)

Manage paper workspaces, Claude Code conversations, and experiments in a browser. Studio uses the Claude Code bundled with the Claude Agent SDK and the plugin in this checkout. You don't need a separate plugin installation or frontend development server. For CLI use, see [Install the plugin](../README.md#install-the-plugin).

## Install and start

Use Python 3.12 (minimum 3.10), Node.js 22.12+, and npm. Run these commands from the **repository root**, next to `studio.py`. Conversations use your Claude user settings and existing sign-in or API configuration by default. Model calls may incur charges.

### Windows (PowerShell)

```powershell
py -3.12 -m venv .studio-venv
.\.studio-venv\Scripts\python.exe -m pip install -r studio/requirements.txt
npm.cmd --prefix studio/frontend ci
npm.cmd --prefix studio/frontend run build
.\start-studio.cmd
```

After setup, double-click `start-studio.cmd`. To pass options, use `.\.studio-venv\Scripts\python.exe studio.py --port 0` instead.

### Linux and macOS

```bash
./start-studio.sh --setup
./start-studio.sh
```

Use `--setup` only to install or update. It creates or reuses `.studio-venv`, installs dependencies, and builds the frontend. Normal startup downloads nothing. On macOS you can also double-click `start-studio.command` in Finder. Headless Linux skips automatic browser opening.

### Connecting and stopping

Open the URL printed in the terminal. Studio looks for a free port starting at `http://127.0.0.1:8765`. Keep the terminal open and press `Ctrl+C` to stop the service. Check and stop unwanted background experiments separately first.

| Launch option | Purpose |
|---|---|
| `--port 0` / `--port 8766` | Ask the OS for a port / require this port and exit if busy |
| `--no-browser` | Don't open a browser automatically |
| `--data-dir "directory"` | Store Studio conversations here without changing paper workspaces |

## First reproduction

1. Choose **New chat → Select workspace** and pick a paper directory outside the checkout. For an existing task, select the directory containing `.reprostate`. Selection only previews records; it doesn't start experiments.
2. Choose **Collect inputs** and supply a title, arXiv ID, or public repository URL. You can also supply files directly or try the [MMLU-Pro scoring example](../examples/mmlu-pro/README.md).
3. Choose where to run under **Environment**. In **Reproduction settings**, select **Smart plan** or **Full experiment** and optionally set a cumulative compute budget. Specify the table, method, and metric to check.
4. Review inputs, scale, estimates, and changes in **Overview → Experiment settings**. **Approve and continue** starts a new turn in this chat. Tool, download, and upload permissions are separate.
5. Read logs in **Experiments**, compare results, references, and tolerances in **Verification**, and open stage summaries and `reproduction-report.md` in **Artifacts**. Passing these checks is not independent validation of the paper.

## Choose an environment

| Environment | How it works |
|---|---|
| Local (default) | Uses local Python and hardware without OS-level isolation. |
| SSH | Choose an alias or add a Linux server. Verify the host fingerprint, interpreter, and remote directory before **Test and apply**. Files persist. |
| OpenSandbox | Install the optional SDK and configure the endpoint and sandbox credentials. **Test and apply** creates and releases a temporary instance. Retrieve outputs before release. |

Switching affects subsequent turns, not running jobs. GPU inventory and PyTorch acceleration in the selected Python are separate checks. Apple Silicon shares memory between CPU and GPU. macOS estimates available memory from free and inactive pages and reports unknown if detection fails. MPS availability does not imply CUDA compatibility.

For remote setup, permissions, budgets, and recovery, see [Experiment execution](../docs/experiment_execution.md).

## Manage conversations and experiments

- **Discussion** disables tools and the plugin. Messages still go to the model service. Attaching a workspace keeps the visible history but starts a new Claude context. Only one Studio chat per workspace can run a turn at a time.
- **Resume task** in the original directory and send the request. `resume` restores task feedback without importing CLI chat history or rerunning experiments. If binding fails, ask the assistant to run `doctor`.
- **Interruptions:** Closing the tab doesn't stop the turn. The square stop button stops only the conversation. Stop individual jobs by ID in **Experiments**. After a disconnect, check runs and unconfirmed operations before resuming.
- **Archive and delete:** Archiving is reversible. Removing a workspace hides it and archives its chats. Deleting a chat permanently removes its Studio messages but not Claude history, files, or experiment records. These actions don't stop jobs.

## Data and permissions

Studio stores conversations in `~/.paperexec-studio/studio.db` by default. Use `--data-dir` to select an empty directory or one containing a compatible PaperExec database. Studio refuses to overwrite an incompatible database. Back up the database with Studio stopped before moving it. Experiment records stay in the workspace's `.reprostate/`.

Open only trusted directories: authorized tools can edit files and run code. Studio listens on loopback only. Don't expose it publicly or share it as a multi-user service.

Under **Agent and model service**, select a model or a custom Anthropic-compatible service. Use trusted HTTPS or loopback HTTP only. Custom model keys stay in memory; enter them again after archiving or restarting. Switching services resets the native context. Keep keys out of messages, URLs, and workspaces. [Sandbox credentials](../docs/experiment_execution.md) are stored differently.

## Troubleshooting

- **Python or dependency errors:** For a new environment, use `PYTHON=/path/to/python3 ./start-studio.sh --setup`. If `ensurepip` is missing on Ubuntu/Debian, install the matching `python3.x-venv` package. Don't copy `.studio-venv` or `studio/frontend/node_modules` across operating systems or architectures. Back up and move old environments before reinstalling.
- **macOS won't launch:** Restore executable permissions with `chmod +x start-studio.sh start-studio.command`. Prefer native arm64 Python and Node.js on Apple Silicon. With Homebrew, run `brew install python@3.12 node@22`, then `PYTHON="$(brew --prefix python@3.12)/bin/python3.12" ./start-studio.sh --setup`.
- **No directory picker:** Without Tk or a Linux desktop, use the web directory list or paste an absolute path. On macOS check the terminal's permission to access the folder. On Linux without `xdg-open`, copy the path instead.
- **Missing or outdated page:** Update dependencies and rebuild the frontend. Restart the service when jobs are idle, then refresh. A browser refresh alone doesn't update Python.

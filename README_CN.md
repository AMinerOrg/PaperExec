# PaperExec · 论文复现插件

[English](README.md) | 简体中文 · [GitHub](https://github.com/AMinerOrg/PaperExec) · v0.0.1

PaperExec 是一款支持 **Claude Code、Codex CLI 和 ZCode** 的论文复现插件，也提供可选的本地 Web 工作台 [Studio](#安装并启动-studio-前端)。

用自然语言描述要复现的结果，助手会收集论文和代码、核对评测方法、规划并执行实验。报告会说明失败的步骤，并把实测值关联到命令、日志和原始输出。插件沿用宿主的模型、登录和权限，使用你提供的本地或远程算力。

**引用结果前请核查：** AI 可能误读指标，插件也不自带独立评测器。交付检查通过不等于论文结论得到验证；请对照原文核查数据划分、指标单位和原始输出。

技术报告（PDF）：待发布

**快速导航：** [从零安装宿主](#从零安装宿主) · [安装插件](#安装插件) · [卸载插件](#卸载插件) · [安装并启动 Studio 前端](#安装并启动-studio-前端) · [第一次使用](#第一次使用) · [输入与输出](#输入与输出) · [实验对比](#实验对比) · [更多文档](#更多文档) · [更新计划](#更新计划) · [引用](#引用)

## 从零安装宿主

已有可用的宿主？直接跳到[安装插件](#安装插件)。否则，从下面三个宿主中选一个即可。两个 CLI 的安装命令使用 npm；如果还没有 npm，可从 [Node.js 官网](https://nodejs.org/zh-cn/download)安装 LTS 版。只用 ZCode 不需要 Node.js。

**Claude Code：**

```bash
npm install -g @anthropic-ai/claude-code@latest
claude --version
```

**Codex CLI：**

```bash
npm install -g @openai/codex@latest
codex --version
```

**ZCode 桌面端**不使用上述命令，直接从 [ZCode 官方下载页](https://zcode.z.ai/cn/docs/install)安装。Windows 用户安装桌面端后，直接打开本机的论文目录即可。

## 安装插件

**运行要求：** 宿主会话中的 `python3` 必须是 Python 3.10+。如果安装成功但插件提示版本过低，请在宿主会话内运行插件的 `doctor`，查看实际解释器路径和版本。此要求针对插件，不限制论文实验使用的 Python 环境。

如果已有本地副本，直接进入含 `install.py` 的目录，按下表安装。否则，请按下方命令克隆仓库。

**Linux / macOS：**

```bash
git clone https://github.com/AMinerOrg/PaperExec.git && cd PaperExec
```

**Windows（PowerShell）：**

```powershell
git clone https://github.com/AMinerOrg/PaperExec.git
if ($LASTEXITCODE -eq 0) { Set-Location PaperExec }
```


| 宿主 | 安装插件 | 安装后如何确认 |
|---|---|---|
| Claude Code | `python3 install.py claude` | `claude plugin list` 应列出 `paperexec@paperexec` |
| Codex CLI | `python3 install.py codex` | 新开 `codex`，在 `/skills` 中查找 `paperexec-task-contract`，在 `/hooks` 审查并信任钩子 |
| ZCode 桌面端 | `python3 install.py zcode` | 输入已有论文目录。用户级 CLI 钩子可选，桌面端不需要；在 **设置 → 钩子 → 工作区** 审查工作区钩子，再新建会话。 |
| ZCode CLI | `python3 install.py zcode --cli-hooks --workspace "论文目录"` | 在该目录新开 `zcode` 会话，让助手通过插件单独执行 `register` 或 `resume`。执行实验后，`python3 .zcode/skills/paperexec-task-contract/scripts/paperexec.py doctor` 显示已绑定会话和 `push_count`。 |

**ZCode CLI 自动反馈是可选项。** CLI 0.15.2 忽略工作区钩子。`--cli-hooks` 表示同意安装器在 `~/.zcode/cli/config.json` 登记本发行包的五个钩子；不会复制论文目录中的命令，也不会打开已禁用的用户钩子。安装器添加的钩子只对已登记的论文任务反馈。交互安装可在看到路径后选择；使用 `--workspace "论文目录"` 而不加 `--cli-hooks`，则不改用户配置，仍可运行实验和查看结果。

安装完成后，到**论文目录**[开始使用](#第一次使用)。ZCode 工作区安装会将技能链接到本地副本，请保留插件目录。下面的市场安装是替代方式，两种选一种即可。

<details>
<summary>可选：Claude Code、Codex 或 ZCode 直接从 GitHub 安装，无需手动克隆</summary>

**Claude Code：** 从指定仓库的插件市场安装 `paperexec`，然后打开 Claude Code。

```bash
claude plugin install paperexec --marketplace AMinerOrg/PaperExec && claude
```

Windows（PowerShell）：

```powershell
claude plugin install paperexec --marketplace AMinerOrg/PaperExec
if ($LASTEXITCODE -eq 0) { claude }
```

**Codex：** 先把仓库注册为插件市场，再安装 `paperexec@paperexec`，最后打开 Codex。

```bash
codex plugin marketplace add AMinerOrg/PaperExec && \
  codex plugin add paperexec@paperexec && codex
```

Windows（PowerShell）：

```powershell
codex plugin marketplace add AMinerOrg/PaperExec
if ($LASTEXITCODE -eq 0) { codex plugin add paperexec@paperexec; if ($LASTEXITCODE -eq 0) { codex } }
```


**ZCode（桌面端）：** 打开论文项目 → **插件市场 → 添加 → 添加插件市场** → 输入 `AMinerOrg/PaperExec` → 核实来源并确认 → 在 **个人** 分段找到 `paperexec`，点击**安装**并启用。新建会话即可使用。这里走的是 [ZCode 官方的第三方市场流程](https://zcode.z.ai/cn/docs/plugin)，不是终端命令。通过 SSH 运行实验时，请按[远程开发说明](https://zcode.z.ai/cn/docs/remote-development)将插件同步到远程工作区。

</details>

### 卸载插件

<details>
<summary>查看卸载命令</summary>

**卸载不会删除论文、实验产物或 `.reprostate/` 中的运行记录。** 本地安装请回到原插件仓库目录；从市场安装则直接在宿主中卸载。

| 宿主 | 从本地副本安装 | 从市场安装 |
|---|---|---|
| Claude Code | `python3 install.py claude --remove` | `claude plugin uninstall paperexec@paperexec` |
| Codex CLI | `python3 install.py codex --remove` | `codex plugin remove paperexec@paperexec` |
| ZCode | `python3 install.py zcode --remove`，按提示输入原论文目录 | 在插件卡片选择 **卸载** |

ZCode CLI 也可执行 `python3 install.py zcode --remove --workspace "原论文目录"`，不必再加 `--cli-hooks`。请使用同一份插件仓库。取消一个目录的登记不影响其他目录；最后一个目录卸载后，只移除安装器添加且未被修改的用户钩子，保留原有条目和其他设置。

如需一并移除已注册的市场，再执行 `claude plugin marketplace remove paperexec` 或 `codex plugin marketplace remove paperexec`。

</details>

## 安装并启动 Studio 前端

PaperExec Studio 是可选的本地 Web 工作台，当前仅支持 Claude Code。你可以接续已有 CLI 任务、管理工作区、查看实验日志、核查指标和预览报告。仅使用插件无需安装 Studio；仅使用 Studio 也无需另装插件。

建议使用 Python 3.12、Node.js 22.12+ 和 npm。请在仓库根目录（含 `studio.py`）执行以下命令。前端由本机 Python 服务提供，无需另起开发服务器。使用对话功能前，请确认 Claude Code 已登录或已配置 API。

**Windows（PowerShell）：**

```powershell
py -3.12 -m venv .studio-venv
.\.studio-venv\Scripts\python.exe -m pip install -r studio/requirements.txt
npm.cmd --prefix studio/frontend ci
npm.cmd --prefix studio/frontend run build
.\start-studio.cmd
```

以后双击 `start-studio.cmd` 即可启动。

**Linux / macOS：**

```bash
./start-studio.sh --setup
./start-studio.sh
```

第一条命令仅在首次安装或更新时运行。日常启动只需第二条命令，macOS 也可双击 `start-studio.command`。

启动后在浏览器打开终端显示的地址（默认 `http://127.0.0.1:8765`，端口占用时自动切换）。保留终端窗口，按 `Ctrl+C` 停止服务。更多启动参数和常见问题见 [Studio 使用指南](studio/README_CN.md)。

## 第一次使用

在插件仓库外新建一个工作区，用宿主打开它，或在 Studio 中选择该目录。Studio 默认在本机执行实验，也可选择 OpenSandbox 或通过 SSH 连接远程 Linux 服务器。详见[实验执行指南](docs/experiment_execution_CN.md)。

**1. 收集材料。** 提供论文题名、arXiv 编号或公开 GitHub 链接，也可以直接放入已有文件。不要在对话中提交密钥或受限资源。

> 请收集 arXiv:2406.01574v6 的论文和作者代码，核实来源，列出可用数据。暂不下载模型或执行实验。

**2. 指定实验和预算。** 如果只想先看方案，可要求确认后再执行。

> 请核对表 2 中 Llama-3-70B-Instruct 的 Psychology 准确率。先检查数据划分和计分方法，记录命令、日志和原始指标，生成复现报告。如果 30 分钟内无法按原协议完成，请先提出减量方案，等我确认。

**3. 核对结果。** 从 `reproduction-report.md` 追溯到原始指标和对应的运行记录。中断后先检查后台实验，再在同一工作区请求接续，避免重复提交。

**可选示例：[用 CPU 复算 MMLU-Pro 指标](examples/mmlu-pro/README_CN.md)。** 使用作者发布的预测，预期为 **574/818（70.2%）**。无需 GPU，不下载模型、不重新推理。

## 输入与输出

| 工作区文件 | 用途 |
|---|---|
| 论文、代码和数据 | 用户提供或按需获取的输入，文件名取决于项目 |
| `reproduction-report.md` | 实测结果、与论文的差异和失败原因 |
| `outputs/metrics.json` | 上述示例的原始指标，其他实验的路径以报告为准 |
| `.reprostate/runs/run-*/` | `manifest.json` 记录命令、退出码和产物；`stdout.log`、`stderr.log` 用于排查问题 |

## 实验对比

**实验配置：** “原生”组不加载 PaperExec，“+ 插件”组加载 PaperExec，每组对每篇论文各运行两次取平均。模型：GLM-5.3。实验表中费用按官方的 API 用量估算。估算不含 GPU 等算力成本，不是实际账单；如使用 Coding Plan，实际支出取决于套餐价格、额度和使用量。

### ReplicationBench

[ReplicationBench](https://github.com/Christine8888/replicationbench-release) 要求根据论文和数据复现指定数值，本次选取 10 篇天体物理论文。**Task 准确率 ↑** 先计算每篇论文中落入参考值容差的子任务比例，再对论文和两轮运行取平均；它衡量的是子任务通过率，不是整篇论文的复现成功率。

| 指标 | Claude Code 原生 | Claude Code + 插件 | ZCode 原生 | ZCode + 插件 |
|---|---:|---:|---:|---:|
| **Task 准确率 ↑** | **44.67%** | **51.64%** | **33.58%** | **45.19%** |
| 正确退出（篇） | 8.5/10 | 10/10 | 6/10 | 8.5/10 |
| 成功交付（篇） | 8.5/10 | 9.5/10 | 6/10 | 8.5/10 |
| 总运行时间 | 11h30m | 11h24m | 8h54m | 8h22m |
| 总输入 token（M） | 261.41 | 220.03 | 114.84 | 133.26 |
| 其中：缓存读取 token（M） | 257.85 | 216.12 | 112.09 | 130.87 |
| 总输出 token（M） | 1.88 | 2.10 | 1.66 | 1.50 |
| API 总费用估算（元） | 596.80 | 522.30 | 292.76 | 323.02 |

### AUTOREPRODUCE / ReproduceBench

[AUTOREPRODUCE 的 ReproduceBench](https://github.com/AI9Stars/AutoReproduce) 比较复现所得指标与论文参考值，本次选取 8 篇机器学习论文。**PerfGap ↓** 衡量两者的相对差距，越接近 0，复现数值越接近参考值；它不是准确率。

| 指标 | Claude Code 原生 | Claude Code + 插件 | ZCode 原生 | ZCode + 插件 |
|---|---:|---:|---:|---:|
| **PerfGap ↓**（统一 TDGNN 单位后） | **30.00%** | **8.26%** | — | — |
| 正确退出（篇） | 7/8 | 8/8 | — | — |
| 成功交付（篇） | 7/8 | 8/8 | — | — |
| 总运行时间 | 27h32m | 27h12m | — | — |
| 总输入 token（M） | 1526.13 | 553.31 | — | — |
| 其中：缓存读取 token（M） | 1522.35 | 549.21 | — | — |
| 总输出 token（M） | 1.57 | 1.13 | — | — |
| API 总费用估算（元） | 3118.92 | 1162.74 | — | — |

表中 PerfGap 是统一 TDGNN 百分数与小数单位后的诊断值。未经调整的原始均值为 **42.37%（原生）** 和 **20.60%（+ 插件）**。

**注：** 两表中，“正确退出”指宿主正常结束，“成功交付”指规定文件齐全并通过交付检查，均不代表复现数值正确。篇数、耗时、token 和费用均为两轮均值；每轮耗时为各任务用时之和。总输入已含缓存读取（M = 百万）；用量记录不全时，所列 token 和费用仅为下界。

## 更多文档

- [Studio 使用指南](studio/README_CN.md)：工作区、会话、实验监控与故障排查。
- [实验执行指南](docs/experiment_execution_CN.md)：执行环境、材料获取、预算、验证与 CLI 示例。
- [科研执行镜像](sandbox/images/README_CN.md)：构建、验证和清理快照与 Docker 镜像。

## 更新计划

- [x] 提供网页界面，方便用户查看复现进度、实验日志和结果报告。
- [x] Studio 支持本机、OpenSandbox 和 SSH 远程服务器。
- [ ] Studio 前端接入 Codex 和 Zcode。
- [ ] 在更多论文复现基准和大语言模型上评估 PaperExec，报告复现质量与运行成本。
- [ ] 增加面向特定研究领域的复现技能，覆盖生物信息学等场景。

## 引用

如在研究中使用 PaperExec，请引用本项目的仓库地址，并注明所用的发布版本或 Git 提交哈希，以便他人定位相同实现。

```bibtex
@software{paperexec,
  title   = {PaperExec},
  version = {0.0.1},
  url     = {https://github.com/AMinerOrg/PaperExec}
}
```

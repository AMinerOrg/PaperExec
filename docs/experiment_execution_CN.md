# 实验执行指南

[English](experiment_execution.md) | 简体中文

本指南适用于 **Claude Code 发行包和 [Studio](../studio/README_CN.md)**。其他宿主不一定支持相同的执行器。只想先试一次？参见[首次使用](../README_CN.md#第一次使用)。

## 选择执行环境

Studio 绑定工作区后默认在本机执行。打开「执行环境」选择计算位置。模型服务、工具权限、计算位置和复现策略分别设置。切换只影响后续回合，不迁移运行中的实验；远程失败不会自动改在本机运行。

| 选项 | 适合 | 权限和文件 |
|---|---|---|
| 本机 | 小规模验证、使用已有硬件 | 使用本机账号权限，文件留在工作区 |
| SSH | 已有 Linux 科研服务器 | 使用远程账号权限，不提供沙盒隔离；文件持续保留 |
| OpenSandbox | 临时隔离、复用预配置环境 | 需要可信沙盒服务；释放前必须取回产物 |

**资源检测不是配额保证。** 在目标环境核对 CPU、内存、磁盘和 GPU。检测到显卡不代表当前 Python 的 PyTorch 能用它。若计划声明 `--requires-gpu`，请先在实验环境验证加速能力；特定 CUDA 算子等仍需试运行。

### 本机

选择「本机 → 重新检测」。仅在可信工作区执行已审阅的代码。Studio 的依赖不等于论文依赖；使用任务虚拟环境，避免向 Studio 或系统 Python 安装实验包。

### SSH 远程服务器

1. 选择「SSH」，选本机别名或新增 Linux 服务器（远程 Python 3.9+）。通过可信渠道核对主机指纹，在终端确认主机已记入 `~/.ssh/known_hosts`。Studio 只读取部分显式 SSH 配置，不执行代理或跳板机命令。
2. 优先用 OpenSSH 密钥或 SSH Agent。密码仅在 Studio 专用输入框填写，不会保存，不支持交互式二次认证。空闲 30 分钟或关闭 Studio 后需重新认证。
3. 在「高级设置」按需指定已有 Python 的绝对路径。默认远程父目录是 `~/paperexec/tasks`，也可选真实的 Linux 绝对路径或 `~/` 路径，不支持符号链接或 `..`。浏览时「创建并进入」会立即新建目录。
4. 「测试连接」检查资源和目录权限，不运行实验。确认后应用，或直接「测试并应用」。更改路径需复测；旧数据不会迁移。「实验 → 运行详情」可复制实际执行目录。

材料先到本机，再按清单上传。SSH 不支持沙盒快照、远程材料引用、跨环境混合调度或自适应分块。断线后用原配置重新认证，检查原作业，不要重复提交。确认任务已停止且产物已回传，再由服务器用户清理目录；不要删除仍在使用的共享缓存。

### OpenSandbox

在仓库根目录激活 Studio 虚拟环境，用管理员提供的可信 `主机名:端口` 替换占位符（不含协议、路径和凭据）。在启动 Studio 或插件宿主**之前**设置地址：

```bash
python -m pip install -r studio/requirements-sandbox.txt
export PAPEREXEC_SANDBOX_DOMAIN='sandbox.example.invalid:8080'
python studio.py
```

PowerShell 将第二行换为 `$env:PAPEREXEC_SANDBOX_DOMAIN = 'sandbox.example.invalid:8080'`。未设置地址时不会连接沙盒。

- **凭据**：用「配置凭据」验证沙盒专用 Key，不要使用模型 Key。验证后明文保存到 `~/.paperexec/opensandbox.key`，仅允许当前用户读取。当前连接使用 HTTP，服务可能记录命令和文件；只在可信网络传输获准外发的非敏感材料。
- **验收**：「服务在线」不代表凭据有效。「测试并应用」创建临时实例，用内置脚本核对结果 `45` 后释放，不上传工作区。测试结果缓存 5 分钟；若未确认释放，先核对实例状态。
- **回收**：Studio 可保留健康实例，空闲租期 10 分钟；独立 CLI 需 `--keep-sandbox`。先取回文件，`sandbox release` 仅释放实例，`sandbox finish` 还会撤销上传授权。未回传且未持久化的文件会丢失。
- **可选部署**：普遍使用的依赖可由维护者准备[科研镜像或快照](../sandbox/images/README_CN.md)。`PAPEREXEC_CACHE_VOLUME` 仅用于预先授权的公开材料专用卷，不是私有文件或 Python 包缓存。

## 材料、下载和上传

优先检查工作区已有文件，再按题名、arXiv 编号或公开仓库地址检索。候选链接不一定是官方来源，存在歧义时先确认。检索不下载文件，单独准备材料不会启动复现任务。正式复现先登记或接续任务，下载完整仓库、模型或大文件前先评估需求。

`materials/manifest.json` 记录来源、版本、相对路径、大小、SHA-256、状态和关联目标。已有文件原地登记，下载写入 `materials/`，不自动执行。仓库快照固定到具体提交，不含 Git 历史、子模块内容或 LFS 实体。复用前运行 `materials check`；缺失或变更的必需材料会阻止关联实验。

| 操作 | 默认范围 |
|---|---|
| 独立 CLI 获取材料 | 单项 100 MiB，累计 500 MiB |
| Studio 获取材料 | 共享自动额度为工作区所在磁盘剩余空间的 10%，最低 1 MiB、最高 4 GiB；另检查目标磁盘空间 |
| OpenSandbox 上传 | 普通文件每项 100 MiB、每批最多 100 项且普通文件合计 500 MiB；已登记且校验一致的数据集或模型单项可达 100 GiB |
| SSH 回传 | 用 `--artifact` 声明新产物，每项最多 100 MiB |

- 仅提交公开 HTTPS 链接，不含令牌、签名或受限资源。超额按文件确认，不提高后续自动额度；未知大小、模型、付费资源和替代来源需另行确认。下载超限不等于应该减样本。OpenSandbox 可在本机和沙盒间选择公开文件下载路线，`--location local` 禁止远程中转。
- 远程运行前用 `--upload` 逐项声明文件，或用 `--upload-list inputs.json` 提交相对路径数组，如 `["data/test.csv"]`，不使用目录或通配符。用 `plan --input-list inputs.json` 固定输入版本，变更后重新规划。
- 「允许本次复现」绑定工作区、任务和目标服务，最长 24 小时，可在总览撤销。仅覆盖已确认清单、受管脚本、配置、依赖清单和插件获取的公开文件，不授权整个工作区。外部修改或来源不明的文件需重新确认。

## 规划与预算

例如：「请在 30 分钟内比较论文方法和基线，保留官方划分和指标。若全量不可行，给出配对抽样方案，等我确认。」在 Studio「复现设置」中另行设置要强制执行的累计时间上限。

- **智能规划**优先原始规模，可指定精确数量、上限或比例。在「总览 → 实验设置」核对数据、方法、规模、估时及变更。批准只针对当前计划版本，不替代工具或文件授权。
- **全量实验**指所选目标的原始规模，不等于论文的所有实验。资源不足时暂停；若有可行方案，可仅批准本次减量。不会因运行报错自动改成减量。固定开销不足、低于最低样本量或整包下载超限时，先处理阻塞原因。
- **Studio 预算**累计试运行、正式实验、失败和重试的计算时间，跨回合不清零。对话、审批、独立材料获取、`run --setup` 和写报告不计入；实验脚本内部的准备和下载计时。修改总额不重置已用时间，也不改变正在运行的实验。
- **独立 CLI** 的 `--budget-seconds` 是端到端截止时间。重新规划不会延长预算；用户明确开启新窗口才使用 `--new-budget`。多个时限同时存在时均须满足。

| 规模要求 | CLI 参数 |
|---|---|
| 自动 / 原始规模 | `--scale auto` / `--scale original` |
| 恰好 1000 条，不足则停 | `--scale exact --scale-value 1000` |
| 最多 1000 条 | `--scale cap --scale-value 1000` |
| 原始数量的 10%，向下取整 | `--scale percent --scale-value 10` |

独立 CLI 的 `--strategy auto` 先询问，`full` 禁止减量，`reduced` 允许自动减样本。按研究要求设置 `--minimum`，不要把技术下限当作统计依据。`plan --preflight` 是初评，不替代正式计划。

## 常用 CLI 示例

**材料命令**：以下 Bash 示例从仓库根目录运行。将 `workspace` 改为已有目录。Windows 可按本机情况用 `python` 代替 `python3`。命令可分别执行，只有 `acquire paper` 会下载论文。

```bash
cli="$PWD/plugins/claude-code/scripts/paperexec.py"
workspace="/path/to/paper"
python3 "$cli" materials inspect --workspace "$workspace"
python3 "$cli" acquire search "MMLU-Pro" --workspace "$workspace"
python3 "$cli" acquire discover https://github.com/TIGER-AI-Lab/MMLU-Pro --workspace "$workspace"
python3 "$cli" acquire paper 2406.01574v6 --workspace "$workspace"
python3 "$cli" materials check --workspace "$workspace"
```

已有论文用 `materials register paper.pdf --kind paper`，固定仓库版本用 `acquire repository URL --ref COMMIT`，只需单个文件用 `acquire file URL --kind predictions`。从仓库运行时同样追加 `--workspace "$workspace"`。

**实验示例**：沿用上述变量。假设新工作区已有 `data.jsonl` 和 `evaluate.py`，脚本读取子集并生成 `metrics.json`。替换示例吞吐、协议及规模；已有任务用 `resume`，不要重复登记。

```bash
cd "$workspace" || exit 1
python3 "$cli" register
python3 "$cli" claim --id C1 --description 'Compare accuracy' --type scalar
python3 "$cli" sandbox local
python3 "$cli" plan --claim C1 --samples 10000 --methods 2 --minimum 400 --budget-seconds 1800 --setup-seconds 480 --reserve-seconds 120 --rate 2 --protocol 'Paired, official test split'
```

仅当返回 `needs_approval` 且用户已核对方案时，由用户执行 `python3 "$cli" approve-plan PLAN_ID`。将 `PLAN_ID` 和 `RUN_ID` 替换为实际编号。以下演示减量计划，运行仍用原目标 `C1`，核查结果时用计划返回的 `execution_claim`。内置抽样仅适用于每行一个独立单元的 JSONL（≤100 MiB），此例按 `label` 分层，两种方法使用同一子集。

```bash
python3 "$cli" sample --plan PLAN_ID --input data.jsonl --output subset.jsonl --stratum label
python3 "$cli" run --plan PLAN_ID --claim C1 --artifact metrics.json --background -- python3 evaluate.py subset.jsonl
python3 "$cli" attach RUN_ID --wait 10
```

远程计划、试运行和正式运行须使用相同的 `--executor`，在命令分隔符 `--` 前声明上传文件。上例不含远程授权。

## 核查与恢复

1. 用 `facts`、`jobs` 和 `.reprostate/runs/` 核对执行状态。`attach RUN_ID --kill` 用于终止指定后台实验。连接中断时先查原记录；确认失败后用新的输出路径重试。回收的 `outputs/<run_id>/partial/` 仅供排查。
2. 检查实际有效样本数、数据划分、方法、随机种子和单位。计划量不等于完成量。预先登记容差；`verify-number` 和 `verify-file` 核对成功运行的未变更产物。事后设置容差只作比较，文件存在不能替代数值核查。
3. 减量、替代数据或调整协议要单独报告，不计作完整复现。查看 `reports/` 的阶段摘要，将实际覆盖范围、差异及证据路径写入 `reproduction-report.md`。

<details>
<summary>高级用法：依赖、共享实验、分块和训练恢复</summary>

- **依赖**：用 `environment .` 查看环境。审阅后执行 `run --setup --check-import numpy -- python -m pip install -r requirements.txt`，按实际模块替换 `numpy`。优先可信 wheel，`--offline` 禁止包源回退，不等于断网。SSH 用 `environment --diagnose` 检查能力，`environment --resolve --upload requirements.txt --check-import numpy` 优先复用符合要求的 Python。只读绑定并非系统权限隔离。
- **恢复环境**：后续以 `python`、`python3` 或 `python.exe` 开头的受管运行自动使用已绑定任务环境。`environment/packages-*.json` 记录包版本，不含包文件、数据或模型。实例过期后用 `run --setup --restore-env` 并显式上传对应清单；平台或版本变更需重新审阅。
- **共享实验**：用 `--goal-output A=results.json:accuracy --goal-output B=results.json:loss` 声明目标与结果字段，运行时逐项传 `--claim`。固定成本任务用 `--work-unit fixed --fixed-seconds 30`，不要虚构样本数。结果可用 `--predictions` 指向逐样本 JSONL，或在新 JSON 产物中报告 `valid_samples`、`failed_samples` 和 `skipped_samples`。
- **分块**：仅限本机和 OpenSandbox 的适配脚本。固定种子与顺序，显式支持 `@offset`、`@samples`、`@seed` 和 `@output`。先确认范围；本机可用 `--resume-blocks`，远程不支持跨实例续块。跨环境并行仅限用户在独立 CLI 审阅并确认 `schedule`，不从 Studio 启动。
- **训练断点**：用 `--cost-input` 固定输入。训练脚本自行保存完整状态，用 `@resume` 读取旧断点、`@checkpoint` 写新断点，运行时同时声明 `--checkpoint step1.chk --artifact step1.chk`。恢复要求计划、命令和输入匹配，改用新输出文件名；远程还需上传已回收的断点。未保存的进度无法恢复。

</details>

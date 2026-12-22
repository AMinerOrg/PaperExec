# PaperExec Studio · 本地 Web 工作台

[English](README.md) | 简体中文

Studio 在浏览器中管理论文工作区、Claude Code 会话和实验。它使用 Claude Agent SDK 自带的 Claude Code 和本仓库的插件，无需另装插件或启动前端开发服务器。只用 CLI 请看[插件安装](../README_CN.md#安装插件)。

## 安装与启动

建议使用 Python 3.12（最低 3.10）、Node.js 22.12+ 和 npm。在**仓库根目录**（含 `studio.py`）运行。对话默认使用本机 Claude 用户设置和已有登录或 API 配置，模型调用可能收费。

### Windows（PowerShell）

```powershell
py -3.12 -m venv .studio-venv
.\.studio-venv\Scripts\python.exe -m pip install -r studio/requirements.txt
npm.cmd --prefix studio/frontend ci
npm.cmd --prefix studio/frontend run build
.\start-studio.cmd
```

以后可双击 `start-studio.cmd`。要传启动参数，请改用 `.\.studio-venv\Scripts\python.exe studio.py --port 0`。

### Linux 和 macOS

```bash
./start-studio.sh --setup
./start-studio.sh
```

`--setup` 只在安装或更新时运行：创建或复用 `.studio-venv`，安装依赖并构建前端。普通启动不下载依赖。macOS 也可在 Finder 双击 `start-studio.command`。Linux 无桌面时不会自动打开浏览器。

### 地址与停止

浏览器打开终端显示的地址（默认从 `http://127.0.0.1:8765` 开始找空闲端口）。保留终端窗口，按 `Ctrl+C` 停止服务。先单独检查并停止不再需要的后台实验。

| 启动参数 | 用途 |
|---|---|
| `--port 0` / `--port 8766` | 由系统分配端口 / 固定端口，占用时退出 |
| `--no-browser` | 不自动打开浏览器 |
| `--data-dir "目录"` | 指定 Studio 会话数据目录，不改变论文工作区 |

## 第一次复现

1. 点击「新建会话 → 选择工作区」，选择仓库外的论文目录。已有任务请选择包含 `.reprostate` 的根目录。选择目录只读预览，不会启动实验。
2. 点击「收集复现材料」，填写题名、arXiv 编号或公开仓库链接。已有材料可直接放入工作区。也可试用 [MMLU-Pro 计分示例](../examples/mmlu-pro/README_CN.md)。
3. 在「执行环境」选择计算位置，在「复现设置」选择智能规划或全量实验，按需设定累计实验时间。明确告诉助手要核对的表格、方法和指标。
4. 在「总览 → 实验设置」检查数据、规模、估时和变更。点击「确认并继续」会在原会话发起新回合。工具、下载和上传授权相互独立。
5. 在「实验」查看日志，在「结果验证」比对实测值、参考值和容差，在「产物」打开阶段记录和 `reproduction-report.md`。检查通过不等于论文结论得到独立验证。

## 选择执行环境

| 环境 | 操作与限制 |
|---|---|
| 本机（默认） | 使用本机 Python 和硬件，不提供系统级隔离。 |
| SSH | 选别名或添加远程 Linux 服务器，核对主机指纹、解释器和远程工作目录，再「测试并应用」。文件不会自动清理。 |
| OpenSandbox | 安装可选 SDK、配置服务地址和沙盒专用凭据。「测试并应用」会创建并释放临时实例。释放前先取回产物。 |

切换环境对后续回合生效，不迁移运行中的实验。GPU 型号与当前 Python 的 PyTorch 加速能力分开检测。Apple Silicon 的 CPU 和 GPU 共享统一内存，不能重复计算。macOS 按空闲页与非活跃页估算可用内存，失败时显示「未知」。MPS 可用不代表实验支持 CUDA。

远程配置、授权、预算和恢复见[实验执行指南](../docs/experiment_execution_CN.md)。

## 会话和实验管理

- **普通会话**不加载复现插件或工具，内容仍发往模型服务。绑定目录后保留网页历史，但从新的 Claude 上下文开始。一个工作区同一时间只能有一个 Studio 会话执行新回合。
- **接续已有任务**：在原目录点击「接续已有任务」并发送。`resume` 恢复任务反馈，不导入 CLI 聊天记录，也不重跑实验。若未绑定，请助手运行 `doctor`。
- **中断与停止**：关闭标签页不会终止回合。方形停止按钮仅停止对话；要终止实验，在「实验」按编号操作。断线后先核对运行记录和未确认操作，再发送接续请求。
- **归档与删除**：归档可恢复，移除工作区只隐藏目录并归档会话。删除会话会永久删除 Studio 中的消息，但不删除 Claude 历史、磁盘文件或实验记录。这些操作都不会停止后台实验。

## 数据与权限

Studio 默认将会话存入 `~/.paperexec-studio/studio.db`。可用 `--data-dir` 指定空目录或含有兼容 PaperExec 数据库的目录。Studio 不会覆盖不兼容的数据库。如需迁移，请先停止 Studio 并备份数据库。实验记录仍保存在工作区 `.reprostate/`。

只打开可信目录：获准的工具可以修改文件并执行代码。服务仅监听本机回环地址，不要转发到公网或作为多人服务使用。

「宿主与模型服务」允许选择模型或自定义 Anthropic 兼容服务。仅使用可信 HTTPS 或本机回环 HTTP；自定义模型 Key 只在运行期间暂存，归档或重启后需重填。切换服务会重置原生上下文。不要把密钥放入消息、URL 或工作区。沙盒凭据的保存方式不同，见[执行指南](../docs/experiment_execution_CN.md)。

## 常见问题

- **Python 版本或依赖错误**：新建环境时可用 `PYTHON=/path/to/python3 ./start-studio.sh --setup`。Ubuntu/Debian 缺少 `ensurepip` 时安装匹配版本的 `python3.x-venv`。跨系统或架构不要复制 `.studio-venv` 或 `studio/frontend/node_modules`；先备份并移走旧环境再安装。
- **macOS 启动失败**：解压后缺少执行权限可运行 `chmod +x start-studio.sh start-studio.command`。Apple Silicon 建议原生 arm64 Python 和 Node.js。使用 Homebrew 可先执行 `brew install python@3.12 node@22`，再运行 `PYTHON="$(brew --prefix python@3.12)/bin/python3.12" ./start-studio.sh --setup`。
- **目录选择器不可用**：缺少 Tk 或 Linux 无桌面时使用网页目录列表，也可粘贴绝对路径。macOS 请检查终端对目标目录的访问权限；Linux 无 `xdg-open` 时可复制路径。
- **页面缺失或版本过旧**：更新依赖并重新构建前端，等任务空闲后重启服务，再刷新页面。仅刷新不会更新 Python 服务。

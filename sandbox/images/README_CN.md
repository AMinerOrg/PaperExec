# OpenSandbox 科研执行环境 v1

[English](README.md) | 简体中文

本文面向**获授权的环境维护者**。普通用户只需[配置实验执行环境](../../docs/experiment_execution_CN.md#opensandbox)，无需构建模板。可以继续使用默认镜像和独立任务环境。以下方案都不会把科研依赖安装进 Studio。

| 方案 | 要求 | 适用范围 |
|---|---|---|
| 原生快照 | OpenSandbox API 和快照权限，无需 Docker 或 SSH | 远端 Linux x86_64，Python 3.11 / 3.12 |
| Docker 镜像 | 构建权限、镜像仓库和服务端部署权限 | Linux amd64，Python 3.11，非 root 用户 |

按需选择一个配置：`science` 提供[科学计算包](science-v1.txt)；`torch-cpu` 已包含 `science`，另加 CPU 版 PyTorch，不提供 CUDA。以下命令从仓库根目录运行。

## 方案一：原生快照

先配置可选 SDK、服务地址和专用凭据，确认配额、保留期限和适用范围。由操作者在终端执行，不要让模型在论文会话中管理持久模板。以下为 PowerShell 示例；在 Linux/macOS 的 PowerShell 中将解释器改为 `./.studio-venv/bin/python`。

```powershell
$python = './.studio-venv/Scripts/python.exe'
$cli = 'plugins/claude-code/scripts/paperexec.py'
& $python -I $cli templates list
& $python -I $cli templates acceptance --confirm
```

`list` 读取本机登记表，不是服务端实时清单。`acceptance` 创建临时实例和快照、恢复验证后清理，不发布模板。若清理未确认，检查 `pending`，核实后执行 `templates cleanup --confirm`；它只处理本机待清理记录。状态不明时不要重复创建。

获准持久化后再构建。需要 PyTorch 时把 `science` 换成 `torch-cpu`。构建从干净实例开始，联网下载依赖并占用远程磁盘，不上传工作区。仅 `science` 可加 `--local-download` 由本机下载匹配的 Linux wheel 后上传，仍在远端安装和验证。

```powershell
& $python -I $cli templates build --profile science --confirm
& $python -I $cli templates list
```

以下操作按需单独执行，替换 `ID`。快照沿用基础镜像的系统和用户，不等同于下方非 root Docker 环境。

| 操作 | PowerShell 命令与注意事项 |
|---|---|
| 复验 | `& $python -I $cli templates verify --snapshot ID --confirm` 创建临时实例 |
| 更新 | `& $python -I $cli templates build --profile science --replace --confirm` 验证通过才切换，旧版本仍占空间 |
| 删除 | 先释放相关实例，再执行 `& $python -I $cli templates delete --snapshot ID --confirm`。删除活动版本不会自动启用旧版 |

## 方案二：Docker 镜像

确认服务端能拉取镜像、启动 OpenSandbox 组件，并允许非 root 用户写入 `/workspace`。选择所需配置构建，并运行对应的离线检查：

```bash
docker build --platform linux/amd64 --target science -t paperexec/science:1.0-py311 sandbox/images
docker run --rm --network none --cpus 2 --memory 4g paperexec/science:1.0-py311 python -I /opt/paperexec/verify.py
```

```bash
docker build --platform linux/amd64 --target torch-cpu -t paperexec/torch-cpu:1.0-py311 sandbox/images
docker run --rm --network none --cpus 2 --memory 4g paperexec/torch-cpu:1.0-py311 python -I /opt/paperexec/verify.py
```

[Dockerfile](Dockerfile) 保存依赖清单和离线 wheel，[验证脚本](verify.py) 检查包导入、数值计算及离线安装。基础系统和间接依赖未完全锁定。保留构建清单，发布到服务端可访问的仓库并记录不可变 digest，不覆盖现有默认镜像。

## 使用与清理

部署后，先验证快照恢复和离线重建，再运行实验。

启动 Studio 或插件前，只配置已部署的镜像，替换为服务端可拉取的引用。例如：

```powershell
$env:PAPEREXEC_SCIENCE_IMAGE = 'paperexec/science:1.0-py311'
$env:PAPEREXEC_TORCH_CPU_IMAGE = 'paperexec/torch-cpu:1.0-py311'
```

- `PAPEREXEC_SANDBOX_IMAGE` 强制指定镜像。否则优先复用兼容空闲实例，新实例优先用已验证的兼容快照，再用已配置镜像或 `sandbox-runtime:latest`。`PAPEREXEC_DISABLE_TEMPLATES=1` 禁用模板选择。`snapshot://` 不是 Docker 镜像名。
- 在已登记任务中用 `environment . --executor opensandbox --select auto` 检查选择。可改为 `science` 或 `torch-cpu`。Studio 连接测试不能替代模板验收；用 `sandbox acceptance` 验证实际部署，并核对所选环境。
- `PAPEREXEC_WHEELHOUSE` 指向执行端受信任的只读 wheel 目录。`--offline` 禁止回退到包源，不代表整个实例断网。任务的 `environment/packages-*.json` 是包版本清单，不是快照。
- 模板不保存论文、数据、模型或训练进度。切换前取回产物，用 `sandbox finish` 释放实例并撤销上传授权；未持久化的文件会丢失。实例释放不删除模板，清理快照或仓库镜像前先核对引用。

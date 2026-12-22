# 用 CPU 复算 MMLU-Pro 预测准确率

[English](README.md) | 简体中文 · [返回 PaperExec](../../README_CN.md)

核对论文表 2 中 Llama-3-70B-Instruct 在 Psychology 科目的五样本准确率。示例只用 Python 标准库对已发布的预测计分，不重新运行模型。

## 准备工作区

在插件仓库之外新建目录，放入以下三个文件：

- 将[论文](https://arxiv.org/pdf/2406.01574v6)保存为 `paper.pdf`，用于核对结果。
- 将[作者发布的固定版本预测文件](https://raw.githubusercontent.com/TIGER-AI-Lab/MMLU-Pro/f418b116db00b065c2aea046518d8fcf74d39872/eval_results/model_outputs_Meta-Llama-3-70B-Instruct_5shots.zip)保存为 `predictions.zip`。脚本会校验 SHA-256，请勿解压或重新打包。
- 复制[计分脚本](score.py)，保留文件名 `score.py`。

## 运行与核对

用 Studio 或已安装插件的宿主打开该目录，向助手提出以下要求：

> 核对 `paper.pdf` 表 2 中 Llama-3-70B-Instruct 的 Psychology 结果。通过实验运行器执行 `python3 score.py predictions.zip`，登记 `outputs/metrics.json`。在 `reproduction-report.md` 中记录正确题数、总题数和准确率，对照论文说明差异，并附上命令和日志的路径。

若只想检查计分，在该目录运行 `python3 score.py predictions.zip`（Windows 可用 `py -3 score.py predictions.zip`）。命令会写入 `outputs/metrics.json`，不会生成插件报告。预期结果为 **574/818（70.2%）**。若校验失败，请从指定链接重新下载 ZIP，不要修改脚本中的预期摘要。

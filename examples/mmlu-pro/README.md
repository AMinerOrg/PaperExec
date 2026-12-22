# Score MMLU-Pro predictions on a CPU

English | [简体中文](README_CN.md) · [Back to PaperExec](../../README.md)

Check the Psychology result for Llama-3-70B-Instruct (five shots) in Table 2. This scores published predictions with the Python standard library. It does not rerun the model.

## Prepare the workspace

Create a directory outside the plugin checkout. Put these three files in it:

- [Paper](https://arxiv.org/pdf/2406.01574v6) as `paper.pdf` for comparison.
- [Authors' predictions at a fixed commit](https://raw.githubusercontent.com/TIGER-AI-Lab/MMLU-Pro/f418b116db00b065c2aea046518d8fcf74d39872/eval_results/model_outputs_Meta-Llama-3-70B-Instruct_5shots.zip) as `predictions.zip`. Do not extract or repackage the ZIP. The script checks its SHA-256 digest.
- A copy of [score.py](score.py).

## Run and verify

Open the directory in Studio or a host with the plugin installed. Ask the assistant:

> Check the Psychology result for Llama-3-70B-Instruct in Table 2 of `paper.pdf`. Run `python3 score.py predictions.zip` with the experiment runner and register `outputs/metrics.json`. In `reproduction-report.md`, record the correct count and total, compare accuracy with the paper, and include the paths to the command and logs.

To check scoring alone, run `python3 score.py predictions.zip` in that directory (on Windows, use `py -3 score.py predictions.zip`). This writes `outputs/metrics.json` but does not create a plugin report. Expect **574/818 (70.2%)**. If the archive check fails, download the linked ZIP again rather than changing the expected digest.

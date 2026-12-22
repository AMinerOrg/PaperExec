---
name: paperexec-repo-map
description: Map a scientific reproduction claim to code, data, configuration, executable commands, and expected artifacts when the relevant entry point or result provenance is unclear.
---

Map one scientific unit to the exact entry point, split, controls, scoring, seed, model and data versions. Identify fixed memory/disk, preparation time, sample-dependent work and independently fetchable shards before large downloads. Remove unrelated sweeps before reducing data. Preserve paired comparisons, groups and time order. Derive a defensible minimum count, not a universal fraction. A change in training schedule, model, or dataset needs a separately agreed proxy claim, not automatic sampling.

Check `materials/manifest.json` when present. Use paperexec-acquire for missing claim-specific code, configs or data before mapping their actual paths. Distinguish author-provided reference predictions from new experiment outputs. If blocked, report the gap rather than substituting unrelated inputs.

Connect the mapping to execution: after resolving the entry point, load paperexec-plan before costly acquisition, then experiment
for a costly untested path, or verify when implementing evaluation. `route` uses
the mapping and input versions to select one relevant workflow. Preserve source
locations for ambiguous scientific definitions; do not infer a metric formula
by fitting the paper's reported answer.



Use `python3 "<this-skill-directory>/scripts/paperexec.py"` with its actual installed path. Pass `--workspace /absolute/task/root` after the subcommand if working from another directory.

For an activated task, read `.reprostate/contract.json`, `claims.jsonl`, and `repo-index.json`. Search exact claim names, figures, metrics, and entry points with `rg`, then inspect the relevant producers and dependencies. Record only mappings needed by the requested claims:

```text
map --claim C1 --code train.py --config config.yaml --data data/train.csv --artifact outputs/metrics.json --command-candidate "python train.py --config config.yaml"
```

Distinguish a plausible command from a command that has run successfully. Preserve supplied dataset splits, metric definitions, and scientific method; record any proposed method change explicitly. Resolve dependency issues in the task's environment, not in the plugin's runtime.

Stop mapping when there is enough evidence to choose the next useful experiment. If the task is not initialized, use the task-contract workflow when execution is requested; do not create state for a read-only discussion.

When units, data splits, metric reductions or checkpoint selection are ambiguous, locate their exact source before treating numbers as comparable. Record only details that affect this task using `protocol-note --claim C1 --field unit --source paper.md --locator "Table 2 caption" --value "fraction, not percent" --implementation evaluate.py`. Values here are examples, not task defaults. Explicitly record unreported details as unknown; source anchors are agent assertions, not automatically verified quotations. Stop reading once the next implementation or verification decision is supported.

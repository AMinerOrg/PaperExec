# OpenSandbox scientific environments v1

English | [简体中文](README_CN.md)

This guide is for **authorized operators**. Experiment users can [configure OpenSandbox](../../docs/experiment_execution.md#opensandbox) without building templates. The default image with a separate task environment remains an option. Neither approach installs research dependencies into Studio.

| Approach | Requirements | Target |
|---|---|---|
| Native snapshot | OpenSandbox API and snapshot permissions; no Docker or SSH needed | Remote Linux x86_64, Python 3.11 or 3.12 |
| Docker image | Build, registry, and server deployment access | Linux amd64, Python 3.11, non-root user |

Choose one profile: `science` provides the [scientific packages](science-v1.txt); `torch-cpu` includes `science` plus CPU PyTorch, not CUDA. Run commands from the repository root.

## Option 1: Native snapshots

Configure the optional SDK, endpoint, and dedicated credentials first. Confirm quota, retention, and scope. Manage persistent templates from an operator terminal, not through a model conversation. These examples use PowerShell. On Linux/macOS PowerShell, set the interpreter to `./.studio-venv/bin/python`.

```powershell
$python = './.studio-venv/Scripts/python.exe'
$cli = 'plugins/claude-code/scripts/paperexec.py'
& $python -I $cli templates list
& $python -I $cli templates acceptance --confirm
```

`list` reads the local registry, not a live server inventory. `acceptance` creates a temporary instance and snapshot, tests restoration, and cleans up without publishing a template. If cleanup is unconfirmed, check `pending` before running `templates cleanup --confirm`. It handles local pending records only. Don't create duplicates while status is uncertain.

Build only after receiving approval for persistent storage. Replace `science` with `torch-cpu` if needed. Builds start from clean instances, download dependencies, and use remote disk without uploading the workspace. For `science` only, add `--local-download` to fetch matching Linux wheels locally and upload them for remote installation and verification.

```powershell
& $python -I $cli templates build --profile science --confirm
& $python -I $cli templates list
```

Run maintenance operations individually as needed, replacing `ID`. Snapshots inherit the base OS and user, unlike the non-root Docker setup below.

| Action | PowerShell command and effect |
|---|---|
| Recheck | `& $python -I $cli templates verify --snapshot ID --confirm` creates a temporary instance. |
| Replace | `& $python -I $cli templates build --profile science --replace --confirm` switches only after validation. Older versions still use storage. |
| Delete | Release related instances first, then use `& $python -I $cli templates delete --snapshot ID --confirm`. Deleting the active version does not reactivate an older one. |

## Option 2: Docker images

Confirm the server can pull the image, start OpenSandbox components, and allow a non-root user to write to `/workspace`. Build the desired profile and run its offline check:

```bash
docker build --platform linux/amd64 --target science -t paperexec/science:1.0-py311 sandbox/images
docker run --rm --network none --cpus 2 --memory 4g paperexec/science:1.0-py311 python -I /opt/paperexec/verify.py
```

```bash
docker build --platform linux/amd64 --target torch-cpu -t paperexec/torch-cpu:1.0-py311 sandbox/images
docker run --rm --network none --cpus 2 --memory 4g paperexec/torch-cpu:1.0-py311 python -I /opt/paperexec/verify.py
```

The [Dockerfile](Dockerfile) saves package inventories and offline wheels. The [verification script](verify.py) checks imports, numerical operations, and offline installation. The base OS and transitive dependencies are not fully pinned. Keep the build inventory, publish to a registry the service can access, and record the immutable digest. Don't overwrite the existing default image.

## Selection and cleanup

After deployment, verify snapshot recovery and offline rebuilding before running experiments.

Before starting Studio or the plugin host, configure only deployed images. Substitute references that the server can pull:

```powershell
$env:PAPEREXEC_SCIENCE_IMAGE = 'paperexec/science:1.0-py311'
$env:PAPEREXEC_TORCH_CPU_IMAGE = 'paperexec/torch-cpu:1.0-py311'
```

- `PAPEREXEC_SANDBOX_IMAGE` forces an image. Otherwise a compatible idle instance takes priority. New instances prefer verified compatible snapshots, then configured images or `sandbox-runtime:latest`. Set `PAPEREXEC_DISABLE_TEMPLATES=1` to disable template selection. `snapshot://` is not a Docker image name.
- In a registered task, check selection with `environment . --executor opensandbox --select auto`. You can request `science` or `torch-cpu` instead. A Studio connection test doesn't validate a specific template. Run `sandbox acceptance` against the deployment and check the selected environment.
- `PAPEREXEC_WHEELHOUSE` refers to a trusted read-only wheel directory on the execution machine. `--offline` disables package index fallback, not all networking. Task files under `environment/packages-*.json` list package versions, not snapshots.
- Templates don't preserve papers, data, models, or training progress. Before switching, retrieve outputs and use `sandbox finish` to release the instance and revoke upload approval. Nonpersistent files will be lost. Releasing an instance doesn't delete its template. Check references before removing snapshots or registry images.

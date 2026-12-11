# Model weights, dataset and demo images

The repository contains the code, the configuration and every small model file (configurations, registry, thresholds,
checksums). Two large things are installed separately:

| What | Size | Needed for | How to get it |
|---|---|---|---|
| Model weights: trained checkpoints (edge EfficientAD-S, cloud PatchCore) and the pretrained networks they use | 3.1 GB, 34 files | **Starting the system** | A complete copy of the `industrial-models` folder on Google Drive (link in the README), installed by the installer (section 1) |
| PIAD dataset | 1.5 GB | Demo Mode (the mixed demo line), the demo folders and the `piad` image folder | From the dataset authors; not redistributed here (section 2) |

Without the dataset everything else works: image upload, cameras, the live view, history, analytics, export,
deletion and the assistant.

## 1. Model weights

All model assets live in [`industrial-models/`](../industrial-models/README.md). The weights (about 3.1 GB) are too
large for Git; a complete copy of the folder is shared on Google Drive (link in the
[README](../README.md#running-on-another-pc-from-github)). Download it (Google Drive gives one or more `.zip` files;
no need to extract them), then install it:

```bash
.venv/bin/python scripts/install_models.py --from ~/Downloads     # Linux: the folder holding the download
```

On Windows `scripts\install_windows.ps1 -ModelsFrom <folder>` runs `scripts\install_models_windows.ps1 -From <folder>`
for you ([WINDOWS_SETUP.md](WINDOWS_SETUP.md)).

The script finds the 34 files below that folder (plain or inside the `.zip` files), checks every file against
`industrial-models/MODEL_FILES.sha256`, installs it into `industrial-models/checkpoints/` or
`industrial-models/pretrained/` and makes the trained checkpoints read-only (the model registry refuses writable
checkpoints). Expected last line:

```
OK: all 34 model files in .../industrial-models are present and verified; checkpoints are read-only.
```

Without internet on the target PC: download the folder on another computer and copy it over (USB disk), then use
`--from <that folder>`. Another installation's `industrial-models` folder works the same way. Only check: `--verify`.
Details, the model list,
preprocessing and thresholds: [industrial-models/README.md](../industrial-models/README.md).

**Never edit** `industrial-models/configs/model_registry.yaml` or the checkpoint files. Each registry entry carries its
own SHA-256 (`entry_sha256`); any edit makes the system refuse the model.

## 2. The PIAD dataset

PIAD (Yang et al., CVPR 2025) is published by its authors: https://kaichen-yang.github.io/piad. **No licence was
found for it**, so no PIAD image is included in this repository. Get the dataset from the authors and keep it
read-only.

Tell the system where the dataset is, in **one** of these ways:

```bash
ln -s /path/to/PIAD_dataset data/PIAD_dataset           # default location (relative to this folder)
export PIAD_DATASET_ROOT=/path/to/PIAD_dataset          # or: environment variable (takes precedence)
```

On Windows: put (or copy) the folder at `data\PIAD_dataset`, or set `$env:PIAD_DATASET_ROOT`. The folder must contain
`Real/` and `Sim/`. To check the setting:

```bash
.venv/bin/python -c "from piad_ec.config import dataset_root, load_yaml; print(dataset_root(load_yaml('configs/dataset/piad.yaml')))"
```

Without the dataset the image folder `piad` is shown as unavailable and the start-up check prints a warning; the
system starts normally.

### Demo images

Demo Mode replays small folders of PIAD test images: `data/demo/mixed-line-v1/` (the **Mixed demo line**: good and
defective parts from every product category), `data/demo/parts-line-v1/` (36 images) and `data/demo/parts-faults-v1/`
(6 images plus deliberately broken files). Only their manifests are included (`data/demo/*.manifest.csv`). Rebuild the
folders from your dataset copy:

```bash
.venv/bin/python scripts/restore_demo_folders.py
```

Expected output: one line starting with `OK` per folder ("all SHA-256 verified"). The script only reads the dataset.
If a line says `SHA-256 differs`, your dataset copy differs from the one the project used.

## 3. What happens when something is missing

| Missing | What you see |
|---|---|
| Model weights | `scripts/demo.sh check`: `[FAIL] model registry and checkpoints: … missing` or `[FAIL] pretrained networks: …`, with the fix `python scripts/install_models.py --from <downloaded industrial-models folder>`. `up` refuses to start. |
| PIAD dataset | `check`: the `piad` folder root is reported as missing. The system starts; Demo Mode and the `piad` folder are unavailable. |
| Demo folders | `check`: `[WARN] demo folder parts-line-v1: … missing [...]` with the fix `scripts/restore_demo_folders.py`. The system starts; the **Mixed demo line** button is not shown. |

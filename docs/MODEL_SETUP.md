# Model files, dataset and demo images

The repository contains the code, configuration and small metadata files only. Three kinds of large or
licence-restricted files are **supplied separately**. This guide explains what they are and how to install them.

| What | Size | Needed for | How to get it |
|---|---|---|---|
| Trained checkpoints (edge EfficientAD-S, cloud PatchCore) | 2.88 GB, 32 files | **Starting the system** | Model bundle from the project owner (section 1) |
| Pretrained networks (Wide-ResNet-50-2, EfficientAD-S teacher) | 287 MB, 2 files | **Starting the system** | Public download (section 2) or the model bundle |
| PIAD dataset | 1.5 GB | **Starting the system** (see section 3) and the demo images | From the dataset authors; not redistributed here |
| Qwen3-4B-Instruct-2507 | 8.06 GB | Optional assistant language model | Public download (section 4) |

The exact list of the 34 required model files with their SHA-256 values is `models/MODEL_FILES.sha256`.
Details of every asset (size, role, licence, GitHub suitability): [../MODEL_ASSETS.md](../MODEL_ASSETS.md).

## 1. Trained checkpoints: the model bundle

The trained models were fitted on the PIAD dataset in the development project. **They are not public and are not
downloaded by any script.** The PIAD licence is unclear (section 3), so they should not be published either.

**On the machine that has the models** (for example the original development workstation), make a bundle folder.
This only reads the source folder:

```bash
scripts/export_model_bundle.sh /path/to/original/project /path/to/model-bundle
```

It copies the 34 files (about 3.2 GB) with their relative paths and checks every SHA-256. Copy the bundle folder to
the new PC (USB disk, `rsync`, …).

**On the new PC**, inside this folder:

```bash
scripts/import_models.sh /path/to/model-bundle
```

It copies the files into `models/`, checks every SHA-256 against `models/MODEL_FILES.sha256` and makes the trained
checkpoints read-only (the model registry refuses writable checkpoints). Expected last line:
`OK: all 34 model files present and verified; checkpoints are read-only.` With `--hardlink` the files are linked
instead of copied (only when the bundle is on the same disk and will be kept).

**Never edit** `configs/models/model_registry.yaml` or the checkpoint files. Each registry entry carries its own
SHA-256 (`entry_sha256`); any edit makes the system refuse the model.

## 2. Pretrained networks: public download

The two pretrained networks are public. They are also in the model bundle, so this step is only needed when you have
the checkpoints but not these two files:

```bash
scripts/download_pretrained.sh
```

| File | Source (pinned) | Licence |
|---|---|---|
| `models/pretrained/wide_resnet50_2.tv_in1k/model.safetensors` (276 MB) | Hugging Face `timm/wide_resnet50_2.tv_in1k`, revision `343c5fa59ca8a131e0cdf42144a641b36a0387c2` | BSD-3-Clause (torchvision weights, trained on ImageNet) |
| `models/pretrained/efficientad_teacher/efficientad_pretrained_weights/pretrained_teacher_small.pth` (10.8 MB) | anomalib GitHub release `efficientad_pretrained_weights` (zip, SHA-256 pinned in anomalib 2.7) | Apache-2.0 (anomalib repository; the release asset has no separate licence file) |

The script checks every file against its pinned SHA-256 and deletes a file that differs. It needs `curl` and
internet access. No account or token is needed.

## 3. The PIAD dataset

PIAD (Yang et al., CVPR 2025) is published by its authors: https://kaichen-yang.github.io/piad. **No licence was
found for it**, so no PIAD image is included in this repository. Get the dataset from the authors and keep it
read-only.

**Why it is needed to start the system:** the application's folder-replay source has a root named `piad` that points
to the dataset (`configs/app/default.yaml`, `folder_roots`). In the current implementation the backend and
`scripts/demo.sh check` stop with an error when that folder does not exist.

Tell the system where the dataset is, in **one** of these ways:

```bash
ln -s /path/to/PIAD_dataset data/PIAD_dataset           # default location (relative to this folder)
export PIAD_DATASET_ROOT=/path/to/PIAD_dataset          # or: environment variable (takes precedence)
```

or change `root:` in `configs/dataset/piad.yaml`. The folder must contain `Real/` and `Sim/`. To check the setting:

```bash
.venv/bin/python -c "from piad_ec.config import dataset_root, load_yaml; print(dataset_root(load_yaml('configs/dataset/piad.yaml')))"
```

### Demo images

The main demonstration replays two small folders of PIAD test images (`data/demo/parts-line-v1/`, 36 images, and
`data/demo/parts-faults-v1/`, 6 images plus deliberately broken files). Only their manifests are included
(`data/demo/*.manifest.csv`). Rebuild the folders from your dataset copy:

```bash
.venv/bin/python scripts/restore_demo_folders.py
```

Expected output: two lines starting with `OK`, one per folder ("all SHA-256 verified"). The script only reads the
dataset. If a line says `SHA-256 differs`, your dataset copy differs from the one the project used.

## 4. Optional: local language model (Qwen3-4B-Instruct-2507)

The assistant always works without a language model ("offline mode"). The optional local model is
`Qwen/Qwen3-4B-Instruct-2507` (licence Apache-2.0, not gated), pinned to revision
`cdbee75f17c01a7cc42f958dc650907174af0554`. It is 8.06 GB and is **not** included.

1. Install its packages: `.venv/bin/python -m pip install --require-hashes --no-deps -r requirements-llm.lock.txt`
2. Download it at the pinned revision (internet once, no token):

   ```bash
   HF_HUB_DISABLE_XET=1 .venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen3-4B-Instruct-2507', revision='cdbee75f17c01a7cc42f958dc650907174af0554', local_dir='models/llm/qwen3-4b-instruct-2507')"
   ```

3. Check: `scripts/demo.sh check --quick --llm`. The SHA-256 of each weight file is compared with
   `configs/assistant/llm_server.yaml` when the model server starts.

It needs about 11.5 GiB of free GPU memory when it starts (10 GiB cap plus 1.5 GiB kept for the inspection backend).
Use: [GENAI_GUIDE.md](GENAI_GUIDE.md).

## 5. What happens when something is missing

| Missing | What you see |
|---|---|
| Trained checkpoint | `scripts/demo.sh check`: `[FAIL] model registry and checkpoints: … missing` with the fix `scripts/import_models.sh BUNDLE_FOLDER`. `up` refuses to start. |
| Pretrained network | `check`: `[FAIL] pretrained networks: … missing [...]` with the fix `scripts/download_pretrained.sh`. |
| PIAD dataset | `check`: `[FAIL] folder root 'piad' (PIAD dataset): not found: data/PIAD_dataset`. The backend cannot start (it stops with `FileNotFoundError: PIAD dataset root not found …`). |
| Demo folders | `check`: `[FAIL] demo folder parts-line-v1: 36 files; missing [...]` with the fix `scripts/restore_demo_folders.py`. |
| Qwen model | `check --llm`: `[WARN] local language model: files … missing`. `up --llm` starts without it; the assistant stays offline. |

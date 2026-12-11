# industrial-models: model assets of PIAD-Inspect

Everything the application needs to load its anomaly-detection models is in this folder: the trained checkpoints, the
pretrained networks they are built on, the model configurations, the immutable model registry, the stored
evaluation results the decision thresholds come from, and the checksums.

The code finds this folder from the project root (`src/piad_ec/__init__.py`: `models_dir()`), never from an
absolute path, so the project works wherever it is cloned. To keep the weights somewhere else (another disk), set
`PIAD_MODELS_DIR` to that folder (absolute, or relative to the project root) before starting.

## Installing the weights

The weights are about 3.1 GB. That is too large for the Git repository (GitHub refuses files over 100 MB in Git
history, and 17 of these files are bigger), so they are published as three archives on the project's GitHub Release
[`models-v1`](https://github.com/sidGoswami725/PIAD---Inspect/releases/tag/models-v1). `scripts\install_windows.ps1`
downloads them automatically. To do it yourself:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\download_models_windows.ps1            # Windows
```

```bash
.venv/bin/python scripts/download_models.py                                              # Linux
```

| Archive | Contents | Size |
|---|---|---|
| `piad-models-patchcore-real.zip` | PatchCore checkpoints, 14 Real categories | 1.60 GB |
| `piad-models-patchcore-sim.zip` | PatchCore checkpoints, 16 Sim categories | 1.24 GB |
| `piad-models-efficientad-and-pretrained.zip` | EfficientAD-S checkpoints (2 categories), Wide-ResNet-50-2 backbone, EfficientAD-S teacher | 0.33 GB |

The script checks each archive against the SHA-256 in [`release_assets.json`](release_assets.json) before opening it,
checks each of the 34 files against [`MODEL_FILES.sha256`](MODEL_FILES.sha256), and makes the trained checkpoints
read-only (the registry refuses writable checkpoints). It can be repeated safely; a broken download resumes. Expected
last line:

```
OK: all 34 model files in ...\industrial-models are present and verified; checkpoints are read-only.
```

Other ways to install the same files (same checks):

| Situation | Command |
|---|---|
| The three archives were downloaded by hand (browser, USB disk) into a folder | `scripts\download_models_windows.ps1 -FromDir <folder>` |
| Another installation already has the files (a folder with `checkpoints\` and `pretrained\`) | `scripts\download_models_windows.ps1 -Bundle <its industrial-models folder>` |
| A mirror or a local test server | `scripts\download_models_windows.ps1 -BaseUrl <url>` or `PIAD_MODELS_BASE_URL` |
| Only check the installed files | `scripts\download_models_windows.ps1 -Verify` |

Maintainers rebuild the archives (reproducible: same files, same SHA-256) with `python scripts/build_model_release.py`.

## Folder layout

```
industrial-models/
├── README.md                     this file
├── MODEL_FILES.sha256            SHA-256 of the 34 weight files (paths relative to this folder)
├── release_assets.json           the GitHub Release archives: URL, size, SHA-256, file list
├── configs/
│   ├── patchcore.yaml            PatchCore model configuration (backbone, layers, coreset ratio, image size)
│   ├── patchcore_serving.yaml    how the cloud "serve-v1" entries were derived from the baselines (documentation)
│   ├── efficientad.yaml          EfficientAD-S model configuration
│   ├── weights.yaml              pinned pretrained networks (source, revision, SHA-256, licence, local path)
│   ├── external_assets.yaml      provenance of the EfficientAD teacher archive
│   └── model_registry.yaml       IMMUTABLE registry: the 5 model entries the application uses
├── evaluation/<run>/results.json         stored decision thresholds (tau) per category
├── predictions/<run>/image_scores.csv    stored per-image scores (validation scores, reference scores)
├── checkpoints/                  trained checkpoints        (downloaded; git-ignored)
└── pretrained/                   pretrained networks        (downloaded; git-ignored)
```

## The models

| Registry id | Role | Model | Categories | Checkpoints |
|---|---|---|---|---|
| `efficientad-s-pilot-70k/corrected` | edge (EXPERIMENTAL pilot) | EfficientAD-S, small PDN teacher (384 channels), 70,000 training steps, no ImageNet penalty | Sim/CL/Parts, Real/IL/11Filter | `checkpoints/20261110T132615Z_07_predict/{Sim__CL__Parts,Real__IL__11Filter}.pt` (2 × 21.5 MB) |
| `patchcore-256-v1/real/corrected/serve-v1` | cloud (served) | PatchCore, Wide-ResNet-50-2 layers 2+3, stored 10 % coreset, 9 neighbours, anomalib float32 search | 14 Real categories | `checkpoints/20261108T080505Z_07_predict/Real__*.pt` (1.60 GB) |
| `patchcore-256-v1/sim/corrected/serve-v1` | cloud (served) | as above | 16 Sim categories | `checkpoints/20261108T114205Z_07_predict/Sim__*.pt` (1.24 GB) |
| `patchcore-256-v1/real/corrected`, `…/sim/corrected` | baselines of the two serve-v1 entries | PatchCore | (same files) | (same files; kept so the integrity chain can be checked) |

Pretrained networks (`pretrained/`):

| File | Used by | Source | Licence |
|---|---|---|---|
| `wide_resnet50_2.tv_in1k/model.safetensors` (276 MB) | PatchCore feature extractor | Hugging Face `timm/wide_resnet50_2.tv_in1k`, revision `343c5fa59ca8a131e0cdf42144a641b36a0387c2` | BSD-3-Clause (torchvision ImageNet weights) |
| `efficientad_teacher/efficientad_pretrained_weights/pretrained_teacher_small.pth` (10.8 MB) | EfficientAD-S teacher | anomalib release `efficientad_pretrained_weights` | Apache-2.0 (anomalib repository) |

**Preprocessing** (both models, `src/piad_ec/predict/anomalib_models.py`): the image is decoded as RGB and resized as a
whole (no crop) to 256 × 256 pixels, bilinear with antialiasing. PatchCore then applies ImageNet normalisation
(mean 0.485/0.456/0.406, std 0.229/0.224/0.225); EfficientAD-S normalises inside the model. Scores are
"higher is more anomalous".

**Decision thresholds** (`configs/app/default.yaml`, `categories`): for the two edge categories the application reads
`evaluation/20261110T172632Z_04_evaluate` (edge tau at 1 % false-rejection rate on validation images) and the 80th
percentile of the stored edge validation scores in `predictions/20261110T132615Z_07_predict`; the cloud tau (5 %
false-rejection rate) comes from `evaluation/20261110T173155Z_04_evaluate` (Real) and
`evaluation/20261110T174805Z_04_evaluate` (Sim). These are a **demonstration** routing policy derived from
validation images, not a calibrated production policy. The `results.json` files are extracts holding only the
threshold values, with the SHA-256 of the full original record (`_extract.source_sha256`). The cloud service's
start-up self-check compares one score per category with `predictions/20261110T17*_17_patchcore_variants`.

## Integrity rules

* **Never edit** `configs/model_registry.yaml` or any checkpoint. Each registry entry carries its own SHA-256
  (`entry_sha256`) and every checkpoint its SHA-256; the application refuses a model whose entry or file changed.
* The registry records checkpoint paths as `models/checkpoints/...`, the name of this folder when the entries were
  sealed. The prefix `models/` means "inside this folder"; it is resolved by `model_path()` and is not a location on
  any machine. Three informational `weights.path` fields inside sealed entries still show the training machine's
  path; they are never used (the code uses `local_path`) and cannot be changed without breaking the seal.
* `python scripts/verify_models_windows.py` (Windows) loads all 32 trained models on the CPU and compares their scores
  with the stored ones.

## Redistribution note

The trained checkpoints were fitted on the PIAD dataset (Yang et al., CVPR 2025), for which no licence was found;
the PatchCore memory banks are features of PIAD training images. They are provided for reproducing this project's
results. The PIAD images themselves are not included (see [../THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)).

Not included (development material, not read by the application): the checkpoints of every other experiment run,
the ResNet-18 and medium EfficientAD teacher weights, the PIAD dataset, and the training/evaluation pipeline outputs.

# Model asset manifest

Every model file the application uses, with its role and whether it may be stored on GitHub. The machine-readable
list (SHA-256 + path) is [`models/MODEL_FILES.sha256`](models/MODEL_FILES.sha256). Installation:
[docs/MODEL_SETUP.md](docs/MODEL_SETUP.md).

GitHub limits (checked 2026-11-14 on GitHub's documentation): Git warns about files over 50 MiB and GitHub blocks files
over 100 MiB in normal Git history. The model files are therefore **not** in this repository: `models/` is
git-ignored except the checksum manifest.

## Required to start the system (34 files, 3.17 GB)

| Model | Files | Size | Needed at start-up | Needed for inference | Redistribution | GitHub |
|---|---|---|---|---|---|---|
| **Edge: EfficientAD-S pilot** (`efficientad-s-pilot-70k/corrected`, EXPERIMENTAL). Trained on PIAD Sim/CL/Parts and Real/IL/11Filter. | `models/checkpoints/20261110T132615Z_07_predict/{Real__IL__11Filter,Sim__CL__Parts}.pt` | 2 × 21.5 MB = 42.9 MB | Yes (backend) | Yes, every image | **Uncertain**: trained on PIAD (licence unclear) from the Apache-2.0 anomalib teacher. Do not publish until the PIAD terms are known. | Size would fit, but see licence |
| **Cloud: PatchCore serve-v1, Real** (`patchcore-256-v1/real/corrected/serve-v1`, 14 categories). Memory banks of PIAD image features. | `models/checkpoints/20261108T080505Z_07_predict/Real__*.pt` | 14 files, 1.60 GB (largest 144 MB) | Yes (cloud service loads all 30 categories) | Yes, escalated images | **Uncertain**: the memory banks are features of PIAD training images (licence unclear). | No: 9 of 14 files exceed 100 MB |
| **Cloud: PatchCore serve-v1, Sim** (`patchcore-256-v1/sim/corrected/serve-v1`, 16 categories) | `models/checkpoints/20261108T114205Z_07_predict/Sim__*.pt` | 16 files, 1.24 GB (largest 107 MB) | Yes | Yes | **Uncertain** (as above) | No: 3 files exceed 100 MB |
| **Wide-ResNet-50-2 backbone** (`wide_resnet50_2.tv_in1k`), feature extractor of PatchCore | `models/pretrained/wide_resnet50_2.tv_in1k/model.safetensors` | 276 MB | Yes | Yes | Public: Hugging Face `timm/wide_resnet50_2.tv_in1k` (BSD-3-Clause, torchvision ImageNet weights). Downloaded by `scripts/download_pretrained.sh`; not re-hosted here. | No (> 100 MB) |
| **EfficientAD-S teacher** (`pretrained_teacher_small.pth`) | `models/pretrained/efficientad_teacher/efficientad_pretrained_weights/pretrained_teacher_small.pth` | 10.8 MB | Yes (the edge model is built on it) | Yes | Public: anomalib GitHub release `efficientad_pretrained_weights` (Apache-2.0 repository; the asset has no own licence file). Downloaded by `scripts/download_pretrained.sh`. | Not needed (public source) |

Both PatchCore entries reuse the stored 10 % memory bank of the registered baselines `patchcore-256-v1/real/corrected`
and `patchcore-256-v1/sim/corrected` (same files; the registry keeps all five entries so the integrity chain can be
checked).

## Optional

| Model | Location | Size | Needed | Redistribution | GitHub |
|---|---|---|---|---|---|
| **Qwen3-4B-Instruct-2507** (assistant language model) | `models/llm/qwen3-4b-instruct-2507/` (downloaded at revision `cdbee75f17c01a7cc42f958dc650907174af0554`) | 8.06 GB | No: only for `scripts/demo.sh up --llm`; the assistant works offline without it | Apache-2.0 (model card); download from Hugging Face, do not re-host | No |

## Not included (development material)

Training checkpoints of every other run (about 17 GB: PaDiM baselines, other seeds, the official-protocol models,
EfficientAD snapshots every 5,000 steps), the ResNet-18 and EfficientAD medium-teacher weights (PaDiM / unused), the
PIAD dataset, and all research predictions, runs and reports. None of them is read by the application.

## Small evidence files that ARE included

The routing thresholds are computed at start-up from stored validation results. These small files are part of the
repository:

| File | What it is |
|---|---|
| `runs/04_evaluate/20261110T172632Z_04_evaluate/results.json` | Edge thresholds (tau at 1 % / 5 % FRR, validation images) of the EfficientAD-S pilot |
| `runs/04_evaluate/20261110T173155Z_04_evaluate/results.json`, `…174805Z…` | Cloud thresholds of PatchCore serve-v1 (Real / Sim) |
| `predictions/20261110T132615Z_07_predict/image_scores.csv` | Stored edge scores; the validation scores give the "confident normal" limit (80th percentile) |
| `predictions/20261110T171157Z_17_patchcore_variants/image_scores.csv`, `…172248Z…` | Stored cloud scores; used by the cloud service's start-up self-check and by the end-to-end test |

The three `results.json` files are **extracts**: they contain only the threshold values (`tau`), copied unchanged,
with the SHA-256 of the full original record (`_extract.source_sha256`). The score files contain dataset-relative
image paths and scores only.

# Licensing and third-party attribution

## This project's own code

**No licence has been chosen for this project yet.** Until the authors add a `LICENSE` file, the code is "all rights
reserved" by default: others may view it on GitHub but have no permission to reuse it. Choosing a licence is a
decision for the project authors.

## Data

| Asset | Status |
|---|---|
| **PIAD dataset** (Yang, Cao, Bai, Su, Tagliasacchi: "PIAD: Pose and Illumination agnostic Anomaly Detection", CVPR 2025, pp. 4734–4743; https://kaichen-yang.github.io/piad) | **No licence found.** No PIAD image is included. The demo folders are rebuilt from the user's own copy (`scripts/restore_demo_folders.py`). The files `data/demo/*.manifest.csv` and `industrial-models/predictions/*/image_scores.csv` list dataset-relative file names and model scores only. |
| Trained checkpoints (fitted on PIAD; the PatchCore memory banks are features of PIAD training images) | Not in the Git repository; shared separately (Google Drive copy of `industrial-models`) for reproducing its results. No PIAD licence was found, so the terms for redistributing models trained on it are unclear (see `industrial-models/README.md`). |

## Pretrained weights (included unchanged in the Google Drive copy of `industrial-models`, folder `pretrained/`)

| Asset | Licence | Source |
|---|---|---|
| Wide-ResNet-50-2 ImageNet weights (`timm/wide_resnet50_2.tv_in1k`, torchvision `IMAGENET1K_V1`) | BSD-3-Clause (as tagged on Hugging Face); trained on ImageNet | https://huggingface.co/timm/wide_resnet50_2.tv_in1k |
| EfficientAD-S teacher (`pretrained_teacher_small.pth`) | Apache-2.0 (anomalib repository; no separate licence file in the release asset) | https://github.com/open-edge-platform/anomalib/releases/tag/efficientad_pretrained_weights |

## Methods and main libraries

| Component | Reference / licence |
|---|---|
| PatchCore | Roth et al., "Towards Total Recall in Industrial Anomaly Detection", CVPR 2022. Implementation: anomalib. |
| EfficientAD | Batzner, Heckler, König, "EfficientAD: Accurate Visual Anomaly Detection at Millisecond-Level Latencies", WACV 2024. Implementation: anomalib. |
| anomalib 2.7 | Apache-2.0 (Akcay et al., ICIP 2022) |
| PyTorch 2.14, torchvision 0.29 | BSD-style |
| timm | Apache-2.0 |
| FastAPI, Uvicorn, Pydantic | MIT / BSD-3-Clause |

All Python packages and exact versions are listed in the `requirements*.lock.txt` files; each package keeps its own
licence.

## Fonts and icons in the web dashboard

| Asset | Licence |
|---|---|
| IBM Plex Sans and IBM Plex Mono (Latin-1 subsets, `src/piad_ec/app/static/fonts/`) | SIL Open Font License 1.1; full text in `src/piad_ec/app/static/fonts/OFL-IBM-Plex.txt` |
| Interface icons (`src/piad_ec/app/static/js/icons.js`) | Drawn for this project |

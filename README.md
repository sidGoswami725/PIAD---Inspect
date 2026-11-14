# Industrial visual inspection: edge–cloud anomaly detection

This application checks images of industrial parts for defects. A small, fast model (the **edge** model) scores every
image. A larger, more accurate model (the **cloud** model) is asked only when the small model is unsure. Every image
gets exactly one final decision, a command for a (simulated) reject gate, and a stored record. A web dashboard shows
everything live, and a read-only assistant answers questions about the stored records.

It is a research prototype from a student project. It was built and tested on one Linux PC with an NVIDIA GPU, using
the PIAD dataset (Pose and Illumination agnostic Anomaly Detection, CVPR 2025). This repository is the
**application only**: the research code, experiments, datasets and model files are not included (see
[Model files and data](#model-files-and-data)).

## Contents

1. [Main features](#main-features)
2. [How it works](#how-it-works)
3. [What is validated and what is not](#what-is-validated-and-what-is-not)
4. [Requirements](#requirements)
5. [Install](#install)
6. [Model files and data](#model-files-and-data)
7. [Start, use and stop](#start-use-and-stop)
8. [Tests](#tests)
9. [Troubleshooting](#troubleshooting)
10. [Limitations and known issues](#limitations-and-known-issues)
11. [Licensing](#licensing)
12. [Repository layout](#repository-layout)

## Main features

- One-command start and stop with real readiness checks: `scripts/demo.sh up` / `scripts/demo.sh down`.
- Real model scores and heatmaps for every image; uncertain images are escalated to the cloud model.
- Safe failure behaviour: if the cloud model gives no valid answer in time, the result is **REVIEW** (held for a
  person), never a guessed ACCEPT or REJECT. Inspections left undecided by a crash are recorded as SYSTEM_FAILURE at
  the next start.
- Image sources: folder replay (pre-recorded images), browser camera (for example a laptop camera through an SSH
  tunnel), and a camera attached to the PC.
- Dashboard pages: Live inspection, Production overview, Inspection history, Inspection detail (both heatmaps and a
  processing timeline), System health, Assistant. Live updates; CSV exports; analytics over any time range.
- Read-only assistant: offline rule-based answers by default; an optional local **Qwen3-4B** language model. It never
  runs SQL and never makes decisions, and every number in a language-model answer is checked against the stored facts.
- Single-image upload: an **Upload image** button on the Live page sends one PNG/JPEG (for example a phone photo)
  through the same pipeline and into the history.
- A repeatable demonstration sequence: `scripts/demo.sh present`.

## How it works

![Architecture](docs/figures/architecture.svg)

```
image ──► EDGE: EfficientAD-S scores the image and makes a heatmap (inside the backend, GPU)
              ├─ score clearly normal ───────► ACCEPT
              ├─ score clearly anomalous ────► REJECT
              └─ uncertain ──► CLOUD: PatchCore (separate service, 30 categories loaded)
                                  ├─ verdict in time ───► ACCEPT or REJECT
                                  └─ no valid verdict ──► REVIEW (held for a person)
          every decision ──► simulated actuator command + SQLite record + live dashboard update
```

| Part | Technology |
|---|---|
| Edge model | EfficientAD-S (anomalib 2.7), **EXPERIMENTAL pilot**, configured for 2 categories: Sim/CL/Parts and Real/IL/11Filter |
| Cloud model | PatchCore with a Wide-ResNet-50-2 backbone, 30 PIAD categories, in its own process (FastAPI, port 8001) |
| Backend and dashboard | FastAPI + Uvicorn (port 8000), plain JavaScript dashboard (no build step), Server-Sent Events |
| Storage | SQLite (WAL) + image/heatmap files in `data/app/<instance>/` |
| Decisions | Routing thresholds computed at start-up from stored validation results (`runs/04_evaluate/`, `predictions/`); 1-second deadline per image |
| Optional assistant model | Qwen3-4B-Instruct-2507 through Hugging Face Transformers, its own process (port 8002) |

Everything listens on `127.0.0.1` only. There is no login: use the dashboard on the PC itself or through an SSH
tunnel.

## What is validated and what is not

| Component | Status |
|---|---|
| Backend, database, dashboard, analytics, exports, history, offline assistant | **Implemented and tested** (automated tests; end-to-end runs in the development project) |
| Cloud PatchCore (30 categories) | **Implemented; experimentally validated** on PIAD (research benchmark). Served scores reproduce the stored research scores. |
| Edge EfficientAD-S | **Implemented; EXPERIMENTAL pilot.** Weaker than PatchCore and sensitive to lighting (see limitations). |
| Routing thresholds | **DEMO policy** derived from validation images; not calibrated for production. |
| Folder replay | **Implemented and tested** with the real models. |
| Single-image upload (dashboard button) | **Implemented and tested** with the real models (edge + cloud, offline and Qwen assistant modes). Tested with PIAD images, not with a real phone photo. |
| Browser camera | **Implemented; tested only with a synthetic browser camera.** A real laptop camera test is pending. |
| Device camera (camera attached to the PC) | **Implemented; not tested with real hardware.** |
| Actuator | **Simulated** only; no physical reject gate. |
| Local Qwen3-4B assistant | **Implemented and tested** on the development PC (resource test with the full stack). |
| "Cloud" over a real network | **Not tested**: the cloud service ran on the same PC (loopback). |

What was verified for **this release folder** is listed in [RELEASE_VERIFICATION.md](RELEASE_VERIFICATION.md).

## Requirements

- Linux x86-64; developed and tested on **Ubuntu 22.04**. Python **3.10**.
- **NVIDIA GPU with CUDA** (tested: RTX A4000, 16 GB, driver 580). The inspection system uses about **4 GB** of GPU
  memory; with the optional Qwen assistant about 12–13 GB, so that mode needs a 16 GB GPU.
- RAM: about 3.5 GB used by the two services (5 GB with Qwen); 16 GB recommended.
- Disk: about 7 GB (Python packages) + 3.2 GB (models) + 1.5 GB (dataset) + 8.1 GB (optional Qwen).
- The PIAD dataset and the trained model files (both supplied separately).

Details: [docs/INSTALLATION.md](docs/INSTALLATION.md#1-what-you-need).

## Install

```bash
git clone <repository-url> industrial-visual-inspection     # or copy the folder
cd industrial-visual-inspection
python3 -m venv .venv
.venv/bin/python -m pip install pip==25.1.1
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pip install -c requirements.lock.txt -r requirements-models.lock.txt
.venv/bin/python -m pip install --require-hashes --no-deps -r requirements-service.lock.txt
.venv/bin/python -m pip install -e . --no-deps
```

Step-by-step guide with checks: [docs/INSTALLATION.md](docs/INSTALLATION.md).

## Model files and data

Three things are **not** in the repository and must be supplied:

| What | Why not included | How to provide it |
|---|---|---|
| Trained checkpoints (32 files, 2.88 GB) | Too large for GitHub (12 files are over 100 MiB); trained on PIAD, whose licence is unclear | From the project owner as a "model bundle": `scripts/import_models.sh /path/to/model-bundle` |
| Pretrained networks (2 files, 287 MB) | Public; downloaded from their original sources | `scripts/download_pretrained.sh` (or included in the model bundle) |
| PIAD dataset (1.5 GB) | No licence found; not redistributed | Get it from the authors; `ln -s /path/to/PIAD_dataset data/PIAD_dataset`, then `.venv/bin/python scripts/restore_demo_folders.py` |

The optional Qwen3-4B model (8.06 GB) is downloaded separately at a pinned revision.

Guide: [docs/MODEL_SETUP.md](docs/MODEL_SETUP.md). Every asset with size, role and licence:
[MODEL_ASSETS.md](MODEL_ASSETS.md).

## Start, use and stop

```bash
scripts/demo.sh check          # every line [OK  ] or [WARN]; fix any [FAIL] (its fix: line says how)
scripts/demo.sh up demo        # start the cloud service and the backend (about 50 s); add --llm for the Qwen assistant
# open http://127.0.0.1:8000/app/ in a browser on this PC
scripts/demo.sh present demo   # the demonstration on pre-recorded images (press Enter for each step)
scripts/demo.sh status demo    # what is running
scripts/demo.sh down demo      # stop everything safely
```

- **Offline mode** (default): `scripts/demo.sh up demo`. The assistant answers with fixed rules.
- **With the local Qwen assistant**: `scripts/demo.sh up demo --llm` (after the one-time set-up in
  [docs/MODEL_SETUP.md](docs/MODEL_SETUP.md#4-optional-local-language-model-qwen3-4b-instruct-2507)). If the model
  cannot start, the system still starts and the assistant stays offline.
- **Folder replay**: on the Live page choose the folder root `demo`, the folder `parts-line-v1`, and press Start.
- **Single image (for example a phone photo)**: on the Live page, in the **Upload image** card, choose a PNG or JPEG
  file and its category, then click **Upload image**. The result (image, EfficientAD-S score and heatmap, PatchCore
  result if escalated, decision, simulated actuator command) appears on the right and is stored in the history
  (source "API upload"). Details and limits: [docs/RUN_SYSTEM.md, section 8.1](docs/RUN_SYSTEM.md#81-upload-a-single-image-for-example-a-phone-photo).
- **Browser camera**: from a laptop, open an SSH tunnel (`ssh -N -L 8000:127.0.0.1:8000 <user>@<gpu-pc>`), open
  `http://localhost:8000/app/`, choose **Browser camera** on the Live page. See [docs/CAMERA_SETUP.md](docs/CAMERA_SETUP.md).
- `<instance>` (here `demo`) is the name of a separate database; a new name starts empty. Data is stored in
  `data/app/<instance>/`.

Full guide: [docs/RUN_SYSTEM.md](docs/RUN_SYSTEM.md). Assistant: [docs/GENAI_GUIDE.md](docs/GENAI_GUIDE.md).

## Tests

```bash
.venv/bin/python -m pytest                                   # automated tests; GPU tests are skipped
PIAD_GPU_TESTS=1 HF_HUB_OFFLINE=1 .venv/bin/python -m pytest  # also the tests with the real models (stop the system first)
.venv/bin/python scripts/30_system_e2e.py                    # automated end-to-end run with the real models (stop the system first)
```

The tests need the model files installed (the backend verifies the checkpoints at start-up, also with mock models).
The dashboard tests use Google Chrome in headless mode and are skipped when it is not installed. A manual 28-part
checklist is in [docs/END_TO_END_TESTING.md](docs/END_TO_END_TESTING.md).

## Troubleshooting

`scripts/demo.sh check` names the problem and the fix for most start-up issues. More:
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

| Symptom | First thing to try |
|---|---|
| `[FAIL] model registry and checkpoints` | `scripts/import_models.sh /path/to/model-bundle` |
| `[FAIL] pretrained networks` | `scripts/download_pretrained.sh` |
| `[FAIL] folder root 'piad' (PIAD dataset)` | Link the dataset to `data/PIAD_dataset` or set `PIAD_DATASET_ROOT` |
| `[FAIL] demo folder …` | `.venv/bin/python scripts/restore_demo_folders.py` |
| `[FAIL] backend port 8000: in use` | `scripts/demo.sh status demo`, then `scripts/demo.sh down demo` |
| Status bar shows `cloud: unreachable` | `scripts/demo.sh cloud-start demo` (uncertain images are held for REVIEW meanwhile) |

## Limitations and known issues

- **The edge model is an EXPERIMENTAL pilot and is sensitive to lighting.** On the Filter category it rejects good
  parts because of a colour shift in the test lighting. No illumination correction is applied.
- **Routing thresholds are a DEMO policy**, not production thresholds. Edge models exist for only 2 of the 30
  categories.
- **The actuator is simulated.** No physical reject gate has been driven.
- **Physical cameras are not validated.** Camera images also look different from the PIAD images the models were
  trained on, so camera mode shows the acquisition path, not inspection quality.
- **One machine:** the "cloud" is a separate process on the same PC; no real network latency was measured.
- **No login or TLS:** keep the ports on `127.0.0.1` and use an SSH tunnel.
- **The PIAD dataset is required to start** in the current implementation (the backend's `piad` folder root must
  exist), even if you only use the demo folders or a camera.
- **GPU required:** the default configuration runs both models on CUDA; CPU-only operation is not tested.

## Licensing

**No licence has been chosen for this project's code yet** (no `LICENSE` file). Third-party models, libraries and the
dataset have their own terms: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Repository layout

```
README.md, MODEL_ASSETS.md, THIRD_PARTY_NOTICES.md, RELEASE_VERIFICATION.md
configs/      YAML configuration: app, cloud service, models + registry, dataset path, assistant, e2e test
src/piad_ec/  Python package: app (backend + dashboard), inference_service (cloud), service (decisions),
              acquisition, assistant, llm_server, ops (scripts/demo.sh), predict + inference (model adapters)
scripts/      demo.sh (operator tool), run_*.sh (single services), model and demo-data set-up, 30_system_e2e.py
models/       MODEL_FILES.sha256 (the model files themselves are supplied separately; git-ignored)
runs/, predictions/   small stored validation results the routing thresholds are computed from (do not edit)
data/demo/    demo-folder manifests (images rebuilt from your PIAD copy); data/app/ = runtime data (git-ignored)
docs/         guides
tests/        automated tests (pytest)
```

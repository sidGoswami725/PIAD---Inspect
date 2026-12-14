# PIAD Inspect: edge-cloud visual inspection with anomaly detection

PIAD Inspect checks images of industrial parts for defects. A fast **edge** model (EfficientAD-S) scores every image;
a stronger **cloud** model (PatchCore) is consulted only when the edge model is unsure. Every image gets exactly one
final decision (ACCEPT, REJECT, REVIEW or SYSTEM FAILURE), a command for a simulated reject gate, a stored record and
anomaly heatmaps. A web dashboard shows everything live, and a rule-based assistant answers questions about the
recorded inspections.

It is a research prototype from a student project, built on the PIAD dataset (Pose and Illumination agnostic Anomaly
Detection, CVPR 2025). It runs on **Windows 11 with the CPU only** and on **Linux with an NVIDIA GPU**. It needs no
API key, account or cloud service: everything runs on the local computer.

## Contents

1. [Features](#features)
2. [Architecture](#architecture)
3. [Research summary and presentation](#research-summary-and-presentation)
4. [Prerequisites](#prerequisites)
5. [Quick start on Windows](#quick-start-on-windows)
6. [Running on another PC (from GitHub)](#running-on-another-pc-from-github)
7. [Configuration and environment variables](#configuration-and-environment-variables)
8. [Inspection assistant](#inspection-assistant)
9. [Running the application](#running-the-application)
10. [Models and data](#models-and-data)
11. [Linux with an NVIDIA GPU](#linux-with-an-nvidia-gpu)
12. [Tests](#tests)
13. [Troubleshooting](#troubleshooting)
14. [What is validated, and limitations](#what-is-validated-and-limitations)
15. [Licensing](#licensing)
16. [Repository layout](#repository-layout)

## Features

- **Edge-cloud cascade with real models**: EfficientAD-S scores every image; uncertain images are escalated to
  PatchCore (Wide-ResNet-50-2 features, 30 categories loaded) running as a separate inference service.
- **Safe decisions**: if PatchCore gives no valid answer in time the image is held for **REVIEW**, never guessed;
  with no valid model score at all the result is **SYSTEM FAILURE** (actuator SAFE_HOLD). One decision and one actuator
  command per inspection; a late cloud result is stored but never changes a decision; a crash is recovered at restart.
- **Image sources**: folder replay of recorded images (any folder, including the PIAD layout with sub-folders and
  paths with spaces), single-image upload (for example a phone photo), the browser webcam, and a camera attached to the
  PC. **Automatic category**: in folder sessions every image's product category is taken from where it is stored.
- **Live pacing**: interval and speed of a running session can be changed at any time, without a restart; the active
  setting is shown and limits are enforced by the backend.
- **Demo Mode (Mixed demo line)**: 86 images covering all 30 product categories, good and defective, in one stream.
- **Dashboard** (`http://127.0.0.1:8000/app/`): Live inspection (image, both heatmaps, scores against thresholds,
  strongest-response region, conveyor of recent parts), Production overview, Inspection history, Inspection detail,
  Assistant, System health, Data management. Live updates, light and dark themes, works on phones.
- **Rule-based inspection assistant**: answers questions about results, defect rates, escalations, outages, sessions,
  latency, single inspections and maintenance checks with fixed rules over the stored records. Every number comes from
  the database and the facts used are shown under the answer. It is **not** a language model: no API key, no
  internet, nothing leaves the computer.
- **Data management**: storage use and record counts; CSV and ZIP export (records, images, heatmaps) of a session, a
  selection or a filter; image download; deletion of selected inspections or whole sessions with their files, behind a
  typed confirmation, with an audit record kept. Model weights, the dataset and demo folders are never touched.
- **One-command install, start and stop** with readiness checks (`scripts\install_windows.ps1`,
  `scripts\start_windows.ps1`, `scripts\stop_windows.ps1`).

## Architecture

![Architecture](docs/figures/architecture.svg)

```
image ──► EDGE: EfficientAD-S in the backend (score + heatmap)
             ├─ score at or below the normal threshold ──► ACCEPT
             ├─ score above the anomaly threshold ───────► REJECT
             └─ uncertain ──► CLOUD: PatchCore service (score + heatmap)
                                ├─ verdict in time ─────► ACCEPT or REJECT (cloud threshold)
                                └─ no valid verdict ────► REVIEW (held for a person)
       every decision ──► simulated actuator command + SQLite record + live dashboard update
```

| Part | Technology |
|---|---|
| Backend and dashboard | Python 3.10, FastAPI + Uvicorn on `127.0.0.1:8000`; dashboard in plain JavaScript modules (no build step), served by the backend; live updates by Server-Sent Events |
| Edge model | EfficientAD-S (anomalib 2.7), inside the backend; pilot model for Sim/CL/Parts and Real/IL/11Filter |
| Cloud model | PatchCore (anomalib 2.7, Wide-ResNet-50-2), separate FastAPI service on `127.0.0.1:8001`, 30 PIAD categories |
| Model assets | [`industrial-models/`](industrial-models/README.md): checkpoints, pretrained networks, model configurations, immutable registry, thresholds, checksums |
| Decisions | Routing thresholds computed at start-up from the stored validation results in `industrial-models/evaluation/` and `industrial-models/predictions/`; a decision deadline and a maximum PatchCore wait |
| Storage | SQLite (WAL) + image and heatmap files in `data/app/<instance>/` |
| Assistant | Fixed rules map a question to read-only query functions over the stored records; template answers with the facts shown; no language model |
| Operator tool | `python -m piad_ec.ops` (check, up, down, status, present, cloud-stop / cloud-start), wrapped by `scripts\*_windows.ps1` and `scripts/demo.sh` |

There is no separate frontend server: the backend serves the dashboard. Everything listens on `127.0.0.1` only.

## Research summary and presentation

The models in this repository come from the research part of the project:

- **Dataset audit.** In the official PIAD split, 349 of the 895 good test images are effectively identical to a
  training image. We report results on a corrected split that removes those training images. On it, PatchCore's mean
  image AUROC on the Sim categories falls from 0.898 to 0.810.
- **Cloud model.** PatchCore was stronger than PaDiM in 12 of 13 Real and 14 of 16 Sim categories. The production
  models reach a mean image AUROC of 0.851 over the 30 categories (seed 0, corrected split).
- **Thresholds.** A threshold set for 5 % false rejections on held-out viewpoints gave 0–78 % on the Real test images.
  Ranking quality alone does not give good decisions. Thresholds need at least 3 validation viewpoint blocks.
- **Edge model.** EfficientAD-S is smaller and faster but weaker (image AUROC 0.706 on Parts), and it fails under a
  lighting change (0.282 on Filter), so it remains an experimental pilot.

The final presentation (editable PPTX and PDF) and the sources of its numbers are in
[docs/presentation/](docs/presentation/).

## Prerequisites

| | Windows 11 (CPU) | Linux (GPU) |
|---|---|---|
| Python | 3.10.11 (`winget install --id Python.Python.3.10 --version 3.10.11 --scope user`) | 3.10 |
| Hardware | any x86-64 CPU, 16 GB RAM (the system uses about 4.4 GB) | NVIDIA GPU with CUDA 13 driver, 16 GB RAM |
| Disk | about 2 GB (Python packages) + 3.1 GB (model folder) | about 7 GB + 3.1 GB |
| Internet | for the installation only (Python packages) | same |
| Dataset | optional: the PIAD dataset for Demo Mode and the demo folders (supplied separately, [docs/MODEL_SETUP.md](docs/MODEL_SETUP.md#2-the-piad-dataset)) | same |
| Browser | Chrome or Edge | Chrome or Firefox |

## Quick start on Windows

All commands are PowerShell, run **inside this folder** (the one that contains `scripts\`). Full guide with every
detail and the measured CPU performance: [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md).

```powershell
# 1. one-time installation: Python environment, packages (CPU-only PyTorch), model weights (from the industrial-models
#    folder, which must first be put into this folder, see "Running on another PC"; SHA-256 checked), demo images if
#    the PIAD dataset is available, checks
powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1

# 2. start (or double-click scripts\start_windows.cmd); opens http://127.0.0.1:8000/app/
powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1

# 3. stop (or double-click scripts\stop_windows.cmd)
powershell -ExecutionPolicy Bypass -File scripts\stop_windows.ps1
```

Nothing needs to be activated: the scripts call `.venv\Scripts\python.exe` directly. To work in the environment by
hand: `.\.venv\Scripts\Activate.ps1`.

## Running on another PC (from GitHub)

Step by step for anyone setting the system up on their own Windows computer (tested on Windows 11). Nothing in the repository
depends on the computer it was made on: all paths are relative to the folder you clone into.

**1. Install the prerequisites** (once per computer)

- Python **3.10.11** (PowerShell): `winget install --id Python.Python.3.10 --version 3.10.11 --scope user`
  (or the installer from python.org; tick "py launcher"). Other Python versions are not supported.
- Git (optional; you can download the ZIP instead): `winget install --id Git.Git`
- About 6 GB of free disk space and an internet connection for the installation. Chrome or Edge.

**2. Get the code**

```powershell
cd $HOME\Documents
git clone https://github.com/sidGoswami725/PIAD---Inspect.git
cd PIAD---Inspect
```

Without Git: on the GitHub page choose **Code > Download ZIP**, extract it, open PowerShell in the extracted folder
(the one that contains `scripts\`) and unblock the downloaded scripts once:
`Get-ChildItem -Recurse | Unblock-File`

**3. Add the model folder** (about 3.1 GB)

The trained models are too large for GitHub, so they are shared separately as one folder named `industrial-models`
(Google Drive link: _to be added by the repository owner_). Download it (if it arrives as `.zip` files, extract them)
and **put the `industrial-models` folder into the project folder**, the one that contains `scripts\`. The project
already has a small `industrial-models` folder (configurations only): let Windows merge the two folders; when it asks
about files with the same name, either choice is fine (they are identical).

```
PIAD---Inspect\
├── scripts\
├── src\
└── industrial-models\        <- merged: configs\, evaluation\, predictions\ + checkpoints\, pretrained\
```

Putting the `industrial-models` folder **next to** the project folder (in the same parent folder) works too: the
installer then copies the weights in.

**4. Install** (once)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1
```

The installer creates `.venv`, installs the packages (CPU-only PyTorch, about 1 GB download, no GPU needed), checks
all 34 model files against their SHA-256, marks the trained checkpoints read-only (the application requires it) and
runs the pre-start checks. It can be run again safely. If it says model files are missing, the model folder is not
in the right place or is incomplete; fix that and run it again.

**5. (Optional) Add the PIAD dataset** — only needed for Demo Mode and the `piad` image folder. Get it from its
authors ([docs/MODEL_SETUP.md](docs/MODEL_SETUP.md#2-the-piad-dataset)), put it at `data\PIAD_dataset` (it must
contain `Real\` and `Sim\`), or copy `.env.example` to `.env` and set `PIAD_DATASET_ROOT` there. Then rebuild the demo
images:

```powershell
.\.venv\Scripts\python.exe scripts\restore_demo_folders.py
```

Without the dataset everything else works: uploads, live camera, watched folders, history, analytics, exports and
the assistant.

**6. Start, use, stop**

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1   # or double-click scripts\start_windows.cmd
```

The first start takes about 2 minutes (30 models are loaded). Then open **http://127.0.0.1:8000/app/** in Chrome or
Edge. To stop: `powershell -ExecutionPolicy Bypass -File scripts\stop_windows.ps1` (or double-click
`scripts\stop_windows.cmd`).

**7. Check the installation** (optional): `powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1`.
Problems: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). Linux with an NVIDIA GPU:
[Linux with an NVIDIA GPU](#linux-with-an-nvidia-gpu).

## Configuration and environment variables

Settings live in YAML files under `configs/`; environment variables override some of them. On Windows the scripts read
an optional **`.env` file** in this folder (copy [.env.example](.env.example)); `.env` is git-ignored. On Linux export
the variables in the shell. No variable is required.

| Variable | Purpose | Default |
|---|---|---|
| `PIAD_DATASET_ROOT` | the PIAD dataset folder (contains `Real` and `Sim`) | `data/PIAD_dataset`; the Windows scripts also look for `..\PIAD_dataset` |
| `PIAD_MODELS_DIR` | the model folder | `industrial-models` |
| `PIAD_APP_DATA_DIR` | where databases, images, heatmaps and logs are stored | `data/app` |
| `PIAD_EDGE_DEVICE`, `PIAD_INFER_DEVICE` | torch device of the edge model / cloud service | `cuda`; the Windows scripts set `cpu` |
| `PIAD_LOG_LEVEL` | log level | `INFO` |

Main configuration files:

| File | What it sets |
|---|---|
| `configs/app/default.yaml` | backend: port, categories and routing, decision deadline 1000 ms and PatchCore wait 500 ms (GPU timing), image sources, assistant limits |
| `configs/app/windows_cpu_demo.yaml` | used by default on Windows: deadline 5000 ms and PatchCore wait 2500 ms (CPU inference), all 30 categories (28 PatchCore-only), sub-folders included (`start_windows.ps1 -OriginalTiming` uses `default.yaml`) |
| `configs/inference_service/cloud.yaml` | cloud PatchCore service: port 8001, the 30 categories |
| `configs/dataset/piad.yaml` | dataset location |
| `industrial-models/configs/` | model configurations and the immutable model registry ([industrial-models/README.md](industrial-models/README.md)) |

Do not edit anything in `industrial-models/` except by the model installation script: the model integrity checks and the routing
thresholds depend on it.

## Inspection assistant

The **Assistant** page answers questions in plain English: "How many inspections were rejected today?", "Why was
inspection 1a2b3c4d escalated?", "What happened when the cloud service was unavailable?", "What maintenance checks do
you recommend?". It is part of the backend.

How it works, honestly stated: it is **rule-based**. Fixed rules recognise the question and choose one of a fixed set
of read-only query functions (counts and rates, trends, latency, reliability, single inspections with scores,
thresholds and heatmap regions, sessions, rule-based maintenance and operations checks). The answer is a template
filled with the retrieved values, and the stored facts it used are shown under it, with links. Answers are labelled
`built-in rules · stored data`. It understands follow-up questions and asks when a question is ambiguous.

It does not generate free text, does not use a language model, an API key or the internet, and answers immediately.
It is read-only: it cannot change decisions, thresholds, routing or models, and it refuses requests for SQL,
credentials, file paths or configuration. Maintenance checks are suggestions triggered by stored evidence, never
diagnosed physical causes. Guide and example questions: [docs/ASSISTANT_GUIDE.md](docs/ASSISTANT_GUIDE.md).

## Running the application

**Complete application (recommended)**: `scripts\start_windows.ps1` on Windows, `scripts/demo.sh up demo` on Linux.
It checks the installation, starts the cloud PatchCore service, waits until all 30 categories are loaded and
self-checked, starts the backend (which also serves the dashboard), waits until it is ready and prints a summary.
Start-up takes about 2 minutes on a laptop CPU, under a minute on a GPU. Then open **http://127.0.0.1:8000/app/**.

| Task | Windows (PowerShell) | Linux |
|---|---|---|
| Check the installation | `powershell -ExecutionPolicy Bypass -File scripts\check_windows.ps1` | `scripts/demo.sh check` |
| Start | `powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1` | `scripts/demo.sh up demo` |
| Status | `powershell -ExecutionPolicy Bypass -File scripts\status_windows.ps1` | `scripts/demo.sh status demo` |
| Demonstration sequence | `powershell -ExecutionPolicy Bypass -File scripts\present_windows.ps1` | `scripts/demo.sh present demo` |
| Cloud outage / back | `scripts\demo_windows.ps1 cloud-stop demo` / `cloud-start demo` | `scripts/demo.sh cloud-stop demo` / `cloud-start demo` |
| Stop | `powershell -ExecutionPolicy Bypass -File scripts\stop_windows.ps1` | `scripts/demo.sh down demo` |

**Backend and cloud service separately** (for development; same environment variables as above):

```powershell
.\.venv\Scripts\python.exe -m piad_ec.inference_service            # cloud PatchCore service, port 8001
.\.venv\Scripts\python.exe -m piad_ec.app --config configs/app/windows_cpu_demo.yaml   # backend + dashboard, port 8000
```

The dashboard (the "frontend") is static files in `src/piad_ec/app/static/` served by the backend at `/app/`; there is
nothing to build or start separately. Without the cloud service the backend runs in a degraded mode in which uncertain
images go to REVIEW.

**Using it**

- **Demo Mode**: on the Live page click **Use** on *Mixed demo line* (86 images, all 30 categories, category detected
  per image), then **Start session**. `parts-line-v1` / `parts-faults-v1` are the Sim/CL/Parts demo lines. Needs the
  demo folders, which are rebuilt from the PIAD dataset ([docs/MODEL_SETUP.md](docs/MODEL_SETUP.md#demo-images)).
- **Your own images**: Location *PIAD dataset* or *My images* (`data/images/`), open a folder, keep *Include
  sub-folders* on for the PIAD layout (`test/good`, `test/<defect>`; `ground_truth` mask folders are skipped), choose
  a category or *Automatic*, **Start session**. A folder without images says where the images are.
- **Live pacing**: change *Interval* or *Speed* in the *Live pacing* panel while the session runs; *Active* shows the
  setting in force. On a CPU keep at least 1000 ms per image for PatchCore-only categories (the form proposes 3000 ms).
- **Single image**: *Inspect one image* → choose a PNG/JPEG → **Inspect image**.
- **Assistant**: ask in plain language or click a suggested question; follow-up questions keep the context.
- **Data management**: page *Data management* (storage, sessions with ZIP/CSV/delete, orphan cleanup); in *Inspection
  history* select rows for ZIP/CSV export or deletion; *Inspection detail* has image download, ZIP and delete.
  Deletion asks you to type `delete`; recently decided items and the running session are refused.

More: [docs/RUN_SYSTEM.md](docs/RUN_SYSTEM.md) and [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md#10-folder-replay).

## Models and data

| What | Where | Notes |
|---|---|---|
| 32 trained checkpoints (EfficientAD-S pilot, PatchCore Real and Sim) + 2 pretrained networks | `industrial-models/checkpoints/`, `industrial-models/pretrained/` (3.1 GB) | Too large for Git: shared separately as a complete `industrial-models` folder ([Running on another PC](#running-on-another-pc-from-github)); put it into the project folder and the installer (`scripts/install_models.py`) checks and installs the weights. Verified by SHA-256 against `industrial-models/MODEL_FILES.sha256`; checkpoints must be read-only. |
| Model configurations, registry, thresholds, checksums | `industrial-models/configs/`, `evaluation/`, `predictions/` | in the repository; never edit |
| PIAD dataset | `data/PIAD_dataset` or `PIAD_DATASET_ROOT` | optional; read-only; not redistributed (no licence found) |
| Demo images | `data/demo/mixed-line-v1/`, `parts-line-v1/`, `parts-faults-v1/` | rebuilt from the dataset by `scripts/restore_demo_folders.py` (only the manifests are in Git) |

Model list, preprocessing, thresholds and the installation options (verify only, copying by hand):
[industrial-models/README.md](industrial-models/README.md). Dataset and demo images: [docs/MODEL_SETUP.md](docs/MODEL_SETUP.md).

## Linux with an NVIDIA GPU

```bash
python3 -m venv .venv
.venv/bin/python -m pip install pip==25.1.1
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pip install -c requirements.lock.txt -r requirements-models.lock.txt
.venv/bin/python -m pip install --require-hashes --no-deps -r requirements-service.lock.txt
.venv/bin/python -m pip install -e . --no-deps
.venv/bin/python scripts/install_models.py           # after putting the separate industrial-models folder into this folder
ln -s /path/to/PIAD_dataset data/PIAD_dataset            # optional: Demo Mode
.venv/bin/python scripts/restore_demo_folders.py         # optional: Demo Mode
scripts/demo.sh check && scripts/demo.sh up demo
```

Step by step: [docs/INSTALLATION.md](docs/INSTALLATION.md).

## Tests

```powershell
powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1                # automated tests (pytest)
powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1 -Models        # real models: scores vs stored scores, latency, RAM
powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1 -Pipeline      # end-to-end with the real models (~20 min)
```

On Linux: `.venv/bin/python -m pytest` (add `PIAD_GPU_TESTS=1` for the real-model tests) and
`scripts/30_system_e2e.py`. Stop the application before running the real-model tests. Results:
[RELEASE_VERIFICATION.md](RELEASE_VERIFICATION.md) and
[docs/WINDOWS_SETUP.md, section 17](docs/WINDOWS_SETUP.md#17-verification-and-tests).

## Troubleshooting

`scripts\check_windows.ps1` (Windows) or `scripts/demo.sh check` (Linux) names most problems and their fix.

| Symptom | First thing to try |
|---|---|
| `running scripts is disabled on this system` | use `powershell -ExecutionPolicy Bypass -File ...` as shown |
| `[FAIL] model registry and checkpoints` or `[FAIL] pretrained networks` | put the separate `industrial-models` folder into the project folder and run `scripts\install_models_windows.ps1` (it installs only what is missing or wrong); `-Verify` only checks |
| Installer: `34 of 34 model files missing` | the separate `industrial-models` folder is not in (or next to) the project folder, or is incomplete; copy it there (merge) and run the installer again |
| Mixed demo line not shown / `piad` folder unavailable | the PIAD dataset is not set up: put it at `data\PIAD_dataset` or set `PIAD_DATASET_ROOT` (in `.env` on Windows), then `.venv\Scripts\python.exe scripts\restore_demo_folders.py` |
| `[FAIL] backend port 8000: in use` | `scripts\status_windows.ps1`, then `scripts\stop_windows.ps1` |
| Status bar shows `cloud: unreachable` | `scripts\demo_windows.ps1 cloud-start demo`; uncertain images are held for REVIEW meanwhile |
| Many REVIEW results on a CPU | start without `-OriginalTiming` and use a 3000 ms replay interval |

More: [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md#15-troubleshooting), [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## What is validated, and limitations

| Component | Status |
|---|---|
| Backend, database, dashboard, analytics, exports, deletion, history, assistant | implemented and tested (automated tests; end-to-end runs with the real models) |
| Assistant | rule-based: it answers the question shapes it knows (see the guide) and otherwise lists what it can answer; it does not hold a free conversation |
| Cloud PatchCore (30 categories) | experimentally validated on PIAD; served scores reproduce the stored research scores (GPU exactly, CPU within 1.4e-5) |
| Edge EfficientAD-S | **pilot**: weaker than PatchCore and sensitive to lighting (rejects good Filter parts under the test lighting) |
| Routing thresholds | a **demo policy** derived from validation images, not calibrated for production; edge models exist for 2 of the 30 categories |
| PatchCore thresholds | set for a 5 % false-reject rate on validation images; some categories then accept real defects (measured: on Real/CL/01Valve, defect scores 1.98–2.58 against a threshold of 3.23, so the defective valves tested were accepted). Thresholds are deliberately unchanged |
| CPU throughput | about 2 s per image when both models run; with no interval between images the queue overflows and uncertain images end in SYSTEM FAILURE (fail-safe) |
| Folder replay, single-image upload | tested with the real models on Windows (CPU) and Linux (GPU) |
| Browser camera, device camera | implemented; not validated with physical cameras |
| Actuator | **simulated** only |
| "Cloud" | a separate process on the same computer; no real network latency measured |

Images of objects other than the trained PIAD parts (for example arbitrary phone photos) are out of distribution: the
result demonstrates the pipeline, not a reliable quality verdict. There is no login or TLS: keep the services on
`127.0.0.1`.

## Licensing

**No licence has been chosen for this project's code yet** (no `LICENSE` file). Third-party models, libraries and the
dataset have their own terms: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Repository layout

```
README.md, THIRD_PARTY_NOTICES.md, RELEASE_VERIFICATION.md, .env.example
industrial-models/  model assets: configs + immutable registry, thresholds (evaluation/, predictions/), checksums,
                    checkpoints/ and pretrained/ come from the separate model folder (git-ignored)
configs/      YAML configuration: app (default + Windows CPU timing), cloud service, dataset
src/piad_ec/  Python package: app (backend + dashboard in app/static), inference_service (cloud), service (decisions),
              acquisition, assistant (rule-based), ops (operator tool), predict + inference (models)
scripts/      Windows: *_windows.ps1 / .cmd, verify_*_windows.py; Linux: demo.sh, run_*.sh;
              install_models.py, restore_demo_folders.py, 30_system_e2e.py
data/demo/    demo-folder manifests; data/app/ = runtime data (git-ignored)
docs/         guides: WINDOWS_SETUP, INSTALLATION, MODEL_SETUP, RUN_SYSTEM, END_TO_END_TESTING, CAMERA_SETUP,
              ASSISTANT_GUIDE, TROUBLESHOOTING; presentation/ = final project presentation (PPTX, PDF)
tests/        automated tests (pytest)
requirements*.txt / *.in   pinned dependencies: Linux (CUDA) locks and requirements-windows-*.lock.txt (CPU)
```

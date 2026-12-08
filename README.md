# PIAD Inspect: edge-cloud visual inspection with anomaly detection

PIAD Inspect checks images of industrial parts for defects. A fast **edge** model (EfficientAD-S) scores every image;
a stronger **cloud** model (PatchCore) is consulted only when the edge model is unsure. Every image gets exactly one
final decision (ACCEPT, REJECT, REVIEW or SYSTEM FAILURE), a command for a simulated reject gate, a stored record and
anomaly heatmaps. A web dashboard shows everything live, and an AI assistant answers questions about the recorded
inspections and the system itself.

It is a research prototype from a student project, built on the PIAD dataset (Pose and Illumination agnostic Anomaly
Detection, CVPR 2025). It runs on **Windows 11 with the CPU only** and on **Linux with an NVIDIA GPU**.

## Contents

1. [Features](#features)
2. [Architecture](#architecture)
3. [Prerequisites](#prerequisites)
4. [Quick start on Windows](#quick-start-on-windows)
5. [Configuration and environment variables](#configuration-and-environment-variables)
6. [AI assistant (language model)](#ai-assistant-language-model)
7. [Running the application](#running-the-application)
8. [Model files and data](#model-files-and-data)
9. [Linux with an NVIDIA GPU](#linux-with-an-nvidia-gpu)
10. [Tests](#tests)
11. [Troubleshooting](#troubleshooting)
12. [What is validated, and limitations](#what-is-validated-and-limitations)
13. [Licensing](#licensing)
14. [Repository layout](#repository-layout)

## Features

- **Edge-cloud cascade with real models**: EfficientAD-S scores every image; uncertain images are escalated to
  PatchCore (Wide-ResNet-50-2 features, 30 categories loaded) running as a separate inference service.
- **Safe decisions**: if PatchCore gives no valid answer in time the image is held for **REVIEW**, never guessed;
  with no valid model score at all the result is **SYSTEM FAILURE** (actuator SAFE_HOLD). One decision and one actuator
  command per inspection; a late cloud result is stored but never changes a decision; a crash is recovered at restart.
- **Image sources**: folder replay of recorded images, single-image upload (for example a phone photo), the browser
  webcam, and a camera attached to the PC.
- **Dashboard** (`http://127.0.0.1:8000/app/`): Live inspection with both heatmaps and a processing timeline,
  Production overview with analytics and CSV export, Inspection history with filters, Inspection detail, System health,
  AI assistant. Live updates, light and dark themes, works on narrow screens.
- **AI assistant**: answers from the stored records and the active configuration through read-only query functions;
  with an API key it uses a language model (Anthropic Claude, or any OpenAI-compatible endpoint), every number in the
  model's answer is checked against the retrieved data, and it falls back to built-in rules when no model is available.
- **One-command start and stop** with readiness checks (`scripts\start_windows.ps1` / `scripts\stop_windows.ps1`).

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
| Decisions | Routing thresholds computed at start-up from stored validation results (`runs/04_evaluate/`, `predictions/`); a decision deadline and a maximum PatchCore wait |
| Storage | SQLite (WAL) + image and heatmap files in `data/app/<instance>/` |
| Assistant | Read-only query functions over the records; optional language model (Anthropic Claude or OpenAI-compatible API) |
| Operator tool | `python -m piad_ec.ops` (check, up, down, status, present, cloud-stop / cloud-start), wrapped by `scripts\*_windows.ps1` and `scripts/demo.sh` |

There is no separate frontend server: the backend serves the dashboard. Everything listens on `127.0.0.1` only.

## Prerequisites

| | Windows 11 (CPU) | Linux (GPU) |
|---|---|---|
| Python | 3.10.11 (`winget install --id Python.Python.3.10 --version 3.10.11 --scope user`) | 3.10 |
| Hardware | any x86-64 CPU, 16 GB RAM (the system uses about 4.4 GB) | NVIDIA GPU with CUDA 13 driver, 16 GB RAM |
| Disk | about 2 GB (Python packages) + 3.0 GB (models) + 1.4 GB (dataset) | about 7 GB + 3.0 GB + 1.4 GB |
| Model files | the 34 trained checkpoints and pretrained networks in `models/` ([Model files and data](#model-files-and-data)) | same |
| Dataset | the PIAD dataset (supplied separately) | same |
| Browser | Chrome or Edge | Chrome or Firefox |
| AI assistant (optional) | internet access and an API key | same |

## Quick start on Windows

All commands are PowerShell, run **inside this folder** (the one that contains `scripts\`). Full guide with every
detail and the measured CPU performance: [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md).

```powershell
# 1. one-time installation: Python environment, packages (CPU-only PyTorch), model check, demo images, checks
powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1

# 2. optional: enable the AI assistant's language model
Copy-Item .env.example .env
notepad .env                      # set ANTHROPIC_API_KEY=... (see "AI assistant" below)

# 3. start (or double-click scripts\start_windows.cmd); opens http://127.0.0.1:8000/app/
powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1

# 4. stop (or double-click scripts\stop_windows.cmd)
powershell -ExecutionPolicy Bypass -File scripts\stop_windows.ps1
```

Nothing needs to be activated: the scripts call `.venv\Scripts\python.exe` directly. To work in the environment by
hand: `.\.venv\Scripts\Activate.ps1`.

## Configuration and environment variables

Settings live in YAML files under `configs/`; environment variables override some of them. On Windows the scripts read
a **`.env` file** in this folder (copy [.env.example](.env.example)); values are never printed and `.env` is
git-ignored. On Linux export the variables in the shell.

| Variable | Purpose | Default |
|---|---|---|
| `ANTHROPIC_API_KEY` | API key for the assistant's Claude language model | not set (offline assistant) |
| `PIAD_ASSISTANT_PROVIDER` | `anthropic`, `openai_compatible` or `none` | `anthropic` |
| `PIAD_ASSISTANT_MODEL` | language-model id, e.g. `claude-opus-5-5` | Windows: `claude-opus-5-5` when a key is set |
| `PIAD_ASSISTANT_BASE_URL`, `PIAD_ASSISTANT_API_KEY` | endpoint and key of an OpenAI-compatible provider | not set |
| `PIAD_ASSISTANT_TIMEOUT_S` | time limit of one assistant answer | 60 |
| `PIAD_DATASET_ROOT` | the PIAD dataset folder (contains `Real` and `Sim`) | `data/PIAD_dataset`; the Windows scripts also find `..\PIAD_dataset\PIAD_dataset` |
| `PIAD_APP_DATA_DIR` | where databases, images, heatmaps and logs are stored | `data/app` |
| `PIAD_EDGE_DEVICE`, `PIAD_INFER_DEVICE` | torch device of the edge model / cloud service | `cuda`; the Windows scripts set `cpu` |
| `PIAD_LOG_LEVEL` | log level | `INFO` |

Main configuration files:

| File | What it sets |
|---|---|
| `configs/app/default.yaml` | backend: port, categories and routing, decision deadline 1000 ms and PatchCore wait 500 ms (GPU timing), image sources, assistant |
| `configs/app/windows_cpu_demo.yaml` | identical except deadline 5000 ms and PatchCore wait 2500 ms, so that escalation fits CPU inference; used by default on Windows (`start_windows.ps1 -OriginalTiming` uses `default.yaml`) |
| `configs/inference_service/cloud.yaml` | cloud PatchCore service: port 8001, the 30 categories |
| `configs/dataset/piad.yaml` | dataset location |

Do not edit `configs/models/model_registry.yaml`, `runs/04_evaluate/` or `predictions/`: the model integrity checks and
the routing thresholds depend on them.

## AI assistant (language model)

The assistant (dashboard page **AI assistant**) is part of the backend, not a separate chatbot. For every question it
calls read-only query functions over the inspection database and the active configuration (counts and rates, trends,
latency, reliability, individual inspections, sessions, system status, how the system works), then answers.

| Mode | When | How answers are produced |
|---|---|---|
| Language model | an API key and model are configured | the model chooses the query functions and writes the answer; every number in it must appear in the retrieved data, otherwise the text is withheld and the data is shown instead |
| Offline | no key, or the model fails or times out | built-in rules write the answer from the same data; a notice says so when the model was unavailable |

Every answer shows which mode produced it and the stored facts it is based on. The assistant cannot change decisions,
thresholds, routing or models, and never reveals credentials or file locations.

**Set up Claude** (needs internet): create a key at `console.anthropic.com`, then in `.env`:

```
ANTHROPIC_API_KEY=sk-ant-...
PIAD_ASSISTANT_MODEL=claude-opus-5-5     # optional on Windows (default); faster: claude-sonnet-5-5, claude-haiku-5-5
```

Restart the application. The start summary and the assistant page show `language model` mode; without a key they show
`offline mode` and the reason. **Another provider**: set `PIAD_ASSISTANT_PROVIDER=openai_compatible`,
`PIAD_ASSISTANT_BASE_URL`, `PIAD_ASSISTANT_MODEL` and, if needed, `PIAD_ASSISTANT_API_KEY` (any OpenAI-compatible
chat-completions endpoint, including a local server). Details: [docs/GENAI_GUIDE.md](docs/GENAI_GUIDE.md).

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

**Using it**: on the Live page choose *Folder replay* → root `demo` → `parts-line-v1` → *Start session*, or use
*Upload image* for a single PNG/JPEG. More: [docs/RUN_SYSTEM.md](docs/RUN_SYSTEM.md) and
[docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md#10-folder-replay).

## Model files and data

| What | Where | Notes |
|---|---|---|
| 32 trained checkpoints (EfficientAD-S pilot, PatchCore Real and Sim) + 2 pretrained networks | `models/checkpoints/`, `models/pretrained/` (3.0 GB) | **not in the Git repository** (too large; licence of the training data unclear). Verified by SHA-256 against `models/MODEL_FILES.sha256` at every start; checkpoints must be read-only. **Keep a backup copy of `models/`.** |
| PIAD dataset | outside the repository (`PIAD_DATASET_ROOT`) | required to start; read-only |
| Demo images | `data/demo/parts-line-v1/`, `parts-faults-v1/` | rebuilt from the dataset by `scripts/restore_demo_folders.py` (only the manifests are in Git) |
| Optional local Qwen3-4B model | `models/llm/` | Linux/GPU only; not needed for the hosted assistant |

Install or verify the model files: Windows `scripts\import_models_windows.ps1 [-Bundle <folder>]` (or `-VerifyOnly`);
Linux `scripts/import_models.sh <bundle>`. Details and asset list: [docs/MODEL_SETUP.md](docs/MODEL_SETUP.md),
[MODEL_ASSETS.md](MODEL_ASSETS.md).

## Linux with an NVIDIA GPU

```bash
python3 -m venv .venv
.venv/bin/python -m pip install pip==25.1.1
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pip install -c requirements.lock.txt -r requirements-models.lock.txt
.venv/bin/python -m pip install --require-hashes --no-deps -r requirements-service.lock.txt
.venv/bin/python -m pip install --require-hashes --no-deps -r requirements-assistant.lock.txt   # optional: Claude assistant
.venv/bin/python -m pip install -e . --no-deps
scripts/import_models.sh /path/to/model-bundle
ln -s /path/to/PIAD_dataset data/PIAD_dataset
.venv/bin/python scripts/restore_demo_folders.py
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
`scripts/30_system_e2e.py`. Stop the application before running the real-model tests. Results of the Windows runs:
[docs/WINDOWS_SETUP.md, section 17](docs/WINDOWS_SETUP.md#17-verification-and-tests); of the Linux release:
[RELEASE_VERIFICATION.md](RELEASE_VERIFICATION.md).

## Troubleshooting

`scripts\check_windows.ps1` (Windows) or `scripts/demo.sh check` (Linux) names most problems and their fix.

| Symptom | First thing to try |
|---|---|
| `running scripts is disabled on this system` | use `powershell -ExecutionPolicy Bypass -File ...` as shown |
| `[FAIL] model registry and checkpoints` | `scripts\import_models_windows.ps1 -VerifyOnly`; restore `models/` from your backup |
| `[FAIL] folder root 'piad' (PIAD dataset)` | set `PIAD_DATASET_ROOT` (in `.env` on Windows) |
| `[FAIL] backend port 8000: in use` | `scripts\status_windows.ps1`, then `scripts\stop_windows.ps1` |
| Status bar shows `cloud: unreachable` | `scripts\demo_windows.ps1 cloud-start demo`; uncertain images are held for REVIEW meanwhile |
| Assistant says `offline mode` | set `ANTHROPIC_API_KEY` in `.env` and restart; the page shows the reason |
| Many REVIEW results on a CPU | start without `-OriginalTiming` and use a 3000 ms replay interval |

More: [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md#15-troubleshooting), [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## What is validated, and limitations

| Component | Status |
|---|---|
| Backend, database, dashboard, analytics, exports, history, assistant (offline and language-model modes) | implemented and tested (automated tests; end-to-end runs with the real models) |
| Cloud PatchCore (30 categories) | experimentally validated on PIAD; served scores reproduce the stored research scores (GPU exactly, CPU within 1.4e-5) |
| Edge EfficientAD-S | **pilot**: weaker than PatchCore and sensitive to lighting (rejects good Filter parts under the test lighting) |
| Routing thresholds | a **demo policy** derived from validation images, not calibrated for production; edge models exist for 2 of the 30 categories |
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
README.md, MODEL_ASSETS.md, THIRD_PARTY_NOTICES.md, RELEASE_VERIFICATION.md, .env.example
configs/      YAML configuration: app (default + Windows CPU timing), cloud service, models + registry, dataset, assistant
src/piad_ec/  Python package: app (backend + dashboard in app/static), inference_service (cloud), service (decisions),
              acquisition, assistant, llm_server (optional local model), ops (operator tool), predict + inference (models)
scripts/      Windows: *_windows.ps1 / .cmd, verify_*_windows.py; Linux: demo.sh, run_*.sh, import/export/download_*.sh;
              restore_demo_folders.py, 30_system_e2e.py
models/       MODEL_FILES.sha256 (the model files themselves are git-ignored; keep a backup)
runs/, predictions/   stored validation results the routing thresholds are computed from (do not edit)
data/demo/    demo-folder manifests; data/app/ = runtime data (git-ignored)
docs/         guides: WINDOWS_SETUP, INSTALLATION, MODEL_SETUP, RUN_SYSTEM, END_TO_END_TESTING, CAMERA_SETUP,
              GENAI_GUIDE, TROUBLESHOOTING
tests/        automated tests (pytest)
requirements*.txt / *.in   pinned dependencies: Linux (CUDA) locks and requirements-windows-*.lock.txt (CPU)
```

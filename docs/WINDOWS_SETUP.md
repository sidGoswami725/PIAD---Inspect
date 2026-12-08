# Windows 11 set-up (native, CPU only)

This guide installs and runs the inspection application **natively on Windows 11 with CPU inference**: no WSL, no
Linux, no Docker, no virtual machine and no NVIDIA GPU. It uses the same application, the same 34 model files, the same
thresholds, routing policy and deadlines as the Linux/GPU installation. Only the way the programs are installed, started
and stopped differs.

All commands are **PowerShell** commands, typed in a PowerShell window **inside the release folder** (the folder that
contains `scripts\` and `docs\`), unless a line says otherwise.

> **Timing on the CPU (section 16).** The models give the same scores as on the GPU, but each image takes more than a
> second on the edge model, longer than the original 1-second decision deadline. Windows therefore starts by default
> with a **Windows CPU demo configuration**, `configs\app\windows_cpu_demo.yaml`, which differs from the original
> `configs\app\default.yaml` in exactly two values: decision deadline **5000 ms** (original 1000) and maximum PatchCore
> wait **2500 ms** (original 500). With it, uncertain images are genuinely escalated to PatchCore and its result decides.
> Thresholds, routing rules, models and all REVIEW / SYSTEM_FAILURE behaviour are unchanged. `-OriginalTiming` starts
> with the original values instead (then uncertain images are held for REVIEW because the deadline has already passed).

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Python installation](#2-python-installation)
3. [Virtual environment creation](#3-virtual-environment-creation)
4. [Dependency installation](#4-dependency-installation)
5. [Model files](#5-model-files)
6. [Dataset configuration](#6-dataset-configuration)
7. [Demo image restoration](#7-demo-image-restoration)
8. [Application startup](#8-application-startup)
9. [Dashboard access](#9-dashboard-access)
10. [Folder replay](#10-folder-replay)
11. [Single-image upload (phone photo)](#11-single-image-upload-phone-photo)
12. [Browser camera use](#12-browser-camera-use)
13. [AI assistant](#13-ai-assistant)
14. [Application shutdown](#14-application-shutdown)
15. [Troubleshooting](#15-troubleshooting)
16. [CPU performance and what it means](#16-cpu-performance-and-what-it-means)
17. [Verification and tests](#17-verification-and-tests)
18. [What differs from the Linux installation](#18-what-differs-from-the-linux-installation)

## 1. Prerequisites

| Item | Requirement |
|---|---|
| Operating system | Windows 11, 64-bit (tested: Windows 11 Home 25H2, build 26200) |
| CPU | Any x86-64 CPU (tested: Intel Core i5-1135G7, 4 cores / 8 threads). No GPU is used. |
| RAM | 16 GB. The running system uses about 4.4 GB of RAM (5.8 GB committed; section 16). Close large programs (many browser tabs, editors, games) before starting. |
| Disk | About 2 GB for the Python environment, 3.2 GB for the model files, plus the dataset (1.5 GB, already on the PC) |
| Python | **3.10.11** (section 2). Python 3.11 or MSYS2/Cygwin Python cannot be used. |
| Browser | Chrome or Edge (for the dashboard) |
| Files | The application folder and the dataset side by side, for example: |

```
PE - 7th Sem\
├── industrial-visual-inspection-release\      <- this folder (the application; model files in models\)
└── PIAD_dataset\
    └── PIAD_dataset\                          <- the dataset root (contains Real and Sim)
```

The scripts find the dataset in this layout by themselves; another location is set in `.env` (section 6).

**Running scripts.** Windows may refuse to run PowerShell scripts (`running scripts is disabled on this system`). Every
command below therefore uses `powershell -ExecutionPolicy Bypass -File ...`, which allows the one script for that one
run and changes no setting. If the files were downloaded or copied from a ZIP and Windows still blocks them, unblock
them once:

```powershell
Get-ChildItem -Recurse -Path .\scripts | Unblock-File
```

## 2. Python installation

Install Python **3.10.11** for your user only (no administrator rights, no change to `PATH`):

```powershell
winget install --id Python.Python.3.10 --version 3.10.11 --scope user --silent --accept-package-agreements --accept-source-agreements --override "/quiet InstallAllUsers=0 PrependPath=0 Include_launcher=1 Include_test=0"
```

Without `winget`: download "Windows installer (64-bit)" of Python 3.10.11 from https://www.python.org/downloads/release/python-31011/,
run it, keep "Install launcher" ticked.

Check (the Python launcher `py` lists every installed Python):

```powershell
py -0p
py -3.10 --version
```

Expected: a line `-V:3.10 ... Python310\python.exe` and `Python 3.10.11`. Other Pythons (for example 3.11) may stay
installed; the project uses 3.10 only, inside its own environment.

## 3. Virtual environment creation

The installer script (section 4) creates it. To do it by hand:

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe --version
```

Nothing needs to be "activated": every script calls `.venv\Scripts\python.exe` directly.

## 4. Dependency installation

One command installs everything (Python packages, model files, demo images) and runs the checks. It can be repeated
safely:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1
```

What it does, step by step (the same commands can be run by hand):

```powershell
.\.venv\Scripts\python.exe -m pip install pip==25.1.1
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe -m pip install -c requirements.lock.txt -r requirements-windows-models.lock.txt
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements-windows-service.lock.txt
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements-windows-assistant.lock.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
.\.venv\Scripts\python.exe -m pip check
```

| Lock file | Contents |
|---|---|
| `requirements.lock.txt` | numpy, Pillow, SciPy, scikit-learn, PyYAML, pytest (same file as on Linux) |
| `requirements-windows-models.lock.txt` | **CPU-only** PyTorch `2.14.0+cpu` and torchvision `0.29.0+cpu` (about 1 GB download), anomalib 2.7.0, timm, OpenCV, ... Same versions as the Linux file `requirements-models.lock.txt`, without the CUDA packages (`nvidia-*`, `cuda-*`, `triton`), plus `colorama` (a Windows-only dependency). |
| `requirements-windows-service.lock.txt` | FastAPI, Uvicorn, Pydantic: same versions as `requirements-service.lock.txt`, hash-checked; only the `pydantic_core` hash differs (Windows wheel). |
| `requirements-windows-assistant.lock.txt` | the Anthropic SDK for the AI assistant's language model (same versions as `requirements-assistant.lock.txt`; Windows wheel hash for `jiter`) |

**Do not** install `requirements-models.lock.txt` or `requirements-service.lock.txt` on Windows: they are the Linux/CUDA
files. The optional Qwen language model and its packages (`requirements-llm.lock.txt`) are not installed.

Check PyTorch:

```powershell
.\.venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

Expected: `2.14.0+cpu False`.

## 5. Model files

The 34 model files (32 trained checkpoints and 2 pretrained networks, 3.0 GB) live in `models\` of this folder. They
are **not in the Git repository** (too large); keep a backup copy of `models\`. The application checks every file
against `models\MODEL_FILES.sha256` when it starts.

On a new PC, copy them in from a model bundle (a folder that contains `models\checkpoints` and `models\pretrained`,
for example your backup):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\import_models_windows.ps1 -Bundle "D:\path	oundle"
```

- It **copies** the files listed in `models\MODEL_FILES.sha256`, checks every SHA-256 and marks the 32 trained
  checkpoints **read-only** (the application refuses writable checkpoints). The bundle is only read.
- When all files are already installed and correct (as on this PC), no bundle is needed and nothing is copied.
- Expected last line: `OK: all 34 model files present and verified; checkpoints are read-only.`

Check the installed files at any time (copies nothing):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\import_models_windows.ps1 -VerifyOnly
```

Never edit `configs\models\model_registry.yaml` or the checkpoint files. The registry still contains the absolute
Linux paths of the development workstation (in its `weights` sections); they are **not used** (the application uses the relative
`local_path`), and editing them would invalidate the registry's own checksums.

## 6. Dataset configuration

The application needs the PIAD dataset to start (folder root `piad`) and for the demo images. The scripts look for it,
in this order, and use the first folder that contains `Real` and `Sim`:

1. `$env:PIAD_DATASET_ROOT`, if you set it;
2. `data\PIAD_dataset` inside the release folder;
3. `..\PIAD_dataset\PIAD_dataset` (the transferred layout, one level nested);
4. `..\PIAD_dataset`.

Elsewhere, set it for the current PowerShell window before running a script:

```powershell
$env:PIAD_DATASET_ROOT = "D:\data\PIAD_dataset\PIAD_dataset"
```

Check which folder is used: `powershell -ExecutionPolicy Bypass -File scripts\check_windows.ps1 --quick` prints
`PIAD dataset: ...` on its first line. The dataset is opened **read-only**; nothing is written into it. Inspection
records, images and logs go to `data\app\<instance>\` inside the release folder.

## 7. Demo image restoration

The installer does this step. By hand:

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe scripts\restore_demo_folders.py
```

(If the dataset is not in one of the default places, set `$env:PIAD_DATASET_ROOT` first, section 6.) Expected:

```
OK  data\demo\parts-faults-v1: 12 files, all SHA-256 verified
OK  data\demo\parts-line-v1: 36 files, all SHA-256 verified
```

## 8. Application startup

**Check first** (starts nothing, changes nothing):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\check_windows.ps1
```

Every line must be `[OK  ]` or `[WARN]`. A `[WARN] free memory (RAM)` line means: close programs before starting.

**Start** (or double-click `scripts\start_windows.cmd` in Explorer):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1
```

- It starts the cloud PatchCore service (all **30** categories, port 8001), waits until it is ready, then starts the
  backend with the EfficientAD-S edge model and the dashboard (port 8000), waits until it is ready, prints a summary
  and opens the dashboard in the browser.
- Start-up takes about **2 minutes** on the tested PC (cloud service 109–112 s, backend 15–17 s; section 16).
- The two services run in the background, without windows. Closing the PowerShell window does **not** stop them; use
  section 14.
- The summary line `Timing:` shows the active values, for example
  `deadline 5000 ms, cloud wait 2500 ms (configs/app/windows_cpu_demo.yaml)`. Every inspection also records the deadline
  it ran under (Inspection detail → Decision → deadline).
- Options: `-Instance <name>` (a separate database; a new name starts with an empty history), `-NoBrowser`, `-Quick`
  (skips re-hashing the 3 GB of checkpoints in the pre-start checks), `-OriginalTiming` (the original
  `configs\app\default.yaml`: 1000 ms deadline, 500 ms PatchCore wait).

**Status** at any time:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\status_windows.ps1
```

Look for `"backend_alive": true`, `"cloud_alive": true`, `"readiness": "ready"`.

All other operator commands of the Linux guide ([RUN_SYSTEM.md](RUN_SYSTEM.md#2-the-commands)) work through
`scripts\demo_windows.ps1` with the same arguments, for example:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\present_windows.ps1                    # demonstration sequence (3000 ms interval)
powershell -ExecutionPolicy Bypass -File scripts\demo_windows.ps1 present demo --interval-ms 3000 --outage-interval-ms 3000   # the same
powershell -ExecutionPolicy Bypass -File scripts\demo_windows.ps1 cloud-stop demo       # genuine cloud outage
powershell -ExecutionPolicy Bypass -File scripts\demo_windows.ps1 cloud-start demo      # cloud back
powershell -ExecutionPolicy Bypass -File scripts\demo_windows.ps1 validate-session demo <session-id>
```

## 9. Dashboard access

Open **http://127.0.0.1:8000/app/** in Chrome or Edge on this PC. No SSH tunnel is needed (that part of the Linux
guide is for a separate laptop). The status bar must show `backend: ready`, `cloud: reachable`, `live: connected`.
The pages are described in [RUN_SYSTEM.md, section 6](RUN_SYSTEM.md#6-open-the-dashboard). The services listen on
`127.0.0.1` only: other computers on the network cannot reach them.

## 10. Folder replay

1. **Live inspection** → **Source** card → tab **Folder replay**.
2. **Category** `Sim/CL/Parts`, **Root** `demo`, click **parts-line-v1** (36 images).
3. Set **Interval ms** to **3000**. The deadline is counted from the moment an image is read, so time spent waiting
   in the queue counts against it. With the default 500 ms, images wait behind each other on the CPU, and uncertain
   ones may run out of time and go to REVIEW instead of PatchCore.
4. **Start session**. Each image appears with its edge score, heatmap and decision; uncertain ones also show the
   PatchCore score and heatmap, and the decision says "decided by: cloud model".

Or run the scripted demonstration (press Enter before each step):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\present_windows.ps1
```

Its measured outcomes on this CPU are in section 16 (not the GPU numbers printed in RUN_SYSTEM.md).

## 11. Single-image upload (phone photo)

1. Copy the photo from the phone to the PC (USB cable, OneDrive, e-mail ...). It must be **JPEG or PNG**. iPhone: set
   Camera → Formats → **Most Compatible**, or export as JPEG (HEIC files are refused).
2. Open **Live inspection**. The **Upload image** card is under the **Source** card.
3. **Image file**: choose the photo. **Category**: `Sim/CL/Parts` or `Real/IL/11Filter`.
4. Click **Upload image**. After 1–2 seconds the message shows the outcome and the inspection id.
5. The right side shows the image, the **EfficientAD-S heatmap**, the edge score against the thresholds, the decision
   (ACCEPT / REJECT / REVIEW / SYSTEM FAILURE), the simulated actuator command and the processing timeline. The
   inspection is stored in **Inspection history** (filter **Source → API upload**).

Important:
- A phone photo of anything other than a PIAD Parts/Filter object is **outside what the models were trained on**: the
  decision demonstrates the pipeline, not inspection quality.
- The phone's rotation tag (EXIF) is not applied; rotate the photo first if it appears sideways.
- Clearly normal / clearly anomalous edge scores are decided by EfficientAD-S (about 1.5–2 s). Uncertain ones are sent
  to PatchCore, whose result decides (about 2.5–3.5 s in total); if PatchCore does not answer within 2500 ms, the image
  is held for REVIEW. With `-OriginalTiming`, uncertain images are always REVIEW on this CPU.

Without the dashboard (PowerShell):

```powershell
Invoke-RestMethod -Method Post -InFile "$HOME\Pictures\photo.jpg" -ContentType "image/jpeg" -Uri "http://127.0.0.1:8000/api/v1/inspections?category=Sim/CL/Parts&filename=photo.jpg" | ConvertTo-Json -Depth 6
```

## 12. Browser camera use

The dashboard runs on the same PC as the browser, so the laptop's built-in camera can be used directly:

1. Open **http://127.0.0.1:8000/app/** (use `127.0.0.1` or `localhost`: browsers allow the camera only on those or on
   HTTPS pages).
2. **Live inspection** → **Source** → **Browser camera** → **Enable camera** → allow access when the browser asks.
   Windows must also allow camera access for the browser (Settings → Privacy & security → Camera).
3. Choose the category, set the interval to `3000` ms, and start the session. (Camera sessions drop the oldest
   waiting frame when inspection is slower than the camera; dropped frames are counted on the Live page.)

Every frame is stored in the instance's history. Point the camera at an object, not at people. As with phone photos,
camera images are outside the training distribution. The browser camera was **not** exercised in the automated
Windows verification (section 17).

The **Device camera** source (a camera opened by the backend through OpenCV) accepts a device index (`0`, `1`, ...) on
Windows; the device list on the Live page is empty on Windows (enumeration is implemented for Linux only).

## 13. AI assistant

Open **AI assistant**, type a question (or click a suggestion) and press **Send**, for example:

- `How does the edge-cloud inspection work?`
- `How many inspections were performed today?`
- `How many inspections were escalated to PatchCore today?`
- `Show recent REVIEW and SYSTEM_FAILURE inspections`

The assistant answers from the stored inspection records and the active configuration, through read-only query
functions; under each answer you see the stored facts it used. Two modes:

- **Language model** (when an API key is configured): Claude chooses the query functions and writes the answer. Every
  number in its answer is checked against the retrieved data; an answer with an unverifiable number is withheld and the
  data is shown instead.
- **Offline** (no key, no internet, or the model fails): built-in rules write the answer from the same data. If the
  model was configured but failed, a notice under the answer says so.

**Enable the language model** (needs internet and an Anthropic API key from console.anthropic.com):

```powershell
Copy-Item .env.example .env      # once
notepad .env                     # set: ANTHROPIC_API_KEY=sk-ant-...
```

Then stop and start the application. The start summary shows `Assistant: llm mode - ...` and the page header shows
`language model`; without a key it shows `offline mode` with the reason. The model defaults to `claude-opus-5-5`; set
`PIAD_ASSISTANT_MODEL=claude-sonnet-5-5` (or `claude-haiku-5-5`) in `.env` for faster answers. Any OpenAI-compatible
endpoint also works (`PIAD_ASSISTANT_PROVIDER=openai_compatible`, `PIAD_ASSISTANT_BASE_URL`, `PIAD_ASSISTANT_MODEL`,
`PIAD_ASSISTANT_API_KEY`; see `.env.example`). The key stays in `.env` (git-ignored) and the server environment; it is
never shown or logged. More: [GENAI_GUIDE.md](GENAI_GUIDE.md#5-questions-you-can-ask).

## 14. Application shutdown

```powershell
powershell -ExecutionPolicy Bypass -File scripts\stop_windows.ps1
```

(or double-click `scripts\stop_windows.cmd`). It stops the backend first with Ctrl+Break, which on Windows is the
graceful stop: an active acquisition session is finished, every image already taken gets its decision and one simulated
actuator command, the database is closed. Then it stops the cloud service. A clean stop prints
`"undecided_inspections": 0`. A process that does not stop within 2 minutes is ended forcibly
(`"killed_backend": true`); its undecided images are recorded as SYSTEM_FAILURE at the next start.

## 15. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `running scripts is disabled on this system` | PowerShell execution policy | Use `powershell -ExecutionPolicy Bypass -File scripts\...ps1` as shown; or `Get-ChildItem -Recurse .\scripts \| Unblock-File` |
| `Python 3.10 not found (py -3.10)` | Python 3.10 not installed | Section 2 |
| `Python environment not found: ...\.venv\Scripts\python.exe` | Not installed yet | `powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1` |
| pip: `No matching distribution found for torch==2.14.0+cpu` | No internet, or a proxy blocks download.pytorch.org | Connect and run the installer again |
| `check`: `[FAIL] lock ...: ... differ` | Packages changed by hand | Run the installer again (it reinstalls the pinned versions) |
| `check`: `[FAIL] model registry and checkpoints: ... writable` | A checkpoint lost its read-only flag | `powershell -ExecutionPolicy Bypass -File scripts\import_models_windows.ps1` |
| `check`: `[FAIL] model registry and checkpoints: ... SHA-256 changed / missing` | Damaged or missing model file | `scripts\import_models_windows.ps1 -Bundle <your backup of models>` |
| `check`: `[FAIL] folder root 'piad' (PIAD dataset): not found` | Dataset not found | Section 6 (`$env:PIAD_DATASET_ROOT`) |
| `check`: `[FAIL] demo folder ...` | Demo images missing | Section 7 |
| `check`: `[WARN] free memory (RAM)` | Less free RAM than the stack needs | Close browser tabs, editors and other large programs; then start |
| `check`: `[FAIL] backend port 8000: in use` | Already running, or another program | `scripts\status_windows.ps1`, then `scripts\stop_windows.ps1`; or find the program: `Get-NetTCPConnection -LocalPort 8000 -State Listen \| Select-Object OwningProcess` then `Get-Process -Id <id>` |
| `ERROR: instance 'demo' is already running` | One of its processes is still alive (for example after a backend crash) | `scripts\stop_windows.ps1`, then start again |
| `ERROR: the cloud service exited during start-up` / `was not ready after 900 s` | See its log | `Get-Content data\app\demo\logs\cloud_service.out -Tail 50` |
| `ERROR: the backend exited during start-up` | See its log | `Get-Content data\app\demo\logs\backend.out -Tail 50` |
| Cloud service: `self-check mismatch` for a category | The CPU score of the stored validation image differs from the stored GPU score by more than the tolerance (1e-5) | Report it; do not loosen the tolerance. Section 16 has the measured differences. |
| Status bar `cloud: unreachable` | Cloud service stopped | `scripts\demo_windows.ps1 cloud-start demo` (uncertain images are held for REVIEW meanwhile) |
| Almost every uncertain image is REVIEW | Started with `-OriginalTiming` (1 s deadline, too short for this CPU), or folder interval too short (images queue), or the PC is busy | Start without `-OriginalTiming`; use a 3000 ms interval; close other programs. Check the `Timing:` line of the start summary |
| Some uncertain images REVIEW with cloud status `timeout` | PatchCore needed more than 2500 ms (CPU busy) | Safe behaviour; the late PatchCore score is shown under "late results" but never changes the decision. Close other programs. |
| Dashboard does not load | Backend not running or wrong port | `scripts\status_windows.ps1`; use the URL printed in the start summary |
| Browser camera: "not a secure context" | Dashboard opened with another address | Use `http://127.0.0.1:8000/app/` |
| Browser camera: permission denied | Browser or Windows camera permission | Allow the camera in the browser (padlock icon) and in Windows Settings → Privacy & security → Camera |
| Logs | | `data\app\<instance>\logs\backend.out`, `cloud_service.out`, `app.jsonl` |

The Linux guide [TROUBLESHOOTING.md](TROUBLESHOOTING.md) explains the application's own messages (decisions, sessions,
database); replace `scripts/demo.sh` there with `scripts\demo_windows.ps1`.

## 16. CPU performance and what it means

All figures were **measured** on the tested PC (Intel Core i5-1135G7, 4 cores / 8 threads, 15.7 GB RAM, mains power,
"High performance" power plan, CPU only, PyTorch 2.14.0+cpu with 4 threads per process) on 2026-11-14, with Chrome and
VS Code open. They are CPU figures; the original GPU figures in the other guides do not apply here.

**Model correctness on the CPU** (same weights, same preprocessing, compared with the stored GPU research scores):

| Check | Result |
|---|---|
| EfficientAD-S, all 489 stored images (324 Parts, 165 Filter), tolerance 1e-4 | all within; largest relative difference 1.39e-5 |
| PatchCore start-up self-check, all 30 categories | 30/30 pass; largest relative difference 1.22e-5 (Sim/CL/Can) |
| PatchCore, 40 stored images (Parts + Filter) | largest relative difference 1.34e-5 |
| Same image scored 3 times on the CPU | identical scores (deterministic) |

CPU and GPU float32 arithmetic differ slightly (rounding order). The start-up self-check therefore uses a relative
tolerance of **1e-4 when the service runs on the CPU** (1e-5 on the GPU, unchanged). The actual differences are written
to the cloud service log (`self-check` lines) and shown by `GET http://127.0.0.1:8001/v1/models`.

**Latency per image** (batch 1):

| Stage | median | p95 | max | measured where |
|---|---|---|---|---|
| EfficientAD-S model (Parts) | 1027 ms | 1138 ms | 1323 ms | in the running application, 36 images |
| EfficientAD-S, alone (Parts / Filter, incl. decoding) | 1288 / 1466 ms | 1584 / 1747 ms | 1690 / 1843 ms | standalone, 324 / 165 images |
| PatchCore model | 478 ms | 511 ms | 529 ms | in the running application, 12 escalated images |
| PatchCore incl. HTTP to the cloud service | 498 ms | 535 ms | 541 ms | same |
| **Capture to final decision, edge only** | **1039 ms** | 1156 ms | 1312 ms | 24 images (Parts line) |
| **Capture to final decision, escalated to PatchCore** | **1578 ms** | 1687 ms | 1890 ms | 12 images (Parts line) |
| Capture to decision, escalated, cloud stopped (REVIEW) | 3078 ms | 3094 ms | 3156 ms | 12 images (outage step) |
| Upload over HTTP, PNG decided by PatchCore / JPEG by the edge | 1.8 s / 1.2 s | | | single uploads |
| Upload, 4032×3024 phone-size JPEG decided by PatchCore | 2.2 s | | | single upload |

Windows reports a refused connection to a stopped local service only after about 2 s (TCP retries; Linux reports it at
once). That is why REVIEW decisions during a cloud outage take about 3 s here. They stay within the 5000 ms deadline.

**Timing configuration.** With the original 1000 ms deadline the edge score itself arrives too late on this CPU
(measured: time left −219 to −406 ms), so every uncertain image is held for REVIEW with cloud status `skipped_no_time`
and PatchCore is never consulted. With the Windows CPU demo configuration (5000 ms deadline, 2500 ms PatchCore wait),
the slowest escalated inspection measured (1890 ms) used 38 % of the deadline, and the slowest PatchCore round trip
(541 ms) used 22 % of the wait.

**Measured results of the demonstration sequence** (`present`, 3000 ms interval, real models, twice with identical
results):

| Step | Inspections | ACCEPT | REJECT | REVIEW | SYSTEM_FAILURE | Escalated | Decided by PatchCore | PatchCore timeouts | Deadline met |
|---|---|---|---|---|---|---|---|---|---|
| A. Parts line | 36 | 24 | 12 | 0 | 0 | 12 | 12 | 0 | 36 / 36 |
| C. Cloud outage (service stopped) | 36 | 12 | 12 | 12 | 0 | 12 | 0 | 0 (status `unavailable`) | 36 / 36 |

These equal the GPU results recorded for this release (A: 24 / 12 / 0, 12 escalated; C: 12 / 12 / 12). The sequence
took 5 min 20 s, including 102 s for restarting the cloud service.

**Start-up and memory:**

| | Measured |
|---|---|
| Start-up (`up`, with checksum verification) | 124–128 s (cloud service 109–112 s for 30 categories; backend 15–17 s) |
| Cloud service restart (`cloud-start`) | 102 s |
| Graceful stop (`down`) | about 2 s |
| Cloud service memory | 3.8 GB working set, 4.8 GB committed while running; 5.2 GB committed peak while loading |
| Backend memory | 0.7 GB working set, 1.2 GB committed |
| **Whole stack** | **4.4 GB working set, 5.8 GB committed (peak)** |
| CPU use during the demonstration | mean 30 %, peak 83 % (all 8 logical processors) |
| Free RAM during the run | fell to 0.34 GB at its lowest (with Chrome and VS Code open, about 5 GB between them); no failures, but close other programs before a recording |

**Operational consequences and limits:**
- About one image every 1–2 s per inspection; use a 3000 ms interval for folder replay and the camera.
- A PatchCore answer slower than 2500 ms (for example when the PC is busy) gives **REVIEW**; its late score is stored
  and shown as a late result but never changes the decision (tested with an injected 3.5 s delay).
- These are demonstration timings for a laptop CPU, not a production line specification.

## 17. Verification and tests

Stop the application before running these (the model tests load the models themselves).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1                # automated tests (pytest)
powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1 -Models        # real models on the CPU vs stored scores
powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1 -RealModels    # pytest incl. the real-model tests
powershell -ExecutionPolicy Bypass -File scripts\import_models_windows.ps1 -VerifyOnly   # model checksums
powershell -ExecutionPolicy Bypass -File scripts\check_windows.ps1               # full pre-start check
```

`-Models` (script `scripts\verify_models_windows.py`) loads both EfficientAD-S models and all 30 PatchCore categories
with the real weights, compares CPU scores with the stored research scores using the project's own tolerances, measures
latency and memory, and writes a JSON report to `data\app\_verification\`. It takes about 15 minutes (it scores all 489
stored edge images; `.\.venv\Scripts\python.exe scripts\verify_models_windows.py --edge-limit 40` takes about 6).

`-Pipeline` (script `scripts\verify_pipeline_windows.py`, about 20 minutes, application stopped beforehand) runs the
whole application with the real models on its own instance names: start, the demonstration sequence under a simulated
open dashboard, a genuine cloud outage and restart, PNG / JPEG / phone-size / Filter uploads and a broken file, history,
analytics, CSV exports, the assistant, a PatchCore timeout (injected delay, labelled as such), graceful stop, database
invariants and crash recovery. Report: `data\app\_verification\pipeline-<time>.json`.

**Results on the tested PC (2026-11-14):**

| Run | Result |
|---|---|
| `test_windows.ps1 -RealModels` (pytest, incl. 3 tests with the real models on the CPU) | 337 passed, 5 failed, 20 skipped (plus this guide's own check, which passes once the guide is complete) |
| `test_windows.ps1 -Models` | registry, both edge models (489 images), 30/30 PatchCore categories, shared backbone, temporary files: all passed |
| `test_windows.ps1 -Pipeline` | every check passed (twice); crash recovery with inspections in flight also passed |

- The 5 failures are tests of the optional hosted-language-model client (`anthropic` package, not installed on
  Windows; the Linux release verification lists the same failures without it). The offline assistant itself is
  tested and works.
- The 20 skips: 17 browser tests need Google Chrome **on the PATH** in headless mode, and their driver uses a Linux-only
  mechanism (file-descriptor pipes), so they cannot run on Windows; 2 need the optional Qwen model; 1 needs both Chrome
  and the real model. The dashboard was checked over HTTP instead (page, scripts, all API data it uses) and can be
  checked by hand in the browser.
- One dashboard test, `test_live_stream_sends_inspections_and_session_updates`, failed in 1 of 6 runs on Windows: with
  two inspection workers, two live-update events can be sent out of decision order. This comes from the original
  design (not from the Windows changes) and affects only the order of live notifications, never decisions or stored
  records.

## 18. What differs from the Linux installation

| | Linux (original) | Windows (this guide) |
|---|---|---|
| Inference device | CUDA GPU | CPU (`PIAD_EDGE_DEVICE=cpu`, `PIAD_INFER_DEVICE=cpu`, set by `scripts\windows_env.ps1`; the YAML files are unchanged) |
| PyTorch | 2.14.0+cu130 | 2.14.0+cpu (same release) |
| Scripts | `scripts/*.sh` | `scripts\*_windows.ps1` (the `.sh` files are unchanged and unused on Windows) |
| Operator tool | `python -m piad_ec.ops` via `scripts/demo.sh` | the same tool via `scripts\demo_windows.ps1`; Windows branches for starting, detecting and stopping processes |
| Graceful stop | SIGTERM | Ctrl+Break (handled by Uvicorn exactly like SIGTERM) |
| Text encoding | UTF-8 default | `PYTHONUTF8=1` set by the scripts |
| Timing | `configs/app/default.yaml`: 1000 ms deadline, 500 ms PatchCore wait | default: `configs/app/windows_cpu_demo.yaml`: 5000 ms / 2500 ms (only difference; `-OriginalTiming` uses `default.yaml`) |
| PatchCore start-up self-check | relative tolerance 1e-5 | 1e-4 when the service runs on the CPU (measured CPU–GPU difference up to 1.22e-5); GPU unchanged |
| Unchanged | | model files and checksums, registry, thresholds, routing policy, `default.yaml` (byte-identical), 20 ms margin, cloud workers / backlog, 30 PatchCore categories, decision semantics, database schema |

Code changes made for Windows (all small, Linux behaviour unchanged):

- `src/piad_ec/config.py`, `predict/anomalib_models.py`, `predict/efficientad.py`, `predict/patchcore_serving.py`: the
  checkpoint/registry configuration check accepts a CPU build of the same PyTorch release (`2.14.0+cpu` vs the
  recorded `2.14.0+cu130`). Only the build label after `+` is ignored, and only for the `torch` field; every other field
  (anomalib, timm, model settings, numerics, weight checksums) must still match exactly.
- `src/piad_ec/inference_service/models.py`: the image of a cloud request is written to a temporary file that is
  closed before the model reads it and always deleted afterwards (Windows cannot reopen an open temporary file).
- `src/piad_ec/ops/core.py`, `ops/__main__.py`: Windows branches for process start (hidden console, own process
  group), liveness (Win32 API; `os.kill(pid, 0)` would terminate a process on Windows), graceful stop (Ctrl+Break),
  Windows lock files, a CPU/RAM check instead of the NVIDIA check when both models run on the CPU, and Windows command
  names in the printed hints.

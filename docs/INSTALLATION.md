# Installation

This guide installs the inspection application on a fresh Linux PC with an NVIDIA GPU. Every command is run in a
terminal **inside this folder** (the one that contains `scripts/demo.sh`). Nothing needs to be "activated": all
commands call the project's own Python environment directly (`.venv/bin/python`).

## 1. What you need

| Item | Requirement |
|---|---|
| Operating system | Linux, x86-64. Developed and tested on **Ubuntu 22.04** (kernel 6.8). Other systems are not tested. |
| Python | **3.10** (`python3 --version`), with the `venv` module (`sudo apt install python3.10-venv`) |
| NVIDIA GPU | Required: both models run on CUDA. Tested on an **RTX A4000 (16 GB)**, driver 580. The PyTorch build is CUDA 13.0, which needs a recent driver (the 580 series worked). |
| GPU memory | About **4.0 GB** for the inspection system (backend + cloud service). With the optional Qwen assistant: 12.0 GB idle, 13.1 GiB peak, so a 16 GB GPU is needed for that mode. |
| RAM | Measured resident memory: backend about 1.6 GB, cloud service about 1.8 GB, Qwen server about 1.6 GB. **16 GB RAM** is a comfortable minimum (the test PC had 62 GB). |
| CPU | Any modern x86-64 CPU (tested: 16-core Ryzen 9 7950X). The models do not run on the CPU in the default configuration. |
| Disk | About 7 GB for the Python environment, 3.2 GB for the model files, 1.5 GB for the PIAD dataset, 8.1 GB more for the optional Qwen model, plus about 0.3 MB per stored inspection. `check` warns below 10 GB free. |
| Other | `git`, `curl`, `sha256sum` (coreutils). Chrome or Firefox for the dashboard. Google Chrome only for the automated dashboard tests. |

## 2. Get the folder

```bash
git clone <repository-url> industrial-visual-inspection
cd industrial-visual-inspection
```

or copy the folder (USB disk, `rsync`, …) and `cd` into it. The folder can live anywhere; it does not depend on its
location or on your user name.

## 3. Create the Python environment

1. Create the environment (once):

   ```bash
   python3 -m venv .venv
   .venv/bin/python -m pip install pip==25.1.1
   ```

2. Install the required packages, in this order (the second step downloads PyTorch for CUDA 13.0 from the PyTorch
   package index named in the lock file; several GB):

   ```bash
   .venv/bin/python -m pip install -r requirements.lock.txt
   .venv/bin/python -m pip install -c requirements.lock.txt -r requirements-models.lock.txt
   .venv/bin/python -m pip install --require-hashes --no-deps -r requirements-service.lock.txt
   .venv/bin/python -m pip install -e . --no-deps
   ```

   | Lock file | Contents |
   |---|---|
   | `requirements.lock.txt` | numpy, Pillow, SciPy, scikit-learn, PyYAML, pytest |
   | `requirements-models.lock.txt` | PyTorch 2.14 + torchvision (CUDA 13.0), anomalib 2.7, timm, OpenCV and their dependencies |
   | `requirements-service.lock.txt` | FastAPI, Uvicorn, Pydantic (hash-pinned) |
   | `pip install -e .` | the application's own code (`src/piad_ec`) |

3. Optional packages (not needed to run the inspection system):

   ```bash
   .venv/bin/python -m pip install --require-hashes --no-deps -r requirements-llm.lock.txt        # local Qwen assistant
   .venv/bin/python -m pip install --require-hashes --no-deps -r requirements-assistant.lock.txt  # Anthropic client (hosted model; not used by this project)
   ```

4. Check that PyTorch sees the GPU:

   ```bash
   .venv/bin/python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
   ```

   Expected: `2.14.0+cu130 True`. `False` means the NVIDIA driver is missing or too old (`nvidia-smi`).

## 4. Model files

Install the model files as described in [MODEL_SETUP.md](MODEL_SETUP.md), sections 1 and 2:

```bash
scripts/import_models.sh /path/to/model-bundle
```

## 5. Dataset and demo images

The PIAD dataset is needed to start the system and to rebuild the demo images
([MODEL_SETUP.md, section 3](MODEL_SETUP.md#3-the-piad-dataset)):

```bash
ln -s /path/to/PIAD_dataset data/PIAD_dataset
.venv/bin/python scripts/restore_demo_folders.py
```

## 6. Configuration

The defaults work without changes. The settings are YAML files in `configs/`; the most important ones:

| File | What it sets |
|---|---|
| `configs/app/default.yaml` | Backend: address and port (127.0.0.1:8000), deadline, categories and their routing thresholds, image sources, assistant |
| `configs/inference_service/cloud.yaml` | Cloud PatchCore service: port 8001, which models are loaded |
| `configs/dataset/piad.yaml` | Dataset location (`root:`, default `data/PIAD_dataset`) |
| `configs/assistant/llm_server.yaml` | Optional Qwen server: model folder, port 8002, GPU memory cap |

Environment variables override some settings (no secrets are needed): see `.env.example`. The most useful are
`PIAD_DATASET_ROOT`, `PIAD_APP_DATA_DIR` (where inspections are stored, default `data/app`) and
`PIAD_CAMERA_DEVICE`. **Do not change** the model registry, the thresholds in `runs/04_evaluate/` or the stored
scores in `predictions/`: the routing thresholds are computed from them.

## 7. Optional: local language model (Qwen3-4B)

See [MODEL_SETUP.md, section 4](MODEL_SETUP.md#4-optional-local-language-model-qwen3-4b-instruct-2507).

## 8. Check the installation

```bash
scripts/demo.sh check
```

Every line should be `[OK  ]` or `[WARN]`. A `[FAIL]` line has a `fix:` line underneath. The two optional lock
files (`requirements-assistant.lock.txt`, `requirements-llm.lock.txt`) show `[WARN]` when they are not installed; that is fine.

Then run the automated tests (they need the model files from section 4; [END_TO_END_TESTING.md](END_TO_END_TESTING.md#automated-tests)):

```bash
.venv/bin/python -m pytest
```

## 9. Next step

Start the system: [RUN_SYSTEM.md](RUN_SYSTEM.md).

## 10. Common installation problems

| Problem | Fix |
|---|---|
| `python3 -m venv` fails: "ensurepip is not available" | `sudo apt install python3.10-venv` |
| `pip` cannot find `torch==2.14.0+cu130` | The PyTorch index is in `requirements-models.lock.txt`; run the second install command exactly as shown, with internet access. |
| `torch.cuda.is_available()` prints `False` | Install or update the NVIDIA driver; check with `nvidia-smi`. |
| `check`: `[FAIL] lock requirements…: … differ` | Re-run the install command shown in its `fix:` line. Do not upgrade packages by hand. |
| `check`: `[FAIL] model registry and checkpoints` / `pretrained networks` | [MODEL_SETUP.md](MODEL_SETUP.md), sections 1–2. |
| `check`: `[FAIL] folder root 'piad' (PIAD dataset)` | [MODEL_SETUP.md, section 3](MODEL_SETUP.md#3-the-piad-dataset). |
| More | [TROUBLESHOOTING.md](TROUBLESHOOTING.md) |

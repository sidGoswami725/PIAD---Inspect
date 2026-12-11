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
| GPU memory | About **4.0 GB** for the inspection system (backend + cloud service). |
| RAM | Measured resident memory: backend about 1.6 GB, cloud service about 1.8 GB. **16 GB RAM** is a comfortable minimum (the test PC had 62 GB). |
| CPU | Any modern x86-64 CPU (tested: 16-core Ryzen 9 7950X). The models do not run on the CPU in the default configuration. |
| Disk | About 7 GB for the Python environment, 3.1 GB for the model weights, 1.5 GB for the optional PIAD dataset, plus about 0.3 MB per stored inspection. `check` warns below 10 GB free. |
| Other | `git`. Internet during the installation (packages, model weights). Chrome or Firefox for the dashboard. Google Chrome only for the automated dashboard tests. |

## 2. Get the folder

```bash
git clone https://github.com/sidGoswami725/PIAD---Inspect.git
cd PIAD---Inspect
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

3. Check that PyTorch sees the GPU:

   ```bash
   .venv/bin/python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
   ```

   Expected: `2.14.0+cu130 True`. `False` means the NVIDIA driver is missing or too old (`nvidia-smi`).

## 4. Model weights

Download the `industrial-models` folder from Google Drive (link in the README; about 3.1 GB, one or more `.zip` files)
and install and verify its 34 weight files into `industrial-models/`
([MODEL_SETUP.md, section 1](MODEL_SETUP.md#1-model-weights)):

```bash
.venv/bin/python scripts/install_models.py --from ~/Downloads     # the folder holding the download
```

Expected last line: `OK: all 34 model files in .../industrial-models are present and verified; checkpoints are read-only.`

## 5. Dataset and demo images

Optional. The PIAD dataset is needed for Demo Mode (the demo images are rebuilt from it) and the `piad` image folder
([MODEL_SETUP.md, section 2](MODEL_SETUP.md#2-the-piad-dataset)):

```bash
ln -s /path/to/PIAD_dataset data/PIAD_dataset
.venv/bin/python scripts/restore_demo_folders.py
```

## 6. Configuration

The defaults work without changes. The settings are YAML files in `configs/`; the most important ones:

| File | What it sets |
|---|---|
| `configs/app/default.yaml` | Backend: address and port (127.0.0.1:8000), deadline, categories and their routing thresholds, image sources, assistant limits |
| `configs/inference_service/cloud.yaml` | Cloud PatchCore service: port 8001, which models are loaded |
| `configs/dataset/piad.yaml` | Dataset location (`root:`, default `data/PIAD_dataset`) |
| `industrial-models/configs/` | Model configurations and the immutable model registry (never edit) |

Environment variables override some settings (no secrets are needed): see `.env.example`. The most useful are
`PIAD_DATASET_ROOT`, `PIAD_APP_DATA_DIR` (where inspections are stored, default `data/app`) and
`PIAD_CAMERA_DEVICE`. **Do not change** anything in `industrial-models/` (registry, thresholds in `evaluation/`,
stored scores in `predictions/`): the routing thresholds are computed from them.

## 7. Check the installation

```bash
scripts/demo.sh check
```

Every line should be `[OK  ]` or `[WARN]`. A `[FAIL]` line has a `fix:` line underneath.

Then run the automated tests (they need the model files from section 4; [END_TO_END_TESTING.md](END_TO_END_TESTING.md#automated-tests)):

```bash
.venv/bin/python -m pytest
```

## 8. Next step

Start the system: [RUN_SYSTEM.md](RUN_SYSTEM.md).

## 9. Common installation problems

| Problem | Fix |
|---|---|
| `python3 -m venv` fails: "ensurepip is not available" | `sudo apt install python3.10-venv` |
| `pip` cannot find `torch==2.14.0+cu130` | The PyTorch index is in `requirements-models.lock.txt`; run the second install command exactly as shown, with internet access. |
| `torch.cuda.is_available()` prints `False` | Install or update the NVIDIA driver; check with `nvidia-smi`. |
| `check`: `[FAIL] lock requirements…: … differ` | Re-run the install command shown in its `fix:` line. Do not upgrade packages by hand. |
| `check`: `[FAIL] model registry and checkpoints` / `pretrained networks` | `.venv/bin/python scripts/install_models.py --from <downloaded industrial-models folder>` ([MODEL_SETUP.md, section 1](MODEL_SETUP.md#1-model-weights)). |
| `check`: folder root 'piad' (PIAD dataset) missing | Optional; [MODEL_SETUP.md, section 2](MODEL_SETUP.md#2-the-piad-dataset). |
| More | [TROUBLESHOOTING.md](TROUBLESHOOTING.md) |

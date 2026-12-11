# Release verification

What was checked for this release, how, and the results, including what did not pass. Date: 2026-12-11.

## Method: a fresh clone on a separate folder

The release was committed, then **cloned with Git into a new, empty folder** whose path contains spaces
(`...\fresh pc\PIAD---Inspect`), with no access to the development folder's Python environment, model files, data or
dataset. Everything below ran inside that clone, on Windows 11 (Intel Core i5-1135G7, 16 GB RAM, no GPU, Python
3.10.11):

1. `scripts\install_windows.ps1`: new `.venv`, all packages from the Windows lock files, then the model weights. The
   weights are distributed as a separate `industrial-models` folder (48 files, 3.0 GB). The final method was checked
   twice on the clone with its weights removed: (a) the folder copied **into** the project folder (merged) and
   `install_windows.ps1` run with no options; (b) the folder placed **next to** the project folder and
   `scripts\install_models.py` run with no options (it copied the 34 files in). The application's other checks below
   were run earlier on the same clone with the same 34 files (identical SHA-256), installed through an earlier
   download mechanism that was then replaced.
2. First **without the PIAD dataset** (the clone's parent folder has none), then with `PIAD_DATASET_ROOT` pointing to
   a read-only copy for Demo Mode.

No language model, API key, Hugging Face account or Ollama was installed or used. No file outside the clone was read,
except the PIAD dataset in step 2 (not redistributable; optional).

## Results

| Check | Result |
|---|---|
| Clone size | 4.8 MB, 195 files; no file over 300 KB; launchers (`.cmd`, `.ps1`) checked out with CRLF line endings |
| Installer with the model folder merged into the project folder | `all 34 model files are already installed with the right SHA-256`; checkpoints made read-only; 20 checks, 0 failed; then `start_windows.ps1`: ready in 116 s, 30 PatchCore categories, 2 edge models, stopped cleanly |
| Model folder next to the project folder | `install_models.py` found it, installed 34 files, all verified, checkpoints read-only; the source folder unchanged |
| Installer, first run, **found a bug** | without the dataset the pre-start check marked the missing demo images as `[FAIL]` and the installer stopped. Fixed (missing demo images are now a warning: Demo Mode is unavailable, everything else works) and verified |
| Installer, second run (earlier mechanism) | all 34 model files already installed; checks: 20, 0 failed, 5 warnings (dataset, demo images, `data/images` not present) |
| Start without the dataset (`start_windows.ps1`) | ready in 119 s; 30 PatchCore categories, 2 EfficientAD-S edge models; summary `Assistant: rule-based (offline; no language model)` |
| Dashboard in headless Chrome | Live inspection, Production overview, Inspection history, System health and Assistant pages render; no page claims a language model; a question asked through the Assistant page is answered (`built-in rules · stored data`) |
| API feature check without the dataset | 23 of 23 passed: image upload (edge, then PatchCore), PatchCore-only category, history, detail with heatmaps, analytics, CSV and ZIP export, deletion (refused for a just-decided item, refused without confirmation, then done; item gone), assistant answers and refusals (SQL, secrets), no language-model endpoint |
| Demo images rebuilt from the dataset | `mixed-line-v1` 86, `parts-faults-v1` 12, `parts-line-v1` 36 files, all SHA-256 verified |
| Upload of a stored demo image | edge 0.1385, PatchCore 2.4708: the stored research scores; ACCEPT |
| Stream (normal mode), Parts line, 36 images | 36 captured, 36 decided, 0 dropped, 0 read failures, 0 SYSTEM_FAILURE (15 ACCEPT, 12 REJECT, 9 REVIEW: the session was deliberately sped up to 500 ms per image, below the documented CPU minimum of 1000 ms, so some PatchCore waits expired and were held for REVIEW, the fail-safe) |
| Live stream settings | interval and speed changed while running (applied: 1000 ms, speed 2, effective 500 ms); invalid value refused (HTTP 422) |
| Demo Mode (Mixed demo line, automatic category) | started on 86 files; stopped after 40 s: 14 inspections, 14 different categories, each detected from its file |
| Deletion | a just-decided inspection refused (409); deleted after 32 s; a whole session deleted (14 inspections, 42 files); orphan clean-up found 0 files |
| Assistant | status `mode: rules`, `method: rule-based`; answers in 0.01–0.03 s; maintenance checks list stored evidence; SQL and token requests refused |
| Real models: registry and checkpoints | 5 entries, SHA-256 and read-only flags verified |
| Real models: EfficientAD-S on the CPU | Parts and Filter, 40 stored images each: all within the tolerance 1e-4 (largest relative difference 1.38e-5 and 4.8e-6) |
| Real models: PatchCore cloud service | all 30 categories loaded and self-checked (largest difference 1.22e-5, CPU tolerance 1e-4); one shared feature extractor; temporary files removed after 10 requests and an invalid image |
| Real models: PatchCore scores vs stored GPU scores, **strict tolerance 1e-5** | **not passed**: 3 of 40 images slightly over 1e-5 (largest 1.34e-5; absolute difference about 2e-5 on scores of 1.1–1.5, thresholds 2.84 and 3.23, so no decision changes). This is the known CPU/GPU float32 rounding difference, the same 1.34e-5 measured on this PC on 2026-11-14 (docs/WINDOWS_SETUP.md, section 16); the 1e-5 limit is the GPU test's. The tolerance was not changed |
| End-to-end pipeline (`scripts\verify_pipeline_windows.py`) | **partly run**: start-up 134 s (30/30 PatchCore self-checks passed), Parts line 36 inspections (24 ACCEPT, 12 REJECT, 12 escalated to PatchCore, 0 SYSTEM_FAILURE); the run was then stopped, so the cloud-outage, PatchCore-timeout and crash-recovery steps were **not** run for this release (they last passed on 2026-11-14, on an earlier version) |
| Automated tests (development folder, same commit) | 355 collected: **350 passed, 0 failed, 5 skipped** (4 need `PIAD_GPU_TESTS=1`, i.e. the real models inside pytest, covered by the checks above; 1 needs a computer without a camera) |

## Not verified

- Downloading the model folder from its Google Drive share (the link is added by the owner after uploading); the
  folder itself was checked file by file against `MODEL_FILES.sha256`.
- Physical cameras (browser and device camera): implemented; only Chrome's synthetic camera is covered by the tests.
- A second physical PC: the fresh clone ran on the development PC, in a separate folder with its own environment.
- Linux/GPU installation of this release (the scripts and paths are shared; not re-run for this release).

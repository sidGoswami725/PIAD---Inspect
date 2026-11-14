# Release verification (2026-11-14)

What was checked on **this release folder**, independently of the development workspace: a fresh Python environment
was created inside the folder, the model files were installed from a model bundle with `scripts/import_models.sh`, and
the PIAD dataset was provided through `data/PIAD_dataset`. Hardware: Ubuntu 22.04, RTX A4000 16 GB (driver 580),
Ryzen 9 7950X, 62 GB RAM. Another instance of the application was running on the same PC at the time, so the release
was tested on other ports (8100/8101, and free ports chosen by the tests); it was not touched.

## Passed

| Check | Result |
|---|---|
| Fresh install from the lock files (`python3 -m venv .venv` + the 4 commands in docs/INSTALLATION.md) | Installed; `pip check`: no broken requirements; `torch 2.14.0+cu130`, CUDA available |
| Missing-asset handling (no models, no dataset, no demo images) | `scripts/demo.sh check` lists each missing item as `[FAIL]` with its fix; the backend stops with a `FileNotFoundError` naming the missing checkpoint / dataset folder |
| `scripts/import_models.sh` | 34 files installed and SHA-256-verified; checkpoints made read-only; a second run changes nothing |
| `scripts/restore_demo_folders.py` | Both demo folders rebuilt from the dataset; all 48 files match the manifests, byte-identical to the development copies |
| Dataset location via `PIAD_DATASET_ROOT` and via `data/PIAD_dataset`; scripts started from another directory | Both work |
| `scripts/demo.sh check` (full SHA-256 re-hash) | 19 checks, 0 failed (2 warnings before the optional packages were installed; 22 checks with `--llm`, 1 warning: Qwen files not downloaded) |
| `scripts/demo.sh up` / `status` / `down` | Ready in 44–46 s; backend, 2 edge models (EXPERIMENTAL), cloud service with 30/30 categories ready; clean stop, 0 undecided inspections |
| Cloud start-up self-check (one stored validation image per category) | 30/30 ok, scores equal to the stored research scores |
| Routing thresholds | Identical to the development installation (Parts: 0.1372 / 0.2563 / cloud 2.5039; Filter: 0.1586 / 0.2980 / cloud 1.8429) |
| Health and readiness endpoints, dashboard page and static files | `/api/v1/health` alive, `/api/v1/health/ready` ready, `/app/` 200, `/static/js/app.js` 200 |
| Demonstration sequence `scripts/demo.sh present` (folder replay) | Parts line: 24 ACCEPT / 12 REJECT / 0 REVIEW, 12 escalated to PatchCore; genuine cloud outage: 12 / 12 / 12 REVIEW; cloud restarted in 41 s |
| Automated tests, required + optional packages, `PIAD_GPU_TESTS=1 PIAD_FULL_CHECK=1` | **353 passed, 2 skipped** (the two Qwen tests) |
| Automated end-to-end test `scripts/30_system_e2e.py` (real models, headless Chrome) | **27/27 checks pass**: edge scores equal the stored scores (max rel. diff 7.5e-6), cloud verdicts equal (0.0), dashboard pages, CSV exports, analytics, offline assistant, graceful stop, database invariants |

## Failed, then explained

| Check | Result |
|---|---|
| Automated tests with **only the required** packages | 346 passed, 7 failed, 2 skipped. 6 failures in `tests/test_assistant.py` need the optional `anthropic` package (`requirements-assistant.lock.txt`); 1 was a link to this file before it existed. With the optional lock files installed: all pass (above). |

## Not tested

| Item | Why |
|---|---|
| `scripts/download_pretrained.sh` | Not run: the pretrained files came from the model bundle. The URLs and SHA-256 values are the pinned ones from `configs/models/`. |
| `scripts/export_model_bundle.sh` from another PC | Run once on the development workstation (34 files, verified). |
| Install on a second, different PC | Only this PC was available. |
| Real cameras (laptop browser camera, USB/device camera), physical actuator, remote cloud over a network | No hardware / not part of this release test. |
| CPU-only operation | Not supported by the default configuration (CUDA). |

## Update 2026-11-14: single-image upload (dashboard "Upload image" button)

New: `src/piad_ec/app/static/js/upload.js` (+ 4 lines in `live.js`), tests `tests/test_upload_ui.py`. The button posts
the file to the existing `POST /api/v1/inspections` (`services.process_image`, the function folder replay uses); no
backend, model, threshold or routing change. For this round the Qwen model was linked (read-only) into
`models/llm/`.

| Check | Result |
|---|---|
| Automated tests, all optional packages, Qwen model present, `PIAD_GPU_TESTS=1 PIAD_FULL_CHECK=1` | **361 passed, 0 skipped** (incl. the 6 new upload tests and the 2 Qwen GPU tests) |
| New tests with mock models in headless Chrome | PNG and JPEG upload → result card, history, 1 decision + 1 simulated actuation each, files under `images/<day>/`; refused in the browser: no file, GIF, PDF, BMP, empty; refused by the server with nothing stored: text named `.png` and truncated PNG (`invalid_image`), file over the limit (`too_large`), unknown category (`unknown_category`); cloud unreachable → REVIEW / HOLD_FOR_REVIEW; failing edge model → SYSTEM_FAILURE / SAFE_HOLD; offline assistant counts uploads |
| **Real-model** test (GPU): upload of `parts_line_001.png` through the button, EfficientAD-S pilot | Edge score equal to the stored research score; ACCEPT; heatmap shown |
| **Full real stack** (`up --llm`, ports 8100–8102), uploads through the dashboard in headless Chrome | `parts_line_002.png` (Sim/CL/Parts): edge 0.138501 (= stored score), uncertain → PatchCore 2.4708 → ACCEPT, actuator PASS (simulated). A PIAD Real/IL/11Filter camera photo (JPEG) and the same photo enlarged to 4032×3024 (phone resolution, 287 KB): edge ≈ 0.296 (uncertain) → PatchCore ≈ 2.27 → REJECT. No JavaScript errors. |
| Real cloud outage (`cloud-stop`) then upload of an uncertain image | REVIEW, actuator HOLD_FOR_REVIEW, events `cloud_unavailable`, `held_for_review` |
| Qwen3-4B assistant over the uploaded records | Language-model mode; answer "6 inspections … ACCEPT 2, REJECT 4", matching the database |
| History filter `source_type=api_upload`; database after `down` | 7 uploads listed; items 7 = decisions 7 = actuations 7; `integrity_check` ok; 0 undecided |

**Not tested:** a real photograph taken with a phone (none available here); EXIF-rotated photos (the rotation tag is
not applied - documented in docs/RUN_SYSTEM.md, section 8.1). **Found:** the test suite needs the model files installed
even for mock-model tests (the backend verifies the checkpoints at start-up); now stated in the README and
INSTALLATION.md.

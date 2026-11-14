# Troubleshooting

Each problem below says how to recognise it, why it happens, and how to fix it. Commands run on the workstation,
inside the project folder, unless stated otherwise. Replace `demo` with your instance name.

**First steps for any problem:**

```bash
scripts/demo.sh status demo        # what is running, readiness, active session
scripts/demo.sh check --quick      # environment, files, GPU, ports, disk (when the system is stopped)
```

Logs of an instance are in `data/app/<instance>/logs/`:

| Log | Contents |
|---|---|
| `backend.out` | Backend start-up and errors |
| `cloud_service.out` | Cloud PatchCore service |
| `llm_server.out` | Qwen language model (only with `--llm`) |
| `app.jsonl` | One JSON line per backend event |

Show the end of a log with, for example, `tail -n 50 data/app/demo/logs/backend.out`.

## Port already in use

**How to recognise it:**
- `check` shows `[FAIL] backend port 8000: in use` (or `cloud service port 8001`);
- `up` stops with `ERROR: pre-start checks failed: backend port 8000: in use`;
- with `--llm`: `[WARN] language-model port 8002: in use`.

**Causes and fixes:**
1. **The system is already running**, often under another instance name. Check `scripts/demo.sh status <name>` for
   your instances, then stop it with `scripts/demo.sh down <name>`.
2. **Another program uses the port.** Find it with `ss -ltnp | grep ':8000'`. The process name is shown; it may be
   hidden if the process belongs to another user. Close that program.
3. **Use other ports:** `scripts/demo.sh up demo --port 8010 --cloud-port 8011 --llm-port 8012`, then open
   `http://127.0.0.1:8010/app/`. `present`, `status` and `down` find the ports by themselves.

**`ERROR: instance 'demo' is already running`** is a related message: one of the instance's processes is still alive.
Run `scripts/demo.sh down demo` first. This also happens after a backend crash, because the cloud service is still
running.

## Cloud service not ready

**How to recognise it:**
- `up` stops with `ERROR: the cloud service exited during start-up (exit code N)`;
- or `ERROR: the cloud service was not ready after 900 s`.

**What to do:**
1. `tail -n 50 data/app/demo/logs/cloud_service.out`.
2. Typical causes:

   | In the log | Fix |
   |---|---|
   | `CUDA out of memory` | See [GPU out of memory](#gpu-out-of-memory). |
   | `FileNotFoundError` for a checkpoint, or a registry problem | See [Missing images or checkpoints](#missing-images-or-checkpoints). |
   | Port error (`address already in use`) | See [Port already in use](#port-already-in-use). |

3. A normal start takes about 43 s for the cloud service (30 categories are loaded). Wait for the summary.

**While the system runs:**
- **How to recognise it:** the status bar shows `cloud: unreachable` and a yellow "Degraded" banner. Uncertain images
  become REVIEW. This is the safe behaviour, not a bug.
- **Fix:** `scripts/demo.sh cloud-start demo` (about 42 s). If `cloud-start` says `the cloud service is already
  running`, it is up, and the backend reconnects within about 2 s.

## Backend start-up failure

**How to recognise it:** `up` stops with `ERROR: the backend exited during start-up (exit code N)` or `… was not
ready after 300 s`. The cloud service is stopped again automatically.

**What to do:**
1. `tail -n 50 data/app/demo/logs/backend.out`.
2. Typical causes:

   | Cause | Fix |
   |---|---|
   | GPU memory | See [GPU out of memory](#gpu-out-of-memory). |
   | Port in use | See [Port already in use](#port-already-in-use). |
   | A missing edge checkpoint | See [Missing images or checkpoints](#missing-images-or-checkpoints). |
   | A broken Python environment (`ModuleNotFoundError`) | Run `scripts/demo.sh check`; reinstall from the lock files ([INSTALLATION.md](INSTALLATION.md#3-create-the-python-environment)). |

3. `.venv/bin/python: No such file or directory` means the Python environment was not created
   ([INSTALLATION.md](INSTALLATION.md)).

## GPU out of memory

**How to recognise it:**
- `CUDA out of memory` in a log;
- `[WARN] GPU: … MiB free of 16376` in `check` (less than about 5 GB free);
- with `--llm`: `WARNING: local language model not started (not enough free GPU memory for the language model (… GiB
  free, 11.5 GiB needed incl. 1.5 GiB kept for the backend)); the assistant runs in offline mode`.

**What to do:**
1. Run `nvidia-smi`. The bottom table lists the processes using the GPU.
2. Stop other GPU programs: other instances (`scripts/demo.sh down <name>`), training jobs, notebooks, a running
   `pytest`.
3. Start without `--llm`. The inspection system needs about 4 GB; with Qwen, about 12–13 GB.
4. Do not run the automated tests while the system runs: they load models too.

## Qwen unavailable

**How to recognise it:**
- `up --llm` prints `WARNING: local language model not started (<reason>); the assistant runs in offline mode`;
- or answers carry the notice "The language model was not used for this answer …".

The inspection system works normally in both cases.

| Reason in the warning | Fix |
|---|---|
| `local language model: packages: transformers not installed` | `.venv/bin/python -m pip install --require-hashes --no-deps -r requirements-llm.lock.txt` |
| `local language model: files: … missing [...]` | Download the model ([INSTALLATION.md, section 7](INSTALLATION.md#7-optional-local-language-model-qwen3-4b)). |
| `language-model port 8002: in use` | Stop the program using it, or use `--llm-port 8012`. |
| `not enough free GPU memory …` | See [GPU out of memory](#gpu-out-of-memory). |
| `the language-model server exited during start-up …` / `the language model could not be loaded (…)` | `tail -n 50 data/app/demo/logs/llm_server.out`. A SHA-256 mismatch means a weight file is damaged: download it again. |
| Notice under answers: "…could not be reached" | Qwen stopped while the system was running. Restart: `scripts/demo.sh down demo`, then `scripts/demo.sh up demo --llm`. |
| Notice under answers: busy or timed out | Qwen was busy with another answer, or the answer took too long. Ask again when no images are being processed ([GENAI_GUIDE.md](GENAI_GUIDE.md#4-when-to-ask-questions)). |

Check the whole set-up with `scripts/demo.sh check --quick --llm`.

## Dashboard not loading

| Symptom | Cause | Fix |
|---|---|---|
| Browser: "Unable to connect" / "This site can't be reached" | The backend is not running, or a wrong port is used. | `scripts/demo.sh status demo`. Use the URL from the `Dashboard:` line of the start summary (default `http://127.0.0.1:8000/app/`). |
| The page opens but stays empty, or pages stop loading | Too many dashboard tabs: each holds a live connection, and browsers allow only about six per server. | Close tabs; keep at most 4–5. Reload. |
| Status bar `backend: unreachable`, `live: reconnecting` | The backend stopped or crashed. | See [Database or shutdown issues](#database-or-shutdown-issues) (crash recovery). The page reconnects by itself once the backend runs again. |
| Status bar `backend: degraded`, `cloud: unreachable` | The cloud service is down. | `scripts/demo.sh cloud-start demo`. |
| Old page version after an update | Browser cache. | Reload with Ctrl+Shift+R. |
| Error messages in the page | A browser or network error. | Open the browser console (F12 → Console) and note the messages. |

## SSH tunnel failure

These problems happen on the laptop, for the camera demonstration ([CAMERA_SETUP.md](CAMERA_SETUP.md)).

| Message on the laptop | Cause | Fix |
|---|---|---|
| `Connection refused` / `Connection timed out` (port 22) | Workstation not reachable, or no SSH server on it. | Check the address and network. Ask the administrator whether SSH is enabled. |
| `Permission denied` | Wrong user name, password or key. | Check them. |
| `bind [127.0.0.1]:8000: Address already in use` | Port 8000 is busy on the laptop. | `ssh -N -L 8080:127.0.0.1:8000 <user>@<workstation>`, then open `http://localhost:8080/app/`. |
| `channel …: open failed: connect failed: Connection refused` (printed when the page loads) | The tunnel works, but the backend on the workstation is not running. | Start it on the workstation (`scripts/demo.sh up camdemo`). |
| The page stops updating after a while | The tunnel was closed, or the laptop slept. | Restart the `ssh` command, then reload the page. |

## Camera permissions or camera unavailable

The dashboard shows these messages on the Live page (Browser camera tab):

| Message | Fix |
|---|---|
| "This page is not a secure context, so the browser does not allow camera access…" | Open the dashboard through the SSH tunnel as `http://localhost:8000/app/`, not with the workstation's address. |
| "Camera permission denied. Allow camera access for this site in the browser settings and try again." | Chrome: camera or lock icon in the address bar → Camera → Allow → reload. Firefox: camera icon in the address bar → remove the block → reload. Also allow the browser in the operating system's camera privacy settings. |
| "No camera found on this computer (or the selected camera is not available)." | Check that the laptop has a camera and that it is not switched off or covered. Select it in the Camera list. |
| "The camera is in use by another application or could not be started." | Close video calls, camera apps and OBS's own camera source, then click **Enable camera** again. |
| "Camera access is blocked by the browser's security policy (secure context required)." | As for "not a secure context" above. |

**Device camera on the workstation** (future Logitech test): a session fails at once with `camera not found` if no
`/dev/video*` device exists. That is expected: no camera is attached ([CAMERA_SETUP.md](CAMERA_SETUP.md#10-future-source-logitech-usb-webcam-not-tested)).

## Missing images or checkpoints

| Message | Fix |
|---|---|
| `[FAIL] model registry and checkpoints: … problems: …` | A model file is missing or changed (SHA-256 differs). Install the files again: `scripts/import_models.sh BUNDLE_FOLDER` ([MODEL_SETUP.md](MODEL_SETUP.md)). Never edit `configs/models/model_registry.yaml` or the checkpoints. |
| `[FAIL] demo folders: no demo folders` or `[FAIL] demo folder parts-line-v1: … missing [...]` / `changed [...]` | Rebuild it from your PIAD copy: `.venv/bin/python scripts/restore_demo_folders.py` ([INSTALLATION.md](INSTALLATION.md#5-dataset-and-demo-images)). |
| `[FAIL] folder root 'piad' (PIAD dataset): not found: …` | The dataset is not at `data/PIAD_dataset` and `PIAD_DATASET_ROOT` is not set. In the current version the backend **cannot start** without it (checked for this release): link the dataset (`ln -s /path/to/PIAD_dataset data/PIAD_dataset`) or set `PIAD_DATASET_ROOT` ([MODEL_SETUP.md](MODEL_SETUP.md#3-the-piad-dataset)). |
| Live page: a folder shows `0 image(s) in this folder` | That folder has no images directly inside. Click into a sub-folder, for example `parts-line-v1`. |

## Insufficient disk space

**How to recognise it:**
- `check` shows `[WARN] disk space: … GB free` (below 10 GB);
- or `[FAIL]` (below 3 GB), and `up` refuses to start.

**What to do:**
1. See what uses space: `du -sh data/app/* | sort -h | tail`.
2. Archive instances you no longer need: `scripts/demo.sh reset <name> --confirm <name>`. This **moves** the
   instance to `data/app/_archive/`.
3. Then delete archives you are sure you do not need, by hand (`data/app/_archive/<name>-<time>/`). Each inspection
   uses about 0.31 MB.
4. **Never delete** `models/`, `runs/04_evaluate/`, `predictions/` or the dataset. The application needs them.

## Corrupt input images

Broken files are **expected to be handled**, not to crash anything:

| Source | What happens (verified) |
|---|---|
| Folder replay | Each broken file (truncated, empty, wrong format) is counted as **failed**, listed under **Failures** with its reason, and skipped. It is not inspected and never counted as a defect. The session continues. Files with other extensions (`.txt`, `.gif`) are ignored. Example: `parts-faults-v1` gives 6 processed, 4 failed. |
| Upload through the API | Refused with `HTTP 415` and `"code": "invalid_image"`; nothing is stored. |

If a valid image is reported as failed, check that it opens in an image viewer and is a JPEG or PNG.

## Database or shutdown issues

| Situation | What it means | What to do |
|---|---|---|
| `down` shows `"backend_exit": 0`, `"undecided_inspections": 0` | Clean stop. | Nothing. |
| `down` shows `"killed_backend": true` | The backend did not stop within 2 minutes and was forced. | Run `scripts/demo.sh up demo`: inspections left without a decision are finalised as SYSTEM_FAILURE at start-up. Keep `backend.out` and `app.jsonl` if it repeats. |
| `down` shows `"undecided_inspections": N` (N > 0) | The backend stopped abruptly (crash or kill) before deciding N images. | Start again with `up`. Those N become **SYSTEM_FAILURE** with actuator `SAFE_HOLD` "not issued", and the session becomes `interrupted`. No manual repair. |
| `ERROR: no running stack recorded for instance 'demo'` | Nothing was started under that name, or it was already stopped. | `scripts/demo.sh status demo`; check the instance name. |
| The backend crashed: `status` shows `"backend_alive": false`, `"cloud_alive": true` | The cloud service is still running. | `scripts/demo.sh down demo`, then `scripts/demo.sh up demo`. |
| `ERROR: no session … in instance '…'` from `validate-session` | The session id is incomplete or from another instance. | Use the full 36-character id (Detail page → Record → *Session*). |
| `ERROR: instance 'demo' is not running` from `present` | `present` needs a running stack. | `scripts/demo.sh up demo` first. |
| You suspect inconsistent records | | Run the read-only consistency check from [END_TO_END_TESTING.md](END_TO_END_TESTING.md#before-you-start) (point 4). It must print `ALL CHECKS PASSED`. |

**Never edit, copy over or delete `inspections.sqlite` by hand while the system runs.** To start with an empty
history, use a new instance name, or `reset` (which archives).

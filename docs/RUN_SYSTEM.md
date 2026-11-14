# Running the system

This guide explains how to start PIAD Inspect, use every part of it, and stop it safely. The system must already be
installed ([INSTALLATION.md](INSTALLATION.md)).

**Where to type commands:** in a terminal **on the GPU workstation, inside the project folder** (the folder that contains `scripts/demo.sh`).
Only the dashboard (a web page) and the SSH tunnel may be used from a laptop.

## 1. Words used in this guide

| Word | Meaning |
|---|---|
| **Stack** | The programs that make up the system: the cloud PatchCore service (port 8001), the backend with the edge model and dashboard (port 8000), and optionally the Qwen language model (port 8002). |
| **Instance** | A separate database and file store under `data/app/<name>/`, for example `data/app/demo/`. Every command takes the instance name; the default is `demo`. Use a new name to start with an empty history without touching older records. |
| **Session** | One run of image acquisition, for example 36 images from a folder. |
| **Inspection** | One image: edge score, maybe a cloud score, one final decision, one simulated actuator command. |

## 2. The commands

Every command is `scripts/demo.sh <command> [instance] [options]`.

| Command | What it does | When to use it |
|---|---|---|
| `scripts/demo.sh check` | Checks the Python packages, configuration, model files (recomputes their SHA-256), demo images, GPU, ports and disk space. Starts nothing, changes nothing. | Before every demonstration. |
| `scripts/demo.sh check --llm` | The same, plus 3 checks for the optional Qwen model (packages, files, port 8002). Problems there are only warnings. | Before starting with `--llm`. |
| `scripts/demo.sh check --quick` | The same without recomputing the checkpoint hashes. | For a faster check. |
| `scripts/demo.sh up demo` | Runs the checks, starts the cloud service, waits until it is ready, then starts the backend and waits until it is ready. Prints a summary. **The assistant runs in offline mode.** | Normal start (option A). |
| `scripts/demo.sh up demo --llm` | The same, and starts the Qwen language model between the cloud service and the backend. **The assistant uses Qwen.** If Qwen cannot start, the system still starts, in offline mode, with a `WARNING` line. | Start with the language-model assistant (option B). |
| `scripts/demo.sh status demo` | Shows what is running: process ids, ports, readiness and the active session. | Any time. |
| `scripts/demo.sh present demo` | Runs the main demonstration on the pre-recorded images, step by step. Press Enter before each step. The stack must already be running. | Demonstrations and the video (section 7). |
| `scripts/demo.sh down demo` | Stops the backend first (an active session is finished cleanly), then Qwen, then the cloud service. Reports the result. | Always, to stop. |
| `scripts/demo.sh cloud-stop demo` / `cloud-start demo` | Stops or restarts only the cloud service: a real cloud outage. | Outage tests (section 13). |
| `scripts/demo.sh validate-session demo <session-id>` | A report on one stored session: frames, decisions, timing and four yes/no checks. | Camera test, end-to-end tests. |
| `scripts/demo.sh reset demo --confirm demo` | **Moves** the instance folder to `data/app/_archive/demo-<time>/`, so the next start has an empty history. Deletes nothing. It refuses while the stack runs and refuses recorded test-run instances (`run-…`). | Only when you want a fresh start under the same name. |

Options of `up`:
- `--port` (backend, default 8000);
- `--cloud-port` (default 8001);
- `--llm-port` (default 8002);
- `--quick` (skip hash recomputation);
- `--foreground` (stay attached; Ctrl+C stops everything).

`present` also takes:
- `--filter`: adds the EXPERIMENTAL Filter segment;
- `--interval-ms N`: time between images, default 1500.

## 3. Before starting: the check

```bash
scripts/demo.sh check
```

Expected end of the output (measured on the workstation):

```
[OK  ] GPU: NVIDIA RTX A4000: 16352 MiB free of 16376
[OK  ] backend port 8000: free
[OK  ] cloud service port 8001: free
[OK  ] disk space: 27.5 GB free (about 0.31 MB per inspection on disk, measured)

18 checks: 0 failed, 0 warnings
```

- **`[FAIL]`:** do what the `fix:` line under it says.
- **`[WARN]`:** read it. For example, low disk space.

`up` runs the same checks itself and refuses to start if one fails.

## 4. Start the system

Choose **one** of the two options. They differ only in how the assistant writes answers. Inspections, models,
decisions and the dashboard are identical.

**Option A: offline assistant (default, simplest)**

```bash
scripts/demo.sh up demo
```

**Option B: with the local Qwen3-4B language model** (needs the one-time set-up in
[INSTALLATION.md](INSTALLATION.md#7-optional-local-language-model-qwen3-4b))

```bash
scripts/demo.sh up demo --llm
```

What you see (option A, measured: 47 s in total, of which 43 s are spent loading the 30 PatchCore models):

```
starting the cloud PatchCore service (log data/app/demo/logs/cloud_service.out) ...
starting the backend (log data/app/demo/logs/backend.out) ...

========================================================================
 PIAD Inspect is ready (instance 'demo', start-up 47.1 s)
 Dashboard:   http://127.0.0.1:8000/app/
 From a laptop: ssh -N -L 8000:127.0.0.1:8000 <user>@<workstation>   then open http://localhost:8000/app/
 Edge models: Sim/CL/Parts: efficientad-s-pilot-70k/corrected (EXPERIMENTAL); Real/IL/11Filter: ...
 Cloud:       PatchCore service ok (2 configured categories)
 Routing:     Sim/CL/Parts: demo-parts-v1 (demo); Real/IL/11Filter: demo-filter-v1 (demo)   (DEMO policy, ...)
 Assistant:   offline mode (no API credentials in the server environment (ANTHROPIC_API_KEY))
 Actuator:    simulated (no physical actuator is driven)
 Stop:        scripts/demo.sh down demo
========================================================================
```

- **Option A:** the `Assistant:` line mentions `ANTHROPIC_API_KEY`. This is **expected**. It only says that no
  hosted language model is configured, and none is needed.
- **Option B** (measured: 54 s in total, Qwen ready after about 8 s):
  - an extra line `starting the local language-model server (optional; log data/app/demo/logs/llm_server.out) ...`;
  - the summary shows `Assistant:   llm mode - local model Qwen/Qwen3-4B-Instruct-2507`.
- **Option B, if Qwen cannot start:** you see `WARNING: local language model not started (<reason>); the assistant
  runs in offline mode`. Everything else works. See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#qwen-unavailable).
- **Switching between A and B:** stop (`scripts/demo.sh down demo`) and start again with the other command. The mode
  cannot change while the system runs. Stored inspections are kept.

## 5. Check that everything is ready

```bash
scripts/demo.sh status demo
```

Look for:
- `"backend_alive": true`;
- `"cloud_alive": true`;
- `"readiness": "ready"`;
- with option B, `"llm_alive": true`.

`"active_session": null` means no image acquisition is running.

Optional, for more detail (the same information the dashboard uses):

```bash
curl -s http://127.0.0.1:8000/api/v1/health/ready      # backend: "status":"ready", database, edge models, cloud reachable
curl -s http://127.0.0.1:8001/v1/health/ready          # cloud: "status":"ready","configured":30,"ready":30
```

## 6. Open the dashboard

**On the workstation**, open **http://127.0.0.1:8000/app/** in Chrome or Firefox.

**From a laptop**, see [CAMERA_SETUP.md](CAMERA_SETUP.md), sections 3–4 (SSH tunnel, then `http://localhost:8000/app/`).

The **status bar** at the top must show:
- `backend: ready`;
- `cloud: reachable`;
- `live: connected`.

The left menu has these pages:

| Page | What it shows |
|---|---|
| **Live inspection** | Start and control image acquisition; each new inspection appears with its image, scores, heatmaps and decision. |
| **Production overview** | Counts, rates, a chart over time, per-category and per-source tables, latency, reliability; CSV exports. |
| **Inspection history** | Every stored inspection, with filters; click a row for its detail page. |
| **System health** | Backend, cloud service, acquisition, models, GPU, latency, routing policy, recent errors. |
| **Assistant** | Questions about the stored records ([GENAI_GUIDE.md](GENAI_GUIDE.md)). |

The bottom-left corner always shows: Routing **DEMO policy**, Edge model **EXPERIMENTAL**, Actuator **simulated**.

Keep at most 4–5 dashboard tabs open. Each tab holds a live connection, and browsers allow only about six per server.

## 7. The main demonstration (pre-recorded images)

This is the standard demonstration and the sequence for the video. It sends the 36 pre-recorded Parts images through
the real system, then stops the cloud service for real. It uses **only pre-recorded images**. The camera has its own,
separate demonstration ([CAMERA_SETUP.md](CAMERA_SETUP.md)).

With the stack running, in a terminal:

```bash
scripts/demo.sh present demo
```

The tool prints a title and `Press Enter to start this step ...` before each step. After each step it prints `Done:`
with the outcomes, and links to open in the browser.

| Step | What happens | Expected result (measured, identical on every run) |
|---|---|---|
| A. Parts line | 36 images, one every 1.5 s (about 55 s). | `Done: 36 inspections, outcomes {'ACCEPT': 24, 'REJECT': 12, 'REVIEW': 0, 'SYSTEM_FAILURE': 0}, 12 escalated to PatchCore.` Then three links: an edge ACCEPT, an edge REJECT, and an image escalated to PatchCore. |
| B. Filter (only with `--filter`) | 8 good Filter images from the dataset. | `REJECT 8`. **EXPERIMENTAL**: a known limitation; the edge model reacts to the lighting of these images. |
| C. Cloud outage | The cloud service is stopped (`Cloud service stopped (0.2 s)`), then the 36 images run again. | Status bar `cloud: unreachable` within about 2 s. `Done: outcomes {'ACCEPT': 12, 'REJECT': 12, 'REVIEW': 12, ...}`: the 12 uncertain images are held for REVIEW. A link to a REVIEW detail and to History filtered to REVIEW. |
| D. Cloud back | The cloud service restarts. | `Cloud service ready again after 41.6 s`; status bar back to `cloud: reachable`. Links to Overview, History, Assistant. |

At the end it prints `Sequence finished.` and the three example inspection ids. The whole sequence takes about 2.5
minutes plus your pauses.

**Waiting between steps is allowed.** While the tool waits for Enter, nothing is processed, so you can show pages and
ask the assistant questions.

## 8. Run image acquisition yourself (folder replay)

The Live page can replay any folder under the allowed roots: `demo` (the demo images) and `piad` (the dataset,
read-only).

1. Open **Live inspection**. In the **Source** card, choose the tab **Folder replay**.
2. **Category:** `Sim/CL/Parts`.
3. **Root:** `demo`. The folder list shows `parts-faults-v1` and `parts-line-v1`. Click **parts-line-v1**. The box
   says `36 image(s) in this folder · selected for replay`.
4. Leave the defaults: Order `natural (default)`, Seed 0, Interval ms 500, Speed 1, Queue 8.
5. Click **Start session**. The session badge shows **RUNNING**, and the counters (captured, submitted, processed,
   …) count up.

**Session buttons:**

| Button | What it does |
|---|---|
| **Pause** / **Resume** | Stops reading new images, then continues. Images already queued are still inspected. |
| **Stop** | Stops reading; images already queued are still inspected (nothing is lost). The session ends with reason `user_stop`. |
| **Stop & cancel queue** | Stops reading and cancels queued images. They are counted as "cancelled" and listed, not inspected. |
| **Replay** | Starts a new session with the same folder, files and order. |

When the folder is finished, the session shows **COMPLETED** (`source_exhausted`), and a **summary** appears under
the counters. It has **Download summary (JSON)** and **Download summary (CSV)** buttons.

### 8.1 Upload a single image (for example a phone photo)

One image can be inspected without a session. It goes through **the same pipeline as folder replay**:
- server-side checks;
- storage in `data/app/<instance>/images/<day>/`;
- the EfficientAD-S edge model;
- the DEMO routing;
- PatchCore when the edge model is uncertain;
- one final decision;
- one simulated actuator command;
- the database and the live update.

1. Copy the photo from the phone to the PC (USB cable, cloud drive, e-mail …). It must be **PNG or JPEG**
   (`.png`, `.jpg`, `.jpeg`). iPhones save HEIC by default: choose "Most Compatible" in the camera settings, or
   export the photo as JPEG.
2. Open **Live inspection**. The **Upload image** card is under the **Source** card.
3. **Image file:** click **Choose file** and select the photo.
4. **Category:** the product category the photo shows (`Sim/CL/Parts` or `Real/IL/11Filter` in the default
   configuration).
5. Click **Upload image**. The message under the button shows the outcome and the inspection id, for example
   `photo.jpg: ACCEPT · inspection d27112e8 (stored in the history)`.
6. The right side shows **Uploaded image** (source "API upload"):
   - the original image and the edge heatmap (EfficientAD-S);
   - the cloud heatmap (PatchCore) when the image was escalated;
   - the edge score against the thresholds;
   - the decision (ACCEPT / REJECT / REVIEW / SYSTEM FAILURE);
   - the simulated actuator command, the timing and the processing timeline.

   Click the id for the full **Inspection detail** page.
7. The inspection is in **Inspection history**. Filter by **Source → API upload** to list only uploads. It is also in
   the analytics, the CSV exports and the assistant's answers.

| What happens | Why |
|---|---|
| `choose an image file first` / `…: only PNG or JPEG (.png, .jpg, .jpeg) files can be uploaded` / `… is empty` | Checked in the browser; nothing is sent. |
| `not inspected: … (invalid_image)` | The file is not a decodable image (for example truncated). Nothing is stored. |
| `not inspected: image larger than 20.0 MB (too_large)` | Over `server.max_upload_mb` in `configs/app/default.yaml` (default 20 MB). Images over 50 megapixels are also refused (`invalid_image`). |
| `not inspected: … (unknown_category)` | The category has no configured models. |
| Outcome **REVIEW** | The edge model was uncertain and the cloud service gave no valid answer in time (for example it is stopped). |
| Outcome **SYSTEM FAILURE** (message in red) | No model gave a valid score; the actuator command is SAFE_HOLD. |

**Important for phone photos:**
- **Out of distribution.** The models were trained only on PIAD images of these objects. A photo of anything else is
  outside what they have seen, so the decision shows the pipeline working, not a meaningful quality verdict.
  The Filter category also has known false alarms caused by lighting.
- **Orientation.** The image is analysed exactly as its pixels are stored; the phone's rotation tag (EXIF) is not
  applied. If the photo appears sideways in an image viewer that ignores rotation tags, rotate and save it before
  uploading.

**Without the dashboard** (same endpoint the button uses):

```bash
curl -X POST --data-binary @photo.jpg -H "Content-Type: image/jpeg" \
  "http://127.0.0.1:8000/api/v1/inspections?category=Sim/CL/Parts&filename=photo.jpg"
```

## 9. See the predictions and heatmaps

- **Live inspection** shows the current inspection: original image, **edge heatmap (EfficientAD-S)**, **cloud heatmap
  (PatchCore)** (or "not escalated: decided at the edge"), the edge score on a scale with the two DEMO thresholds,
  the decision, the simulated actuator command, the timing and the processing timeline.
- Click the inspection id (or a thumbnail under **Recent inspections**) to open its **Inspection detail** page.

The **Inspection detail** page contains:

| Part | Contents |
|---|---|
| Header | Final outcome (ACCEPT, REJECT, REVIEW or SYSTEM_FAILURE), the full id, file, category, time, who decided (edge model or cloud model) and the actuator command `(simulated)` |
| Images | Original, edge heatmap, cloud heatmap |
| Scores | Edge and cloud anomaly score bars with the thresholds; a sentence that explains the routing |
| Decision | Basis, routing state (`confident_normal`, `confident_anomaly`, `uncertain`), reason, policy, deadline |
| Actuator | Command (PASS / REJECT / HOLD_FOR_REVIEW / SAFE_HOLD), `simulated-reject-gate (simulated)` |
| Processing timeline and timing | Each step with its time in ms |
| Edge prediction / Cloud prediction | Model, status, score, thresholds, device, timing, request id, checkpoint hash |
| Events, errors and late results | For example `cloud_unavailable` during an outage |
| Record | Inspection id, session id, frame, image SHA-256 |

**Real versus simulated:** the scores, heatmaps and decisions come from the real models. Only the actuator is
simulated: the command is recorded, and no device moves.

## 10. Inspection history

Open **Inspection history**. The filters are: **Decision**, **Category**, **Source**, **Routing** (All, Edge-only,
Cloud-escalated), **From (UTC)**, **To (UTC)** and **Inspection ID / file**. Click **Apply**. **Reset** clears them.
**Export CSV** downloads the matching inspections.

Example: Decision `REVIEW` → Apply shows only inspections held for review. A direct link also works:
`http://127.0.0.1:8000/app/#/history?outcome=REVIEW`.

## 11. Analytics and exports

Open **Production overview**.
- **Time range:** Last hour, Last 24 hours (default), Last 7 days, Last 30 days, All time, or Custom range (UTC), with
  From / To fields and **Apply**.
- **Category** and **Source** filters.
- The cards show:
  - total inspections;
  - **model verdicts**: ACCEPT, REJECT and the **defect rate** = REJECT / (ACCEPT + REJECT), with the counts;
  - **not model verdicts**: REVIEW and SYSTEM FAILURE, never counted as defects;
  - **routing**: edge-only versus escalated to the cloud.
- Below: a chart over time, outcomes by category and by source, measured latency (percentiles are hidden when there
  are too few samples), operational reliability, the sessions in the range, and the models and thresholds behind the
  figures.
- **Export analytics CSV** and **Export inspections CSV** download the figures for the selected range and filters.
  Each CSV starts with comment lines (`# …`) that describe the range and the source.

All times are in **UTC**.

## 12. The assistant

Open **Assistant**, type a question, click **Ask**. Example: "How many inspections were performed today?". Under each
answer you see the stored facts it used.

- **Option B (Qwen):** ask only when no images are being processed. Wait for the presenter's `Done:` line, or for the
  session to show COMPLETED or STOPPED. While Qwen writes an answer, it shares the GPU with the inspection models,
  and inspection times roughly double. Decisions do not change.
- Full guide: [GENAI_GUIDE.md](GENAI_GUIDE.md).

## 13. Stop safely

```bash
scripts/demo.sh down demo
```

Expected output (measured; with option A there is no `llm_exit` line):

```
stopping the backend (active acquisition is drained first), then the cloud service ...
{
 "instance": "demo",
 "active_session_at_stop": null,
 "backend_exit": 0,
 "backend_stop_s": 0.2,
 "killed_backend": false,
 "cloud_exit": 0,
 "undecided_inspections": 0
}
```

- `"backend_exit": 0` and `"undecided_inspections": 0` mean a clean stop.
- If a session was running, it is finished first:
  - `active_session_after_stop` shows `"state": "stopped"`, `"end_reason": "backend_shutdown"`;
  - every image taken so far gets its decision. The backend waits up to 2 minutes for this.

Then close the browser tabs.

## 14. Recovering from problems

| Situation | What you see | What to do |
|---|---|---|
| Cloud service stopped or crashed | Status bar `cloud: unreachable`, a yellow "Degraded" banner. Uncertain images become REVIEW (safe). | `scripts/demo.sh cloud-start demo` (about 42 s). The backend reconnects by itself. |
| Backend crashed (or was killed) | Status bar `backend: unreachable`, `live: reconnecting`. `status` shows `"backend_alive": false`. `up` refuses with `instance 'demo' is already running`, because the cloud service is still running. | `scripts/demo.sh down demo`, then `scripts/demo.sh up demo`. Inspections left without a decision are recorded as **SYSTEM_FAILURE** at start-up (actuator command SAFE_HOLD, marked "not issued"), and the session is marked `interrupted`. No manual repair is needed. |
| Workstation lost power | Nothing runs. | `scripts/demo.sh down demo` (cleans up the record of the old processes), then `scripts/demo.sh up demo`. |
| Qwen stopped or failed | Answers come with a notice: "The language model was not used for this answer …"; they come from the offline rules. | Nothing is required. To get Qwen back: `down`, then `up demo --llm`. |
| Anything else | | [TROUBLESHOOTING.md](TROUBLESHOOTING.md) |

## 15. Where things are stored, and protecting records

| What | Where |
|---|---|
| Database | `data/app/<instance>/inspections.sqlite` |
| Images, heatmaps, thumbnails | `data/app/<instance>/images/`, `heatmaps/`, `thumbs/`, `renders/` |
| Logs | `data/app/<instance>/logs/`: `backend.out`, `cloud_service.out`, `llm_server.out`, `app.jsonl` |
| Record of the running processes | `data/app/<instance>/run/stack.json` (removed by `down`) |
| Instances created by the end-to-end test | `data/app/<run id>/` |

**To keep existing records safe:**
- Use a new instance name for each purpose: for example `demo` for demonstrations, `e2etest` for testing, `camdemo`
  for the camera. Starting a new name creates an empty database; other instances are not touched.
- `reset` only **moves** an instance into `data/app/_archive/`. Delete archives by hand only when you are sure.
- Never edit or delete the database files by hand. Never delete `models/`, `runs/04_evaluate/`, `predictions/` (the decision thresholds and stored scores) or the dataset.

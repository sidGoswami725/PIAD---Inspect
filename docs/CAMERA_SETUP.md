# Camera set-up: the laptop camera demonstration

This guide shows, step by step, how to send live images from a laptop's **built-in camera** to the inspection system
on the workstation. It is a **separate demonstration**. The main demonstration and video use pre-recorded PIAD images
([RUN_SYSTEM.md](RUN_SYSTEM.md#7-the-main-demonstration-pre-recorded-images)).

| | |
|---|---|
| **Status** | **PENDING.** Not yet performed with a real laptop camera. It counts as passed only after it has actually been done and the results recorded (section 8). Until then, only Chrome's synthetic test camera has been used (automated tests). |
| Time needed | About 15–20 minutes, including a rehearsal |
| Why a laptop | The workstation has no camera. The laptop runs only a web browser. The browser sends camera frames to the workstation, and the real models inspect them there. |

**What this demonstrates:** real frames from a real camera travel through the same pipeline as every other image:
1. the edge model (EfficientAD-S) scores each frame and makes a heatmap;
2. uncertain frames are escalated to PatchCore;
3. each frame gets a final decision and a simulated actuator command;
4. everything is stored and shown on the dashboard.

**What it does not demonstrate:**
- **Inspection quality.** A laptop camera does not see PIAD parts the way the training images do: other objects,
  viewpoint, lighting. The scores and decisions on camera images say nothing about how well defects are detected.
- **Physical actuation.** The actuator is simulated.

**Privacy:** every inspected frame is stored on the workstation (in the `camdemo` instance). Point the camera at an
object, not at people or private papers.

## 1. What you need

| Item | Requirement |
|---|---|
| Workstation | PIAD Inspect installed; `scripts/demo.sh check` shows no `[FAIL]`. |
| Laptop | Same network as the workstation; Chrome, Chromium or Firefox; a working built-in camera (test it once in a camera app, then **close** that app). |
| SSH | You can log in from the laptop with `ssh <user>@<workstation>`. Replace `<user>` with your account name on the workstation and `<workstation>` with its host name or IP address. Ask the workstation's administrator if you do not know them. |
| Laptop terminal | Linux or macOS: Terminal. Windows 10/11: PowerShell, where `ssh` is built in. |

## 2. On the workstation: start the system

Open a terminal on the workstation, in the project folder:

```bash
scripts/demo.sh status demo        # if "running": true, stop the main demonstration first: scripts/demo.sh down demo
scripts/demo.sh check --quick      # every line [OK  ] or [WARN]
scripts/demo.sh up camdemo         # about 50 s; wait for "PIAD Inspect is ready"
```

- `camdemo` is a separate instance, so camera inspections never mix with the main demonstration's records.
- Start **without** `--llm`. This demonstration does not use the assistant, and the GPU stays free for inspecting the
  frames.
- Note the port in the `Dashboard:` line (`8000` unless you chose another).

## 3. On the laptop: open the SSH tunnel

In a terminal **on the laptop**:

```bash
ssh -N -L 8000:127.0.0.1:8000 <user>@<workstation>
```

- Enter your password if asked.
- The command then shows **nothing** and keeps running. That is correct: it is the tunnel.
- **Keep this window open** for the whole demonstration.

What the tunnel does: `http://localhost:8000` on the laptop is carried, encrypted, to port 8000 on the workstation.
The dashboard has no login, so it is never opened to the network directly.

If port 8000 is already used on the laptop (error `bind … Address already in use`), use another local port, for
example `ssh -N -L 8080:127.0.0.1:8000 <user>@<workstation>`, and open `http://localhost:8080/app/` instead.

## 4. On the laptop: open the dashboard

In the laptop's browser, open **http://localhost:8000/app/**.

- It must be **`localhost`**, not the workstation's address. Browsers allow camera access only on secure pages, and
  `localhost` counts as secure.
- Check the status bar: `backend: ready`, `cloud: reachable`, `live: connected`.

## 5. Select the built-in camera and start

| Step | Do | You should see |
|---|---|---|
| 1 | Click **Live inspection** in the left menu. | The Source card with the tabs *Folder replay*, *Device camera*, *Browser camera*. |
| 2 | Click the tab **Browser camera**. | "The camera of **this computer** (laptop camera, or a USB webcam plugged into it)…". |
| 3 | Category: **Sim/CL/Parts**. | |
| 4 | Click **Enable camera**. The browser asks for permission: click **Allow**. | The preview shows the live camera image. |
| 5 | In **Camera**, choose the **built-in camera**, for example "Integrated Camera" or "FaceTime HD Camera". Do not choose a virtual camera such as "OBS Virtual Camera". | The preview switches to that camera. |
| 6 | Leave **Interval ms** at 1000 (one frame per second), Max width 1280, Queue 4. Click **Start session**. | Badge **RUNNING**; at the bottom of the preview: `capturing · sent N · skipped 0 · errors 0`. |
| 7 | Let it run for about 30 seconds. Hold an object in front of the camera. | *Captured* and *Processed* count up. Each frame appears as the current inspection with an edge score, an edge heatmap, a decision and the actuator command `(simulated)`. |

## 6. Confirm that the frames reach the workstation and are really inspected

**On the laptop's dashboard:**
1. The session line shows `browser camera <camera name> · Sim/CL/Parts · …`, and *processed* increases.
2. Open **Inspection history** → Source **Browser camera** → Apply. The camera inspections are listed with source
   "Browser camera".
3. Click one. The detail page shows:
   - the **stored camera frame**;
   - **Edge prediction**: model `efficientad-s-pilot-70k/corrected`, `Status ok`, a score, `Device cuda`, a request
     id and timings: a real model run on the workstation GPU;
   - the **edge heatmap**;
   - for escalated frames, a PatchCore score and heatmap;
   - the processing timeline from `captured` to `actuator command`.

**On the workstation**, while the session runs:

```bash
scripts/demo.sh status camdemo
```

`"active_session"` shows `"source_type": "browser_camera"` and `"state": "running"`, with the full `session_id`.
Note that id for step 8.

## 7. Stop safely

1. On the laptop, click **Stop**. The badge shows **STOPPED**, and a summary appears. Frames already received are
   still inspected; none are lost.
2. Close the dashboard tab. The browser releases the camera (its indicator light goes off).
3. On the workstation, check the stored records (use the full session id from step 6, or from any camera inspection's
   detail page → Record → *Session*):

   ```bash
   scripts/demo.sh validate-session camdemo <full-session-id>
   ```

   The report must show:

   | Field | Meaning |
   |---|---|
   | `"source_type": "browser_camera"` | It was a camera session. |
   | `"frames_captured"` and `"inspections_stored"` greater than 0 | Frames reached the workstation and were stored. |
   | `"checks"`: `frames_received`, `every_frame_accounted`, `all_inspections_decided`, `no_frozen_feed` all `true` | Every frame is accounted for; every inspection has its decision; the image was not frozen. |
   | `"decision_latency_ms"` | Median (and p95 when there are at least 20 frames) decision time, with the number of frames `n`. |
   | `"capture_interval_ms"` | How regularly frames were taken (close to the 1000 ms set). |

4. Stop the workstation services:

   ```bash
   scripts/demo.sh down camdemo
   ```

   The report must show `"backend_exit": 0` and `"undecided_inspections": 0`.
5. On the laptop, close the tunnel window (Ctrl+C).
6. Optional, **after** recording the results (section 8): archive the stored camera frames with
   `scripts/demo.sh reset camdemo --confirm camdemo`. This moves them to `data/app/_archive/` and deletes nothing.
   If they show anything private, delete that archive folder by hand afterwards.

## 8. Record the result

The test counts as performed only with these records. If you could not do it, record **"not performed"** and the
reason. **Never use folder (pre-recorded) images in its place.**

| Item | Your value |
|---|---|
| Date and time (UTC) | |
| Laptop model, operating system, browser and version | |
| Camera name as shown in the Camera list | |
| Network (Wi-Fi or cable) | |
| Session id | |
| Full output of `validate-session` | (attach) |
| Screenshots: Live page while running; one camera inspection's detail page | (attach) |
| Anything unexpected | |
| Result | pass / fail / not performed |

An extended validation (network interruption, hidden tab, denied permission) was defined in the development project;
it has not been performed.

## 9. Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| `ssh: connect to host … port 22: Connection refused` or timed out | Workstation not reachable, or SSH not running on it. | Check the address and that both machines are on the same network. Ask the administrator whether SSH is enabled. |
| `Permission denied (publickey,password)` | Wrong user name or password. | Check them; ask the administrator. |
| `bind [127.0.0.1]:8000: Address already in use` | Port 8000 is busy on the laptop. | Use `-L 8080:127.0.0.1:8000` and `http://localhost:8080/app/`. |
| The tunnel prints `channel …: open failed: connect failed: Connection refused` when the page loads | The workstation's backend is not running. | On the workstation: `scripts/demo.sh status camdemo`; start it if needed. |
| The dashboard does not load | Tunnel window closed, wrong address, or backend not running. | Keep the tunnel open; use `http://localhost:8000/app/`; check `status` on the workstation. |
| Yellow note "This page is not a secure context, so the browser does not allow camera access" | The page was opened with the workstation's address instead of `localhost`. | Use the tunnel and `http://localhost:8000/app/`. |
| The browser never asks for permission, or "Permission denied" | Camera access was blocked for this site earlier. | **Chrome:** click the camera or lock icon in the address bar → Camera → Allow, then reload. **Firefox:** click the camera icon in the address bar → remove the block, then reload. Also check the operating system's camera privacy settings (Windows: Settings → Privacy → Camera; macOS: System Settings → Privacy & Security → Camera). |
| "No camera found on this computer (or the selected camera is not available)" | No camera, or another program (video call, camera app, OBS) is using it. | Close the other program, then click **Enable camera** again. |
| The preview is black | Lens cover or privacy shutter closed; wrong camera selected. | Open the shutter; choose the built-in camera in the Camera list. |
| Status bar `cloud: unreachable` | The cloud service stopped. | Escalated frames are held for REVIEW. On the workstation: `scripts/demo.sh cloud-start camdemo`. |
| Frames counted as "skipped" | The browser tab was hidden or in the background. | Keep the dashboard tab visible during the session. |
| Pages stop updating after opening many tabs | Too many live connections. | Keep at most 4–5 dashboard tabs open. |

## 10. Future source: Logitech USB webcam (not tested)

The system treats cameras as interchangeable sources. A Logitech USB webcam can be used in two ways, without code
changes:

| Where it is plugged in | Source tab | Notes |
|---|---|---|
| Into the laptop | **Browser camera** | Exactly this guide; choose the Logitech camera in the Camera list. |
| Into the workstation | **Device camera** | Choose the device (`/dev/videoN`) on the Live page, or set `PIAD_CAMERA_DEVICE=/dev/videoN` before `up`. The camera must appear in `ls /dev/video*`. |

**Neither has been tested with a real Logitech camera** (no camera was available). The procedures and pass criteria
were defined in the development project and are not part of this release.

## 11. Short script for the camera clip

The video-recording guides of the development project are not part of this release.

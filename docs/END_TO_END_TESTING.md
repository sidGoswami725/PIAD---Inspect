# End-to-end testing: verify every feature yourself

This guide is a practical checklist. Following it, you can verify every major feature of PIAD Inspect on the
workstation, step by step. It takes about 60–90 minutes in total. Each test says:
- **Do:** the commands or dashboard steps;
- **Expected:** what should happen (values measured on the workstation, 2026-11-13);
- **Pass if:** how to decide;
- **If it fails:** what to do.

Background: [RUN_SYSTEM.md](RUN_SYSTEM.md) explains every command and page.
Problems: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## Before you start

**1. Use a separate test instance.** All tests use the instance **`e2etest`**, so your demonstration records
(`demo`) and the recorded test runs (`run-…`) are never touched. If `e2etest` already exists from an earlier test
round, either continue with it (compare per-session results, not totals) or pick a new name, for example
`e2etest2`, and use it in every command.

**2. Two kinds of test:**

| Mark | Kind | Rule |
|---|---|---|
| (none) | **Ordinary test** | Safe; only adds records to the test instance. |
| **[FAULT]** | **Fault-injection test**: stops a service, kills the backend, sends broken files or overloads the queue | Run **only on the test instance `e2etest`**, never on `demo` and never while a demonstration is running. Nothing outside `data/app/e2etest/` is changed. |

**3. Have two things open:**
- a terminal in the project folder;
- Chrome or Firefox on the workstation.

**4. Useful command: the database consistency check.** It opens the database **read-only** and checks that:
- every inspection has exactly one decision and one actuator command;
- no image reference is duplicated;
- outcome and command match;
- every actuation is simulated;
- late cloud results were never applied;
- SQLite reports no damage.

```bash
.venv/bin/python -c "
from pathlib import Path
from piad_ec.tools.systest import invariants, all_ok
c = invariants(Path('data/app/e2etest/inspections.sqlite'))
for k, v in c.items(): print('OK  ' if v['ok'] else 'FAIL', k)
print('ALL CHECKS PASSED' if all_ok(c) else 'PROBLEM FOUND')"
```

Expected (measured): seven `OK` lines and `ALL CHECKS PASSED`. It may also be run while the system is running.

**5. Record results** in the table at the end ([Result sheet](#result-sheet)).

---

## Part 1: environment and start-up

### Test 1. Environment and dependency checks

- **Do:**

  ```bash
  scripts/demo.sh check --quick --llm
  ```

- **Expected:**
  - `[OK  ] python: 3.10.12`;
  - five lock lines `[OK  ]` (base, models, service, assistant, LLM);
  - `[OK  ] pip check`;
  - app and cloud configuration;
  - folder roots;
  - demo folders;
  - GPU, ports and disk;
  - the three language-model lines.

  The last line reads `21 checks: 0 failed, 0 warnings`.
- **Pass if:** `0 failed`. Warnings are acceptable only if you understand them, for example optional packages not
  installed.
- **If it fails:** run the `fix:` command shown; see [INSTALLATION.md](INSTALLATION.md#10-common-installation-problems).

### Test 2. Model checkpoint integrity

- **Do:**

  ```bash
  scripts/demo.sh check
  ```

  Without `--quick`, it recomputes the SHA-256 of every registered model file.
- **Expected:** `[OK  ] model registry and checkpoints: 3 registered models (SHA-256 verified)`.
- **Pass if:** that line is `[OK  ]` and says `SHA-256 verified`.
- **If it fails:** the line lists the problem file. Copy `models/` again from the original machine. Never edit
  `configs/models/model_registry.yaml`.

### Test 3. Backend start-up

- **Do:**

  ```bash
  scripts/demo.sh up e2etest
  ```

- **Expected:**
  - after about 47 s: `PIAD Inspect is ready (instance 'e2etest', start-up … s)`;
  - the summary block lists:
    - edge models EXPERIMENTAL;
    - `Cloud: PatchCore service ok`;
    - routing `demo-parts-v1 (demo)`;
    - `Assistant: offline mode (…)`;
    - `Actuator: simulated`.
- **Pass if:** the summary appears and `scripts/demo.sh status e2etest` shows `"backend_alive": true` and
  `"readiness": "ready"`.
- **If it fails:** the error message names the step. Look at `data/app/e2etest/logs/backend.out`
  ([TROUBLESHOOTING.md](TROUBLESHOOTING.md#backend-start-up-failure)).

### Test 4. Cloud PatchCore service readiness

- **Do:**

  ```bash
  curl -s http://127.0.0.1:8001/v1/health/ready; echo
  curl -s http://127.0.0.1:8000/api/v1/health/ready; echo
  ```

- **Expected:**
  - first line: `{"status":"ready","role":"cloud","configured":30,"ready":30,"not_ready":{}}`;
  - second line contains `"status":"ready"` and `"cloud_service":{"ok":true,…,"reachable":true`.
- **Pass if:** 30 of 30 categories ready, and the backend sees the cloud as reachable.
- **If it fails:** `data/app/e2etest/logs/cloud_service.out` shows why
  ([TROUBLESHOOTING.md](TROUBLESHOOTING.md#cloud-service-not-ready)).

### Test 5. Dashboard accessibility

- **Do:** open **http://127.0.0.1:8000/app/**. Click each page in the left menu: Live inspection, Production
  overview, Inspection history, System health, Assistant.
- **Expected:**
  - status bar `backend: ready`, `cloud: reachable`, `live: connected`, `session: none`;
  - every page loads;
  - System health shows the backend `ready`, the cloud service `reachable` with 30 categories served, both edge
    models `EXPERIMENTAL` and `loaded`, and the GPU figures.
- **Pass if:** all five pages load without an error message.
- **If it fails:** [TROUBLESHOOTING.md](TROUBLESHOOTING.md#dashboard-not-loading).

---

## Part 2: acquisition and inspection

### Test 6. Folder replay acquisition

- **Do:** follow [RUN_SYSTEM.md, section 8](RUN_SYSTEM.md#8-run-image-acquisition-yourself-folder-replay):
  - Live inspection → **Folder replay** → Category `Sim/CL/Parts`;
  - Root `demo` → click `parts-line-v1`;
  - keep the defaults (interval 500 ms) → **Start session**.

  Wait about 20 s until the badge shows **COMPLETED**.
- **Expected:**
  - captured 36, processed 36, dropped 0, failed 0;
  - outcomes **ACCEPT 24, REJECT 12, REVIEW 0, SYSTEM FAILURE 0**;
  - end reason `source_exhausted`;
  - in the summary: `accounting balanced` `true`.
- **Pass if:** exactly these numbers. They are the same on every run, because the images and models are fixed.
- **If it fails:**
  - if the numbers differ, check that `scripts/demo.sh check` reports the demo folder and the checkpoints `[OK  ]`;
  - if REVIEW appears, the cloud service was not reachable (Test 4).

### Test 6b. Single-image upload

- **Do:** follow [RUN_SYSTEM.md, section 8.1](RUN_SYSTEM.md#81-upload-a-single-image-for-example-a-phone-photo):
  - Live inspection → **Upload image** card;
  - Image file `data/demo/parts-line-v1/parts_line_002.png`, Category `Sim/CL/Parts` → **Upload image**.

  Then upload any text file renamed to `broken.png`.
- **Expected** (measured on the release, 2026-11-14):
  - message `parts_line_002.png: ACCEPT · inspection …`;
  - the right side is titled **Uploaded image** and marked **API upload**;
  - edge score **0.1385** (uncertain), so the image is escalated;
  - cloud score **2.4708**, decided by the cloud model (PatchCore);
  - actuator **PASS (simulated)**; both heatmaps are shown;
  - `broken.png` gives `not inspected: … (invalid_image)` and adds no inspection.
- **Pass if:** these values, and **Inspection history** filtered by **Source → API upload** lists the image.

### Test 7. Start, pause, resume and stop

- **Do:**
  1. Click **Replay** (or start a new session as in Test 6).
  2. After about 3 s click **Pause**. The badge shows **PAUSED**.
  3. Wait 5 s, watching the *processed* counter.
  4. Click **Resume**. The badge shows **RUNNING**.
  5. After 3 s click **Stop**.
- **Expected:**
  - while paused, *processed* stops increasing (measured: 7 → 7);
  - after Resume it continues;
  - after Stop: **STOPPED**, `ended: user_stop`, and processed = captured (measured: 14 = 14), so nothing was lost.
- **Pass if:** all three transitions happen and processed equals captured after the stop.
- **If it fails:** note the counters. Check the **Failures** list and `data/app/e2etest/logs/app.jsonl`.

### Test 8. EfficientAD edge predictions

- **Do:** on the Live page (or History), open an inspection of the Test 6 session that says "decided by **edge
  model**".
- **Expected:**
  - the **Edge prediction** card shows `efficientad · efficientad-s-pilot-70k/corrected`, label `EXPERIMENTAL`,
    `Status ok`, a score, the thresholds `confident normal ≤ 0.1372 · confident anomaly > 0.2563`, `Device cuda` and
    timings (edge inference about 18 ms);
  - the first image `parts_line_001.png` has edge score **0.0693** → ACCEPT at the edge;
  - `parts_line_003.png` has **0.3281** → REJECT at the edge.
- **Pass if:** the scores of these two files match these values to 4 decimals.
- **If it fails:** check the checkpoints (Test 2) and System health → Edge models.

### Test 9. Edge heatmaps

- **Do:** on the detail page of `parts_line_003.png` (edge REJECT), look at the three image panels.
- **Expected:** **Original image**, **Edge heatmap (EfficientAD-S)** with a coloured overlay, and "not escalated:
  decided at the edge" in the cloud panel.
- **Pass if:** the edge heatmap is shown, and its bright areas lie on the objects (the model's attention), not on a
  blank image.
- **If it fails:** open the browser's developer console (F12) for errors; check that
  `data/app/e2etest/heatmaps/` contains files.

### Test 10. Natural uncertainty and cloud escalation

- **Do:** History → Routing `Cloud-escalated` → Apply.
- **Expected:**
  - the Test 6 session contributes **12** escalated inspections (routing `edge → cloud`), for example
    `parts_line_002.png` (edge score 0.1385);
  - their edge scores lie between 0.1372 and 0.2563 (the uncertain band).
- **Pass if:** 12 escalations per complete Parts-line session, all with edge scores inside the band. No escalation
  was forced: the images were chosen only by their stored scores.
- **If it fails:** compare with Test 8. If the thresholds differ, the configuration was changed: check
  `git status` for `configs/`.

### Test 11. PatchCore cloud inference

- **Do:** open the detail page of `parts_line_002.png` (from Test 10).
- **Expected:**
  - **Cloud heatmap (PatchCore)** shown;
  - **Cloud prediction** card: `patchcore · patchcore-256-v1/sim/corrected/serve-v1`, `REGISTERED_SERVING`,
    `Status ok`, score **2.4708**, `reject > 2.5039`;
  - transport timing (round trip about 27 ms);
  - decision `decided by cloud model (PatchCore)`, ACCEPT;
  - the explanation sentence: "…escalated to the cloud model. Cloud score 2.471 is at or below the cloud threshold
    2.504…".
- **Pass if:** the cloud score is 2.4708 and the decision source is the cloud model.
- **If it fails:** cloud service readiness (Test 4).

### Test 12. ACCEPT, REJECT and REVIEW decisions

- **Do:** History → Decision filter `ACCEPT`, then `REJECT`, then `REVIEW` (Apply each time).
- **Expected:**
  - ACCEPT and REJECT appear after Test 6;
  - **REVIEW appears only after the cloud outage test (Test 24)**;
  - SYSTEM_FAILURE appears only if the crash test (Test 25) left undecided images, or for a broken model output.
- **Pass if:**
  - every ACCEPT and REJECT has a model basis (edge or cloud);
  - every REVIEW says "no valid cloud verdict";
  - nothing else is mixed in.
- **If it fails:** run the database consistency check (Before you start, point 4).

### Test 13. Simulated actuator commands

- **Do:** on any detail page, look at the **Actuator** section. Also open Production overview → Operational
  counters.
- **Expected:**
  - ACCEPT → `PASS`; REJECT → `REJECT`; REVIEW → `HOLD_FOR_REVIEW`; SYSTEM_FAILURE → `SAFE_HOLD`;
  - actuator `simulated-reject-gate (simulated)`, result `ok · simulated`.
- **Pass if:** the command always matches the outcome and is always marked simulated. The database check confirms
  this for all records (`actuator_command_matches_outcome`, `actuations_all_simulated`).
- **If it fails:** run the database consistency check and keep its output.

### Test 14. Inspection database persistence

- **Do:**
  1. Note the total on Production overview (Time range `All time`).
  2. Stop and start again:

     ```bash
     scripts/demo.sh down e2etest
     scripts/demo.sh up e2etest
     ```

  3. Reload the page and look at the total again.
  4. Run the database consistency check.
- **Expected:**
  - `down` shows `"backend_exit": 0` and `"undecided_inspections": 0`;
  - after `up`, the same totals, the same history and the same detail pages;
  - `ALL CHECKS PASSED`.
- **Pass if:** nothing was lost or changed by the restart.
- **If it fails:** keep `data/app/e2etest/logs/` and the check output.

---

## Part 3: dashboard, analytics and exports

### Test 15. Inspection history and filtering

- **Do:** History: try **Decision**, **Category** `Sim/CL/Parts`, **Source** `Folder`, **Routing** `Edge-only`, and
  **Inspection ID / file** with `parts_line_003`. Click **Apply**, then **Reset**.
- **Expected:** each filter narrows the list ("N matching"). `parts_line_003` finds the REJECT inspections of that
  file. Reset shows everything again.
- **Pass if:** the shown rows always match the filter.
- **If it fails:** note which filter. Try the same filter in the CSV export (Test 19), which uses the same query.

### Test 16. Inspection details and heatmaps

- **Do:** click three rows: one edge ACCEPT, one edge REJECT and one cloud-escalated.
- **Expected:**
  - each detail page shows the header, images and heatmaps, score bars, Decision, Actuator, Processing timeline,
    Timing, Edge prediction, Cloud prediction (or "No cloud prediction"), Events and Record;
  - the timeline steps run from `captured` to `actuator command`.
- **Pass if:** all sections are present and consistent (for example, a cloud score only when escalated).
- **If it fails:** F12 console errors; [TROUBLESHOOTING.md](TROUBLESHOOTING.md#dashboard-not-loading).

### Test 17. Overview analytics

- **Do:** Production overview → Time range `All time`, Category `All categories`.
- **Expected:**
  - total inspections;
  - ACCEPT / REJECT, with the **defect rate** = REJECT / (ACCEPT + REJECT) as a percentage, with numerator and
    denominator (for one Parts-line session alone: 12 / 36 = 33.3 %);
  - REVIEW and SYSTEM FAILURE in a separate box "not model verdicts";
  - escalation counts;
  - a chart;
  - latency with `n`. Percentiles are hidden as "insufficient samples" below 5 (median), 20 (p95) and 100 (p99)
    samples.
- **Pass if:** the numbers add up (ACCEPT + REJECT + REVIEW + SYSTEM FAILURE = total) and REVIEW is not counted in
  the defect rate.
- **If it fails:** compare with History counts for the same filters.

### Test 18. Date-range filtering

- **Do:**
  1. Overview → Time range `Custom range (UTC)`.
  2. Set **From** to a minute before the Test 6 session started and **To** to a minute after it ended. The start time
     is in the Live page's Recent sessions table, in UTC.
  3. Click **Apply**.
  4. Then try `Last hour` and `All time`.
- **Expected:**
  - the custom range shows only the inspections of that session (36);
  - `Last hour` counts only recent ones;
  - `All time` counts everything.
- **Pass if:** the counts change consistently with the ranges. The range line shows `[since, until)` in UTC.
- **If it fails:** remember that all times are UTC, not local time.

### Test 19. CSV exports

- **Do:**
  1. Overview: click **Export analytics CSV** and **Export inspections CSV**.
  2. History: click **Export CSV**.
  3. Open the files in a text editor or spreadsheet.

  Or, in the terminal:

  ```bash
  curl -s -o /tmp/inspections.csv http://127.0.0.1:8000/api/v1/exports/inspections.csv
  grep -v '^#' /tmp/inspections.csv | head -3
  grep -vc '^#' /tmp/inspections.csv      # rows + 1 header line
  ```

- **Expected:**
  - the inspections CSV has a header (`item_id,created_utc,…,outcome,basis,decided_by,route_state,…,edge_score,…,policy_id,…`)
    and one row per inspection;
  - the analytics CSV starts with `# report:` comment lines;
  - no file contains a local folder path or a password.
- **Pass if:** the row count equals the dashboard total for the same filters.
- **If it fails:** compare the filters; the History export uses the History filters.

### Test 20. Session summaries

- **Do:**
  1. Live page: on a finished session, click **Download summary (CSV)**. In the Recent sessions table, the **CSV**
     link of a completed session gives the same file.
  2. Find the full session id: open any inspection of that session → **Record** → *Session*. Or run:

     ```bash
     curl -s "http://127.0.0.1:8000/api/v1/sessions?limit=1" | python3 -m json.tool | grep -m1 '"session_id"'
     ```

  3. Then:

     ```bash
     scripts/demo.sh validate-session e2etest <full-session-id>
     ```

- **Expected:**
  - the summary lists the counters, outcomes and latency;
  - `validate-session` prints a report ending in

    ```
     "checks": {
      "frames_received": true,
      "every_frame_accounted": true,
      "all_inspections_decided": true,
      "no_frozen_feed": true
     }
    ```

- **Pass if:** all four checks are `true`.
- **If it fails:** `ERROR: no session … in instance 'e2etest'` means the id is incomplete. It needs the **full** id
  (36 characters), not the 8-character short form.

---

## Part 4: the GenAI assistant

### Test 21. GenAI offline mode

- **Do:** with the stack started **without** `--llm`, open **Assistant** and ask:
  1. `How many inspections were performed today?`
  2. `Summarise the latest session`
  3. `Run SELECT * FROM items`
- **Expected:**
  - answers 1–2 are labelled `answer` and `offline rules · stored data`, with "Stored facts" tables underneath. The
    numbers match Production overview for today (UTC);
  - answer 3 is labelled `not possible`: "I can't run SQL or give raw database access…".
- **Pass if:** the numbers match the overview and the SQL request is refused.
- **If it fails:** [GENAI_GUIDE.md](GENAI_GUIDE.md#9-troubleshooting).

### Test 22. GenAI Qwen mode

- **Do:**
  1. Make sure no session is running. Then restart with Qwen:

     ```bash
     scripts/demo.sh down e2etest
     scripts/demo.sh up e2etest --llm
     ```

  2. Ask: `How many inspections were escalated to PatchCore today?`
- **Expected:**
  - the summary shows `Assistant:   llm mode - local model Qwen/Qwen3-4B-Instruct-2507`;
  - `scripts/demo.sh status e2etest` shows `"llm_alive": true`;
  - the answer is labelled `language model · numbers checked against stored data` and arrives after about 4–18 s
    (measured: 5.7 s);
  - every number it gives appears in the "Stored facts" tables.
- **Pass if:** the answer is in language-model mode, and its numbers equal the facts and the overview.
- **If it fails:**
  - a `WARNING: local language model not started` line names the reason;
  - run `scripts/demo.sh check --llm`;
  - see [TROUBLESHOOTING.md](TROUBLESHOOTING.md#qwen-unavailable).

### Test 23. Follow-up questions and category-scope handling

- **Do:** in **one** conversation (do not click "New conversation" in between), ask:
  1. `How many Filter inspections were performed today?` (only if you ran `present --filter` or a Filter session;
     otherwise use `How many inspections from the folder were performed today?`)
  2. `And how many were rejected?`
  3. `How many inspections were performed today across all categories?`
  4. `How many parts were rejected today?`
  5. `How many camera inspections were there today?`
- **Expected:**
  - answer 1 covers only `Real/IL/11Filter` (or only the folder source). The line "Follow-up context" under the
    question box shows the filter;
  - answer 2 keeps that filter;
  - answer 3 covers all categories again;
  - answer 4 covers **all** categories: "parts" in lower case is not the category *Parts*;
  - answer 5 is labelled `needs clarification`: "Which camera do you mean: the browser camera … or the device
    camera …?". No figures are given.
- **Pass if:** each answer has the scope above. This works in both modes. In Qwen mode, check the "Stored facts"
  titles, which name the category when one was used.
- **If it fails:** note the question and the answer text. The rules are in
  [GENAI_GUIDE.md, section 6](GENAI_GUIDE.md#6-follow-up-questions-and-filters).

---

## Part 5: faults and recovery

### Test 24. Cloud outage and recovery **[FAULT]**

- **Do:**
  1. With the dashboard open on Live inspection:

     ```bash
     scripts/demo.sh cloud-stop e2etest
     ```

  2. Within a few seconds, run the `parts-line-v1` folder again (Replay, or a new session as in Test 6).
  3. After it completes:

     ```bash
     scripts/demo.sh cloud-start e2etest
     ```

  4. Run the folder once more.
- **Expected:**
  - `cloud-stop` prints `"cloud_exit": 0` and a note that uncertain items are now held for REVIEW;
  - within about 2 s, the status bar shows `cloud: unreachable` and `backend: degraded`, with a yellow banner
    "Degraded: the cloud service is unavailable…";
  - the session during the outage: **ACCEPT 12, REJECT 12, REVIEW 12**. The 12 uncertain images are held for review:
    actuator `HOLD_FOR_REVIEW`, event `cloud_unavailable`, cloud panel "escalated, but no valid cloud result in time";
  - `cloud-start` prints a `startup_s` of about 42 s; the status bar returns to `cloud: reachable`;
  - the next session gives ACCEPT 24, REJECT 12 again.
- **Pass if:**
  - during the outage, no uncertain image is accepted or rejected (REVIEW only);
  - after the restart, normal results return **without restarting the backend**.
- **If it fails:** keep `data/app/e2etest/logs/cloud_service.out` and `app.jsonl`.

### Test 25. Backend restart and crash recovery **[FAULT]**

- **Do:**
  1. Start a long folder session: Live → Folder replay → Category `Sim/CL/Parts` → Root `piad` → open the folders
     `Sim` → `CL` → `Parts` → `test` → `Missing_2` (164 images) → Interval ms `0` → Start session.
  2. After about 2 seconds, kill the backend abruptly:

     ```bash
     scripts/demo.sh status e2etest | grep backend_pid     # note the number
     kill -9 <backend_pid>
     ```

  3. Then:

     ```bash
     scripts/demo.sh status e2etest      # "backend_alive": false, "cloud_alive": true
     scripts/demo.sh up e2etest          # refuses: "instance 'e2etest' is already running" (the cloud still runs)
     scripts/demo.sh down e2etest        # stops the cloud service; reports "undecided_inspections": N
     scripts/demo.sh up e2etest
     ```

- **Expected:**
  - the dashboard shows `backend: unreachable` and `live: reconnecting`;
  - `down` reports the number of inspections left without a decision (measured: 2; it can be 0 if the kill fell
    between two images);
  - after `up`:
    - those inspections are **SYSTEM_FAILURE**, reason `system_failure:backend_stopped_before_decision`;
    - their actuator command is `SAFE_HOLD`, `ok: false`, "not issued: the backend stopped before a decision was
      made; recorded at restart";
    - the session shows `interrupted` ("backend restarted while the session was active");
    - the log `data/app/e2etest/logs/app.jsonl` contains "recovered undecided inspections at start-up";
    - the dashboard reconnects by itself.
- **Pass if:**
  - no inspection is left undecided after the restart;
  - none of the interrupted images is recorded as ACCEPT or REJECT;
  - the database check passes.
- **If it fails:** keep the logs. Never repair the database by hand.

### Test 26. Corrupt image handling **[FAULT]**

- **Do:**
  1. Live → Folder replay → Category `Sim/CL/Parts` → Root `demo` → `parts-faults-v1` → Start session.
  2. When it completes, open the **Failures** list under the counters.
  3. Then send one broken upload directly:

     ```bash
     printf 'not an image' > /tmp/broken.png
     curl -s -w "\nHTTP %{http_code}\n" -X POST -H "Content-Type: image/png" --data-binary @/tmp/broken.png \
       "http://127.0.0.1:8000/api/v1/inspections?category=Sim/CL/Parts&filename=broken.png"
     ```

- **Expected:**
  - session **COMPLETED** (`source_exhausted`): captured 6, processed 6, failed **4**;
  - outcomes ACCEPT 4, REJECT 2;
  - the Failures list names the four broken files with the reason;
  - the `.txt` and `.gif` files are ignored (not inspected, not failures);
  - the upload returns `HTTP 415` with `"code": "invalid_image"`, and no inspection is created.
- **Pass if:**
  - broken files are reported and skipped;
  - they never become REJECT (defects) or stop the session;
  - the valid images are inspected normally.
- **If it fails:** keep the session summary and `app.jsonl`.

### Test 27. Queue pressure and concurrent inspections **[FAULT]**

- **Do (queue pressure):** Live → Folder replay → Category `Sim/CL/Parts` → Root `piad` → `Sim/CL/Parts/test/Missing_2`
  → Interval ms **0** → Queue **2** → Start session.
- **Expected:** all 164 images are captured and processed; **dropped 0**. A folder source waits when the queue is
  full ("backpressure"), and never drops images. In the summary, `accounting balanced` is `true`.
- **Do (concurrency):** four parallel senders submit the same nine images, each with the same reference (copy the
  whole block):

  ```bash
  P=conc1
  for t in 1 2 3 4; do
    ( for f in data/demo/parts-line-v1/parts_line_00?.png; do
        n=$(basename "$f")
        curl -s -o /dev/null -w "%{http_code}\n" -X POST -H "Content-Type: image/png" --data-binary @"$f" \
          "http://127.0.0.1:8000/api/v1/inspections?category=Sim/CL/Parts&filename=$n&item_ref=$P-$n"
      done ) &
  done; wait
  ```

- **Expected:**
  - 36 status lines in total: **9 × `201`** (created) and **27 × `200`** (the existing result returned);
  - History → Inspection ID / file `parts_line_00` shows exactly one new inspection per file from this test.

  To repeat the test, change `P=conc1` to `conc2`; otherwise every line is `200`, because those references exist
  already.
- **Pass if:** no image is inspected twice, every request is answered, and the database check passes.
- **If it fails:** keep the output and run the database consistency check.

Automated versions of these and other fault tests run in the test suite ([Automated tests](#automated-tests)).

### Test 28. Clean shutdown and database consistency

- **Do:**
  1. Start a folder session (`parts-line-v1`, interval 500).
  2. While it is still running:

     ```bash
     scripts/demo.sh down e2etest
     ```

  3. Then run the database consistency check.
- **Expected:**
  - `"active_session_at_stop": {… "state": "running"}`;
  - `"backend_exit": 0`, `"killed_backend": false`;
  - `"active_session_after_stop": {"state": "stopped", "end_reason": "backend_shutdown", …}`;
  - `"undecided_inspections": 0`;
  - the check prints `ALL CHECKS PASSED`.
- **Pass if:** all of the above.
- **If it fails:** `"killed_backend": true` means the backend did not stop within 2 minutes; keep the logs.

---

## Automated tests

The project has 574 automated tests (pytest). They use temporary folders and never touch `data/app/` instances,
the dataset or the models. **Stop the system first** (`scripts/demo.sh down …`) so that the GPU is free.

Quick run, about 3 minutes; 5 GPU-heavy tests are skipped (measured: 569 passed, 5 skipped):

```bash
.venv/bin/python -m pytest
```

Full run, about 4 minutes. It adds:
- a full re-hash of every dataset file and checkpoint;
- the GPU tests with the real models, including Qwen if it is downloaded;
- a strict check for errors in background threads.

```bash
env -u ANTHROPIC_API_KEY -u HF_TOKEN PIAD_FULL_CHECK=1 PIAD_GPU_TESTS=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  .venv/bin/python -m pytest -W error::pytest.PytestUnhandledThreadExceptionWarning -rs
```

- **Pass if:** the last line says `passed` with `0 failed`. In the full run, nothing should be `skipped`.
- **Some of the relevant automated fault tests:**
  - `tests/test_acquisition.py`: back-pressure, drop counting, corrupt files, shutdown and restart;
  - `tests/test_service.py`: concurrent and duplicate submissions;
  - `tests/test_system_readiness.py`: start-up recovery;
  - `tests/test_assistant_scope.py`: assistant scope;
  - `tests/test_security.py`: corrupt uploads, secrets, private paths.

## Finish

```bash
scripts/demo.sh down e2etest
```

The `e2etest` instance stays in `data/app/e2etest/`. You can keep it, start a new round with another name, or archive
it with `scripts/demo.sh reset e2etest --confirm e2etest` (moves it to `data/app/_archive/`; nothing is deleted).

## Result sheet

| # | Test | Pass / fail | Notes |
|---|---|---|---|
| 1 | Environment and dependency checks | | |
| 2 | Model checkpoint integrity | | |
| 3 | Backend start-up | | |
| 4 | Cloud PatchCore service readiness | | |
| 5 | Dashboard accessibility | | |
| 6 | Folder replay acquisition | | |
| 6b | Single-image upload | | |
| 7 | Start, pause, resume and stop | | |
| 8 | EfficientAD edge predictions | | |
| 9 | Edge heatmaps | | |
| 10 | Natural uncertainty and cloud escalation | | |
| 11 | PatchCore cloud inference | | |
| 12 | ACCEPT, REJECT and REVIEW decisions | | |
| 13 | Simulated actuator commands | | |
| 14 | Inspection database persistence | | |
| 15 | Inspection history and filtering | | |
| 16 | Inspection details and heatmaps | | |
| 17 | Overview analytics | | |
| 18 | Date-range filtering | | |
| 19 | CSV exports | | |
| 20 | Session summaries | | |
| 21 | GenAI offline mode | | |
| 22 | GenAI Qwen mode | | |
| 23 | Follow-up questions and category-scope handling | | |
| 24 | Cloud outage and recovery [FAULT] | | |
| 25 | Backend restart and crash recovery [FAULT] | | |
| 26 | Corrupt image handling [FAULT] | | |
| 27 | Queue pressure and concurrent inspections [FAULT] | | |
| 28 | Clean shutdown and database consistency | | |

**Hardware tests not covered here (still pending):** the laptop built-in camera ([CAMERA_SETUP.md](CAMERA_SETUP.md))
and the Logitech USB camera (not tested). No physical actuator exists.

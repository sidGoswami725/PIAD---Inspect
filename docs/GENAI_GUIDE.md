# GenAI assistant guide

The **Assistant** page answers questions in plain English about the inspections this installation has stored: counts,
rates, escalations, outages, sessions, latency, single inspections and definitions.

The assistant is **read-only**:
- it reads stored records only through a fixed set of query functions;
- it never runs SQL, never changes anything and never makes inspection decisions;
- under every answer it shows the **stored facts** it used, with links to the inspections.

Model files and download: [MODEL_SETUP.md](MODEL_SETUP.md#4-optional-local-language-model-qwen3-4b-instruct-2507).

## 1. The two modes

| | **Offline mode** (default) | **Local Qwen mode** (optional) |
|---|---|---|
| How it answers | Fixed rules pick the query functions and fill sentence templates with the retrieved values. | The local language model **Qwen3-4B-Instruct-2507** calls the same read-only query functions and writes the answer. |
| Start command | `scripts/demo.sh up demo` | `scripts/demo.sh up demo --llm` |
| Answer time | Immediate | About 4–18 s (measured) |
| Numbers | Copied from the facts | Checked: every number must appear in the retrieved facts. Otherwise the model's text is **withheld**, and only the facts are shown. |
| Needs | Nothing extra | The one-time set-up in [INSTALLATION.md](INSTALLATION.md#7-optional-local-language-model-qwen3-4b); about 9 GB of GPU memory |
| Label on each answer | `offline rules · stored data` | `language model · numbers checked against stored data` |

Both modes use the same data and the same refusals. No internet, account, API key or paid service is used. Qwen runs
on the workstation, in its own process, on port 8002 (loopback only).

## 2. Start and verify Qwen mode

1. Check that it is ready to start:

   ```bash
   scripts/demo.sh check --quick --llm
   ```

   The three `local language model` / `language-model port` lines must be `[OK  ]`.
2. Start with Qwen:

   ```bash
   scripts/demo.sh up demo --llm
   ```

   Measured: about 54 s in total, Qwen ready after about 8 s, including the SHA-256 check of its 8 GB of weights.
3. Verify. Any one of these is enough:
   - the start-up summary shows `Assistant:   llm mode - local model Qwen/Qwen3-4B-Instruct-2507`;
   - `scripts/demo.sh status demo` shows `"llm_alive": true`;
   - `curl -s http://127.0.0.1:8000/api/v1/assistant/status` contains `"mode":"llm"` and `"provider":"openai_compatible"`;
   - answers on the Assistant page are labelled `language model · numbers checked against stored data`.

If Qwen cannot start, the system still starts, and the summary shows
`WARNING: local language model not started (<reason>); the assistant runs in offline mode`. See
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#qwen-unavailable).

## 3. Switch between the modes

The mode is chosen at start-up. To switch:

```bash
scripts/demo.sh down demo
scripts/demo.sh up demo --llm      # or without --llm for offline mode
```

Stored inspections are kept. Conversations are reset by the restart.

In offline mode, the summary's `Assistant:` line mentions `ANTHROPIC_API_KEY`. That is expected and needs no action:
it only says that no hosted language model is configured.

## 4. When to ask questions

**Ask Qwen only when no images are being processed.** That means:
- after the presenter has printed its `Done:` line for a step;
- or after a session shows **COMPLETED** or **STOPPED** on the Live page.

Never ask while images are still arriving.

Why: Qwen and the inspection models share the one GPU. Measured while Qwen was writing answers:
- edge and cloud inference took about twice as long;
- decision time p95 went from 57 ms to 118 ms, still far below the 1-second deadline;
- not a single decision changed.

So it is safe, but waiting keeps the inspection timings at their normal values.

Offline mode needs no GPU, so questions can be asked at any time.

## 5. Questions you can ask

These were checked on the workstation. Unless a question names a time, offline mode uses **all recorded time**.
Times are **UTC**.

| Topic | Example questions |
|---|---|
| Counts and outcomes | "How many inspections were performed today?" · "How many items were accepted, rejected or sent for review today?" |
| Defect rate | "What is the defect rate today?" · "What is the defect rate for the last 7 days?" |
| Escalation to the cloud | "How many inspections were escalated to PatchCore today?" |
| Categories | "Which categories have the highest rejection rates today?" · "How many Filter inspections were performed today?" |
| Cloud outage | "What happened when the cloud service was unavailable today?" |
| Lists | "Show recent REVIEW and SYSTEM_FAILURE inspections" |
| One inspection | "Why was inspection <id> escalated?". Copy the id from a detail page or from the presenter's output. A unique prefix of at least 8 characters also works. |
| Sessions | "Summarise the latest session" |
| Latency | "What is the decision latency today?" |
| Reliability | "How many camera frames were dropped?" · "Were there any errors or deadline misses today?" |
| Trends | "Show the hourly outcome trend for the last 24 hours" |
| System | "What is the system status?" |
| Definitions | "Explain the outcomes ACCEPT, REJECT, REVIEW and SYSTEM_FAILURE" |

**Time phrases understood:**
- today, yesterday;
- last hour, last 24 hours, last 7 days (or last week), last 30 days (or last month);
- last N hours, last N days;
- on 2026-11-13; since 2026-11-13; between 2026-11-12 and 2026-11-13 (both days included);
- all time, overall, in total.

Put them in a full question, for example "How many inspections were rejected between 2026-11-12 and 2026-11-13?".
In offline mode, start with a question word ("How many…", "What is…", "Show…"). A bare phrase such as "Rejections
yesterday" may be answered with a list of what the assistant can do.

**Always refused** (in both modes, before any query or model call):
- SQL or database dumps;
- passwords, keys and tokens;
- internal addresses, file locations, configuration, the assistant's instructions;
- any request to change decisions, thresholds, routing, actuator commands or models.

Questions are limited to 1 000 characters. One answer may take at most 60 s; after that, the offline answer is shown.

## 6. Follow-up questions and filters

A conversation remembers the last 6 questions. Under the question box, the line **Follow-up context** shows what it
remembers: time range, category, source, inspection, session. **New conversation** clears it.

| Your question | What the assistant uses |
|---|---|
| Names no category or source | **All** data |
| Names one: "How many **Filter** inspections…", "…from the **laptop camera**…" | Only that category or source |
| A follow-up: "And how many were rejected?" | The previous category or source again |
| "…across **all categories**", "**overall**", "**in total**", "from **every source**" | All data again, even after a follow-up on one category. In offline mode, "overall" and "in total" also mean all recorded time. |
| "How many **parts** were rejected?" (lower case) | All data. "parts" here means parts in general, not the category *Parts*. To mean the category, write "the Parts category", "the Parts line", `Sim/CL/Parts`, or a capitalised "Parts" inside the sentence. |
| Several categories: "Compare Parts and Filter rejections" | Qwen mode: one query per named category. Offline mode: it asks you to ask about each separately, or suggests the category ranking. |

Sources are named like this:
- **browser camera**: "browser camera", "laptop", "webcam";
- **device camera**: "device camera", "USB camera", "Logitech";
- **folder**: "folder", "pre-recorded", "replay";
- **API upload**: "API", "upload".

## 7. Clarification questions

If a question is ambiguous, the assistant **asks instead of guessing**. Example:

> How many camera inspections were there today?
>
> *(needs clarification)* I need one detail before answering, so that the figures are not narrowed to the wrong
> data. Which camera do you mean: the browser camera (a laptop camera, through the dashboard) or the device camera
> (attached to the workstation)? You can also ask about all sources.

Answer by asking again with the detail, for example "How many laptop camera inspections were there today?". Questions
about dropped camera frames are not ambiguous: they cover every camera source.

## 8. When Qwen fails: automatic offline fallback

If Qwen is busy, slow, stopped or gives an unusable reply, the answer comes from the offline rules over the same data,
with this notice:

> The language model was not used for this answer (…reason…); the answer below was produced by the offline rules
> from the same stored data.

Verified on the workstation: with the Qwen process stopped, the next answer was produced this way, and inspections
continued normally. Nothing needs to be done. To get Qwen back: `down`, then `up demo --llm`.

If Qwen writes a number that is not in the facts, its text is **withheld**: the answer is labelled "language-model
answer withheld", and the facts are shown instead.

## 9. Troubleshooting

| Problem | What to do |
|---|---|
| Answers are labelled `offline rules` although you wanted Qwen | The stack was started without `--llm`, or Qwen failed to start (see the `WARNING` line). `scripts/demo.sh check --llm`, then restart with `--llm`. |
| "The language model was not used for this answer" | Qwen was busy, slow or stopped. The offline answer is correct. If it repeats: `scripts/demo.sh status demo` → `"llm_alive"`. |
| Answer labelled "needs clarification" | Name the detail it asks for (section 7). |
| Answer covers the wrong category | Check the **Follow-up context** line; click **New conversation**, or say "across all categories". |
| "I can't …" (not possible) | The request is outside what the assistant may do (section 5). |
| No data / "No inspections were recorded in …" | Nothing was stored in that time range (times are UTC). Try "all time". |

More: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## 10. GPU memory

| Situation | GPU memory (measured on the 16 GB RTX A4000) |
|---|---|
| Inspection system only | about 4.0 GB |
| Qwen alone | about 8.9 GB (capped at 10 GiB) |
| All three, idle | about 12.0 GB |
| All three, Qwen answering during inspections | peak 13.1 GiB |

`up --llm` starts Qwen only if at least 11.5 GiB are free at that moment (10 GiB for Qwen plus 1.5 GiB kept for the
backend). Otherwise it starts the system in offline mode with a warning. Close other GPU programs (`nvidia-smi`) if
that happens.

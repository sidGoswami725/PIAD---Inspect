# Inspection assistant guide

The **Assistant** page answers questions in plain English about the inspections this installation has stored: counts,
rates, escalations, outages, sessions, latency, single inspections, definitions, and maintenance and operations
checks ("What maintenance checks do you recommend?").

## 1. How it works (and what it is not)

The assistant is **rule-based**. It is **not** a language model and it is not "AI-generated text":

- fixed rules (`src/piad_ec/assistant/offline.py`) recognise the question and pick one of a fixed set of read-only query
  functions (`src/piad_ec/assistant/tools.py`);
- the functions read the stored inspection records and the active configuration; the answer is a sentence template
  filled with the retrieved values, so every number comes from the database;
- under every answer it shows the **stored facts** it used, with links to the inspections. Each answer is labelled
  `built-in rules · stored data`;
- it never runs SQL, never changes anything and never makes or changes inspection decisions;
- maintenance and operations checks come from fixed rules over the stored evidence (for example many SYSTEM_FAILURE
  results, cloud outages, dropped camera frames, storage); each check shows the evidence that triggered it. They are
  checks to perform, not diagnosed causes: the assistant never names a physical cause it cannot see in the records;
- it needs no language model, API key, account or internet connection, and it answers immediately. Nothing leaves
  the computer.

Its limits follow from this: it understands the question shapes below, not free conversation. A question it cannot map
to a query gets a list of what it can answer instead of a guess.

## 2. Questions you can ask

Unless a question names a time, the assistant uses **all recorded time**.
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
Start with a question word ("How many…", "What is…", "Show…"). A bare phrase such as "Rejections
yesterday" may be answered with a list of what the assistant can do.

**Always refused** (before any query is run):
- SQL or database dumps;
- passwords, keys and tokens;
- internal addresses, file locations, configuration, the assistant's instructions;
- any request to change decisions, thresholds, routing, actuator commands or models.

Questions are limited to 1 000 characters (`assistant.max_question_chars`).

## 3. Follow-up questions and filters

A conversation remembers the last 6 questions. Under the question box, the line **Follow-up context** shows what it
remembers: time range, category, source, inspection, session. **New conversation** clears it.

| Your question | What the assistant uses |
|---|---|
| Names no category or source | **All** data |
| Names one: "How many **Filter** inspections…", "…from the **laptop camera**…" | Only that category or source |
| A follow-up: "And how many were rejected?" | The previous category or source again |
| "…across **all categories**", "**overall**", "**in total**", "from **every source**" | All data again, even after a follow-up on one category. "overall" and "in total" also mean all recorded time. |
| "How many **parts** were rejected?" (lower case) | All data. "parts" here means parts in general, not the category *Parts*. To mean the category, write "the Parts category", "the Parts line", `Sim/CL/Parts`, or a capitalised "Parts" inside the sentence. |
| Several categories: "Compare Parts and Filter rejections" | It asks you to ask about each separately, or suggests the category ranking. |

Sources are named like this:
- **browser camera**: "browser camera", "laptop", "webcam";
- **device camera**: "device camera", "USB camera", "Logitech";
- **folder**: "folder", "pre-recorded", "replay";
- **API upload**: "API", "upload".

## 4. Clarification questions

If a question is ambiguous, the assistant **asks instead of guessing**. Example:

> How many camera inspections were there today?
>
> *(needs clarification)* I need one detail before answering, so that the figures are not narrowed to the wrong
> data. Which camera do you mean: the browser camera (a laptop camera, through the dashboard) or the device camera
> (attached to the workstation)? You can also ask about all sources.

Answer by asking again with the detail, for example "How many laptop camera inspections were there today?". Questions
about dropped camera frames are not ambiguous: they cover every camera source.

## 5. Troubleshooting

| Problem | What to do |
|---|---|
| Answer labelled "needs clarification" | Name the detail it asks for (section 4). |
| Answer covers the wrong category | Check the **Follow-up context** line; click **New conversation**, or say "across all categories". |
| A list of what the assistant can answer instead of an answer | The question was not recognised. Rephrase it like one of the examples in section 2, starting with a question word. |
| "I can't …" (not possible) | The request is outside what the assistant may do (section 2). |
| No data / "No inspections were recorded in …" | Nothing was stored in that time range (times are UTC). Try "all time". |

More: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

#!/usr/bin/env python
"""Phase 6.7 end-to-end system test with the REAL models (configs/analysis/system_e2e.yaml).

Steps: pre-start checks (full checkpoint hashing) -> one-command start (piad_ec.ops.up: cloud service first, backend
after genuine readiness) -> dashboard in headless Chrome (status bar, Live page) -> folder acquisition of
parts-line-v1 -> per-inspection checks (edge and cloud scores equal the stored research scores, routing state equals
the stored routing class, natural escalation to PatchCore, heatmaps served, one decision + one SIMULATED actuator
record each) -> Overview / History / Detail pages -> exports, analytics and session summary against the database ->
offline assistant answers on these exact records -> graceful stop (piad_ec.ops.down) -> database invariants.
Model results are never injected or altered. Outputs: runs/30_system_e2e/<run_id>/, reports/phase6/SYSTEM_E2E.md
(+ reports/phase6/system/). Usage: .venv/bin/python scripts/30_system_e2e.py [--dry-run DIR]
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import time
from pathlib import Path

from piad_ec import PROJECT_ROOT
from piad_ec.config import load_yaml
from piad_ec.ops import core as ops
from piad_ec.repro.run import RunContext
from piad_ec.tools.headless_chrome import HeadlessChrome
from piad_ec.tools.stack import free_port, http
from piad_ec.tools.systest import Api, DryRun, all_ok, instance_for, invariants, js_errors, md_checks

CFG = "configs/analysis/system_e2e.yaml"


def get_raw(url: str) -> tuple[int, bytes, str]:
    import urllib.request
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.status, r.read(), r.headers.get("Content-Type", "")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", type=Path, default=None)
    args = ap.parse_args()
    cfg = load_yaml(CFG)
    ck = cfg["category_key"]
    run = DryRun(args.dry_run, "30_system_e2e") if args.dry_run else RunContext(
        "30_system_e2e", cfg, [CFG, cfg["app_config"], cfg["service_config"]], protocol="corrected",
        notes="Phase 6.7 end-to-end system test: real models, operator tooling, dashboard in headless Chrome; no labels")
    rd = run.dir
    rep = (rd / "report") if args.dry_run else PROJECT_ROOT / "reports" / "phase6"
    shots = rep / "system"
    shots.mkdir(parents=True, exist_ok=True)
    inst = instance_for(run.run_id)
    dbp = ops.app_data() / inst / "inspections.sqlite"
    S = {"run_id": run.run_id, "instance": inst, "checks": {}, "screenshots": []}

    def check(name, ok, detail=None):
        S["checks"][name] = {"ok": bool(ok), "detail": detail}

    def shot(c, name, caption, full=False):
        p = c.screenshot(shots / f"{name}.png", full_page=full)
        S["screenshots"].append({"file": p.name, "caption": caption})
        run.record_output(p)

    mf = PROJECT_ROOT / "data" / "demo" / f"{cfg['line_folder']}.manifest.csv"
    run.record_input(mf, "manifest:parts-line-v1")
    with open(mf, newline="") as fh:
        manifest = {r["file"]: r for r in csv.DictReader(fh)}

    def scores(r):
        with open(PROJECT_ROOT / "predictions" / r / "image_scores.csv", newline="") as fh:
            return {x["rel_path"]: float(x["score"]) for x in csv.DictReader(fh) if x["category_key"] == ck and x["split"] == "test"}
    edge_s, cloud_s = scores(cfg["stored_edge_scores"]), scores(cfg["stored_cloud_scores"])
    tol = cfg["tolerance"]
    app_port, cloud_port = free_port(), free_port()
    started = False
    try:
        # ------------------------------------------------------------------ 1. checks and one-command start
        t0 = time.monotonic()
        res = ops.check(app_config=cfg["app_config"], cloud_config=cfg["service_config"], app_port=app_port,
                        cloud_port=cloud_port, verify_checkpoints=True)
        S["pre_start_checks"] = res
        check("pre_start_checks_no_failures", not [r for r in res if r["status"] == "fail"],
              {"ok": sum(r["status"] == "ok" for r in res), "warn": [r["name"] for r in res if r["status"] == "warn"],
               "fail": [r["name"] for r in res if r["status"] == "fail"], "seconds": round(time.monotonic() - t0, 1)})
        st = ops.up(inst, app_port=app_port, cloud_port=cloud_port, app_config=cfg["app_config"],
                    cloud_config=cfg["service_config"], quick=True)
        started = True
        S["startup"] = {k: st[k] for k in ("startup_s", "summary", "dashboard_url")}
        base = f"http://127.0.0.1:{app_port}"
        api = Api(base)
        check("one_command_start_ready", http("GET", base + "/api/v1/health/ready")[1]["status"] == "ready"
              and "EXPERIMENTAL" in " ".join(st["summary"]["edge_models"]) and st["summary"]["assistant"].startswith("offline"),
              S["startup"])

        # ------------------------------------------------------------------ 2. Live page + folder acquisition
        W, H = cfg["window"]
        with HeadlessChrome(window=(W, H)) as c:
            c.open(f"{base}/app/#/live")
            c.wait_for("document.getElementById('chip-live').textContent === 'live: connected' && "
                       "document.getElementById('chip-backend').textContent === 'backend: ready' && "
                       "document.getElementById('chip-cloud').textContent === 'cloud: reachable'", timeout=30)
            check("dashboard_status_bar_ready", True, {"backend": c.text("chip-backend"), "cloud": c.text("chip-cloud"), "live": c.text("chip-live")})
            sid = api.start_folder(ck, cfg["demo_root"], cfg["line_folder"], **cfg["session"])
            c.wait_for("document.getElementById('s-state') && document.getElementById('s-state').textContent === 'running'", timeout=30)
            c.wait_for("Number(document.getElementById('c-processed').textContent) >= 12", timeout=60)
            shot(c, "01_live_page_running", "Live page during the folder session (real models; simulated actuator)")
            v = api.wait_session(sid, 600)
            c.wait_for(f"Number(document.getElementById('c-processed').textContent) === {len(manifest)}", timeout=30)
            check("live_page_counted_every_inspection", True, {"page_processed": c.text("c-processed")})
            shot(c, "02_live_page_completed", "Live page after the session completed")
            S["session"] = {k: v.get(k) for k in ("session_id", "state", "end_reason", "counters")}
            cnt = v["counters"]
            check("folder_session_complete_no_drops", v["state"] == "completed" and cnt["processed"] == len(manifest)
                  and cnt["dropped"] == 0 and cnt["submit_failed"] == 0, cnt)

            # -------------------------------------------------------------- 3. per-inspection checks
            items = api.items(session_id=sid)
            rows, heat_bad, esc = [], [], []
            for it in items:
                d = api.get(f"/inspections/{it['item_id']}")
                m = manifest[d["filename"]]
                src = m["source_rel_path"]
                dec = d["decision"]
                r = {"file": d["filename"], "stored_class": m["routing_class_by_stored_edge_score"], "route_state": dec["route_state"],
                     "edge_score": dec["edge_score"], "stored_edge": edge_s[src], "cloud_score": dec["cloud_score"],
                     "stored_cloud": cloud_s.get(src), "outcome": dec["outcome"], "source": dec["source"],
                     "command": d["actuation"]["command"], "simulated": d["actuation"]["simulated"]}
                r["edge_ok"] = dec["edge_score"] is not None and abs(dec["edge_score"] - edge_s[src]) <= tol["edge_rel"] * abs(edge_s[src])
                r["cloud_ok"] = dec["cloud_score"] is None or abs(dec["cloud_score"] - cloud_s[src]) <= tol["cloud_rel"] * abs(cloud_s[src])
                for p in d["predictions"]:
                    if p["status"] == "ok":
                        u = (p.get("heatmap") or {}).get("url")
                        s_, b_, ct = get_raw(base + u) if u else (0, b"", "")
                        if s_ != 200 or not b_:
                            heat_bad.append((d["filename"], p["role"]))
                if dec["route_state"] == "uncertain":
                    esc.append(d)
                rows.append(r)
            S["inspections"] = rows
            check("edge_scores_equal_stored_research_scores", all(r["edge_ok"] for r in rows),
                  {"n": len(rows), "max_rel_diff": max(abs(r["edge_score"] - r["stored_edge"]) / abs(r["stored_edge"]) for r in rows)})
            check("routing_state_equals_stored_routing_class", all(r["route_state"] == r["stored_class"] for r in rows),
                  [(r["file"], r["route_state"], r["stored_class"]) for r in rows if r["route_state"] != r["stored_class"]][:5])
            cl = [r for r in rows if r["cloud_score"] is not None]
            check("natural_escalation_decided_by_patchcore", len(esc) == 12 and all(e["decision"]["source"] == "cloud" for e in esc)
                  and all(r["cloud_ok"] for r in cl),
                  {"escalated": len(esc), "decided_by_cloud": sum(e["decision"]["source"] == "cloud" for e in esc),
                   "cloud_outcomes": sorted({e["decision"]["outcome"] for e in esc}),
                   "max_cloud_rel_diff": max((abs(r["cloud_score"] - r["stored_cloud"]) / abs(r["stored_cloud"]) for r in cl), default=None)})
            check("heatmaps_served_for_every_model_result", not heat_bad,
                  {"edge_and_cloud_heatmaps": sum(1 + (r["cloud_score"] is not None) for r in rows), "missing": heat_bad[:5]})
            outc = {}
            for r in rows:
                outc[r["outcome"]] = outc.get(r["outcome"], 0) + 1
            check("decisions_and_simulated_actuation", all(r["simulated"] for r in rows), {"outcomes": outc,
                  "commands": sorted({(r["outcome"], r["command"]) for r in rows})})

            # -------------------------------------------------------------- 4. dashboard pages
            c.open(f"{base}/app/#/overview")
            c.wait_for("document.getElementById('ov-total') !== null && document.getElementById('ov-total').textContent.trim() !== ''", timeout=30)
            check("overview_total_matches", c.text("ov-total").replace(",", "").strip().startswith(str(len(rows))), c.text("ov-total"))
            shot(c, "03_overview", "Production overview after the session (REVIEW / SYSTEM FAILURE shown apart from defects)", True)
            c.open(f"{base}/app/#/history")
            c.wait_for("document.querySelectorAll('#hist-body tr.link').length > 0", timeout=30)
            check("history_lists_inspections", c.text("hist-total").startswith(f"{len(rows)} matching"), c.text("hist-total"))
            shot(c, "04_history", "Inspection history")
            e0 = esc[0]["item_id"]
            c.open(f"{base}/app/#/inspection/{e0}")
            c.wait_for(f"document.getElementById('det-id') && document.getElementById('det-id').textContent === {json.dumps(e0)}", timeout=30)
            c.wait_for("[...document.querySelectorAll('.figure img')].length >= 3 && "
                       "[...document.querySelectorAll('.figure img')].every(i => i.complete && i.naturalWidth > 0)", timeout=30)
            check("detail_page_shows_image_and_both_heatmaps", True, {"figures": c.eval("document.querySelectorAll('.figure img').length")})
            shot(c, "05_detail_escalated", "Detail of an escalated inspection: image, edge heatmap, PatchCore heatmap, routing explanation", True)
            check("no_javascript_errors", not js_errors(c), js_errors(c)[:3])

        # ------------------------------------------------------------------ 5. exports, analytics, session summary
        s_, b_, ct = get_raw(f"{base}/api/v1/exports/inspections.csv")
        txt = b_.decode()
        exp = list(csv.DictReader(io.StringIO("\n".join(x for x in txt.splitlines() if not x.startswith("#")))))
        check("inspections_csv_export", len(exp) == len(rows) and "/home/" not in txt and str(PROJECT_ROOT) not in txt,
              {"rows": len(exp), "columns": len(exp[0]) if exp else 0})
        A = api.get("/analytics")
        q = A["quality"]
        check("analytics_match_records", q["inspections"] == len(rows) and all(q["outcomes"].get(k, 0) == v for k, v in outc.items())
              and q["escalated"] == len(esc), {"inspections": q["inspections"], "outcomes": q["outcomes"], "escalated": q["escalated"],
                                               "defect_rate": q["defect_rate"]})
        s_, b2, _ = get_raw(f"{base}/api/v1/exports/analytics.csv")
        check("analytics_csv_export", s_ == 200 and len(b2) > 100, {"bytes": len(b2)})
        sm = api.get(f"/sessions/{sid}/summary")
        s_, b3, _ = get_raw(f"{base}/api/v1/sessions/{sid}/summary.csv")
        check("session_summary", sm is not None and s_ == 200 and json.dumps(sm).count(sid) >= 1, {"csv_bytes": len(b3)})

        # ------------------------------------------------------------------ 6. assistant (offline) on these records
        qa = []
        for key, question, expect in [
                ("count", "How many inspections were performed today?", [f"{q['inspections']} inspections were recorded"]),
                ("escalated", "How many inspections were escalated to PatchCore today?",
                 [f"Escalated to the cloud model (PatchCore): {q['escalated']} of {q['decided']}"]),
                ("session", "Summarise the latest session", [sid]),
                ("inspection", f"Why was inspection {e0} escalated?", [esc[0]["routing_explanation"]])]:
            s_, r = http("POST", f"{base}/api/v1/assistant/query", {"question": question})
            text = json.dumps(r)
            ans = (r or {}).get("answer") or {}
            qa.append({"key": key, "question": question, "ok": s_ == 200 and all(e in text for e in expect) and ans.get("mode") == "offline",
                       "answer": (ans.get("text") or "")[:600]})
        S["assistant"] = qa
        check("assistant_answers_from_these_records", all(x["ok"] for x in qa), [(x["key"], x["ok"]) for x in qa])

        # ------------------------------------------------------------------ 7. graceful stop + invariants
        dn = ops.down(inst, timeout_s=120)
        started = False
        S["shutdown"] = dn
        check("graceful_stop", dn["backend_exit"] == 0 and not dn["killed_backend"] and dn.get("undecided_inspections") == 0, dn)
        inv = invariants(dbp)
        S["invariants"] = inv
        for k, v in inv.items():
            check("db_" + k, v["ok"], v["detail"])
    except Exception as e:
        if started:
            try:
                ops.down(inst, timeout_s=60)
            except Exception:  # noqa: BLE001
                pass
        (rd / "summary_partial.json").write_text(json.dumps(S, indent=1, default=str))
        run.finish("failed", summary=f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}")
        raise
    (rd / "summary.json").write_text(json.dumps(S, indent=1, default=str))
    run.record_output(rd / "summary.json")
    n_ok = sum(v["ok"] for v in S["checks"].values())
    L = ["# Phase 6.7 — End-to-end system test (auto-generated)", "",
         f"Run `{run.run_id}` of `scripts/30_system_e2e.py` (`{CFG}`). The REAL stack was started with the operator tooling "
         "(`piad_ec.ops.up`, the code behind `scripts/demo.sh up`): PatchCore `serve-v1` in the cloud service (30 categories), "
         "EfficientAD-S pilot (**EXPERIMENTAL**) in the backend, DEMO routing `demo-parts-v1`, **simulated actuator** (no physical "
         "device). Folder `parts-line-v1` (36 copies of Sim/CL/Parts test images, 12 per stored routing class). No model result "
         "was injected; scores are compared with the stored research scores. No labels are read.", "",
         f"**{n_ok}/{len(S['checks'])} checks pass.**", "", "## Checks", ""] + md_checks(S["checks"])
    L += ["", "## Start-up", "", f"`{json.dumps(S['startup']['startup_s'])}`", ""]
    for k, v in S["startup"]["summary"].items():
        L.append(f"- {k}: {v if isinstance(v, str) else '; '.join(v)}")
    L += ["", "## Inspections", "", "| file | stored class | route state | edge score | cloud score | outcome | decided by | command (simulated) |",
          "|---|---|---|---|---|---|---|---|"]
    for r in S["inspections"]:
        cs = "" if r["cloud_score"] is None else f"{r['cloud_score']:.4f}"
        L.append(f"| {r['file']} | {r['stored_class']} | {r['route_state']} | {r['edge_score']:.4f} | {cs} | {r['outcome']} | "
                 f"{r['source']} | {r['command']} |")
    L += ["", "## Assistant (offline mode) on these records", ""]
    for x in S["assistant"]:
        L += [f"**{x['question']}** ({'pass' if x['ok'] else 'FAIL'})", "", f"> {x['answer'][:500].replace(chr(10), ' ')}", ""]
    L += ["## Screenshots", ""]
    for s in S["screenshots"]:
        L += [f"**{s['caption']}**", "", f"![{s['caption']}](system/{s['file']})", ""]
    (rep / "SYSTEM_E2E.md").write_text("\n".join(L))
    run.record_output(rep / "SYSTEM_E2E.md")
    run.finish("completed", summary=f"{n_ok}/{len(S['checks'])} end-to-end checks pass; all ok {all_ok(S['checks'])}",
               key_outputs="reports/phase6/SYSTEM_E2E.md")


if __name__ == "__main__":
    main()

"""Helpers for the Phase 6.7 recorded system tests (scripts 30-34): database invariants, a small HTTP client for the
running backend, folder-session driving and markdown reports. Read-only towards the database (sqlite opened with
``mode=ro``); nothing here changes records or model behaviour."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from piad_ec.tools.stack import http

COMMAND_FOR = {"ACCEPT": "PASS", "REJECT": "REJECT", "REVIEW": "HOLD_FOR_REVIEW", "SYSTEM_FAILURE": "SAFE_HOLD"}


def ro(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def invariants(db_path: Path, *, expect_undecided: int = 0) -> dict:
    """The record-keeping invariants every case must keep. Returns {name: {"ok": bool, "detail": ...}}."""
    con = ro(db_path)
    q = lambda sql, a=(): [dict(r) for r in con.execute(sql, a).fetchall()]  # noqa: E731
    n = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
    items, dec, act = n("SELECT COUNT(*) FROM items"), n("SELECT COUNT(*) FROM decisions"), n("SELECT COUNT(*) FROM actuations")
    undecided = n("SELECT COUNT(*) FROM items i LEFT JOIN decisions d ON d.item_id = i.item_id WHERE d.item_id IS NULL")
    no_act = n("SELECT COUNT(*) FROM decisions d LEFT JOIN actuations a ON a.item_id = d.item_id WHERE a.item_id IS NULL")
    orphan_act = n("SELECT COUNT(*) FROM actuations a LEFT JOIN decisions d ON d.item_id = a.item_id WHERE d.item_id IS NULL")
    dup_ref = q("SELECT item_ref, COUNT(*) c FROM items WHERE item_ref IS NOT NULL GROUP BY item_ref HAVING c > 1")
    basis_bad = q("SELECT outcome, basis, COUNT(*) c FROM decisions WHERE NOT ("
                  "(outcome IN ('ACCEPT','REJECT') AND basis IN ('model','model_fallback')) OR "
                  "(outcome = 'REVIEW' AND basis = 'model_uncertain') OR "
                  "(outcome = 'SYSTEM_FAILURE' AND basis = 'system_failure')) GROUP BY outcome, basis")
    cmd_bad = [r for r in q("SELECT d.outcome, a.command, COUNT(*) c FROM decisions d JOIN actuations a ON a.item_id = d.item_id "
                            "GROUP BY d.outcome, a.command") if COMMAND_FOR[r["outcome"]] != r["command"]]
    not_sim = n("SELECT COUNT(*) FROM actuations WHERE simulated != 1")
    # a late cloud record must never have been used: the decision was made before it was stored and has no cloud score
    late = q("SELECT r.item_id, r.stored_utc, r.score, d.decided_utc, d.cloud_score, d.cloud_status, d.source FROM records r "
             "JOIN decisions d ON d.item_id = r.item_id WHERE r.late = 1")
    late_bad = [r for r in late if not (r["decided_utc"] <= r["stored_utc"] and r["cloud_score"] is None and r["source"] != "cloud")]
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    fk = q("PRAGMA foreign_key_check")
    outcomes = {r["outcome"]: r["c"] for r in q("SELECT outcome, COUNT(*) c FROM decisions GROUP BY outcome")}
    con.close()
    return {
        "one_decision_and_one_actuation_per_inspection": {"ok": dec == act and undecided == expect_undecided and no_act == 0 and orphan_act == 0
                                                          and items == dec + undecided,
                                                          "detail": {"items": items, "decisions": dec, "actuations": act, "undecided": undecided,
                                                                     "decisions_without_actuation": no_act, "actuations_without_decision": orphan_act}},
        "no_duplicate_item_refs": {"ok": not dup_ref, "detail": dup_ref[:5]},
        "outcome_basis_consistent": {"ok": not basis_bad, "detail": basis_bad or outcomes},
        "actuator_command_matches_outcome": {"ok": not cmd_bad, "detail": cmd_bad[:5]},
        "actuations_all_simulated": {"ok": not_sim == 0, "detail": {"not_simulated": not_sim}},
        "late_cloud_results_never_applied": {"ok": not late_bad, "detail": {"late_records": len(late), "violations": late_bad[:3]}},
        "sqlite_integrity_ok": {"ok": integrity == "ok" and not fk, "detail": {"integrity_check": integrity, "foreign_key_violations": len(fk)}},
    }


def all_ok(checks: dict) -> bool:
    return all(v["ok"] for v in checks.values())


class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def get(self, path: str, timeout: float = 60.0):
        return http("GET", f"{self.base}/api/v1{path}", timeout=timeout)[1]

    def post(self, path: str, body: dict | None = None, timeout: float = 60.0):
        return http("POST", f"{self.base}/api/v1{path}", body if body is not None else {}, timeout=timeout)

    def upload(self, data: bytes, category: str, filename: str, item_ref: str | None = None, ctype: str = "image/png"):
        q = f"category={category}&filename={filename}" + (f"&item_ref={item_ref}" if item_ref else "")
        return http("POST", f"{self.base}/api/v1/inspections?{q}", data=data, content_type=ctype)

    def start_folder(self, category: str, root: str, path: str, **config):
        s, v = self.post("/sessions", {"source_type": "folder", "category": category, "start": True,
                                       "config": {"root": root, "path": path, **config}})
        if s != 201:
            raise RuntimeError(f"session not created: {s} {v}")
        return v["session_id"]

    def wait_session(self, sid: str, timeout_s: float = 900, states=("completed", "stopped", "failed", "interrupted")):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            v = self.get(f"/sessions/{sid}")
            if v and v["state"] in states:
                return v
            time.sleep(0.25)
        raise TimeoutError(f"session {sid} did not end")

    def items(self, **filters) -> list[dict]:
        out, off = [], 0
        qs = "&".join(f"{k}={v}" for k, v in filters.items())
        while True:
            b = self.get(f"/inspections?limit=500&offset={off}" + (f"&{qs}" if qs else ""))
            out += b["items"]
            if len(b["items"]) < 500:
                return out
            off += 500


def md_checks(checks: dict, width: int = 260) -> list[str]:
    L = ["| check | result | detail |", "|---|---|---|"]
    for k, v in checks.items():
        d = json.dumps(v.get("detail"), default=str)
        L.append(f"| {k} | {'pass' if v['ok'] else 'FAIL'} | `{d[:width]}{'…' if len(d) > width else ''}` |")
    return L


def wait_for(fn, timeout_s: float, poll: float = 0.1):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        v = fn()
        if v:
            return v, time.monotonic() - t0
        time.sleep(poll)
    return None, time.monotonic() - t0


class DryRun:
    """Stand-in for RunContext when a script is tried out (``--dry-run DIR``): nothing is registered."""

    def __init__(self, out: Path, name: str):
        from datetime import datetime, timezone
        self.run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"_{name}_DRYRUN"
        self.dir = Path(out) / self.run_id
        self.dir.mkdir(parents=True)

    def record_input(self, *a, **k):
        pass

    def record_output(self, *a, **k):
        pass

    def finish(self, status, summary="", key_outputs=""):
        (self.dir / "DRYRUN_STATUS.txt").write_text(f"{status}\n{summary}\n")


def instance_for(run_id: str) -> str:
    """Instance name of a recorded Phase 6.7 run (``run-`` prefix: refused by ``scripts/demo.sh reset``)."""
    return "run-" + run_id.lower()[:37]


def js_errors(chrome) -> list:
    return [e["params"].get("exceptionDetails", {}).get("exception", {}).get("description")
            for e in chrome.events if e.get("method") == "Runtime.exceptionThrown"]

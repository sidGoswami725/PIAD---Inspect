"""Start-up recovery (Phase 6.7, D74): inspections left without a final decision by a backend that stopped abruptly
(crash, kill, power loss) are finalised as SYSTEM_FAILURE so that every inspection keeps exactly one decision and one
actuator record, and nothing needs manual database repair.

  * decision: the category policy's ``on_system_failure`` disposition, basis ``system_failure``, outcome SYSTEM_FAILURE,
    reason ``system_failure:backend_stopped_before_decision``; never a REJECT (not a model verdict) and never a REVIEW
    of model uncertainty; scores already stored (e.g. an edge prediction made before the crash) are kept in the trace;
  * actuator record: the command the policy prescribes for SYSTEM_FAILURE with ``ok = false`` and the detail "not
    issued: ..." - no command reached the (simulated) actuator for these items and none is claimed;
  * an event ``recovered_undecided_inspection`` per item and one ``startup_recovery`` summary event.
Runs once while the backend starts, before it accepts work (one backend process per instance).
"""
from __future__ import annotations

import logging

from piad_ec.inference.record import utc_now

log = logging.getLogger("piad_ec.app.recovery")
REASON = "system_failure:backend_stopped_before_decision"


def recover_undecided(db, policies: dict, actuator_name: str) -> list[str]:
    rows = db._rows("SELECT i.item_id, i.category_key, i.created_utc FROM items i LEFT JOIN decisions d "
                    "ON d.item_id = i.item_id WHERE d.item_id IS NULL ORDER BY i.seq")
    done = []
    for r in rows:
        pol = policies.get(r["category_key"])
        decision = pol.on_system_failure if pol else "review"
        recs = db._rows("SELECT request_id, role, status, score FROM records WHERE item_id = ? AND late = 0", (r["item_id"],))
        edge = next((x for x in recs if x["role"] == "edge" and x["status"] in ("ok", "degraded")), None)
        cloud = next((x for x in recs if x["role"] == "cloud" and x["status"] in ("ok", "degraded")), None)
        trace = {"basis": "system_failure", "route_state": "not_completed", "edge_score": edge["score"] if edge else None,
                 "edge_status": "stored" if edge else "not_recorded", "cloud_score": cloud["score"] if cloud else None,
                 "cloud_status": "stored" if cloud else "not_recorded", "cloud_decision": None,
                 "policy_id": pol.policy_id if pol else None, "policy_status": pol.status if pol else None,
                 "thresholds": pol.thresholds() if pol else {}, "deadline_ms": None, "time_left_ms": None, "deadline_met": None}
        try:
            db.finalize(r["item_id"], decision=decision, source="system_failure", reason=REASON,
                        request_ids=[x["request_id"] for x in recs], latency_ms=None, trace=trace)
            command = pol.actuator_command("SYSTEM_FAILURE") if pol else "SAFE_HOLD"
            db.record_actuation(r["item_id"], command=command, ok=False, actuator=actuator_name, simulated=True,
                                detail="not issued: the backend stopped before a decision was made; recorded at restart",
                                issued_utc=utc_now(), completed_utc=None)
            db.add_event(r["item_id"], "recovered_undecided_inspection",
                         {"created_utc": r["created_utc"], "decision": decision, "command": command, "actuation": "not issued"})
            done.append(r["item_id"])
        except Exception:  # noqa: BLE001 - leave the item as it is and report it
            log.exception("recovery of an undecided inspection failed", extra={"inspection_id": r["item_id"]})
    if rows:
        db.add_event(None, "startup_recovery", {"undecided_found": len(rows), "recovered": len(done)})
        log.warning("recovered undecided inspections at start-up", extra={"found": len(rows), "recovered": len(done)})
    return done

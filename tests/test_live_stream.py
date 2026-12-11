"""Final upgrade: folder sessions on the PIAD layout (images in sub-folders: the cause of the 'empty_folder' error outside
the demo folders), paths with spaces, the per-image ('Automatic') category from the PIAD path or a demo manifest, live
pacing changes of a running session, and PatchCore-only categories. Mock models; real threads, files and HTTP routes."""
from __future__ import annotations

import json
import time

import pytest
import yaml

from app_helpers import PARTS, jcall, make_images, wait_until, write_config
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import _brightness_score, build_context
from piad_ec.service.inference import MockInference

FILTER = "Real/IL/11Filter"
VALVE = "Real/CL/01Valve"
VALVE_PC = {"cloud_model": "patchcore-256-v1/real/corrected/serve-v1", "cloud_eval_run": "20261110T173155Z_04_evaluate",
            "routing": {"policy_id": "pc-real-cl-01valve-v1", "status": "demo", "cloud_tau": {"cloud_tau": "frr_0.05"},
                        "on_uncertain_without_cloud": "review", "on_system_failure": "review"}}


@pytest.fixture
def stack(tmp_path):
    made = []

    def make(*, extra_categories=None, cloud=True, **acq):
        p = write_config(tmp_path, instance="live", categories=(PARTS, FILTER), cloud="mock" if cloud else "none")
        c = yaml.safe_load(p.read_text())
        c["acquisition"].update(folder_roots={"t": str(tmp_path / "my images")}, status_flush_s=0.1, **acq)
        c["categories"].update(extra_categories or {})
        p.write_text(yaml.safe_dump(c))
        edge = MockInference("edge", _brightness_score, name="mock-edge")
        cl = MockInference("cloud", lambda f: 2.0 * _brightness_score(f), name="mock-cloud") if cloud else None
        ctx = build_context(load_config(p), edge=edge, cloud=cl)
        made.append(ctx)
        return ctx, create_app(ctx)
    yield make
    for ctx in made:
        ctx.close()


def post(app, path, body):
    return jcall(app, "POST", path, "", json.dumps(body).encode())


def session(app, category=PARTS, **config):
    return post(app, "/api/v1/sessions", {"source_type": "folder", "category": category, "config": {"root": "t", **config},
                                          "start": True})


def done(app, sid, timeout=30):
    return wait_until(lambda: (v := jcall(app, "GET", f"/api/v1/sessions/{sid}")[1])["state"] in
                      ("completed", "stopped", "failed") and v, timeout)


# ---------------------------------------------------------------------------------------------------- the stream bug
def test_piad_layout_folder_needs_sub_folders_and_says_so(stack, tmp_path):
    """Root cause: a PIAD category folder holds no image directly (images/, test/good, test/<defect>); a session
    without sub-folders failed with 'empty_folder'. The error now says where the images are; with sub-folders on
    (the Windows default) the session reads them all."""
    ctx, app = stack()
    base = tmp_path / "my images" / "Sim" / "CL" / "Parts"
    make_images(base / "test" / "good", [20, 20])
    make_images(base / "test" / "Missing 2", [128], prefix="bad ")       # spaces in folder and file names
    s, r = session(app, path="Sim/CL/Parts", recursive=False, interval_ms=0)
    assert s == 422 and r["error"]["code"] == "empty_folder"
    assert "sub-folders contain 3" in r["error"]["message"] and r["error"]["detail"]["images_in_subfolders"] == 3
    s, v = session(app, path="Sim/CL/Parts", recursive=True, interval_ms=0)
    assert s == 201, v
    v = done(app, v["session_id"])
    assert v["state"] == "completed" and v["counters"]["processed"] == 3
    names = {r["filename"] for r in ctx.db.items(limit=10)}
    assert "test/Missing 2/bad 0.png" in names or any(n.endswith("bad 0.png") for n in names)


def test_recursive_session_skips_ground_truth_masks(stack, tmp_path):
    """PIAD category folders hold defect masks in ground_truth/<defect>/ (PNG). Walking the sub-folders must not
    replay a mask as if it were a part: the browse count and the session both skip them and say so."""
    ctx, app = stack()
    base = tmp_path / "my images" / "Real" / "CL" / "01Valve"
    make_images(base / "test" / "good", [20, 20])
    make_images(base / "test" / "Broken", [128], prefix="b")
    make_images(base / "ground_truth" / "Broken", [255, 255], prefix="mask")
    make_images(base / "images", [20], prefix="view")
    s, r = jcall(app, "GET", "/api/v1/sources/folders", "root=t&path=Real/CL/01Valve")
    assert s == 200 and r["images_with_subfolders"] == 4 and r["skipped_folder_count"] == 1
    assert r["skipped_folders"] == ["ground_truth"] and "ground_truth" in r["folders"]     # still browsable
    s, v = session(app, path="Real/CL/01Valve", recursive=True, interval_ms=0)
    assert s == 201, v
    assert v["config"]["files"] == 4 and v["listing"]["skipped_folders"] == ["ground_truth"]
    v = done(app, v["session_id"])
    names = {r["filename"] for r in ctx.db.items(limit=20)}
    assert v["counters"]["processed"] == 4 and not any("ground_truth" in n for n in names), names
    s, v = session(app, path="Real/CL/01Valve/ground_truth/Broken", recursive=True, interval_ms=0)
    assert s == 201 and v["config"]["files"] == 2          # chosen directly: still readable


def test_folder_browser_counts_images_in_sub_folders(stack, tmp_path):
    ctx, app = stack()
    make_images(tmp_path / "my images" / "a b" / "c", [20, 20, 20])
    s, r = jcall(app, "GET", "/api/v1/sources/folders", "root=t&path=a b")
    assert s == 200 and r["images"] == 0 and r["images_with_subfolders"] == 3


def test_windows_backslash_path_is_accepted(stack, tmp_path):
    ctx, app = stack()
    make_images(tmp_path / "my images" / "x y" / "z", [20])
    s, v = session(app, path="x y\\z", interval_ms=0)
    assert s == 201, v
    assert done(app, v["session_id"])["counters"]["processed"] == 1


# ---------------------------------------------------------------------------------------------------- auto category
def test_automatic_category_from_the_piad_path(stack, tmp_path):
    ctx, app = stack()
    make_images(tmp_path / "my images" / "Sim" / "CL" / "Parts" / "test" / "good", [20, 20], prefix="p")
    make_images(tmp_path / "my images" / "Real" / "IL" / "11Filter" / "test" / "good", [20], prefix="f")
    make_images(tmp_path / "my images" / "Other", [20], prefix="o")             # no category: counted as failed
    s, v = session(app, category="auto", path="", recursive=True, interval_ms=0)
    assert s == 201, v
    assert v["config"]["category_mode"] == "auto"
    v = done(app, v["session_id"])
    rows = ctx.db.items(limit=10)
    cats = {r["filename"].split("/")[-1]: r["category_key"] for r in rows}
    assert cats == {"p0.png": PARTS, "p1.png": PARTS, "f0.png": FILTER}
    assert v["counters"]["read_failed"] == 1


def test_automatic_category_from_a_demo_manifest(stack, tmp_path):
    ctx, app = stack()
    d = tmp_path / "my images" / "mixed"
    make_images(d, [20, 20, 20])
    (tmp_path / "my images" / "mixed.manifest.csv").write_text(
        f"file,source_rel_path,category_key\nimg_0.png,,{PARTS}\nimg_1.png,{FILTER}/test/good/1.png,\nimg_2.png,,{PARTS}\n")
    s, v = session(app, category="auto", path="mixed", interval_ms=0)
    assert s == 201, v
    done(app, v["session_id"])
    got = {r["filename"]: r["category_key"] for r in ctx.db.items(limit=10)}
    assert got == {"img_0.png": PARTS, "img_1.png": FILTER, "img_2.png": PARTS}


def test_automatic_category_is_refused_where_no_image_has_one(stack, tmp_path):
    ctx, app = stack()
    make_images(tmp_path / "my images" / "plain", [20])
    s, r = session(app, category="auto", path="plain", interval_ms=0)
    assert s == 422 and r["error"]["code"] == "no_category"


# ---------------------------------------------------------------------------------------------------- live config
def test_live_pacing_change_applies_without_restart(stack, tmp_path):
    ctx, app = stack()
    make_images(tmp_path / "my images" / "slow", [20] * 6)
    s, v = session(app, path="slow", interval_ms=5000)
    sid = v["session_id"]
    wait_until(lambda: jcall(app, "GET", f"/api/v1/sessions/{sid}")[1]["counters"]["processed"] >= 1, 15)
    time.sleep(0.3)
    assert jcall(app, "GET", f"/api/v1/sessions/{sid}")[1]["counters"]["processed"] == 1   # waiting 5 s for the next
    s, v = post(app, f"/api/v1/sessions/{sid}/config", {"interval_ms": 200, "speed": 2})
    assert s == 200, v
    assert v["config"]["interval_ms"] == 200 and v["config"]["speed"] == 2 and v["config"]["effective_interval_ms"] == 100
    assert v["config"]["config_version"] == 1 and v["state"] == "running"
    t0 = time.monotonic()
    v = done(app, sid, 20)
    assert v["state"] == "completed" and v["counters"]["processed"] == 6 and time.monotonic() - t0 < 4
    seqs = [r["frame_seq"] for r in ctx.db.items(limit=20, session_id=sid)]
    assert sorted(seqs) == list(range(len(seqs))) or len(set(seqs)) == 6          # no duplicates, nothing skipped
    stored = ctx.db.session(sid)["config"]
    assert stored["interval_ms"] == 200 and stored["config_version"] == 1
    ev = [e for e in ctx.db.events(kinds=("session_reconfigured",)) if e["detail"].get("session_id", sid) == sid]
    assert ev and ev[0]["detail"]["changed"] == {"interval_ms": 200.0, "speed": 2.0}


def test_live_pacing_change_validation(stack, tmp_path):
    ctx, app = stack()
    make_images(tmp_path / "my images" / "v", [20] * 3)
    s, v = session(app, path="v", interval_ms=60000)
    sid = v["session_id"]
    for body, code in (({"interval_ms": -1}, 422), ({"speed": 0}, 422), ({"speed": 50}, 422), ({"interval_ms": "x"}, 422),
                       ({"order": "name"}, 422), ({}, 422)):
        s, r = post(app, f"/api/v1/sessions/{sid}/config", body)
        assert s == code, (body, r)
    versions = []
    for ms in (1000, 2000, 3000):                                                   # several changes in a row
        s, r = post(app, f"/api/v1/sessions/{sid}/config", {"interval_ms": ms})
        assert s == 200 and r["config"]["interval_ms"] == ms
        versions.append(r["config"]["config_version"])
    assert versions == [1, 2, 3]
    jcall(app, "POST", f"/api/v1/sessions/{sid}/stop", "mode=cancel")
    done(app, sid)
    s, r = post(app, f"/api/v1/sessions/{sid}/config", {"interval_ms": 10})
    assert s == 409


# ---------------------------------------------------------------------------------------------------- PatchCore-only
def test_patchcore_only_category_is_decided_by_the_cloud_model(stack, tmp_path):
    ctx, app = stack(extra_categories={VALVE: VALVE_PC})
    pol = ctx.policies[VALVE]
    assert pol.cloud_only and pol.normal_at_or_below is None
    make_images(tmp_path / "my images" / "valve", [20, 250])
    s, v = session(app, category=VALVE, path="valve", interval_ms=0)
    assert s == 201, v
    done(app, v["session_id"])
    rows = ctx.db.items(limit=5, category_key=VALVE)
    assert len(rows) == 2 and all(r["source"] == "cloud" and r["route_state"] == "no_edge_score" for r in rows)
    d = jcall(app, "GET", f"/api/v1/inspections/{rows[0]['item_id']}")[1]
    assert d["decision"]["edge_status"] == "not_configured" and "no edge model" in d["routing_explanation"]
    assert not any(p["role"] == "edge" for p in d["predictions"])
    cats = {c["category_key"]: c for c in jcall(app, "GET", "/api/v1/categories")[1]["categories"]}
    assert cats[VALVE]["cloud_only"] is True and cats[VALVE]["edge_model"] is None
    assert jcall(app, "GET", "/api/v1/health/ready")[0] == 200


def test_patchcore_only_category_without_cloud_is_a_safe_hold(stack, tmp_path):
    ctx, app = stack(extra_categories={VALVE: VALVE_PC}, cloud=False)
    s, b = jcall(app, "POST", "/api/v1/inspections", f"category={VALVE}&filename=v.png",
                 make_images(tmp_path / "x", [20])[0].read_bytes(), [("content-type", "image/png")])
    assert s == 201
    d = b["inspection"]["decision"]
    assert d["outcome"] == "SYSTEM_FAILURE" and d["edge_status"] == "not_configured"
    assert b["inspection"]["actuation"]["command"] == "SAFE_HOLD"

"""Data management: storage report, CSV / ZIP export of selected inspections, deletion of selected inspections and of
whole sessions with their files (one transaction, audit event kept, referential integrity, no orphaned files), refusal
of active / in-flight data, orphan cleanup, and that nothing outside the application's storage is touched.
Mock models; real database, real files, real HTTP routes (ASGI)."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import time
import zipfile

import pytest
import yaml

from app_helpers import PARTS, call, grey_png, jcall, make_images, wait_until, write_config
from piad_ec.app import datamgmt as DM
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import _brightness_score, build_context
from piad_ec.service.inference import MockInference


@pytest.fixture
def stack(tmp_path):
    made = []

    def make():
        p = write_config(tmp_path, instance="dm")
        c = yaml.safe_load(p.read_text())
        c["acquisition"].update(folder_roots={"t": str(tmp_path / "imgs")}, status_flush_s=0.1)
        p.write_text(yaml.safe_dump(c))
        edge = MockInference("edge", _brightness_score, name="mock-edge")
        cloud = MockInference("cloud", lambda f: 2.0 * _brightness_score(f), name="mock-cloud")
        ctx = build_context(load_config(p), edge=edge, cloud=cloud)
        edge.heatmaps = cloud.heatmaps = ctx.store.heatmaps          # real heatmap files for every prediction
        made.append(ctx)
        return ctx, create_app(ctx)
    yield make
    for ctx in made:
        ctx.close()


@pytest.fixture(autouse=True)
def no_recent_guard(monkeypatch):
    monkeypatch.setattr(DM, "RECENT_S", 0.0)


def submit(app, level, name):
    s, b = jcall(app, "POST", "/api/v1/inspections", f"category={PARTS}&filename={name}", grey_png(level),
                 [("content-type", "image/png")])
    assert s == 201, b
    return b["inspection"]["item_id"]


def post(app, path, body):
    return jcall(app, "POST", path, "", json.dumps(body).encode())


def files_of(ctx, item_id):
    it = ctx.db.item(item_id)
    out = [ctx.store.resolve(it["image_ref"]), ctx.store.resolve(it["thumb_ref"])]
    out += [ctx.store.resolve(ctx.store.ref_from_uri(r["heatmap_ref"])) for r in it["records"] if r["heatmap_ref"]]
    return out


def integrity(ctx):
    con = sqlite3.connect(ctx.db.path)
    try:
        return con.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        con.close()


def test_storage_report_counts_and_sizes(stack):
    ctx, app = stack()
    for i, lvl in enumerate((20, 50, 128)):
        submit(app, lvl, f"a{i}.png")
    s, r = jcall(app, "GET", "/api/v1/data/storage")
    assert s == 200
    assert r["counts"]["inspections"] == 3 and r["counts"]["decisions"] == 3
    assert r["storage"]["images"]["files"] == 3 and r["storage"]["thumbs"]["files"] == 3
    assert r["storage"]["heatmaps"]["files"] >= 3 and r["total_bytes"] > 0
    assert r["orphans"]["files"] == 0 and r["rules"]["confirm"] == "delete"


def test_delete_selected_inspections_removes_rows_and_files_and_keeps_an_audit_event(stack):
    ctx, app = stack()
    ids = [submit(app, lvl, f"b{i}.png") for i, lvl in enumerate((20, 50, 128, 20))]
    gone, kept = ids[:2], ids[2:]
    paths = [p for i in gone for p in files_of(ctx, i)]
    hm = [p for p in paths if p.suffix == ".npy"]
    render = ctx.store.render_heatmap(ctx.store.rel(hm[0]), ctx.db.item(gone[0])["image_ref"], overlay=True)
    assert all(p.exists() for p in paths) and render.exists()

    s, r = post(app, "/api/v1/data/delete", {"item_ids": gone})                 # no confirmation: refused
    assert s == 428 and r["error"]["code"] == "confirmation_required"
    assert all(ctx.db.item(i) for i in gone)

    s, r = post(app, "/api/v1/data/delete", {"item_ids": gone, "confirm": "delete", "reason": "test"})
    assert s == 200, r
    assert r["deleted"]["inspections"] == 2 and r["files_removed"] >= len(paths) and r["bytes_freed"] > 0
    assert not any(p.exists() for p in paths) and not render.exists()
    assert all(ctx.db.item(i) is None for i in gone) and all(ctx.db.item(i) for i in kept)
    assert all(p.exists() for i in kept for p in files_of(ctx, i))
    assert integrity(ctx) == []
    ev = ctx.db.events(kinds=("data_deleted",))
    assert len(ev) == 1 and ev[0]["detail"]["inspections"] == 2 and set(ev[0]["detail"]["item_ids"]) == set(gone)
    assert ev[0]["detail"]["rows"]["items"] == 2 and ev[0]["detail"]["reason"] == "test"
    assert jcall(app, "GET", "/api/v1/data/storage")[1]["orphans"]["files"] == 0
    s, r = post(app, "/api/v1/data/delete", {"item_ids": gone, "confirm": "delete"})     # already deleted
    assert s == 404


def test_delete_refuses_recent_and_unknown_selections_without_deleting_anything(stack, monkeypatch):
    ctx, app = stack()
    a = submit(app, 20, "c.png")
    monkeypatch.setattr(DM, "RECENT_S", 3600.0)
    s, r = post(app, "/api/v1/data/delete", {"item_ids": [a], "confirm": "delete"})
    assert s == 409 and r["error"]["code"] == "in_use" and ctx.db.item(a)
    monkeypatch.setattr(DM, "RECENT_S", 0.0)
    s, r = post(app, "/api/v1/data/delete", {"item_ids": [a, "00000000-0000-4000-8000-000000000000"],
                                             "confirm": "delete"})
    assert s == 404 and ctx.db.item(a)
    s, r = post(app, "/api/v1/data/delete", {"item_ids": ["../../etc"], "confirm": "delete"})
    assert s == 422
    s, r = post(app, "/api/v1/data/delete", {"confirm": "delete"})
    assert s == 422 and r["error"]["code"] == "nothing_selected"


def test_delete_whole_session_and_refuse_the_active_session(stack, tmp_path):
    ctx, app = stack()
    make_images(tmp_path / "imgs" / "line", [20, 50, 128, 20])
    s, v = post(app, "/api/v1/sessions", {"source_type": "folder", "category": PARTS,
                                          "config": {"path": "line", "root": "t", "interval_ms": 0}, "start": True})
    assert s == 201, v
    sid = v["session_id"]
    wait_until(lambda: jcall(app, "GET", f"/api/v1/sessions/{sid}")[1]["state"] == "completed", 20)
    other = submit(app, 20, "outside.png")
    items = [r["item_id"] for r in ctx.db.session_item_stats(sid)["items"]]
    assert len(items) == 4
    paths = [p for i in items for p in files_of(ctx, i)]
    s, r = post(app, "/api/v1/data/delete", {"session_ids": [sid], "confirm": "delete"})
    assert s == 200, r
    assert r["deleted"] == {"inspections": 4, "sessions": 1, "predictions": r["deleted"]["predictions"],
                            "events": r["deleted"]["events"]}
    assert ctx.db.session(sid) is None and ctx.db.item(other) is not None
    s, r = jcall(app, "GET", f"/api/v1/sessions/{sid}")             # not served from the in-memory cache either
    assert s == 404 and r["error"]["code"] == "session_not_found"
    assert sid not in [x["session_id"] for x in jcall(app, "GET", "/api/v1/sessions")[1]["sessions"]]
    assert not any(p.exists() for p in paths) and integrity(ctx) == []
    assert (tmp_path / "imgs" / "line" / "img_0.png").exists()                    # the source folder is untouched

    # an active (paused) session cannot be deleted
    s, v = post(app, "/api/v1/sessions", {"source_type": "folder", "category": PARTS,
                                          "config": {"path": "line", "root": "t", "interval_ms": 60000}, "start": True})
    sid2 = v["session_id"]
    wait_until(lambda: ctx.db.session_item_stats(sid2)["items"], 10)
    s, r = post(app, "/api/v1/data/delete", {"session_ids": [sid2], "confirm": "delete"})
    assert s == 409 and r["error"]["code"] == "session_active" and ctx.db.session(sid2)
    first = ctx.db.session_item_stats(sid2)["items"][0]["item_id"]
    s, r = post(app, "/api/v1/data/delete", {"item_ids": [first], "confirm": "delete"})
    assert s == 409 and r["error"]["code"] == "in_use" and ctx.db.item(first)
    jcall(app, "POST", f"/api/v1/sessions/{sid2}/stop", "mode=cancel")


def test_zip_export_of_selected_inspections_contains_csv_images_and_heatmaps(stack):
    ctx, app = stack()
    ids = [submit(app, lvl, f"z{i}.png") for i, lvl in enumerate((20, 50, 128))]
    s, h, body = call(app, "GET", "/api/v1/exports/inspections.zip", f"ids={ids[0]},{ids[2]}&heatmaps=true")
    assert s == 200 and h["content-type"] == "application/zip" and "attachment" in h["content-disposition"]
    assert "piad_inspections_selected_2.zip" in h["content-disposition"]       # the file name says what it holds
    z = zipfile.ZipFile(io.BytesIO(body))
    names = z.namelist()
    assert "inspections.csv" in names and "manifest.json" in names
    imgs = [n for n in names if n.startswith("images/")]
    assert len(imgs) == 2 and all(n.endswith(".png") for n in imgs)
    assert len([n for n in names if n.startswith("heatmaps/")]) >= 2
    rows = [ln for ln in z.read("inspections.csv").decode().splitlines() if ln and not ln.startswith("#")]
    assert len(rows) == 3 and ids[0] in "".join(rows) and ids[1] not in "".join(rows)
    assert z.read(imgs[0])[:4] == b"\x89PNG"
    assert json.loads(z.read("manifest.json"))["inspections"] == 2
    assert not list((ctx.store.root / "exports").glob("*.zip")) or wait_until(
        lambda: not list((ctx.store.root / "exports").glob("*.zip")), 5)     # the temporary file is removed
    s, h, body = call(app, "GET", "/api/v1/exports/inspections.csv", f"ids={ids[1]}&preamble=false")
    assert s == 200 and body.decode().count("\n") == 2 and ids[1] in body.decode()
    s, h, body = call(app, "GET", "/api/v1/inspections/" + ids[0] + "/image", "download=true")
    assert s == 200 and 'filename="z0_' in h["content-disposition"]
    s, h, body = call(app, "GET", "/api/v1/exports/inspections.zip", "category=Nope/X/Y")
    assert s == 404


def test_orphan_cleanup_removes_only_unreferenced_old_files_in_managed_folders(stack, tmp_path):
    ctx, app = stack()
    keep = submit(app, 20, "k.png")
    orphan = ctx.store.root / "images" / "2000-01-01" / "lost.png"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(grey_png(10))
    young = ctx.store.root / "thumbs" / "young.jpg"
    young.write_bytes(b"x")
    outside = ctx.store.root / "logs" / "keep.txt"
    outside.write_text("log")
    old = time.time() - 7200
    os.utime(orphan, (old, old))
    os.utime(outside, (old, old))
    s, r = jcall(app, "GET", "/api/v1/data/storage")
    assert r["orphans"]["files"] == 1
    s, r = post(app, "/api/v1/data/cleanup", {})
    assert s == 428
    s, r = post(app, "/api/v1/data/cleanup", {"confirm": "delete"})
    assert s == 200 and r["files_removed"] == 1
    assert not orphan.exists() and young.exists() and outside.exists()
    assert all(p.exists() for p in files_of(ctx, keep))
    assert ctx.db.events(kinds=("orphan_files_removed",))[0]["detail"]["removed"] == 1


def test_references_outside_the_managed_folders_are_never_deleted(stack):
    ctx, app = stack()
    assert DM._managed(ctx.store, "../../models/x.pt") is None
    assert DM._managed(ctx.store, "inspections.sqlite") is None
    assert DM._managed(ctx.store, "logs/app.jsonl") is None
    assert DM._managed(ctx.store, "images") is None
    assert DM._managed(ctx.store, "images/2026-01-01/a.png") is not None

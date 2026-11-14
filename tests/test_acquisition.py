"""Phase 6.3 acquisition: frame queue, folder / device-camera / browser-camera sources, session lifecycle,
backpressure and drop accounting, API, persistence. Mock models (no GPU); real threads and real timing."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time

import pytest
import yaml

from app_helpers import (PARTS, FakeCaptureBackend, call, grey_png, jcall, make_images, wait_until, write_config)
from piad_ec.acquisition.camera import CameraError, DeviceCameraSource, OpenCVBackend, SourceFailed, list_devices, parse_device
from piad_ec.acquisition.folder import FolderError, FolderRoots, FolderSource, list_images
from piad_ec.acquisition.frames import FrameFailure
from piad_ec.acquisition.queue import FrameQueue, QueueClosed
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import _brightness_score, build_context
from piad_ec.service.db import InspectionDB
from piad_ec.service.inference import MockInference

UNC, ACC, REJ = 50, 20, 128      # grey levels: mock edge score = level / 255 -> uncertain / accept / reject


# ---------------------------------------------------------------------------------------------------- fixtures
@pytest.fixture
def stack(tmp_path):
    """make(...) -> (ctx, app); every context is closed at the end."""
    made = []

    def make(*, edge_latency=0.0, cloud_latency=0.0, camera=None, acq=None, instance="acq", **pipeline):
        p = write_config(tmp_path, instance=instance, **pipeline)
        c = yaml.safe_load(p.read_text())
        a = {"folder_roots": {"t": str(tmp_path / "imgs")}, "status_flush_s": 0.1, "inspection_workers": 2}
        for k, v in (acq or {}).items():
            a[k] = {**c["acquisition"].get(k, {}), **v} if isinstance(v, dict) else v
        c["acquisition"] = {**c["acquisition"], **a}
        p.write_text(yaml.safe_dump(c))
        cfg = load_config(p)
        edge = MockInference("edge", _brightness_score, latency_s=edge_latency, name="mock-edge")
        cloud = MockInference("cloud", lambda f: 2.0 * _brightness_score(f), latency_s=cloud_latency,
                              name="mock-cloud")
        ctx = build_context(cfg, edge=edge, cloud=cloud, camera_backend_factory=camera)
        made.append(ctx)
        return ctx, create_app(ctx)
    yield make
    for ctx in made:
        ctx.close()


def post(app, path, body=None, query=""):
    return jcall(app, "POST", path, query, json.dumps(body).encode() if body is not None else b"")


def create(app, source_type="folder", config=None, start=True, **kw):
    return post(app, "/api/v1/sessions", {"source_type": source_type, "category": PARTS, "config": config or {},
                                          "start": start, **kw})


def view(app, sid):
    return jcall(app, "GET", f"/api/v1/sessions/{sid}")[1]


def wait_state(app, sid, states=("completed", "stopped", "failed"), timeout=20.0):
    return wait_until(lambda: (v := view(app, sid))["state"] in states and v, timeout)


def thread_names():
    return {t.name for t in threading.enumerate() if t.name.startswith("acq-")}


# ---------------------------------------------------------------------------------------------------- queue
def test_block_queue_applies_backpressure_and_never_exceeds_capacity():
    q = FrameQueue(2, "block")
    assert q.put("a") == (True, None) and q.put("b") == (True, None)
    done = []
    t = threading.Thread(target=lambda: done.append(q.put("c")))
    t.start()
    time.sleep(0.15)
    assert not done and len(q) == 2                       # producer waits: nothing dropped, nothing added
    assert q.get() == "a"
    t.join(2)
    assert done == [(True, None)] and len(q) == 2 and q.status()["dropped"] == 0
    st = q.status()
    assert st["backpressure_waits"] == 1 and st["backpressure_ms"] >= 100 and st["high_water"] == 2


def test_drop_policies_count_every_dropped_frame():
    q = FrameQueue(2, "drop_oldest")
    for x in "abcd":
        q.put(x)
    assert [q.get(0), q.get(0)] == ["c", "d"] and q.dropped == 2 and q.high_water == 2
    q = FrameQueue(2, "drop_newest")
    res = [q.put(x) for x in "abcd"]
    assert res[2] == (False, "c") and res[3] == (False, "d") and [q.get(0), q.get(0)] == ["a", "b"]
    assert q.dropped == 2


def test_blocked_put_is_aborted_by_cancel_and_close_wakes_consumers():
    q = FrameQueue(1, "block")
    q.put("a")
    abort = threading.Event()
    out = []
    t = threading.Thread(target=lambda: out.append(q.put("b", abort=abort)))
    t.start()
    time.sleep(0.1)
    abort.set()
    t.join(2)
    assert out == [(False, None)] and len(q) == 1
    got = []
    c = threading.Thread(target=lambda: got.append((q.get(), q.get())))
    q.close()
    c.start()
    c.join(2)
    assert got == [("a", None)]                            # drains what is left, then None
    with pytest.raises(QueueClosed):
        q.put("x")


def test_queue_memory_stays_bounded_under_a_fast_producer():
    q = FrameQueue(4, "drop_oldest")
    stop = threading.Event()
    depths = []

    def produce():
        i = 0
        while not stop.is_set():
            q.put(i)
            depths.append(len(q))
            i += 1
    t = threading.Thread(target=produce)
    t.start()
    for _ in range(50):
        q.get(0.01)
        time.sleep(0.002)
    stop.set()
    t.join(2)
    assert max(depths) <= 4 and q.dropped > 0 and q.put_count == q.get_count + q.dropped + len(q)


# ---------------------------------------------------------------------------------------------------- folder
def test_folder_roots_refuse_traversal_absolute_paths_and_escaping_symlinks(tmp_path):
    root = tmp_path / "root"
    (root / "a" / "b").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    try:
        (root / "esc").symlink_to(tmp_path / "outside")
        link = True
    except OSError:                       # Windows without Developer Mode / admin rights cannot create symlinks
        if os.name != "nt":
            raise
        link = False
    r = FolderRoots({"r": root})
    assert r.resolve("r", "a/b") == (root / "a" / "b").resolve()
    for bad, code in (("../outside", "invalid_path"), ("/etc", "invalid_path"), ("a/../../outside", "invalid_path"),
                      *((("esc", "outside_root"),) if link else ()), ("nope", "not_found")):
        with pytest.raises(FolderError) as e:
            r.resolve("r", bad)
        assert e.value.code == code, bad
    with pytest.raises(FolderError) as e:
        r.resolve("other", "")
    assert e.value.code == "unknown_root"
    b = r.browse("r", "")
    assert b["folders"] == ["a"] and b["parent"] is None          # the escaping link is not offered
    assert r.browse("r", "a/b")["parent"] == "a"


def test_listing_is_deterministic_in_every_order_and_counts_ignored_files(tmp_path):
    f = tmp_path / "f"
    f.mkdir()
    for n in ("img10.png", "img2.PNG", "img1.jpg", "x.JPEG", "y.bmp", "notes.txt", ".hidden.png", "anim.gif"):
        (f / n).write_bytes(grey_png(10))
    (f / "sub").mkdir()
    (f / "sub" / "deep.png").write_bytes(grey_png(10))
    nat = list_images(f)
    assert [n for n, _ in nat.files] == ["img1.jpg", "img2.PNG", "img10.png", "x.JPEG", "y.bmp"]
    assert nat.ignored == 3 and set(nat.ignored_examples) == {"notes.txt", ".hidden.png", "anim.gif"}
    assert [n for n, _ in list_images(f, order="name").files] == ["img1.jpg", "img10.png", "img2.PNG", "x.JPEG", "y.bmp"]
    s1, s2, s3 = (list_images(f, order="shuffle", seed=s) for s in (7, 7, 8))
    assert s1.files == s2.files and s1.sha256 == s2.sha256 and sorted(s1.files) == sorted(nat.files)
    assert s1.sha256 != nat.sha256 and (s3.files != s1.files)
    for i, n in enumerate(("img1.jpg", "y.bmp", "img10.png", "x.JPEG", "img2.PNG")):
        os.utime(f / n, (1_700_000_000 + i, 1_700_000_000 + i))
    assert [n for n, _ in list_images(f, order="mtime").files][:2] == ["img1.jpg", "y.bmp"]
    assert [n for n, _ in list_images(f, recursive=True).files] == ["img1.jpg", "img2.PNG", "img10.png", "sub/deep.png", "x.JPEG", "y.bmp"]
    with pytest.raises(FolderError):
        list_images(f, max_files=2)


def test_folder_source_reports_bad_files_and_keeps_going(tmp_path):
    f = tmp_path / "f"
    f.mkdir()
    (f / "01_ok.png").write_bytes(grey_png(20))
    good = grey_png(30)
    (f / "02_truncated.png").write_bytes(good[: len(good) // 2])
    (f / "03_empty.bmp").write_bytes(b"")
    (f / "04_text.jpg").write_text("not an image")
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (8, 8)).save(b, "GIF")
    (f / "05_gif_named.png").write_bytes(b.getvalue())
    # POSIX only: a file without read permission and a dangling symlink (Windows can express neither: chmod cannot
    # remove read access, symlinks need Developer Mode); every other case runs on both platforms
    posix = os.name == "posix"
    if posix:
        (f / "06_locked.png").write_bytes(grey_png(40))
        (f / "07_dangling.png").symlink_to(f / "missing.png")
    (f / "08_ok.jpg").write_bytes(grey_png(60, fmt="JPEG"))
    if posix:
        os.chmod(f / "06_locked.png", 0)
    try:
        listing = list_images(f)
        src = FolderSource(f, listing, interval_ms=0)
        out = []
        while (r := src.read()) is not None:
            out.append(r)
    finally:
        if posix:
            os.chmod(f / "06_locked.png", 0o644)
    kinds = [(r.name, r.reason) if isinstance(r, FrameFailure) else (r.name, "ok") for r in out]
    posix_cases = [("06_locked.png", "ok" if os.geteuid() == 0 else "unreadable"), ("07_dangling.png", "unreadable")] if posix else []
    assert kinds == [("01_ok.png", "ok"), ("02_truncated.png", "corrupt"), ("03_empty.bmp", "empty"),
                     ("04_text.jpg", "corrupt"), ("05_gif_named.png", "unsupported_format"),
                     *posix_cases, ("08_ok.jpg", "ok")]
    frames = [r for r in out if not isinstance(r, FrameFailure)]
    assert [x.seq for x in frames] == [1, 8 if posix else 6] and frames[1].ext == "jpg"   # seq = position in the listing
    assert frames[0].sha256 == hashlib.sha256((f / "01_ok.png").read_bytes()).hexdigest()


# ---------------------------------------------------------------------------------------------------- device camera
def test_device_camera_captures_detects_frozen_frames_and_reconnects():
    be = FakeCaptureBackend(level=50, fail_reads={3})
    src = DeviceCameraSource(0, backend=be, interval_ms=10, reconnect_backoff_ms=1)
    src.open()
    frames = [src.read() for _ in range(4)]
    assert [f.seq for f in frames] == [1, 2, 3, 4] and src.reconnects == 1 and be.opens == 2
    assert src.status()["state"] == "capturing" and src.frozen_frames == 0
    fz = DeviceCameraSource("/dev/video3", backend=FakeCaptureBackend(frozen=True), interval_ms=10)
    fz.open()
    for _ in range(3):
        fz.read()
    assert fz.frozen_frames == 2 and fz.status()["device"] == "/dev/video3"


def test_device_camera_fails_after_the_reconnect_attempts():
    be = FakeCaptureBackend(fail_reads={2}, failing_reopens=10)
    src = DeviceCameraSource(0, backend=be, interval_ms=10, reconnect_attempts=3, reconnect_backoff_ms=1)
    src.open()
    src.read()
    with pytest.raises(SourceFailed) as e:
        src.read()
    assert e.value.code == "disconnected" and be.opens == 4 and src.state == "failed"
    assert src.last_error["code"] == "not_found" and src.last_error["attempt"] == 3


def test_camera_device_selection_refuses_arbitrary_paths():
    assert parse_device("2") == 2 and parse_device(0) == 0 and parse_device("/dev/video10") == "/dev/video10"
    for bad in ("/etc/passwd", "../dev/video0", "/dev/video0; rm", True, -1, "cam"):
        with pytest.raises(ValueError):
            parse_device(bad)


def test_real_opencv_backend_reports_a_missing_device_on_this_machine():
    """Real OpenCV, real device path check. The workstation has no camera: only not_found can be exercised."""
    devs = list_devices()
    import glob
    assert len(devs["devices"]) == len(glob.glob("/dev/video[0-9]*"))
    if os.path.exists("/dev/video99"):
        pytest.skip("unexpected /dev/video99")
    with pytest.raises(CameraError) as e:
        OpenCVBackend().open(99)
    # Linux checks /dev/video99 before opening (not_found); on Windows OpenCV can only report that opening failed
    assert e.value.code == ("open_failed" if os.name == "nt" else "not_found")


# ---------------------------------------------------------------------------------------------------- sessions: folder
def test_folder_session_records_one_inspection_per_file_with_its_metadata(stack, tmp_path):
    files = make_images(tmp_path / "imgs" / "line", [ACC, UNC, REJ, ACC + 1, UNC + 1, REJ + 1, ACC + 2, UNC + 2])
    (tmp_path / "imgs" / "line" / "readme.txt").write_text("x")
    ctx, app = stack()
    s, v = create(app, config={"root": "t", "path": "line", "interval_ms": 5})
    assert s == 201 and v["state"] == "running" and v["config"]["files"] == 8 and v["listing"]["ignored_files"] == 1
    sid = v["session_id"]
    v = wait_state(app, sid)
    c = v["counters"]
    assert v["state"] == "completed" and v["end_reason"] == "source_exhausted"
    assert (c["captured"], c["processed"], c["read_failed"], c["dropped"], c["cancelled"]) == (8, 8, 0, 0, 0)
    assert c["outcomes"] == {"ACCEPT": 6, "REJECT": 2, "REVIEW": 0, "SYSTEM_FAILURE": 0}   # 3 of the ACCEPTs by the cloud
    assert v["accounting"]["final"] is True and v["progress"]["fraction"] == 1.0
    items = ctx.db.items(limit=100, session_id=sid)
    assert len(items) == 8 and len({i["item_id"] for i in items}) == 8
    by_name = {f.name: f for f in files}
    for it in items:
        full = ctx.db.item(it["item_id"])
        assert full["source_type"] == "folder" and full["item_ref"] == f"{sid}:{full['frame_seq']}"
        assert full["image_sha256"] == hashlib.sha256(by_name[full["filename"]].read_bytes()).hexdigest()
        assert files.index(by_name[full["filename"]]) + 1 == full["frame_seq"]
        assert full["decision"] is not None and full["actuation"] is not None and full["queue_ms"] is not None
    sm = v["summary"]
    assert sm["inspections"] == sm["decided"] == sm["actuator_commands"] == 8 and sm["unique_frame_seq"]
    assert sm["outcomes"] == c["outcomes"] and sm["routing"]["escalated"] == 3
    row = ctx.db.session(sid)
    assert row["state"] == "completed" and row["started_utc"] and row["stopped_utc"] and row["created_utc"]
    kinds = [e["kind"] for e in ctx.db.events(limit=200) if e["detail"].get("session_id") == sid]
    assert {"session_created", "session_started", "source_exhausted", "session_ended"} <= set(kinds)
    wait_until(lambda: not thread_names(), 5)


def test_corrupt_and_unsupported_files_do_not_stop_the_session(stack, tmp_path):
    d = tmp_path / "imgs" / "mixed"
    make_images(d, [ACC, REJ, UNC])
    (d / "img_1b_broken.png").write_bytes(grey_png(30)[:40])
    (d / "img_1c_empty.jpg").write_bytes(b"")
    ctx, app = stack()
    sid = create(app, config={"root": "t", "path": "mixed", "interval_ms": 0})[1]["session_id"]
    v = wait_state(app, sid)
    c = v["counters"]
    assert v["state"] == "completed" and c["processed"] == 3 and c["read_failed"] == 2 and v["failed"] == 2
    assert {(f["name"], f["reason"]) for f in v["failures"]} == {("img_1b_broken.png", "corrupt"),
                                                                  ("img_1c_empty.jpg", "empty")}
    assert v["progress"]["done"] == v["progress"]["total"] == 5


def test_pause_stops_reading_and_resume_continues(stack, tmp_path):
    make_images(tmp_path / "imgs" / "p", [ACC + i % 5 for i in range(30)])
    ctx, app = stack()
    sid = create(app, config={"root": "t", "path": "p", "interval_ms": 40})[1]["session_id"]
    wait_until(lambda: view(app, sid)["counters"]["captured"] >= 3)
    s, v = post(app, f"/api/v1/sessions/{sid}/pause")
    assert s == 200 and v["state"] == "paused"
    time.sleep(0.15)
    n0 = view(app, sid)["counters"]["captured"]
    time.sleep(0.5)
    v = view(app, sid)
    assert v["counters"]["captured"] == n0 and v["state"] == "paused"     # nothing read while paused
    assert v["counters"]["processed"] == n0                                # queued frames were still inspected
    assert post(app, f"/api/v1/sessions/{sid}/pause")[0] == 409
    assert post(app, f"/api/v1/sessions/{sid}/resume")[1]["state"] == "running"
    v = wait_state(app, sid)
    assert v["state"] == "completed" and v["counters"]["processed"] == 30 and v["active_s"] < 30 * 0.04 + 1.0


def test_folder_backpressure_waits_for_the_queue_and_drops_nothing(stack, tmp_path):
    make_images(tmp_path / "imgs" / "bp", [ACC + i % 7 for i in range(24)])
    ctx, app = stack(edge_latency=0.03)
    sid = create(app, config={"root": "t", "path": "bp", "interval_ms": 0, "queue_capacity": 2})[1]["session_id"]
    depths = []
    while (v := view(app, sid))["state"] == "running":
        depths.append(v["queue"]["depth"])
        time.sleep(0.01)
    v = wait_state(app, sid)
    q = v["queue"]
    assert v["state"] == "completed" and v["counters"]["processed"] == 24 and v["counters"]["dropped"] == 0
    assert q["policy"] == "block" and q["backpressure_waits"] > 0 and q["high_water"] <= 2 and max(depths) <= 2
    assert q["put"] == q["taken"] == 24


def test_stop_drain_inspects_queued_frames_and_cancel_lists_them(stack, tmp_path):
    make_images(tmp_path / "imgs" / "s", [ACC + i % 9 for i in range(40)])
    ctx, app = stack(edge_latency=0.04)
    sid = create(app, config={"root": "t", "path": "s", "interval_ms": 0, "queue_capacity": 4})[1]["session_id"]
    wait_until(lambda: view(app, sid)["queue"]["depth"] >= 3)
    s, v = post(app, f"/api/v1/sessions/{sid}/stop", query="mode=cancel")
    c = v["counters"]
    assert s == 200 and v["state"] == "stopped" and v["stop_mode"] == "cancel" and c["cancelled"] >= 3
    assert len(v["cancelled_names"]) == c["cancelled"] and v["accounting"]["final"] is True
    assert c["captured"] == c["processed"] + c["cancelled"] and ctx.db.count_items(session_id=sid) == c["processed"]
    assert v["progress"]["read"] < 40
    sid2 = create(app, config={"root": "t", "path": "s", "interval_ms": 0, "queue_capacity": 4})[1]["session_id"]
    wait_until(lambda: view(app, sid2)["queue"]["depth"] >= 3)
    v = post(app, f"/api/v1/sessions/{sid2}/stop")[1]
    c = v["counters"]
    assert v["state"] == "stopped" and c["cancelled"] == 0 and c["processed"] == c["captured"] > 0
    assert ctx.db.count_items(session_id=sid2) == c["processed"]
    wait_until(lambda: not thread_names(), 5)


def test_replay_repeats_the_same_sequence_with_new_inspections(stack, tmp_path):
    make_images(tmp_path / "imgs" / "r", [ACC, UNC, REJ, ACC + 3, UNC + 3])
    ctx, app = stack()
    v1 = create(app, config={"root": "t", "path": "r", "interval_ms": 0, "order": "shuffle", "seed": 3})[1]
    v1 = wait_state(app, v1["session_id"])
    s, v2 = post(app, f"/api/v1/sessions/{v1['session_id']}/replay")
    assert s == 201 and v2["replay_of"] == v1["session_id"] and v2["config"]["seed"] == 3
    v2 = wait_state(app, v2["session_id"])
    assert v2["config"]["listing_sha256"] == v1["config"]["listing_sha256"]

    def seq(sid):
        return [(i["frame_seq"], i["filename"], i["item_id"]) for i in sorted(ctx.db.items(limit=50, session_id=sid),
                                                                             key=lambda x: x["seq"])]
    a, b = seq(v1["session_id"]), seq(v2["session_id"])
    assert sorted(x[:2] for x in a) == sorted(x[:2] for x in b) and not {x[2] for x in a} & {x[2] for x in b}
    assert v2["counters"]["outcomes"] == v1["counters"]["outcomes"]
    s, _ = post(app, f"/api/v1/sessions/{v1['session_id']}/replay")      # replay of a replay is a new session
    assert s == 201


# ---------------------------------------------------------------------------------------------------- one source at a time
def test_only_one_active_session_and_switching_stops_the_previous_one(stack, tmp_path):
    make_images(tmp_path / "imgs" / "x", [ACC] * 3)
    ctx, app = stack()
    s, b = create(app, "browser_camera")
    assert s == 201 and b["state"] == "running"
    s, e = create(app, config={"root": "t", "path": "x"})
    assert s == 409 and e["error"]["code"] == "source_busy" and e["error"]["detail"]["active_session_id"] == b["session_id"]
    s, f = create(app, config={"root": "t", "path": "x", "interval_ms": 0}, replace_active=True)
    assert s == 201 and f["state"] == "running"
    old = view(app, b["session_id"])
    assert old["state"] == "stopped" and old["end_reason"] == "replaced_by_new_session"
    s, e = jcall(app, "POST", "/api/v1/ingest/frames", f"session_id={b['session_id']}", grey_png(20))
    assert s == 409 and e["error"]["code"] == "session_not_running"
    assert jcall(app, "GET", "/api/v1/sessions/current")[1]["session"]["session_id"] == f["session_id"]
    wait_state(app, f["session_id"])
    assert jcall(app, "GET", "/api/v1/sessions/current")[1]["session"] is None


def test_lifecycle_errors_are_explicit(stack, tmp_path):
    make_images(tmp_path / "imgs" / "y", [ACC] * 2)
    (tmp_path / "imgs" / "empty").mkdir()
    ctx, app = stack()
    s, v = create(app, config={"root": "t", "path": "y"}, start=False)
    sid = v["session_id"]
    assert s == 201 and v["state"] == "created" and v["started_utc"] is None
    assert post(app, f"/api/v1/sessions/{sid}/pause")[1]["error"]["code"] == "invalid_transition"
    assert post(app, f"/api/v1/sessions/{sid}/resume")[0] == 409
    s, v = post(app, f"/api/v1/sessions/{sid}/stop")
    assert v["state"] == "stopped" and ctx.db.session(sid)["started_utc"] is None
    assert post(app, f"/api/v1/sessions/{sid}/start")[0] == 409
    assert post(app, "/api/v1/sessions/00000000-0000-4000-8000-000000000000/start")[0] == 404
    assert post(app, "/api/v1/sessions/not-a-uuid/start")[0] == 400
    assert post(app, f"/api/v1/sessions/{sid}/stop", query="mode=later")[1]["error"]["code"] == "invalid_stop_mode"
    for cfg, code in (({"root": "t", "path": "y", "colour": 1}, "invalid_config"),
                      ({"root": "nope"}, "unknown_root"), ({"root": "t", "path": "../.."}, "invalid_path"),
                      ({"root": "t", "path": "empty"}, "empty_folder"), ({"root": "t", "path": "zz"}, "not_found"),
                      ({"root": "t", "path": "y", "queue_capacity": 65}, "invalid_config"),
                      ({"root": "t", "path": "y", "speed": 0}, "invalid_config")):
        s, e = create(app, config=cfg)
        assert s in (404, 422) and e["error"]["code"] == code, (cfg, e)
    s, e = post(app, "/api/v1/sessions", {"source_type": "tape", "category": PARTS})
    assert s == 422 and e["error"]["code"] == "invalid_config"
    s, e = post(app, "/api/v1/sessions", {"source_type": "folder", "category": "Sim/CL/Box", "config": {"root": "t"}})
    assert s == 422 and e["error"]["code"] == "unknown_category"
    s, _, b = call(app, "POST", "/api/v1/sessions", body=b"{not json")
    assert s == 400 and json.loads(b)["error"]["code"] == "invalid_json"
    assert ctx.acquisition.manager.active() is None


# ---------------------------------------------------------------------------------------------------- device camera via the API
def test_device_camera_session_captures_and_drops_when_inspection_lags(stack):
    """Slow cloud (0.3 s per escalated frame) must not freeze capture: frames keep being captured at the interval,
    the queue stays bounded, excess frames are dropped and counted, and every frame is accounted for."""
    ctx, app = stack(cloud_latency=0.3, camera=lambda: FakeCaptureBackend(level=UNC), cloud_timeout_ms=1000,
                     deadline_ms=3000)
    s, v = create(app, "device_camera", {"device": 0, "interval_ms": 50, "queue_capacity": 2})
    assert s == 201 and v["source"]["state"] == "capturing" and v["config"]["device"] == "/dev/video0"
    sid = v["session_id"]
    time.sleep(1.5)
    mid = view(app, sid)
    assert mid["counters"]["captured"] >= 20                              # ~ every 50 ms despite 0.3 s inspections
    assert mid["counters"]["processed"] < mid["counters"]["captured"] / 2 and mid["queue"]["depth"] <= 2
    v = post(app, f"/api/v1/sessions/{sid}/stop")[1]
    c = v["counters"]
    assert v["state"] == "stopped" and c["dropped"] > 0 and v["queue"]["high_water"] <= 2
    assert c["captured"] == c["processed"] + c["dropped"] + c["cancelled"] and v["accounting"]["final"]
    assert len(v["dropped_examples"]) > 0 and v["dropped_examples"][0].startswith("/dev/video0#")
    assert ctx.db.count_items(session_id=sid) == c["processed"]
    assert all(i["outcome"] == "ACCEPT" and i["source"] == "cloud" for i in ctx.db.items(limit=100, session_id=sid))


@pytest.mark.parametrize("err", ["not_found", "permission_denied", "open_failed"])
def test_device_camera_open_failures_fail_the_session_with_the_cause(stack, err):
    ctx, app = stack(camera=lambda: FakeCaptureBackend(open_error=err))
    s, e = create(app, "device_camera", {"device": "/dev/video4"})
    assert s == 503 and e["error"]["code"] == "source_unavailable" and e["error"]["detail"]["source_error"] == err
    v = view(app, e["error"]["detail"]["session_id"])
    assert v["state"] == "failed" and v["end_reason"] == f"source_open_failed:{err}" and v["error"]["code"] == err
    assert ctx.acquisition.manager.active() is None


def test_device_camera_disconnection_ends_the_session_as_failed(stack):
    ctx, app = stack(camera=lambda: FakeCaptureBackend(level=ACC, fail_reads={5}, failing_reopens=10),
                     acq={"device_camera": {"reconnect_attempts": 2, "reconnect_backoff_ms": 10}})
    sid = create(app, "device_camera", {"interval_ms": 50})[1]["session_id"]
    v = wait_state(app, sid, timeout=10)
    assert v["state"] == "failed" and v["end_reason"] == "source_failed:disconnected"
    assert v["counters"]["processed"] == v["counters"]["captured"] == 4 and v["accounting"]["final"]
    assert v["source"]["state"] == "failed" and v["error"]["code"] == "disconnected"


# ---------------------------------------------------------------------------------------------------- browser camera
def ingest(app, sid, data, **q):
    qs = "&".join([f"session_id={sid}"] + [f"{k}={v}" for k, v in q.items()])
    return jcall(app, "POST", "/api/v1/ingest/frames", qs, data)


def test_browser_camera_ingest_validates_counts_and_respects_the_session_state(stack, tmp_path):
    ctx, app = stack(edge_latency=0.15, acq={"browser_camera": {"queue_capacity": 2}})
    make_images(tmp_path / "imgs" / "z", [ACC])
    sid = create(app, "browser_camera", {"interval_ms": 500, "device_label": "Integrated Camera"})[1]["session_id"]
    s, r = ingest(app, sid, grey_png(ACC), client_seq=1, client_skipped=0)
    assert s == 202 and r["accepted"] and r["seq"] == 1 and r["item_ref"] == f"{sid}:1"
    s, e = ingest(app, sid, b"garbage")
    assert s == 415 and e["error"]["code"] == "invalid_image"
    for i in range(8):                                       # faster than inspection (0.15 s each): queue of 2 overflows
        assert ingest(app, sid, grey_png(ACC + i), client_seq=i + 2, client_skipped=3)[0] == 202
    assert post(app, f"/api/v1/sessions/{sid}/pause")[1]["state"] == "paused"
    s, e = ingest(app, sid, grey_png(ACC))
    assert s == 409 and e["error"]["code"] == "session_not_running" and e["error"]["detail"]["state"] == "paused"
    post(app, f"/api/v1/sessions/{sid}/resume")
    big = b"\xff" * (6 * 1024 * 1024)
    assert ingest(app, sid, big)[0] == 413
    v = post(app, f"/api/v1/sessions/{sid}/stop")[1]
    c = v["counters"]
    assert v["state"] == "stopped" and c["captured"] == 9 and c["read_failed"] == 1 and c["dropped"] > 0
    assert c["ingest_refused"] == 1 and c["client_skipped"] == 3 and c["captured"] == c["processed"] + c["dropped"]
    assert v["accounting"]["final"] and v["source"]["device_label"] == "Integrated Camera"
    items = ctx.db.items(limit=50, session_id=sid)
    assert len(items) == c["processed"] and all(i["source_type"] == "browser_camera" for i in items)
    assert ingest(app, sid, grey_png(ACC))[0] == 409
    fs = create(app, config={"root": "t", "path": "z", "interval_ms": 1000})[1]["session_id"]
    assert ingest(app, fs, grey_png(ACC))[1]["error"]["code"] == "wrong_source"
    assert ingest(app, "00000000-0000-4000-8000-000000000000", grey_png(ACC))[0] == 404


def test_browser_reported_disconnection_and_idle_timeout_end_the_session(stack):
    ctx, app = stack(acq={"browser_camera": {"idle_timeout_s": 0.6}})
    sid = create(app, "browser_camera")[1]["session_id"]
    ingest(app, sid, grey_png(ACC))
    s, v = post(app, f"/api/v1/sessions/{sid}/source-error", {"code": "disconnected", "message": "track ended"})
    assert s == 200 and v["state"] == "failed" and v["end_reason"] == "source_failed:disconnected"
    assert v["error"]["reported_by"] == "browser" and v["counters"]["processed"] == 1
    sid = create(app, "browser_camera")[1]["session_id"]
    v = wait_state(app, sid, timeout=5)
    assert v["state"] == "stopped" and v["end_reason"] == "client_idle_timeout"
    fs_err = post(app, f"/api/v1/sessions/{sid}/source-error", {"code": "x"})
    assert fs_err[0] == 409


# ---------------------------------------------------------------------------------------------------- isolation, API, persistence
def test_api_uploads_during_a_session_are_not_mixed_with_session_frames(stack, tmp_path):
    make_images(tmp_path / "imgs" / "m", [ACC + i % 6 for i in range(20)])
    ctx, app = stack(edge_latency=0.005)
    sid = create(app, config={"root": "t", "path": "m", "interval_ms": 5})[1]["session_id"]
    errors = []

    def upload(i):
        s, b = jcall(app, "POST", "/api/v1/inspections", f"category={PARTS}&filename=api_{i}.png&item_ref=api-{i}",
                     grey_png(ACC + i))
        if s != 201:
            errors.append(s)
    ts = [threading.Thread(target=upload, args=(i,)) for i in range(16)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    wait_state(app, sid)
    assert not errors
    sess = ctx.db.items(limit=100, session_id=sid)
    api = ctx.db.items(limit=100, source_type="api_upload")
    assert len(sess) == 20 and len(api) == 16
    assert all(i["filename"].startswith("img_") for i in sess) and all(i["session_id"] is None for i in api)
    assert ctx.db.stats()["items"] == 36 and ctx.db.stats()["undecided"] == 0


def test_source_discovery_and_status_endpoints_report_live_values(stack, tmp_path):
    make_images(tmp_path / "imgs" / "d" / "inner", [ACC])
    ctx, app = stack()
    s, t = jcall(app, "GET", "/api/v1/sources/types")
    by = {x["source_type"]: x for x in t["source_types"]}
    assert s == 200 and set(by) == {"folder", "device_camera", "browser_camera"} and t["inspectable_categories"] == [PARTS]
    assert by["folder"]["queue_policy"] == "block" and by["device_camera"]["queue_policy"] == "drop_oldest"
    assert by["device_camera"]["verified_on_hardware"] is False and by["browser_camera"]["verified_on_hardware"] is False
    s, d = jcall(app, "GET", "/api/v1/sources/devices")
    assert s == 200 and d["backend_machine"] == list_devices()
    s, r = jcall(app, "GET", "/api/v1/sources/folders")
    assert {x["root"] for x in r["roots"]} >= {"t"}
    s, b = jcall(app, "GET", "/api/v1/sources/folders", "root=t&path=d")
    assert (s, b["folders"], b["images"], b["parent"]) == (200, ["inner"], 0, "")
    assert jcall(app, "GET", "/api/v1/sources/folders", "root=t&path=../..")[0] == 422
    sid = create(app, "browser_camera")[1]["session_id"]
    st = jcall(app, "GET", "/api/v1/acquisition/status")[1]
    assert st["active_session"]["session_id"] == sid and st["active_session"]["queue"]["capacity"] == 4
    sys_ = jcall(app, "GET", "/api/v1/system/status")[1]
    assert sys_["acquisition"]["active_session"]["state"] == "running"
    lst = jcall(app, "GET", "/api/v1/sessions")[1]
    assert lst["total"] == 1 and lst["sessions"][0]["session_id"] == sid
    dumps = json.dumps([t, d, r, b, st, sys_, lst, view(app, sid)])
    assert str(tmp_path) not in dumps                     # folders are named by root + relative path only


def test_acquisition_page_is_served_with_a_restrictive_content_security_policy(stack):
    """The 6.3 page is now the dashboard's Live page (Phase 6.4): /acquisition redirects there; the shell keeps the
    strict CSP (no inline script or style) and every module it loads is served with its media type."""
    import re
    from pathlib import Path
    ctx, app = stack()
    s, h, _ = call(app, "GET", "/acquisition")
    assert s == 307 and h["location"] == "/app/#/live"
    s, h, b = call(app, "GET", "/app/")
    assert s == 200 and b"/static/js/app.js" in b and "script-src 'self'" in h["content-security-policy"]
    assert "style-src 'self'" in h["content-security-policy"] and "object-src 'none'" in h["content-security-policy"]
    assert b"<script>" not in b and b" style=" not in b                       # no inline script or style
    static = Path(__file__).parents[1] / "src" / "piad_ec" / "app" / "static"
    js = sorted(p.relative_to(static).as_posix() for p in (static / "js").glob("*.js"))
    imported = set()
    for f in js:
        imported |= set(re.findall(r'from "\./([a-z_]+\.js)"', (static / f).read_text()))
        imported |= set(re.findall(r'import\("\./([a-z_]+\.js)"\)', (static / f).read_text()))
    assert {f"js/{x}" for x in imported} <= set(js) and len(imported) >= 10
    for name, ctype in [(f, "text/javascript") for f in js] + [("css/app.css", "text/css")]:
        s, h, body = call(app, "GET", f"/static/{name}")
        assert s == 200 and h["content-type"].startswith(ctype), name
        if name.endswith(".js"):
            assert b"innerHTML = " not in body or name in ("js/acquire.js", "js/live.js")   # static templates only
    assert call(app, "GET", "/static/index.html")[0] == 404
    assert call(app, "GET", "/static/..%2Fapi.py")[0] == 404 and call(app, "GET", "/static/js/../../api.py")[0] == 404
    s, h, b = call(app, "GET", "/", headers=[("Accept", "text/html")])
    assert s == 307 and h["location"] == "/app/"
    s, b = jcall(app, "GET", "/")
    assert s == 200 and b["dashboard"] == "/app/"


def test_backend_shutdown_stops_the_active_session_and_restart_marks_leftovers(tmp_path, stack):
    make_images(tmp_path / "imgs" / "q", [ACC + i for i in range(30)])
    ctx, app = stack(edge_latency=0.02)
    sid = create(app, config={"root": "t", "path": "q", "interval_ms": 20})[1]["session_id"]
    wait_until(lambda: view(app, sid)["counters"]["processed"] >= 2)
    ctx.close()
    row = InspectionDB(ctx.store.db_path).session(sid)
    assert row["state"] == "stopped" and row["end_reason"] == "backend_shutdown"
    assert not thread_names()
    db = InspectionDB(ctx.store.db_path)                   # simulate a crash: a session left 'running'
    ghost = db.create_session(source_type="browser_camera", category_key=PARTS, policy_id="p", config={})
    db.update_session(ghost, state="running", started=True)
    db.close()
    ctx2, app2 = stack()
    assert ctx2.store.db_path == ctx.store.db_path
    v = view(app2, ghost)
    assert v["state"] == "interrupted" and v["stopped_utc"] and "restarted" in v["end_reason"]
    assert ghost in jcall(app2, "GET", "/api/v1/acquisition/status")[1]["interrupted_at_startup"]
    assert view(app2, sid)["state"] == "stopped"           # cleanly stopped sessions are untouched


def test_schema_v4_database_is_migrated_to_v5_keeping_sessions_and_items(tmp_path):
    from piad_ec.service import db as D
    p = tmp_path / "v4.sqlite"
    con = sqlite3.connect(p, isolation_level=None)
    v4_sessions = ("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, source_type TEXT NOT NULL, category_key TEXT, "
                   "policy_id TEXT, config_json TEXT NOT NULL, state TEXT NOT NULL, started_utc TEXT NOT NULL, "
                   "stopped_utc TEXT, counters_json TEXT NOT NULL DEFAULT '{}');")
    schema = D.SCHEMA_SQL.replace(D._SESSIONS_V5.strip(), v4_sessions).replace("  thumb_ref TEXT,\n  queue_ms REAL\n",
                                                                               "  thumb_ref TEXT\n")
    schema = schema.replace("CREATE INDEX IF NOT EXISTS sessions_created ON sessions(created_utc);\n", "")
    con.executescript(schema)
    con.execute("INSERT INTO meta VALUES ('schema_version', '4')")
    con.execute("INSERT INTO sessions VALUES ('s1', 'folder', 'c', 'p', '{}', 'stopped', '2026-11-01T00:00:00', NULL, '{}')")
    con.execute("INSERT INTO items (item_id, created_utc, category_key, session_id) VALUES ('i1', 't', 'c', 's1')")
    con.close()
    db = InspectionDB(p)
    assert db.schema_version() == 5 and (tmp_path / "v4.sqlite.v4.bak").exists()
    s = db.session("s1")
    assert s["created_utc"] == s["started_utc"] == "2026-11-01T00:00:00" and s["end_reason"] is None
    assert db.item("i1")["session_id"] == "s1" and db.item("i1")["queue_ms"] is None
    sid = db.create_session(source_type="folder", category_key="c", policy_id="p", config={})
    assert db.session(sid)["started_utc"] is None
    fk = db._rows("PRAGMA foreign_keys")[0]
    assert list(fk.values()) == [1]
    db.close()


# ---------------------------------------------------------------------------------------------------- memory bounds
def test_gpu_calls_from_any_thread_run_on_one_long_lived_thread():
    """Per-thread CUDA state is not released when a thread exits: every GPU call must run on the same thread."""
    from piad_ec.inference.gpu_thread import GpuThread
    g = GpuThread("test-gpu")
    seen, errors = set(), []

    def call(i):
        try:
            seen.add(g.run(lambda: threading.get_ident()))
            with pytest.raises(ZeroDivisionError):
                g.run(lambda: 1 / 0)                       # exceptions reach the caller
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    for batch in range(5):                                  # short-lived caller threads, like per-session workers
        ts = [threading.Thread(target=call, args=(i,)) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    assert not errors and seen == {g.ident} and g.calls == 40
    assert g.run(lambda: g.run(lambda: 7)) == 7            # re-entrant from the GPU thread itself
    r, wait = g.run_timed(lambda: 1)
    assert r == 1 and wait >= 0


def test_decision_ledger_window_is_bounded():
    from piad_ec.inference.ledger import DecisionLedger
    led = DecisionLedger(max_entries=3, max_late_results=2)
    for i in range(10):
        led.finalize(f"i{i}", "accept", "edge", (), "t")
    assert len(led._final) == 3 and led.evicted == 7 and led.is_final("i9") and not led.is_final("i0")
    for _ in range(5):
        led.offer_result({"image_id": "i9", "request_id": "r", "role": "cloud"}, "t")
    assert len(led.late_results) == 2


@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_an_ended_session_is_fully_recorded_before_it_is_shown_as_ended(stack, tmp_path):
    """Phase 6.6 fix: the end state used to be published before the final records were written, so a caller that
    saw 'completed' and shut the backend down could close the database under the supervisor (thread exception, final
    session state possibly missing)."""
    make_images(tmp_path / "imgs" / "e", [ACC, REJ, UNC])
    for k in range(5):
        ctx, app = stack(instance=f"end{k}")
        sid = create(app, config={"root": "t", "path": "e", "interval_ms": 0})[1]["session_id"]
        wait_until(lambda: ctx.acquisition.manager.view(sid)["state"] == "completed", 10, poll=0.001)
        row = ctx.db.session(sid)                                    # read at the instant the end is visible
        assert row["state"] == "completed" and row["stopped_utc"] and row["counters"]["summary"]["inspections"] == 3
        snaps = [e for e in ctx.db.events_of_kind("acquisition_snapshot") if e["detail"]["session_id"] == sid]
        assert snaps and snaps[-1]["detail"]["captured"] == 3
        ctx.close()                                                  # immediately: no supervisor still writing
        assert not [t for t in threading.enumerate() if t.name.startswith("acq-sup")]

"""Phase 6.4 dashboard: live-update stream (SSE), its replay and shutdown behaviour, new status fields, and the pages
in headless Chrome against the backend served by Uvicorn (mock models; real HTTP, real threads)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.request

import pytest
import yaml

from app_helpers import (ACCEPT_IMG, PARTS, REJECT_IMG, UNCERTAIN_IMG, Served, StubInferenceService, grey_png, jcall,
                         make_images, wait_until, write_config)
from piad_ec.app import services as S
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import build_context
from piad_ec.app.events import EventBus
from piad_ec.tools.headless_chrome import HeadlessChrome, find_chrome

chrome_only = pytest.mark.skipif(find_chrome() is None, reason="Chrome not installed")


@pytest.fixture
def made(tmp_path):
    ctxs = []

    def make(instance="dash", **cfg_kw):
        make_images(tmp_path / "imgs" / "line", [20, 50, 128, 21, 51, 129, 22, 52, 23, 53, 130, 24])
        p = write_config(tmp_path, instance=instance, **cfg_kw)
        c = yaml.safe_load(p.read_text())
        c["acquisition"].update(folder_roots={"t": str(tmp_path / "imgs")}, status_flush_s=0.2)
        p.write_text(yaml.safe_dump(c))
        ctx = build_context(load_config(p))
        ctxs.append(ctx)
        return ctx, create_app(ctx)
    yield make
    for c in ctxs:
        c.close()


def upload(ctx, img, name):
    return S.process_image(ctx, img, category_key=PARTS, filename=name)[0]


class SSE:
    """Minimal Server-Sent-Events reader over urllib (one connection)."""

    def __init__(self, url, last_id=None, timeout=5.0):
        req = urllib.request.Request(url, headers={"Accept": "text/event-stream",
                                                   **({"Last-Event-ID": str(last_id)} if last_id is not None else {})})
        self.resp = urllib.request.urlopen(req, timeout=timeout)
        self.events = []
        self.closed = False
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        ev = {}
        try:
            for raw in self.resp:
                line = raw.decode().rstrip("\n")
                if not line:
                    if "event" in ev:
                        self.events.append(ev)
                    ev = {}
                elif line.startswith(":"):
                    continue
                else:
                    k, _, v = line.partition(": ")
                    ev[k] = json.loads(v) if k == "data" else v
        except Exception:  # noqa: BLE001 - connection closed
            pass
        self.closed = True

    def of(self, kind):
        return [e for e in self.events if e["event"] == kind]

    def close(self):
        self.resp.close()


# ---------------------------------------------------------------------------------------------------- event bus
def test_event_bus_delivers_across_threads_and_flags_slow_subscribers():
    async def run():
        bus = EventBus(max_queue=3)
        sub = bus.subscribe(asyncio.get_running_loop())
        ts = [threading.Thread(target=bus.publish, args=("inspection", {"i": i}, i)) for i in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        await asyncio.sleep(0.05)
        got = []
        while not sub.queue.empty():
            got.append(sub.queue.get_nowait().data["i"])
        assert len(got) == 3 and sub.overflow                 # bounded: the rest is flagged for a resync
        bus.unsubscribe(sub)
        assert bus.subscribers == 0 and bus.published == 5
    asyncio.run(run())


def test_inspection_rows_carry_their_decision_sequence(made):
    ctx, app = made()
    ids = [upload(ctx, img, f"x{i}.png") for i, img in enumerate((ACCEPT_IMG, UNCERTAIN_IMG, REJECT_IMG))]
    rows = ctx.db.decided_after(0)
    assert [r["item_id"] for r in rows] == ids and [r["decision_seq"] for r in rows] == [1, 2, 3]
    assert ctx.db.latest_decision_seq() == 3 and ctx.db.decided_after(2)[0]["item_id"] == ids[2]
    s, lst = jcall(app, "GET", "/api/v1/inspections")
    assert {r["decision_seq"] for r in lst["items"]} == {1, 2, 3}


def test_publishing_never_breaks_the_pipeline(made, monkeypatch):
    ctx, app = made()

    def boom(*a, **k):
        raise RuntimeError("bus down")
    monkeypatch.setattr(ctx.events, "publish", boom)
    iid = upload(ctx, ACCEPT_IMG, "a.png")
    assert ctx.db.decision(iid)["outcome"] == "ACCEPT"


# ---------------------------------------------------------------------------------------------------- live stream over HTTP
def test_live_stream_sends_inspections_and_session_updates(made):
    ctx, app = made()
    with Served(app) as srv:
        st = SSE(f"{srv.url}/api/v1/events")
        wait_until(lambda: st.of("hello"), 5)
        assert st.of("hello")[0]["data"]["latest_decision_seq"] == 0
        iid = upload(ctx, UNCERTAIN_IMG, "u.png")
        ev = wait_until(lambda: st.of("inspection"), 5)[0]
        assert ev["id"] == "1" and ev["data"]["item_id"] == iid and ev["data"]["outcome"] == "ACCEPT"
        assert ev["data"]["escalated"] is True and ev["data"]["cloud_score"] is not None
        s, v = jcall(app, "POST", "/api/v1/sessions", body=json.dumps(
            {"source_type": "folder", "category": PARTS, "config": {"root": "t", "path": "line", "interval_ms": 0}, "start": True}).encode())
        sid = v["session_id"]
        wait_until(lambda: any(e["data"]["state"] == "completed" for e in st.of("session") if e["data"]["session_id"] == sid), 15)
        states = [e["data"]["state"] for e in st.of("session") if e["data"]["session_id"] == sid]
        assert states[0] in ("created", "running") and states[-1] == "completed"
        wait_until(lambda: len(st.of("inspection")) == 13, 5)
        ids = [e["data"]["item_id"] for e in st.of("inspection")]
        assert len(set(ids)) == 13 and [int(e["id"]) for e in st.of("inspection")] == list(range(1, 14))
        st.close()


def test_reconnecting_client_gets_exactly_the_missed_decisions(made):
    ctx, app = made()
    with Served(app) as srv:
        first = [upload(ctx, ACCEPT_IMG, f"a{i}.png") for i in range(3)]
        st = SSE(f"{srv.url}/api/v1/events", last_id=1)              # client saw decision 1 before the outage
        wait_until(lambda: len(st.of("inspection")) == 2, 5)
        late = upload(ctx, REJECT_IMG, "r.png")
        wait_until(lambda: len(st.of("inspection")) == 3, 5)
        time.sleep(0.3)
        got = [e["data"]["item_id"] for e in st.of("inspection")]
        assert got == first[1:] + [late] and len(set(got)) == 3           # replayed in order, then live, no repeat
        st.close()
        q = SSE(f"{srv.url}/api/v1/events?since=3")                       # fresh EventSource after a long outage
        wait_until(lambda: q.of("inspection"), 5)
        time.sleep(0.2)
        assert [e["data"]["item_id"] for e in q.of("inspection")] == [late]
        q.close()


def test_server_shutdown_ends_open_streams_at_once(made):
    ctx, app = made()
    srv = Served(app).__enter__()
    streams = [SSE(f"{srv.url}/api/v1/events") for _ in range(3)]
    wait_until(lambda: all(s.of("hello") for s in streams), 5)
    t0 = time.monotonic()
    srv.stop()
    assert time.monotonic() - t0 < 3.0 and not srv.thread.is_alive()       # graceful timeout would be 5 s
    wait_until(lambda: all(s.closed for s in streams), 3)


def test_system_status_reports_gpu_cloud_service_and_live_update_figures(made):
    with StubInferenceService(scale=6.0) as stub:                         # the stub has no /v1/status
        ctx, app = made(cloud="http", cloud_url=stub.url)
        s, st = jcall(app, "GET", "/api/v1/system/status")
        assert s == 200 and st["cloud"]["reachable"] is True and st["cloud"]["service_status"]["available"] is False
        assert st["gpu"]["cloud_service"] == {"available": False, "error": "HTTP 404"}
        g = st["gpu"]["backend_process"]
        assert set(g) == {"devices", "process", "torch"} and "available" in g["devices"]
        if g["devices"]["available"]:
            assert g["devices"]["source"] == "nvidia-smi" and g["devices"]["gpus"][0]["memory_total_mib"] > 0
        assert st["live_updates"] == {"subscribers": 0, "published": st["live_updates"]["published"]}
        assert "url" not in json.dumps(st["cloud"]).lower() or stub.url not in json.dumps(st)


def test_category_statistics_honour_the_time_range(made):
    ctx, app = made()
    upload(ctx, REJECT_IMG, "r.png")
    s, all_ = jcall(app, "GET", "/api/v1/stats/categories")
    s, none = jcall(app, "GET", "/api/v1/stats/categories", "since=2999-01-01T00:00:00Z")
    assert next(c for c in all_["categories"] if c["category_key"] == PARTS)["total"] == 1
    assert next(c for c in none["categories"] if c["category_key"] == PARTS)["total"] == 0


# ---------------------------------------------------------------------------------------------------- pages (headless Chrome)
def js_errors(c):
    return [e["params"] for e in c.events if e.get("method") == "Runtime.exceptionThrown"]


def open_page(c, url, route):
    c.open(f"{url}/app/#/{route}")
    c.wait_for("document.getElementById('chip-live').dataset.state === 'live'", timeout=20)


@chrome_only
def test_every_page_renders_without_script_errors(made):
    ctx, app = made()
    with Served(app) as srv, HeadlessChrome() as c:
        open_page(c, srv.url, "live")
        for route, title, probe in (("live", "Live inspection", "cur-body"), ("overview", "Production overview", "ov-range"),
                                    ("history", "Inspection history", "hist-body"), ("system", "System health", "sys-backend"),
                                    ("assistant", "Assistant", "assistant")):
            c.eval(f"location.hash = '#/{route}'")
            c.wait_for(f"document.getElementById('page-title').textContent === {json.dumps(title)} && !!document.getElementById('{probe}')")
            assert c.eval(f"document.querySelector('#nav a.active').dataset.route") == route
        # Phase 6.6: a real assistant; nothing is pre-filled or fabricated (empty thread until a question is asked)
        c.wait_for("document.getElementById('assistant-empty') !== null")
        assert c.eval("document.querySelectorAll('#assistant-thread .a-card').length") == 0
        assert c.text("assistant-state") == "rule-based · offline"
        assert not js_errors(c)


@chrome_only
def test_overview_shows_an_empty_state_then_database_statistics_that_follow_live_updates(made):
    ctx, app = made()
    with Served(app) as srv, HeadlessChrome() as c:
        open_page(c, srv.url, "overview")
        c.wait_for("document.querySelector('#ov-body .empty') !== null")
        assert "No inspections" in c.eval("document.querySelector('#ov-body .empty').textContent")
        for i, img in enumerate((ACCEPT_IMG, ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG)):
            upload(ctx, img, f"i{i}.png")
        c.wait_for("document.getElementById('ov-total') && document.getElementById('ov-total').textContent === '4'", timeout=15)
        o = jcall(app, "GET", "/api/v1/stats/overview")[1]
        assert c.eval("document.querySelector('#ov-REJECT .value').textContent") == str(o["outcomes"]["REJECT"]) == "1"
        assert c.eval("document.querySelector('#ov-ACCEPT .value').textContent") == "3"
        assert c.eval("document.querySelector('#ov-defect-rate .value').textContent") == "25.0 %"
        assert c.eval("document.querySelector('#ov-escalated .value').textContent") == str(o["routing"]["escalated"])
        assert c.eval("document.querySelectorAll('#ov-trend svg path, #ov-trend svg rect[class^=seg]').length") >= 1
        assert c.eval("document.querySelector('#ov-categories tbody tr td').textContent") == PARTS
        assert not js_errors(c)


@chrome_only
def test_history_filters_search_and_detail_navigation(made):
    ctx, app = made()
    ids = {}
    for i, (img, name) in enumerate(((ACCEPT_IMG, "a.png"), (REJECT_IMG, "r.png"), (UNCERTAIN_IMG, "u.png"),
                                     (grey_png(129), "r2.png"))):
        ids[name] = upload(ctx, img, name)
    with Served(app) as srv, HeadlessChrome() as c:
        open_page(c, srv.url, "history")
        c.wait_for("document.querySelectorAll('#hist-body tr.link').length === 4")
        c.set_value("f-outcome", "REJECT")
        c.click("f-apply")
        c.wait_for("document.querySelectorAll('#hist-body tr.link').length === 2")
        assert c.eval("location.hash").startswith("#/history?outcome=REJECT")
        c.set_value("f-outcome", "")
        c.set_value("f-route", "cloud")
        c.click("f-apply")
        c.wait_for("document.querySelectorAll('#hist-body tr.link').length === 1")
        assert c.eval("document.querySelector('#hist-body tr.link').dataset.item") == ids["u.png"]
        c.set_value("f-route", "")
        c.eval(f"document.getElementById('f-q').value = {json.dumps(ids['a.png'][:8])}")
        c.click("f-apply")
        c.wait_for("document.querySelectorAll('#hist-body tr.link').length === 1 && "
                   f"document.querySelector('#hist-body tr.link').dataset.item === {json.dumps(ids['a.png'])}")
        c.eval("document.querySelector('#hist-body tr.link').click()")
        c.wait_for(f"document.getElementById('det-id') && document.getElementById('det-id').textContent === {json.dumps(ids['a.png'])}")
        assert "ACCEPT" in c.text("det-outcome")
        c.wait_for("document.getElementById('det-image').naturalWidth > 0", timeout=10)
        assert "confident-normal" in c.text("det-reason") and c.eval("!!document.getElementById('det-actuation')")
        c.eval("history.back()")
        c.wait_for("!!document.getElementById('f-reset') && document.querySelectorAll('#hist-body tr.link').length >= 1")
        c.click("f-reset")
        c.wait_for("document.querySelectorAll('#hist-body tr.link').length === 4")
        upload(ctx, ACCEPT_IMG, "new.png")                                   # live: announced, not inserted
        c.wait_for("!document.getElementById('hist-new').classList.contains('hidden')")
        assert c.eval("document.querySelectorAll('#hist-body tr.link').length") == 4
        c.click("hist-refresh")
        c.wait_for("document.querySelectorAll('#hist-body tr.link').length === 5")
        rows = c.eval("[...document.querySelectorAll('#hist-body tr.link')].map(r => r.dataset.item)")
        assert len(set(rows)) == 5
        assert not js_errors(c)


@chrome_only
def test_live_page_follows_new_inspections_and_recovers_after_a_backend_outage(made):
    ctx, app = made()
    srv = Served(app).__enter__()
    port = srv.port
    try:
        with HeadlessChrome() as c:
            open_page(c, srv.url, "live")
            c.wait_for("document.getElementById('s-state').textContent === 'no session'")
            c.wait_for("document.getElementById('cur-body').textContent.includes('No inspections yet')")
            first = upload(ctx, REJECT_IMG, "r.png")
            c.wait_for(f"document.getElementById('cur-id') && document.getElementById('cur-id').textContent === {json.dumps(first)}")
            assert "REJECT" in c.text("cur-outcome") and c.eval("!!document.getElementById('cur-edge-hm')")
            srv.stop()                                                        # backend outage
            c.wait_for("document.getElementById('chip-live').dataset.state !== 'live'", timeout=10)
            c.wait_for("document.getElementById('chip-backend').dataset.state === 'unreachable'", timeout=15)
            assert not c.eval("document.getElementById('conn-banner').classList.contains('hidden')")
            missed = [upload(ctx, img, f"m{i}.png") for i, img in enumerate((ACCEPT_IMG, UNCERTAIN_IMG))]   # during outage
            srv = Served(app, port=port).__enter__()                          # backend back on the same address
            c.wait_for("document.getElementById('chip-live').dataset.state === 'live'", timeout=20)
            c.wait_for(f"document.getElementById('cur-id') && document.getElementById('cur-id').textContent === {json.dumps(missed[-1])}", timeout=15)
            cards = c.eval("[...document.querySelectorAll('#strip .thumb')].map(a => a.dataset.item)")
            assert set(missed + [first]) <= set(cards) and len(cards) == len(set(cards))
            c.wait_for("document.getElementById('chip-backend').dataset.state === 'ready'", timeout=15)
            assert not js_errors(c)
    finally:
        srv.stop()


@chrome_only
def test_system_page_shows_live_acquisition_status_from_the_backend(made):
    ctx, app = made()
    with Served(app) as srv, HeadlessChrome() as c:
        open_page(c, srv.url, "system")
        c.wait_for("document.getElementById('sys-acq') && document.getElementById('sys-acq').textContent.includes('No active source')")
        s, v = jcall(app, "POST", "/api/v1/sessions", body=json.dumps({"source_type": "browser_camera", "category": PARTS, "start": True}).encode())
        c.wait_for("document.getElementById('sys-acq').textContent.includes('browser camera')", timeout=15)
        assert "0 / 4 (drop oldest)" in c.text("sys-acq")
        assert "loaded" in c.text("sys-edge") and "EXPERIMENTAL" in c.text("sys-edge")
        assert "ready" in c.text("sys-backend") and "schema v5" in c.text("sys-backend")
        gpu = c.text("sys-gpu")
        assert "NVIDIA" in gpu or "unavailable" in gpu
        jcall(app, "POST", f"/api/v1/sessions/{v['session_id']}/stop")
        assert not js_errors(c)

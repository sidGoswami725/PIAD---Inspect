"""The acquisition page in a real (headless) Chrome against the backend served by Uvicorn (mock models).

Camera paths use Chrome's SYNTHETIC fake camera (--use-fake-device-for-media-stream), no camera at all, a denied
permission, and an insecure origin. None of this is a physical camera: it verifies the page and the
browser -> backend path. Skipped when Chrome is not installed."""
from __future__ import annotations

import json
import time

import pytest
import yaml

from app_helpers import PARTS, Served, make_images, wait_until, write_config
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import build_context
from piad_ec.tools.headless_chrome import HeadlessChrome, find_chrome

pytestmark = pytest.mark.skipif(find_chrome() is None, reason="Chrome not installed")


@pytest.fixture
def served(tmp_path):
    make_images(tmp_path / "imgs" / "line", [20, 50, 128, 21, 51, 129, 22, 52, 23, 53, 130, 24])
    p = write_config(tmp_path, instance="browser")
    c = yaml.safe_load(p.read_text())
    c["acquisition"].update(folder_roots={"t": str(tmp_path / "imgs")}, status_flush_s=0.2)
    p.write_text(yaml.safe_dump(c))
    ctx = build_context(load_config(p))
    with Served(create_app(ctx)) as srv:
        yield ctx, srv
    ctx.close()


def page(chrome: HeadlessChrome, url: str):
    chrome.open(f"{url}/acquisition")
    chrome.wait_for("document.getElementById('category').options.length > 0 && "
                    "document.getElementById('chip-backend').dataset.state === 'ready'")


def session_state(chrome):
    return chrome.text("s-state")


def test_folder_replay_through_the_page(served):
    ctx, srv = served
    with HeadlessChrome() as c:
        page(c, srv.url)
        c.wait_for("[...document.querySelectorAll('#folder-dirs a')].some(a => a.textContent.includes('line'))")
        c.eval("[...document.querySelectorAll('#folder-dirs a')].find(a => a.textContent.includes('line')).click()")
        c.wait_for("document.getElementById('folder-info').textContent.startsWith('12 image')")
        c.set_value("folder-interval", 150)
        c.click("btn-start")
        c.wait_for("document.getElementById('s-state').textContent === 'running'")
        c.wait_for("Number(document.getElementById('c-processed').textContent) >= 3")
        c.click("btn-pause")
        c.wait_for("document.getElementById('s-state').textContent === 'paused'")
        assert c.eval("document.getElementById('btn-resume').disabled") is False
        c.click("btn-resume")
        c.wait_for("document.getElementById('s-state').textContent === 'completed'", timeout=20)
        c.wait_for("!document.getElementById('s-summary').classList.contains('hidden')")
        sid = c.eval("document.getElementById('s-meta').textContent").split("session ")[1][:8]
        s = next(x for x in ctx.acquisition.manager.list()["sessions"] if x["session_id"].startswith(sid))
        assert c.text("c-processed") == str(s["counters"]["processed"]) == "12"
        assert c.text("o-ACCEPT") == str(s["counters"]["outcomes"]["ACCEPT"])
        assert "12 / 12 done" in c.text("s-progress-text")
        assert c.eval("document.getElementById('last-thumb').naturalWidth") > 0     # live preview of the last item
        c.click("btn-replay")
        c.wait_for("document.getElementById('s-meta').textContent.includes('replay of')")
        c.wait_for("document.getElementById('s-state').textContent === 'completed'", timeout=20)
        c.wait_for("document.querySelectorAll('#recent-body tr').length >= 2", timeout=5)
    assert ctx.db.count_items(source_type="folder") == 24


def test_browser_camera_with_chromes_synthetic_camera_sends_frames_into_the_pipeline(served):
    ctx, srv = served
    with HeadlessChrome(fake_camera=True) as c:
        page(c, srv.url)
        c.click("tab-browser_camera")
        assert c.eval("window.isSecureContext") is True
        c.click("cam-enable")
        c.wait_for("document.getElementById('cam-status').textContent.startsWith('preview')")
        assert c.eval("document.getElementById('cam-device').options.length") >= 1
        c.set_value("cam-interval", 250)
        c.click("btn-start")
        c.wait_for("document.getElementById('s-state').textContent === 'running'")
        c.wait_for("Number(document.getElementById('c-processed').textContent) >= 4", timeout=15)
        c.click("btn-stop")
        c.wait_for("document.getElementById('s-state').textContent === 'stopped'")
        status = c.text("cam-status")
    sess = ctx.acquisition.manager.list()["sessions"][0]
    assert sess["source_type"] == "browser_camera" and sess["state"] == "stopped"
    assert sess["config"]["device_label"] and sess["config"]["width"] == 640          # Chrome's fake device
    items = ctx.db.items(limit=100, session_id=sess["session_id"])
    assert len(items) == sess["counters"]["processed"] >= 4 and all(i["source_type"] == "browser_camera" for i in items)
    assert all(i["outcome"] is not None for i in items) and "sent" in status


def test_no_camera_is_reported_and_no_session_is_created(served):
    ctx, srv = served
    with HeadlessChrome(fake_camera=False) as c:          # the workstation has no camera
        page(c, srv.url)
        n = c.eval("navigator.mediaDevices.enumerateDevices().then(d => d.filter(x => x.kind === 'videoinput').length)")
        if n:                                              # e.g. a laptop with a built-in webcam: the path cannot occur
            pytest.skip(f"this computer has {n} physical camera(s); the no-camera path needs a machine without one")
        c.click("tab-browser_camera")
        c.click("cam-enable")
        c.wait_for("document.getElementById('message').textContent.includes('No camera found')")
        assert c.eval("document.getElementById('cam-enable').dataset.error") == "NotFoundError"
        c.click("btn-start")
        c.wait_for("document.getElementById('message').textContent.includes('Enable the camera first')")
    assert ctx.db.count_sessions() == 0


def test_denied_camera_permission_is_reported(served):
    ctx, srv = served
    with HeadlessChrome(fake_camera=True, auto_grant=False) as c:
        c.deny_camera(srv.url)
        page(c, srv.url)
        c.click("tab-browser_camera")
        c.click("cam-enable")
        c.wait_for("document.getElementById('message').textContent.includes('permission denied')")
        assert c.eval("document.getElementById('cam-enable').dataset.error") == "NotAllowedError"
    assert ctx.db.count_sessions() == 0


def test_camera_disconnection_during_capture_fails_the_session(served):
    ctx, srv = served
    with HeadlessChrome(fake_camera=True) as c:
        page(c, srv.url)
        c.click("tab-browser_camera")
        c.click("cam-enable")
        c.wait_for("document.getElementById('cam-status').textContent.startsWith('preview')")
        c.set_value("cam-interval", 200)
        c.click("btn-start")
        c.wait_for("Number(document.getElementById('c-processed').textContent) >= 2", timeout=15)
        # simulate the device going away: the page receives the track's 'ended' event (unplugged / revoked)
        c.eval("document.getElementById('cam-video').srcObject.getVideoTracks()[0].dispatchEvent(new Event('ended'))")
        c.wait_for("document.getElementById('s-state').textContent === 'failed'")
        assert "disconnected" in c.text("message") and c.text("cam-status") == "camera disconnected"
    s = ctx.acquisition.manager.list()["sessions"][0]
    assert s["state"] == "failed" and s["end_reason"] == "source_failed:disconnected"


def test_insecure_origin_explains_the_secure_context_requirement(served):
    ctx, srv = served
    port = srv.url.rsplit(":", 1)[1]
    with HeadlessChrome(extra_args=("--host-resolver-rules=MAP workstation.test 127.0.0.1",)) as c:
        c.open(f"http://workstation.test:{port}/acquisition")
        c.wait_for("document.getElementById('category').options.length > 0")
        assert c.eval("window.isSecureContext") is False
        # the check runs at the end of the panel's set-up (after the system status call), not with the category list
        c.wait_for("document.getElementById('cam-enable').disabled === true")
        n = c.text("secure-notice")
        assert "not a secure context" in n and "SSH tunnel" in n

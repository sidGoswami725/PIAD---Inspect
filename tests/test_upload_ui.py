"""Single-image upload from the dashboard (Live page, "Upload image" card).

The card sends the selected file unchanged to the existing POST /api/v1/inspections endpoint, i.e. through
services.process_image - the same function folder replay and the cameras use. These tests drive the real page in
headless Chrome against the backend served by Uvicorn (mock models: deterministic scores from the grey level; real
HTTP, coordinator, simulated actuator, storage and database). The real-model run is in test_real_models_upload (GPU)."""
from __future__ import annotations

import base64
import io
import json
import os
import random
import sqlite3

import pytest
from PIL import Image

from app_helpers import ACCEPT_IMG, PARTS, REJECT_IMG, UNCERTAIN_IMG, Served, grey_png, jcall, wait_until, write_config
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import build_context
from piad_ec.service.inference import MockInference
from piad_ec.tools.headless_chrome import HeadlessChrome, find_chrome

chrome_only = pytest.mark.skipif(find_chrome() is None, reason="Chrome not installed")


@pytest.fixture
def made(tmp_path):
    ctxs = []

    def make(instance="up", edge_inf=None, **kw):
        ctx = build_context(load_config(write_config(tmp_path, instance=instance, **kw), env={}), edge=edge_inf)
        ctxs.append(ctx)
        return ctx, create_app(ctx)
    yield make
    for c in ctxs:
        c.close()


def open_live(c, url):
    c.open(f"{url}/app/#/live")
    c.wait_for("document.getElementById('chip-live').textContent === 'live: connected'", timeout=20)
    c.wait_for("document.querySelectorAll('#up-category option').length > 0", timeout=20)


def choose_file(c, data: bytes, name: str, mime: str) -> None:
    """Put a file into the page's file input exactly as a user selection would (DataTransfer)."""
    c.eval("(() => { const b = Uint8Array.from(atob(%s), (x) => x.charCodeAt(0)); const dt = new DataTransfer();"
           " dt.items.add(new File([b], %s, { type: %s })); document.getElementById('up-file').files = dt.files; })()"
           % (json.dumps(base64.b64encode(data).decode()), json.dumps(name), json.dumps(mime)))


def submit_and_wait(c) -> str:
    c.eval("document.getElementById('up-message').textContent = ''")
    c.click("up-submit")
    c.wait_for("(() => { const t = document.getElementById('up-message').textContent; return t && !t.startsWith('inspecting'); })()",
               timeout=30)
    return c.text("up-message")


def js_errors(c):
    return [e["params"] for e in c.events if e.get("method") == "Runtime.exceptionThrown"]


def items(app):
    return jcall(app, "GET", "/api/v1/inspections", "limit=50")[1]


def detail(app, item_id):
    return jcall(app, "GET", f"/api/v1/inspections/{item_id}")[1]


@chrome_only
def test_upload_png_and_jpeg_go_through_the_normal_pipeline_and_into_the_history(made):
    ctx, app = made()
    with Served(app) as srv, HeadlessChrome() as c:
        open_live(c, srv.url)
        assert c.eval("[...document.querySelectorAll('#up-category option')].map(o => o.value)") == [PARTS]
        choose_file(c, ACCEPT_IMG, "phone_photo.png", "image/png")
        msg = submit_and_wait(c)
        assert msg.startswith("phone_photo.png: ACCEPT") and "stored in the history" in msg, msg
        c.wait_for("document.getElementById('cur-title').textContent === 'Uploaded image'", timeout=15)
        # the shared inspection components: original image, edge heatmap figure, scores, decision, actuator
        c.wait_for("document.querySelector('#cur-body img') && document.querySelector('#cur-body img').complete", timeout=15)
        assert c.text("cur-sub") == "API upload" and "phone_photo.png" in c.eval("document.getElementById('cur-body').textContent")
        assert "Edge heatmap (EfficientAD-S)" in c.eval("document.getElementById('cur-body').textContent")
        jpeg = io.BytesIO()
        Image.open(io.BytesIO(REJECT_IMG)).save(jpeg, "JPEG", quality=95)
        choose_file(c, jpeg.getvalue(), "IMG_0001.JPG", "image/jpeg")
        msg = submit_and_wait(c)
        assert msg.startswith("IMG_0001.JPG: REJECT"), msg
        assert c.eval("document.getElementById('up-file').value") == ""          # cleared for the next photo
        assert not js_errors(c)
    lst = items(app)
    assert lst["total"] == 2
    for row in lst["items"]:
        d = detail(app, row["item_id"])
        assert d["source_type"] == "api_upload" and d["session_id"] is None
        assert [p["role"] for p in d["predictions"]] == ["edge"] and d["predictions"][0]["heatmap"] is not None
        assert d["actuation"]["simulated"] is True
        assert (d["decision"]["outcome"], d["actuation"]["command"]) in (("ACCEPT", "PASS"), ("REJECT", "REJECT"))
    con = sqlite3.connect(f"file:{ctx.store.db_path}?mode=ro", uri=True)
    n = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("items", "decisions", "actuations")}
    con.close()
    assert n == {"items": 2, "decisions": 2, "actuations": 2}                     # one decision, one actuation each
    stored = sorted(p.suffix for p in (ctx.store.root / "images").rglob("*.*"))
    assert stored == [".jpg", ".png"]                                            # existing storage layout (images/<day>/)


@chrome_only
def test_upload_validation_refuses_bad_input_without_creating_an_inspection(made):
    ctx, app = made(max_upload_mb=0.05)
    noise = io.BytesIO()
    rnd = random.Random(0)
    Image.frombytes("RGB", (200, 200), bytes(rnd.getrandbits(8) for _ in range(200 * 200 * 3))).save(noise, "PNG")
    assert len(noise.getvalue()) > 0.05 * 1024 * 1024
    with Served(app) as srv, HeadlessChrome() as c:
        open_live(c, srv.url)
        c.click("up-submit")
        c.wait_for("document.getElementById('up-message').textContent === 'choose an image file first'")
        for data, name, mime in ((grey_png(20, fmt="GIF"), "anim.gif", "image/gif"), (b"%PDF-1.4", "scan.pdf", "application/pdf"),
                                 (grey_png(20, fmt="BMP"), "photo.bmp", "image/bmp"), (b"", "empty.png", "image/png")):
            choose_file(c, data, name, mime)
            c.click("up-submit")                                                  # refused in the browser: no request
            c.wait_for(f"document.getElementById('up-message').textContent.startsWith({json.dumps(name)})")
            assert "error" in c.eval("document.getElementById('up-message').className")
        choose_file(c, b"this is not an image\n", "broken.png", "image/png")    # passes the pre-check; the server decodes
        assert "invalid_image" in submit_and_wait(c)
        choose_file(c, ACCEPT_IMG[: len(ACCEPT_IMG) // 2], "truncated.png", "image/png")
        assert "invalid_image" in submit_and_wait(c)
        choose_file(c, noise.getvalue(), "big.png", "image/png")
        assert "too_large" in submit_and_wait(c)
        c.eval("document.getElementById('up-category').appendChild(new Option('Real/CL/Nope', 'Real/CL/Nope'));"
               "document.getElementById('up-category').value = 'Real/CL/Nope'")
        choose_file(c, ACCEPT_IMG, "ok.png", "image/png")
        assert "unknown_category" in submit_and_wait(c)
        assert not js_errors(c)
    assert items(app)["total"] == 0
    assert not list((ctx.store.root / "images").rglob("*.*"))                   # nothing stored for refused files


@chrome_only
def test_upload_with_the_cloud_unreachable_is_held_for_review(made):
    ctx, app = made(cloud="http", cloud_url="http://127.0.0.1:9")               # nothing listens on port 9
    with Served(app) as srv, HeadlessChrome() as c:
        open_live(c, srv.url)
        choose_file(c, UNCERTAIN_IMG, "unsure.png", "image/png")
        assert submit_and_wait(c).startswith("unsure.png: REVIEW")
    d = detail(app, items(app)["items"][0]["item_id"])
    assert d["decision"]["outcome"] == "REVIEW" and d["actuation"]["command"] == "HOLD_FOR_REVIEW"


@chrome_only
def test_upload_with_a_failing_edge_model_is_a_safe_system_failure(made):
    ctx, app = made(cloud="none", edge_inf=MockInference("edge", lambda f: 0.1, mode="raise"))
    with Served(app) as srv, HeadlessChrome() as c:
        open_live(c, srv.url)
        choose_file(c, ACCEPT_IMG, "x.png", "image/png")
        msg = submit_and_wait(c)
        assert msg.startswith("x.png: SYSTEM_FAILURE") and "error" in c.eval("document.getElementById('up-message').className")
    d = detail(app, items(app)["items"][0]["item_id"])
    assert d["decision"]["outcome"] == "SYSTEM_FAILURE" and d["actuation"]["command"] == "SAFE_HOLD"


def test_offline_assistant_counts_uploaded_images(made):
    """Uploads are ordinary inspections: the (offline) assistant answers about them like any other record."""
    ctx, app = made()
    for img, name in ((ACCEPT_IMG, "a.png"), (REJECT_IMG, "b.png")):
        s, r = jcall(app, "POST", "/api/v1/inspections", f"category={PARTS}&filename={name}", body=img)
        assert s == 201, r
    s, r = jcall(app, "POST", "/api/v1/assistant/query", body=json.dumps({"question": "How many inspections were performed today?"}).encode())
    assert s == 200 and r["answer"]["mode"] == "offline"
    assert "2 inspections" in r["answer"]["text"], r["answer"]["text"]


@pytest.mark.skipif(os.environ.get("PIAD_GPU_TESTS") != "1" or find_chrome() is None,
                    reason="set PIAD_GPU_TESTS=1 (real EfficientAD-S edge model) and install Chrome")
def test_real_models_upload(tmp_path):
    """Real EfficientAD-S pilot (GPU) behind the upload card, cloud not running (uncertain images -> REVIEW). The edge
    score of a demo image must equal the stored research score for that image (data/demo manifest)."""
    import csv

    from piad_ec import PROJECT_ROOT
    man = PROJECT_ROOT / "data" / "demo" / "parts-line-v1.manifest.csv"
    img = PROJECT_ROOT / "data" / "demo" / "parts-line-v1" / "parts_line_001.png"
    if not img.is_file():
        pytest.skip("demo folders not restored (scripts/restore_demo_folders.py)")
    row = next(r for r in csv.DictReader(open(man)) if r["file"] == img.name)
    ctx = build_context(load_config(write_config(tmp_path, edge="local", cloud="none", instance="realup"), env={}))
    try:
        app = create_app(ctx)
        with Served(app) as srv, HeadlessChrome() as c:
            open_live(c, srv.url)
            choose_file(c, img.read_bytes(), img.name, "image/png")
            msg = submit_and_wait(c)
            assert msg.startswith(img.name + ": "), msg
            c.wait_for("document.querySelectorAll('#cur-body img').length >= 2", timeout=20)   # original + edge heatmap
        d = detail(app, items(app)["items"][0]["item_id"])
        e = d["predictions"][0]
        assert e["role"] == "edge" and e["model"]["version"] == "efficientad-s-pilot-70k/corrected"
        stored = float(row["stored_edge_score"])
        assert abs(e["score"] - stored) <= 1e-4 * max(abs(stored), 1e-6) + 5e-7, (e["score"], stored)
        assert d["decision"]["outcome"] == "ACCEPT" and d["actuation"]["simulated"] is True    # confident normal
    finally:
        ctx.close()

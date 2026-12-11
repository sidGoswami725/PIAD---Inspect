"""Windows CPU deployment (docs/WINDOWS_SETUP.md): the demo timing configuration differs from the original only in the
two approved timing keys, the original configuration is byte-identical, thresholds and routing are unchanged, the
active deadline is recorded per inspection, the CPU-only self-check tolerance, the PyTorch build-label rule, the lock
files, Windows process handling and the Windows guide. Runs on every platform (the Windows-only parts are skipped
elsewhere); no real models are loaded."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

import pytest
import yaml
from app_helpers import PARTS, StubInferenceService, grey_png, jcall, write_config

from piad_ec import PROJECT_ROOT
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import build_context
from piad_ec.app.routing import build_policy
from piad_ec.model_registry import load_registry

DEFAULT = PROJECT_ROOT / "configs" / "app" / "default.yaml"
DEMO = PROJECT_ROOT / "configs" / "app" / "windows_cpu_demo.yaml"
# Everything in default.yaml except the assistant section, exactly as in the release file before the Windows port (the
# assistant section lost its language-model keys in the final release, 2026-12-11: the assistant is rule-based).
DEFAULT_WITHOUT_ASSISTANT_SHA256 = "40b2d0e6c7fff67e7d876e6d66df7200b3c010b9eefe7d9ab35636025c1d59e0"
APPROVED = {("pipeline", "deadline_ms"): (1000, 5000), ("pipeline", "cloud_timeout_ms"): (500, 2500)}
UNCERTAIN_IMG = grey_png(50)            # mock edge score 50/255 = 0.196: between the Parts thresholds -> escalated


def flatten(d, prefix=()):
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(flatten(v, prefix + (k,)))
        else:
            out[prefix + (k,)] = v
    return out


# ---------------------------------------------------------------------------------------------------- configuration
def test_original_configuration_is_unchanged_except_the_assistant_section():
    d = yaml.safe_load(DEFAULT.read_text(encoding="utf-8"))
    assert set(d.pop("assistant")) == {"max_question_chars", "max_conversations", "conversation_ttl_s", "history_turns"}
    assert hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest() == DEFAULT_WITHOUT_ASSISTANT_SHA256


# Documented differences of the Windows demo configuration besides the approved timing (header of the file):
# sub-folders on by default and a local drop folder for the user's own images.
EXTRAS = {("acquisition", "folder", "recursive"): (False, True),
          ("acquisition", "folder_roots", "images"): (None, "data/images")}
ALL_30 = {f"Real/CL/{c}" for c in ("01Valve", "02Tube", "03Cup", "04USB", "05Joint", "06PaperCup", "07Lighter", "08Cube",
                                   "09Lamp", "10Bolt")} | {f"Real/IL/{c}" for c in ("11Filter", "12Wand", "13Wheel",
                                                                                  "14Bearing")}     | {f"Sim/CL/{c}" for c in ("Axletree", "Box", "Can", "Chain", "Gear", "Keyring", "Motor", "Parts", "Picker", "Section",
                                "Shaft", "Spray_can", "Spring", "Sprockets")} | {"Sim/IL/Amphora", "Sim/IL/Teapot"}


def test_windows_demo_configuration_differs_only_in_the_approved_and_documented_keys():
    a0, b0 = (yaml.safe_load(f.read_text(encoding="utf-8")) for f in (DEFAULT, DEMO))
    a0.pop("description"), b0.pop("description")
    ca, cb = a0.pop("categories"), b0.pop("categories")
    a, b = flatten(a0), flatten(b0)
    diff = {k: (a.get(k), b.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k)}
    assert diff == {**APPROVED, **EXTRAS}
    assert {k: cb[k] for k in ca} == ca                         # the two original categories: byte-for-byte the same


def test_windows_demo_patchcore_only_categories_use_stored_validation_thresholds_only():
    reg = load_registry()
    c1 = load_config(str(DEMO), env={})
    assert {c.category_key for c in c1.categories} == ALL_30
    original = {"Sim/CL/Parts", "Real/IL/11Filter"}
    for c in c1.categories:
        if c.category_key in original:
            assert not c.cloud_only
            continue
        assert c.cloud_only and c.edge_model is None and c.edge_eval_run is None
        assert c.routing["cloud_tau"] == {"cloud_tau": "frr_0.05"} and c.routing["status"] == "demo"
        assert c.routing["on_system_failure"] == "review" and c.routing["on_uncertain_without_cloud"] == "review"
        assert set(c.routing) == {"policy_id", "status", "cloud_tau", "on_uncertain_without_cloud", "on_system_failure"}
        dom = c.category_key.split("/")[0].lower()
        assert c.cloud_model == f"patchcore-256-v1/{dom}/corrected/serve-v1"
        pol, prov = build_policy(c, reg)
        assert pol.cloud_only and pol.normal_at_or_below is None and pol.anomaly_above is None
        assert prov == {"cloud_tau": f"cloud frr_0.05 tau ({c.cloud_eval_run})"}
        assert pol.route(None).value == "no_edge_score"


def test_windows_demo_configuration_keeps_thresholds_routing_and_the_rest_of_the_pipeline():
    reg = load_registry()
    c0, c1 = load_config(str(DEFAULT), env={}), load_config(str(DEMO), env={})
    assert (c0.pipeline.deadline_ms, c0.pipeline.cloud_timeout_ms) == (1000, 500)
    assert (c1.pipeline.deadline_ms, c1.pipeline.cloud_timeout_ms) == (5000, 2500)
    for k in ("actuation_margin_ms", "cloud_workers", "max_cloud_backlog"):
        assert getattr(c0.pipeline, k) == getattr(c1.pipeline, k)
    assert (c1.pipeline.actuation_margin_ms, c1.pipeline.cloud_workers, c1.pipeline.max_cloud_backlog) == (20, 2, 2)
    by_key = {c.category_key: c for c in c1.categories}
    for x in c0.categories:
        y = by_key[x.category_key]
        p0, v0 = build_policy(x, reg)
        p1, v1 = build_policy(y, reg)
        assert p0.thresholds() == p1.thresholds() and p0.policy_id == p1.policy_id and v0 == v1
        assert (x.edge_model, x.cloud_model, x.routing) == (y.edge_model, y.cloud_model, y.routing)


def _demo_pipeline() -> dict:
    p = yaml.safe_load(DEMO.read_text(encoding="utf-8"))["pipeline"]
    return {k: p[k] for k in ("deadline_ms", "cloud_timeout_ms", "actuation_margin_ms", "cloud_workers", "max_cloud_backlog")}


def _app(tmp_path, **kw):
    ctx = build_context(load_config(write_config(tmp_path, **kw), env={}))
    return create_app(ctx), ctx


def test_demo_timing_escalates_to_the_cloud_and_records_the_active_deadline(tmp_path):
    with StubInferenceService(scale=6.0, delay_s=1.0) as stub:      # cloud answers after 1 s: in time with 2500 ms
        app, ctx = _app(tmp_path, cloud="http", cloud_url=stub.url, **_demo_pipeline())
        try:
            v = jcall(app, "POST", "/api/v1/inspections", f"category={PARTS}&filename=u.png", UNCERTAIN_IMG,
                      [("content-type", "image/png")])[1]["inspection"]
            d = v["decision"]
            assert (d["source"], d["outcome"], d["route_state"]) == ("cloud", "ACCEPT", "uncertain")
            assert d["deadline_ms"] == 5000 and d["deadline_met"] is True and stub.calls == 1
            assert v["actuation"]["command"] == "PASS"
        finally:
            ctx.close()


def test_demo_timing_cloud_timeout_is_review_and_the_late_result_never_overwrites(tmp_path):
    with StubInferenceService(scale=100.0, delay_s=3.2) as stub:    # would REJECT, but answers after the 2500 ms wait
        app, ctx = _app(tmp_path, cloud="http", cloud_url=stub.url, **_demo_pipeline())
        try:
            v = jcall(app, "POST", "/api/v1/inspections", f"category={PARTS}&filename=slow.png", UNCERTAIN_IMG,
                      [("content-type", "image/png")])[1]["inspection"]
            assert (v["decision"]["outcome"], v["decision"]["cloud_status"]) == ("REVIEW", "timeout")
            assert v["actuation"]["command"] == "HOLD_FOR_REVIEW"
            ctx.coordinator.close(wait_for_late=True)
            v2 = jcall(app, "GET", f"/api/v1/inspections/{v['item_id']}")[1]
            assert v2["decision"]["outcome"] == "REVIEW" and [p["late"] for p in v2["predictions"]] == [False, True]
            late = [e for e in v2["events"] if e["kind"] == "late_cloud_result"]
            assert len(late) == 1 and late[0]["detail"]["would_change"] is True
            assert v2["actuation"]["command"] == "HOLD_FOR_REVIEW"
            st = ctx.db.stats()
            assert st["undecided"] == 0
        finally:
            ctx.close()


# ---------------------------------------------------------------------------------------------------- models
def test_self_check_tolerance_is_relaxed_only_on_the_cpu():
    from piad_ec.inference_service.models import self_check_tolerance
    assert self_check_tolerance("cuda") == 1e-5 and self_check_tolerance("cuda:0") == 1e-5
    assert self_check_tolerance(None) == 1e-5
    assert self_check_tolerance("cpu") == 1e-4


def test_torch_build_label_rule_ignores_only_the_local_label_of_the_same_release():
    from piad_ec.config import align_torch_build
    stored = {"torch": "2.14.0+cu130", "anomalib": "2.7.0", "image_size": 256}
    assert align_torch_build({**stored, "torch": "2.14.0+cpu"}, stored) == stored
    assert align_torch_build({**stored, "torch": "2.14.0"}, stored) == stored
    assert align_torch_build({**stored, "torch": "2.15.0+cpu"}, stored) != stored            # another release
    assert align_torch_build({**stored, "torch": "2.14.0+cpu", "image_size": 512}, stored) != stored
    assert align_torch_build({**stored, "torch": "2.14.0+cpu", "anomalib": "2.8.0"}, stored) != stored


def test_windows_model_lock_keeps_every_linux_version_except_the_cuda_build():
    def pins(name):
        out = {}
        for line in (PROJECT_ROOT / name).read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s\\;]+)", line.strip())
            if m:
                out[m.group(1).lower()] = m.group(2)
        return out
    lin, win = pins("requirements-models.lock.txt"), pins("requirements-windows-models.lock.txt")
    cuda = {k for k in lin if k.startswith(("nvidia-", "cuda-")) or k == "triton"}
    assert set(win) == (set(lin) - cuda) | {"colorama"}
    assert win["torch"] == "2.14.0+cpu" and win["torchvision"] == "0.29.0+cpu"
    assert lin["torch"] == "2.14.0+cu130"
    assert all(win[k] == v for k, v in lin.items() if k in win and k not in ("torch", "torchvision"))
    ls, ws = pins("requirements-service.lock.txt"), pins("requirements-windows-service.lock.txt")
    assert ls == ws


# ---------------------------------------------------------------------------------------------------- Windows processes
@pytest.mark.skipif(sys.platform != "win32", reason="Windows process handling")
def test_windows_liveness_check_never_signals_the_process(monkeypatch):
    from piad_ec.ops import core
    calls = []
    monkeypatch.setattr(core.os, "kill", lambda *a: calls.append(a))
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert core.alive(p.pid) is True and core.alive(p.pid) is True
        assert p.poll() is None and calls == []                           # still running, never signalled
    finally:
        p.kill()
        p.wait()
    assert core.alive(p.pid) is False and core.alive(None) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process handling")
def test_windows_graceful_stop_reaches_a_python_signal_handler(tmp_path):
    """_spawn + _term: Ctrl+Break arrives as SIGBREAK (Uvicorn's graceful path), the process exits by itself."""
    from piad_ec.ops import core
    marker = tmp_path / "stopped.txt"
    prog = (f"import signal, sys, time\n"
            f"def h(*a):\n    open(r'{marker}', 'w').write('graceful'); sys.exit(0)\n"
            f"signal.signal(signal.SIGBREAK, h)\n"
            f"for _ in range(600):\n    time.sleep(0.1)\n")    # a loop that wakes up regularly, like Uvicorn's
    script = tmp_path / "svc.py"
    script.write_text(prog)
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW                         # hidden console, as _spawn
    p = subprocess.Popen([sys.executable, str(script)], startupinfo=si,
                         creationflags=core._WIN_CREATE_NEW_CONSOLE | core._WIN_CREATE_NEW_PROCESS_GROUP)
    import time
    time.sleep(1.5)
    rc = core._term(p, 20)
    assert rc != -9 and marker.read_text() == "graceful" and not core.alive(p.pid)


# ---------------------------------------------------------------------------------------------------- guide
def test_windows_guide_links_and_documented_commands():
    from test_docs import _demo_parser, anchors  # noqa: F401  (shared helpers of the documentation tests)
    doc = PROJECT_ROOT / "docs" / "WINDOWS_SETUP.md"
    text = doc.read_text(encoding="utf-8")
    bad = []
    for target in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"^[a-z]+://", target):
            continue
        file_part, _, anchor = target.partition("#")
        dest = (doc.parent / file_part).resolve() if file_part else doc
        if not dest.exists() or (anchor and dest.suffix == ".md" and anchor not in anchors(dest)):
            bad.append(target)
    assert not bad
    for script in re.findall(r"scripts\\([A-Za-z_]+\.(?:ps1|py|cmd))", text):
        assert (PROJECT_ROOT / "scripts" / script).is_file(), script
    assert "MEASURED_" not in text                                        # every measured value filled in


def test_windows_guide_operator_commands_are_accepted_by_the_parser(monkeypatch):
    from test_docs import _demo_parser
    parser = _demo_parser(monkeypatch)
    text = (PROJECT_ROOT / "docs" / "WINDOWS_SETUP.md").read_text(encoding="utf-8")
    seen = 0
    for m in re.finditer(r"scripts\\demo_windows\.ps1 ([^`|\n#]*)", text):
        cmd = m.group(1).strip()
        if not cmd or cmd.startswith("<"):
            continue
        args = [a for a in cmd.split() if a != "<session-id>"] + (["x"] if "validate-session" in cmd else [])
        parser.parse_args(args)
        seen += 1
    assert seen >= 4
    if os.name == "nt":
        assert (PROJECT_ROOT / "scripts" / "start_windows.cmd").read_bytes().count(b"\r\n") >= 3

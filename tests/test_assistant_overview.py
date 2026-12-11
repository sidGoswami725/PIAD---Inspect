"""Assistant project context (project_overview): questions about the application itself are answered by the rule-based
assistant from the running configuration, the model registry and the routing policy. Mock models."""
from __future__ import annotations

from app_helpers import PARTS, write_config

from piad_ec.app.config import load_config
from piad_ec.app.context import build_context


def _ctx(tmp_path):
    cfg = load_config(write_config(tmp_path, deadline_ms=5000, cloud_timeout_ms=2500), env={})
    return build_context(cfg)


def test_offline_answer_describes_the_system_from_the_active_configuration(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        r = ctx.assistant.ask("How does the edge-cloud inspection work?")
        assert r["answer"]["mode"] == "rules" and [s["function"] for s in r["sources"]] == ["project_overview"]
        t = r["answer"]["text"]
        tau = round(ctx.policies[PARTS].thresholds()["cloud_tau"], 4)
        assert "5000 ms" in t and "2500 ms" in t and PARTS in t and "PatchCore" in t and str(tau) in t
        assert any(f["title"].startswith("PIAD Inspect: how it works") for f in r["facts"])
        for q in ("What is PIAD Inspect?", "Explain the architecture", "What are the routing thresholds?"):
            assert ctx.assistant.ask(q)["sources"][0]["function"] == "project_overview", q
        # counting questions keep going to the statistics, not to the overview
        assert ctx.assistant.ask("How many inspections were performed today?")["sources"][0]["function"] == "quality_summary"
        assert ctx.assistant.ask("How many deadlines were missed today?")["sources"][0]["function"] != "project_overview"
    finally:
        ctx.close()

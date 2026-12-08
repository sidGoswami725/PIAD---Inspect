"""Assistant project context (project_overview): questions about the application itself are answered from the running
configuration, in offline mode and through a language model; numbers a model invents are still withheld. Mock models."""
from __future__ import annotations

from app_helpers import PARTS, write_config

from piad_ec.app.config import load_config
from piad_ec.app.context import build_context
from piad_ec.assistant.llm import LLMResult


class ScriptedProvider:
    """A stand-in language model: calls the given query functions, then answers with ``text``."""
    name, model = "scripted", "scripted-model"

    def __init__(self, calls, text):
        self.calls, self.text = calls, text

    def run(self, system, messages, tools, execute, deadline):
        assert "project_overview" in {t["name"] for t in tools}           # offered to the model
        for name, params in self.calls:
            execute(name, params)
        return LLMResult(text=self.text)


def _ctx(tmp_path, provider=None):
    cfg = load_config(write_config(tmp_path, deadline_ms=5000, cloud_timeout_ms=2500), env={})
    return build_context(cfg, assistant_provider=provider)


def test_offline_answer_describes_the_system_from_the_active_configuration(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        r = ctx.assistant.ask("How does the edge-cloud inspection work?")
        assert r["answer"]["mode"] == "offline" and [s["function"] for s in r["sources"]] == ["project_overview"]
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


def test_language_model_answer_from_the_overview_is_grounded(tmp_path):
    good = ScriptedProvider([("project_overview", {})],
                            "Uncertain images go to PatchCore; a decision must be final within 5000 ms and PatchCore is "
                            "waited for at most 2500 ms.")
    ctx = _ctx(tmp_path, good)
    try:
        r = ctx.assistant.ask("How does the edge-cloud inspection work?")
        assert r["answer"]["mode"] == "llm" and r["answer"]["kind"] == "answer" and r["grounding"]["verified"]
        assert r["sources"][0]["function"] == "project_overview" and "5000 ms" in r["answer"]["text"]
    finally:
        ctx.close()


def test_language_model_numbers_not_in_the_data_are_withheld(tmp_path):
    bad = ScriptedProvider([("project_overview", {})], "The system inspects 1234 parts per minute with 99.7 % accuracy.")
    ctx = _ctx(tmp_path, bad)
    try:
        r = ctx.assistant.ask("How does the edge-cloud inspection work?")
        assert r["answer"]["kind"] == "withheld" and "1234" not in r["answer"]["text"].split("(")[0]
        assert "withheld" in r["answer"]["text"] and r["facts"]                  # the real facts are shown instead
    finally:
        ctx.close()

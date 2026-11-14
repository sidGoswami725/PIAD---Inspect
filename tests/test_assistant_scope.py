"""Phase 6.8 scope review: the assistant answers for the categories and sources the user asked about - no more, no less.

Behaviours (offline rules and language-model scope guard, which share ``piad_ec.assistant.scope``):
1. questions about all categories query all categories, even after a follow-up on one category;
2. a question naming one category uses that category;
3. a question naming one source uses that source;
4. follow-up questions keep the previous category / source;
5. a category or source is never introduced without the user naming it (everyday words such as "parts" do not count);
6. ambiguous questions (a bare "camera", a name matching several categories) get a clarification question, before any
   model call, instead of a narrowed answer.
The read-only functions, refusals, number check and offline fallback are unchanged (``test_assistant``, ``test_llm_local``).
"""
from __future__ import annotations

import json
import os

import pytest

from piad_ec.assistant import scope
from piad_ec.app.analytics import compute
from test_assistant import FILTER, PARTS, ask, world  # noqa: F401 - shared fixture (populated inspection database)
from test_llm_local import QWEN_DIR, ScriptedEngine, answer_from_tool, call, llm_server, provider_for, real_qwen  # noqa: F401

KNOWN = [FILTER, PARTS]


def scopes(r):
    """(category, source_type) of every query that produced the answer's facts."""
    return [(s["params"].get("category"), s["params"].get("source_type")) for s in r["sources"]]


# ---------------------------------------------------------------------------------------------------- scope parser
@pytest.mark.parametrize("q, cats", [
    ("How many Filter inspections were performed today?", [FILTER]),       # capitalised inside the sentence
    ("Rejections for Sim/CL/Parts today", [PARTS]),                         # full key
    ("how many 11filter images were rejected", [FILTER]),                    # numbered name
    ("how is the parts line doing today?", [PARTS]),                         # "<name> line"
    ("show the filter category", [FILTER]),                                  # "<name> category"
    ("How many parts were rejected today?", []),                             # everyday word, lower case
    ("Parts rejected today?", []),                                           # first word of the sentence
    ("How many were filtered out?", []),                                     # not a whole word
    ("Can you filter by today? How many inspections?", []),                  # verb, sentence start
])
def test_category_mentions(q, cats):
    assert scope.parse(q, KNOWN).categories == cats


def test_ordinary_category_names_match_in_any_case_and_every_mention_is_found():
    known = ["Real/CL/01Valve", "Sim/CL/Gear", "Sim/CL/Can"]
    assert scope.parse("how many valve rejects?", known).categories == ["Real/CL/01Valve"]
    assert scope.parse("Compare gear and valve", known).categories == ["Real/CL/01Valve", "Sim/CL/Gear"]
    assert scope.parse("Can you count the rejects?", known).categories == []      # modal verb, not the category Can
    assert scope.parse("How many Can inspections?", known).categories == ["Sim/CL/Can"]


@pytest.mark.parametrize("q, all_c, all_s", [
    ("How many inspections across all categories today?", True, False),
    ("What is the overall defect rate?", True, True),
    ("How many inspections in total?", True, True),
    ("Which categories have the highest rejection rates?", False, False),
    ("How many inspections from every source?", False, True),
    ("Rejects regardless of category", True, False),
])
def test_all_data_markers(q, all_c, all_s):
    sc = scope.parse(q, KNOWN)
    assert (sc.all_categories, sc.all_sources) == (all_c, all_s)


@pytest.mark.parametrize("q, sources, generic", [
    ("How many laptop camera inspections today?", ["browser_camera"], False),
    ("Inspections from the webcam", ["browser_camera"], False),
    ("How many device camera inspections?", ["device_camera"], False),
    ("Rejections from the USB camera", ["device_camera"], False),
    ("How many pre-recorded folder inspections?", ["folder"], False),
    ("How many camera inspections today?", [], True),                     # which camera? ambiguous
    ("How many camera frames were dropped?", [], False),                  # drops are reported for every camera source
])
def test_source_mentions(q, sources, generic):
    sc = scope.parse(q, KNOWN)
    assert sc.sources == sources and sc.generic_camera is generic and sc.needs_clarification is generic


def test_a_name_matching_several_categories_is_ambiguous_but_its_full_key_is_not():
    known = ["Real/IL/11Filter", "Sim/IL/Filter"]                          # not in PIAD; guards a future configuration
    sc = scope.parse("How many Filter inspections today?", known)
    assert sc.categories == [] and sc.ambiguous_categories == {"Filter": known} and sc.needs_clarification
    assert "Real/IL/11Filter" in scope.clarification(sc) and "Sim/IL/Filter" in scope.clarification(sc)
    assert scope.parse("How many Sim/IL/Filter inspections today?", known).categories == ["Sim/IL/Filter"]


# ---------------------------------------------------------------------------------------------------- offline rules
def test_offline_all_explicit_category_explicit_source_and_follow_ups(world):
    ctx, app, _ = world()
    today = "2026-11-12T00:00:00Z"
    r = ask(app, "How many inspections were performed today?")                                    # 1. all data
    assert scopes(r) == [(None, None)]
    assert f"{compute(ctx, since=today)['quality']['inspections']} inspections" in r["answer"]["text"]
    r1 = ask(app, "How many Filter inspections were performed today?")                             # 2. one category
    assert scopes(r1) == [(FILTER, None)] and r1["context"]["category"] == FILTER
    assert f"{compute(ctx, since=today, category_key=FILTER)['quality']['inspections']} inspections" in r1["answer"]["text"]
    r2 = ask(app, "And how many were rejected?", r1["conversation_id"])                             # 4. follow-up keeps it
    assert scopes(r2) == [(FILTER, None)]
    r3 = ask(app, "And how many overall?", r1["conversation_id"])                                   # 1. all data again
    assert scopes(r3) == [(None, None)] and "category" not in r3["context"]
    r4 = ask(app, "How many laptop camera inspections were there today?")                            # 3. one source
    assert scopes(r4) == [(None, "browser_camera")]
    r5 = ask(app, "And how many were rejected?", r4["conversation_id"])
    assert scopes(r5) == [(None, "browser_camera")]
    r6 = ask(app, "How many inspections from all sources?", r4["conversation_id"])
    assert scopes(r6) == [(None, None)] and "source_type" not in r6["context"]


def test_offline_never_introduces_a_category_from_an_everyday_word(world):
    ctx, app, _ = world()
    r = ask(app, "How many parts were rejected today?")                                             # 5.
    assert scopes(r) == [(None, None)] and "category" not in r["context"]


def test_offline_asks_instead_of_narrowing(world):
    ctx, app, _ = world()
    r1 = ask(app, "How many Filter inspections were performed today?")
    r = ask(app, "How many camera inspections were there today?", r1["conversation_id"])             # 6. which camera?
    assert r["answer"]["kind"] == "clarification" and r["sources"] == [] and r["facts"] == []
    assert "browser camera" in r["answer"]["text"] and "device camera" in r["answer"]["text"]
    assert r["context"].get("category") == FILTER and "source_type" not in r["context"]               # context unchanged
    r2 = ask(app, "Compare the Parts and Filter rejections today")                                    # first match no longer picked
    assert r2["answer"]["kind"] == "clarification" and r2["sources"] == [] and "category" not in r2["context"]
    assert PARTS in r2["answer"]["text"] and FILTER in r2["answer"]["text"]
    r3 = ask(app, "Which categories have the highest rejection rates, Parts or Filter?")               # the ranking compares them
    assert [s["function"] for s in r3["sources"]] == ["category_ranking"]
    r4 = ask(app, "How many camera frames were dropped?")                                             # not ambiguous
    assert r4["answer"]["kind"] == "answer"


# ---------------------------------------------------------------------------------------------------- language-model guard
def refused_then(code, then):
    """Script step: the previous call was refused with ``code`` (the refusal reached the model), then ``then``."""
    def f(m, t):
        last = next(x for x in reversed(m) if x["role"] == "tool")
        assert code in last["content"], last["content"]
        return then(m, t)
    return f


def llm_world(world, llm_server, steps, instance="as"):  # noqa: F811
    eng = ScriptedEngine(steps)
    ctx, app, _ = world(provider=provider_for(llm_server(eng)), instance=instance)
    return eng, ctx, app


def test_guard_all_categories_after_a_category_follow_up(world, llm_server):  # noqa: F811
    eng, ctx, app = llm_world(world, llm_server, [
        call("quality_summary", {"preset": "today", "category": "Filter"}), answer_from_tool,
        call("quality_summary", {"preset": "today", "category": FILTER}),                    # keeps the old filter: refused
        refused_then("does not ask about category", call("quality_summary", {"preset": "today"})), answer_from_tool])
    r1 = ask(app, "How many Filter inspections were performed today?")
    assert r1["answer"]["mode"] == "llm" and scopes(r1) == [("Filter", None)]
    r2 = ask(app, "How many inspections were performed today across all categories?", r1["conversation_id"])
    assert r2["answer"]["mode"] == "llm" and r2["grounding"]["verified"] and scopes(r2) == [(None, None)]


def test_guard_requires_the_named_category_and_refuses_another(world, llm_server):  # noqa: F811
    eng, ctx, app = llm_world(world, llm_server, [
        call("quality_summary", {"preset": "today"}),                                         # dropped the named filter
        refused_then("asks about category " + FILTER, call("quality_summary", {"preset": "today", "category": PARTS})),
        refused_then("does not ask about category " + PARTS, call("quality_summary", {"preset": "today", "category": FILTER})),
        answer_from_tool])
    r = ask(app, "How many Filter inspections were performed today?")
    assert r["answer"]["mode"] == "llm" and r["grounding"]["verified"] and scopes(r) == [(FILTER, None)]
    assert "3 inspections" in r["answer"]["text"]                                           # the Filter count, not all data


def test_guard_requires_the_named_source_and_refuses_another(world, llm_server):  # noqa: F811
    eng, ctx, app = llm_world(world, llm_server, [
        call("quality_summary", {"preset": "today", "source_type": "device_camera"}),           # laptop asked: wrong camera
        refused_then("does not ask about source device_camera", call("quality_summary", {"preset": "today"})),
        refused_then("asks about source browser_camera",
                     call("quality_summary", {"preset": "today", "source_type": "browser_camera"})),
        answer_from_tool])
    r = ask(app, "How many laptop camera inspections were there today?")
    assert r["answer"]["mode"] == "llm" and scopes(r) == [(None, "browser_camera")]


def test_guard_allows_the_follow_up_context(world, llm_server):  # noqa: F811
    eng, ctx, app = llm_world(world, llm_server, [
        call("quality_summary", {"preset": "today", "category": FILTER}), answer_from_tool,
        call("quality_summary", {"preset": "today", "category": FILTER}), answer_from_tool])
    r1 = ask(app, "How many Filter inspections were performed today?")
    r2 = ask(app, "And how many of them were rejected?", r1["conversation_id"])
    assert r2["answer"]["mode"] == "llm" and scopes(r2) == [(FILTER, None)]


def test_guard_refuses_a_category_from_an_everyday_word_or_from_the_status_list(world, llm_server):  # noqa: F811
    eng, ctx, app = llm_world(world, llm_server, [
        call("quality_summary", {"preset": "today", "category": "Parts"}),
        refused_then("does not ask about category", call("quality_summary", {"preset": "today"})), answer_from_tool,
        call("system_status", {}),                                   # lists every category: not a reason to filter
        call("quality_summary", {"preset": "today", "category": FILTER}),
        refused_then("does not ask about category", call("quality_summary", {"preset": "today"})), answer_from_tool])
    r = ask(app, "How many parts were rejected today?")
    assert r["answer"]["mode"] == "llm" and scopes(r) == [(None, None)]
    r2 = ask(app, "How many inspections were performed today?")
    assert scopes(r2) == [(None, None), (None, None)]                # system_status, then the unfiltered summary


def test_ambiguous_questions_are_clarified_before_any_model_call(world, llm_server):  # noqa: F811
    eng, ctx, app = llm_world(world, llm_server, [call("quality_summary", {"preset": "today", "source_type": "device_camera"})])
    r = ask(app, "How many camera inspections were there today?")
    assert r["answer"]["kind"] == "clarification" and r["answer"]["mode"] == "offline" and r["sources"] == []
    assert eng.served == 0 and r["notice"] is None


def test_several_named_categories_are_left_to_the_language_model(world, llm_server):  # noqa: F811
    """Not ambiguous: the model may query each named category (offline mode asks to split the question instead)."""
    eng, ctx, app = llm_world(world, llm_server, [
        call("quality_summary", {"preset": "today", "category": PARTS}),
        call("quality_summary", {"preset": "today", "category": FILTER}), answer_from_tool])
    r = ask(app, "Compare the Parts and Filter rejections today")
    assert r["answer"]["mode"] == "llm" and scopes(r) == [(PARTS, None), (FILTER, None)]


# ---------------------------------------------------------------------------------------------------- real model (GPU)
@pytest.mark.skipif(os.environ.get("PIAD_GPU_TESTS") != "1" or not (QWEN_DIR / "model-00003-of-00003.safetensors").exists(),
                    reason="set PIAD_GPU_TESTS=1 and download the pinned Qwen3-4B model (docs/MODEL_SETUP.md)")
def test_real_qwen_answers_with_the_requested_scope(world, llm_server):  # noqa: F811
    """The pinned Qwen3-4B model (greedy, repeatable) behind the real guard. Whatever the model tries, the answer shown
    must have the scope the user asked for; the modes are reported for the review."""
    eng = real_qwen()
    s = llm_server(eng)
    ctx, app, _ = world(provider=provider_for(s, timeout=60), total_timeout_s=120)
    cat = ctx.assistant.tools.category
    cases = []

    def check(q, cid=None, want=(None, None)):
        r = ask(app, q, cid)
        got = [(cat(c) if c else None, st) for c, st in scopes(r)]
        cases.append({"q": q, "mode": r["answer"]["mode"], "kind": r["answer"]["kind"], "scopes": got})
        assert r["answer"]["kind"] in ("answer", "withheld")
        assert got and all(g == want for g in got), (q, got)
        if r["answer"]["mode"] == "llm" and r["answer"]["kind"] == "answer":
            assert r["grounding"]["verified"]
        return r
    check("How many inspections were performed today?")
    r1 = check("How many Filter inspections were performed today?", want=(FILTER, None))
    check("How many inspections were performed today across all categories?", r1["conversation_id"])
    check("How many parts were rejected today?")
    r = ask(app, "How many camera inspections were there today?")
    assert r["answer"]["kind"] == "clarification" and r["sources"] == []
    print("\nreal-model scope cases:", json.dumps(cases))

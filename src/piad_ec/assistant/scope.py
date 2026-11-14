"""Which categories and acquisition sources a question names (Phase 6.8 scope review).

Used by both the offline rules and the language-model scope guard, so that both modes read a question's scope the same
way:

- **Named explicitly:** a category by its full key (``Sim/CL/Parts``), its numbered name (``11Filter``), ``<name>
  category`` / ``category <name>`` / ``<name> line``, or the bare name. A source by its words (``laptop camera``,
  ``device camera``, ``folder`` ...).
- **Everyday words:** some category names are also ordinary words in questions ("how many *parts* ...", "*can* you ...",
  "*filter* by ..."). The bare word names the category only when it is capitalised inside a sentence ("How many Parts
  were rejected?"); in lower case, or as the first word of a sentence, it does not, and the question covers all data.
- **All data:** "all categories", "every source", "overall", "in total" and similar mean no filter, even when an earlier
  turn of the conversation used one. A category or source named in the same question still applies.
- **Ambiguous:** a bare "camera" (browser camera or device camera?) and a name that matches several categories. These
  are answered with a clarification question; nothing is narrowed silently.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

COMMON_WORDS = frozenset({"parts", "filter", "can", "section"})

SOURCE_PATTERNS = {
    "browser_camera": re.compile(r"\bbrowser(\s+camera)?\b|\blaptop\b|\bwebcams?\b", re.I),
    "device_camera": re.compile(r"\bdevice\s+cameras?\b|\busb\s+cameras?\b|\blogitech\b|\bworkstation\s+cameras?\b", re.I),
    "folder": re.compile(r"\bfolders?\b|\bpre-?recorded\b|\breplay(s|ed)?\b", re.I),
    "api_upload": re.compile(r"\bapi\b|\buploads?\b|\buploaded\b", re.I),
}
CAMERA_WORD = re.compile(r"\bcameras?\b", re.I)
CAMERA_DROPS = re.compile(r"\b(drops?|dropped|frames?)\b", re.I)      # frame drops are reported for every camera source
_EVERY = r"\b(all|every|each|any)\s+(of\s+)?(the\s+)?"
_TOTAL = (r"|\boverall\b|\bin\s+total\b|\ball\s+(the\s+)?(data|records|inspections|items|parts)\b"
          r"|\bwhole\s+(line|system|plant)\b|\bno\s+filters?\b|\bwithout\s+(a\s+|any\s+)?filters?\b")
ALL_CATEGORIES = re.compile(_EVERY + r"(categor(y|ies)|lines?)\b|\bacross\s+(all\s+|the\s+)?categor(y|ies)\b"
                            r"|\b(regardless|irrespective)\s+of\s+(the\s+)?categor(y|ies)\b" + _TOTAL, re.I)
ALL_SOURCES = re.compile(_EVERY + r"sources?\b|\bacross\s+(all\s+|the\s+)?sources\b"
                         r"|\b(regardless|irrespective)\s+of\s+(the\s+)?sources?\b" + _TOTAL, re.I)


@dataclass
class Scope:
    categories: list[str] = field(default_factory=list)        # known category keys named explicitly
    ambiguous_categories: dict[str, list[str]] = field(default_factory=dict)   # name -> several matching keys
    sources: list[str] = field(default_factory=list)
    generic_camera: bool = False                                # "camera" without saying which camera source
    all_categories: bool = False
    all_sources: bool = False

    @property
    def needs_clarification(self) -> bool:
        return bool(self.ambiguous_categories) or (self.generic_camera and not self.all_sources)


def _base(key: str) -> str:
    return key.split("/")[-1].lstrip("0123456789")


def _word(name: str) -> str:
    return re.escape(name).replace("_", "[_ ]")


def _sentence_start(text: str, pos: int) -> bool:
    before = text[:pos].rstrip(" \t\"'(")
    return not before or before[-1] in ".!?:;\n"


def _bare_mention(text: str, name: str) -> bool:
    if name.lower() not in COMMON_WORDS:
        return re.search(rf"(?<![\w/]){_word(name)}(?![\w/])", text, re.I) is not None
    cap = name[0].upper() + name[1:]
    return any(not _sentence_start(text, m.start()) for m in re.finditer(rf"(?<![\w/]){_word(cap)}(?![\w/])", text))


def parse(text: str, known_categories: list[str]) -> Scope:
    t = text or ""
    sc = Scope(all_categories=bool(ALL_CATEGORIES.search(t)), all_sources=bool(ALL_SOURCES.search(t)))
    by_name: dict[str, list[str]] = {}
    for k in known_categories:
        by_name.setdefault(_base(k).lower(), []).append(k)
    for k in known_categories:
        short, base = k.split("/")[-1], _base(k)
        exact = re.search(rf"(?<![\w/]){re.escape(k)}(?![\w/])", t, re.I) or (
            short != base and re.search(rf"(?<![\w/]){re.escape(short)}(?![\w/])", t, re.I))
        if exact:
            sc.categories.append(k)
            continue
        qualified = re.search(rf"(?<![\w/]){_word(base)}\s+(category|line)\b|\bcategory\s+{_word(base)}(?![\w/])", t, re.I)
        if qualified or _bare_mention(t, base):
            group = by_name[base.lower()]
            if len(group) > 1:
                sc.ambiguous_categories[base] = group
            else:
                sc.categories.append(k)
    sc.sources = [s for s, rx in SOURCE_PATTERNS.items() if rx.search(t)]
    sc.generic_camera = (bool(CAMERA_WORD.search(t)) and not {"browser_camera", "device_camera"} & set(sc.sources)
                         and not CAMERA_DROPS.search(t))
    return sc


def clarification(sc: Scope) -> str:
    parts = []
    for name, keys in sc.ambiguous_categories.items():
        parts.append(f"\"{name}\" matches several categories ({', '.join(keys)}); which one do you mean?")
    if sc.generic_camera and not sc.all_sources:
        parts.append("Which camera do you mean: the browser camera (a laptop camera, through the dashboard) or the device "
                     "camera (attached to the workstation)? You can also ask about all sources.")
    return "I need one detail before answering, so that the figures are not narrowed to the wrong data. " + " ".join(parts)

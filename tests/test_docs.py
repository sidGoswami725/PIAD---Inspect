"""Documentation checks (beginner guides): links and anchors resolve, every documented ``scripts/demo.sh`` command is
accepted by the real argument parser, and the repository paths the guides name exist. Nothing is executed."""
from __future__ import annotations

import argparse
import re
import shlex

import pytest

from piad_ec import PROJECT_ROOT

# Release: the guides shipped in docs/ (the development project's research and video documents are not included).
GUIDES = ["INSTALLATION", "MODEL_SETUP", "RUN_SYSTEM", "END_TO_END_TESTING", "CAMERA_SETUP", "ASSISTANT_GUIDE",
          "TROUBLESHOOTING"]
LINKED = [PROJECT_ROOT / "README.md", PROJECT_ROOT / "industrial-models" / "README.md", PROJECT_ROOT / "THIRD_PARTY_NOTICES.md",
          PROJECT_ROOT / "docs" / "WINDOWS_SETUP.md",
          *[PROJECT_ROOT / "docs" / f"{g}.md" for g in GUIDES]]


def slug(heading: str) -> str:
    """GitHub-style heading anchor."""
    h = re.sub(r"[`*_]", "", heading.strip().lower())
    h = re.sub(r"[^\w\- ]", "", h)
    return h.replace(" ", "-")


def anchors(path) -> set[str]:
    out, in_code = set(), False
    for line in path.read_text().splitlines():
        if line.startswith("```"):
            in_code = not in_code
        elif not in_code and line.startswith("#"):
            out.add(slug(line.lstrip("#")))
    return out


def test_guides_exist():
    for g in GUIDES:
        assert (PROJECT_ROOT / "docs" / f"{g}.md").is_file(), g


@pytest.mark.parametrize("doc", LINKED, ids=lambda p: p.name)
def test_relative_links_and_anchors_resolve(doc):
    bad = []
    for target in re.findall(r"\]\(([^)\s]+)\)", doc.read_text()):
        if re.match(r"^[a-z]+://", target) or target.startswith("mailto:"):
            continue
        file_part, _, anchor = target.partition("#")
        dest = (doc.parent / file_part).resolve() if file_part else doc
        if not dest.exists():
            bad.append(target)
        elif anchor and dest.suffix == ".md" and anchor not in anchors(dest):
            bad.append(target)
    assert not bad, f"{doc.name}: {bad}"


def _demo_parser(monkeypatch):
    """The real ``scripts/demo.sh`` parser, captured from ``piad_ec.ops.__main__.main`` without running a command."""
    from piad_ec.ops import __main__ as ops_main
    captured = {}
    original = argparse.ArgumentParser.parse_args

    def capture(self, args=None, namespace=None):
        captured["parser"] = self
        raise SystemExit(0)
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", capture)
    with pytest.raises(SystemExit):
        ops_main.main([])
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", original)
    return captured["parser"]


def test_every_documented_demo_command_is_accepted_by_the_parser(monkeypatch):
    parser = _demo_parser(monkeypatch)
    seen, bad = 0, []
    for g in GUIDES:
        text = (PROJECT_ROOT / "docs" / f"{g}.md").read_text()
        for m in re.finditer(r"scripts/demo\.sh ([^`|\n#]*)", text):
            cmd = m.group(1).strip().rstrip("\\").strip()
            if not cmd or cmd.startswith("<command>") or cmd.startswith("="):
                continue
            cmd = re.sub(r"<[^>]+>", "x", cmd)                      # placeholders such as <session-id>
            cmd = cmd.split(" or ")[0].split(";")[0].strip()        # prose after the command
            try:
                tokens = shlex.split(cmd)
            except ValueError:
                bad.append((g, cmd))
                continue
            seen += 1
            try:
                parser.parse_args(tokens)
            except SystemExit:
                bad.append((g, cmd))
    assert seen > 15 and not bad, bad


def test_repository_paths_named_in_the_guides_exist():
    prefixes = ("configs/", "scripts/", "docs/", "src/piad_ec/", "tests/", "data/demo/", "requirements", "industrial-models/")
    missing = set()
    for g in GUIDES:
        for p in re.findall(r"`([A-Za-z0-9_./\-]+)`", (PROJECT_ROOT / "docs" / f"{g}.md").read_text()):
            if p.startswith(prefixes) and "<" not in p and "*" not in p and "…" not in p:
                if not (PROJECT_ROOT / p).exists():
                    missing.add(p)
    assert not missing, sorted(missing)

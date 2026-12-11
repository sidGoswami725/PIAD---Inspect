"""Immutable model registry (industrial-models/configs/model_registry.yaml).

Entries are append-only: an id is never re-used or edited, files are identified by SHA-256 and registered checkpoint
files are made read-only on disk. Derived serving variants (e.g. coreset prefixes) are new ids that reference their
base entry; base checkpoints are never rewritten.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import yaml

from piad_ec import PROJECT_ROOT, model_config, model_path
from piad_ec.data.imageio import sha256_file

REGISTRY = model_config("model_registry.yaml")


def _file(root: Path, rel: str) -> Path:
    """A registered file: in the models folder (industrial-models/) for the project, under ``root`` otherwise (tests)."""
    return model_path(rel) if Path(root) == PROJECT_ROOT else Path(root) / rel


class RegistryError(ValueError):
    pass


def load_registry(path: Path = REGISTRY) -> dict:
    if not Path(path).is_file():
        return {"models": {}}
    d = yaml.safe_load(Path(path).read_text()) or {}
    d.setdefault("models", {})
    return d


def entry_digest(entry: dict) -> str:
    """Hash of an entry's content (excluding its own digest) - detects any later edit."""
    e = {k: v for k, v in entry.items() if k != "entry_sha256"}
    return hashlib.sha256(json.dumps(e, sort_keys=True, default=str).encode()).hexdigest()


def add_entry(model_id: str, entry: dict, path: Path = REGISTRY, root: Path = PROJECT_ROOT, make_read_only: bool = True) -> dict:
    """Append ``model_id``; verify every listed file; refuse re-use of an id; optionally chmod files read-only."""
    reg = load_registry(path)
    if model_id in reg["models"]:
        raise RegistryError(f"{model_id} is already registered; registry entries are immutable")
    for f in entry.get("files", []):
        p = _file(root, f["path"])
        if sha256_file(p) != f["sha256"]:
            raise RegistryError(f"{f['path']}: SHA-256 differs from the recorded value")
    entry = {**entry, "entry_sha256": None}
    entry["entry_sha256"] = entry_digest(entry)
    reg["models"][model_id] = entry
    tmp = Path(str(path) + ".tmp")
    tmp.write_text("# IMMUTABLE MODEL REGISTRY - append-only; written by scripts/16_register_models.py (D58).\n"
                   + yaml.safe_dump(reg, sort_keys=False, width=140))
    os.replace(tmp, path)
    if make_read_only:
        for f in entry.get("files", []):
            p = _file(root, f["path"])
            p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    return entry


def add_derived_entry(model_id: str, base_id: str, derived: dict, path: Path = REGISTRY,
                      root: Path = PROJECT_ROOT) -> dict:
    """Register a serving configuration derived from ``base_id`` without new weights: the entry re-lists the base's
    files (same SHA-256), records the base entry digest and the serving parameters. The base must be intact."""
    reg = load_registry(path)
    probs = verify_entry(base_id, reg, root)
    if probs:
        raise RegistryError(f"base {base_id} not intact: {probs[:3]}")
    if "serving" not in derived:
        raise RegistryError("a derived entry needs a 'serving' section")
    base = reg["models"][base_id]
    entry = {"derived_from": base_id, "base_entry_sha256": base["entry_sha256"],
             **{k: base[k] for k in ("model", "protocol", "seed", "model_config_sha256", "score_direction")},
             **derived, "files": base["files"]}
    return add_entry(model_id, entry, path=path, root=root, make_read_only=False)


def verify_entry(model_id: str, reg: dict | None = None, root: Path = PROJECT_ROOT, check_files: bool = True) -> list[str]:
    """Return a list of problems (empty = ok): edited entry, missing/changed/writable files."""
    reg = reg or load_registry()
    e = reg["models"].get(model_id)
    if e is None:
        return [f"{model_id} not registered"]
    probs = []
    if e.get("entry_sha256") != entry_digest(e):
        probs.append(f"{model_id}: entry content changed after registration")
    if check_files:
        for f in e.get("files", []):
            p = _file(root, f["path"])
            if not p.is_file():
                probs.append(f"{f['path']}: missing")
                continue
            if p.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
                probs.append(f"{f['path']}: writable (registered files must be read-only)")
            if sha256_file(p) != f["sha256"]:
                probs.append(f"{f['path']}: SHA-256 changed")
    return probs


def checkpoint_for(model_id: str, category_key: str, reg: dict | None = None, root: Path = PROJECT_ROOT) -> tuple[Path, str]:
    """Verified checkpoint path + SHA-256 of one category of a registered model."""
    reg = reg or load_registry()
    e = reg["models"][model_id]
    for f in e["files"]:
        if f.get("category_key") == category_key:
            p = _file(root, f["path"])
            if sha256_file(p) != f["sha256"]:
                raise RegistryError(f"{f['path']}: SHA-256 changed since registration")
            return p, f["sha256"]
    raise RegistryError(f"{model_id} has no checkpoint for {category_key}")

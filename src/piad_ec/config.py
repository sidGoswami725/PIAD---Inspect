"""Configuration loading and hashing."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import yaml

from piad_ec import PROJECT_ROOT


def load_yaml(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    with open(p, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def config_hash(cfg: dict) -> str:
    """Stable SHA-256 of a config dict (key order independent)."""
    blob = json.dumps(cfg, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(blob).hexdigest()


def torch_release(version: str) -> str:
    """PyTorch release without its local build label: ``2.14.0+cu130`` and ``2.14.0+cpu`` -> ``2.14.0``."""
    return str(version).split("+", 1)[0]


def align_torch_build(current: dict, stored: dict) -> dict:
    """``current`` with its ``torch`` value replaced by the ``stored`` one when the two differ ONLY in PyTorch's local
    build label (CUDA and CPU builds of the same release, e.g. ``2.14.0+cu130`` / ``2.14.0+cpu``; Windows CPU
    deployment, docs/WINDOWS_SETUP.md). Nothing else is touched: any other difference (including another PyTorch
    release) remains, so an equality or hash check on the result still fails on it."""
    a, b = current.get("torch"), stored.get("torch")
    if isinstance(a, str) and isinstance(b, str) and a != b and torch_release(a) == torch_release(b):
        return {**current, "torch": b}
    return current


def dataset_root(cfg: dict) -> Path:
    """PIAD dataset root: ``PIAD_DATASET_ROOT`` (environment) if set, else ``dataset.root`` of the config. A relative
    path is resolved against the project folder (release: default ``data/PIAD_dataset``)."""
    v = os.environ.get("PIAD_DATASET_ROOT") or cfg["dataset"]["root"]
    root = Path(v).expanduser()
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    if not root.is_dir():
        raise FileNotFoundError(f"PIAD dataset root not found or not a directory: {root} - put the dataset there, "
                                "or set PIAD_DATASET_ROOT / dataset.root in configs/dataset/piad.yaml (docs/MODEL_SETUP.md)")
    return root

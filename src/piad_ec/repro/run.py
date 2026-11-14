"""Run tracking: every script execution writes runs/<name>/<run_id>/run_manifest.json and appends
one row to docs/EXPERIMENT_REGISTRY.md (failed runs included - nothing is cherry-picked)."""
from __future__ import annotations

import datetime as dt
import importlib.metadata as md
import json
import time
import os
import platform
import random
import shlex
import subprocess
import sys
from pathlib import Path

import numpy as np

from piad_ec import PROJECT_ROOT
from piad_ec.config import config_hash
from piad_ec.data.imageio import sha256_file

REGISTRY = PROJECT_ROOT / "docs" / "EXPERIMENT_REGISTRY.md"
DATASET_MANIFEST = PROJECT_ROOT / "data" / "metadata" / "piad_files_manifest.csv"


def _cmd(args: list[str]) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, cwd=PROJECT_ROOT,
                              timeout=30).stdout.strip()
    except Exception as e:  # noqa: BLE001
        return f"unavailable ({e!r})"


CODE_PATHS = ("src/", "scripts/", "configs/", "tests/", "pyproject.toml", "requirements")


def git_state() -> dict:
    """`dirty` reflects uncommitted changes to code/config/dependencies only. Generated outputs
    (data/, reports/, runs/, docs/ incl. the registry) are listed in `status` but do not set it."""
    commit = _cmd(["git", "rev-parse", "HEAD"])
    status = _cmd(["git", "status", "--porcelain"]).splitlines()
    code_changes = [ln for ln in status if ln[3:].strip('"').startswith(CODE_PATHS)]
    return {"commit": commit or None, "dirty": bool(code_changes), "dirty_code_files": code_changes[:50],
            "status": status[:100]}


def hardware() -> dict:
    cpu = ""
    try:
        for ln in Path("/proc/cpuinfo").read_text().splitlines():
            if ln.startswith("model name"):
                cpu = ln.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    mem_kb = None
    try:
        for ln in Path("/proc/meminfo").read_text().splitlines():
            if ln.startswith("MemTotal"):
                mem_kb = int(ln.split()[1])
    except OSError:
        pass
    gpu = _cmd(["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"])
    return {"cpu": cpu, "logical_cpus": os.cpu_count(), "ram_gb": round(mem_kb / 1024**2, 1) if mem_kb else None,
            "gpu": gpu, "platform": platform.platform(), "python": sys.version.split()[0],
            "executable": sys.executable}


def packages() -> dict:
    return dict(sorted((d.metadata["Name"], d.version) for d in md.distributions()))


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)


class RunContext:
    def __init__(self, name: str, config: dict, config_files: list[str], seed: int | None = None,
                 protocol: str = "-", notes: str = ""):
        self.name = name
        for attempt in range(30):  # run ids have 1 s resolution: two runs of one script started in the same
            now = dt.datetime.now(dt.timezone.utc)  # second must not share (or overwrite) a run directory
            self.run_id = f"{now:%Y%m%dT%H%M%SZ}_{name}"
            self.dir = PROJECT_ROOT / "runs" / name / self.run_id
            try:
                self.dir.mkdir(parents=True, exist_ok=False)
                break
            except FileExistsError:
                if attempt == 29:
                    raise
                time.sleep(1.0 - now.microsecond / 1e6 + 0.01)
        self.protocol = protocol
        self.seed = seed
        if seed is not None:
            set_seed(seed)
        self.manifest = {
            "run_id": self.run_id,
            "script": name,
            "command": " ".join(shlex.quote(a) for a in [sys.executable] + sys.argv),
            "started_utc": now.isoformat(),
            "seed": seed,
            "protocol": protocol,
            "notes": notes,
            "config_files": config_files,
            "config": config,
            "config_sha256": config_hash(config),
            "git": git_state(),
            "hardware": hardware(),
            "packages": packages(),
            "dataset_manifest_sha256": sha256_file(DATASET_MANIFEST) if DATASET_MANIFEST.is_file() else None,
            "outputs": {},
        }

    def record_input(self, path: str | Path, label: str = "") -> None:
        """Record SHA-256 of an input file (split manifests, predictions, ...) for traceability."""
        p = Path(path)
        rel = str(p.resolve().relative_to(PROJECT_ROOT)) if p.resolve().is_relative_to(PROJECT_ROOT) else str(p)
        self.manifest.setdefault("inputs", {})[label or rel] = {"path": rel, "sha256": sha256_file(p)}

    def record_output(self, path: str | Path) -> None:
        p = Path(path)
        rel = str(p.resolve().relative_to(PROJECT_ROOT)) if p.resolve().is_relative_to(PROJECT_ROOT) else str(p)
        self.manifest["outputs"][rel] = sha256_file(p)

    def finish(self, status: str = "completed", summary: str = "", key_outputs: str = "") -> Path:
        self.manifest["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        self.manifest["status"] = status
        self.manifest["summary"] = summary
        out = self.dir / "run_manifest.json"
        out.write_text(json.dumps(self.manifest, indent=2, default=str))
        self._append_registry(status, summary, key_outputs)
        return out

    def _append_registry(self, status: str, summary: str, key_outputs: str) -> None:
        g = self.manifest["git"]
        commit = (g["commit"] or "none")[:10] + ("+dirty" if g["dirty"] else "")
        row = (f"| {self.run_id} | {self.manifest['started_utc'][:19]}Z | {self.name} | {self.protocol} | "
               f"{self.seed if self.seed is not None else '-'} | {commit} | {status} | "
               f"{key_outputs or '-'} | {summary.replace('|', '/') or '-'} |\n")
        with open(REGISTRY, "a", encoding="utf-8") as fh:
            fh.write(row)

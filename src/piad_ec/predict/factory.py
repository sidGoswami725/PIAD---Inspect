"""Build per-category model factories from industrial-models/configs/<model>.yaml (+ weights.yaml)."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from piad_ec import model_path
from piad_ec.predict.data import CategorySplit
from piad_ec.predict.interface import AnomalyModel

MODEL_NAMES = ("synthetic", "padim", "patchcore", "efficientad")


def weights_spec(model_cfg: dict, weights_cfg: dict) -> dict:
    key = model_cfg["model"]["weights"]
    if key not in weights_cfg["weights"]:
        raise KeyError(f"weights {key!r} not listed in industrial-models/configs/weights.yaml")
    spec = dict(weights_cfg["weights"][key])
    spec["key"] = key
    spec["path"] = model_path(spec["local_path"])
    return spec


def build_factory(model_cfg: dict, seed: int, weights_cfg: dict | None = None, device: str | None = None,
                  allow_random_init: bool = False) -> tuple[Callable[[CategorySplit], AnomalyModel], dict]:
    """Return (factory, provenance). Real models verify the pinned weights file before anything else runs."""
    name = model_cfg["model"]["name"]
    if name not in MODEL_NAMES:
        raise ValueError(f"unknown model {name!r}; expected one of {MODEL_NAMES}")
    if name == "synthetic":
        from piad_ec.predict.synthetic import RandomSyntheticModel
        size = int(model_cfg["model"]["map_size"])
        return (lambda cs: RandomSyntheticModel(seed=seed, map_size=size)), {"weights": None}
    from piad_ec.predict.anomalib_models import ADAPTERS as _A, verify_weights
    from piad_ec.predict.efficientad import EfficientAdAdapter
    ADAPTERS = {**_A, "efficientad": EfficientAdAdapter}
    cfg = {k: v for k, v in model_cfg["model"].items() if k not in ("name", "weights")}
    if allow_random_init:
        return (lambda cs: ADAPTERS[name](cfg, None, None, device, seed, allow_random_init=True)), \
            {"weights": "RANDOM INIT (software test)"}
    if weights_cfg is None:
        raise ValueError("weights_cfg is required for pretrained models")
    spec = weights_spec(model_cfg, weights_cfg)
    verify_weights(Path(spec["path"]), spec["sha256"])
    prov = {"weights": {k: str(v) for k, v in spec.items()}}
    return (lambda cs: ADAPTERS[name](cfg, spec["path"], spec["sha256"], device, seed)), prov

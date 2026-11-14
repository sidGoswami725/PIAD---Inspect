"""Model interface used by the prediction runner.

A model is created per category, fitted on that category's ``fit`` images only, and then asked to score
``val`` and ``test`` images. The interface receives image *paths* only: no labels, masks or defect-subset
names exist anywhere in it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from piad_ec.eval.core import HIGHER_IS_ANOMALOUS, LOWER_IS_ANOMALOUS


@dataclass
class ImagePrediction:
    """One image's raw (un-normalised, un-thresholded) output.

    ``source`` is the path the model actually read; the runner checks it against the requested path so a
    re-ordered or dropped batch element cannot silently attach a score to the wrong image.
    """
    source: Path
    score: float
    anomaly_map: np.ndarray | None = None


class AnomalyModel(ABC):
    name: str = "abstract"
    score_direction: str = HIGHER_IS_ANOMALOUS
    produces_maps: bool = True
    synthetic: bool = False  # True for software-test models; outputs are bannered and never results
    checkpoint_suffix: str = ".pt"

    @abstractmethod
    def fit(self, images: list[Path]) -> dict:
        """Fit on normal images (paths). Returns a JSON-serialisable summary of the fitted state."""

    @abstractmethod
    def predict(self, images: list[Path]) -> list[ImagePrediction]:
        """Score a batch. Must return one prediction per input, in input order, with ``source`` set."""

    @abstractmethod
    def config(self) -> dict:
        """Complete, JSON-serialisable hyper-parameters (everything needed to rebuild the model)."""

    def save(self, path: Path) -> None:  # pragma: no cover - optional
        raise NotImplementedError(f"{self.name} does not support checkpoints")

    def load(self, path: Path) -> None:  # pragma: no cover - optional
        raise NotImplementedError(f"{self.name} does not support checkpoints")

    def runtime_info(self) -> dict:
        """Device / memory information recorded with the runtimes (override in GPU models)."""
        return {"device": "cpu"}


def check_direction(direction: str) -> str:
    if direction not in (HIGHER_IS_ANOMALOUS, LOWER_IS_ANOMALOUS):
        raise ValueError(f"invalid score_direction {direction!r}")
    return direction

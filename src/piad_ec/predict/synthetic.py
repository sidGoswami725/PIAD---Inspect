"""Content-free SYNTHETIC model for software tests of the prediction pipeline.

Scores and maps are pseudo-random numbers seeded by the SHA-256 of each image file's bytes (so identical
files get identical outputs and the result is independent of where the dataset is mounted). The model
learns nothing; its outputs carry no information about anomalies. Every predictions directory it writes is
marked ``synthetic: true`` and every report is bannered as a software test.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image

from piad_ec.predict.interface import AnomalyModel, ImagePrediction


class RandomSyntheticModel(AnomalyModel):
    name = "synthetic-random"
    synthetic = True
    checkpoint_suffix = ".json"

    def __init__(self, seed: int = 0, map_size: int = 64, produce_maps: bool = True):
        self.seed = int(seed)
        self.map_size = int(map_size)
        self.produces_maps = bool(produce_maps)
        self._fitted = False
        self._n_fit = 0

    def config(self) -> dict:
        return {"seed": self.seed, "map_size": self.map_size, "produce_maps": self.produces_maps,
                "note": "content-free pseudo-random outputs (software test)"}

    def fit(self, images: list[Path]) -> dict:
        for p in images:  # checks readability only; nothing is learned
            with Image.open(p) as im:
                im.verify()
        self._fitted, self._n_fit = True, len(images)
        return {"n_images": len(images), "learned": False}

    def predict(self, images: list[Path]) -> list[ImagePrediction]:
        if not self._fitted:
            raise RuntimeError("fit() must be called before predict()")
        out = []
        for p in images:
            digest = hashlib.sha256(Path(p).read_bytes()).digest()
            rng = np.random.default_rng([self.seed, int.from_bytes(digest[:8], "little")])
            score = float(rng.normal())
            amap = rng.random((self.map_size, self.map_size), dtype=np.float32) if self.produces_maps else None
            out.append(ImagePrediction(Path(p), score, amap))
        return out

    def save(self, path: Path) -> None:
        Path(path).write_text(json.dumps({"model": self.name, "config": self.config(), "n_fit": self._n_fit}))

    def load(self, path: Path) -> None:
        d = json.loads(Path(path).read_text())
        if d["config"] != self.config():
            raise ValueError("checkpoint was written with a different configuration")
        self._fitted, self._n_fit = True, d["n_fit"]

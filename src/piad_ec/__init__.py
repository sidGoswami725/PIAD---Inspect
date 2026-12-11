"""piad_ec: edge-cloud anomaly detection research utilities for the PIAD dataset."""
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# All model assets (trained checkpoints, pretrained networks, model configurations, registry, checksums) live in
# <project>/industrial-models (industrial-models/README.md). PIAD_MODELS_DIR may point elsewhere (absolute, or relative
# to the project root). The registry records checkpoint paths as "models/<...>" (immutable entries): that prefix means
# "inside the models folder".
MODELS_DIR_NAME = "industrial-models"


def models_dir() -> Path:
    v = os.environ.get("PIAD_MODELS_DIR")
    p = Path(v) if v else PROJECT_ROOT / MODELS_DIR_NAME
    return p if p.is_absolute() else PROJECT_ROOT / p


def model_path(rel: str | Path) -> Path:
    """Physical location of a model file recorded as ``models/<sub-path>`` (registry, weights.yaml)."""
    p = Path(rel)
    if p.is_absolute():
        return p
    parts = p.parts
    if parts and parts[0] in ("models", MODELS_DIR_NAME):
        return models_dir().joinpath(*parts[1:])
    return PROJECT_ROOT / p


def model_config(name: str) -> Path:
    """A model configuration file (patchcore.yaml, efficientad.yaml, weights.yaml, model_registry.yaml ...)."""
    return models_dir() / "configs" / name


def evaluation_results(eval_run: str) -> Path:
    """Stored evaluation of a model run (results.json: the calibrated decision thresholds)."""
    return models_dir() / "evaluation" / eval_run / "results.json"


def prediction_file(predict_run: str, name: str = "image_scores.csv") -> Path:
    """Stored per-image scores of a model run (validation scores and reference scores)."""
    return models_dir() / "predictions" / predict_run / name


__version__ = "0.1.0"

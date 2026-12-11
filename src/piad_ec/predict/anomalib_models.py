"""PaDiM and PatchCore adapters around the anomalib 2.7 *torch* modules.

Why not ``anomalib.engine.Engine``: its default post-processor normalises scores and derives thresholds from
validation data (and its evaluator reads labels/masks). Our protocol fixes thresholds from validation normals
only (EVALUATION_PROTOCOL.md §5), so the adapters return the models' RAW outputs:
  * PaDiM     : anomaly map = Gaussian-blurred (sigma 4) Mahalanobis distance, bilinearly upsampled to the
                input size; image score = max of that map (anomalib ``PadimModel.forward``).
  * PatchCore : anomaly map = nearest-neighbour patch distance, nearest-upsampled + blurred; image score =
                re-weighted max patch distance (anomalib ``PatchcoreModel.compute_anomaly_score``).
Higher = more anomalous for both. No normalisation, no thresholding, no labels.

Pretrained weights are never downloaded implicitly: the backbone is built with ``pre_trained=False`` and
weights are loaded from a local file whose SHA-256 must match ``industrial-models/configs/weights.yaml``. Random-init
backbones are allowed only with ``allow_random_init=True`` (software tests of the adapter).
"""
from __future__ import annotations

import os

os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")  # deterministic cuBLAS (must precede CUDA init)

import hashlib  # noqa: E402
import importlib.metadata as md  # noqa: E402
import random  # noqa: E402
import time  # noqa: E402
import warnings  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
import torch  # noqa: E402
from PIL import Image  # noqa: E402
from torchvision.transforms.v2 import functional as TF  # noqa: E402

from piad_ec.data.imageio import sha256_file  # noqa: E402
from piad_ec.predict.interface import AnomalyModel, ImagePrediction  # noqa: E402

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
_ALLOWED_UNEXPECTED_PREFIXES = ("fc.", "layer4.")  # classifier / unused stage of the full checkpoint


def decode_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.array(im.convert("RGB"))  # writable copy


def preprocess_rgb(arrs: list[np.ndarray], size: int, device: torch.device, normalize: bool) -> torch.Tensor:
    """Full-image square resize (bilinear, antialias) to ``size`` (D24); ImageNet normalisation if requested."""
    out = []
    for a in arrs:  # images may differ in size (e.g. Lamp good 2160 px): resize one by one
        t = torch.from_numpy(a).permute(2, 0, 1).to(device)
        t = TF.to_dtype(t, torch.float32, scale=True)
        t = TF.resize(t, [size, size], interpolation=TF.InterpolationMode.BILINEAR, antialias=True)
        out.append(TF.normalize(t, IMAGENET_MEAN, IMAGENET_STD) if normalize else t)
    return torch.stack(out)


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)  # anomalib SparseRandomProjection -> sklearn sample_without_replacement(random_state=None)
    torch.manual_seed(seed)  # PaDiM feature subset (randperm), k-center start (randint), projection (Binomial)
    torch.cuda.manual_seed_all(seed)


def set_deterministic() -> dict:
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False
    # Full FP32 (D30): with cuDNN TF32 convolutions (PyTorch default) PatchCore scores varied by up to 0.37 %
    # between batch sizes on the pilot category; with TF32 off by ~1e-6.
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.use_deterministic_algorithms(True, warn_only=True)
    return {"cudnn_deterministic": True, "cudnn_benchmark": False, "deterministic_algorithms": "warn_only",
            "cudnn_allow_tf32": False, "matmul_allow_tf32": False,
            "CUBLAS_WORKSPACE_CONFIG": os.environ.get("CUBLAS_WORKSPACE_CONFIG")}


def verify_weights(path: Path, sha256: str) -> None:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"pretrained weights not found at {path}. They are not downloaded automatically; "
                                "install them: put the separate industrial-models model folder into the project folder, then run python scripts/install_models.py (industrial-models/README.md).")
    got = sha256_file(path)
    if got != sha256:
        raise ValueError(f"weights checksum mismatch for {path}: {got} != {sha256}")


def load_backbone_weights(feature_extractor: torch.nn.Module, path: Path) -> dict:
    """Load a full timm/torchvision checkpoint into a ``features_only`` network; strict about missing keys."""
    from safetensors.torch import load_file
    sd = load_file(str(path)) if str(path).endswith(".safetensors") else torch.load(path, weights_only=True)
    missing, unexpected = feature_extractor.load_state_dict(sd, strict=False)
    bad = [k for k in unexpected if not k.startswith(_ALLOWED_UNEXPECTED_PREFIXES)]
    if missing or bad:
        raise ValueError(f"backbone weights do not match the network: missing={missing[:5]} unexpected={bad[:5]}")
    return {"n_loaded": len(sd) - len(unexpected), "n_ignored": len(unexpected)}


# anomalib MultiVariateGaussian: cov = sample_cov + 0.01*I, then + 1e-5*I before inversion
COV_FLOOR = 0.01 + 1e-5


def covariance_diagnostics(inv_covariance: torch.Tensor, n_samples: int) -> dict:
    """Per-position spectrum of the PaDiM covariances, from their inverses (float64).

    ``floor_fraction``: share of covariance eigenvalues within 1 % of the regularisation floor, i.e. directions
    with (almost) no sample variance, where the Mahalanobis distance is set by the regulariser, not by data.
    A sample covariance from n samples has rank <= n - 1, so at least max(0, C - n + 1) of C eigenvalues sit at
    the floor (``expected_min_floor_fraction``).
    """
    inv = inv_covariance.detach().double()
    sym_err = float((inv - inv.transpose(-1, -2)).abs().max())
    ev = torch.linalg.eigvalsh(0.5 * (inv + inv.transpose(-1, -2)))  # eigenvalues of the inverse
    finite = bool(torch.isfinite(ev).all())
    pd = bool((ev > 0).all())
    cov_ev = 1.0 / ev.clamp_min(1e-300)
    cond = (ev.max(-1).values / ev.min(-1).values.clamp_min(1e-300))
    c = inv.shape[-1]
    q = torch.tensor([0.0, 0.5, 1.0], dtype=torch.float64, device=cond.device)
    return {"n_positions": int(inv.shape[0]), "n_features": int(c), "n_samples_per_position": int(n_samples),
            "finite": finite, "positive_definite": pd, "max_asymmetry": sym_err,
            "condition_number_min_median_max": [float(x) for x in torch.quantile(cond, q)],
            "cov_eigenvalue_min": float(cov_ev.min()), "cov_eigenvalue_max": float(cov_ev.max()),
            "floor_fraction": float((cov_ev <= COV_FLOOR * 1.01).double().mean()),
            "expected_min_floor_fraction": max(0, c - n_samples + 1) / c}


class _AnomalibAdapter(AnomalyModel):
    produces_maps = True
    checkpoint_suffix = ".pt"
    _fitted_keys: tuple[str, ...] = ()

    def __init__(self, cfg: dict, weights_file: str | Path | None = None, weights_sha256: str | None = None,
                 device: str | None = None, seed: int = 0, allow_random_init: bool = False, decode_workers: int = 8):
        self.cfg = dict(cfg)
        self.seed = int(seed)
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        self.decode_workers = decode_workers
        self.weights_file = Path(weights_file) if weights_file else None
        self.weights_sha256 = weights_sha256
        if self.weights_file is None and not allow_random_init:
            raise ValueError(f"{self.name}: no pretrained weights file given (random init requires allow_random_init=True)")
        if self.weights_file is not None:
            if not weights_sha256:
                raise ValueError("weights_sha256 is required with weights_file")
            verify_weights(self.weights_file, weights_sha256)
        self.determinism = set_deterministic()
        seed_everything(self.seed)
        self.model = self._build().to(self.device)
        self.weights_info = (load_backbone_weights(self.model.feature_extractor.feature_extractor, self.weights_file)
                             if self.weights_file else {"random_init": True})
        self.model.to(self.device)
        self._fitted = False

    # -- to implement
    def _build(self) -> torch.nn.Module:
        raise NotImplementedError

    def _finish_fit(self) -> dict:
        raise NotImplementedError

    # -- common
    def config(self) -> dict:
        return {**self.cfg, "seed": self.seed, "weights_sha256": self.weights_sha256,
                "random_init": self.weights_file is None, "numerics": self.determinism,
                "anomalib": md.version("anomalib"), "torch": str(torch.__version__), "timm": md.version("timm")}

    _normalize_input = True  # ImageNet normalisation in preprocessing (EfficientAD normalises inside its model)

    def _decode(self, paths: list[Path]) -> list[np.ndarray]:
        with ThreadPoolExecutor(self.decode_workers) as ex:
            return list(ex.map(decode_rgb, paths))

    def _preprocess(self, arrs: list[np.ndarray]) -> torch.Tensor:
        return preprocess_rgb(arrs, int(self.cfg["image_size"]), self.device, self._normalize_input)

    def _load(self, paths: list[Path]) -> torch.Tensor:
        return self._preprocess(self._decode(paths))

    def _forward(self, x: torch.Tensor):
        return self.model(x)

    @torch.no_grad()
    def timed_single(self, path: Path) -> tuple[ImagePrediction, dict]:
        """Batch-1 inference with per-stage wall-clock times in ms (decode, preprocess, inference, postprocess).
        GPU work is synchronised at each stage boundary so the stages are separated; outputs equal predict([path])."""
        if not self._fitted:
            raise RuntimeError("fit() or load() must be called before inference")
        self.model.eval()
        sync = (lambda: torch.cuda.synchronize(self.device)) if self.device.type == "cuda" else (lambda: None)
        t0 = time.perf_counter()
        arr = decode_rgb(path)
        t1 = time.perf_counter()
        x = self._preprocess([arr])
        sync()
        t2 = time.perf_counter()
        out = self._forward(x)
        sync()
        t3 = time.perf_counter()
        score = float(out.pred_score.reshape(-1)[0].float().cpu())
        amap = out.anomaly_map.reshape(1, *out.anomaly_map.shape[-2:])[0].float().cpu().numpy()
        t4 = time.perf_counter()
        ms = {"decode": (t1 - t0) * 1e3, "preprocess": (t2 - t1) * 1e3, "inference": (t3 - t2) * 1e3,
              "postprocess": (t4 - t3) * 1e3, "total": (t4 - t0) * 1e3}
        return ImagePrediction(Path(path), score, amap), ms

    def fit(self, images: list[Path]) -> dict:
        if self._fitted:
            raise RuntimeError("model already fitted (create a new model per category)")
        seed_everything(self.seed)
        if self.device.type == "cuda":
            torch.cuda.reset_peak_memory_stats(self.device)
        self.model.train()
        bs = int(self.cfg.get("fit_batch_size", 16))
        with torch.no_grad():
            for i in range(0, len(images), bs):
                self.model(self._load(images[i:i + bs]))
            info = self._finish_fit()
        self.model.eval()
        self._fitted = True
        if self.device.type == "cuda":  # measured fit peak; reset so runtime_info() reports the inference peak
            torch.cuda.synchronize(self.device)
            info["fit_peak_gpu_memory_allocated_bytes"] = int(torch.cuda.max_memory_allocated(self.device))
            info["fit_peak_gpu_memory_reserved_bytes"] = int(torch.cuda.max_memory_reserved(self.device))
            torch.cuda.reset_peak_memory_stats(self.device)
        return {"n_images": len(images), **info, "weights": self.weights_info}

    @torch.no_grad()
    def predict(self, images: list[Path]) -> list[ImagePrediction]:
        if not self._fitted:
            raise RuntimeError("fit() or load() must be called before predict()")
        self.model.eval()
        out = self._forward(self._load(images))
        scores = out.pred_score.reshape(-1).float().cpu().numpy()
        maps = out.anomaly_map.reshape(len(images), *out.anomaly_map.shape[-2:]).float().cpu().numpy()
        return [ImagePrediction(Path(p), float(s), m) for p, s, m in zip(images, scores, maps)]

    def _fitted_state(self) -> dict:
        return {k: v.detach().cpu() for k, v in self.model.state_dict().items() if k.startswith(self._fitted_keys)}

    def state_digest(self) -> str:
        h = hashlib.sha256()
        for k, v in sorted(self._fitted_state().items()):
            h.update(k.encode())
            h.update(v.contiguous().numpy().tobytes())
        return h.hexdigest()

    def save(self, path: Path) -> None:
        """Only the fitted state is stored; backbone weights are referenced by SHA-256 (not duplicated)."""
        torch.save({"model": self.name, "config": self.config(), "state": self._fitted_state()}, path)

    def load(self, path: Path) -> None:
        from piad_ec.config import align_torch_build
        ck = torch.load(path, map_location="cpu", weights_only=True)
        # exact match required; only a CUDA/CPU build label of the same PyTorch release is not a difference
        if ck["model"] != self.name or ck["config"] != align_torch_build(self.config(), ck["config"]):
            raise ValueError("checkpoint was written by a different model/configuration")
        missing, unexpected = self.model.load_state_dict(ck["state"], strict=False)
        if unexpected or any(k.startswith(self._fitted_keys) for k in missing):
            raise ValueError(f"checkpoint state mismatch: missing={missing[:5]} unexpected={unexpected[:5]}")
        self.model.to(self.device).eval()
        self._fitted = True

    def runtime_info(self) -> dict:
        # Observed at run time (not copied from the config): device, parameter dtype and the TF32 switches (D30).
        dtypes = sorted({str(p.dtype).replace("torch.", "") for p in self.model.parameters()}
                        | {str(b.dtype).replace("torch.", "") for b in self.model.buffers() if b.is_floating_point()})
        d = {"device": str(self.device), "parameter_dtypes": dtypes, "input_dtype": "float32",
             "cudnn_allow_tf32": bool(torch.backends.cudnn.allow_tf32),
             "matmul_allow_tf32": bool(torch.backends.cuda.matmul.allow_tf32),
             "fit_batch_size": int(self.cfg.get("fit_batch_size", 16))}
        if self.device.type == "cuda":
            d.update(gpu=torch.cuda.get_device_name(self.device),
                     predict_peak_gpu_memory_allocated_bytes=int(torch.cuda.max_memory_allocated(self.device)),
                     predict_peak_gpu_memory_reserved_bytes=int(torch.cuda.max_memory_reserved(self.device)))
        return d


class PadimAdapter(_AnomalibAdapter):
    name = "padim"
    _fitted_keys = ("idx", "gaussian.")

    def _build(self) -> torch.nn.Module:
        from anomalib.models.image.padim.torch_model import PadimModel
        return PadimModel(backbone=self.cfg["backbone"], layers=list(self.cfg["layers"]), pre_trained=False,
                          n_features=int(self.cfg["n_features"]))

    def _finish_fit(self) -> dict:
        n_vec = sum(int(e.shape[0]) for e in self.model.memory_bank)
        self.model.fit()
        g = self.model.gaussian
        return {"n_embeddings": n_vec, "feature_idx_sha256": hashlib.sha256(
                    self.model.idx.cpu().numpy().tobytes()).hexdigest(),
                "mean_shape": list(g.mean.shape), "inv_covariance_shape": list(g.inv_covariance.shape),
                "covariance_diagnostics": covariance_diagnostics(g.inv_covariance, n_vec),
                "fitted_state_sha256": self.state_digest()}


class PatchcoreAdapter(_AnomalibAdapter):
    name = "patchcore"
    _fitted_keys = ("memory_bank",)

    def _build(self) -> torch.nn.Module:
        from anomalib.models.image.patchcore.torch_model import PatchcoreModel
        return PatchcoreModel(layers=list(self.cfg["layers"]), backbone=self.cfg["backbone"], pre_trained=False,
                              num_neighbors=int(self.cfg["num_neighbors"]))

    def _finish_fit(self) -> dict:
        n_patches = sum(int(e.shape[0]) for e in self.model.embedding_store)
        seed_everything(self.seed)  # coreset start index + random projection
        with warnings.catch_warnings():  # anomalib 2.7 warns on every call (defaults bound), even without the arg
            warnings.filterwarnings("ignore", message="Argument embeddings is deprecated", category=DeprecationWarning)
            self.model.subsample_embedding(sampling_ratio=float(self.cfg["coreset_sampling_ratio"]))
        return {"n_patch_embeddings": n_patches, "memory_bank_shape": list(self.model.memory_bank.shape),
                "fitted_state_sha256": self.state_digest()}


ADAPTERS = {"padim": PadimAdapter, "patchcore": PatchcoreAdapter}

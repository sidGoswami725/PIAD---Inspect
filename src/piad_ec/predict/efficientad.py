"""EfficientAD adapter around the anomalib 2.7 *torch* module (no Lightning Engine, as D22).

Training mirrors ``anomalib.models.image.efficient_ad.lightning_model.EfficientAd`` step by step:
  * teacher channel mean / std over the FIT images (running sums, float32);
  * batch size 1, Adam(student + autoencoder, lr, weight decay), StepLR(×0.1 at 95 % of the steps);
  * loss = hard student–teacher loss (top 0.1 % distances) [+ ImageNet penalty] + AE loss + student–AE loss on a
    randomly colour-augmented image (``EfficientAdModel.choose_random_aug_image``);
  * map normalisation quantiles (90 % / 99.5 % of the raw student–teacher and student–AE maps) from NORMAL
    VALIDATION images only (Phase 1 validation block, D56).
Deviation, documented (D55): the ImageNet penalty requires ImageNette, whose terms are unclear for this project; the
configuration ``penalty: none`` omits that term. ``penalty: imagenette`` is defined but refused until approved.

Every ``checkpoint_every`` steps the adapter writes a snapshot (student + AE + statistics) and LABEL-FREE diagnostics
(training-loss window, validation-normal losses, raw-map quantiles, in-sample validation score spread). No test data
are ever seen during fitting. Output: raw score = max of the normalised map; map at input resolution.
"""
from __future__ import annotations

import hashlib
import importlib.metadata as md
import json
import time
from pathlib import Path

import numpy as np
import torch

from piad_ec.data.imageio import sha256_file
from piad_ec.predict.anomalib_models import (decode_rgb, preprocess_rgb, seed_everything, set_deterministic,
                                             verify_weights)
from piad_ec.predict.interface import AnomalyModel, ImagePrediction

PENALTIES = ("none", "imagenette")


def _quantiles(maps: list[torch.Tensor]) -> tuple[torch.Tensor, torch.Tensor]:
    """anomalib ``_get_quantiles_of_maps``: 90 % and 99.5 % quantiles of all map values (≤ 2^24 sampled)."""
    from anomalib.models.image.efficient_ad.torch_model import reduce_tensor_elems
    flat = reduce_tensor_elems(torch.cat(maps))
    return torch.quantile(flat, q=0.9), torch.quantile(flat, q=0.995)


class EfficientAdAdapter(AnomalyModel):
    name = "efficientad"
    produces_maps = True
    checkpoint_suffix = ".pt"
    uses_validation_normals = True  # map-normalisation quantiles come from the Phase 1 validation normals
    _fitted_prefixes = ("student.", "ae.", "mean_std.", "quantiles.")

    def __init__(self, cfg: dict, weights_file: str | Path | None = None, weights_sha256: str | None = None,
                 device: str | None = None, seed: int = 0, allow_random_init: bool = False, decode_workers: int = 8):
        from anomalib.models.image.efficient_ad.torch_model import EfficientAdModel, EfficientAdModelSize
        self.cfg = dict(cfg)
        if self.cfg.get("penalty", "none") not in PENALTIES:
            raise ValueError(f"penalty must be one of {PENALTIES}")
        if self.cfg.get("penalty") == "imagenette":
            raise ValueError("penalty 'imagenette' needs ImageNette, which is not approved (unclear terms; D55)")
        self.seed = int(seed)
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        self.decode_workers = decode_workers
        self.weights_file = Path(weights_file) if weights_file else None
        self.weights_sha256 = weights_sha256
        if self.weights_file is None and not allow_random_init:
            raise ValueError("efficientad: no teacher weights file given (random init requires allow_random_init=True)")
        if self.weights_file is not None:
            if not weights_sha256:
                raise ValueError("weights_sha256 is required with weights_file")
            verify_weights(self.weights_file, weights_sha256)
        self.determinism = set_deterministic()
        seed_everything(self.seed)
        self.model = EfficientAdModel(teacher_out_channels=int(self.cfg.get("teacher_out_channels", 384)),
                                      model_size=EfficientAdModelSize(self.cfg["model_size"]),
                                      padding=bool(self.cfg.get("padding", False)), pad_maps=True)
        if self.weights_file is not None:
            sd = torch.load(self.weights_file, map_location="cpu", weights_only=True)
            self.model.teacher.load_state_dict(sd, strict=True)
        self.model.to(self.device)
        self.model.teacher.eval()
        for p in self.model.teacher.parameters():
            p.requires_grad_(False)
        self.artifact_dir: Path | None = None
        self._fitted = False

    # ------------------------------------------------------------------ config / io
    def config(self) -> dict:
        return {**self.cfg, "seed": self.seed, "weights_sha256": self.weights_sha256,
                "random_init": self.weights_file is None, "numerics": self.determinism,
                "anomalib": md.version("anomalib"), "torch": str(torch.__version__)}

    def set_artifact_dir(self, path: Path) -> None:
        """Directory for step snapshots and diagnostics (set by the runner when checkpoints are saved)."""
        self.artifact_dir = Path(path)

    def _load(self, paths: list[Path]) -> torch.Tensor:  # [0, 1] RGB; ImageNet normalisation happens in the model
        return preprocess_rgb([decode_rgb(p) for p in paths], int(self.cfg["image_size"]), self.device, False)

    def _fitted_state(self) -> dict:
        return {k: v.detach().cpu() for k, v in self.model.state_dict().items() if k.startswith(self._fitted_prefixes)}

    def state_digest(self) -> str:
        h = hashlib.sha256()
        for k, v in sorted(self._fitted_state().items()):
            h.update(k.encode())
            h.update(v.contiguous().numpy().tobytes())
        return h.hexdigest()

    def save(self, path: Path) -> None:
        torch.save({"model": self.name, "config": self.config(), "state": self._fitted_state()}, path)

    def load(self, path: Path) -> None:
        from piad_ec.config import align_torch_build
        ck = torch.load(path, map_location="cpu", weights_only=True)
        # exact match required; only a CUDA/CPU build label of the same PyTorch release is not a difference
        if ck["model"] != self.name or ck["config"] != align_torch_build(self.config(), ck["config"]):
            raise ValueError("checkpoint was written by a different model/configuration")
        missing, unexpected = self.model.load_state_dict(ck["state"], strict=False)
        if unexpected or any(k.startswith(self._fitted_prefixes) for k in missing):
            raise ValueError(f"checkpoint state mismatch: missing={missing[:5]} unexpected={unexpected[:5]}")
        self.model.to(self.device).eval()
        self._fitted = True

    # ------------------------------------------------------------------ training
    @torch.no_grad()
    def _teacher_mean_std(self, x: torch.Tensor, bs: int = 16) -> None:
        n, s, s2 = None, None, None
        for i in range(0, len(x), bs):
            y = self.model.teacher(x[i:i + bs])
            if n is None:
                c = y.shape[1]
                n = torch.zeros((c,), dtype=torch.int64, device=y.device)
                s = torch.zeros((c,), dtype=torch.float32, device=y.device)
                s2 = torch.zeros((c,), dtype=torch.float32, device=y.device)
            n += y[:, 0].numel()
            s += torch.sum(y, dim=[0, 2, 3])
            s2 += torch.sum(y ** 2, dim=[0, 2, 3])
        mean = s / n
        std = torch.sqrt((s2 / n) - mean ** 2)
        self.model.mean_std.update({"mean": mean.float()[None, :, None, None], "std": std.float()[None, :, None, None]})

    def _losses(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        """anomalib ``EfficientAdModel.compute_losses`` without (penalty 'none') the ImageNet penalty term."""
        from anomalib.models.image.efficient_ad.torch_model import reduce_tensor_elems
        m, c = self.model, self.model.teacher_out_channels
        student_output, distance_st = m.compute_student_teacher_distance(x)
        d = reduce_tensor_elems(distance_st)
        d_hard = torch.quantile(d, 0.999)
        loss_st = torch.mean(d[d >= d_hard])
        aug = m.choose_random_aug_image(x)
        ae_out = m.ae(aug, x.shape[-2:])
        with torch.no_grad():
            t_aug = m._normalize_teacher(m.teacher(aug))
        s_ae = m.student(aug)[:, c:, :, :]
        return loss_st, torch.mean((t_aug - ae_out) ** 2), torch.mean((ae_out - s_ae) ** 2)

    @torch.no_grad()
    def _raw_maps(self, x: torch.Tensor, bs: int = 16) -> tuple[list[torch.Tensor], list[torch.Tensor], list[float]]:
        m = self.model
        st, ae, lst = [], [], []
        for i in range(0, len(x), bs):
            so, dist = m.compute_student_teacher_distance(x[i:i + bs])
            a, b = m.compute_maps(x[i:i + bs], so, dist, normalize=False)
            st += list(a)
            ae += list(b)
            lst += dist.mean(dim=(1, 2, 3)).tolist()
        return st, ae, lst

    @torch.no_grad()
    def _diagnostics(self, val: torch.Tensor) -> dict:
        """Label-free: validation-normal losses, raw-map quantiles, in-sample normalised score spread."""
        self.model.student.eval()
        self.model.ae.eval()
        st, ae, lst = self._raw_maps(val)
        qa_st, qb_st = _quantiles(st)
        qa_ae, qb_ae = _quantiles(ae)
        st_n = [0.1 * (m - qa_st) / (qb_st - qa_st) for m in st]
        ae_n = [0.1 * (m - qa_ae) / (qb_ae - qa_ae) for m in ae]
        scores = np.array([float(torch.amax(0.5 * a + 0.5 * b)) for a, b in zip(st_n, ae_n)])
        self.model.student.train()
        self.model.ae.train()
        return {"val_st_distance_mean": float(np.mean(lst)), "val_stae_map_mean": float(torch.stack(ae).mean()),
                "qa_st": float(qa_st), "qb_st": float(qb_st), "qa_ae": float(qa_ae), "qb_ae": float(qb_ae),
                "val_score_median": float(np.median(scores)), "val_score_p95": float(np.quantile(scores, 0.95)),
                "val_score_max": float(scores.max())}

    def fit(self, images: list[Path], val_images: list[Path] | None = None) -> dict:
        if self._fitted:
            raise RuntimeError("model already fitted (create a new model per category)")
        if not val_images:
            raise ValueError("EfficientAD needs validation normals for map normalisation (D56)")
        seed_everything(self.seed)
        if self.device.type == "cuda":
            torch.cuda.reset_peak_memory_stats(self.device)
        t_start = time.perf_counter()
        fit_x = self._load(images)        # all fit images resident on the device (≈ 0.8 MB each at 256 px)
        val_x = self._load(val_images)
        self._teacher_mean_std(fit_x)
        steps, every = int(self.cfg["train_steps"]), int(self.cfg.get("checkpoint_every", 0))
        params = list(self.model.student.parameters()) + list(self.model.ae.parameters())
        opt = torch.optim.Adam(params, lr=float(self.cfg["lr"]), weight_decay=float(self.cfg["weight_decay"]))
        sched = torch.optim.lr_scheduler.StepLR(opt, step_size=int(0.95 * steps), gamma=0.1)
        gen = torch.Generator().manual_seed(self.seed)
        order: list[int] = []
        self.model.student.train()
        self.model.ae.train()
        keys = ("st", "ae", "stae", "total")
        wsum = {k: torch.zeros((), device=self.device) for k in keys}  # on-device running sums: no per-step sync
        wn = 0
        diags, snaps = [], []
        t_train = time.perf_counter()
        diag_seconds = 0.0
        for step in range(1, steps + 1):
            if not order:
                order = torch.randperm(len(fit_x), generator=gen).tolist()
            i = order.pop()
            l_st, l_ae, l_stae = self._losses(fit_x[i:i + 1])
            loss = l_st + l_ae + l_stae
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
            sched.step()
            for k, v in zip(keys, (l_st, l_ae, l_stae, loss)):
                wsum[k] += v.detach()
            wn += 1
            if every and (step % every == 0 or step == steps):
                td = time.perf_counter()
                d = {"step": step, "seconds_elapsed": td - t_train, "lr": opt.param_groups[0]["lr"],
                     "train_loss_window_steps": wn,
                     **{f"train_loss_{k}_mean": float(wsum[k] / wn) for k in keys},
                     **self._diagnostics(val_x)}
                wsum = {k: torch.zeros((), device=self.device) for k in keys}
                wn = 0
                diags.append(d)
                if self.artifact_dir is not None:
                    self.artifact_dir.mkdir(parents=True, exist_ok=True)
                    p = self.artifact_dir / f"step_{step:06d}.pt"
                    if p.exists():
                        raise FileExistsError(f"{p} exists; never overwritten")
                    torch.save({"model": self.name, "step": step, "config": self.config(), "state": self._fitted_state()}, p)
                    snaps.append({"step": step, "path": str(p), "sha256": sha256_file(p), "bytes": p.stat().st_size})
                diag_seconds += time.perf_counter() - td
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        train_s = time.perf_counter() - t_train
        # final map normalisation from validation normals (anomalib map_norm_quantiles)
        self.model.student.eval()
        self.model.ae.eval()
        st, ae, _ = self._raw_maps(val_x)
        qa_st, qb_st = _quantiles(st)
        qa_ae, qb_ae = _quantiles(ae)
        self.model.quantiles.update({"qa_st": qa_st, "qa_ae": qa_ae, "qb_st": qb_st, "qb_ae": qb_ae})
        self.model.eval()
        self._fitted = True
        info = {"n_images": len(images), "n_val_for_quantiles": len(val_images), "train_steps": steps,
                "train_seconds": train_s, "total_fit_seconds": time.perf_counter() - t_start,
                "diagnostics_seconds": diag_seconds,
                "step_seconds_mean": (train_s - diag_seconds) / steps,
                "quantiles": {k: float(v) for k, v in (("qa_st", qa_st), ("qb_st", qb_st), ("qa_ae", qa_ae), ("qb_ae", qb_ae))},
                "diagnostics": diags, "snapshots": snaps, "fitted_state_sha256": self.state_digest(),
                "weights": {"teacher_sha256": self.weights_sha256}}
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
            info["fit_peak_gpu_memory_allocated_bytes"] = int(torch.cuda.max_memory_allocated(self.device))
            info["fit_peak_gpu_memory_reserved_bytes"] = int(torch.cuda.max_memory_reserved(self.device))
            torch.cuda.reset_peak_memory_stats(self.device)
        if self.artifact_dir is not None:
            (self.artifact_dir / "diagnostics.json").write_text(json.dumps(info, indent=1))
        return info

    # ------------------------------------------------------------------ inference
    @torch.no_grad()
    def predict(self, images: list[Path]) -> list[ImagePrediction]:
        if not self._fitted:
            raise RuntimeError("fit() or load() must be called before predict()")
        self.model.eval()
        out = self.model(self._load(images))
        scores = out.pred_score.reshape(-1).float().cpu().numpy()
        maps = out.anomaly_map.reshape(len(images), *out.anomaly_map.shape[-2:]).float().cpu().numpy()
        return [ImagePrediction(Path(p), float(s), m) for p, s, m in zip(images, scores, maps)]

    @torch.no_grad()
    def timed_single(self, path: Path) -> tuple[ImagePrediction, dict]:
        """Batch-1 inference with per-stage wall-clock times in ms (see _AnomalibAdapter.timed_single)."""
        if not self._fitted:
            raise RuntimeError("fit() or load() must be called before inference")
        self.model.eval()
        sync = (lambda: torch.cuda.synchronize(self.device)) if self.device.type == "cuda" else (lambda: None)
        t0 = time.perf_counter()
        arr = decode_rgb(path)
        t1 = time.perf_counter()
        x = preprocess_rgb([arr], int(self.cfg["image_size"]), self.device, False)
        sync()
        t2 = time.perf_counter()
        out = self.model(x)
        sync()
        t3 = time.perf_counter()
        score = float(out.pred_score.reshape(-1)[0].float().cpu())
        amap = out.anomaly_map.reshape(1, *out.anomaly_map.shape[-2:])[0].float().cpu().numpy()
        t4 = time.perf_counter()
        return ImagePrediction(Path(path), score, amap), {
            "decode": (t1 - t0) * 1e3, "preprocess": (t2 - t1) * 1e3, "inference": (t3 - t2) * 1e3,
            "postprocess": (t4 - t3) * 1e3, "total": (t4 - t0) * 1e3}

    def runtime_info(self) -> dict:
        dtypes = sorted({str(p.dtype).replace("torch.", "") for p in self.model.parameters()})
        d = {"device": str(self.device), "parameter_dtypes": dtypes, "input_dtype": "float32",
             "cudnn_allow_tf32": bool(torch.backends.cudnn.allow_tf32),
             "matmul_allow_tf32": bool(torch.backends.cuda.matmul.allow_tf32)}
        if self.device.type == "cuda":
            d.update(gpu=torch.cuda.get_device_name(self.device),
                     predict_peak_gpu_memory_allocated_bytes=int(torch.cuda.max_memory_allocated(self.device)),
                     predict_peak_gpu_memory_reserved_bytes=int(torch.cuda.max_memory_reserved(self.device)))
        return d

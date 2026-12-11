"""PatchCore serving variants built from a registered checkpoint WITHOUT refitting or rewriting it (D59).

* Coreset prefix: anomalib stores memory-bank rows in k-center-greedy selection order, so the first
  ``int(n_patch_embeddings * r)`` rows are the coreset a fit with ratio r (same seed, same fit images) would select.
* Search ``stable``: candidate neighbours from anomalib's float32 ‖x‖²+‖y‖²−2xy distances, then exact float64
  distances (direct differences) for the top (k + extra) candidates, re-ranked. This removes the cancellation error
  behind the batch-size dependence of D45 while keeping PatchCore's score definition unchanged.
Variants are new registry ids referring to their base; base checkpoints are only read.
"""
from __future__ import annotations

import hashlib
import types

import torch

SEARCH_MODES = ("anomalib", "stable")


def prefix_rows(n_patch_embeddings: int, ratio: float) -> int:
    """Coreset size anomalib's KCenterGreedy uses for ``ratio`` (int(n * ratio))."""
    return int(n_patch_embeddings * ratio)


def memory_bank_digest(bank: torch.Tensor) -> str:
    """Same digest as the adapter's ``state_digest`` for PatchCore (fitted state = memory_bank only)."""
    h = hashlib.sha256()
    h.update(b"memory_bank")
    h.update(bank.detach().cpu().contiguous().numpy().tobytes())
    return h.hexdigest()


def apply_coreset_prefix(model: torch.nn.Module, n_rows: int) -> None:
    bank = model.memory_bank
    if not 0 < n_rows <= bank.shape[0]:
        raise ValueError(f"prefix {n_rows} outside 1..{bank.shape[0]}")
    model.memory_bank = bank[:n_rows].contiguous()


def _exact_dist(x: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    """Euclidean distances by direct differences in float64 (broadcast over leading dims), cast back."""
    d = (x.double().unsqueeze(-2) - y.double().unsqueeze(-3)).pow(2).sum(-1).sqrt()
    return d.to(x.dtype)


def stable_nearest_neighbors(self, embedding: torch.Tensor, n_neighbors: int, extra: int = 16, chunk: int = 1024):
    """Exact re-ranking of the top (k + extra) float32 candidates. Exact whenever the true k neighbours are among
    those candidates; verified on real features by brute-force float64 search (scripts/17, --verify-exact)."""
    from anomalib.models.image.patchcore.torch_model import PatchcoreModel
    bank = self.memory_bank
    kc = min(n_neighbors + extra, bank.shape[0])
    s_all, l_all = [], []
    for st in range(0, embedding.shape[0], chunk):
        e = embedding[st:st + chunk]
        cand = PatchcoreModel.euclidean_dist(e, bank).topk(kc, largest=False, dim=1).indices  # float32 candidates
        ex = (e.double().unsqueeze(1) - bank[cand].double()).pow(2).sum(-1)               # exact squared distances
        vals, order = torch.sort(ex, dim=1, stable=True)
        l_all.append(cand.gather(1, order[:, :n_neighbors]))
        s_all.append(vals[:, :n_neighbors].sqrt().to(e.dtype))
    scores, locs = torch.cat(s_all), torch.cat(l_all)
    return (scores[:, 0], locs[:, 0]) if n_neighbors == 1 else (scores, locs)


def set_search(model: torch.nn.Module, mode: str, extra: int = 16) -> None:
    """Switch a PatchcoreModel instance between anomalib's search and the stable exact search."""
    if mode not in SEARCH_MODES:
        raise ValueError(f"search must be one of {SEARCH_MODES}")
    for attr in ("nearest_neighbors", "euclidean_dist"):
        model.__dict__.pop(attr, None)
    if mode == "stable":
        model.nearest_neighbors = types.MethodType(
            lambda self, embedding, n_neighbors: stable_nearest_neighbors(self, embedding, n_neighbors, extra), model)
        model.euclidean_dist = _exact_dist  # only used on (B, 1, D) x (B, k, D) in compute_anomaly_score


def bank_bytes(model: torch.nn.Module) -> int:
    b = model.memory_bank
    return int(b.numel() * b.element_size())


@torch.no_grad()
def bruteforce_check(model: torch.nn.Module, embedding: torch.Tensor, chunk: int = 256) -> dict:
    """Compare nearest-neighbour search of ``model`` (k = 1) with float64 brute force on the same embedding."""
    bank = model.memory_bank.double()
    s_ref, l_ref = [], []
    for st in range(0, embedding.shape[0], chunk):
        d = torch.cdist(embedding[st:st + chunk].double(), bank)
        v, i = d.min(1)
        s_ref.append(v)
        l_ref.append(i)
    s_ref, l_ref = torch.cat(s_ref), torch.cat(l_ref)
    s, loc = model.nearest_neighbors(embedding=embedding, n_neighbors=1)
    rel = ((s.double() - s_ref).abs() / s_ref.clamp_min(1e-12))
    return {"n_patches": int(embedding.shape[0]), "nn_index_mismatches": int((loc != l_ref).sum()),
            "nn_distance_mismatch_beyond_ties": int(((loc != l_ref) & (rel > 1e-6)).sum()),
            "max_rel_distance_error": float(rel.max())}


def load_serving(model_id: str, category_key: str, device: str | None = None, reg: dict | None = None):
    """Build the PatchCore adapter of a registered serving entry (``derived_from`` a baseline) for one category.

    The base checkpoint is verified (SHA-256) and only read; the coreset prefix ('stored' = the full stored bank, or a
    ratio) and the search mode come from the entry's ``serving`` section. Returns (adapter, serving_info)."""
    import json

    from piad_ec import model_config, prediction_file
    from piad_ec.config import align_torch_build, config_hash, load_yaml
    from piad_ec.model_registry import RegistryError, checkpoint_for, load_registry, verify_entry
    from piad_ec.predict.factory import build_factory
    reg = reg or load_registry()
    probs = verify_entry(model_id, reg, check_files=False)
    e = reg["models"].get(model_id)
    if probs or e is None:
        raise RegistryError(f"{model_id}: {probs[:3]}")
    if e.get("model") != "patchcore" or "serving" not in e:
        raise RegistryError(f"{model_id} is not a PatchCore serving entry")
    base = reg["models"][e["derived_from"]]
    if base["entry_sha256"] != e["base_entry_sha256"] or verify_entry(e["derived_from"], reg, check_files=False):
        raise RegistryError(f"{model_id}: base entry {e['derived_from']} changed")
    mcfg = load_yaml(model_config("patchcore.yaml"))
    factory, _ = build_factory(mcfg, int(e["seed"]), load_yaml(model_config("weights.yaml")), device)
    m = factory(None)
    # exact hash match required; only a CUDA/CPU build label of the same PyTorch release is not a difference
    if config_hash(align_torch_build(m.config(), base.get("model_config") or {})) != e["model_config_sha256"]:
        raise RegistryError(f"{model_id}: current PatchCore configuration differs from the registered one")
    path, sha = checkpoint_for(model_id, category_key, reg)
    m.load(path)
    sv = e["serving"]
    full = int(m.model.memory_bank.shape[0])
    if sv["coreset"] == "stored":
        rows = full
    else:
        meta = json.loads((prediction_file(base["predict_run"], "predictions_manifest.json")).read_text())
        rows = prefix_rows(int(meta["categories"][category_key]["fit_summary"]["n_patch_embeddings"]), float(sv["coreset"]))
    apply_coreset_prefix(m.model, rows)
    set_search(m.model, sv["search"])
    return m, {"model_id": model_id, "checkpoint_sha256": sha, "memory_bank_rows": rows, "search": sv["search"],
               "entry_sha256": e["entry_sha256"]}

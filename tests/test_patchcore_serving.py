"""PatchCore serving variants: coreset prefix, stable exact search (vs float64 brute force, batch invariance)."""
import torch

from anomalib.models.image.patchcore.torch_model import PatchcoreModel
from piad_ec.predict import patchcore_serving as ps


class _Bank(torch.nn.Module):
    def __init__(self, bank):
        super().__init__()
        self.register_buffer("memory_bank", bank)


def test_stable_search_matches_float64_bruteforce_and_is_chunk_invariant():
    g = torch.Generator().manual_seed(0)
    bank = torch.randn(500, 64, generator=g) * 0.01 + 5.0   # large norms, tiny distances: cancellation-prone
    emb = bank[torch.randint(0, 500, (300,), generator=g)] + 1e-4 * torch.randn(300, 64, generator=g)
    m = _Bank(bank)
    ref = torch.cdist(emb.double(), bank.double())
    s1, l1 = ps.stable_nearest_neighbors(m, emb, 1)
    assert torch.equal(l1, ref.argmin(1)) and torch.allclose(s1.double(), ref.min(1).values, rtol=1e-5, atol=1e-7)
    s_b, l_b = ps.stable_nearest_neighbors(m, emb, 1, chunk=7)
    assert torch.equal(l_b, l1) and torch.equal(s_b, s1)
    spread = _Bank(torch.randn(400, 64, generator=g))  # k = 9 on realistically spread points
    q = torch.randn(20, 64, generator=g)
    s9, l9 = ps.stable_nearest_neighbors(spread, q, 9)
    assert s9.shape == (20, 9) and torch.equal(l9, torch.cdist(q.double(), spread.memory_bank.double()).topk(9, largest=False).indices)
    approx = PatchcoreModel.euclidean_dist(emb, bank).min(1).values.double()
    assert (approx - ref.min(1).values).abs().max() > (s1.double() - ref.min(1).values).abs().max()


def test_exact_dist_shapes_and_values():
    x, y = torch.randn(3, 1, 8), torch.randn(3, 9, 8)
    d = ps._exact_dist(x, y)
    assert d.shape == (3, 1, 9) and torch.allclose(d, torch.cdist(x, y), atol=1e-5)


def test_prefix_and_digest_and_search_switch():
    bank = torch.arange(40, dtype=torch.float32).reshape(10, 4)
    m = PatchcoreModel(layers=["layer2"], backbone="resnet18", pre_trained=False, num_neighbors=3)
    m.memory_bank = bank.clone()
    assert ps.prefix_rows(1000, 0.025) == 25 and ps.prefix_rows(999, 0.1) == 99
    ps.apply_coreset_prefix(m, 4)
    assert torch.equal(m.memory_bank, bank[:4]) and ps.bank_bytes(m) == 4 * 4 * 4
    assert ps.memory_bank_digest(m.memory_bank) == ps.memory_bank_digest(bank[:4].clone())
    ps.set_search(m, "stable")
    assert "nearest_neighbors" in m.__dict__
    ps.set_search(m, "anomalib")
    assert "nearest_neighbors" not in m.__dict__


def test_bruteforce_check_reports_agreement():
    g = torch.Generator().manual_seed(1)
    m = PatchcoreModel(layers=["layer2"], backbone="resnet18", pre_trained=False, num_neighbors=3)
    m.memory_bank = torch.randn(300, 32, generator=g)
    ps.set_search(m, "stable")
    r = ps.bruteforce_check(m, torch.randn(100, 32, generator=g))
    assert r["nn_index_mismatches"] == 0 and r["max_rel_distance_error"] < 1e-6

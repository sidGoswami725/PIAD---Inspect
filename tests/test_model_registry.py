"""Immutable model registry: append-only ids, hash verification, read-only files, edit detection."""
import stat

import pytest

from piad_ec import model_path
from piad_ec import model_registry as mr
from piad_ec.data.imageio import sha256_file


def _entry(tmp_path, name="a.pt", data=b"weights"):
    p = tmp_path / name
    p.write_bytes(data)
    return {"role": "test", "files": [{"category_key": "Real/CL/X", "path": name, "sha256": sha256_file(p), "bytes": len(data)}]}


def test_append_only_read_only_and_verified(tmp_path):
    reg = tmp_path / "reg.yaml"
    mr.add_entry("m/v1", _entry(tmp_path), path=reg, root=tmp_path)
    assert not (tmp_path / "a.pt").stat().st_mode & stat.S_IWUSR
    assert mr.verify_entry("m/v1", mr.load_registry(reg), root=tmp_path) == []
    with pytest.raises(mr.RegistryError, match="immutable"):
        mr.add_entry("m/v1", _entry(tmp_path, "b.pt"), path=reg, root=tmp_path)
    p, sha = mr.checkpoint_for("m/v1", "Real/CL/X", mr.load_registry(reg), root=tmp_path)
    assert p.name == "a.pt" and len(sha) == 64


def test_detects_edits_and_changed_files(tmp_path):
    reg = tmp_path / "reg.yaml"
    mr.add_entry("m/v1", _entry(tmp_path), path=reg, root=tmp_path)
    d = mr.load_registry(reg)
    d["models"]["m/v1"]["role"] = "edited"
    assert any("changed after registration" in x for x in mr.verify_entry("m/v1", d, root=tmp_path))
    f = tmp_path / "a.pt"
    f.chmod(0o644)
    f.write_bytes(b"other")
    probs = mr.verify_entry("m/v1", mr.load_registry(reg), root=tmp_path)
    assert any("SHA-256 changed" in x for x in probs) and any("writable" in x for x in probs)


def test_refuses_registration_of_mismatching_file(tmp_path):
    e = _entry(tmp_path)
    e["files"][0]["sha256"] = "0" * 64
    with pytest.raises(mr.RegistryError):
        mr.add_entry("m/v1", e, path=tmp_path / "reg.yaml", root=tmp_path, make_read_only=False)


def test_project_registry_entries_unedited():
    """Every committed entry matches its digest; present files are read-only with the registered size
    (and, with PIAD_FULL_CHECK=1, the registered SHA-256)."""
    import os
    full = os.environ.get("PIAD_FULL_CHECK") == "1"
    reg = mr.load_registry()
    for mid in reg["models"]:
        assert mr.verify_entry(mid, reg, check_files=False) == []
        for f in reg["models"][mid]["files"]:
            p = model_path(f["path"])           # industrial-models/<...>
            if p.is_file():
                assert p.stat().st_size == f["bytes"] and not p.stat().st_mode & stat.S_IWUSR, f["path"]
                if full:
                    assert sha256_file(p) == f["sha256"], f["path"]


def test_derived_entry_reuses_base_files_and_needs_intact_base(tmp_path):
    reg = tmp_path / "reg.yaml"
    base = {**_entry(tmp_path), "model": "patchcore", "protocol": "corrected", "seed": 0,
            "model_config_sha256": "c" * 64, "score_direction": "higher_is_anomalous"}
    mr.add_entry("m/v1", base, path=reg, root=tmp_path)
    with pytest.raises(mr.RegistryError, match="serving"):
        mr.add_derived_entry("m/v1/serve", "m/v1", {"role": "x"}, path=reg, root=tmp_path)
    e = mr.add_derived_entry("m/v1/serve", "m/v1", {"role": "cloud-serving", "serving": {"coreset": "stored", "search": "anomalib"}},
                             path=reg, root=tmp_path)
    d = mr.load_registry(reg)
    assert e["files"] == d["models"]["m/v1"]["files"] and e["base_entry_sha256"] == d["models"]["m/v1"]["entry_sha256"]
    assert mr.verify_entry("m/v1/serve", d, root=tmp_path) == []
    with pytest.raises(mr.RegistryError, match="immutable"):
        mr.add_derived_entry("m/v1/serve", "m/v1", {"serving": {}}, path=reg, root=tmp_path)
    f = tmp_path / "a.pt"
    f.chmod(0o644)
    f.write_bytes(b"tampered")
    with pytest.raises(mr.RegistryError, match="not intact"):
        mr.add_derived_entry("m/v1/serve2", "m/v1", {"serving": {}}, path=reg, root=tmp_path)

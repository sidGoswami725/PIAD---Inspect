"""RunContext: two runs of one script started within the same second get distinct run directories."""
import piad_ec.repro.run as runmod


def test_same_second_runs_do_not_collide(tmp_path, monkeypatch):
    monkeypatch.setattr(runmod, "PROJECT_ROOT", tmp_path)
    a = runmod.RunContext("xx_test", {}, [])
    b = runmod.RunContext("xx_test", {}, [])
    assert a.run_id != b.run_id and a.dir.is_dir() and b.dir.is_dir()
    assert a.dir.parent == b.dir.parent == tmp_path / "runs" / "xx_test"

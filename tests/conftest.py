import pytest

from piad_ec import PROJECT_ROOT
from piad_ec.config import load_yaml

META = PROJECT_ROOT / "data" / "metadata"
SPLITS = PROJECT_ROOT / "data" / "splits"
CACHE = PROJECT_ROOT / "data" / "cache" / "nn"


@pytest.fixture(scope="session")
def dcfg():
    return load_yaml("configs/dataset/piad.yaml")


@pytest.fixture(scope="session")
def scfg():
    return load_yaml("configs/splits/protocols.yaml")


def require(path):
    if not path.exists():
        pytest.skip(f"{path} not generated yet (run the Phase 1 scripts first)")
    return path


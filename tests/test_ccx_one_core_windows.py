"""Windows 上直接起 CalculiX 的两处缺省单线程（wenquest-cad 细则-对标SW-30 第三节、细则-对标SW-31 T4）。"""

import importlib.util
from pathlib import Path

from analysis.fea.ccx_selftest import _env

ROOT = Path(__file__).resolve().parent.parent


def _eda_env():
    spec = importlib.util.spec_from_file_location("wqeda_ccx", ROOT / "eda" / "wqeda" / "thermal" / "ccx.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.solver_env


def test_contact_selftest_threads():
    assert _env({}, windows=True)["OMP_NUM_THREADS"] == "1"
    assert _env({}, windows=False)["OMP_NUM_THREADS"] == "2"
    assert _env({"OMP_NUM_THREADS": "4"}, windows=True)["OMP_NUM_THREADS"] == "4"


def test_eda_thermal_threads():
    env = _eda_env()
    assert env({}, windows=True)["OMP_NUM_THREADS"] == "1"
    assert env({}, windows=False)["OMP_NUM_THREADS"] == "2"
    assert env({"WQ_CAE_THREADS": "3", "OMP_NUM_THREADS": "8"}, windows=True)["OMP_NUM_THREADS"] == "3"

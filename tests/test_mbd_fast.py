"""约束计算的编译版（analysis/mbd/dae/fast.py，问渠 CAD 0.7.3 性能）与 numpy 成批版逐项相同：
每个合法示例模型，随机位形、速度下的约束值、一阶、二阶系数和雅可比，两版之差在舍入误差以内。没装 numba 时跳过。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from analysis.mbd.dae import fast as FA
from analysis.mbd.dae import model as M

FIX = sorted((Path(__file__).resolve().parent / "fixtures" / "mbd-model" / "valid").glob("*.json"))
pytestmark = pytest.mark.skipif(not FA.AVAILABLE, reason="没装 numba")


@pytest.mark.parametrize("path", FIX, ids=[p.name for p in FIX])
def test_compiled_constraints_equal_numpy(path, monkeypatch):
    m = json.loads(path.read_text(encoding="utf-8"))["instance"]
    s = M.build(m, path.parent)
    rng = np.random.default_rng(7)
    q = s.q0() + 1e-3 * rng.standard_normal(s.n)
    qd = rng.standard_normal(s.n)
    got = {}
    for flag in ("0", "1"):
        monkeypatch.setenv("FAP_MBD_FAST", flag)
        got[flag] = [s._phi3(q, qd, 0.3, 1.0, None, 3), s._phi3(q, None, 0.3, 1.0, None, 2), s.jac(q, 0.3)]
    for a, b in zip(got["0"], got["1"], strict=True):
        assert np.max(np.abs(a - b), initial=0.0) < 1e-12

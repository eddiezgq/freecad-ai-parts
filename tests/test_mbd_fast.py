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


def test_compiled_rows_work_from_bytecode_only(tmp_path):
    """2026-12-30：安装包里 AI 工作台只放字节码（.pyc），numba 的缓存要找源文件，找不到就报错，装好的问渠 CAD 里多体算不了；
    平时的测试都带着源码跑，一直没发现（bench-sw 的“自检”单摆那一项先报出来）。"""
    import py_compile
    import subprocess
    import sys

    from analysis.mbd.dae import fast

    py_compile.compile(fast.__file__, cfile=str(tmp_path / "fast.pyc"), dfile=r"D:\\build\\gone\\fast.py", doraise=True)
    code = ("import numpy as np, fast; out = np.zeros((3, 3)); fast._A(1.0, 0.0, 0.0, 0.0, out);"
            "assert np.allclose(out, np.eye(3)); print(fast.AVAILABLE)")
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr[-800:]

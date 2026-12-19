"""有限元：斜向力矩载荷（弯 + 扭同时）合力矩精确等于给定值（细则-F4 第七节第 6 条）。不联网、不调用 LLM。

参考值：悬臂块一端固定、另一端面加力矩 M、不加力 → 固定端的反力合力 = 0、对任意点的反力矩 = −M（静力平衡）。
旧做法把力矩当成“绕力矩方向的扭矩”分布，斜向时（20×20 端面加 (1, 0, 0.5) N·m）合力矩成了约 (0.833, 0, 0.833) N·m。
"""

from __future__ import annotations

import pytest

from tests.test_fea_bench import _faces, _need_fea, _plane, _static, _write


def _block(tmp_path):
    A = _write(tmp_path / "A.step", lambda o: o.addBox(0, 0, 0, 20, 20, 60))
    fa = _faces(A)
    return A, _plane(fa, 2, 0), _plane(fa, 2, 60)


@pytest.mark.parametrize("m_nm", [(1.0, 0.0, 0.5), (0.3, -0.7, 0.4)])
def test_oblique_moment_resultant_exact(tmp_path, m_nm):
    _need_fea()
    A, bot, top = _block(tmp_path)
    s = _static(A, [{"type": "fixed", "body": "b1", "faces": [bot]}],
                [{"type": "moment", "body": "b1", "faces": [top], "vector_nm": list(m_nm)}], 5.0)
    r = s["support_reactions"][0]
    assert r["force_n"] == pytest.approx([0, 0, 0], abs=1e-3)
    assert r["moment_nmm"] == pytest.approx([-1000 * v for v in m_nm], rel=2e-3, abs=0.5)


def test_remote_load_moment_transfer_exact(tmp_path):
    """远端载荷：点 Q = (10, 10, 100) 处的力 F = (20, 0, 0) N → 搬到端面形心 (10, 10, 60)：力矩 (0, 40·20, 0) = (0, 800, 0) N·mm；
    再加斜向力矩 (0.2, 0, 0.3) N·m。固定端反力 = −F，对原点的反力矩 = −(Q × F + M)"""
    _need_fea()
    A, bot, top = _block(tmp_path)
    s = _static(A, [{"type": "fixed", "body": "b1", "faces": [bot]}],
                [{"type": "remote_load", "body": "b1", "faces": [top], "point_mm": [10, 10, 100], "force_n": [20, 0, 0],
                  "vector_nm": [0.2, 0, 0.3]}], 5.0)
    r = s["support_reactions"][0]
    assert r["force_n"] == pytest.approx([-20, 0, 0], abs=1e-3)
    # Q × F = (10, 10, 100) × (20, 0, 0) = (0, 2000, −200)
    assert r["moment_nmm"] == pytest.approx([-200, -2000, 200 - 300], rel=2e-3, abs=0.5)

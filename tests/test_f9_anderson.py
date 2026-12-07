"""F9 接触迭代里滑移量的 Anderson 加速（不调用 CalculiX）：对一个收得很慢的线性不动点问题，几轮就到，
而单纯迭代几十轮还差得远；残差变大时清历史。"""

import numpy as np

from analysis.fea.fixture_contact import _Anderson


def _problem():
    rng = np.random.default_rng(0)
    q, _ = np.linalg.qr(rng.normal(size=(6, 6)))
    m = q @ np.diag([0.94, 0.9, 0.7, 0.5, 0.3, 0.1]) @ q.T              # 迭代矩阵：最大特征值 0.94（LS-HS 实测的收敛因子）
    target = rng.normal(size=6)
    return m, target


def _d(m, target, slip):
    x = np.concatenate([slip.get(n, np.zeros(3)) for n in ("a", "b")])
    r = (m - np.eye(6)) @ (x - target)                                  # s ← s + d，不动点是 target
    return {"a": r[:3], "b": r[3:]}


def test_anderson_converges_where_plain_iteration_crawls():
    m, target = _problem()
    plain: dict = {}
    for _ in range(30):
        for n, v in _d(m, target, plain).items():
            plain[n] = plain.get(n, np.zeros(3)) + v
    e_plain = np.linalg.norm(np.concatenate([plain["a"], plain["b"]]) - target)
    slip: dict = {}
    acc = _Anderson()
    for k in range(10):
        acc.step(slip, _d(m, target, slip))
    e_acc = np.linalg.norm(np.concatenate([slip["a"], slip["b"]]) - target)
    assert e_plain > 0.05 * np.linalg.norm(target)                     # 0.94^30 ≈ 0.16：单纯迭代 30 轮还差得远
    assert e_acc < 1e-4 * np.linalg.norm(target)                      # Anderson 10 轮：万分之一以内


def test_point_set_change_resets_history():
    acc = _Anderson()
    slip: dict = {}
    acc.step(slip, {"a": np.ones(3)})
    acc.step(slip, {"a": np.ones(3) * 0.5})
    assert len(acc.dr) == 1
    acc.step(slip, {"a": np.ones(3) * 0.2, "b": np.ones(3)})
    assert acc.dr == [] and acc.keys == ("a", "b")


def test_growing_residual_falls_back_to_plain_step():
    acc = _Anderson()
    slip: dict = {}
    acc.step(slip, {"a": np.ones(3)})
    before = slip["a"].copy()
    acc.step(slip, {"a": np.ones(3) * 3.0})
    assert acc.dr == []
    assert np.allclose(slip["a"], before + 3.0)


def test_sticking_point_slip_is_not_moved_by_extrapolation():
    """粘着的点（d = 0）滑移量保持原状：外推只挪在滑的点（加载顺序留下的状态不被改掉）"""
    acc = _Anderson()
    slip = {"b": np.array([0.01, 0.0, 0.0])}
    for k in range(6):
        acc.step(slip, {"a": np.array([1.0, 0.5, 0.0]) * 0.8 ** k, "b": np.zeros(3)})
    assert np.allclose(slip["b"], [0.01, 0.0, 0.0])
    assert np.linalg.norm(slip["a"]) > 0

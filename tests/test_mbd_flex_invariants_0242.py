"""ADR-0242：柔性构件质量阵、二次速度力按惯性不变量算（浮动坐标法，Shabana 第 5 章），与按节点求和的原写法逐项相同。
节点、振型、节点转动惯量都随机取（不对称、斜放），η、η̇、ω 取大值，相对差 < 1e-9。不联网、不调用 LLM。"""

from __future__ import annotations

import numpy as np

from analysis.mbd.dae.flex import FlexData, beam_fe, craig_bampton, from_full


def _random_flex(N=400, nm=7, seed=3):
    r = np.random.default_rng(seed)
    A = r.normal(size=(N, 3, 3))
    Jn = np.einsum("iab,icb->iac", A, A) * 1e-8
    return FlexData(r.normal(size=(N, 3)) * 0.05, r.random(N) * 1e-3 + 1e-5, Jn, r.normal(size=(N, 3, nm)) * 1e-2,
                    r.normal(size=(N, 3, nm)) * 0.1, np.arange(1, nm + 1) * 300.0), r


def _rel(a, b, floor=1e-300):
    return float(np.abs(np.asarray(a) - np.asarray(b)).max() / max(np.abs(np.asarray(b)).max(), floor))


def test_invariant_mass_and_quadratic_forces_equal_nodal_sums():
    fx, r = _random_flex()
    for _ in range(5):
        eta, etad, w = r.normal(size=fx.nm) * 0.3, r.normal(size=fx.nm) * 50, r.normal(size=3) * 600
        for a, b in zip(fx.mass_v(eta), fx._mass_v_nodes(eta)):
            assert _rel(a, b) < 1e-9
        for a, b in zip(fx.quad(w, eta, etad), fx._quad_nodes(w, eta, etad)):
            assert _rel(a, b) < 1e-9
        gb = r.normal(size=3)
        assert _rel(fx.S(eta), fx.m @ fx.x(eta)) < 1e-9
        assert _rel(fx.gravity(gb, eta)[0], np.cross(fx.m @ fx.x(eta), gb)) < 1e-9


def test_invariants_on_inclined_beam_craig_bampton():
    X, K, M, m, Jn = beam_fe([0, 0, 0], [0.3, 0.1, 0.05], [0, 0, 1], 2.1e11, 8.1e10, 7850, 1e-4, 8e-10, 1.2e-9, 1.5e-9, 12)
    N = len(X)
    shapes, w = craig_bampton(K, M, list(range(6)) + list(range(6 * (N - 1), 6 * N)), 4)
    fx = from_full(X, m, Jn, shapes, w, (m @ X) / m.sum(), 0.0, [0, N - 1])
    r = np.random.default_rng(1)
    eta, etad, om = r.normal(size=fx.nm) * 1e-3, r.normal(size=fx.nm), np.array([300.0, -50.0, 120.0])
    a, b = fx.mass_v(eta), fx._mass_v_nodes(eta)
    assert _rel(a[0], b[0], floor=fx.mass * 0.3) < 1e-9      # S 在质心系里是舍入误差级的 0：按 质量 × 梁长 比
    assert _rel(a[1], b[1]) < 1e-9 and _rel(a[2], b[2]) < 1e-9
    a, b = fx.quad(om, eta, etad), fx._quad_nodes(om, eta, etad)
    assert _rel(a[0], b[0], floor=fx.mass * (om @ om) * 0.3) < 1e-9   # c_r 同理（模态与刚体平动正交，Σ mΦ ≈ 0）
    assert _rel(a[1], b[1]) < 1e-9 and _rel(a[2], b[2]) < 1e-9

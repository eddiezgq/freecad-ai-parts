"""dexel 成批切（ADR-0174）：一串刀轴不变的走刀一起算几何，结果与逐段 cut 相同（差别只在浮点舍入，不超过 1e-8 mm）。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import dexel as DX
from analysis.cam import replay as R

TOOLS = [{"kind": "ballend", "d": 6}, {"kind": "endmill", "d": 8}, {"kind": "bullnose", "d": 10, "corner_r": 2},
         {"kind": "ballend", "d": 20}, {"kind": "drill", "d": 5}, {"kind": "chamfer", "d": 10, "tip_d": 1, "angle": 90}]


def _path(rng, n=40):
    """随机走刀：斜着走、几乎沿 X、纯 Z、水平，步长从 0.05 mm 到几 mm 都有"""
    P = [np.array([rng.uniform(-5, 45), rng.uniform(-5, 35), rng.uniform(-15, 3)])]
    for _ in range(n):
        kind = rng.integers(5)
        d = rng.normal(size=3) * rng.choice([0.05, 0.4, 3.0])
        if kind == 0:
            d[1:] = [rng.normal() * 1e-3, 0]
        if kind == 1:
            d[:2] = 0
        if kind == 2:
            d[2] = 0
        P.append(P[-1] + d)
    return np.array(P[:-1]), np.array(P[1:])


def _same(s1, s2, tol=1e-8):
    for k in range(3):
        for X1, X2 in ((s1.S[k], s2.S[k]), (s1.E[k], s2.E[k])):
            K = max(X1.shape[2], X2.shape[2])

            def pad(x, K=K):
                return np.concatenate([x, np.full(x.shape[:2] + (K - x.shape[2],), np.nan)], -1)

            a, b = pad(X1), pad(X2)
            assert (np.isnan(a) == np.isnan(b)).all()
            assert np.nanmax(np.abs(a - b), initial=0.0) <= tol


@pytest.mark.parametrize("seed", range(4))
def test_cut_many_matches_cut_one_by_one(seed):
    rng = np.random.default_rng(seed)
    for spec in TOOLS:
        tl = DX.Tool.from_spec({**spec, "L": 3 * spec["d"]})
        st = DX.Dexel.box([0, 0, -20], [40, 30, 0], 0.5, pad=12)
        st.cut(tl, (5, 5, -3), (35, 25, -8))                          # 先切一刀，毛坯上有多段区间
        A, B = _path(rng)
        s1, s2 = st.copy(), st.copy()
        r1 = [s1.cut(tl, a, b) for a, b in zip(A, B, strict=True)]
        r2 = s2.cut_many(tl, A, B)
        _same(s1, s2)
        assert [x["depth"] for x in r1] == pytest.approx([x["depth"] for x in r2], abs=1e-8)
        assert [x["volume"] for x in r1] == pytest.approx([x["volume"] for x in r2], abs=1e-8)


def test_cut_many_tilted_axis():
    """3+2 定向（刀轴斜，整段不变）同样一致"""
    rng = np.random.default_rng(7)
    w = np.array([0.3, -0.2, 1.0])
    for spec in TOOLS[:3]:
        tl = DX.Tool.from_spec({**spec, "L": 3 * spec["d"]})
        st = DX.Dexel.box([0, 0, -20], [40, 30, 0], 0.5, pad=12)
        A, B = _path(rng, 25)
        s1, s2 = st.copy(), st.copy()
        for a, b in zip(A, B, strict=True):
            s1.cut(tl, a, b, w=w)
        s2.cut_many(tl, A, B, w=w)
        _same(s1, s2)


def test_replay_batches_give_same_stock_and_volumes(monkeypatch):
    """回放按批切：最终毛坯、每段体积、检查点与逐段切相同（批大小 1 就是逐段）"""
    rng = np.random.default_rng(3)
    A, B = _path(rng, 120)
    frames = [{"i": i, "tool": 1 if i < 70 else 2, "home": i == 50, "axis": (0.0, 0.0, 1.0),
               "a": tuple(a), "b": tuple(b)} for i, (a, b) in enumerate(zip(A, B, strict=True))]
    built = {1: DX.Tool.from_spec({"kind": "ballend", "d": 6, "L": 18}), 2: DX.Tool.from_spec({"kind": "endmill", "d": 8, "L": 24})}
    st = DX.Dexel.box([0, 0, -20], [40, 30, 0], 0.5, pad=12)
    out = {}
    for batch in (1, 16, 64):
        monkeypatch.setattr(R, "BATCH", batch)
        dx, ck = st.copy(), {}
        vols = R._cut_frames(dx, built, frames, 25, ck)
        out[batch] = (dx, vols, ck)
    for batch in (16, 64):
        _same(out[1][0], out[batch][0])
        assert out[batch][1] == pytest.approx(out[1][1], abs=1e-8)
        assert sorted(out[batch][2]) == sorted(out[1][2]) == [25, 50, 75, 100]
        for n in out[1][2]:
            _same(out[1][2][n], out[batch][2][n])


@pytest.mark.parametrize("spec", [{"kind": "endmill", "d": 8, "L": 24}, {"kind": "ballend", "d": 6, "L": 18}, {"kind": "ballend", "d": 20, "L": 60}])
def test_exact_sweep_matches_dense_sampling(spec):
    """平底、球头刀竖直走一段：解析解与按 s 密取 20 万个刀位逐个求交的结果一致（≤ 1e-3 mm，差的是取样误差）；
    斜着上下走（螺旋下刀、坡走）时射线只在很窄一段 s 里碰到刀具，也不漏"""
    tl = DX.Tool.from_spec(spec)
    rng = np.random.default_rng(11)
    ss = np.linspace(0.0, 1.0, 200_001)
    n_hit = 0
    for _ in range(25):
        a = rng.uniform(-3, 3, 3)
        m = rng.normal(size=3) * rng.choice([0.3, 3.0])
        for k in range(3):
            o = rng.uniform(-6, 6, 3) + a + 0.5 * m
            o[k] = 0.0
            d = np.zeros(3)
            d[k] = 1.0
            O = np.repeat(o[None], len(ss), 0)
            ti, to = DX._ray_tool(O, d, a + ss[:, None] * m, np.broadcast_to([0.0, 0.0, 1.0], (len(ss), 3)), tl)
            ei, eo = DX._sweep_round_vertical(tl, o[None], k, a[None], m[None])
            if np.isnan(ti).all():
                assert not eo[0] > ei[0] + 1e-3
                continue
            n_hit += 1
            assert ei[0] == pytest.approx(np.nanmin(ti), abs=1e-3) and ei[0] <= np.nanmin(ti) + 1e-9
            assert eo[0] == pytest.approx(np.nanmax(to), abs=1e-3) and eo[0] >= np.nanmax(to) - 1e-9
    assert n_hit > 20


def test_exact_path_catches_ramp_window_sampling_missed():
    """平底刀 Ø8 斜着往上走（坡走）：射线只在 s ∈ [0.535, 0.553] 碰到刀具。以前按刀位取样整根漏掉，成批的解析解切到"""
    tl = DX.Tool.from_spec({"kind": "endmill", "d": 8, "L": 24})
    a = np.array([21.56884158, 21.30232528, -8.10351534])
    m = np.array([-0.11780463, 3.64316504, 3.34469929])
    ti, to = DX._sweep_round_vertical(tl, np.array([[0.0, 27.25, -6.25]]), 0, a[None], m[None])
    assert to[0] - ti[0] == pytest.approx(1.503, abs=1e-3)

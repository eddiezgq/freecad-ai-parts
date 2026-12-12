"""ADR-0230（对标清单 B9）：螺旋精加工、放射精加工。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import heightfield
from tests.verification import record

BALL = F.Cutter(5.0, 5.0)
FLAT = F.Cutter(5.0, 0.0)
CUSP = 0.01
TOL = 0.01


def _dome(X, Y):
    """半球顶 R30，球心在原点"""
    return np.sqrt(np.maximum(0.0, 900.0 - X ** 2 - Y ** 2))


@pytest.fixture(scope="module")
def dome():
    return F.Mesh(heightfield(_dome, (-35, -35), (35, 35), 140))


def test_spiral_turns_one_stepover_apart_and_on_surface(dome):
    """球顶内 r ≤ 20：一条连续刀路；任一方向上相邻两圈半径差 = 行距；刀位就是精确刀位、逐点自查无过切"""
    so = F.cusp_stepover(BALL, CUSP)
    paths = F.spiral(dome, BALL, (-20, -20), (20, 20), stepover=so, center=(0, 0), r_out=20, tol=TOL, floor=0.0)
    assert len(paths) == 1
    P = paths[0]
    r = np.hypot(P[:, 0], P[:, 1])
    th = np.unwrap(np.arctan2(P[:, 1], P[:, 0]))
    assert np.all(np.diff(th) > 0)                            # 逆时针由里向外
    gaps = []
    for a in (0.3, 2.0, 4.5):
        rs = [np.interp(a + 2 * math.pi * k, th, r) for k in range(2, 25)]
        gaps += list(np.diff(rs))
    record(("螺旋相邻两圈半径差", "spiral turn spacing"), max(gaps, key=lambda g: abs(g - so)), so, tol=0.01, unit="mm",
           formula="r = r_in + s·θ/2π")
    assert np.allclose(gaps, so, atol=0.01)
    z = F.drop(dome, BALL, P[:, :2])["z"]
    assert np.abs(P[:, 2] - np.maximum(z, 0.0)).max() < 1e-6
    assert F.check(dome, BALL, P, TOL, floor=0.0) == []


def test_spiral_inward_and_clip(dome):
    """inward 由外向里；只给 x ≥ 0 的一半范围时刀路都在范围内（剪成多段）"""
    so = 2.0
    out = F.spiral(dome, BALL, (-20, -20), (20, 20), stepover=so, center=(0, 0), r_out=20, tol=0.05, floor=0.0)
    inn = F.spiral(dome, BALL, (-20, -20), (20, 20), stepover=so, center=(0, 0), r_out=20, inward=True, tol=0.05, floor=0.0)
    assert np.allclose(inn[0], out[-1][::-1])
    assert np.hypot(*inn[0][0, :2]) > np.hypot(*inn[0][-1, :2])
    half = F.spiral(dome, BALL, (0, -20), (20, 20), stepover=so, center=(0, 0), r_out=20, tol=0.05, floor=0.0)
    assert len(half) > 5
    assert min(p[:, 0].min() for p in half) >= -1e-9


def test_radial_spoke_spacing_and_thinning(dome):
    """辐条数是 2 的幂，外圈弧长 ≤ 行距；任一半径上相邻在走的辐条弧长 ≤ 行距；总长比全部走到中心少 40% 以上"""
    so = F.cusp_stepover(BALL, CUSP)
    r_out = 20.0
    dth, starts = F.radial_spokes(so, 0.0, r_out)
    n = len(starts)
    assert n & (n - 1) == 0 and dth * r_out <= so + 1e-12 and 2 * dth * r_out > so
    worst = 0.0
    for r in np.linspace(0.05, r_out, 400):
        on = [i for i, s in enumerate(starts) if s <= r + 1e-12]
        gap = max((on[(k + 1) % len(on)] - on[k]) % n or n for k in range(len(on))) * dth * r
        worst = max(worst, gap)
    record(("放射相邻在走辐条最大弧长", "radial max active spoke gap"), worst, so, tol=so, unit="mm",
           formula="辐条 i 从 s / (2^(k+1)·Δθ) 起（k = i 末尾 0 的个数）")
    assert worst <= so + 1e-9
    saving = 1 - sum(r_out - s for s in starts) / (n * r_out)
    assert saving > 0.40


def test_radial_paths_alternate_and_no_gouge(dome):
    """相邻辐条方向相反（一条向外、下一条向里）；每条刀位逐点自查无过切；接成程序动作后基本不抬刀"""
    so = F.cusp_stepover(BALL, CUSP)
    paths = F.radial(dome, BALL, (-20, -20), (20, 20), stepover=so, center=(0, 0), r_out=20, tol=TOL, floor=0.0)
    for k, p in enumerate(paths[:16]):
        r0, r1 = np.hypot(*p[0, :2]), np.hypot(*p[-1, :2])
        assert (r1 > r0) == (k % 2 == 0)
    assert all(F.check(dome, BALL, p, TOL, floor=0.0) == [] for p in paths)
    mv = F.path_moves(dome, BALL, paths, safe=40.0, f=1000.0, f_plunge=300.0, link_max=2 * so, lead_r=so, floor=0.0,
                      stay_down=4 * BALL.R, tol=TOL)
    assert sum(m["t"] == "rapid" for m in mv) <= 4
    assert F.moves_check(dome, BALL, mv, TOL, floor=0.0) == []


def test_refusals():
    with pytest.raises(ValueError, match="行距要大于 0"):
        F.spiral_xy(0.0, (0, 0), 0.0, 10.0, 0.5)
    with pytest.raises(ValueError, match="外半径"):
        F.radial_spokes(1.0, 5.0, 5.0)


def test_flat_endmill_default_stepover():
    """平底刀没有残留高度可算：cusp_stepover 返回 None，工作台缺省半个刀径（同已有规则）"""
    assert F.cusp_stepover(FLAT, CUSP) is None


@pytest.mark.freecad
def test_ui_spiral_radial_ops():
    """工作台：同一装夹加螺旋、放射精加工——用三维精加工的球头刀，出刀路（自查无过切才出）"""
    import json
    from pathlib import Path

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("spiral0230")
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        s = CO.setups(job)[0]
        for kind, title in (("spiral", "螺旋精加工"), ("radial", "放射精加工")):
            op = CO.add_op(s, kind)
            mv = json.loads(op.Moves)
            assert mv[0]["text"].startswith(title) and sum(mm["t"] == "feed" for mm in mv) > 100
    finally:
        App.closeDocument(doc.Name)

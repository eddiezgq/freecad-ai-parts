"""ADR-0188（书 15 章⑤）：平坦区圆鼻刀的行距、缓区平行刀路按主坡向。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import heightfield
from tests.verification import record

BALL = F.Cutter(5.0, 5.0)
BULL = F.Cutter(5.0, 1.0)


def test_tilted_cusp_matches_ball_formula():
    """球刀在倾角 θ 的平面上、水平行距 s：沿面的行距 s / cos θ，残高 R − √(R² − (s / (2 cos θ))²)"""
    for th in (0.0, 20.0, 40.0):
        s = 2.0
        want = 5.0 - math.sqrt(25.0 - (s / math.cos(math.radians(th)) / 2) ** 2)
        assert F.tilted_cusp(5.0, 5.0, s, th) == pytest.approx(want, rel=2e-3)


def test_bull_stepover_on_flat_and_on_five_degrees():
    """圆鼻刀 Ø10 R1、残高 0.005：真平面上行距 = 2(R − rc) + 2√(2·rc·h − h²) = 8.200；
    5° 斜面上平底留台阶，行距只有约 0.2——比同径球刀（约 0.447）还小，所以平坦区的行距按区域里实际最陡处定"""
    h = 0.005
    want = 2 * (5.0 - 1.0) + 2 * math.sqrt(2 * 1.0 * h - h * h)
    got = F.flat_stepover(BULL, h, 0.0)
    record(("圆鼻刀平面行距", "bull-nose stepover on a plane"), got, want, tol=1e-3, unit="mm", formula="2(R − rc) + 2√(2·rc·h − h²)")
    assert got == pytest.approx(want, abs=1e-3)
    s5 = F.flat_stepover(BULL, h, 5.0)
    assert 0.15 < s5 < F.flat_stepover(BALL, h, 5.0)
    assert F.tilted_cusp(5.0, 1.0, s5, 5.0) <= h + 1e-6


def test_flat_finish_takes_only_flat_and_steep_shallow_leaves_it():
    """中间一道 30° 的梁、两边平底：平坦区工序只走平底（加不超过刀半径的重叠带），不翻过梁顶（棱顶边接触的法向看着“平”，不算），
    行距按平面算（圆鼻刀接近刀径）；
    陡缓分区写 flat_deg = 5 时缓区不再含平台"""
    f = lambda X, Y: np.minimum(10.0, np.maximum(0.0, (14.0 - np.abs(X)) * math.tan(math.radians(30))))
    M = F.Mesh(heightfield(f, (-20, -10), (20, 10), 80))
    res = F.flat_finish(M, BULL, (-20, -10), (20, 10), tol=0.02, cusp=0.005, floor=0.0)
    assert res["paths"] and res["stepover"] > 7.0 and res["slope_max_deg"] < 0.1
    P = np.vstack(res["paths"])
    assert np.abs(P[:, 0]).min() > 14.0 - BULL.R - BULL.R - 0.5           # 只在平底和它外扩的重叠带（不超过刀半径）里，不翻过梁顶
    d = F.drop(M, BULL, P[:, :2])
    on_slope = (d["kind"] == 1) & (F.slope_deg(d["normal"]) >= 5.0)
    assert np.abs(d["cc"][on_slope][:, 0]).min() > 14.0 - 2 * BULL.R - 0.5  # 碰到坡面的只是重叠带
    ss = F.steep_shallow(M, BALL, (-20, -10), (20, 10), tol=0.02, cusp=0.02, floor=0.0, threshold_deg=45.0, flat_deg=5.0)
    assert not (ss["shallow_mask"] & (F.slope_deg(ss["cl"]["normal"]) < 5.0)).any()


def _ridges(X, Y):
    """沿 X 的三道梁（截面梯形，顶宽 6、坡 60°、高 6）：缓区（梁顶、梁间平底）是沿 X 的长条，陡坡把它们隔开"""
    period, top, h = 16.0, 6.0, 6.0
    run = h / math.tan(math.radians(60))
    u = np.abs(((Y + period / 2) % period) - period / 2)            # 离最近一道梁中线的距离
    return np.clip(h - (u - top / 2) / run * h, 0.0, h)


def _lifts(paths):
    return len(paths)


def test_parallel_along_contours_lifts_less():
    """书 15 章⑤ 验收：缓区平行刀路按主坡向（沿等高线）排，比按 XY 范围长边（这里是 Y，跨梁）排的段数（每段一次抬刀）少 20% 以上"""
    M = F.Mesh(heightfield(_ridges, (-15, -24), (15, 24), 120))
    kw = {"tol": 0.02, "cusp": 0.02, "floor": 0.0, "threshold_deg": 45.0}
    by_box = F.steep_shallow(M, BALL, (-15, -24), (15, 24), **kw)
    by_slope = F.steep_shallow(M, BALL, (-15, -24), (15, 24), angle_deg="slope", **kw)
    assert by_slope["angle_deg"] == pytest.approx(0.0, abs=1.0) or by_slope["angle_deg"] == pytest.approx(180.0, abs=1.0)
    n0, n1 = _lifts(by_box["shallow"]), _lifts(by_slope["shallow"])
    record(("按主坡向排的缓区段数比", "shallow segment ratio, contour vs long side"), n1 / n0, 0.8, tol=0.8, unit="",
           formula="< 0.8")
    assert n1 <= 0.8 * n0, (n0, n1)


def test_main_slope_of_plane_and_flat():
    """单一斜面：主坡向就是下坡方向（与等高线垂直）；全水平返回 None"""
    n = np.array([[math.sin(math.radians(20)) * math.cos(math.radians(30)), math.sin(math.radians(20)) * math.sin(math.radians(30)),
                   math.cos(math.radians(20))]] * 5)
    assert F.main_slope_deg(n, np.ones(5, bool)) == pytest.approx(30.0)
    assert F.contour_angle_deg(n, np.ones(5, bool)) == pytest.approx(120.0)
    assert F.main_slope_deg(np.array([[0, 0, 1.0]] * 3), np.ones(3, bool)) is None


@pytest.mark.freecad
def test_ui_flat_op_with_steep_shallow():
    """界面：同一装夹加陡缓分区和平坦区精加工——平坦区用刀具库里最大的平底刀（株洲钻石库没有圆鼻刀），
    陡缓分区的 spec 写 flat_deg（真平面让出）；平坦区刀路行距大于半个刀径（型腔底是真平面，圆角不算平坦区）"""
    import json
    from pathlib import Path

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("flat0188")
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        s = CO.setups(job)[0]
        ss = CO.add_op(s, "steep_shallow")
        fl = CO.add_op(s, "flat")
        assert fl.ToolId.startswith("GM-") and "B-R" not in fl.ToolId, fl.ToolId
        assert CO._mill_spec(job, ss)["flat_deg"] == pytest.approx(CO.FLAT_DEG)
        mv = json.loads(fl.Moves)
        so = float(mv[0]["text"].split("行距")[-1])
        d = next(t for t in json.loads(Path(lib).read_text(encoding="utf-8"))["tools"] if t["id"] == fl.ToolId)["diameter_mm"]
        assert so > 0.5 * d and any(mm["t"] == "feed" for mm in mv)
    finally:
        App.closeDocument(doc.Name)

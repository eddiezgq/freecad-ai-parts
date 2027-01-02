"""细则-F26 决定 1、2：没倒圆的内角——距离按真实曲线量，说出是哪条棱；只看应力也能认出像尖角。
起因：RJ-201 轴肩（圆棱 R25）上的最危险点真实距离 0.1 mm，旧代码用 3 点折线代替整圆，量成 27.3 mm，于是说“附近没有凹棱”。"""
import math
from pathlib import Path

import pytest

pytest.importorskip("gmsh")

import analysis
from analysis.fea import geometry, study, trust
from tests.test_fea_check_accuracy_convergence import _conv, _need_fea, _write

RJ = Path(__file__).parents[1] / "examples/wenquest-fea/02-rj201-shaft-sentence/RJ-201.step"
RJ_VALUES, RJ_H = [819.0, 881.0, 1006.0, 1328.0], [1.556, 1.163, 0.7572, 0.3925]     # 服务器运行 53199238254


def _shoulder(o):
    o.fuse([(3, o.addCylinder(0, 0, 0, 0, 0, 20, 40))], [(3, o.addCylinder(0, 0, 20, 0, 0, 40, 25))])


def _half(o):
    """半圆凸台：凹棱是半圆弧加一条直边"""
    b = o.addBox(-40, -40, 0, 80, 80, 20)
    h = o.intersect([(3, o.addCylinder(0, 0, 20, 0, 0, 30, 25))], [(3, o.addBox(0, -40, 10, 40, 80, 60))])[0]
    o.fuse([(3, b)], h)


def _spline(o):
    """椭圆凸台：凹棱是椭圆"""
    b = o.addBox(-40, -40, 0, 80, 80, 20)
    w = o.addPlaneSurface([o.addCurveLoop([o.addEllipse(0, 0, 20, 30, 15)])])
    o.fuse([(3, b)], [d for d in o.extrude([(2, w)], 0, 0, 20) if d[0] == 3])


def test_rj201_shoulder_distance_is_to_the_true_circle():
    p = (22.87, -10.1, 10.1)
    d, e, at = geometry.nearest_edge(p, geometry.concave_edges(str(RJ)))
    assert d == pytest.approx(math.hypot(math.hypot(p[0], p[1]) - 25, 0.1), abs=0.01)
    assert e["circle"] == {"radius_mm": pytest.approx(25, abs=1e-3), "center_mm": pytest.approx([0, 0, 10], abs=1e-3)}
    assert math.hypot(at[0], at[1]) == pytest.approx(25, abs=0.011)


@pytest.mark.parametrize("deg", [0, 17, 45, 100, 181, 299.5, 359])
def test_full_circle_distance(tmp_path, deg):
    ce = geometry.concave_edges(_write(tmp_path, "s", _shoulder)[0])
    a = math.radians(deg)
    assert len(ce) == 1
    assert geometry.distance_to_edges((28 * math.cos(a), 28 * math.sin(a), 24), ce) == pytest.approx(5.0, abs=0.01)


def test_arc_line_ends_and_ellipse_distance(tmp_path):
    ce = geometry.concave_edges(_write(tmp_path, "h", _half)[0])
    assert sorted(round(e["length_mm"], 1) for e in ce) == [50.0, 78.5]        # 半圆柱与平面相交的竖棱是凸的：旧代码把其中一条当成凹棱
    a = math.radians(83)
    assert geometry.distance_to_edges((25 * math.cos(a), 25 * math.sin(a), 21), ce) == pytest.approx(1.0, abs=0.01)
    assert geometry.distance_to_edges((0, 24.5, 21), ce) == pytest.approx(1.0, abs=0.01)          # 直边靠端部：旧代码只取中间一半
    el = geometry.concave_edges(_write(tmp_path, "e", _spline)[0])
    for t in (0.1, 1.0, 2.5, 4.4):
        assert geometry.distance_to_edges((30 * math.cos(t), 15 * math.sin(t), 21), el) == pytest.approx(1.0, abs=0.01)


def _material_share(step, tmp, edges):
    """不看法向的独立核对：绕棱画半径 0.02 mm 的小圈，数圈上有多少在材料里；超过一半就是内角"""
    import numpy as np
    gm = geometry._gmsh()
    vols = [t for _, t in geometry.load_step(gm, str(step), str(tmp))]
    m, out = gm.model, {}
    for e in edges or [t for _, t in m.getEntities(1)]:
        if len(m.getAdjacencies(1, e)[0]) != 2:
            continue
        lo, hi = m.getParametrizationBounds(1, e)
        u = [lo[0] + 0.5 * (hi[0] - lo[0])]
        p, d = np.array(m.getValue(1, e, u)), np.array(m.getDerivative(1, e, u))
        d /= np.linalg.norm(d)
        a = np.cross(d, [1, 0, 0] if abs(d[0]) < 0.9 else [0, 1, 0])
        a /= np.linalg.norm(a)
        b = np.cross(d, a)
        ring = [p + 0.02 * (math.cos(k) * a + math.sin(k) * b) for k in np.linspace(0, 2 * math.pi, 120, endpoint=False)]
        out[e] = sum(any(m.isInside(3, v, list(x)) for v in vols) for x in ring) / len(ring)
    return out


@pytest.mark.parametrize("name", ["dome", "TakeupLink", "NeedleRod", "mold-cavity", "RJ-201"])
def test_concave_edges_agree_with_material_share(tmp_path, name):
    """真零件逐条棱对：前四个零件旧代码共漏 10 条内角（球面、圆柱面、自由曲面与平面相交处）"""
    step = next(Path(__file__).parents[1].glob(f"examples/**/{name}.step"))
    got = {e["id"] for e in geometry.concave_edges(str(step))}
    share = _material_share(step, tmp_path, None)
    assert {e for e, v in share.items() if v > 0.55} == got


def test_linearization_line_ending_at_round_corner_is_unreliable(tmp_path):
    """应力线性化的端点贴着圆形内角：判未知（旧代码漏判）"""
    step = _write(tmp_path, "s", _shoulder)[0]
    a = math.radians(40)
    row = {"start_mm": [25 * math.cos(a), 25 * math.sin(a), 20.0], "end_mm": [0.0, 0.0, 20.0], "local_h_mm": 1.0, "unreliable": []}
    seen = []
    from analysis.fea import linearize as LN
    real, LN.finish = LN.finish, seen.append
    try:
        study._linear_corners([row], {"bodies": [{"id": "b1", "step_path": step}]})
    finally:
        LN.finish = real
    assert seen == [row] and "没倒圆的内角" in row["unreliable"][0]


def test_growth_slope_tells_corner_from_smooth():
    k = trust.growth_slopes(RJ_VALUES, RJ_H)
    assert k == pytest.approx([0.251, 0.309, 0.423], abs=0.002)
    assert trust.looks_singular(RJ_VALUES, RJ_H)
    hs = [2.0, 1.0, 0.5, 0.25]
    assert trust.looks_singular([100 * (1 + 2 * h ** -0.4555) for h in hs], hs)      # 90° 内角：σ = σ₀ + K h^−0.4555，指数由小往大靠
    assert not trust.looks_singular([61.0, 62.0, 63.2], [2.0, 1.25, 0.78])           # 带孔板前三层（ADR-0249 F2-1）
    assert not trust.looks_singular([100.0, 180.0, 200.0, 205.0], hs)                # 先快后慢：在收敛
    assert trust.growth_slopes([1.0, 2.0], [1.0, 1.0]) == [] and not trust.looks_singular([0.0, 1.0, 2.0], [3.0, 2.0, 1.0])


def test_corner_item_names_the_edge():
    ce = geometry.concave_edges(str(RJ))
    bad = trust.convergence(RJ_VALUES, 1.6, 0.05, "最大应力", RJ_H)
    it = study._corner_item((22.87, -10.1, 10.1), ce, RJ_VALUES, RJ_H, bad)
    assert it["verdict"] == "fail" and "半径 25 mm 的圆棱，圆心 (0, 0, 10)" in it["text"] and "倒圆" in it["fix"]
    assert it["concave_edge_distance_mm"] < 0.15
    assert study._corner_item((0.0, 0.0, 40.0), ce, RJ_VALUES, RJ_H, bad) is None                 # 离棱远
    assert study._corner_item((25.0, 0.0, 10.0), ce, RJ_VALUES, RJ_H, {**bad, "verdict": "pass"}) is None
    assert study._corner_item((25.0, 0.0, 10.0), ce, [100.0, 104.0, 103.0], RJ_H[:3], bad) is None   # 没有一直涨


def test_round_shoulder_bending_is_singular_without_fourth_level(tmp_path):
    """阶梯轴受弯、轴肩不倒圆：三层就说清是哪条棱，不再多算第 4 层"""
    _need_fea()
    step, fl = _write(tmp_path, "s", _shoulder)
    at = {z: [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][2] - z) < 1e-6] for z in (0, 60)}
    r = analysis.run("fea", {"format": "fea-study/1", "name": "f26", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}], "mesh": {"size_mm": 8},
                             "supports": [{"type": "fixed", "body": "b1", "faces": at[0]}],
                             "loads": [{"type": "force", "body": "b1", "faces": at[60], "vector_n": [3000.0, 0, 0]}],
                             "steps": [{"id": "s1", "type": "static"}]})
    assert r["status"] == "ok", r["messages"]
    it = _conv(r)
    assert it["verdict"] == "fail" and "半径 25 mm 的圆棱" in it["text"]
    assert len(r["data"]["steps"][0]["trust"]["levels"]) == 3

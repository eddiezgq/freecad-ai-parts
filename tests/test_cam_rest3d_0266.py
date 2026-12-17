"""ADR-0266：三维残料开粗的残料来源 = 参考刀（对标清单 B2）"""
import math

import numpy as np
import pytest

from analysis.cam import rough3d as R3


def _brute(cl, g, spec):
    """手算基准：参考刀在每个格心 p 放到 cl(p)，格 x 的料顶 = min_p cl(p) + 外形(|p − x|)"""
    R, prof = R3.tool_profile(spec)
    n = math.ceil(R / g.h)
    out = np.full_like(cl, np.inf)
    for di in range(-n, n + 1):
        for dj in range(-n, n + 1):
            r = math.hypot(di, dj) * g.h
            if r > R:
                continue
            sh = np.full_like(cl, np.inf)
            xs = slice(max(di, 0), cl.shape[0] + min(di, 0))
            xd = slice(max(-di, 0), cl.shape[0] + min(-di, 0))
            ys = slice(max(dj, 0), cl.shape[1] + min(dj, 0))
            yd = slice(max(-dj, 0), cl.shape[1] + min(-dj, 0))
            sh[xd, yd] = cl[xs, ys]
            np.minimum(out, sh + prof(r), out=out)
    return out


@pytest.mark.parametrize("spec", [{"kind": "endmill", "d": 6.0}, {"kind": "ballend", "d": 6.0},
                                  {"kind": "bullnose", "d": 6.0, "corner_r": 1.0}])
@pytest.mark.parametrize("seed", range(3))
def test_ref_stock_top_upper_bound_and_close(spec, seed):
    """参考刀料顶只会算高（不漏铣），且比手算基准高出不超过一格内外形变化 + 公差"""
    rng = np.random.default_rng(seed)
    g = R3.Grid(0.0, 0.0, 0.25, 60, 50)
    cl = np.cumsum(rng.normal(0, 0.3, (60, 50)), axis=0) - 5.0
    tol = 0.2
    env = R3.ref_stock_top(cl, g, spec, tol=tol)
    ref = _brute(cl, g, spec)
    assert (env >= ref - 1e-9).all()
    assert (env <= cl + 1e-9).all()                       # 不会比参考刀刀尖还高
    _R, prof = R3.tool_profile(spec)
    slack = tol + max(prof(r + g.h) - prof(r) for r in np.linspace(0, 3.0 - g.h, 40)) + 0.6   # 收一格的圆盘最多漏 1 格内的低点
    assert float(np.median(env - ref)) <= slack


def test_plan_ref_tool_rest_corner():
    """方腔竖角：φ10 参考刀在角里留一块月牙，φ4 残料开粗只铣角上；没有参考刀、没有前面工序时 plan 照旧按整块毛坯"""
    def box_tris():
        # 30×30 方腔、深 10，腔外顶面 Z0
        pts = []
        for x0, x1, y0, y1, z in [(0, 30, 0, 30, -10.0)]:
            pts += [[(x0, y0, z), (x1, y0, z), (x1, y1, z)], [(x0, y0, z), (x1, y1, z), (x0, y1, z)]]
        for x0, x1, y0, y1 in [(-10, 40, -10, 0), (-10, 40, 30, 40), (-10, 0, 0, 30), (30, 40, 0, 30)]:
            pts += [[(x0, y0, 0.0), (x1, y0, 0.0), (x1, y1, 0.0)], [(x0, y0, 0.0), (x1, y1, 0.0), (x0, y1, 0.0)]]
        return np.array(pts, float)

    tri = box_tris()
    lo, hi = (0.0, 0.0, -10.0), (30.0, 30.0, 0.0)
    p = R3.plan(tri, lo, hi, {"kind": "endmill", "d": 4}, stepdown=2.0, radial=0.0, axial=0.0, tol=0.2,
                ref_tool={"kind": "endmill", "d": 10}, ignore=0.05, flat_detect=False)
    assert p["levels"]
    cut = np.zeros_like(p["levels"][0]["to_cut"])
    for L in p["levels"]:
        cut |= L["to_cut"]
    g = p["grid"]
    xs, ys = g.centers()
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    near_corner = np.min([np.hypot(X - cx, Y - cy) for cx in (0, 30) for cy in (0, 30)], axis=0)
    assert cut.any()
    assert (near_corner[cut] < 5.0 * math.sqrt(2) + 0.5).all()      # 只在四个角（φ10 刀留的月牙）里铣
    full = R3.plan(tri, lo, hi, {"kind": "endmill", "d": 4}, stepdown=2.0, radial=0.0, axial=0.0, tol=0.2, flat_detect=False)
    assert sum(int(L["to_cut"].sum()) for L in full["levels"]) > 20 * int(cut.sum())


def _segs_time(mv, tool_n, f0):
    segs, p, t = [], None, 0.0
    for m in mv:
        if "x" in m:
            q = [m["x"], m["y"], m["z"]]
            if p is not None and m["t"] != "rapid":
                segs.append({"t": "feed", "tool": tool_n, "a": p, "b": q, "line": 1, "f": f0})
                t += math.dist(p, q) / float(m.get("f") or f0)
            p = q
    return segs, t


def _height(ops_mv, box):
    from analysis.cam import sim as SM

    segs = []
    for n, mv in ops_mv:
        segs += _segs_time(mv, n, 1000.0)[0]
    return SM.simulate_mill({"moves": segs}, {"box": box, "top": 0.0},
                            {1: {"kind": "endmill", "d": 10.0}, 2: {"kind": "endmill", "d": 6.0}}, h=0.4)["H"]


def _ops():
    from analysis.cam import tools as TL

    lib = TL.load()
    em10, em6 = TL.get(lib, "EM10"), TL.get(lib, "EM6")
    rough = {"type": "rough3d", "tool": em10, "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
             "step_down_mm": 3.0, "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2}
    small = {"tool": em6, "number": 2, "rpm": 6000, "feed_mm_min": 1200, "plunge_mm_min": 400,
             "step_down_mm": 1.0, "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2}
    return rough, small


@pytest.mark.freecad
def test_rest3d_terraces_not_whole_level():
    """碗形型腔 + 锥台（ADR-0167 端到端零件），φ10 三维开粗（层深 3）后 φ6 残料开粗（层深 1，来源 = 前面工序）：
    残料是一圈圈台阶，Adaptive2d 不认料多边形的洞，原来把洞里已铣空的地方整片再铣（用时是 φ6 整件开粗的 92 %）。
    现在切削时间不到 φ6 整件开粗的 70 %，剩料逐格不比它多出 1 mm（一层残料层深）以上（仿真取样的孤立格子除外：多出 0.5 mm 以上的不到千分之二）"""
    import FreeCAD
    import Part

    from freecad_addon.fc import cam_fc
    from tests.verification import record

    blk = Part.makeBox(100, 80, 30)
    bowl = blk.cut(Part.makeSphere(45, FreeCAD.Vector(50, 40, 60)))
    shape = bowl.fuse(Part.makeCone(10, 3, 12, FreeCAD.Vector(50, 40, 14))).removeSplitter()
    rough, small = _ops()
    prog1, _ = cam_fc.program(shape, [rough, {**small, "type": "rough3d"}])
    prog2, _ = cam_fc.program(shape, [rough, {**small, "type": "rest3d"}])
    r_mv, mv1, mv2 = prog1["ops"][0]["moves"], prog1["ops"][1]["moves"], prog2["ops"][1]["moves"]
    t1, t2 = _segs_time(mv1, 2, 1200.0)[1], _segs_time(mv2, 2, 1200.0)[1]
    box = (0, 0, 100, 80)
    d = _height([(1, r_mv), (2, mv2)], box) - _height([(1, r_mv), (2, mv1)], box)
    print(f"bowl: t1={t1:.2f} t2={t2:.2f} min; dH p99.9={float(np.percentile(d, 99.9)):.3f} >0.5: {float((d > 0.5).mean()):.4f}")
    record(("三维残料开粗（台阶残料）：切削时间 / 小刀整件开粗", "3D rest roughing (terrace rest): cutting time / full roughing with the small tool"),
           t2 / t1, 0.7, tol=0.7, rel=False, unit="1", formula="≤ 0.7")
    assert t2 < 0.7 * t1
    assert float(np.percentile(d, 99.9)) <= 1.0 + 1e-6 and (d > 0.5).mean() < 0.002


@pytest.mark.freecad
def test_rest3d_ref_tool_same_as_previous_ops_on_pocket():
    """方腔（60 × 40、深 15、竖壁直角），φ10 三维开粗（层深 3、余量 0.3）后 φ6 残料开粗（层深 1）：
    1 φ6 整件三维开粗（对照基准）；2 残料来源 = 前面工序；3 残料来源 = 参考刀 φ10 平底（前面工序不参与）。
    竖壁、平底没有层间台阶，残料只在四个竖角：2、3 的切削时间都不到 1 的 30 %；剩料逐格相差超过 0.5 mm 的格子不到千分之二
    （粗加工刀路在仿真里留下零星没扫到的格子，1 会铣掉、2 和 3 按刀路算残料认为已铣掉），3 与 2 的 99.9 % 分位相差不超过 0.5 mm"""
    import FreeCAD
    import Part

    from freecad_addon.fc import cam_fc
    from tests.verification import record

    shape = Part.makeBox(100, 80, 30).cut(Part.makeBox(60, 40, 15, FreeCAD.Vector(20, 20, 15)))
    rough, small = _ops()
    prog1, _ = cam_fc.program(shape, [rough, {**small, "type": "rough3d"}])
    prog2, _ = cam_fc.program(shape, [rough, {**small, "type": "rest3d"}])
    prog3, _ = cam_fc.program(shape, [{**small, "type": "rest3d", "rest_ref": {"d": 10.0, "corner_r": 0.0}}])
    r_mv = prog1["ops"][0]["moves"]
    mv1, mv2, mv3 = prog1["ops"][1]["moves"], prog2["ops"][1]["moves"], prog3["ops"][0]["moves"]
    t1, t2, t3 = (_segs_time(m, 2, 1200.0)[1] for m in (mv1, mv2, mv3))
    box = (0, 0, 100, 80)
    H1 = _height([(1, r_mv), (2, mv1)], box)
    H2 = _height([(1, r_mv), (2, mv2)], box)
    H3 = _height([(1, r_mv), (2, mv3)], box)
    print(f"pocket: t1={t1:.2f} t2={t2:.2f} t3={t3:.2f} min; " + "; ".join(
        f"p99.9={float(np.percentile(d, 99.9)):.3f} >0.5 {float((d > 0.5).mean()):.4f}" for d in (H2 - H1, H3 - H1, np.abs(H3 - H2))))
    record(("三维残料开粗（参考刀）：切削时间 / 小刀整件开粗", "3D rest roughing (reference tool): cutting time / full roughing with the small tool"),
           t3 / t1, 0.3, tol=0.3, rel=False, unit="1", formula="≤ 0.3")
    assert t2 < 0.3 * t1 and t3 < 0.3 * t1
    for d in (H2 - H1, H3 - H1, np.abs(H3 - H2)):
        assert (d > 0.5).mean() < 0.002
    assert float(np.percentile(np.abs(H3 - H2), 99.9)) <= 0.5 + 1e-6

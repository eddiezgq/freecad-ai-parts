"""ADR-0259：圆弧段刀具（桶形刀）——刀刃外形、刀位、法曲率、残留高度、仿真（对标清单 C9）。"""

import math

import numpy as np
import pytest

from analysis.cam import barrel as BR
from analysis.cam import dexel as DX
from analysis.cam import fiveaxis as FA
from tests.verification import record

TAP = {"form": "tapered", "d": 10.0, "rt": 1.5, "Rs": 250.0, "taper_deg": 10.0, "L": 40.0}
TAN = {"form": "tangent", "d": 10.0, "rt": 1.5, "Rs": 85.0, "L": 30.0}
LENS = {"form": "lens", "d": 10.0, "rt": 1.0, "Rs": 40.0, "L": 15.0}


def _mk(p):
    return BR.make(p["form"], p["d"], p["rt"], p["Rs"], p.get("taper_deg"), p.get("L"))


def _spec(p):
    sp = {"kind": "barrel", "form": p["form"], "d": p["d"], "corner_r": p["rt"], "seg_r": p["Rs"], "L": p["L"]}
    if p.get("taper_deg"):
        sp["taper"] = p["taper_deg"]
    return sp


@pytest.mark.parametrize("p", [TAP, TAN, LENS])
def test_profile_tangent_continuous(p):
    """各段在交界处位置、切线都连续；从刀尖 (0, 0) 起，到刀径 d/2 止"""
    b = _mk(p)
    a0 = b.arcs[0]
    assert np.allclose(a0.point(0.0), (0.0, 0.0), atol=1e-12)
    for x, y in zip(b.arcs, b.arcs[1:]):
        assert x.hi == pytest.approx(y.lo, abs=1e-15)          # 同一 φ 处相接 = 法向相同 = 相切
        assert np.allclose(x.point(x.hi), y.point(y.lo), atol=1e-9)
    assert b.arcs[-1].point(b.arcs[-1].hi)[0] == pytest.approx(p["d"] / 2, abs=1e-9)
    if p["form"] == "tapered":                                   # 相接处母线与刀轴夹角 = 锥角
        assert math.degrees(b.segment.lo) == pytest.approx(90 - p["taper_deg"])
    if p["form"] == "tangent":                                   # 大圆弧上端与圆柱相切
        assert b.arcs[-1].hi == pytest.approx(math.pi / 2)
    assert b.segment.rho == p["Rs"]


def test_bad_shapes_rejected():
    with pytest.raises(BR.BarrelError, match="锥角"):
        BR.make("tapered", 10, 1.5, 250, None)
    with pytest.raises(BR.BarrelError, match="够不着"):
        BR.make("tapered", 10, 1.5, 8, 1)                     # 锥角小、大圆弧小：圆弧往上收回去也到不了刀径
    with pytest.raises(BR.BarrelError):
        BR.make("lens", 10, 6, 40)                             # 圆角比刀径一半大
    with pytest.raises(BR.BarrelError, match="不认识"):
        BR.make("barrel", 10, 1, 40)


def _surface(b, tip, w, n_phi=400, n_th=181):
    """刀刃面上的点（刃长以内）"""
    u = np.cross(w, [1.0, 0.0, 0.0] if abs(w[0]) < 0.9 else [0.0, 1.0, 0.0])
    u /= np.linalg.norm(u)
    v = np.cross(w, u)
    th = np.linspace(0, 2 * math.pi, n_th)
    pts = []
    for a in b.arcs:
        ph = np.linspace(a.lo, b.cut_hi(a), n_phi)
        r, z = a.point(ph)
        for ri, zi in zip(r, z):
            pts.append(tip + zi * w + ri * (np.cos(th)[:, None] * u + np.sin(th)[:, None] * v))
    return np.vstack(pts)


@pytest.mark.parametrize("p", [TAP, TAN, LENS])
def test_contact_tip_touches_plane_brute_force(p):
    """标准题：刀尖公式放好的刀，整个刀刃面都在曲面切平面上方，最低点就是接触点（暴力取点对照）"""
    b = _mk(p)
    rng = np.random.default_rng(3)
    pt = np.array([1.0, 2.0, -3.0])
    for _ in range(12):
        n = FA._unit(rng.normal(size=3))
        a = b.arcs[rng.integers(len(b.arcs))]
        phi = rng.uniform(a.lo + 1e-3, b.cut_hi(a) - 1e-3)
        q = FA._unit(np.cross(n, rng.normal(size=3)))
        w = math.cos(phi) * n + math.sin(phi) * q
        tip = BR.contact_tip(b, pt, n, w)
        S = _surface(b, tip, w)
        h = (S - pt) @ n
        assert h.min() > -2e-6                                   # 不过切
        k = int(np.argmin(h))
        assert np.linalg.norm(S[k] - pt) < 0.2                      # 最低点就在接触点附近（取点间距 2° × 半径 5 以内）


def test_contact_off_edge_is_none():
    b = _mk(TAP)
    n = np.array([0.0, 0.0, 1.0])
    w = FA._unit([1.0, 0.0, 0.01])                              # φ ≈ 89.4° > 大圆弧上端 87.3°：落在圆柱上
    assert BR.contact_tip(b, [0, 0, 0], n, w) is None
    b2 = BR.make("tangent", 10, 1.5, 85, None, 10.0)            # 刃长 10 以上不算刀刃
    w2 = FA._unit([math.sin(math.radians(89)), 0.0, math.cos(math.radians(89))])
    assert BR.contact_tip(b2, [0, 0, 0], n, w2) is None


def test_torus_formula_is_special_case():
    """圆鼻刀公式（ADR-0188）是刀位公式的特例：同一组 a、c、ρ 给同一个刀尖"""
    R, rc = 5.0, 1.0
    b = BR.Barrel("lens", R, rc, rc, 30.0, (BR.Arc(R - rc, rc, rc, 0.0, math.pi / 2),), 0)
    n = FA._unit([0.3, -0.2, 1.0])
    w = FA.tilt_axis(n, [1.0, 0.0, 0.0], 15.0, 5.0)
    t1 = BR.contact_tip(b, [0, 0, 0], n, w)
    t2, _ = FA.torus_surface(np.array([[0.0, 0, 0], [1.0, 0, 0]]), np.array([n, n]), R, rc, axes=np.array([w, w]))
    assert np.allclose(t1, t2[0], atol=1e-12)


def test_side_radius_euler():
    """法曲率半径：透镜形大圆弧是球面，各方向都是 R_s；锥形桶侧倒时行距方向在子午面里 = R_s，前倒时是平行圆方向 (a + ρ sin φ)/sin φ"""
    n = np.array([0.0, 0.0, 1.0])
    lens = _mk(LENS)
    for lead in (2.0, 5.0):
        w = FA.tilt_axis(n, [1, 0, 0], lead, 0.0)
        assert BR.side_radius(lens, n, w, [0, 1, 0]) == pytest.approx(40.0, rel=1e-9)
        assert BR.side_radius(lens, n, w, [1, 0, 0]) == pytest.approx(40.0, rel=1e-9)
    tap = _mk(TAP)
    phi = tap.auto_phi()
    w = FA.tilt_axis(n, [1, 0, 0], 0.0, math.degrees(phi))
    assert BR.side_radius(tap, n, w, [0, 1, 0]) == pytest.approx(250.0, rel=1e-9)
    s = tap.segment
    assert BR.side_radius(tap, n, w, [1, 0, 0]) == pytest.approx((s.a + s.rho * math.sin(phi)) / math.sin(phi), rel=1e-9)
    assert BR.scallop(250.0, 3.0) == pytest.approx(250 - math.sqrt(250 ** 2 - 1.5 ** 2))


def test_auto_axis():
    """自动刀轴：锥形桶侧倒到大圆弧中点、刀轴朝上；透镜形沿走刀方向前倾"""
    n = FA._unit([0.0, -1.0, 0.2])                              # 近乎竖直的壁
    tap = _mk(TAP)
    w = BR.axis(tap, n, [1.0, 0.0, 0.0])
    assert math.acos(np.dot(n, w)) == pytest.approx(tap.auto_phi(), abs=1e-9)
    assert w[2] > 0.9                                           # 刀杆朝上，不是朝下
    lens = _mk(LENS)
    w = BR.axis(lens, np.array([0, 0, 1.0]), [1.0, 0.0, 0.0])
    assert w[0] > 0 and abs(w[1]) < 1e-12 and math.acos(w[2]) == pytest.approx(lens.auto_phi())


def test_dexel_tool_matches_profile():
    """dexel 刀具（刀尖精确球 + 截圆锥）与刀刃外形 z(r) 一致到弦高 0.001"""
    for p in (TAP, TAN, LENS):
        b = _mk(p)
        tool = DX.Tool.from_spec(_spec(p))
        dx = DX.Dexel.box([-6, -6, -1], [6, 6, 0], 0.1)
        dx.cut(tool, [0, 0, -0.9], [0, 0, -0.9])
        top = np.nanmax(np.where(np.isfinite(dx.E[2]), dx.E[2], np.nan), -1)
        U, V = np.meshgrid(dx.c[0], dx.c[1], indexing="ij")
        r = np.hypot(U, V)
        m = r < p["d"] / 2 - 0.05
        cut = np.where(np.isnan(top), -1.0, top)                 # 整根射线切光：刀刃在毛坯底面以下
        expect = np.minimum(-0.9 + b.lower(r), 0.0)
        ok = m & (expect > -1.0 + 1e-6)
        slope = np.abs(b.lower(r[ok] + 1e-4) - b.lower(r[ok] - 1e-4)) / 2e-4
        assert (np.abs(cut[ok] - expect[ok]) / np.sqrt(1 + slope ** 2)).max() < 0.0012   # 按法向量：弦高 0.001
        hm = b.lower(np.array([0.0, 1.0, 4.0]))
        assert np.all(np.diff(hm) > 0)


@pytest.mark.parametrize("p,lead", [(TAP, False), (LENS, True)])
def test_scallop_on_plane_by_dexel(p, lead):
    """标准题：平面上相邻两行，dexel 切出来的残留高度 = R_e − √(R_e² − s²/4)（R_e 由 Euler 公式）"""
    b = _mk(p)
    step = 3.0
    n = np.array([0.0, 0.0, 1.0])
    f = np.array([1.0, 0.0, 0.0])
    w = BR.axis(b, n, f)
    re = BR.side_radius(b, n, w, [0.0, 1.0, 0.0])
    expect = BR.scallop(re, step)
    tool = DX.Tool.from_spec(_spec(p))
    dx = DX.Dexel.box([-2.5, -0.5, -0.5], [2.5, step + 0.5, 0.1], 0.05)
    for y in (0.0, step):
        a = BR.contact_tip(b, [-8.0, y, 0.0], n, w)
        c = BR.contact_tip(b, [8.0, y, 0.0], n, w)
        dx.cut(tool, a, c, w)
    U, V = np.meshgrid(dx.c[0], dx.c[1], indexing="ij")
    top = np.nanmax(dx.E[2], -1)
    m = (np.abs(U) < 2) & (V > 0.1) & (V < step - 0.1)
    got = float(np.nanmax(top[m]))
    record((f"桶形刀（{p['form']}）平面上行距 3 mm 的残留高度（dexel 切出）", f"barrel cutter ({p['form']}) scallop on a plane, 3 mm stepover (dexel)"),
           got, expect, tol=0.0015, rel=False, unit="mm", formula="R_e − √(R_e² − s²/4)，1/R_e = cos²θ/ρ + sin²θ·sin φ/(a + ρ sin φ)")
    assert got == pytest.approx(expect, abs=0.0015)
    assert float(np.nanmin(top[m])) > -0.0015                    # 平面以下没切
    assert expect > 0.003 and BR.scallop(5.0, step) > 5 * expect    # 同直径球头刀残留高度大好几倍


def test_heightmap_sim_barrel():
    """高度图仿真按刀刃最低点 z(r)：透镜刀竖直扎到 Z−0.5，坑底形状 = z(r)"""
    from analysis.cam import sim as SM

    p = LENS
    b = _mk(p)
    parsed = {"moves": [{"t": "feed", "tool": 1, "a": [0.0, 0.0, 1.0], "b": [0.0, 0.0, -0.5], "line": 1, "f": 100.0}]}
    out = SM.simulate_mill(parsed, {"box": (-8, -8, 8, 8), "top": 0.0}, {1: _spec(p)}, h=0.05)
    H, xs, ys = out["H"], out["x"], out["y"]
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    r = np.hypot(X, Y)
    m = r < 4.5
    assert np.abs(H[m] - np.minimum(-0.5 + b.lower(r[m]), 0.0)).max() < 1e-9


# ---------------------------------------------------------------- FreeCAD
def _barrel_lib(tmp_path):
    import json
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "analysis/cam/tools_example.json"
    lib = json.loads(src.read_text(encoding="utf-8"))
    lib["tools"].append({"id": "EXB10", "number": 31, "name": "锥形桶 Ø10 R250", "kind": "barrel_endmill", "barrel_form": "tapered",
                         "diameter_mm": 10.0, "corner_radius_mm": 1.5, "segment_radius_mm": 250.0, "barrel_taper_deg": 10.0,
                         "flute_length_mm": 40.0, "flutes": 4, "stickout_mm": 70.0,
                         "source": {"kind": "example", "ref": "ADR-0259 测试用虚构刀具"}})
    p = tmp_path / "tools.json"
    p.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    return str(p)


@pytest.mark.freecad
def test_tapered_barrel_on_drafted_wall(tmp_path):
    """底座 70 × 40 × 15 上立一道拔模 9.5° 的侧壁（高 30）：锥形桶 Ø10 R250 五轴曲面精加工。等高线一层层走；刀轴与壁法向夹角
    上段 = 大圆弧中点 φ*、近壁底在 [φ₁, φ*] 里下移使刀尖不低于底座顶面；刀杆朝上；原因栏写理论残留高度；出程序不过切、不撞。
    别的工序选桶形刀报错"""
    import json

    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("c9barrel")
    try:
        poly = Part.makePolygon([App.Vector(*v) for v in ((0, 0, 15), (60, 0, 15), (60, 0, 45), (5, 0, 45), (0, 0, 15))])
        base = Part.makeBox(70, 40, 15, App.Vector(-10, 0, 0))
        m = doc.addObject("Part::Feature", "Part")
        m.Shape = base.fuse(Part.Face(poly).extrude(App.Vector(0, 40, 0))).removeSplitter()
        doc.recompute()
        n_wall = FA._unit([-30.0, 0.0, 5.0])
        face = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces)
                    if np.allclose([f.normalAt(0, 0).x, f.normalAt(0, 0).y, f.normalAt(0, 0).z], n_wall, atol=1e-9))
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        job.ToolLibrary = _barrel_lib(tmp_path)
        job.ToolLengths = json.dumps({"EXB10": 120, "BN6": 110})
        op = P.FiveOpCommand("surface5").run(m, [face])
        op.ToolId, op.ToolNumber = "EXB10", 31
        op.Vc, op.Feed = 150.0, 0.04
        op.AvoidCollision, op.StepOver, op.PoleMin = False, 0.3, 0.0
        CO.regenerate(op)
        b = BR.make("tapered", 10, 1.5, 250, 10, 40)
        fd = [x for x in json.loads(op.Moves) if x["t"] == "feed"]
        assert fd
        phis = np.array([math.acos(float(np.dot(np.asarray(x["axis"], float), n_wall))) for x in fd])
        assert np.all(phis <= b.auto_phi() + 1e-6) and np.all(phis >= b.segment.lo - 1e-6)
        assert np.isclose(phis, b.auto_phi(), atol=1e-6).mean() > 0.3          # 上段大圆弧中点接触
        assert phis.min() < b.auto_phi() - math.radians(1)                     # 近壁底接触点下移
        assert all(x["axis"][2] > 0.99 for x in fd)                           # 刀杆朝上（壁拔模 9.5°，刀轴比壁再离开 ≤ 6.4°）
        assert min(x["z"] for x in fd) >= -30.0 - 1e-6                         # 刀尖不低于底座顶面（工件 Z0 在零件顶面 45）
        assert len({round(x["z"], 3) for x in fd}) >= 5                         # 等高线一层一层
        h = BR.scallop(250.0, 3.0)
        assert f"理论残留高度 {h:.4f}" in op.Reason and "下移" in op.Reason
        CO.confirm(op)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert not any("过切" in c["text"] for c in p["checks"] if c["level"] == "error")
        op2 = CO.new_op(CO.setups(job)[0], "pocket", tool_id="EXB10", tool_n=31, vc=120, feed=0.04, ap=1.0, stepover=0.4)
        with pytest.raises(CO.CamObjError, match="不用桶形刀"):
            CO.regenerate(op2)
    finally:
        App.closeDocument(doc.Name)

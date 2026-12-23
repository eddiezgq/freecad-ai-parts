"""ADR-0218 S9：一面两销、拉紧、主轴水平的禁区、按工步类型的切削工况、辅助支承。合成零件用 OpenCascade 建、写成 STEP 再读。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

pytest.importorskip("OCP")

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "fixture_m1"))
import extract_part_occ as X

from assist import fixture_design as D
from engine.fixture import assemble as A
from engine.fixture import plan as P
from engine.fixture import realpart as R
from engine.fixture import realpins as RP
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding import cutting as CUT
from engine.workholding.clamping import Friction

PINS = [(100.0, 60.0), (200.0, 100.0)]
PULLS = [(40.0, 25.0), (220.0, 25.0), (40.0, 135.0), (220.0, 135.0)]


@pytest.fixture(scope="module")
def part(tmp_path_factory):
    """300 × 160 × 60 的方块：底面 z = 0 是主基准；底面上两个 Ø10 销孔（深 15）、四个 Ø8.5 螺纹底孔（深 20）"""
    shape = BRepPrimAPI_MakeBox(300.0, 160.0, 60.0).Shape()
    for (x, y), r, h in [*((p, 5.0, 15.0) for p in PINS), *((p, 4.25, 20.0) for p in PULLS)]:
        shape = BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1.0), gp_Dir(0, 0, 1)), r, h + 1.0).Shape()).Shape()
    p = tmp_path_factory.mktemp("pins") / "block.step"
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(p))
    d = X.extract(str(p), "合成零件")
    g = R.Geometry.from_dict(d, "合成零件")
    F = d["faces"]

    def sel(i):
        return {k: F[i][k] for k in ("surface", "center", "area_mm2", "normal", "point", "axis_point", "axis_dir", "radius_mm") if k in F[i]}
    bottom = next(i for i, f in enumerate(F) if f["surface"] == "plane" and f["normal"] == pytest.approx([0, 0, -1]))
    end = next(i for i, f in enumerate(F) if f["surface"] == "plane" and f["normal"] == pytest.approx([1, 0, 0]))
    top = next(i for i, f in enumerate(F) if f["surface"] == "plane" and f["normal"] == pytest.approx([0, 0, 1]))
    holes = {(round(f["axis_point"][0]), round(f["axis_point"][1])): i for i, f in enumerate(F) if f["surface"] == "cylinder"}
    feats = {"t:bottom": {"id": "bottom", "faces": [sel(bottom)]}, "t:end": {"id": "end", "faces": [sel(end)]},
             "t:top": {"id": "top", "faces": [sel(top)]},
             "t:pin": {"id": "pin", "faces": [sel(holes[(round(x), round(y))]) for x, y in PINS]},
             "t:m10": {"id": "m10", "faces": [sel(holes[(round(x), round(y))]) for x, y in PULLS]}}
    return g, feats


def setup(produces=("t:end",), clamp=("t:m10",), aux=()):
    s = {"id": "S1", "locating": [{"id": "L1", "method": "plane", "features": ["t:bottom"], "dof": 3},
                                  {"id": "L2", "method": "round_pin", "features": ["t:pin#1"], "dof": 2},
                                  {"id": "L3", "method": "diamond_pin", "features": ["t:pin#2"], "dof": 1}],
         "clamping": [{"method": "拉紧", "at": list(clamp)}],
         "steps": [{"id": "W1", "produces": [{"feature": f} for f in produces]}]}
    if aux:
        s["aux_supports"] = [{"method": "辅助支承", "points_mm": [list(q) for q in aux]}]
    return s


@pytest.fixture(scope="module")
def lib():
    plates, stock, comps, _ = D.load_stock(ROOT / "examples/fixtures/stock.json")
    return plates, stock, comps


JOB = R.Job(3.0, 5.0, None, {"t:end": 20.0, "t:top": 20.0}, 20.0, "horizontal", {"margin_mm": 15, "gap_mm": 2, "engage_mm": 8})
ST = P.Settings(friction=Friction(0.15, "测试"), required_safety=2.0)
MILL = R.Cut("mill", ("t:end",), 2000.0, "测试", d_mm=40.0, radial_ratio=0.5, axial_ratio=0.5, name="铣端面")


def go(part, lib, s=None, job=JOB, cond=None, st=ST):
    g, feats = part
    plates, stock, comps = lib
    cond = cond if cond is not None else R.Conditions(cuts=(MILL,), pull_force=(5000.0, "测试"))
    return R.run(g, s or setup(), feats, job, plates, stock, comps, settings=st, cond=cond)


def msgs(res, item):
    return [(f.status, f.message) for f in res.items[item].findings]


def test_one_face_two_pins_assembles(part, lib):
    res = go(part, lib)
    a = res.assembly
    assert a.status == "ok"
    st = msgs(res, "装得上")
    assert any(s == PASS and "一面两销：主基准 L1" in m for s, m in st)
    assert any(s == PASS and "一面两销定位板" in m and "不干涉" in m for s, m in st), st
    assert any(k.startswith(RP.PIN_PLATE) for k in a.bom)
    assert any(r["source"] == "要做（自研设计件）" for r in res.bom_lines)
    assert any("液压拉缸" in r["id"] and r["count"] == 4 for r in res.bom_lines)
    f1 = res.checks["F1"]
    assert f1.status != FAIL and any("六个自由度都约束住了" in f.message for f in f1.findings)
    # 支承点在拉紧孔正下方：转完、放上后与孔中心同一 xy
    rot, tx, ty, tz = a.pose
    got = sorted((round(q[0], 6), round(q[1], 6)) for n, q, _ in a.contacts if n.startswith("L1."))
    want = sorted((round(A._pose_point((x, y, 0), rot, (tx, ty, tz))[0], 6), round(A._pose_point((x, y, 0), rot, (tx, ty, tz))[1], 6))
                  for x, y in PULLS)
    assert got == want


def test_pull_force_goes_into_f3(part, lib):
    res = go(part, lib)
    f3 = res.checks["F3"]
    assert f3.status in (PASS, FAIL) and any(f.measured for f in f3.findings)
    pulls = {k: v for k, v in f3.clamp_forces.items() if k[0].startswith("拉紧")}
    assert len(pulls) == 4 and all(v == (5000.0, "测试") for v in pulls.values())
    res0 = go(part, lib, cond=R.Conditions(cuts=(MILL,)))
    assert any(s == UNKNOWN and "拉紧件的夹紧力没给" in m for s, m in msgs(res0, "夹得住"))


def test_pins_are_frictionless_in_f3(part, lib):
    """一对反向的销接触带摩擦能凭空夹出任意大的竖直摩擦力：销按无摩擦算。只有往上的力时只能靠拉紧力"""
    up = R.Cut("axial", ("t:top",), 1.0, "测试", direction=(0.0, 0.0, 1.0), name="往上")
    res = go(part, lib, cond=R.Conditions(cuts=(up,), pull_force=(5000.0, "测试")))
    f3 = res.checks["F3"]
    s = next(f.measured for f in f3.findings if f.measured is not None)
    assert f3.status == PASS
    # 手算：支承只能推、销不出摩擦，往上的力只靠 4 个拉紧力（支承就在拉紧点正下方）。力在两排支承之间，
    # 先翘起的一侧决定：F·(到另一排的距离) = 2 × 5000 × 两排间距，取 x、y 两个方向里小的
    ld = res.cases[0].loads[0].point
    sup = [q for n_, q, _ in res.assembly.contacts if n_.startswith("L1.")]
    want = []
    for k in (0, 1):
        a_, b_ = min(q[k] for q in sup), max(q[k] for q in sup)
        want += [10000.0 * (b_ - a_) / (b_ - ld[k]), 10000.0 * (b_ - a_) / (ld[k] - a_)]
    assert s == pytest.approx(min(want), rel=2e-3)      # 有限、等于手算：销若带摩擦会大到 10⁶


def test_horizontal_keepout_and_vertical_spindle(part, lib):
    res = go(part, lib)
    assert len(res.keepout) == 1
    k = res.keepout[0]
    assert k.hi[0] - k.lo[0] == pytest.approx(RP.KEEP_MM)        # 端面朝 +x：禁区往 +x 伸出
    vert = R.Job(**{**JOB.__dict__, "spindle": "vertical"})
    res2 = go(part, lib, job=vert)
    assert any("够不着" in n for n in res2.notes)


def test_pin_plate_settings_missing(part, lib):
    job = R.Job(**{**JOB.__dict__, "pin_plate": None})
    res = go(part, lib, job=job)
    assert any(s == UNKNOWN and "定位板的设计数" in m for s, m in msgs(res, "装得上"))


def test_aux_supports(part, lib):
    s = setup(aux=[(150.0, 80.0, 60.0), (150.0, 80.0, 90.0)])    # 顶面上一点；一点悬空
    job = R.Job(**{**JOB.__dict__, "aux_push": ((0, 0, -1), (0, 0, -1))})
    res = go(part, lib, s=s, job=job)
    st = msgs(res, "装得上")
    assert any(x == UNKNOWN and "不在零件表面上" in m and "90.0" in m for x, m in st)
    assert any("辅助支承 1 个照工序数据的位置算进 F3" in m for _, m in st)
    job2 = R.Job(**{**JOB.__dict__, "aux_push": ((0, 0, -1),)})
    res2 = go(part, lib, s=s, job=job2)
    assert any("对不上" in m for _, m in msgs(res2, "装得上"))


def test_bore_cases_couple_and_feed():
    """双刃镗：两刃主切削力成力偶（合力只剩进给力），力偶矩 = 2·Fc·r，绕孔轴线；单刃带径向力时合力 Fc·√(1 + 比²)。
    孔面是半圈（面心不在轴线上）：力的作用点照样在轴线周围半径 r 的圆上。两孔轴向符号相反时统一成同一朝向，进给力各取满"""
    from engine.workholding.linalg import cross

    half = {"surface": "cylinder", "center": [30.0, 0.0, 12.7], "area_mm2": 1.0, "axis_point": [0.0, 0.0, 0.0],
            "axis_dir": [1.0, 0.0, 0.0], "radius_mm": 20.0}                       # 半圈孔面：面心离轴线 12.7
    other = {**half, "center": [130.0, 0.0, 12.7], "axis_dir": [-1.0, 0.0, 0.0]}     # 同轴第二孔，轴向符号反
    geom = R.Geometry("孔", [{"index": 0, **half}, {"index": 1, **other}], [], ((0, 0, 0), (1, 1, 1)))
    a = A.Assembly("ok", pose=(0, 0.0, 0.0, 0.0))
    ident = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
    c2 = R.Cut("bore", ("x",), 1000.0, "测试", radial_ratio=0.4, axial_ratio=0.5, edges=2, name="镗")
    cases, notes = RP.cut_cases([c2], a, lambda r: [0, 1], geom, ident, lambda v: tuple(v), {})
    assert not notes and len(cases) == 4 * RP.BORE_ANGLES          # 进给正反 × 转向正反
    for cs in cases:
        for ld in cs.loads:
            if "刃" in ld.name:
                assert math.hypot(ld.point[1], ld.point[2]) == pytest.approx(20.0)   # 在轴线周围半径 r 上
        f = [sum(ld.force[k] for ld in cs.loads) for k in range(3)]
        assert f == pytest.approx([2 * 1000.0 * 0.5 * 2 * (1 if "进给正" in cs.name else -1), 0, 0], abs=1e-6)   # 两孔进给力各取满、同向
        mx = sum(cross(ld.point, ld.force)[0] for ld in cs.loads)
        assert abs(mx) == pytest.approx(2 * 2 * 1000.0 * 20.0)    # 两孔力偶同向相加，不抵消
    assert {"转向正" in cs.name for cs in cases} == {True, False}
    c1 = R.Cut("bore", ("x",), 1000.0, "测试", radial_ratio=0.4, axial_ratio=0.0, edges=1, name="单刃")
    cases, _ = RP.cut_cases([c1], a, lambda r: [0], geom, ident, lambda v: tuple(v), {})
    assert len(cases) == 2 * RP.BORE_ANGLES             # 没有进给力：只分转向
    for cs in cases:
        f = [sum(ld.force[k] for ld in cs.loads) for k in range(3)]
        assert math.hypot(*f) == pytest.approx(1000.0 * math.sqrt(1 + 0.4**2))


def test_edge_force_hand_calc():
    """Kienzle 手算：kc1.1 1020、mc 0.25、每刃进给 0.125、ap 2、κ 90° → 1020 × 2 × 0.125^0.75"""
    assert CUT.edge_force_n(1020, 0.25, 0.125, 2.0, 90) == pytest.approx(1020 * 2 * 0.125 ** 0.75, rel=1e-12)
    k = math.radians(45)
    assert CUT.edge_force_n(1020, 0.25, 0.2, 2.0, 45) == pytest.approx(1020 * (2 / math.sin(k)) * (0.2 * math.sin(k)) ** 0.75)


def test_rotation_pin_line_to_x():
    m = RP._rotation((0.0, 0.0, -1.0), (10.0, 80.0, 0.0))
    assert P._apply(m, (0.0, 0.0, -1.0)) == (0.0, 0.0, -1.0)
    assert abs(P._apply(m, (0.0, 1.0, 0.0))[0]) == pytest.approx(1.0)   # 两销连线接近 y，转完沿 x


def test_plate_merges_clashing_supports(part, lib):
    """定位板外沿放大到碰支承柱：支承并进板里做支承垫，原来的元件柱去掉"""
    job = R.Job(**{**JOB.__dict__, "pin_plate": {"margin_mm": 60, "gap_mm": 2, "engage_mm": 8}})
    res = go(part, lib, job=job)
    st = msgs(res, "装得上")
    assert any(s == PASS and "定位支承板" in m and "支承垫" in m and "不干涉" in m for s, m in st), st
    plate = next(k for k in res.assembly.bom if k.startswith(RP.PIN_PLATE))
    assert res.assembly.bom[plate] == 1
    assert len([c for c in res.assembly.columns if c.target.startswith("L1.")]) < 4


def test_supports_become_pads_when_library_cannot_reach(part):
    """公开库只有支承钉（装在底板孔上）：放不到螺孔正下方，挪着拼定位姿，支承全部做成定位支承板上的垫"""
    from tools.fixture_m1 import run_job as J
    plates, comps = J.real_library()
    comps = {k: c for k, c in comps.items() if not c["model"].startswith("02390")}      # 02390 偏心支承够得着（见下一条）：这里只看够不着的
    stock = {k: J.REAL_STOCK for k in comps}
    res = go(part, (plates, stock, comps))
    st = msgs(res, "装得上")
    assert any(s == "warn" and "放不到螺孔正下方" in m for s, m in st), st
    assert res.assembly.status == "ok"
    assert not [c for c in res.assembly.columns if c.target.startswith("L1.")]
    rot, tx, ty, tz = res.assembly.pose
    got = sorted((round(q[0], 6), round(q[1], 6)) for n, q, _ in res.assembly.contacts if n.startswith("L1."))
    want = sorted((round(A._pose_point((x, y, 0), rot, (tx, ty, tz))[0], 6), round(A._pose_point((x, y, 0), rot, (tx, ty, tz))[1], 6))
                  for x, y in PULLS)
    assert got == want                                  # 垫在螺孔正下方


def test_eccentric_supports_reach_right_under_the_pull_holes(part):
    """ADR-0260 S8：02390 偏心支承入库后，同一个零件的支承直接落在螺孔正下方，用目录件、不用再做支承垫"""
    from tools.fixture_m1 import run_job as J
    plates, comps = J.real_library()
    res = go(part, (plates, {k: J.REAL_STOCK for k in comps}, comps))
    assert res.assembly.status == "ok" and not any("放不到螺孔正下方" in m for _, m in msgs(res, "装得上"))
    rot, tx, ty, tz = res.assembly.pose
    got = sorted((round(q[0], 3), round(q[1], 3)) for n, q, _ in res.assembly.contacts if n.startswith("L1."))
    assert got == sorted(tuple(round(v, 3) for v in A._pose_point((x, y, 0), rot, (tx, ty, tz))[:2]) for x, y in PULLS)


def test_primary_not_lowest_is_unknown(tmp_path, lib):
    """主基准面下面还有零件（底面上的凸台）：支承、销高度要另算，判不了，不拼"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    shape = BRepPrimAPI_MakeBox(300.0, 160.0, 60.0).Shape()
    for (x, y) in PINS:
        shape = BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1.0), gp_Dir(0, 0, 1)), 5.0, 16.0).Shape()).Shape()
    shape = BRepAlgoAPI_Fuse(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(150, 140, -10.0), gp_Dir(0, 0, 1)), 8.0, 10.0).Shape()).Shape()
    p = tmp_path / "boss.step"
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(p))
    d = X.extract(str(p))
    g = R.Geometry.from_dict(d)
    F = d["faces"]
    sel = lambda i: {k: F[i][k] for k in ("surface", "center", "area_mm2", "normal", "point", "axis_point", "axis_dir", "radius_mm") if k in F[i]}
    bottom = max((i for i, f in enumerate(F) if f["surface"] == "plane" and f["normal"] == pytest.approx([0, 0, -1])),
                 key=lambda i: F[i]["area_mm2"])
    holes = [i for i, f in enumerate(F) if f["surface"] == "cylinder" and f["radius_mm"] == pytest.approx(5.0)]
    holes.sort(key=lambda i: F[i]["axis_point"][0])
    feats = {"t:bottom": {"id": "b", "faces": [sel(bottom)]}, "t:pin": {"id": "p", "faces": [sel(i) for i in holes]}}
    plates, stock, comps = lib
    res = R.run(g, setup(produces=(), clamp=()), feats, JOB, plates, stock, comps, settings=ST, cond=R.Conditions())
    assert res.assembly is None
    assert any(s == UNKNOWN and "不是零件最低的面" in m for s, m in msgs(res, "装得上"))


def test_hole_must_open_on_primary_plane(part):
    """与主基准面平行、但开在别处（顶面）的孔，不当销孔、拉紧孔"""
    _, feats = part
    fd = dict(feats["t:pin"]["faces"][0], area_mm2=2 * math.pi * 5.0 * 15.0)
    assert RP._hole_center(dict(fd, inner=True), (0, 0, 0), (0.0, 0.0, -1.0)) is not None
    moved = dict(fd, inner=True, center=[fd["center"][0], fd["center"][1], 52.5])
    assert RP._hole_center(moved, (0, 0, 0), (0.0, 0.0, -1.0)) is None

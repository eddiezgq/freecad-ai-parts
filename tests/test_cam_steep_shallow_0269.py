"""ADR-0269 陡缓分区对标补全：缓区等残高、陡区连续螺旋、陡区按墙加工、参数面板（对标清单 B5）"""

import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import BALL, R_FOOT, heightfield, volcano


@pytest.fixture(scope="module")
def vol():
    M = F.Mesh(heightfield(volcano, (-22, -22), (22, 22), 70))
    return M, F.Cutter.from_spec(BALL)


def _r(P):
    return np.hypot(P[:, 0], P[:, 1])


def test_continuous_spiral_on_cone(vol):
    """65° 锥面（偏置后刀位面仍是锥面，半径随 Z 线性）：相邻层环接成一条螺旋——Z 一路下降（三角面片处被精确刀位抬起不超过 0.02 mm）、从顶层降到底层；
    螺旋上每点不低于精确刀位（不过切），且离精确刀位不超过 0.05 mm（刀一直贴着面，不悬空）；整条刀路自查无过切"""
    M, c = vol
    a = F.steep_shallow(M, c, (-22, -22), (22, 22), tol=0.01, cusp=0.02, floor=0.0)
    b = F.steep_shallow(M, c, (-22, -22), (22, 22), tol=0.01, cusp=0.02, floor=0.0, continuous=True)
    assert len(b["steep"]) < len(a["steep"])
    sp = max(b["steep"], key=len)
    z = sp[:, 2]
    assert np.diff(z).max() <= 0.02                      # 一路下降；三角面片上精确刀位把它抬起的地方回升不超过 2 × 公差
    assert z[0] - z[-1] > 10
    lv = b["levels"]
    zs_full = sorted({float(p[0, 2]) for p in a["steep"] if np.allclose(p[0], p[-1])}, reverse=True)
    assert z[0] == pytest.approx(zs_full[0], abs=1e-6)
    assert z[-1] == pytest.approx(min(zs_full), abs=1e-6) and min(zs_full) >= min(lv) - 1e-9
    d = F.drop(M, c, sp[:, :2])["z"]
    gap = z - np.maximum(d, 0.0)
    assert gap.min() >= -1e-9 and gap.max() <= 0.05
    # 螺旋在锥面上：接触点都在陡坡上（10 − 重叠 ≤ r ≤ 落地处 + 重叠）
    cc = F.drop(M, c, sp[:, :2])["cc"]
    so = b["stepover"]
    assert _r(cc).min() > 10 - so - 0.5 and _r(cc).max() < R_FOOT + so + 0.5
    order = F.order_paths(b["steep"]) + b["shallow"]
    mv = F.path_moves(M, c, order, safe=20, f=1000, f_plunge=300, link_max=2 * so, lead_r=so, floor=0.0)
    assert F.moves_check(M, c, mv, 0.01, floor=0.0) == []


def test_shallow_scallop_ring_spacing(vol):
    """缓区等残高：缓区刀路都是闭环；平顶（r < 4，水平）和 20° 缓坡上的环是同心圆，相邻环半径差在
    行距 × cos20°（缓坡上水平投影）到行距之间（± 5 %）；接触点坡度 < 分界角或离陡区不超过重叠距离"""
    M, c = vol
    res = F.steep_shallow(M, c, (-22, -22), (22, 22), tol=0.01, cusp=0.02, floor=0.0, shallow_type="scallop")
    so = res["stepover"]
    sh = res["shallow"]
    assert sh and all(np.allclose(p[0], p[-1]) for p in sh)
    rings = []
    for p in sh:                                         # 接触点都在平顶和缓坡上（离陡坡超过一个行距）的环
        r = _r(p)
        if _r(F.drop(M, c, p[:, :2])["cc"]).max() < 10 - so and r.std() < 0.2 * so and r.mean() > 2 * so:   # 最里一圈缩成小环不算
            rings.append(float(r.mean()))
    rings.sort(reverse=True)
    assert len(rings) >= 4
    dr = -np.diff(rings)
    assert dr.min() >= so * math.cos(math.radians(20)) * 0.95 and dr.max() <= so * 1.05
    ds = F.drop(M, c, np.vstack(sh)[:, :2])
    rs = _r(ds["cc"])
    inner = np.abs(ds["cc"][:, :2]).max(1) < 22 - so - 0.5
    far = ((rs < 10 - so - 0.5) | (rs > R_FOOT + so + 0.5)) & inner
    assert far.sum() > 500 and np.all(F.slope_deg(ds["normal"])[far] < 45 + 1e-6)
    mv = F.path_moves(M, c, F.order_paths(res["steep"]) + F.order_paths(sh), safe=20, f=1000, f_plunge=300,
                      link_max=2 * so, lead_r=so, floor=0.0)
    assert F.moves_check(M, c, mv, 0.01, floor=0.0) == []


def twin(X, Y):
    return np.maximum(volcano(X + 20, Y), volcano(X - 20, Y))


def test_steep_order_region_one_wall_at_a_time():
    """两座火山并排：按墙加工时陡区刀路先把一座的墙从上到下铣完再换另一座（墙号不回头、墙内 Z 不升）；
    按层（缺省）时就是原来的最近邻顺序"""
    M = F.Mesh(heightfield(twin, (-40, -20), (40, 20), 100))
    c = F.Cutter.from_spec(BALL)
    res = F.steep_shallow(M, c, (-40, -20), (40, 20), tol=0.01, cusp=0.05, floor=0.0)
    grp, lv = res["steep_group"], res["steep_level"]
    assert len(set(grp) - {0}) == 2
    seq = F.steep_order(res["steep"], lv, grp, "region")
    gid = {id(p): g for p, g in zip(res["steep"], grp, strict=True)}
    lid = {id(p): k for p, k in zip(res["steep"], lv, strict=True)}
    gs = [gid[id(p)] for p in seq]
    changes = [i for i in range(1, len(gs)) if gs[i] != gs[i - 1]]
    assert len(changes) == 1
    for part in (seq[:changes[0]], seq[changes[0]:]):
        assert np.all(np.diff([lid[id(p)] for p in part]) >= 0)
        assert {round(float(np.sign(p[:, 0].mean()))) for p in part} in ({-1}, {1})
    lvl = F.steep_order(res["steep"], lv, grp, "level")
    ref = F.order_paths(res["steep"])
    assert len(lvl) == len(ref) and all(a is b or np.array_equal(a, b) for a, b in zip(lvl, ref, strict=True))


def test_bad_options():
    M = F.Mesh(heightfield(volcano, (-22, -22), (22, 22), 30))
    c = F.Cutter.from_spec(BALL)
    with pytest.raises(ValueError):
        F.steep_shallow(M, c, (-22, -22), (22, 22), shallow_type="radial")
    with pytest.raises(ValueError):
        F.steep_order([], [], [], "zigzag")


def test_order_steep_first_or_shallow_first():
    """先陡后缓（缺省）：先全部陡区刀路再缓区；不勾：先缓区再陡区"""
    from freecad_addon.fc import cam_finish3d as C

    st = [np.array([[0, 0, 5], [1, 0, 5]], float), np.array([[0, 0, 4], [1, 0, 4]], float)]
    sh = [np.array([[5, 5, 1], [6, 5, 1]], float)]
    res = {"steep": st, "shallow": sh, "steep_level": [0, 1], "steep_group": [1, 1]}
    a = C._ss_order(res, {})
    b = C._ss_order(res, {"steep_first": False, "steep_order": "region"})
    assert [p[0, 2] for p in a] == [5, 4, 1]
    assert [p[0, 2] for p in b] == [1, 5, 4]


def test_steep_shallow_spec_defaults_and_checks():
    """工序属性 → spec：旧文档（没有这些属性）取缺省 = 原来的做法；固定层深没填、选项写错报错"""
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    old = CO.steep_shallow_spec(SimpleNamespace(Label="陡缓分区"))
    assert old == {"threshold_deg": 45.0, "wall_clearance_mm": 0.0, "shallow_type": "parallel", "continuous": False,
                   "steep_first": True, "steep_order": "level"}
    op = SimpleNamespace(Label="陡缓分区", Threshold=60.0, OverlapDist=1.5, WallClear=0.5, StepDownMode="fixed", StepDownFix=0.3,
                         ShallowType="scallop", Continuous=True, SteepFirst=False, SteepOrder="region")
    sp = CO.steep_shallow_spec(op)
    assert sp["threshold_deg"] == 60 and sp["overlap_mm"] == 1.5 and sp["step_down_fixed_mm"] == 0.3
    assert sp["shallow_type"] == "scallop" and sp["continuous"] and not sp["steep_first"] and sp["steep_order"] == "region"
    for bad in ({"StepDownFix": 0.0}, {"ShallowType": "radial"}, {"SteepOrder": "z"}, {"Threshold": 95.0}):
        with pytest.raises(CO.CamObjError):
            CO.steep_shallow_spec(SimpleNamespace(**{**vars(op), **bad}))


@pytest.mark.freecad
def test_freecad_steep_shallow_options_end_to_end():
    """平板上一个 60° 锥台，球头 Ø6 陡缓分区：缺省参数与原来出的刀路一样；连续螺旋后层与层之间不再一步下刀；缓区等残高、先缓后陡、按墙都出得来
    （每道都过了逐点过切自查）；界面属性 → 重算"""
    import json

    import FreeCAD as App
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    h = 12.0
    r0 = 20.0
    r1 = r0 - h / math.tan(math.radians(60))
    shape = Part.makeBox(80, 80, 5).fuse(Part.makeCone(r0, r1, h, App.Vector(40, 40, 5))).removeSplitter()
    bn = TL.get(TL.load(), "BN6")
    base = {"type": "steep_shallow", "tool": bn, "number": 1, "rpm": 8000, "feed_mm_min": 2000, "plunge_mm_min": 600,
            "step_over_mm": 1.0, "tolerance_mm": 0.01}

    def run(**kw):
        prog, _ = cam_fc.program(shape, [{**base, **kw}])
        return prog["ops"][0]["moves"]

    def steps_down(mv):                                  # 往下跨一大步（> 0.3 mm）的动作数：层与层之间的下刀、跨陡坡的平行行
        P = np.array([[m["x"], m["y"], m["z"]] for m in mv if "x" in m])
        return int((np.diff(P[:, 2]) < -0.3).sum())

    m0 = run()
    m_def = run(threshold_deg=45.0, wall_clearance_mm=0.0, shallow_type="parallel", continuous=False, steep_first=True, steep_order="level")
    assert m0 == m_def
    m_c = run(continuous=True)
    assert steps_down(m_c) <= steps_down(m0) - 10       # 陡区十几层：层与层之间不再一步下刀
    for kw in ({"shallow_type": "scallop"}, {"steep_first": False}, {"steep_order": "region"}):
        assert any(m["t"] == "feed" for m in run(**kw))

    doc = App.newDocument("ss0269")
    try:
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, part, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "steep_shallow")
        op.Continuous, op.ShallowType = True, "scallop"
        CO.regenerate(op)
        assert any(x["t"] == "feed" for x in json.loads(op.Moves))
        c2 = CO.copy_op(op)
        assert c2.Continuous and c2.ShallowType == "scallop"
    finally:
        App.closeDocument(doc.Name)

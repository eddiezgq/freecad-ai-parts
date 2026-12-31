"""刀路显示第二期（ADR-0343，对标清单 H4）：快移画虚线节、切入切出单独分色、斜线 / 螺旋下刀算下刀；标记不改程序。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import links2d as L
from analysis.cam import machines
from analysis.cam import path_display as PD
from analysis.cam import paths as P
from tests.test_cam_links2d_0274 import _square_pocket, _strip
from tests.verification import record, record_verdict

VMC = machines.get("EX-VMC")


def test_dashes_standard():
    """23 mm 快移：round(23/5) = 5 节，每节 2.76、间隔 1.84；0.5 mm 一节实线"""
    a, b = (0.0, 0.0, 5.0), (23.0, 0.0, 5.0)
    d = PD.dashes(a, b)
    assert len(d) == 5
    lens = [math.dist(p, q) for p, q in d]
    assert all(v == pytest.approx(23 / 5 * 0.6) for v in lens)
    assert d[0][0] == a and d[1][0][0] - d[0][1][0] == pytest.approx(23 / 5 * 0.4)
    assert math.dist(d[-1][1], b) == pytest.approx(23 / 5 * 0.4)
    record(("快移虚线：23 mm 快移每节长（5 节、实 60 %）", "rapid dash: dash length on a 23 mm rapid (5 dashes, 60 % on)"),
           lens[0], 2.76, tol=1e-9, rel=False, unit="mm", formula="L/round(L/5)·0.6")
    assert PD.dashes((0, 0, 0), (0.5, 0, 0)) == [((0, 0, 0), (0.5, 0, 0))]
    assert len(PD.dashes((0, 0, 0), (0, 0, 7.0))) == 1                       # round(1.4) = 1：一节
    # 节数封顶：快移总长 200000 → 周期 10，总节数 ≤ 20000
    segs = [{"kind": "rapid", "a": (0.0, 0.0, 5.0), "b": (1000.0, 0.0, 5.0)}] * 200
    per = PD.dash_period(segs)
    assert per == pytest.approx(10.0)
    assert sum(len(PD.dashes(s["a"], s["b"], per)) for s in segs) <= PD.DASH_CAP
    assert PD.dash_period([{"kind": "rapid", "a": (0, 0, 0), "b": (30, 0, 0)}]) == PD.DASH_MM


def test_marks_classify():
    """带 lead 的进给 = 切入切出；带 entry 的缓坡 = 下刀；同样坡度不带标记仍是切削"""
    mv = [{"t": "rapid", "x": 0, "y": 0, "z": 0},
          {"t": "feed", "x": 10, "y": 0, "z": -1, "f": 100, "entry": True},
          {"t": "feed", "x": 20, "y": 0, "z": -2, "f": 100},
          {"t": "feed", "x": 20, "y": 5, "z": -2, "f": 100, "lead": True}]
    assert [s["kind"] for s in PD.segments(mv)] == ["plunge", "cut", "lead"]
    assert PD.colors(["lead"]) == [PD.TYPE_COLORS["lead"]] and PD.TYPE_COLORS["lead"] not in (
        PD.TYPE_COLORS["cut"], PD.TYPE_COLORS["hole"], PD.TYPE_COLORS["rapid"])
    assert PD.colors(["lead", "cut"], "tool", 2) == [PD.TOOL_COLORS[1]] * 2


def _loop_moves():
    loop = [(50, -5), (105, -5), (105, 65), (-5, 65), (-5, -5), (50, -5)]
    mv = [{"t": "rapid", "x": 50, "y": -5, "z": 5.0}, {"t": "rapid", "x": 50, "y": -5, "z": 2.0}]
    for z in (-5.0, -10.0):
        mv.append({"t": "feed", "x": 50, "y": -5, "z": z, "f": 200.0})
        mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": 600.0} for x, y in loop[1:]]
    return mv


def _strip_marks(mv):
    return [{k: v for k, v in m.items() if k not in ("lead", "entry")} for m in mv]


def test_lead_arcs_marked_and_program_unchanged():
    """外轮廓两层：每层切入、切出圆弧各 18 段带 lead，轮廓不带；FANUC 程序带不带标记逐字相同"""
    out = P.lead_arcs(_loop_moves(), 5.0)
    kinds = [s["kind"] for s in PD.segments(out)]
    assert kinds.count("lead") == 2 * 2 * 18
    assert sum(1 for m in out if m.get("lead")) == 2 * 2 * 18
    assert all(not m.get("lead") for m in out if m["t"] == "feed" and m["f"] == 600.0 and m["x"] in (105, -5))
    wear = P.lead_arcs(_loop_moves(), 5.0, comp="wear")
    assert sum(1 for m in wear if m.get("lead")) == 2 * (2 * 18 + 2)      # 磨损模式进出的直线也算
    for mv in (out, wear):
        prog = {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "d": 10.0}, "spindle": {"rpm": 3000}, "safe": 5.0, "moves": mv}]}
        bare = {**prog, "ops": [{**prog["ops"][0], "moves": _strip_marks(mv)}]}
        assert cam.post.post(prog, VMC) == cam.post.post(bare, VMC)
    record_verdict(("刀路显示标记（切入切出 / 下刀）不改程序：带不带标记 FANUC 程序逐字相同", "display marks do not change the NC program"),
                   True, True)


def test_chain_and_relink_marks():
    """按链铣轮廓：圆弧带 lead、斜下段带 entry；relink 螺旋 / 斜线下刀的点带 entry"""
    sq = [(0, 0), (40, 0), (40, 30), (0, 30)]
    mv = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0, "lead_r": 5.0, "ramp_deg": 3.0}], 0.0, 3.0, 600, 200)
    k = [s["kind"] for s in PD.segments(mv)]
    assert k.count("lead") == 2 * 18 and "plunge" in k
    ramp = [m for m in mv if m.get("entry")]
    assert ramp and all(m["z"] < 0 for m in ramp)
    op = P.chain_contour([{"pts": [(0, 0), (30, 0)], "closed": False, "z": -4.0, "lead_r": 3.0}], 0.0, 2.0, 500, 100)
    assert [s["kind"] for s in PD.segments(op)].count("lead") == 2 * 2 * 18          # 两层，每层切入切出
    hx, info = L.relink(_square_pocket(), d=10, entry="helix", feed_height=True)
    assert info["helix"] == 1
    hk = [s["kind"] for s in PD.segments(hx)]
    assert hk.count("plunge") >= L.HELIX_SEG and all(m.get("entry") for m in hx if m["t"] == "feed" and -3 < m["z"] < 0)
    rp, info = L.relink(_strip(), d=10, entry="ramp", feed_height=True)
    assert info["ramp"] == 2
    seg = [m for m in rp if m["t"] == "feed" and -6 < m["z"] < -3 - 1e-9]
    assert seg and all(m.get("entry") for m in seg)


@pytest.mark.freecad
def test_wireframe_dashes_and_lead_color():
    """孔板起草：工序线框边数 = 分类节数 + 起点；快移不进线框形状，每段快移一条线另画（ADR-0374 屏幕空间虚线，原来切成几何虚线节）；
    再加一道外轮廓工序，线框有切入切出色的边"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_fc_cam_holes import hole_plate

    doc = App.newDocument("campathdash")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = hole_plate()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        doc.recompute()
        s = CO.setups(job)[0]
        checked = 0
        for op in CO.ops(s):
            geo, st = CO.path_geometry(op)
            cols = CO.path_colors(op)
            assert len(op.Shape.Edges) == len(geo) + (1 if st is not None else 0) == len(cols)
            assert all(k != "rapid" for k, _a, _b in geo) and PD.TYPE_COLORS["rapid"] not in cols
            segs = [x for x in PD.segments(json.loads(op.Moves)) if x["kind"] == "rapid"]
            rap = CO.rapid_geometry(op)
            assert len(rap) == len(segs)                                    # 每段快移一条线，不切节
            for (a, b), sg in zip(rap, segs, strict=True):
                assert abs((b - a).Length - math.dist(sg["a"], sg["b"])) < 1e-6
            checked += bool(segs)
        assert checked
        prof = CO.add_op(s, "profile")
        doc.recompute()
        assert any(x.get("lead") for x in json.loads(prof.Moves))          # 外轮廓缺省带圆弧切入切出
        geo, _st = CO.path_geometry(prof)
        assert PD.TYPE_COLORS["lead"] in CO.path_colors(prof) and any(k == "lead" for k, _a, _b in geo)
    finally:
        App.closeDocument(doc.Name)

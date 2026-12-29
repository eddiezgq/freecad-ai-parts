"""刀路显示第三期（ADR-0354，对标清单 H4）：车削不按方向判（纵车往 −Z 不是下刀）、进退刀打标记；
三维精加工的进退刀圆弧打 lead、下刀打 entry；标记不改程序。"""

from __future__ import annotations

import json

import numpy as np
import pytest

from analysis import cam
from analysis.cam import finish3d as F
from analysis.cam import machines
from analysis.cam import path_display as PD
from analysis.cam import paths as P
from tests.test_cam_finish3d import heightfield
from tests.verification import record, record_verdict

PROF = [(0, 20), (-30, 20), (-30, 30), (-50, 30)]
LATHE = machines.get("EX-LATHE")
BALL = {"kind": "ballend", "d": 6}


def _kinds(mv, turn=True):
    return [s["kind"] for s in PD.segments(mv, turn=turn)]


def _strip(mv):
    return [{k: v for k, v in m.items() if k not in ("lead", "entry", "exit")} for m in mv]


def test_turn_mode_classify():
    """车削：纵车往 −Z 的进给是切削，不是下刀（修之前分层粗车 10 段算成“下刀”）；exit 标记 = 退刀"""
    mv = P.turn_rough(PROF, 40, 1.5, 0.2)
    k = _kinds(mv)
    assert "plunge" not in k and k.count("cut") >= 5
    assert k.count("retract") == sum(1 for m in mv if m.get("exit"))
    assert "plunge" in _kinds(mv, turn=False)                    # 铣削的 45° 规则照旧（不带 turn）
    fin = _kinds(P.turn_finish(PROF, 40, 0.1))
    assert fin == ["lead", "cut", "cut", "cut", "retract", "rapid"]
    record(("车削刀路显示：分层粗车（φ40 → φ20/φ30）算成下刀的进给段数", "turning display: rough-turn feeds shown as plunge"),
           float(k.count("plunge")), 0.0, tol=0.0, rel=False, unit="段", formula="turn=True：没标记的进给 = 切削")


def test_turn_generators_marked():
    """各车削生成器：退刀斜线 / 沿 X 退出带 exit，从外面进给到轮廓的带 entry 或 lead；任何一段都不算下刀"""
    tgt2 = [(0, 30), (-10, 30), (-10, 22), (-20, 22), (-20, 30), (-40, 30)]       # 二型（有凹槽）
    cases = {
        "rough": P.turn_rough(PROF, 40, 1.5, 0.2),
        "rough2": P.turn_rough(tgt2, 36, 1.5, 0.2),
        "prime": P.turn_prime(PROF, 40, 1.5, 0.3, 30.0),
        "pattern": P.turn_pattern(PROF, [(1, 24), (-31, 24), (-31, 34), (-51, 34)], 1.5, 0.2),
        "g71": P.g71_expand([(20, 2), (20, -30), (30, -30), (30, -50)], 40, 2, 1.5, 0.5, 0.4, 0.1, 0.2),
        "cycle95": P.cycle95_rough([(0, 20), (-30, 20), (-30, 30), (-50, 30)], 0.4, 0.2, 40, 2, 1.5, 0.5, 0.2),
        "bore": P.turn_bore([(0, 30), (-20, 30), (-20, 24), (-40, 24)], 20, 1.0, 0.15),
    }
    for name, mv in cases.items():
        k = _kinds(mv)
        assert k.count("plunge") <= sum(1 for m in mv if m.get("entry")), name      # 只有标了 entry 的才算下刀
        assert "retract" in k and "cut" in k, name
    assert any(m.get("entry") for m in cases["prime"])               # 反向纵车：从轴肩上方径向切入
    assert any(m.get("lead") for m in P.cycle95_finish([(0, 20), (-30, 20), (-30, 30)], 0.4, 0.0, 40, 2, 0.15))


def test_turn_marks_program_unchanged():
    """标记只给显示用：车削程序带不带 lead / entry / exit 逐字相同"""
    mv = P.turn_rough(PROF, 40, 1.5, 0.2) + P.turn_finish(PROF, 40, 0.1)
    prog = {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "name": "外圆车刀"}, "spindle": {"css": 180, "max_rpm": 3000},
                                               "moves": mv, "title": "车"}]}
    bare = {**prog, "ops": [{**prog["ops"][0], "moves": _strip(mv)}]}
    assert cam.post.post(prog, LATHE) == cam.post.post(bare, LATHE)
    record_verdict(("车削刀路显示标记（进刀 / 退刀）不改程序：带不带标记程序逐字相同", "turning display marks do not change the NC program"),
                   True, True)


def test_finish3d_leads_marked():
    """三维精加工：进退刀四分之一圆弧带 lead，下刀那一段带 entry；按类型分出“切入切出”，刀路本身仍是切削"""
    tri = heightfield(lambda X, Y: 0 * X, (-30, -30), (30, 30), 4)
    M = F.Mesh(tri)
    c = F.Cutter.from_spec(BALL)
    a = np.array([[0, 0, 0.0], [10, 0, 0.0]])
    far = np.array([[0, 20, 0.0], [10, 20, 0.0]])
    mv = F.path_moves(M, c, [a, far], safe=10, f=1000, f_plunge=300, link_max=1.0, lead_r=2.0, floor=-1)
    k = [s["kind"] for s in PD.segments(mv)]
    assert k.count("lead") == sum(1 for m in mv if m.get("lead")) > 0
    assert sum(1 for m in mv if m.get("entry")) == 2 and k.count("cut") == 2
    assert all(not m.get("lead") for m in mv if m["t"] == "feed" and abs(m["z"]) < 1e-9 and m["x"] in (10.0,))
    assert F.moves_check(M, c, mv, 0.01, floor=-1) == []


@pytest.mark.freecad
def test_turn_job_wireframe_no_plunge():
    """车削作业起草：粗车、精车线框里没有“下刀”色的边（修之前纵车全是红的），有切削色、退刀色"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("campath0354")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = Part.makeCylinder(15, 40).fuse(Part.makeCylinder(20, 60, App.Vector(0, 0, 40)))
        doc.recompute()
        job = CO.new_job(doc, m, "turn")
        CO.draft(job)
        doc.recompute()
        seen = set()
        for op in (o for s in CO.setups(job) for o in CO.ops(s) if o.OpKind in ("rough", "finish")):
            geo, st = CO.path_geometry(op)
            kinds = [k for k, _a, _b in geo]
            assert "plunge" not in kinds and "cut" in kinds, op.OpKind
            assert len(op.Shape.Edges) == len(geo) + (1 if st is not None else 0) == len(CO.path_colors(op))
            assert PD.TYPE_COLORS["plunge"] not in CO.path_colors(op)
            assert any(x.get("exit") for x in json.loads(op.Moves))
            seen.add(op.OpKind)
        assert seen == {"rough", "finish"}
    finally:
        App.closeDocument(doc.Name)

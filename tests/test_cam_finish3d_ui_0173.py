"""三维精加工按界面实际用法补齐（ADR-0173）：按零件内凹圆角选刀、残料精加工逐级、刀心不出毛坯侧面、最低不到钳口、开粗补细分层、起草不出来说原因。"""

from __future__ import annotations

import json

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import box

BALL = {"kind": "ballend", "d": 6}


def _balls(*ds):
    return [{"id": f"B{d:g}", "kind": "ball_endmill", "diameter_mm": float(d)} for d in ds]


def test_finish3d_tools_follow_part_radii():
    """型腔竖角 R10、最小圆角 R2：精加工 Ø20（不超过竖角），残料 Ø20 → Ø10 → Ø5 → Ø4（逐级减半，到不大于 R2），清根取刀半径刚大于 R2 的 Ø5"""
    from freecad_addon.fc.cam_doc import finish3d_tools

    ch = finish3d_tools(_balls(1, 2, 4, 5, 6, 8, 10, 12, 16, 18, 20), {"vertical": [10.0], "all": [2.0, 8.0, 10.0]})
    assert ch["finish"]["diameter_mm"] == 20.0
    assert [t["diameter_mm"] for t in ch["rest"]] == [10.0, 5.0, 4.0]
    assert ch["pencil"]["diameter_mm"] == 5.0
    # 竖角只有 R4：精加工不能用 Ø20（进不了角），取 Ø8
    ch = finish3d_tools(_balls(4, 6, 8, 12, 20), {"vertical": [4.0], "all": [4.0]})
    assert ch["finish"]["diameter_mm"] == 8.0 and ch["rest"] == []
    # 读不出圆角：精加工取最大，不起草残料、清根
    ch = finish3d_tools(_balls(6, 12), {"vertical": [], "all": []})
    assert ch["finish"]["diameter_mm"] == 12.0 and ch["rest"] == [] and ch["pencil"] is None


def _block():
    """40 × 30 的方块，顶面 Z0、侧面竖直（侧面就是毛坯面）"""
    return F.Mesh(np.array(box(0, 40, 0, 30, -10, 0), float))


def test_side_region_keeps_cutter_inside_stock_walls():
    """方块侧面是毛坯面：不限制时陡缓分区沿侧面往下走等高（刀心在外形框外）；四边都限制后刀心不出外形框、不往下走"""
    M = _block()
    c = F.Cutter.from_spec(BALL)
    lo, hi = (0.0, 0.0), (40.0, 30.0)
    free = F.steep_shallow(M, c, lo, hi, tol=0.02, cusp=0.02, floor=-10.0)
    assert free["steep"] and min(float(P[:, 2].min()) for P in free["steep"]) < -1          # 绕过棱往侧面下去
    res = F.steep_shallow(M, c, lo, hi, tol=0.02, cusp=0.02, floor=-10.0, contain=F.side_region(lo, hi, (True,) * 4))
    pts = np.vstack(res["steep"] + res["shallow"])
    assert pts[:, 0].min() >= -1e-6 and pts[:, 0].max() <= 40 + 1e-6 and pts[:, 1].min() >= -1e-6 and pts[:, 1].max() <= 30 + 1e-6
    assert pts[:, 2].min() > -1e-6                    # 都在顶面上
    assert F.pencil(M, c, lo, hi, tol=0.02, floor=-10.0, region=F.side_region(lo, hi, (True,) * 4)) == []


# ---------------------------------------------------------------- 真 FreeCAD
def _cavity():
    import FreeCAD
    import Part

    V = FreeCAD.Vector
    blk = Part.makeBox(100, 80, 30)
    pk = Part.makeBox(64, 48, 20, V(18, 16, 16))
    pk = pk.makeFillet(10, [e for e in pk.Edges if abs(e.Vertexes[0].Z - e.Vertexes[1].Z) > 1])
    pk = pk.makeFillet(2, [e for e in pk.Edges if all(abs(v.Z - 16) < 1e-6 for v in e.Vertexes)])
    s = blk.cut(pk)
    bump = Part.makeSphere(12, V(40, 42, 8)).common(Part.makeBox(100, 80, 30))
    return s.fuse(bump).cut(Part.makeSphere(8, V(64, 34, 20))).removeSplitter()


@pytest.mark.freecad
def test_concave_radii_and_stock_sides_on_cavity():
    from freecad_addon.fc import cam_doc, cam_finish3d

    sh = _cavity()
    r = cam_doc.concave_radii(sh)
    assert sorted({round(x, 6) for x in r["vertical"]}) == [10.0]
    assert min(r["all"]) == pytest.approx(2.0) and 8.0 in {round(x, 6) for x in r["all"]}    # 底角 R2、凹坑球 R8；凸包球不算
    assert cam_finish3d.stock_sides(sh) == (True,) * 4


@pytest.mark.freecad
def test_ui_flow_drafts_by_geometry_and_keeps_off_vise():
    """按界面同一套函数：株洲钻石刀具库、平口钳夹持 10 mm。精加工 Ø20、残料逐级、清根 Ø5；开粗带细分层（≤ 0.5 mm）；精加工最低到钳口顶面 + 1 mm"""
    from pathlib import Path

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("ui0173")
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        job.Fixture = "10"
        s = CO.setups(job)[0]
        CO.add_op(s, "rough3d")
        CO.add_op(s, "steep_shallow")
        r1 = CO.add_op(s, "rest_finish")
        r2 = CO.add_op(s, "rest_finish")
        pen = CO.add_op(s, "pencil")
        got = [o.ToolId for o in CO.ops(s)]
        assert got[1] == "GM-4B-R10.0" and r1.ToolId == "GM-4B-R5.0" and r2.ToolId == "GM-4B-R2.5" and pen.ToolId == "GM-2B-R2.5", got
        rough, fin = CO.ops(s)[0], CO.ops(s)[1]
        assert CO._mill_spec(job, rough)["fine_step_mm"] == pytest.approx(min(CO.FINE_STEP_MM, 0.25 * rough.Ap))
        sp = CO._mill_spec(job, fin)
        assert sp["floor_z"] == pytest.approx(-30.0 + 10.0 + 1.0)      # 零件高 30、夹 10、间隙 1
        mv = json.loads(fin.Moves)
        assert min(mm["z"] for mm in mv if mm["t"] == "feed") >= -19.0 - 1e-6
        P = np.array([[mm["x"], mm["y"], mm["z"]] for mm in mv if mm["t"] == "feed"])
        out = (P[:, 0] < -1e-6) | (P[:, 0] > 100 + 1e-6) | (P[:, 1] < -1e-6) | (P[:, 1] > 80 + 1e-6)
        # 出外形框的只有切入切出的小圆弧（半径 = 行距），都在顶面以上；不沿侧面往下
        so = json.loads(fin.Moves)[0]["text"].split("行距")[-1]
        assert np.abs(P[out, :2] - np.clip(P[out, :2], 0, [100, 80])).max(initial=0) <= float(so) + 1e-6
        assert P[out, 2].min(initial=0) > -1.0
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_add_op_error_says_why():
    """示例刀具库只有一把 Ø6 球头刀：加三维残料精加工，报“没有比 Ø6 小的球头刀”，不报“没找到型腔”"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("ui0173b")
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        with pytest.raises(CO.CamObjError, match="没有比 Ø6 小的球头刀"):
            CO.add_op(CO.setups(job)[0], "rest_finish")
    finally:
        App.closeDocument(doc.Name)

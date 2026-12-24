"""ADR-0304：型腔精修多刀、光刀、精修进给、侧壁精修层深（对标清单 A2）"""
import math

import numpy as np
import pytest

from freecad_addon.fc import cam_fc


def test_finish_of_new_keys_and_defaults():
    """新键缺省不写（结果与 ADR-0283 一样）；刀数 < 1 报错"""
    base = {"wall_mm": 0.6, "floor_mm": 0.3}
    assert cam_fc.finish_of({"finish": base}) == base
    assert cam_fc.finish_of({"finish": {**base, "passes": 1, "spring": False, "feed_mm_min": 0}}) == base
    assert cam_fc.finish_of({"finish": {**base, "passes": 3, "spring": True, "feed_mm_min": 600}}) == \
        {**base, "passes": 3, "spring": True, "feed_mm_min": 600.0}
    with pytest.raises(cam_fc.CamFcError, match="刀数"):
        cam_fc.finish_of({"finish": {**base, "passes": 0}})


def test_wall_pass_offsets():
    """精修量 0.6 分 3 刀、最终余量 0.2：每刀留 0.6、0.4、0.2；光刀重复最后一刀；缺省一刀留到最终余量"""
    assert cam_fc.wall_pass_offsets({"wall_mm": 0.6, "passes": 3}, 0.2) == pytest.approx([0.6, 0.4, 0.2])
    assert cam_fc.wall_pass_offsets({"wall_mm": 0.6, "passes": 3, "spring": True}, 0.0) == pytest.approx([0.4, 0.2, 0.0, 0.0])
    assert cam_fc.wall_pass_offsets({"wall_mm": 0.5}, 0.1) == pytest.approx([0.1])


def test_finish_feed_only_horizontal():
    """只换有 XY 位移的进给；只沿 Z 的下刀、快移不动"""
    mv = [{"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": -1, "f": 500},
          {"t": "feed", "x": 10, "y": 0, "z": -1, "f": 1500}, {"t": "feed", "x": 10, "y": 5, "z": -1.5, "f": 1500}]
    out = cam_fc.finish_feed(mv, 600.0)
    assert [m.get("f") for m in out] == [None, 500, 600.0, 600.0]
    assert mv[2]["f"] == 1500                     # 不改原来的


def _shape():
    import FreeCAD
    import Part

    return (Part.makeBox(100, 80, 30).cut(Part.makeBox(60, 40, 15, FreeCAD.Vector(20, 20, 15)))
            .fuse(Part.makeBox(10, 10, 15, FreeCAD.Vector(45, 35, 15))).removeSplitter())


def _base():
    from analysis.cam import tools as TL

    return {"type": "pocket", "tool": TL.get(TL.load(), "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500,
            "plunge_mm_min": 500, "step_down_mm": 3.0, "step_over_pct": 40}


def _left_wall_x(mv, z=-15.0):
    """左壁（X = 20）旁、最深一层的进给刀位 X（刀心离壁 = X − 20）"""
    return sorted({round(m["x"], 3) for m in mv if m["t"] == "feed" and m["x"] < 26.5 and 20 < m["y"] < 60 and abs(m["z"] - z) < 1e-3})


@pytest.mark.freecad
def test_passes_spring_feed():
    """方腔 + 凸台，φ10：侧壁精修 0.6 分 3 刀 → 刀心离左壁 5.4、5.2、5.0；结果与一刀精修相同；光刀最后一圈走两遍；精修进给 600"""
    from tests.test_cam_pocket_finish_0283 import _sim
    from tests.verification import record

    shape, base = _shape(), _base()
    fin = {"wall_mm": 0.6, "floor_mm": 0.3}

    def run(f):
        p, _ = cam_fc.program(shape, [{**base, "finish": f}])
        return p["ops"][0]["moves"]

    one, three, spring, slow = run(fin), run({**fin, "passes": 3}), run({**fin, "passes": 3, "spring": True}), run({**fin, "feed_mm_min": 600})
    xs1, xs3 = _left_wall_x(one), _left_wall_x(three)
    print(xs1, xs3)
    for x in (25.4, 25.2, 25.0):
        assert any(abs(v - x) < 0.01 for v in xs3), (x, xs3)
    assert not any(abs(v - 25.4) < 0.01 or abs(v - 25.2) < 0.01 for v in xs1), xs1
    last = max((v for v in xs3 if abs(v - 25.4) < 0.01), default=None)
    record(("型腔侧壁精修 0.6 分 3 刀：第二刀刀心离壁（φ10）", "Pocket wall finishing 0.6 in 3 passes: tool centre to wall on pass 2 (φ10)"),
           last - 20.0, 5.4, tol=0.01, rel=False, unit="mm", formula="R + 0.6 × (3 − 1)/3")

    # 仿真：多刀、光刀与一刀精修铣出来一样（底面 −15、贴壁铣到、无过切）
    H1, _, _ = _sim(one)
    for mv in (three, spring):
        H, _, _ = _sim(mv)
        assert float(np.abs(H - H1).max()) < 0.01
    # 光刀：最后一刀（刀心离壁 5.0）的刀位出现两遍
    n3 = sum(1 for m in three if m["t"] == "feed" and abs(m["x"] - 25.0) < 0.01 and abs(m["z"] + 15) < 1e-3)
    ns = sum(1 for m in spring if m["t"] == "feed" and abs(m["x"] - 25.0) < 0.01 and abs(m["z"] + 15) < 1e-3)
    assert ns >= 2 * n3 > 0, (n3, ns)

    # 精修进给：开粗段（最深 −14.7）的水平进给仍 1500，底面、侧壁精修（−15）的水平进给 600，下刀仍 500
    prev = None
    rough_f, fin_f, plunge_f = set(), set(), set()
    for m in slow:
        if m["t"] == "feed" and prev is not None:
            horiz = math.hypot(m["x"] - prev[0], m["y"] - prev[1]) > 1e-9
            if not horiz:
                plunge_f.add(m["f"])
            elif m["z"] > -14.75 and prev[2] > -14.75:
                rough_f.add(m["f"])
            elif m["z"] < -14.95:
                fin_f.add(m["f"])
        if "x" in m:
            prev = (m["x"], m["y"], m["z"])
    print(rough_f, fin_f, plunge_f)
    assert fin_f == {600.0}
    assert 1500.0 in rough_f
    assert 500.0 in plunge_f


@pytest.mark.freecad
def test_fc_op_finish_props_and_panel():
    """FreeCAD：型腔工序的刀数 / 光刀 / 精修进给 / 侧壁层深写进刀路规格；刀数 0、负进给报错；不开分开精修时不写；面板能改"""
    import os
    from pathlib import Path

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    doc = App.newDocument("pocket0304")
    doc.UndoMode = 1
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        s = CO.setups(job)[0]
        op = CO.add_op(s, "pocket")
        assert op.FinishPasses == 1 and op.FinishSpring is False
        op.FinishPasses, op.FinishSpring, op.FinishFeed, op.FinishWallStepDown = 3, True, 600.0, 5.0
        assert "finish" not in CO._mill_spec(job, op)             # 精修量是 0：不分开精修，新属性不起作用
        op.FinishWall, op.FinishFloor = 0.5, 0.3
        assert CO._mill_spec(job, op)["finish"] == {"wall_mm": 0.5, "floor_mm": 0.3, "passes": 3, "spring": True,
                                                    "feed_mm_min": 600.0, "wall_step_down_mm": 5.0}
        CO.confirm(op)
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        op.FinishPasses = 0
        with pytest.raises(CO.CamObjError, match="刀数"):
            CO._mill_spec(job, op)
        op.FinishPasses = 3
        op.FinishFeed = -1.0
        with pytest.raises(CO.CamObjError, match="精修进给"):
            CO._mill_spec(job, op)
        op.FinishFeed = 600.0
        if os.environ.get("DISPLAY"):
            import FreeCADGui

            FreeCADGui.showMainWindow()
            from freecad_addon.gui import cam_tree_panels as PN

            pn = PN.edit(op)
            assert pn.lk_fn.value() == 3 and pn.lk_fsp.isChecked() and pn.lk_ffd.value() == pytest.approx(600.0)
            pn.lk_fn.setValue(2)
            pn.lk_fsp.setChecked(False)
            pn.lk_fsd.setValue(4.0)
            assert pn.apply() is True, pn.status.text()
            assert op.FinishPasses == 2 and op.FinishSpring is False and op.FinishWallStepDown == pytest.approx(4.0)
            PN._close()
    finally:
        App.closeDocument(doc.Name)

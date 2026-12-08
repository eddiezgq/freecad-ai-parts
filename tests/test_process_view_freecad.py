"""按工序显示在 FreeCAD 里画出来（ADR-0164 第 13.2.2 节 B1c-4b）：面按几何条件找到才上色，找不到的报出来；面板走一遍。"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.freecad


def _block():
    import FreeCAD as App
    import Part

    b = Part.makeBox(100, 60, 40)
    b = b.cut(Part.makeCylinder(5, 40, App.Vector(20, 30, 0)))
    b = b.cut(Part.makeCylinder(5, 40, App.Vector(80, 30, 0)))
    assert b.isValid()
    return b


def _plan(faces):
    from engine.partreq.faces import ModelFace, selector_from_face

    mf = [ModelFace.from_dict(f) for f in faces]
    bottom = next(f for f in mf if f.surface == "plane" and f.normal[2] < -0.99)
    top = next(f for f in mf if f.surface == "plane" and f.normal[2] > 0.99)
    holes = sorted((f for f in mf if f.surface == "cylinder"), key=lambda f: f.center[0])
    side = next(f for f in mf if f.surface == "plane" and f.normal[0] > 0.99)
    ghost = dict(selector_from_face(top), center=[50.0, 30.0, 400.0], point=[50.0, 30.0, 400.0])   # 模型上没有的面
    aux = [{"id": "bottom", "workpiece": "a", "faces": [selector_from_face(bottom)]},
           {"id": "pins", "workpiece": "a", "faces": [selector_from_face(h) for h in holes]},
           {"id": "top", "workpiece": "a", "faces": [selector_from_face(top)]},
           {"id": "side", "workpiece": "a", "faces": [selector_from_face(side)]},
           {"id": "ghost", "workpiece": "a", "faces": [ghost]}]
    return {"format": "process-plan/1", "workpieces": [{"id": "a", "name": "块", "kind": "part"}], "aux_features": aux,
            "operations": [{"seq": 10, "workpiece": "a", "name": "铣顶面", "setups": [{
                "id": "S1",
                "locating": [{"id": "L1", "method": "plane", "features": ["a:bottom"], "surface_state": "machined"},
                             {"id": "L2", "method": "round_pin", "features": ["a:pins#1"]},
                             {"id": "L3", "method": "diamond_pin", "features": ["a:pins#2"]}],
                "clamping": [{"method": "压板", "at": ["a:top"]}],
                "aux_supports": [{"method": "辅助支承", "points_mm": [[50, 0, 20]]}],
                "steps": [{"id": "W1", "produces": [{"feature": "a:side", "state": "finish"},
                                                    {"feature": "a:ghost", "state": "finish"}]}]}]}]}


def _gui():
    import FreeCADGui as Gui

    if not hasattr(Gui, "getMainWindow") or Gui.getMainWindow() is None:
        Gui.showMainWindow()


def test_view_paints_found_faces_and_reports_missing():
    _gui()
    import FreeCAD as App
    import FreeCADGui as Gui

    from freecad_addon.core import process_view_doc as D
    from freecad_addon.fc import partreq_model as M
    from freecad_addon.fc.process_view import ProcessView

    shape = _block()
    doc = App.newDocument("PV")
    obj = doc.addObject("Part::Feature", "Block")
    obj.Shape = shape
    doc.recompute()
    faces = M.read_faces(shape)
    plan = _plan(faces)
    disp = D.display(plan, {"a": {"features": []}}, 10, "S1")
    pv = ProcessView(Gui.getDocument(doc.Name).ActiveView, obj, faces)
    pv.show(disp)
    found = {k: len(v) for k, v in pv.resolved.items()}
    assert found == {"locate_plane a:bottom": 1, "locate_pin a:pins#1": 1, "locate_pin a:pins#2": 1, "clamp a:top": 1,
                     "made a:ghost": 0, "made a:side": 1}
    assert len(pv.unresolved) == 1 and "a:ghost" in pv.unresolved[0]
    assert pv.painted == {"locate_plane", "locate_pin", "clamp", "made"}
    assert pv.face_root.getNumChildren() == 5                   # 底面、两销孔、顶面、侧面
    # 标签 L1、L2、L3、C1 + 辅助支承 S1 各一个文字节点和一条引线；辅助支承还有一个小球
    assert pv.root.getNumChildren() == 5 * 2 + 1
    pv.show(disp)                                               # 重画不累加
    assert pv.face_root.getNumChildren() == 5 and pv.root.getNumChildren() == 11
    pv.remove()
    App.closeDocument(doc.Name)


def test_panel_flow(tmp_path):
    _gui()
    from freecad_addon.fc import partreq_model as M
    from freecad_addon.gui.process_panel import ProcessPanel

    shape = _block()
    step = tmp_path / "block.step"
    shape.exportStep(str(step))
    plan = _plan(M.read_faces(M.load_step(str(step))))
    pp = tmp_path / "x_plan.json"
    pp.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    p = ProcessPanel()
    p.open_plan(str(pp))
    assert p.choice.count() == 1
    assert "先指定零件 STEP" in p.text.toPlainText()
    p.pick_step("a", str(step))
    t = p.text.toPlainText()
    assert t.startswith("工序 10 · 装夹 S1") and "工序表里没有这一行" in t
    assert "a:ghost" in t and "夹紧方向" in t
    assert p.pv.face_root.getNumChildren() == 5
    p.pv.remove()

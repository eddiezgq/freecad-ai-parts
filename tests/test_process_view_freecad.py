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
                "clamping": [{"method": "压板", "at": ["a:top"]},
                             {"method": "压底面", "at": ["a:bottom"], "direction": [0, 0, 1]}],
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
                     "clamp a:bottom": 1, "made a:ghost": 0, "made a:side": 1}
    assert len(pv.unresolved) == 1 and "a:ghost" in pv.unresolved[0]
    assert pv.painted == {"locate_plane", "locate_pin", "clamp", "made"}
    # 按面序号判重叠：底面既定位又夹紧，按定位显示，写进说明
    assert pv.overlaps == ["C2 a:bottom（夹紧部位）与 L1 a:bottom（定位平面）有同一个面，按后者显示"]
    assert pv.face_root.getNumChildren() == 5                   # 底面、两销孔、顶面、侧面
    # 标签 L1/C2（同一组面合成一个）、L2、L3、C1、辅助支承 S1：各一个文字节点和一条引线；S1 小球；C2 方向箭头
    assert pv.n_arrows == 1
    assert pv.root.getNumChildren() == 5 * 2 + 1 + 1
    pv.show(disp)                                               # 重画不累加
    assert pv.face_root.getNumChildren() == 5 and pv.root.getNumChildren() == 12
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
    assert "a:ghost" in t and "没填方向" in t and "按后者显示" in t
    assert p.pv.face_root.getNumChildren() == 5
    import FreeCAD as App

    name = p.doc_name
    p.open_plan(str(pp))                                     # 重开工序数据：上一份的 STEP 不沿用，旧模型文档关掉
    assert p.steps == {} and p.pv is None and name not in App.listDocuments()


def test_assembly_model_two_parts(tmp_path):
    """合件的工序：两个零件的 STEP 在内存里拼，两边的特征都按几何条件找到。"""
    _gui()
    import FreeCAD as App
    import FreeCADGui as Gui
    import Part

    from engine.partreq.faces import ModelFace, selector_from_face
    from freecad_addon.core import process_view_doc as D
    from freecad_addon.fc import partreq_model as M
    from freecad_addon.fc.process_view import ProcessView

    lo = Part.makeBox(100, 60, 20)
    up = Part.makeBox(40, 40, 50, App.Vector(30, 10, 20))
    pu, pl = tmp_path / "u.step", tmp_path / "l.step"
    up.exportStep(str(pu))
    lo.exportStep(str(pl))
    fu = [ModelFace.from_dict(f) for f in M.read_faces(M.load_step(str(pu)))]
    fl = [ModelFace.from_dict(f) for f in M.read_faces(M.load_step(str(pl)))]
    top_u = next(f for f in fu if f.surface == "plane" and f.normal[2] > 0.99)
    bot_l = next(f for f in fl if f.surface == "plane" and f.normal[2] < -0.99)
    plan = {"workpieces": [{"id": "u"}, {"id": "l"}, {"id": "p", "parts": ["u", "l"]}],
            "aux_features": [{"id": "top", "workpiece": "u", "faces": [selector_from_face(top_u)]},
                             {"id": "bottom", "workpiece": "l", "faces": [selector_from_face(bot_l)]}],
            "operations": [{"seq": 60, "workpiece": "p", "name": "合件", "setups": [{
                "id": "S1", "locating": [{"id": "L1", "method": "plane", "features": ["l:bottom"]}],
                "clamping": [], "steps": [{"id": "W1", "produces": [{"feature": "u:top", "state": "finish"}]}]}]}]}
    disp = D.display(plan, {}, 60, "S1")
    assert disp["models"] == ["u", "l"]
    shape, _ = M.load_assembly([str(pu), str(pl)])
    doc = App.newDocument("PVA")
    obj = doc.addObject("Part::Feature", "Pair")
    obj.Shape = shape
    doc.recompute()
    pv = ProcessView(Gui.getDocument(doc.Name).ActiveView, obj, M.read_faces(shape))
    pv.show(disp)
    assert {k: len(v) for k, v in pv.resolved.items()} == {"locate_plane l:bottom": 1, "made u:top": 1}
    assert pv.resolved["made u:top"][0] < len(fu) <= pv.resolved["locate_plane l:bottom"][0]   # 面序号按文件先后
    pv.remove()
    App.closeDocument(doc.Name)

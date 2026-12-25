"""问渠CAM 回放与色差（ADR-0106 Q2 第 5、6 步）：回放窗口、程序窗口联动、拖到撞刀那一帧、三维比对与色差图。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.freecad
EX = Path(__file__).resolve().parents[1] / "examples" / "wenquest-cam"


def _ex():
    sys.path.insert(0, str(EX))
    import build_examples as B

    return B


def _mill_job(doc, profile=False):
    from freecad_addon.fc import cam_objects as CO

    m = doc.addObject("Part::Feature", "Block")
    m.Shape = _ex().block()
    doc.recompute()
    job = CO.new_job(doc, m, "mill")
    job.ToolLengths = json.dumps({"EM10": 120, "DR8.5": 140})
    job.Fixture = "10"
    CO.draft(job)
    s = CO.setups(job)[0]
    if profile:
        CO.add_op(s, "profile")
    for o in CO.ops(s):
        CO.confirm(o)
    return m, job


def test_mill_deviation_against_model_is_clean_for_example():
    """入门例子 2：程序按 dexel 切完与零件模型比，没有过切；整机仿真通过的程序照常出"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdev")
    try:
        _m, job = _mill_job(doc)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert not [c for c in p["checks"] if c["level"] == "error"]
        rep = json.loads(job.Replay)
        assert rep and rep[0]["replay_in"]["kind"] == "mill" and rep[0]["gcode"]
    finally:
        App.closeDocument(doc.Name)


def test_mill_deviation_finds_known_overcut():
    """零件是 60×40×20 的块、顶面开 5 深的槽；程序（外来刀路）把槽铣到 5.3 深：三维比对查出过切 0.30（± 半格）"""
    import FreeCAD as App
    import Part

    from analysis.cam import machines
    from analysis.cam import replay as R
    from freecad_addon.fc import cam_deviation as CD

    blk = Part.makeBox(60, 40, 20, App.Vector(0, 0, -20))
    slot = Part.makeBox(40, 10, 5, App.Vector(10, 15, -5))
    part = blk.cut(slot)
    lines = ["%", "O1", "G90 G21 G17", "T1 M6", "S3000 M3", "G0 X15 Y20 Z5", "G1 Z-5.3 F200", "G1 X45 F600", "G0 Z5", "M30", "%"]
    text = "\n".join(lines)
    rin = {"kind": "mill", "stock": {"box": [0, 0, 60, 40], "top": 0.0, "height": 20}, "tools": {"1": {"kind": "endmill", "d": 10}}}
    rp = R.Replay(text, machines.get("EX-VMC"), rin, h=0.25)
    res = CD.mill_deviation(rp, part, 0.0)
    assert res["over"] and res["over_max"] == pytest.approx(0.30, abs=0.125)
    _v, t, dev = res["mesh"]
    assert len(dev) == len(t) and dev.min() == pytest.approx(-0.30, abs=0.01)


@pytest.fixture(scope="module")
def gui():
    import os

    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from PySide import QtWidgets

    return QtWidgets.QApplication.instance()


def test_replay_dock_follows_program_and_clash(gui):
    """铣外轮廓撞平口钳：回放窗口里事件标在撞的那一行；点事件 → 程序窗口高亮那一行、视图里刀尖在那一段的终点；
    点程序的另一行 → 跳到那一段；点视图里的刀路 → 跳到最近的一段；拖到最后看色差"""
    import FreeCAD as App
    import FreeCADGui

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    P.register()
    doc = App.newDocument("camreplay")
    try:
        _m, job = _mill_job(doc, profile=True)
        CO.calculate(job)
        doc.recompute()
        FreeCADGui.ActiveDocument.ActiveView.viewIsometric()
        jp = P.JobPanel(job)
        assert jp.replay.isEnabled()
        dock = jp.open_replay()
        gui.processEvents()
        assert dock.rp is not None and dock.rp.events
        ev = next(e for e in dock.rp.events if "平口钳" in e["text"] or "夹具" in e["text"])
        dock.events.setCurrentRow(dock.rp.events.index(ev))
        dock._event_clicked(dock.events.item(dock.rp.events.index(ev)))
        gui.processEvents()
        assert dock.current_line == ev["line"]
        f = dock.rp.frames[ev["i"]]
        tip = dock.tool_position()
        exp = dock._to_model(*dock.rp.tip(ev["i"], 1.0))
        assert all(abs(a - b) < 1e-3 for a, b in zip(tip, exp, strict=True))      # Coin 存单精度
        assert f["line"] == ev["line"]
        # 点程序窗口的一行
        target = next(fr for fr in dock.rp.frames if fr["line"] != ev["line"] and not fr["home"] and fr["i"] > 3)
        cur = dock.code.textCursor()
        cur.setPosition(dock.code.document().findBlockByNumber(target["line"] - 1).position())
        dock.code.setTextCursor(cur)
        gui.processEvents()
        assert dock.current_line == target["line"]
        # 点视图里的刀路：一段的中点
        mid = [(a + b) / 2 for a, b in zip(dock._to_model(*dock.rp.tip(target["i"], 0.0)),
                                           dock._to_model(*dock.rp.tip(target["i"], 1.0)), strict=True)]
        j = dock.pick(mid)
        assert j is not None
        # 在制毛坯有网格；拖到最后、切到色差
        assert dock._last_mesh and dock._last_mesh[1] > 0
        # 铣削毛坯画的是三向 dexel 重建的封闭实体（ADR-0315）
        import numpy as np

        from analysis.cam import replay as RR

        st = dock.rp.stock_after(dock.frame)
        sv, stt = RR.solid_mesh(st, stride=RR.solid_stride(st))
        assert dock._last_mesh == (len(sv), len(stt))
        ek = np.unique(np.sort(np.concatenate([stt[:, [0, 1]], stt[:, [1, 2]], stt[:, [2, 0]]]), 1), axis=0, return_counts=True)[1]
        assert (ek == 2).all()
        dock.dev.setChecked(True)
        gui.processEvents()
        assert "色差" in dock.legend.text() or "deviation" in dock.legend.text().lower()
        # 数值色标与点选读数（ADR-0317）：色标是 7 档的表格，比例和为 100 %；点毛坯表面读到那个面的偏差
        assert dock.legend.text().count("<tr>") == 7 and dock.dev_row.isVisible() and dock._pick_cb is not None
        dv = dock._dev_view
        c = dv["v"][dv["t"][len(dv["t"]) // 2]].mean(0)
        got = dock.pick_at(tuple(c))
        assert got is not None and got["dev"] == float(dv["dev"][got["face"]]) and dock.pick_label.isVisible()
        assert dock.pick_at((1e5, 1e5, 1e5)) is None
        old = dock.legend.text()
        dock.dev_tol.setValue(dock.dev_tol.value() * 3)
        gui.processEvents()
        assert dock.legend.text() != old and dock._dev_tol == pytest.approx(dock.dev_tol.value())
        dock.dev.setChecked(False)
        gui.processEvents()
        assert dock._pick_cb is None and not dock.pick_label.isVisible()
        dock.close()
    finally:
        App.closeDocument(doc.Name)


def test_turn_replay_and_deviation(gui):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay

    doc = App.newDocument("camreplayturn")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = _ex().shaft()
        doc.recompute()
        job = CO.new_job(doc, m, "turn", threads="0, -26, 24, 1.5")
        CO.draft(job)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        CO.calculate(job)
        dock = cam_replay.open_for(job)
        gui.processEvents()
        assert dock.rp.lathe and dock._last_mesh[1] > 0
        dock.seek(dock.rp.duration)
        res = dock.deviation()
        assert res["over_max"] < 0.02
        dock.prog.setCurrentIndex(1)                              # 调头装夹
        gui.processEvents()
        assert dock.side == "left" and dock.rp.frames
        dock.close()
    finally:
        App.closeDocument(doc.Name)


def test_mill_turn_replay_shows_live_tool(gui, tmp_path, monkeypatch):
    """车铣作业的回放（ADR-0106 C2b）：铣削段的刀尖按工件坐标画在键槽那里（模型 +Y 一侧）；走完后在制毛坯是 dexel 网格；色差仍按车削比"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay

    v = App.Vector
    shaft = Part.makeCylinder(25, 40, v(0, 0, -40)).fuse(Part.makeCylinder(20, 30, v(0, 0, -70)))
    kw = Part.makeBox(6, 10, 20, v(-3, 22, -30)).fuse(Part.makeCylinder(3, 10, v(0, 22, -10), v(0, 1, 0))).fuse(
        Part.makeCylinder(3, 10, v(0, 22, -30), v(0, 1, 0)))
    part = shaft.cut(kw).removeSplitter()
    doc = App.newDocument("camreplaymt")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = part
        doc.recompute()
        sub = next(f"Face{i + 1}" for i, f in enumerate(part.Faces)
                   if type(f.Surface).__name__ == "Plane" and f.normalAt(0, 0).y > 0.99 and abs(f.BoundBox.YMin - 22) < 1e-6)
        job = CO.new_job(doc, m, "turn", machine="EX-MT-CY")
        CO.draft(job)
        right = CO.setups(job)[0]
        CO.add_live_op(right, "live_keyway", sub)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        CO.calculate(job)
        dock = cam_replay.open_for(job)
        gui.processEvents()
        rp = dock.rp
        i = next(f["i"] for f in rp.frames if rp.is_mill(f["i"]) and not f["rapid"] and f["a"][2] != f["b"][2])
        dock.goto_frame(i)
        gui.processEvents()
        x, y, z = dock.tool_position()
        assert y == pytest.approx(22.0, abs=0.01) and abs(x) < 1e-3 and -30.01 <= z <= -9.99    # 键槽底，模型坐标
        dock.seek(rp.duration)
        gui.processEvents()
        assert dock._last_mesh[1] > 0 and not isinstance(rp.stock_after(len(rp.frames)), tuple)
        assert dock.deviation() is not None
        dock.close()
    finally:
        App.closeDocument(doc.Name)


def test_machine_motion_replay_clash_turns_red(gui):
    """整机运动回放（ADR-0152）：铣块撞钳口——勾“整机”，跳到撞钳口那一段，钳口标红、轴读数有 X Y Z；
    零件、刀路这些文档对象藏起来，关掉“整机”还原"""
    import FreeCAD as App
    import FreeCADGui

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay

    doc = App.newDocument("cammachine")
    try:
        m, job = _mill_job(doc, profile=True)
        CO.calculate(job)
        doc.recompute()
        FreeCADGui.ActiveDocument.ActiveView.viewIsometric()
        dock = cam_replay.open_for(job)
        assert dock.mach.isEnabled()
        dock.mach.setChecked(True)
        gui.processEvents()
        assert not m.ViewObject.Visibility
        ev = next(e for e in dock.rp.events if "钳口" in e["text"])
        dock.goto_frame(ev["i"])
        st = dock.machine_state()
        assert any("钳口" in x for x in st["red"]), st
        assert [r["id"] for r in st["readout"]][:3] == ["X", "Y", "Z"]
        assert "钳口" in dock.axes_label.text()
        dock.mach.setChecked(False)
        gui.processEvents()
        assert m.ViewObject.Visibility and dock.machine_state() is not None
        dock.close()
    finally:
        App.closeDocument(doc.Name)


def test_machine_motion_replay_five_axis_cone(gui):
    """五轴圆锥台（例子 3 的 NAS 979 圆锥台，示例摇篮式 EX-5AX-AC）：整机画面里八个机床部件；每一帧轴值就是整机仿真逆解的那一组，
    A 跟着锥面转、不超程、没有部件标红"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay
    from freecad_addon.gui import cam_tree_panels as P
    from tests.test_fc_cam_5axis import _frustum

    doc = App.newDocument("cammachine5")
    try:
        m = doc.addObject("Part::Feature", "Cone")
        m.Shape = _frustum()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        job.ToolLengths = json.dumps({"EM10": 120})
        face = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if f.Surface.__class__.__name__ == "Cone")
        op = P.FiveOpCommand("swarf5").run(m, [face])
        CO.confirm(op)
        r = CO.calculate(job)
        assert r["data"]["programs"][0]["release"] is not None
        dock = cam_replay.open_for(job)
        dock.mach.setChecked(True)
        gui.processEvents()
        assert len(dock._comp) == 8
        cut = [f for f in dock.rp.frames if not f["rapid"] and not f["home"]]
        a_vals = []
        for f in cut[:: max(1, len(cut) // 12)]:
            dock.goto_frame(f["i"])
            st = dock.machine_state()
            assert st["q"] == dock.mv.q_at(f["i"], 1.0)
            assert all(x["state"] != "over" for x in st["readout"]) and not st["red"]
            a_vals.append(st["q"]["A"])
        assert max(abs(a) for a in a_vals) > 10.0
        dock.close()
    finally:
        App.closeDocument(doc.Name)


def test_machine_motion_replay_turning_both_setups(gui):
    """车床整机画面（ADR-0152 第二步）：阶梯轴两次装夹都能开“整机画面”；画在模型里的回放刀尖经“模型 → 程序 → 工件一侧位姿”
    落在刀具一侧的刀尖上（< 1e-6 mm，调头装夹是转 180° 不是镜像）；卡爪、卡盘在场，刀杆按长方体画，不超程、没有标红"""
    import FreeCAD as App
    import numpy as np

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay

    doc = App.newDocument("cammachineturn")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = _ex().shaft()
        doc.recompute()
        job = CO.new_job(doc, m, "turn", threads="0, -26, 24, 1.5")
        job.Fixture = "15, 80"
        CO.draft(job)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        CO.calculate(job)
        dock = cam_replay.open_for(job)
        gui.processEvents()
        for k in range(2):
            dock.prog.setCurrentIndex(k)
            gui.processEvents()
            assert dock.mach.isEnabled(), dock.mach.toolTip()
            dock.mach.setChecked(True)
            gui.processEvents()
            mv = dock.machine_view()
            assert {fx["name"] for fx in mv.fixtures} >= {"卡爪", "卡盘"}
            rp = dock.rp
            n = 0
            for f in rp.frames:
                if f["home"] or f["i"] not in mv._by or rp.is_mill(f["i"]):
                    continue
                dock.goto_frame(f["i"])
                st = dock.machine_state()
                assert not st["red"] and all(r["state"] != "over" for r in st["readout"])
                p_model = np.array(CO.to_model_3d(job, dock.side, *rp.tip(f["i"], 1.0)), float)
                P = mv.poses(st["q"])
                b = (P["work"] @ dock._model_to_prog() @ np.append(p_model, 1.0))[:3]
                a = mv.tip_machine(st["q"], f["tool"], f["i"])
                assert np.linalg.norm(a - b) < 1e-6, (dock.side, f["line"], a, b)
                n += 1
            assert n > 20 and dock.side == ("right", "left")[k]
            assert any("box" in pt for t in {f["tool"] for f in rp.frames if f["tool"]} for pt in mv.tool_parts(t, 0))
            dock.mach.setChecked(False)
            gui.processEvents()
        dock.close()
    finally:
        App.closeDocument(doc.Name)


def test_replay_section_and_probe(gui):
    """剖切与测量（ADR-0240）：拖到最后，Z 剖面、X 剖面在视图里画出边界线、写出面积与比零件留料 / 过切；
    竖直量写出有料的高度段；入门例子按零件加工完，剖面里没有过切；拖回开头，剖面面积比最后大（还没切）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay

    doc = App.newDocument("camsection")
    try:
        _m, job = _mill_job(doc)
        CO.calculate(job)
        doc.recompute()
        dock = cam_replay.open_for(job)
        gui.processEvents()
        dock.goto_frame(len(dock.rp.frames) - 1)
        final = dock.rp.stock_after(len(dock.rp.frames))
        mid = [float((a + b) / 2) for a, b in zip(final.lo, final.hi, strict=True)]
        dock.sec_pos.setValue(mid[0])
        dock.sec_axis.setCurrentIndex(1)                       # X 剖面
        gui.processEvents()
        info = dock.section_info("X", mid[0])
        assert info["cmp"] is not None and info["sec"]["area_mm2"] > 0
        assert info["cmp"]["gouge_max_mm"] < 0.05, info["text"]
        assert dock._sec_lines.numVertices.getNum() == len(info["sec"]["edges"]) > 0
        assert "剖面" in dock.sec_label.text() or "section" in dock.sec_label.text().lower()
        end_area = info["sec"]["area_mm2"]
        dock.px.setValue(mid[0])
        dock.py.setValue(mid[1])
        dock._show_probe()
        assert "Z" in dock.sec_label.text()
        dock.goto_frame(0, end=False)
        gui.processEvents()
        assert dock.section_info("X", mid[0])["sec"]["area_mm2"] >= end_area
        dock.sec_axis.setCurrentIndex(0)
        assert dock._sec_lines.numVertices.getNum() == 0
        dock.close()
    finally:
        App.closeDocument(doc.Name)

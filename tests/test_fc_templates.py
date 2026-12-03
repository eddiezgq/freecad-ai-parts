"""开源整机模板放进 FreeCAD 文档（ADR-0142 第 8 节四、五）：用测试里写的两连杆 MJCF，不联网。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_templates import TWO_LINK

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.freecad


@pytest.fixture
def model(tmp_path):
    pytest.importorskip("FreeCAD")
    pytest.importorskip("mujoco")
    from freecad_addon.core.template_model import TemplateModel

    p = tmp_path / "two.xml"
    p.write_text(TWO_LINK, encoding="utf-8")
    return TemplateModel(p)


def test_template_links_follow_mujoco_when_a_joint_turns(model):
    import FreeCAD

    from freecad_addon.fc import template_doc as D

    doc = FreeCAD.newDocument("TplTest")
    try:
        seen = []
        D.LISTENERS.append(lambda: seen.append(1))
        g = D.place(model, "Two link", doc)
        D.LISTENERS.clear()
        assert seen == [1] and (doc.Name, g) in D.placed()
        objs = D.links(doc, g)
        assert set(objs) == {"base", "link1", "link2"}
        assert doc.getObject(g).Label == "Two link"
        # 初始姿态（关键帧 j1 = 0.5 rad）下的位置 = MuJoCo 算的
        for name, o in objs.items():
            pos, _ = model.poses()[next(b.id for b in model.bodies if b.name == name)]
            assert tuple(o.Placement.Base) == pytest.approx(pos, abs=1e-6)
        D.set_joints(doc, g, {"j1": 0.0, "j2": 0.0})
        bb = objs["link2"].Mesh.BoundBox            # 零位：link2 的圆柱从 x 200 伸到 300 mm，半径 15 mm
        assert (bb.XMin, bb.XMax) == pytest.approx((200.0, 300.0), abs=0.5) and bb.YMax == pytest.approx(15.0, abs=0.5)
        angles = D.set_joints(doc, g, {"j1": 90.0, "j2": 0.0})
        assert angles["j1"] == pytest.approx(90.0)
        assert tuple(objs["link2"].Placement.Base) == pytest.approx((0.0, 200.0, 20.0), abs=1e-6)
        tip = objs["link2"].Placement.multVec(FreeCAD.Vector(100, 0, 0))           # 圆柱末端跟着转到 y 300
        assert tuple(tip) == pytest.approx((0.0, 300.0, 20.0), abs=1e-6)
        D.reset(doc, g)
        assert model.angles()["j1"] == pytest.approx(28.6479, abs=1e-3)
    finally:
        FreeCAD.closeDocument(doc.Name)
    assert all(k[0] != "TplTest" for k in D.placed())                             # 文档关了，登记跟着去掉


def test_swapped_actuator_sits_on_the_joint_axis_and_follows(tmp_path):
    """ADR-0142 第 9 节一：执行器输出端面在关节位置、输出轴对准关节轴，外壳跟着上一个连杆走；换回原样就删掉"""
    pytest.importorskip("FreeCAD")
    pytest.importorskip("mujoco")
    import FreeCAD

    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc as D
    from kb.library import JsonLibrary
    from tests.test_template_load import ARM2

    p = tmp_path / "arm2.xml"
    p.write_text(ARM2, encoding="utf-8")
    model = TemplateModel(p)
    comp = JsonLibrary(ROOT / "data" / "library").get("smart_actuator.robotis.xm540-w270")
    doc = FreeCAD.newDocument("TplSwap")
    try:
        g = D.place(model, "Arm2", doc)
        D.set_joints(doc, g, {"shoulder": 0.0, "elbow": 0.0})
        name = D.swap(doc, g, "elbow", comp, {"payload_kg": 0.0})
        o = doc.getObject(name)
        assert D.swaps(doc, g) == {"elbow": comp["id"]} and o in doc.getObject(g).Group
        assert tuple(o.Placement.Base) == pytest.approx((250.0, 0.0, 20.0), abs=1e-6)        # 肘关节位置
        assert tuple(o.Placement.Rotation.multVec(FreeCAD.Vector(0, 0, 1))) == pytest.approx((0, 1, 0), abs=1e-9)
        assert o.Shape.Volume > 0
        D.set_joints(doc, g, {"shoulder": -90.0})                  # 肩关节转到竖直：肘关节跟着上去，外壳跟着 link1
        anchor, axis, _ = model.joint_frame("elbow")
        assert tuple(o.Placement.Base) == pytest.approx(anchor, abs=1e-6)
        assert tuple(o.Placement.Rotation.multVec(FreeCAD.Vector(0, 0, 1))) == pytest.approx(axis, abs=1e-9)
        assert anchor[2] == pytest.approx(270.0, abs=1e-6)
        D.swap(doc, g, "elbow", comp)                              # 再换一次：先撤掉原来的
        assert len([x for x in doc.Objects if getattr(x, "FapJoint", None)]) == 1 and len(D.swaps(doc, g)) == 1
        assert D.unswap(doc, g, "elbow") and D.swaps(doc, g) == {}
        assert not [x for x in doc.Objects if getattr(x, "FapJoint", None)]
    finally:
        FreeCAD.closeDocument(doc.Name)
    assert all(k[0] != "TplSwap" for k in D.placed()) and all(k[0] != "TplSwap" for k in D.SWAPS)


def _fake_template(model_xml: str):
    """假的模板索引条目与取文件函数（不联网）"""
    t = {"id": "test.arm2", "source": {"origin": "menagerie", "repo": "https://github.com/example/models",
                                       "commit": "0123456789abcdef0123456789abcdef01234567", "model_path": "arm2/arm2.xml"}}

    def fetch(url):
        if url.endswith("arm2/arm2.xml"):
            return model_xml.encode()
        raise OSError("404")

    return t, fetch


def test_template_and_swaps_come_back_after_reopening(tmp_path):
    """ADR-0142 第 10 节：存盘、关闭、打开后关节角、换件、外壳位置与存盘前一致，转关节外壳照样跟着走；
    缓存没有时不联网、记为“重新下载”，下完接上；模板不在库里的只留外形；旧文档不恢复也不报错"""
    pytest.importorskip("FreeCAD")
    pytest.importorskip("mujoco")
    import FreeCAD

    from freecad_addon.core import template_fetch
    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc as D
    from kb.library import JsonLibrary
    from tests.test_template_load import ARM2

    t, fetch = _fake_template(ARM2)
    cache = tmp_path / "cache"
    model = TemplateModel(template_fetch.download(t, fetch=fetch, root=cache))
    comp = JsonLibrary(ROOT / "data" / "library").get("smart_actuator.robotis.xm540-w270")
    catalog = {t["id"]: t}.get
    doc = FreeCAD.newDocument("TplSave")
    g = D.place(model, "Arm2", doc, template_id=t["id"])
    D.set_joints(doc, g, {"shoulder": -30.0, "elbow": 20.0})
    shell = doc.getObject(D.swap(doc, g, "elbow", comp, {"payload_kg": 0.5, "safety_factor": 1.5, "speed_rpm": None}))
    before = (dict(model.angles()), FreeCAD.Placement(shell.Placement))
    old = doc.addObject("App::DocumentObjectGroup", "Old")                     # 第 6 步以前的组：没有这些属性
    old.Label = "old"
    path = str(tmp_path / "saved.FCStd")
    doc.saveAs(path)
    FreeCAD.closeDocument(doc.Name)
    assert all(k[0] != "TplSave" for k in D.placed())

    D.watch()                                                               # 观察者：打开时自动恢复（库里没有 test.arm2）
    doc = FreeCAD.openDocument(path)
    try:
        key = (doc.Name, g)
        assert key not in D.PLACED and D.STALE[key]["reason"] == "not_in_library"
        assert all(k[1] != "Old" for k in D.stale() + D.placed())
        assert D.restore(doc, catalog=catalog, root=tmp_path / "empty") == []   # 缓存没有：不联网
        assert D.STALE[key]["reason"] == "no_cache" and key not in D.PLACED
        assert D.restore(doc, catalog=catalog, root=cache) == [g]
        assert key not in D.STALE
        m = D.PLACED[key]
        assert m.angles() == pytest.approx(before[0], abs=1e-9)
        rec = D.record(doc, g, "elbow")
        assert rec["component"] == comp["id"] and rec["settings"] == {"payload_kg": 0.5, "safety_factor": 1.5, "speed_rpm": None}
        assert rec["result"] is None                                            # 结论不存，关节窗口重算
        o = doc.getObject(rec["object"])
        assert o.Placement.isSame(before[1], 1e-6)
        D.set_joints(doc, g, {"shoulder": -90.0})                                # 转肩关节：外壳跟着 link1
        anchor, axis, _ = m.joint_frame("elbow")
        assert tuple(o.Placement.Base) == pytest.approx(anchor, abs=1e-6)
        assert tuple(o.Placement.Rotation.multVec(FreeCAD.Vector(0, 0, 1))) == pytest.approx(axis, abs=1e-9)
        assert D.restore(doc, catalog=catalog, root=cache) == []                # 已接上的不再接
        # 缓存没有 → 点“重新下载”才下
        D.PLACED.pop(key)
        D.SWAPS.pop(key)
        D.restore(doc, catalog=catalog, root=tmp_path / "empty")
        assert D.STALE[key]["reason"] == "no_cache"
        assert D.redownload(doc, g, fetch=fetch, root=tmp_path / "again")
        assert key in D.PLACED and D.PLACED[key].angles()["shoulder"] == pytest.approx(-90.0)
        assert D.record(doc, g, "elbow")["component"] == comp["id"]
    finally:
        FreeCAD.closeDocument(doc.Name)


def test_motor_reducer_set_sits_on_the_joint_and_comes_back_after_reopening(tmp_path):
    """ADR-0142 第 11 节三、四：电机、转接件、减速器拼成一体，减速器输出端面在关节位置、轴线对准关节轴，电机与减速器同轴；
    跟着上一个连杆走；存盘再打开还是同一套（按尺寸生成的转接板照记）、位置一样；换回原样删掉"""
    pytest.importorskip("FreeCAD")
    pytest.importorskip("mujoco")
    import FreeCAD
    from engine_helpers import FIXTURES

    from freecad_addon.core import template_combo as C
    from freecad_addon.core import template_fetch
    from freecad_addon.core import template_load as L
    from freecad_addon.core.system_layout import layout_system
    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc as D
    from tests.test_template_load import ARM2

    lib = [c for c in FIXTURES.values() if "plate" not in c["id"]]              # 转接板只能按尺寸生成
    lookup = {c["id"]: c for c in lib}
    motor, reducer = lookup["test.servo_motor.test-vendor.m200"], lookup["test.reducer.test-vendor.r25-100"]
    r = C.judge_pair(L.Need(joint="elbow", cont_nm=8.0, peak_nm=20.0), motor, reducer, lib, speed_rpm=20.0)
    assert r["generated"]
    comps, _ = C.regenerate(r["system"], lookup.get)
    scene, _ = layout_system(C.mechanical_system(r["system"]), comps.get)
    _, out_org, out_axis = scene.port_world("reducer.output_flange")
    _, shaft_org, shaft_axis = scene.port_world("motor.shaft")

    t, fetch = _fake_template(ARM2)
    cache = tmp_path / "cache"
    model = TemplateModel(template_fetch.download(t, fetch=fetch, root=cache))
    doc = FreeCAD.newDocument("TplSet")
    g = D.place(model, "Arm2", doc, template_id=t["id"])
    D.set_joints(doc, g, {"shoulder": 0.0, "elbow": 0.0})
    settings = {"payload_kg": 0.0, "safety_factor": 1.2, "speed_rpm": 20.0}
    o = doc.getObject(D.swap_combo(doc, g, "elbow", r["system"], comps.get, settings))
    assert o.Shape.Volume > 0 and len(o.Shape.Solids) >= 3                      # 电机、转接板、减速器

    def check_on_joint():
        anchor, axis, _ = model.joint_frame("elbow")
        assert tuple(o.Placement.multVec(FreeCAD.Vector(*out_org))) == pytest.approx(anchor, abs=1e-6)
        assert tuple(o.Placement.Rotation.multVec(FreeCAD.Vector(*out_axis))) == pytest.approx(axis, abs=1e-9)
        s_axis = o.Placement.Rotation.multVec(FreeCAD.Vector(*shaft_axis))
        s_org = o.Placement.multVec(FreeCAD.Vector(*shaft_org))
        assert abs(abs(s_axis.dot(FreeCAD.Vector(*axis))) - 1) < 1e-9             # 电机轴与关节轴平行
        off = s_org - FreeCAD.Vector(*anchor)
        assert (off - FreeCAD.Vector(*axis) * off.dot(FreeCAD.Vector(*axis))).Length < 1e-6   # 且在同一条轴线上

    try:
        check_on_joint()
        D.set_joints(doc, g, {"shoulder": -90.0})
        check_on_joint()
        before = FreeCAD.Placement(o.Placement)
        rec = D.record(doc, g, "elbow")
        assert rec["component"] == f"{motor['id']}+{reducer['id']}" and rec["set"]["system"]["components"]
        path = str(tmp_path / "set.FCStd")
        doc.saveAs(path)
    finally:
        FreeCAD.closeDocument(doc.Name)

    doc = FreeCAD.openDocument(path)
    try:
        assert D.restore(doc, catalog={t["id"]: t}.get, root=cache) == [g]
        rec = D.record(doc, g, "elbow")
        assert rec["set"]["system"]["components"] == r["system"]["components"]
        assert rec["settings"] == settings and rec["result"] is None
        o = doc.getObject(rec["object"])
        assert o.Placement.isSame(before, 1e-6)
        model = D.PLACED[(doc.Name, g)]
        D.set_joints(doc, g, {"shoulder": 30.0})
        check_on_joint()
        assert D.unswap(doc, g, "elbow") and not [x for x in doc.Objects if getattr(x, "FapJoint", None)]
    finally:
        FreeCAD.closeDocument(doc.Name)

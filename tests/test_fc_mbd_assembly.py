"""FreeCAD Assembly 工作台装配体 → 多体模型（ADR-0097 D5a 验收）。需要 FreeCAD。

在 FreeCAD 里用 Assembly 工作台的真实对象（AssemblyObject、GroundedJoint、Joint）搭曲柄滑块和两连杆空间摆，材料用 FreeCAD 材料库的钢；
导出的模型与手写模型（质量、惯量按长方体公式手算）算出的运动、驱动力矩一致到 1e-9。缺材料、齿轮没有支承、没解好的装配报错；
齿轮、皮带关节换成传动比约束（0.7.1）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

pytestmark = pytest.mark.freecad

STEEL = "06ae5c92-de7b-46c9-984d-4dd87964bc5c"      # FreeCAD 材料库 Steel-C15（7800 kg/m³）


@pytest.fixture
def env():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()                       # 没有界面时不导入真的 pivy（见 assembly_modules）

    doc = App.newDocument("mbd_asm_test")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    mat = Materials.MaterialManager().getMaterial(STEEL)
    rho = float(App.Units.Quantity(mat.PhysicalProperties["Density"]).getValueAs("kg/m^3"))
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject, "mat": mat, "rho": rho}
    yield e
    App.closeDocument(e["doc"].Name)              # 测试里存盘后重新打开时 e["doc"] 换成新文档


def box(e, name, size, corner, rot=None, material=True):
    App = e["App"]
    b = e["asm"].newObject("Part::Box", name)
    b.Length, b.Width, b.Height = size
    b.Placement = App.Placement(App.Vector(*corner), rot or App.Rotation())
    if material:
        b.ShapeMaterial = e["mat"]
    return b


def joint(e, name, kind, o1, o2, at, z=(0, 0, 1)):
    """kind: FreeCAD JointType 序号（0 Fixed、1 Revolute、2 Cylindrical、3 Slider、4 Ball、11 Gears）；at、z 是地面系"""
    App = e["App"]
    j = e["jg"].newObject("App::FeaturePython", name)
    e["JO"].Joint(j, kind)
    rot = App.Rotation(App.Vector(0, 0, 1), App.Vector(*z))
    g = App.Placement(App.Vector(*at), rot)
    j.Detach1 = j.Detach2 = True                     # 运动副坐标系直接给定，不让它按所选元素重算
    j.Reference1 = [e["asm"], [o1.Name + ".", o1.Name + "."]]
    j.Reference2 = [e["asm"], [o2.Name + ".", o2.Name + "."]]
    j.Placement1 = o1.Placement.inverse() * g
    j.Placement2 = o2.Placement.inverse() * g
    return j


def ground(e, obj):
    g = e["jg"].newObject("App::FeaturePython", "GroundedJoint")
    e["JO"].GroundedJoint(g, obj)


def box_body(bid, rho, size, center, R=None):
    R = np.eye(3) if R is None else R
    a, b, c = (x * 1e-3 for x in size)
    m = rho * a * b * c
    I = R @ np.diag([m * (b * b + c * c) / 12, m * (a * a + c * c) / 12, m * (a * a + b * b) / 12]) @ R.T
    return {"id": bid, "mass_kg": m, "cm_mm": list(center),
            "inertia_kg_m2": {"ixx": I[0, 0], "iyy": I[1, 1], "izz": I[2, 2], "ixy": I[0, 1], "ixz": I[0, 2], "iyz": I[1, 2]}}


def export(e):
    from freecad_addon.fc import mbd_assembly as MA

    e["doc"].recompute()
    return MA.model_from_assembly(e["asm"])


def run(model):
    from analysis.mbd.dae import run as R

    return R.run_model(model)[0]


def test_slider_crank_from_assembly_matches_hand_model(env):
    e = env
    frame = box(e, "Frame", (20, 20, 20), (-60, -60, -10), material=False)
    crank = box(e, "Crank", (100, 10, 10), (0, -5, -5))
    rod = box(e, "Rod", (300, 10, 10), (100, -5, -5))
    slider = box(e, "Slider", (40, 20, 20), (380, -10, -10))
    ground(e, frame)
    joint(e, "J1", 1, frame, crank, (0, 0, 0))
    joint(e, "J2", 1, crank, rod, (100, 0, 0))
    joint(e, "J3", 1, rod, slider, (400, 0, 0))
    joint(e, "J4", 3, frame, slider, (400, 0, 0), z=(1, 0, 0))
    model, _ = export(e)
    rho = e["rho"]
    hand = {"format": "mbd-model/1", "name": "hand", "gravity_mm_s2": [0, 0, -9810],
            "bodies": [box_body("Crank", rho, (100, 10, 10), (50, 0, 0)), box_body("Rod", rho, (300, 10, 10), (250, 0, 0)),
                       box_body("Slider", rho, (40, 20, 20), (400, 0, 0))],
            "joints": [{"id": "J1", "type": "revolute", "body_i": "ground", "body_j": "Crank", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                       {"id": "J2", "type": "revolute", "body_i": "Crank", "body_j": "Rod", "point_mm": [100, 0, 0], "axis": [0, 0, 1]},
                       {"id": "J3", "type": "revolute", "body_i": "Rod", "body_j": "Slider", "point_mm": [400, 0, 0], "axis": [0, 0, 1]},
                       {"id": "J4", "type": "translational", "body_i": "ground", "body_j": "Slider", "point_mm": [400, 0, 0],
                        "axis": [1, 0, 0]}]}
    for b, h in zip(model["bodies"], hand["bodies"], strict=True):
        assert b["id"] == h["id"]
        assert b["mass_kg"] == pytest.approx(h["mass_kg"], rel=1e-9)
        assert b["cm_mm"] == pytest.approx(h["cm_mm"], abs=1e-9)
        for k in ("ixx", "iyy", "izz"):
            assert b["inertia_kg_m2"][k] == pytest.approx(h["inertia_kg_m2"][k], rel=1e-9)
    motion = {"id": "drive", "joint": "J1", "dof": "rotation", "speed": 60}
    an = {"type": "kinematic", "end_time_s": 0.5, "output_steps": 10}
    a = run({**model, "motions": [motion], "analysis": an})
    b = run({**hand, "motions": [motion], "analysis": an})
    assert np.allclose(a["motions"]["drive"]["effort"], b["motions"]["drive"]["effort"], rtol=1e-9, atol=1e-12)
    assert np.allclose(a["bodies"]["Slider"]["cm_mm"], b["bodies"]["Slider"]["cm_mm"], atol=1e-9)
    assert abs(max(a["motions"]["drive"]["effort"], key=abs)) > 0


def test_tilted_two_link_pendulum_matches_hand_model(env):
    """第二节转了 30°，惯量在地面轴下有积项：自由下落 0.2 s 的位置一致"""
    e = env
    App = e["App"]
    base = box(e, "Base", (20, 20, 20), (-10, -10, 10), material=False)
    l1 = box(e, "Link1", (200, 20, 10), (0, -10, -5))
    rot = App.Rotation(App.Vector(0, 0, 1), 30)
    c2 = np.array([200 + 75 * math.cos(math.radians(30)), 75 * math.sin(math.radians(30)), 0.0])
    corner = App.Vector(*c2) - rot.multVec(App.Vector(75, 10, 5))
    l2 = box(e, "Link2", (150, 20, 10), (corner.x, corner.y, corner.z), rot=rot)
    ground(e, base)
    joint(e, "R1", 1, base, l1, (0, 0, 0), z=(0, 1, 0))
    joint(e, "R2", 4, l1, l2, (200, 0, 0))
    model, _ = export(e)
    rho = e["rho"]
    th = math.radians(30)
    R = np.array([[math.cos(th), -math.sin(th), 0], [math.sin(th), math.cos(th), 0], [0, 0, 1]])
    hand = {"format": "mbd-model/1", "name": "hand", "gravity_mm_s2": [0, 0, -9810],
            "bodies": [box_body("Link1", rho, (200, 20, 10), (100, 0, 0)), box_body("Link2", rho, (150, 20, 10), c2.tolist(), R)],
            "joints": [{"id": "R1", "type": "revolute", "body_i": "ground", "body_j": "Link1", "point_mm": [0, 0, 0], "axis": [0, 1, 0]},
                       {"id": "R2", "type": "spherical", "body_i": "Link1", "body_j": "Link2", "point_mm": [200, 0, 0]}]}
    I2 = model["bodies"][1]["inertia_kg_m2"]
    assert abs(I2["ixy"]) > 1e-6
    for k in ("ixx", "iyy", "izz", "ixy", "ixz", "iyz"):
        assert I2[k] == pytest.approx(hand["bodies"][1]["inertia_kg_m2"][k], rel=1e-9, abs=1e-15)
    an = {"type": "dynamic", "end_time_s": 0.2, "output_steps": 10, "rtol": 1e-10, "atol": 1e-12}
    a = run({**model, "analysis": an})
    b = run({**hand, "analysis": an})
    assert np.allclose(a["bodies"]["Link2"]["cm_mm"], b["bodies"]["Link2"]["cm_mm"], atol=1e-7)
    assert np.allclose(a["joints"]["R1"]["torque_n_m"], b["joints"]["R1"]["torque_n_m"], rtol=1e-6, atol=1e-9)


def test_missing_material_and_gears_are_reported(env):
    from analysis.mbd.assembly import AssemblyError

    e = env
    frame = box(e, "Frame", (20, 20, 20), (-10, -10, -10), material=False)
    a = box(e, "Plain", (50, 10, 10), (0, -5, -5), material=False)
    g = box(e, "Wheel", (50, 10, 10), (0, 20, -5))
    ground(e, frame)
    joint(e, "R", 1, frame, a, (0, 0, 0))
    joint(e, "G", 11, frame, g, (0, 25, 0))
    with pytest.raises(AssemblyError) as err:
        export(e)
    text = "；".join(err.value.problems)
    assert "Plain" in text and "材料" in text
    assert "传动“G”" in text and "半径" in text               # 0.7.1：齿轮关节能算了，没填半径照样列出


def test_joint_made_like_the_gui_with_element_references(env):
    """像界面里那样选面 + 顶点建转动副，FreeCAD 自己求解摆好零件；导出的运动副中心在所选顶点、轴沿面法向"""
    e = env
    App = e["App"]
    b1 = box(e, "Fixed", (10, 10, 10), (0, 0, 0), material=False)
    b2 = box(e, "Lid", (10, 10, 2), (40, 50, 60), rot=App.Rotation(15, 25, 35))
    ground(e, b1)
    j = e["jg"].newObject("App::FeaturePython", "Hinge")
    e["JO"].Joint(j, 1)
    new = tuple(int(v) for v in App.Version()[:2]) >= (1, 1)          # 1.1 起界面记的是（零件，[面, 顶点]），1.0 是（装配，[零件.面, 零件.顶点]）

    def ref(b, face, vertex):
        return [b, [face, vertex]] if new else [e["asm"], [f"{b.Name}.{face}", f"{b.Name}.{vertex}"]]

    j.Proxy.setJointConnectors(j, [ref(b1, "Face6", "Vertex7"), ref(b2, "Face5", "Vertex1")])
    model, _ = export(e)
    jt = model["joints"][0]
    assert jt["type"] == "revolute" and jt["body_i"] == "ground" and jt["body_j"] == "Lid"
    assert jt["point_mm"] == pytest.approx([10, 10, 10], abs=1e-6)        # Face6 是顶面、Vertex7 在 (10, 10, 10)
    assert jt["axis"] == pytest.approx([0, 0, 1], abs=1e-9)
    data = run({**model, "analysis": {"type": "dynamic", "end_time_s": 0.05, "output_steps": 5}})
    assert next(v for v in data["verification"] if v["key"] == "constraint_residual")["status"] == "pass"


def gear_joint(e, name, kind, o1, o2, c1, c2, r1, r2):
    """FreeCAD 的齿轮 / 皮带关节：两侧坐标系各在自己齿轮的中心、Z 轴是转轴；Distance、Distance2 是两个半径"""
    App = e["App"]
    j = e["jg"].newObject("App::FeaturePython", name)
    e["JO"].Joint(j, e["JO"].JointTypes.index(kind))
    j.Detach1 = j.Detach2 = True
    j.Reference1 = [e["asm"], [o1.Name + ".", o1.Name + "."]]
    j.Reference2 = [e["asm"], [o2.Name + ".", o2.Name + "."]]
    j.Placement1 = o1.Placement.inverse() * App.Placement(App.Vector(*c1), App.Rotation())
    j.Placement2 = o2.Placement.inverse() * App.Placement(App.Vector(*c2), App.Rotation())
    j.Distance, j.Distance2 = r1, r2
    return j


def test_gears_and_belt_from_assembly(env):
    """0.7.1 细则 V-1：Assembly 工作台的齿轮、皮带关节 → 传动比约束；两级减速总比 6，负载 10 N·m 时输入端 10/6 N·m"""
    e = env
    frame = box(e, "Frame", (10, 10, 10), (-5, -60, -5))
    ground(e, frame)
    a = box(e, "A", (10, 10, 10), (-5, -5, 0))
    b = box(e, "B", (10, 10, 10), (25, -5, 0))
    c = box(e, "C", (10, 10, 10), (65, -5, 0))
    joint(e, "RA", 1, frame, a, (0, 0, 0))
    joint(e, "RB", 1, frame, b, (30, 0, 0))
    joint(e, "RC", 1, frame, c, (70, 0, 0))
    gear_joint(e, "G1", "Gears", a, b, (0, 0, 0), (30, 0, 0), 10, 20)
    gear_joint(e, "G2", "Belt", b, c, (30, 0, 0), (70, 0, 0), 10, 30)
    model, msgs = export(e)
    cp = {x["id"]: x for x in model["couplers"]}
    assert cp["G1"]["ratio"] == pytest.approx(-0.5) and cp["G2"]["ratio"] == pytest.approx(1 / 3)
    assert any("半径 10 / 20" in m for m in msgs)
    model["gravity_mm_s2"] = [0, 0, 0]
    model["motions"] = [{"id": "motor", "joint": "RA", "dof": "rotation", "speed": 600}]
    model["forces"] = [{"id": "load", "type": "torque", "body": "C", "tz_n_m": -10.0}]
    model["analysis"] = {"type": "kinematic", "end_time_s": 0.02, "output_steps": 20}
    eff = run(model)["motions"]["motor"]["effort"]
    assert eff[10] == pytest.approx(-10 / 6, rel=1e-6)          # 第二级皮带同向：输出与输入同向转，负载 −10 折回输入 −10/6


def test_elements_measures_and_gravity_from_the_panel_settings(env):
    """0.7.2（对标 Adams 1.10、1.11、1.14、1.17）：界面里加的弹簧、力、点距离测量进模型；运动副测量自动有；重力方向可选。
    竖直导轨上的滑块（钢块 20×20×10）挂在机架上的弹簧下，k = 1 N/mm：静平衡下沉 δ = m·g / k，弹簧力 = m·g"""
    from freecad_addon.core import mbd_study as ST

    e = env
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, 200))
    ground(e, frame)
    s = box(e, "Slider", (20, 20, 10), (-10, -10, 0))
    joint(e, "Guide", 3, frame, s, (0, 0, 5))                    # Slider 副，轴沿 Z
    e["doc"].recompute()
    m = e["rho"] * 20 * 20 * 10 * 1e-9
    spring = {"id": "spring1", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, 200],
              "body_j": "Slider", "point_j_mm": [0, 0, 10], "stiffness_n_per_mm": 1.0, "free_length_mm": 190.0}
    dist = {"id": "dist1", "type": "point_distance", "body_i": "ground", "point_i_mm": [0, 0, 200],
            "body_j": "Slider", "point_j_mm": [0, 0, 10]}
    model, _ = ST.make_model(e["asm"], [], {"type": "static"}, elements=[spring, dist],
                             gravity_mm_s2=ST.gravity_vector("-z", 9.81))
    assert {x["id"] for x in model["measures"]} >= {"disp_Guide", "vel_Guide", "dist1"}
    assert ST.gravity_vector("-y", 9.81) == [0.0, -9810.0, 0.0] and ST.gravity_vector("none") == [0.0, 0.0, 0.0]
    data = run(model)
    sag = m * 9.81 / 1.0                                                  # mm
    assert data["measures"]["disp_Guide"]["values"][-1] == pytest.approx(-sag, rel=1e-6)
    assert data["measures"]["dist1"]["values"][-1] == pytest.approx(190 + sag, rel=1e-6)
    f = data["force_elements"]["spring1"]["force_n"][-1]
    assert np.linalg.norm(f) == pytest.approx(m * 9.81, rel=1e-6)
    with pytest.raises(Exception, match="不在装配体里"):
        ST.make_model(e["asm"], [], {"type": "static"}, elements=[{**spring, "body_j": "Gone"}])


def test_applied_force_with_function_moves_the_slider(env):
    """界面里加的力（大小写函数、方向沿 −Z）：不计重力，F = STEP(time, 0, 0, 0.1, 10) N 推 m 的滑块，
    0.1 s 后速度 = ∫F/m dt = 10 × 0.05 / m（STEP 三次过渡的平均值是一半）"""
    from freecad_addon.core import mbd_study as ST

    e = env
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, 200))
    ground(e, frame)
    s = box(e, "Slider", (20, 20, 10), (-10, -10, 0))
    joint(e, "Guide", 3, frame, s, (0, 0, 5))
    e["doc"].recompute()
    m = e["rho"] * 20 * 20 * 10 * 1e-9
    force = {"id": "force1", "type": "force", "body": "Slider", "point_mm": [0, 0, 10], "frame": "ground",
             "fx_n": 0.0, "fy_n": 0.0, "fz_n": "(STEP(time, 0, 0, 0.1, 10))*(-1)"}
    model, _ = ST.make_model(e["asm"], [], {"type": "dynamic", "end_time_s": 0.1, "output_steps": 20,
                                            "rtol": 1e-10, "atol": 1e-12}, elements=[force], gravity_mm_s2=ST.gravity_vector("none"))
    data = run(model)
    v = data["measures"]["vel_Guide"]["values"][-1]                     # mm/s
    assert abs(v) == pytest.approx(10 * 0.05 / m * 1000, rel=1e-6)
    assert np.linalg.norm(data["force_elements"]["force1"]["force_n"][-1]) == pytest.approx(10, rel=1e-9)


def test_element_dialog_texts_follow_the_interface_language(env, monkeypatch):
    """0.7.2 录屏发现：力元表、函数编辑器的说明在中文界面里显示成英文（误用了固定译英文的 t）。按界面语言走"""
    from freecad_addon.gui import mbd_elements as ME

    e = {"id": "dist1", "type": "point_distance", "body_i": "ground", "point_i_mm": [0, 0, 0],
         "body_j": "Punch", "point_j_mm": [1, 2, 3]}
    monkeypatch.setenv("FAP_LANG", "zh")
    assert ME.describe(e)[0] == "测量：点距离"
    monkeypatch.setenv("FAP_LANG", "en")
    assert ME.describe(e)[0] == "Measure: point distance"


def _hanging(e):
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, 200))
    ground(e, frame)
    s = box(e, "Slider", (20, 20, 10), (-10, -10, 0))
    joint(e, "Guide", 3, frame, s, (0, 0, 5))
    e["doc"].recompute()
    return frame, s


def test_elements_are_document_objects_saved_in_the_file(env, tmp_path):
    """0.7.2 补（对标 Adams 模型树 1.19，12-03 Eddie）：界面里加的弹簧、力、测量和分析设置是文档对象——存进 FCStd，
    关掉再打开还在，算出来和没存之前一样（弹簧挂块静下沉 = m·g / k）"""
    from freecad_addon.core import mbd_study as ST
    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_pick as MP

    e = env
    App = e["App"]
    _hanging(e)
    model, _ = ST.make_model(e["asm"], [], {"type": "static"})
    spring = {"id": "spring1", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, 200],
              "body_j": "Slider", "point_j_mm": [0, 0, 10], "stiffness_n_per_mm": 1.0, "damping_n_s_per_mm": 0.0,
              "free_length_mm": 190.0, "preload_n": 0.0}
    dist = {"id": "dist1", "type": "point_distance", "body_i": "ground", "point_i_mm": [0, 0, 200],
            "body_j": "Slider", "point_j_mm": [0, 0, 10]}
    force = {"id": "force1", "type": "force", "body": "Slider", "point_mm": [0, 0, 10], "frame": "ground",
             "fx_n": 0.0, "fy_n": 0.0, "fz_n": "(STEP(time, 0, 0, 0.1, 10))*(-1)"}
    st = MD.get_study(e["asm"])
    for x in (spring, dist, force):
        MD.add_element(st, x, model)
    with pytest.raises(ValueError, match="已经有"):
        MD.add_element(st, spring, model)
    MD.save_settings(st, [{"joint": "Guide", "kind": "load", "value": 2.0}],
                     {"type": "static", "end_time_s": 2.0, "output_steps": 50, "integrator": "Radau", "rtol": 1e-9,
                      "max_step_s": 0.002}, "-z", 9.81, {})
    e["doc"].recompute()
    assert all(not o.Shape.isNull() for o in MD.elements(st))          # 视图里有弹簧螺旋线、力箭头、测量线
    path = str(tmp_path / "hang.FCStd")
    e["doc"].saveAs(path)
    App.closeDocument(e["doc"].Name)
    doc = App.openDocument(path)
    e["doc"] = doc
    asm = doc.getObject("Assembly")
    st = MD.find_study(asm)
    assert st is not None and [o.ElementId for o in MD.elements(st)] == ["spring1", "dist1", "force1"]
    s = MD.settings(st)
    assert s["drives"] == [{"joint": "Guide", "kind": "load", "value": 2.0}] and s["end_time_s"] == 2.0
    assert (s["integrator"], s["rtol"], s["atol"], s["max_step_s"]) == ("Radau", 1e-9, 0.0, 0.002)   # 0.7.3 求解器设置
    assert s["hht_alpha"] is None                                                                    # 没填 α = 用缺省
    MD.save_settings(st, [], {"type": "dynamic", "end_time_s": 1.0, "integrator": "HHT", "hht_alpha": -0.3}, "-z", 9.81)
    assert MD.settings(st)["hht_alpha"] == -0.3                                                      # 0.7.6 第十一节②
    MD.save_settings(st, [], {"type": "dynamic", "end_time_s": 1.0, "integrator": "HHT", "hht_alpha": 0.0}, "-z", 9.81)
    assert MD.settings(st)["hht_alpha"] == 0.0                                                       # 0 是有效值，不当“没填”
    model, _ = ST.make_model(asm, [], {"type": "static"})
    els = MD.to_elements(st, model, MP.grounded_members(asm))
    got = {x["id"]: x for x in els}
    assert set(got) == {"spring1", "dist1", "dist1_rate", "force1"}
    assert got["spring1"]["point_j_mm"] == pytest.approx([0, 0, 10]) and got["spring1"]["body_j"] == "Slider"
    assert got["force1"]["fz_n"] == "(STEP(time, 0, 0, 0.1, 10))*(-1)"
    model, _ = ST.make_model(asm, [], {"type": "static"}, elements=[got["spring1"], got["dist1"]],
                             gravity_mm_s2=ST.gravity_vector("-z", 9.81))
    data = run(model)
    m = e["rho"] * 20 * 20 * 10 * 1e-9
    assert data["measures"]["disp_Guide"]["values"][-1] == pytest.approx(-m * 9.81, rel=1e-6)


def test_element_points_follow_the_part_and_inactive_elements_are_left_out(env):
    """点存成零件坐标：零件挪了，点跟着走；“参加计算”去掉勾的元素不进模型（对标 Adams 停用）"""
    from freecad_addon.core import mbd_study as ST
    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_pick as MP

    e = env
    App = e["App"]
    _, s = _hanging(e)
    model, _ = ST.make_model(e["asm"], [], {"type": "static"})
    st = MD.get_study(e["asm"])
    o = MD.add_element(st, {"id": "dist1", "type": "point_distance", "body_i": "ground", "point_i_mm": [0, 0, 200],
                            "body_j": "Slider", "point_j_mm": [0, 0, 10]}, model)
    s.Placement = App.Placement(App.Vector(0, 0, 30), App.Rotation()).multiply(s.Placement)
    pi, pj = MD.points(o)
    assert list(pj) == pytest.approx([0, 0, 40]) and list(pi) == pytest.approx([0, 0, 200])
    o.Active = False
    assert MD.to_elements(st, model, MP.grounded_members(e["asm"])) == []


def test_solid_contact_between_two_parts_from_the_document(env, tmp_path):
    """0.7.2 补（对标 Adams 1.13，ADR-0170）：模型树里的接触对象 = 两个零件三角化成实体接触。
    滑块（底面 20×20）沿导轨被驱动往下压到固定的砧块上：底面四个角各压进 δ，e = 1、不计阻尼时接触力 = 4·k·δ；
    存盘重开后接触对象还在，结果一样"""
    from freecad_addon.core import mbd_study as ST
    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_pick as MP

    e = env
    App = e["App"]
    _, slider = _hanging(e)
    anvil = box(e, "Anvil", (60, 60, 20), (-30, -30, -21))           # 上表面 z = −1：滑块底面离它 1 mm
    ground(e, anvil)
    e["doc"].recompute()
    k = 50.0
    model, _ = ST.make_model(e["asm"], [], {"type": "kinematic"})
    st = MD.get_study(e["asm"])
    MD.add_element(st, {"id": "contact1", "type": "contact", "part_i": anvil, "part_j": slider, "stiffness_n_per_mm": k,
                        "exponent": 1.0, "damping_n_s_per_mm": 0.0, "penetration_mm": 0.1}, model)
    path = str(tmp_path / "contact.FCStd")
    e["doc"].saveAs(path)
    App.closeDocument(e["doc"].Name)
    e["doc"] = App.openDocument(path)
    asm = e["doc"].getObject("Assembly")
    st = MD.find_study(asm)
    model, _ = ST.make_model(asm, [], {"type": "kinematic"})
    els = MD.to_elements(st, model, MP.grounded_members(asm))
    assert [x["type"] for x in els] == ["contact"] and {g["body"] for g in els[0]["geometries"]} == {"ground", "Slider"}
    model, _ = ST.make_model(asm, [{"joint": "Guide", "kind": "function", "value": "-3*time"}],
                             {"type": "kinematic", "end_time_s": 1.0, "output_steps": 10}, elements=els,
                             gravity_mm_s2=ST.gravity_vector("none"))
    data = run(model)
    c = data["contacts"]["contact1"]
    assert c["normal_force_n"][-1] == pytest.approx(4 * k * 2.0, rel=1e-6)     # 走了 3 mm，压进 2 mm
    assert c["normal_force_n"][3] == 0.0                                          # 0.3 s 时离砧块还有 0.1 mm
    pts = c["contact_points"][-1]                                                 # 力作用点 = 角点（−3）与砧块表面（−1）的中点
    assert len(pts) == 4 and all(p[2] == pytest.approx(-2.0) and p[3] == pytest.approx(k * 2.0) for p in pts)


def test_load_drive_takes_a_function_like_a_motor_curve(env):
    """0.7.3（对标 Adams 运动副上的 SFORCE）：负载可以写函数——电机特性 T = T₀(1 − n/n₀)。
    单个曲柄绕 J1 转：I·ω′ = T₀(1 − ω/ω₀) → ω(t) = ω₀(1 − e^(−t/τ))，τ = I·ω₀ / T₀"""
    from freecad_addon.core import mbd_study as ST

    e = env
    frame = box(e, "Frame", (20, 20, 20), (-60, -60, -10), material=False)
    box(e, "Crank", (100, 10, 10), (0, -5, -5))
    ground(e, frame)
    joint(e, "J1", 1, frame, e["doc"].getObject("Crank"), (0, 0, 0))
    e["doc"].recompute()
    drives = [{"joint": "J1", "kind": "load", "value": "0.02*(1 - speed_J1/360)"}]
    model, _ = ST.make_model(e["asm"], drives, {"type": "dynamic", "end_time_s": 1.0, "output_steps": 50},
                             gravity_mm_s2=[0, 0, 0])
    load = next(f for f in model["forces"] if f["id"] == "load_J1")
    assert load["tz_n_m"] == "(0.02*(1 - speed_J1/360))" and load["tx_n_m"] == 0.0
    data = run(model)
    b = next(x for x in model["bodies"] if x["id"] == "Crank")
    i_o = b["inertia_kg_m2"]["izz"] + b["mass_kg"] * (b["cm_mm"][0] ** 2 + b["cm_mm"][1] ** 2) * 1e-6
    w0 = math.radians(360)
    tau = i_o * w0 / 0.02
    t = np.array(data["times_s"])
    w = np.radians(data["measures"]["speed_J1"]["values"])
    assert w == pytest.approx(w0 * (1 - np.exp(-t / tau)), rel=1e-5, abs=1e-6)
    assert ST._load_component(2.0, -1.0) == -2.0 and ST._load_component("time", 0.0) == 0.0


def test_joint_load_between_two_moving_parts_acts_on_both(env):
    """负载加在两个运动零件之间的运动副上（同 Adams SFORCE）：作用—反作用。曲柄绕 J1、连杆绕 J2，J2 上加力矩，
    无重力：J1 绕轴方向不传力矩，整个系统绕 J1 轴的角动量保持 0"""
    from freecad_addon.core import mbd_study as ST

    e = env
    frame = box(e, "Frame", (20, 20, 20), (-60, -60, -10), material=False)
    crank = box(e, "Crank", (100, 10, 10), (0, -5, -5))
    rod = box(e, "Rod", (200, 10, 10), (100, -5, -5))
    ground(e, frame)
    joint(e, "J1", 1, frame, crank, (0, 0, 0))
    joint(e, "J2", 1, crank, rod, (100, 0, 0))
    e["doc"].recompute()
    drives = [{"joint": "J2", "kind": "load", "value": "0.5*STEP(time, 0, 0, 0.2, 1)"}]
    model, _ = ST.make_model(e["asm"], drives, {"type": "dynamic", "end_time_s": 0.5, "output_steps": 50},
                             gravity_mm_s2=[0, 0, 0])
    loads = {f["id"]: f for f in model["forces"]}
    assert loads["load_J2"]["body"] == "Rod" and loads["load_J2_r"]["body"] == "Crank"
    assert loads["load_J2_r"]["tz_n_m"] == "-((0.5*STEP(time, 0, 0, 0.2, 1)))"
    data = run(model)
    bodies = {b["id"]: b for b in model["bodies"]}
    L = np.zeros(len(data["times_s"]))
    for bid, b in bodies.items():
        r = np.array(data["bodies"][bid]["cm_mm"]) * 1e-3
        v = np.array(data["bodies"][bid]["v_mm_s"]) * 1e-3
        w = np.radians(np.array(data["bodies"][bid]["w_deg_s"]))[:, 2]
        L += b["mass_kg"] * (r[:, 0] * v[:, 1] - r[:, 1] * v[:, 0]) + b["inertia_kg_m2"]["izz"] * w
    w_rod = np.radians(np.array(data["bodies"]["Rod"]["w_deg_s"]))[:, 2]
    assert abs(w_rod[-1]) > 1.0                       # 真的转起来了
    assert np.abs(L).max() < 1e-6 * np.abs(bodies["Rod"]["inertia_kg_m2"]["izz"] * w_rod).max() + 1e-12

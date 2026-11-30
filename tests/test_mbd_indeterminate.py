"""《多体动力学》书第 8 章线索第 18、81 条（问渠 CAD 0.5 细则 A1-2）：反力不唯一按方向说清楚。

验证题：两个合页挂一扇门（10 kg、质心离轴 400 mm、合页相距 1 m、重力沿轴向下）写成两个球铰时，只有竖直力（z）的分配不唯一；
写成两个转动副时报“同一对构件之间有几个运动副”并给更合适的写法；平面四杆（转动副轴线都平行）的冗余全在平面外。
英文界面整段没有中文。"""
import re

from analysis.mbd.dae.run import run_model
from assist.i18n import t_block


def _door(kind):
    jt = [{"id": f"H{k + 1}", "type": kind, "body_i": "ground", "body_j": "door", "point_mm": [0, 0, z]}
          for k, z in enumerate((0.0, 1000.0))]
    for x in jt:
        if kind == "revolute":
            x["axis"] = [0, 0, 1]
    mot = [{"id": "m1", "joint": "H1", "dof": "rotation", "function": "0"}] if kind == "revolute" else []
    m = {"format": "mbd-model/1", "name": "两合页门", "gravity_mm_s2": [0, 0, -9810],
         "bodies": [{"id": "door", "mass_kg": 10.0, "cm_mm": [400, 0, 500], "inertia_kg_m2": {"ixx": 1.0, "iyy": 1.0, "izz": 1.0}}],
         "joints": jt, "motions": mot, "analysis": {"type": "kinematic" if mot else "static", "end_time_s": 0.01, "output_steps": 1}}
    if not mot:
        m["forces"] = [{"id": "k", "type": "rotational_spring_damper", "body_i": "ground", "body_j": "door", "axis": [0, 0, 1],
                        "stiffness_n_m_per_deg": 0.01}]
    return run_model(m)


def _no_cjk(msgs):
    assert not re.search(r"[一-鿿]", t_block("\n".join(msgs), "en"))


def test_door_spherical_vertical_only():
    data, msgs = _door("spherical")
    assert data["joints"]["H1"]["indeterminate"] == ["Fz"]
    assert data["joints"]["H2"]["indeterminate"] == ["Fz"]
    assert any(m.startswith("反力不唯一的方向") and "沿 z（竖直） 的力" in m for m in msgs), msgs
    _no_cjk(msgs)


def test_door_two_revolutes_hint():
    data, msgs = _door("revolute")
    assert set(data["joints"]["H1"]["indeterminate"]) == {"Fx", "Fy", "Fz", "Tx", "Ty"}
    assert any(m.startswith("同一对构件之间有几个运动副") for m in msgs), msgs
    _no_cjk(msgs)


def test_planar_fourbar_out_of_plane():
    def body(b, c):
        return {"id": b, "mass_kg": 0.2, "cm_mm": c, "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}}

    def rev(j, a, b, p):
        return {"id": j, "type": "revolute", "body_i": a, "body_j": b, "point_mm": p, "axis": [0, 0, 1]}

    m = {"format": "mbd-model/1", "name": "四杆", "gravity_mm_s2": [0, 0, 0],
         "bodies": [body("c", [0, 20, 0]), body("k", [50, 50, 0]), body("r", [100, 30, 0])],
         "joints": [rev("R1", "ground", "c", [0, 0, 0]), rev("R2", "c", "k", [0, 40, 0]), rev("R3", "k", "r", [100, 60, 0]),
                    rev("R4", "ground", "r", [100, 0, 0])],
         "motions": [{"id": "m", "joint": "R1", "dof": "rotation", "speed": 10}],
         "analysis": {"type": "kinematic", "end_time_s": 0.1, "output_steps": 2}}
    data, msgs = run_model(m)
    for j in ("R1", "R2", "R3", "R4"):
        assert data["joints"][j]["indeterminate"] == ["Fz", "Tx", "Ty"]
    assert any(m_.startswith("3 组全在平面外") for m_ in msgs), msgs
    _no_cjk(msgs)

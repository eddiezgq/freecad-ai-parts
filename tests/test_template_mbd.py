"""开源整机模板 → 多体模型（问渠 CAD 0.7.3 工业演示）：与 MuJoCo 算同一台机器人交叉对比。不联网（模型写在测试里）。

小臂模型仿 WidowX 250 的写法：连杆带 <inertial>（主惯量 + 主轴四元数，不在关节上）、关节轴不同方向、
夹爪两指滑动关节 + <equality><joint> 反向联动、底座没有关节（算地面）。"""

import numpy as np
import pytest

mujoco = pytest.importorskip("mujoco")

XML = """<mujoco model="mini_arm"><compiler angle="radian" autolimits="true"/>
<worldbody><body name="base"><inertial pos="0 0 0.02" mass="1" diaginertia="0.002 0.002 0.001"/>
 <geom type="box" size="0.05 0.05 0.02" pos="0 0 0.02"/>
 <body name="turret" pos="0 0 0.07"><joint name="waist" axis="0 0 1"/>
  <inertial pos="0.003 0.001 0.01" quat="0.9 0.1 0.3 0.2" mass="0.4" diaginertia="6e-4 5e-4 3e-4"/>
  <geom type="cylinder" size="0.03 0.02"/>
  <body name="upper" pos="0 0 0.04"><joint name="shoulder" axis="0 1 0"/>
   <inertial pos="0.02 0.002 0.12" quat="0.7 0.05 -0.05 0.7" mass="0.43" diaginertia="0.0036 0.0034 0.0004"/>
   <geom type="capsule" fromto="0 0 0 0.05 0 0.25" size="0.02"/>
   <body name="fore" pos="0.05 0 0.25"><joint name="elbow" axis="0 1 0"/>
    <inertial pos="0.1 0.001 0" quat="0.5 0.5 -0.5 0.5" mass="0.25" diaginertia="0.0009 0.0009 4e-5"/>
    <geom type="capsule" fromto="0 0 0 0.2 0 0" size="0.015"/>
    <body name="hand" pos="0.2 0 0"><joint name="roll" axis="1 0 0"/>
     <inertial pos="0.03 0 0.01" quat="0.6 0.4 0.6 0.35" mass="0.11" diaginertia="3e-4 2.9e-4 2.8e-4"/>
     <geom type="box" size="0.03 0.03 0.01"/>
     <body name="lf" pos="0.06 0 0"><joint name="lf" type="slide" axis="0 1 0"/>
      <inertial pos="0.014 0 0" quat="0.7 0.7 -0.05 -0.05" mass="0.016" diaginertia="4.8e-6 3.7e-6 1.5e-6"/>
      <geom type="box" size="0.01 0.003 0.01"/></body>
     <body name="rf" pos="0.06 0 0"><joint name="rf" type="slide" axis="0 1 0"/>
      <inertial pos="0.014 0 0" quat="0.7 0.7 0.05 0.05" mass="0.016" diaginertia="4.8e-6 3.7e-6 1.5e-6"/>
      <geom type="box" size="0.01 0.003 0.01"/></body>
 </body></body></body></body></body></worldbody>
<equality><joint joint1="lf" joint2="rf" polycoef="0 -1 0 0 0"/></equality>
<keyframe><key name="home" qpos="0.3 -0.9 1.1 0.2 0.02 -0.02"/></keyframe></mujoco>"""


@pytest.fixture
def tm(tmp_path):
    from freecad_addon.core.template_model import TemplateModel

    p = tmp_path / "mini_arm.xml"
    p.write_text(XML)
    return TemplateModel(p)


def test_links_joints_and_coupler_from_the_mjcf(tm):
    from freecad_addon.core import template_mbd as TM

    lk = TM.links(tm)
    assert [b["id"] for b in lk["bodies"]] == ["turret", "upper", "fore", "hand", "lf", "rf"]
    assert lk["ground_bodies"] == [1]                                        # 底座没有关节：算地面
    j = {x["id"]: x for x in lk["joints"]}
    assert j["waist"]["body_i"] == "ground" and j["lf"]["type"] == "translational"
    assert j["waist"]["point_mm"] == pytest.approx([0, 0, 70]) and j["waist"]["axis"] == pytest.approx([0, 0, 1])
    assert lk["couplers"] == [{"id": "eq_lf", "joint_i": "rf", "joint_j": "lf", "ratio": -1.0}]
    up = next(b for b in lk["bodies"] if b["id"] == "upper")
    I = up["inertia_kg_m2"]
    assert I["ixx"] + I["iyy"] + I["izz"] == pytest.approx(0.0036 + 0.0034 + 0.0004)    # 迹不随坐标轴变
    assert abs(I["ixy"]) + abs(I["ixz"]) + abs(I["iyz"]) > 1e-6                          # 主轴不和地面轴平行


def test_passive_motion_matches_mujoco(tm):
    """只受重力从初始姿态落下 0.3 s：关掉 MuJoCo 的等式约束（它是软约束）后各关节差 < 1e-8°"""
    from analysis.mbd.dae import run as R
    from freecad_addon.core import template_mbd as TM

    T = 0.3
    mdl = TM.model(tm, analysis={"type": "dynamic", "end_time_s": T, "output_steps": 30, "integrator": "DOP853",
                                 "rtol": 1e-10, "atol": 1e-12})
    mdl.pop("couplers")
    d, _ = R.run_model(mdl)
    assert all(v["status"] == "pass" for v in d["verification"]), d["verification"]
    ts, qs = TM.mujoco_passive(tm, np.array(tm.qpos), T, dt=1e-5, every=1, equality=False)
    t = np.array(d["times_s"])
    swing = 0.0
    for j in tm.joints:
        key = ("angle_" if j.kind == "hinge" else "disp_") + TM.safe_id(j.name)
        ours = np.array(d["measures"][key]["values"])
        mj = np.interp(t, ts, qs[:, j.qpos])
        mj = np.degrees(mj - mj[0]) if j.kind == "hinge" else (mj - mj[0]) * 1000
        assert np.abs((ours - ours[0]) - mj).max() < 1e-8, j.name
        swing = max(swing, abs(mj[-1]))
    assert swing > 20                                     # 确实摆起来了（不是都不动才对上）


def test_coupled_fingers_move_together(tm):
    from analysis.mbd.dae import run as R
    from freecad_addon.core import template_mbd as TM

    d, _ = R.run_model(TM.model(tm, analysis={"type": "dynamic", "end_time_s": 0.2, "output_steps": 20}))
    lf, rf = (np.array(d["measures"][k]["values"]) for k in ("disp_lf", "disp_rf"))
    assert (lf - lf[0]) == pytest.approx(-(rf - rf[0]), abs=1e-6)

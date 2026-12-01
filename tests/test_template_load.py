"""模板关节的力矩需求（ADR-0142 第 9 节二、三）：MuJoCo 按模型明写的质量算重力力矩，与教材公式对照；缺数据为 unknown。

标准题：水平伸直的两连杆，肩关节重力力矩 τ = g·(m₁·l₁ + m₂·(L₁ + l₂))，末端负载 m 再加 g·m·(L₁ + L₂)
（l₁、l₂ 是各连杆质心到自己关节的距离，L₁、L₂ 是连杆长）。不联网。
"""

from __future__ import annotations

import pytest

ARM2 = """<mujoco><compiler angle="degree"/>
<option gravity="0 0 -9.81"/>
<worldbody>
  <body name="base"><inertial pos="0 0 0" mass="3" diaginertia="0.01 0.01 0.01"/><geom type="box" size=".05 .05 .02"/>
    <body name="link1" pos="0 0 0.02">
      <joint name="shoulder" type="hinge" axis="0 1 0" range="-90 90"/>
      <inertial pos="0.1 0 0" mass="2" diaginertia="0.001 0.01 0.01"/>
      <geom type="capsule" fromto="0 0 0 0.25 0 0" size="0.02"/>
      <body name="link2" pos="0.25 0 0">
        <joint name="elbow" type="hinge" axis="0 1 0" range="-120 120"/>
        <inertial pos="0.08 0 0" mass="1" diaginertia="0.001 0.005 0.005"/>
        <geom type="cylinder" fromto="0 0 0 0.2 0 0" size="0.015"/>
        <body name="tip" pos="0.2 0 0"/>
      </body>
    </body>
  </body>
</worldbody>
<actuator><motor joint="shoulder" forcerange="-35 35" forcelimited="true"/></actuator>
<keyframe><key name="home" qpos="-1.5707963267948966 0"/></keyframe>
</mujoco>"""
G, M1, L1C, M2, L1, L2C, L2 = 9.81, 2.0, 0.10, 1.0, 0.25, 0.08, 0.20
SHOULDER = G * (M1 * L1C + M2 * (L1 + L2C))           # 5.1993 N·m


def _model(tmp_path, text=ARM2):
    pytest.importorskip("mujoco")
    from freecad_addon.core.template_model import TemplateModel

    p = tmp_path / "arm2.xml"
    p.write_text(text, encoding="utf-8")
    return TemplateModel(p)


def _comp(stall, rated=None):
    params = {"stall_torque_nm": {"value": stall}, "no_load_speed_rpm": {"value": 30.0}}
    if rated is not None:
        params["rated_torque_nm"] = {"value": rated}
    return {"id": f"smart_actuator.test.s{stall}", "category": "smart_actuator", "params": params}


def test_worst_pose_is_horizontal_and_matches_the_textbook_formula(tmp_path):
    from freecad_addon.core import template_load as L

    m = _model(tmp_path)
    n = L.need(m, "shoulder")
    assert n.peak_nm == pytest.approx(SHOULDER, rel=1e-9)
    assert n.worst == pytest.approx({"shoulder": 0.0, "elbow": 0.0}, abs=1e-9)     # 伸直水平那一组
    assert n.cont_nm == pytest.approx(0.0, abs=1e-9)                                # 初始姿态竖直朝上（关键帧 −90°）：没有力臂
    m.set({"shoulder": 0.0, "elbow": 0.0})
    assert L.need(m, "shoulder").cont_nm == pytest.approx(SHOULDER, rel=1e-9)
    assert L.need(m, "elbow").peak_nm == pytest.approx(G * M2 * L2C, rel=1e-9)
    assert n.forcerange_nm == 35.0 and "只作参考" in L.describe(n)                  # 模型写的上限只列出
    assert L.chain(m, "elbow") == ["shoulder", "elbow"]


def test_payload_adds_g_m_times_the_reach(tmp_path):
    from freecad_addon.core import template_load as L

    n = L.need(_model(tmp_path), "shoulder", payload_kg=0.5)
    assert n.peak_nm == pytest.approx(SHOULDER + G * 0.5 * (L1 + L2), rel=1e-9)
    assert "末端负载 0.5 kg" in L.describe(n)


def test_verdict_follows_the_actuator(tmp_path):
    from freecad_addon.core import template_load as L

    n = L.need(_model(tmp_path), "shoulder")
    small, big = L.judge(n, _comp(4.1)), L.judge(n, _comp(10.6))
    s1 = {r["component"]: next(c for c in r["checks"] if c["check"] == "S1") for r in (small, big)}
    assert small["overall"] == "fail" and s1[small["component"]]["status"] == "fail"
    assert s1[big["component"]]["status"] == "pass"
    assert s1[big["component"]]["measured"] == pytest.approx(SHOULDER * 1.2)       # 峰值 × 默认安全系数 1.2
    assert big["overall"] == "unknown"                                             # 连续额定、转速没给 → 不判通过
    full = L.judge(n, _comp(10.6, rated=7.0), speed_rpm=10.0)
    assert full["overall"] == "pass" and L.NOTE == full["note"]


def test_missing_inertial_downstream_gives_unknown_not_pass(tmp_path):
    from freecad_addon.core import template_load as L

    text = ARM2.replace('<inertial pos="0.08 0 0" mass="1" diaginertia="0.001 0.005 0.005"/>', "")
    m = _model(tmp_path, text)
    n = L.need(m, "shoulder")
    assert n.peak_nm is None and "link2" in n.reason
    r = L.judge(n, _comp(100.0, rated=100.0), speed_rpm=1.0)
    assert r["overall"] != "pass" and "不知道" in r["note"]
    # 上游没写质量不影响：底座在被换关节的上游
    m2 = _model(tmp_path, ARM2.replace('<inertial pos="0 0 0" mass="3" diaginertia="0.01 0.01 0.01"/>', ""))
    assert L.need(m2, "shoulder").peak_nm == pytest.approx(SHOULDER, rel=1e-9)


def test_floating_base_is_unknown(tmp_path):
    from freecad_addon.core import template_load as L

    text = ARM2.replace('<body name="base">', '<body name="base"><freejoint/>').replace(
        '<keyframe><key name="home" qpos="-1.5707963267948966 0"/></keyframe>', "")
    n = L.need(_model(tmp_path, text), "shoulder")
    assert n.peak_nm is None and "浮动底座" in n.reason

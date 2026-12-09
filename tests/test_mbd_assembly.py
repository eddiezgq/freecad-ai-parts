"""装配体中性描述 → 多体模型（ADR-0097 D5a）：纯 Python 部分。FreeCAD 部分见 test_fc_mbd_assembly.py。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.mbd import assembly as A

RHO = 7850.0


def cube_solid(c, a=10.0, label="s", rho=RHO, material="Steel"):
    I = (a ** 3) * (2 * a * a) / 12                    # 单位密度立方体对质心：V·(a²+a²)/12
    return {"label": label, "volume_mm3": a ** 3, "cm_mm": list(c), "inertia_unit_mm5": np.diag([I, I, I]).tolist(),
            "material": material, "density_kg_m3": rho}


def frame(o, z=(0, 0, 1)):
    return {"origin_mm": list(o), "z": list(z), "x": [1, 0, 0]}


def asm(parts, joints):
    return {"name": "t", "parts": [{"id": "Frame", "label": "机架", "grounded": True, "solids": []}] + parts, "joints": joints}


def test_two_solids_combine_with_parallel_axis():
    p = {"id": "P", "label": "两块", "solids": [cube_solid((0, 0, 0)), cube_solid((20, 0, 0))]}
    m, c, I, pr = A.mass_properties(p)
    m1 = RHO * 1e-6
    assert not pr and m == pytest.approx(2 * m1)
    assert c == pytest.approx([10, 0, 0])
    i0 = m1 * (2 * 1e-4) / 12
    d2 = (10e-3) ** 2
    assert I[0, 0] == pytest.approx(2 * i0, rel=1e-12)
    assert I[1, 1] == pytest.approx(2 * (i0 + m1 * d2), rel=1e-12)
    assert I[2, 2] == pytest.approx(2 * (i0 + m1 * d2), rel=1e-12)


def test_mass_override_scales_inertia():
    p = {"id": "P", "solids": [cube_solid((0, 0, 0))], "mass_kg": 1.0}
    m, _, I, _ = A.mass_properties(p)
    assert m == 1.0
    assert I[0, 0] == pytest.approx(1.0 * 2e-4 / 12, rel=1e-12)


def test_model_from_description_maps_joints_and_names():
    model, msgs = A.to_model(asm(
        [{"id": "Crank", "label": "曲柄", "solids": [cube_solid((50, 0, 0))]},
         {"id": "Slider 1", "label": "滑块", "solids": [cube_solid((200, 0, 0))]}],
        [{"id": "Joint", "type": "Revolute", "part1": "Frame", "part2": "Crank", "frame1": frame((0, 0, 0)), "frame2": frame((0, 0, 0))},
         {"id": "Joint001", "type": "Slider", "part1": "Frame", "part2": "Slider 1",
          "frame1": frame((150, 0, 0), (1, 0, 0)), "frame2": frame((200, 0, 0), (1, 0, 0))}]))
    assert [b["id"] for b in model["bodies"]] == ["Crank", "Slider_1"]
    assert model["bodies"][0]["name"] == "曲柄"
    j = {x["id"]: x for x in model["joints"]}
    assert j["Joint"]["type"] == "revolute" and j["Joint"]["body_i"] == "ground" and j["Joint"]["axis"] == [0, 0, 1]
    assert j["Joint001"]["type"] == "translational" and j["Joint001"]["body_j"] == "Slider_1"
    assert any("重力" in m for m in msgs)
    from kb.validation import errors
    assert not errors("mbd-model.schema.json", model)


def test_all_problems_listed_together():
    with pytest.raises(A.AssemblyError) as e:
        A.to_model(asm(
            [{"id": "NoMat", "label": "没材料", "solids": [cube_solid((0, 0, 0), material="Default")]},
             {"id": "Gear", "label": "齿轮", "solids": [cube_solid((0, 0, 0))]}],
            [{"id": "G", "label": "齿轮副", "type": "Gears", "part1": "Frame", "part2": "Gear", "frame1": frame((0, 0, 0)),
              "frame2": frame((0, 0, 0))},
             {"id": "R", "label": "没解好", "type": "Revolute", "part1": "Frame", "part2": "Gear", "frame1": frame((0, 0, 0)),
              "frame2": frame((5, 0, 0))}]))
    probs = e.value.problems
    assert any("没材料" in p and "材料" in p for p in probs)
    assert any("齿轮副" in p and "半径" in p for p in probs)          # 0.7.1：齿轮关节能算了，缺半径照样列出
    assert any("没解好" in p and "求解装配" in p for p in probs)


def test_no_grounded_part_is_an_error():
    with pytest.raises(A.AssemblyError, match="固定"):
        A.to_model({"parts": [{"id": "P", "solids": [cube_solid((0, 0, 0))]}], "joints": []})


# ---------------------------------------------------------------- 0.7.1 细则 V-1：装配体里的齿轮、皮带、丝杠
def gear_asm(kind2="Gears", flip_b=False, fixed_gear=False):
    """两级减速：A（r 10）→ B（r 20，同轴小齿轮 r 10）→ C（r 30），总比 6。B 的转动副轴可以反着写（−Z）；C 的齿轮可以是经固定副挂在轴上的单独零件"""
    parts = [{"id": k, "label": k, "solids": [cube_solid((x, 0, 0))]} for k, x in (("A", 0), ("B", 30), ("C", 70))]
    js = [{"id": "RA", "type": "Revolute", "part1": "Frame", "part2": "A", "frame1": frame((0, 0, 0)), "frame2": frame((0, 0, 0))},
          {"id": "RB", "type": "Revolute", "part1": "Frame", "part2": "B",
           "frame1": frame((30, 0, 0), (0, 0, -1) if flip_b else (0, 0, 1)), "frame2": frame((30, 0, 0), (0, 0, -1) if flip_b else (0, 0, 1))},
          {"id": "RC", "type": "Revolute", "part1": "Frame", "part2": "C", "frame1": frame((70, 0, 0)), "frame2": frame((70, 0, 0))},
          {"id": "G1", "label": "第一级", "type": "Gears", "part1": "A", "part2": "B", "frame1": frame((0, 0, 0)), "frame2": frame((30, 0, 0)),
           "distance_mm": 10, "distance2_mm": 20},
          {"id": "G2", "label": "第二级", "type": kind2, "part1": "B", "part2": "CG" if fixed_gear else "C",
           "frame1": frame((30, 0, 0)), "frame2": frame((70, 0, 0)), "distance_mm": 10, "distance2_mm": 30}]
    if fixed_gear:
        parts.append({"id": "CG", "label": "大齿轮", "solids": [cube_solid((70, 0, 5))]})
        js.append({"id": "FC", "type": "Fixed", "part1": "C", "part2": "CG", "frame1": frame((70, 0, 5)), "frame2": frame((70, 0, 5))})
    return asm(parts, js)


def _input_torque(model, eta=None):
    from analysis.mbd.dae.run import run_model

    m = dict(model)
    if eta:
        m["couplers"] = [{**c, "efficiency": eta} for c in model["couplers"]]
    m["gravity_mm_s2"] = [0, 0, 0]
    m["motions"] = [{"id": "motor", "joint": "RA", "dof": "rotation", "speed": 1500}]
    out = "CG" if any(b["id"] == "CG" for b in m["bodies"]) else "C"
    m["forces"] = [{"id": "load", "type": "torque", "body": out, "tz_n_m": -10.0}]
    m["analysis"] = {"type": "kinematic", "end_time_s": 0.02, "output_steps": 20}
    d, _ = run_model(m)
    e = d["motions"]["motor"]["effort"]
    return e[len(e) // 2]


def test_two_stage_gears_become_couplers_and_match_hand_calc():
    from kb.validation import errors

    model, msgs = A.to_model(gear_asm())
    assert not errors("mbd-model.schema.json", model)
    c = {x["id"]: x for x in model["couplers"]}
    assert c["G1"]["joint_i"] == "RA" and c["G1"]["joint_j"] == "RB" and c["G1"]["ratio"] == pytest.approx(-0.5)
    assert c["G2"]["ratio"] == pytest.approx(-1 / 3) and any("第二级" in m and "半径 10 / 30" in m for m in msgs)
    assert _input_torque(model) == pytest.approx(10 / 6, rel=1e-6)                      # 总比 6，负载 10 N·m
    assert _input_torque(model, 0.97) == pytest.approx(10 / 6 / 0.97 ** 2, rel=1e-6)    # 两级效率连乘


def test_belt_turns_same_way_and_flipped_axis_keeps_physics():
    belt, _ = A.to_model(gear_asm("Belt"))
    assert {x["id"]: x for x in belt["couplers"]}["G2"]["ratio"] == pytest.approx(1 / 3)
    flipped, _ = A.to_model(gear_asm(flip_b=True))
    c = {x["id"]: x for x in flipped["couplers"]}
    assert c["G1"]["ratio"] == pytest.approx(0.5) and c["G2"]["ratio"] == pytest.approx(1 / 3)   # B 的转角按反着的轴量
    assert _input_torque(flipped) == pytest.approx(10 / 6, rel=1e-6)                             # 物理上一样


def test_gear_fixed_on_shaft_uses_the_shaft_bearing():
    model, _ = A.to_model(gear_asm(fixed_gear=True))
    assert {x["id"]: x for x in model["couplers"]}["G2"]["joint_j"] == "RC"
    assert _input_torque(model) == pytest.approx(10 / 6, rel=1e-6)


def test_gear_problems_are_listed():
    a = gear_asm()
    a["joints"][3]["distance2_mm"] = 0
    a["joints"][4]["frame2"] = frame((70, 0, 0), (1, 0, 0))
    with pytest.raises(A.AssemblyError) as e:
        A.to_model(a)
    assert any("第一级" in p and "半径" in p for p in e.value.problems)
    assert any("第二级" in p and "不平行" in p for p in e.value.problems)


def test_screw_joint_maps_lead():
    model, _ = A.to_model(asm([{"id": "Nut", "solids": [cube_solid((0, 0, 50))]}],
                              [{"id": "S", "type": "Screw", "part1": "Frame", "part2": "Nut", "frame1": frame((0, 0, 0)),
                                "frame2": frame((0, 0, 0)), "distance_mm": 5}]))
    j = model["joints"][0]
    assert j["type"] == "screw" and j["lead_mm"] == 5 and j["axis"] == [0, 0, 1]


@pytest.mark.parametrize("alpha", [20.0, 0.0, 25.0])
def test_gear_mesh_forces_load_the_bearings(alpha):
    """0.7.1：传动比约束只传转矩；齿轮的啮合切向力 = 转矩 / 节圆半径，由轴承承受（对标 Adams 齿轮副）。
    两级减速 6:1、输出 10 N·m：输出齿轮 10/0.030 = 333.33 N，第一级 (10/6)/0.010 = 166.67 N。
    0.7.6 第十节（对标 Adams 1.6）：径向力 F_r = F_t·tan α 把两个齿轮推开（缺省 α = 20°，α = 0 就是原来只算切向力）。
    齿轮中心都在 x 轴上（u = +x）：输出轴承径向力 = √(333.33² + (333.33·tan α)²) = 333.33 / cos α"""
    import math

    from analysis.mbd.dae.run import run_model

    meshes = []
    model, _ = A.to_model(gear_asm(), meshes=meshes)
    assert [m["coupler"] for m in meshes] == ["G1", "G2"] and all(m["fixed_axes"] for m in meshes)
    model["gravity_mm_s2"] = [0, 0, 0]
    model["motions"] = [{"id": "motor", "joint": "RA", "dof": "rotation", "speed": 600}]
    model["forces"] = [{"id": "load", "type": "torque", "body": "C", "tz_n_m": -10.0}]
    model["analysis"] = {"type": "kinematic", "end_time_s": 0.02, "output_steps": 20}
    data, _ = run_model(model)
    before = np.linalg.norm(data["joints"]["RC"]["force_n"][10])
    pa = None if alpha == 20.0 else {"G1": alpha, "G2": alpha}             # 20° 走缺省
    msgs = A.mesh_forces(model, data, meshes, pa)
    gm = data["gear_meshes"]
    ta = math.tan(math.radians(alpha))
    ft2, ft1 = 10 / 0.030, 10 / 6 / 0.010
    assert gm["G2"]["tangential_n"][10] == pytest.approx(ft2, rel=1e-6)
    assert gm["G1"]["tangential_n"][10] == pytest.approx(ft1, rel=1e-6)
    assert gm["G2"]["radial_n"][10] == pytest.approx(ft2 * ta, rel=1e-6, abs=1e-9)
    assert gm["G2"]["pressure_angle_deg"] == alpha
    assert np.allclose(gm["G1"]["force_on_a_n"][10], -np.asarray(gm["G1"]["force_on_b_n"][10]))      # 无损：作用力与反作用力
    assert before == pytest.approx(0, abs=1e-6)                                                       # 原来轴承上没有齿轮力
    fc = np.asarray(data["joints"]["RC"]["force_n"][10])
    assert np.linalg.norm(fc[:2]) == pytest.approx(ft2 / math.cos(math.radians(alpha)), rel=1e-6)     # 切向 + 径向
    assert fc[0] == pytest.approx(-ft2 * ta, abs=1e-6)                                                # C 被推向 +x，轴承拉回 −x
    # 中间轴：切向两个力同向相加 166.67 + 333.33 = 500 N（沿 y）；径向：第一级把 B 推向 +x（166.67·tan α），
    # 第二级 B 是主动轮、被推向 −x（333.33·tan α），合起来 −166.67·tan α
    fb = np.asarray(data["joints"]["RB"]["force_n"][10])
    assert np.linalg.norm(fb[:2]) == pytest.approx(math.hypot(ft1 + ft2, (ft2 - ft1) * ta), rel=1e-6)
    assert any("啮合力" in m and f"tan {alpha:g}°" in m for m in msgs)

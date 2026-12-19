"""ADR-0201 细则 F1-3（温度超出材料性能范围）、F1-4（支承、载荷都写进求解器输入）的回归题。

算例取自《有限元》书：第 35 章 ex35_3_wqfea.py（均匀温升的零件）与第 37 章 ex37_3_wqfea.py（厚壁圆筒热—结构耦合，
两端 cyl_support 与 symmetry 两种写法）。
修复前：45-QT 温升 2000 K 照算并给安全系数；热—结构耦合把 symmetry 支承悄悄跳过（圆筒最大应力 171 MPa、位移 10 倍，
与 cyl_support 的 213 MPa 对不上），弹性支承也被跳过。

材料库的熔点（固相线）出处见 analysis/common/materials.yaml 的 MP-AA、MP-ATI、MP-MIF。"""
from __future__ import annotations

import gmsh
import pytest

import analysis
import analysis.thermal as th
from analysis.common import materials
from analysis.fea import safety
from tests.test_fea_bench import _faces, _need_fea
from tests.verification import record_verdict

A, B, L = 10.0, 20.0, 40.0


def test_temperature_items_rules():
    m = {"name": "试验材料", "melting_point_c": 1400.0, "service_temp_max_c": 100.0}   # 只用于本测试的假想材料
    with pytest.raises(safety.TooHot):
        safety.temperature_items(m, 1400.0)
    assert safety.temperature_items(m, 80.0) == []
    hot = safety.temperature_items(m, 520.0)
    assert hot[0]["verdict"] == "unknown" and "按高温设计" in hot[0]["text"]           # 793 K / 1673 K = 0.47 > 0.3
    warm = safety.temperature_items(m, 150.0)
    assert warm[0]["verdict"] == "unknown" and "按高温设计" not in warm[0]["text"]
    assert safety.temperature_items({"name": "x"}, 300.0)[0]["verdict"] == "unknown"   # 缺性能：未知，不估
    assert safety.temperature_items({"name": "x"}, 15.0) == []


def test_verify_inp_names_missing_card(tmp_path):
    p = tmp_path / "job.inp"
    p.write_text("*NSET, NSET=FIX\n1,2,3\n*NSET, NSET=CYL1\n*STEP\n*STATIC\n*BOUNDARY\nFIX,1,3,0\n*END STEP\n")
    safety.verify_inp(str(p), {"BOUNDARY": "支承"}, {"FIX": "固定支承"})
    with pytest.raises(safety.NotWritten, match="圆柱面支承"):
        safety.verify_inp(str(p), {}, {"CYL1": "圆柱面支承"})
    with pytest.raises(safety.NotWritten, match="CLOAD"):
        safety.verify_inp(str(p), {"CLOAD": "面载荷"}, {})


def _block(tmp_path):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")                                   # 新模型：别的测试留下的 Gmsh 会话里可能还有零件
    gmsh.model.occ.addBox(0, 0, 0, 40, 10, 10)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / "blk.step")
    gmsh.write(step)
    gmsh.finalize()
    fl = _faces(step)
    return step, [f["id"] for f in fl if abs(f["center"][0]) < 1e-6]


def _heat(step, f0, mat, dt):
    return {"format": "fea-study/1", "name": "hot", "bodies": [{"id": "b1", "step_path": step, "material": mat}],
            "supports": [{"type": "fixed", "body": "b1", "faces": f0}],
            "loads": [{"type": "temperature", "body": "b1", "delta_t_k": dt}], "steps": [{"id": "s1", "type": "static"}],
            "mesh": {"size_mm": 4.0}, "checks": {"convergence": False}}


def test_melting_refused(tmp_path):
    _need_fea()
    step, f0 = _block(tmp_path)
    assert materials.get("45-QT")["melting_point_c"] == 1420              # 固相线，出处见 materials.yaml 的 MP-MIF
    r = analysis.run("fea", _heat(step, f0, "45-QT", 2000.0))
    assert r["status"] == "failed" and "熔点" in "".join(r["messages"])
    record_verdict(("温升 2000 K 超过熔点：拒绝计算", "temperature rise of 2000 K above melting point: refused"), "fail", "fail")


@pytest.mark.parametrize("mat,dt", [("PA66-dry", 90.0), ("40Cr-QT", 500.0)])
def test_hot_part_flags_temperature_range(tmp_path, mat, dt):
    """没有温度表的材料（细则-F11 起有温度表的材料按表取性能，见下一题）：超出适用上限或没有上限 → 未知，不给安全系数"""
    _need_fea()
    step, f0 = _block(tmp_path)
    r = analysis.run("fea", _heat(step, f0, mat, dt))
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    it = {i["name"]: i for i in s["trust"]["items"]}["温度范围"]
    assert it["verdict"] == "unknown" and s.get("safety_factor") is None
    if mat == "PA66-dry":
        assert "上限 101" in it["text"]
        record_verdict(("PA66（干）温升 90 K：超出性能适用温度，判未知", "PA66 (dry) heated by 90 K: above service temperature, unknown"),
                       it["verdict"], "unknown")
    else:
        assert "没有" in it["text"]                       # 40Cr 材料库里没有适用上限、也没有温度表：未知，不估


@pytest.mark.parametrize("mat,dt,verdict", [("6061-T6", 200.0, "pass"), ("45-QT", 500.0, "unknown")])
def test_hot_part_with_temperature_table(tmp_path, mat, dt, verdict):
    """有温度表的材料（细则-F11 决定 5）：220 ℃ 的 6061-T6 在表内，按 220 ℃ 的屈服强度算；520 ℃ 的 45 钢超出表（到 400 ℃）→ 未知"""
    _need_fea()
    step, f0 = _block(tmp_path)
    r = analysis.run("fea", _heat(step, f0, mat, dt))
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    items = {i["name"]: i for i in s["trust"]["items"]}
    assert "温度范围" not in items and items["温度相关性能"]["verdict"] == verdict
    t = s["temperatures"][0]
    if verdict == "pass":
        assert t["strength_mpa"] == pytest.approx(materials.at_temperature(materials.get(mat), "yield_strength_mpa", 20 + dt), rel=1e-3)
    else:
        assert t.get("safety_unknown") and s.get("safety_factor") is None
    record_verdict((f"{mat} 温升 {dt:g} K：按材料温度表判{ {'pass': '表内', 'unknown': '超出表、未知'}[verdict] }",
                    f"{mat} heated by {dt:g} K: temperature table {'covers it' if verdict == 'pass' else 'exceeded, unknown'}"),
                   items["温度相关性能"]["verdict"], verdict)


def _tube(tmp_path):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")                                   # 新模型：别的测试留下的 Gmsh 会话里可能还有零件
    o1 = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, L, B)
    o2 = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, L, A)
    gmsh.model.occ.cut([(3, o1)], [(3, o2)])
    gmsh.model.occ.synchronize()
    step = str(tmp_path / "tube.step")
    gmsh.write(step)
    gmsh.finalize()
    fl = _faces(step)
    ends = [f["id"] for f in fl if f["kind"] == "plane"]
    curved = sorted([f for f in fl if f["kind"] == "cylinder"], key=lambda f: f["radius_mm"])
    return step, ends, [curved[0]["id"]], [curved[-1]["id"]]


def _tube_run(step, ends, inner, outer, sup):
    return th.run({"analysis": "thermo_mech", "step_path": step, "material": "45-QT", "mesh": {"size_mm": 2.5},
                   "thermal": [{"type": "temperature", "faces": inner, "value_c": 100.0},
                               {"type": "temperature", "faces": outer, "value_c": 20.0}], "loads": sup})


def test_thermo_mech_symmetry_matches_cyl_support(tmp_path):
    _need_fea()
    step, ends, inner, outer = _tube(tmp_path)
    ax = {"origin": [0, 0, 0], "dir": [0, 0, 1]}
    cyl = _tube_run(step, ends, inner, outer, [{"type": "cyl_support", "faces": ends, "axis": ax, "dofs": ["axial", "tangential"]}])
    # 两端对称面只限轴向；绕轴转动用一条母线上的切向约束不好写，这里另加一个端面的圆柱面切向约束（不限轴向、径向）
    sym = _tube_run(step, ends, inner, outer, [{"type": "symmetry", "faces": [f]} for f in ends]
                    + [{"type": "cyl_support", "faces": [ends[0]], "axis": ax, "dofs": ["tangential"]}])
    assert cyl["status"] == "ok" and sym["status"] == "ok", (cyl["messages"], sym["messages"])
    a, b = cyl["data"], sym["data"]
    assert b["vm_max_mpa"] == pytest.approx(a["vm_max_mpa"], rel=0.03)
    assert b["u_max_mm"] == pytest.approx(a["u_max_mm"], rel=0.03)
    record_verdict(("热—结构耦合：两端对称面与圆柱面支承结果相同", "thermo-mechanical: symmetry ends match cylindrical support"),
                   "pass", "pass")


def test_thermo_mech_elastic_support_refused(tmp_path):
    _need_fea()
    step, ends, inner, outer = _tube(tmp_path)
    r = _tube_run(step, ends, inner, outer, [{"type": "fixed", "faces": [ends[0]]},
                                             {"type": "elastic_support", "faces": [ends[1]], "stiffness_n_per_mm3": 10.0}])
    assert r["status"] == "failed" and "elastic_support" in "".join(r["messages"])

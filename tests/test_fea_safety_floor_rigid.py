"""ADR-0201 细则 F1-5（算前约束检测）、F1-9（模态零频个数）的回归题。

算例取自《有限元》书第 3 章 ex3_4_wqfea_rigid.py（圆轴 Ø20 × 60）与第 46 章 ex46_2_mutations.py（载荷加在固定面上）。
修复前：扭矩只靠径向圆柱支承时照常算完（位移 10¹¹ mm 量级、反力平衡判不通过但不说原因）；绕轴转动没约束、载荷不推动时
三层核查建议“再加密网格”。"""
from __future__ import annotations

import gmsh
import numpy as np
import pytest

import analysis
from analysis.fea import safety
from tests.test_fea_bench import _faces, _need_fea
from tests.verification import record_verdict

R, L = 10.0, 60.0


def _shaft(tmp_path, name="shaft"):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")                                   # 新模型：别的测试留下的 Gmsh 会话里可能还有零件
    gmsh.model.occ.addCylinder(0, 0, 0, L, 0, 0, R)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / f"{name}.step")
    gmsh.write(step)
    gmsh.finalize()
    faces = _faces(step)                                  # 面号以读回 STEP 后为准
    f0 = [f["id"] for f in faces if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6]
    fL = [f["id"] for f in faces if f["kind"] == "plane" and abs(f["center"][0] - L) < 1e-6]
    side = [f["id"] for f in faces if f["kind"] == "cylinder"]
    return step, f0, fL, side


AX = {"origin_mm": [0, 0, 0], "dir": [1, 0, 0]}


def _study(step, supports, loads, steps=None):
    return {"format": "fea-study/1", "name": "rigid", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
            "supports": supports, "loads": loads, "steps": steps or [{"id": "s1", "type": "static"}],
            "mesh": {"size_mm": 4.0}, "checks": {"convergence": False}}


def test_rigid_basis_describes_translation_and_rotation():
    rng = np.random.default_rng(0)
    xyz = rng.random((50, 3)) * 10
    B = safety.rigid_basis(xyz)
    t = np.zeros_like(xyz)
    t[:, 1] = 2.0
    assert safety.describe(t, B)[0] == ["沿 Y 平移"]
    rot = np.cross([0, 0, 1.0], xyz - xyz.mean(axis=0))
    names, res = safety.describe(rot, B)
    assert names == ["绕 Z 轴转动"] and res < 1e-12
    assert safety.describe(rng.standard_normal(xyz.shape), B)[1] > safety.RIGID_RESIDUAL


def test_torque_with_radial_support_only_is_refused(tmp_path):
    _need_fea()
    step, _f0, fL, side = _shaft(tmp_path)
    st = _study(step, [{"type": "cyl_support", "body": "b1", "faces": side, "axis": AX, "dofs": ["radial", "axial"]}],
                [{"type": "torque", "body": "b1", "faces": fL, "value_nm": 100.0, "axis": {"origin_mm": [L, 0, 0], "dir": [1, 0, 0]}}])
    r = analysis.run("fea", st)
    assert r["status"] == "failed"
    msg = "".join(r["messages"])
    assert "没有这些面" not in msg
    assert "约束不足" in msg and "绕 X 轴转动" in msg
    record_verdict(("扭矩只靠径向 + 轴向支承：算前拒绝", "torque with radial + axial support only: refused"), "fail", "fail")


def test_free_rotation_not_pushed_runs_but_flags_displacement(tmp_path):
    _need_fea()
    step, _f0, fL, side = _shaft(tmp_path)
    st = _study(step, [{"type": "cyl_support", "body": "b1", "faces": side, "axis": AX, "dofs": ["radial", "axial"]}],
                [{"type": "force", "body": "b1", "faces": fL, "vector_n": [0, 0, -1000.0]}])
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    items = {i["name"]: i for i in r["data"]["steps"][0]["trust"]["items"]}
    assert items["约束是否足够"]["verdict"] == "unknown" and "绕 X 轴转动" in items["约束是否足够"]["text"]
    assert r["data"]["steps"][0]["trust"]["verdict"] != "pass"
    record_verdict(("绕轴转动自由、载荷不推动：约束是否足够", "free rotation not driven: constraint check"),
                   items["约束是否足够"]["verdict"], "unknown")


def test_fixed_reference_passes_check(tmp_path):
    _need_fea()
    step, f0, fL, _side = _shaft(tmp_path)
    st = _study(step, [{"type": "fixed", "body": "b1", "faces": f0}],
                [{"type": "force", "body": "b1", "faces": fL, "vector_n": [0, 0, -1000.0]}],
                steps=[{"id": "s1", "type": "static"}, {"id": "m1", "type": "modal", "n_modes": 4}])
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    names = [i["name"] for i in r["data"]["steps"][0]["trust"]["items"]]
    assert "约束是否足够" not in names
    z = r["data"]["steps"][1]["trust"]["items"][0]
    assert z["name"] == "零频个数" and z["verdict"] == "pass"


def test_load_on_fixed_face_refused(tmp_path):
    _need_fea()
    step, f0, _fL, _side = _shaft(tmp_path)
    st = _study(step, [{"type": "fixed", "body": "b1", "faces": f0}],
                [{"type": "force", "body": "b1", "faces": f0, "vector_n": [0, 0, -1000.0]}])
    r = analysis.run("fea", st)
    assert r["status"] == "failed" and "固定面" in "".join(r["messages"])
    record_verdict(("载荷加在固定面上：算前拒绝", "load on a fixed face: refused"), "fail", "fail")


@pytest.mark.parametrize("n,allowed,verdict", [(0, 0, "pass"), (1, 0, "unknown"), (1, 1, "pass")])
def test_zero_freq_item(n, allowed, verdict):
    assert safety.zero_freq_item(n, {"done": True, "allowed_rigid": allowed})["verdict"] == verdict
    assert safety.zero_freq_item(n, {"done": False})["verdict"] == "unknown"


def test_rigid_check_retries_finer_mesh_when_coarse_mesh_fails(monkeypatch):
    """薄壁件（协作臂整臂）上对角线 / 10 的粗网格 HXT 划不出：换正式计算的缺省尺寸再试一次；别的失败不重试"""
    from analysis.fea import solve

    calls = []

    def fake(bodies, setup, ccx):
        calls.append(bool(setup.get("rigid_check_fine")))
        if not setup.get("rigid_check_fine"):
            raise Exception("HXT 3D mesh failed")  # noqa: TRY002  Gmsh 抛的就是普通 Exception
        return [{"rigid_phi": np.zeros((2, 3, 0)), "xyz": np.zeros((2, 3)), "load": np.zeros((2, 3))}]
    monkeypatch.setattr(solve, "solve_bodies", fake)
    inner = {"bodies": [{"loads": [], "refine_faces": []}]}
    assert safety.rigid_check(inner, "ccx")["done"] and calls == [False, True]

    calls.clear()

    def no_support(bodies, setup, ccx):
        calls.append(bool(setup.get("rigid_check_fine")))
        raise ValueError("至少要有一个支承")
    monkeypatch.setattr(solve, "solve_bodies", no_support)
    assert not safety.rigid_check(inner, "ccx")["done"] and calls == [False]


def test_ill_conditioning_item():
    """线索 #49：刚度比 > 1e6、泊松比 ≥ 0.49 提示；材料库全是金属，触发不了，用假想材料验"""
    steel = {"elastic_modulus_mpa": 210000.0, "poisson_ratio": 0.3}
    assert safety.ill_conditioning_item({"a": steel, "b": {"elastic_modulus_mpa": 69000.0, "poisson_ratio": 0.33}}) is None
    it = safety.ill_conditioning_item({"a": steel, "b": {"elastic_modulus_mpa": 0.1, "poisson_ratio": 0.3}})
    assert it["verdict"] == "unknown" and it["e_ratio"] > 1e6
    assert safety.ill_conditioning_item({"a": {"elastic_modulus_mpa": 2.0, "poisson_ratio": 0.499}})["verdict"] == "unknown"

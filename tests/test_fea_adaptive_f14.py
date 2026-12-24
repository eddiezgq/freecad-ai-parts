"""按误差自动加密与压扁单元（细则-F14 决定 4、5，ADR-0308）。不联网、不调用 LLM。

参考值：厚壁圆筒受内压（Lamé，端面自由）内壁环向应力 σθ = p(a² + b²)/(b² − a²)；带孔板与同一模型的细网格对照。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import analysis
from analysis.fea import errest, solve, trust
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _need_fea, _static, _write
from tests.verification import record

ARM = Path(__file__).resolve().parents[1] / "examples/apps/out/cobot_joint/upper-arm-plate.step"


def _item(tr, name):
    return next(i for i in tr["items"] if i["name"] == name)


def _hole_plate(o):
    o.cut([(3, o.addBox(0, 0, 0, 50, 50, 5))], [(3, o.addCylinder(0, 0, 0, 0, 0, 5, 5))])


def _quarter_tube(o):
    t = o.cut([(3, o.addCylinder(0, 0, 0, 0, 0, 10, 40))], [(3, o.addCylinder(0, 0, 0, 0, 0, 10, 20))])[0]
    o.intersect(t, [(3, o.addBox(0, 0, 0, 60, 60, 10))])


def _l_block(o):
    o.cut([(3, o.addBox(0, 0, 0, 60, 60, 5))], [(3, o.addBox(20, 20, 0, 60, 60, 5))])


def _planes(p):
    f = analysis.run("fea", {"analysis": "faces", "step_path": p})["data"]["faces"]
    return f, [x for x in f if x["kind"] == "plane"]


def _sym(pl, axes=(0, 1, 2)):
    """三个坐标平面上的面都当对称面"""
    return [{"type": "symmetry", "body": "b1", "faces": [x["id"]]} for x in pl for i in axes if abs(x["center"][i]) < 1e-6]


def _mesh(size, adaptive=None):
    return {"size_mm": size, **({"adaptive": adaptive} if adaptive is not None else {})}


def test_estimator_zero_for_linear_field_and_positive_for_jump():
    """线性变化的应力场恢复后与自己相同 → 误差为 0；相邻单元应力有跳变 → 误差大于 0"""
    pos = {1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 1, 0), 4: (0, 0, 1), 5: (1, 1, 1)}
    tets = np.array([[1, 2, 3, 4, 0, 0, 0, 0, 0, 0], [2, 3, 4, 5, 0, 0, 0, 0, 0, 0]])
    X = np.array([[pos[n] for n in t[:4]] for t in tets], float)
    x = np.einsum("ij,ejk->eik", errest.GAUSS_BARY, X)
    S = np.zeros((2, 4, 6))
    S[..., 0] = 3 + 2 * x[..., 0] - x[..., 2]
    r = errest.estimate(tets, pos, S, 200000.0, 0.3)
    assert r["e2"].max() < 1e-20 * 1 + 1e-12 * r["total2"]
    S[1, :, 0] += 5
    assert errest.summary([errest.estimate(tets, pos, S, 200000.0, 0.3)])["error_ratio"] > 0.1


def test_next_sizes_shrink_where_error_is():
    e = np.array([10.0, 1e-8])
    p = {"e2": e, "total2": 100.0, "center": np.zeros((2, 3)), "size": np.array([4.0, 4.0]), "volume": np.array([1.0, 1.0])}
    (f,), n = errest.next_sizes([p], 0.02, [5.0])
    assert f[1][0] == pytest.approx(4.0 / errest.SHRINK_MAX) and f[1][1] == 5.0 and n >= 1       # 缩到上限；放大不超过初始尺寸


def test_hole_plate_reaches_target_with_few_nodes(tmp_path):
    """带孔板：达到目标误差；最大应力对同一模型的细网格差 ≤ 2 %，节点数不到它的 1/3"""
    _need_fea()
    p = _write(tmp_path / "pl.step", _hole_plate)
    _f, pl = _planes(p)
    end = next(x["id"] for x in pl if abs(x["center"][0] - 50) < 1e-6)
    load = [{"type": "pressure", "body": "b1", "faces": [end], "value_mpa": -10}]
    a = _static(p, _sym(pl), load, 10, mesh=_mesh(10, {"target_error_ratio": 0.01}))
    fine = _static(p, _sym(pl), load, 1.6, checks={"convergence": False})
    ad = a["adaptive"]
    assert ad["reached"] and ad["rounds"][-1]["error_ratio_elsewhere"] <= 0.01 < ad["rounds"][0]["error_ratio"]
    assert not ad["hard_spots"]
    record(("自动加密：带孔板最大应力（对细网格）", "adaptive mesh: plate with hole, max stress (vs fine mesh)"), a["vm_max_mpa"], fine["vm_max_mpa"], tol=0.02,
           formula="1.6 mm")
    assert a["vm_max_mpa"] == pytest.approx(fine["vm_max_mpa"], rel=0.02)
    assert a["nodes"] < fine["nodes"] / 3
    assert _item(a["trust"], "网格误差")["verdict"] == trust.PASS
    assert _item(a["trust"], "网格收敛（最大应力）")["verdict"] == trust.PASS
    assert len(a["surface"]["error"]) == len(a["surface"]["vm"]) and max(a["surface"]["error"]) > 0


def test_thick_tube_matches_lame(tmp_path):
    """厚壁圆筒（a = 20、b = 40，内压 60 MPa，端面自由）：内壁 von Mises 对 Lamé 解 ≤ 2 %"""
    _need_fea()
    p = _write(tmp_path / "t.step", _quarter_tube)
    f, pl = _planes(p)
    inner = next(x["id"] for x in f if x["kind"] == "cylinder" and abs(x["radius_mm"] - 20) < 1e-6)
    r = _static(p, _sym(pl), [{"type": "pressure", "body": "b1", "faces": [inner], "value_mpa": 60}], 10,
                mesh=_mesh(10, {"target_error_ratio": 0.02}))
    a, b, q = 20.0, 40.0, 60.0
    st, sr = q * (a * a + b * b) / (b * b - a * a), -q
    vm = (st * st - st * sr + sr * sr) ** 0.5
    record(("自动加密：厚壁圆筒内壁 von Mises", "adaptive mesh: thick tube, inner-wall von Mises"), r["vm_max_mpa"], vm, tol=0.02,
           formula="Lamé, σz = 0")
    assert r["vm_max_mpa"] == pytest.approx(vm, rel=0.02)
    assert r["adaptive"]["reached"]


def test_reentrant_corner_is_reported_not_chased(tmp_path):
    """L 形板尖凹角：认出奇异点，加密停在最小尺寸，不判通过"""
    _need_fea()
    p = _write(tmp_path / "l.step", _l_block)
    _f, pl = _planes(p)
    top = next(x["id"] for x in pl if abs(x["center"][1] - 60) < 1e-6)
    right = next(x["id"] for x in pl if abs(x["center"][0] - 60) < 1e-6)
    r = _static(p, [{"type": "fixed", "body": "b1", "faces": [top]}],
                [{"type": "force", "body": "b1", "faces": [right], "vector_n": [0, -500, 0]}], 6,
                mesh=_mesh(6, {"target_error_ratio": 0.02, "max_rounds": 5}))
    ad = r["adaptive"]
    assert any(np.hypot(s["at_mm"][0] - 20, s["at_mm"][1] - 20) < 3 for s in ad["hard_spots"])
    assert _item(r["trust"], "网格收敛（最大应力）")["verdict"] == trust.FAIL
    assert r["trust"]["verdict"] != trust.PASS and r["safety_factor"] is None
    assert r["elements"] < 200000


def test_adaptive_refuses_what_it_cannot_do():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b", "step_path": "b.step", "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "b", "faces": [1]}],
            "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, 1]}],
            "steps": [{"id": "s", "type": "static"}], "mesh": {"adaptive": {}}}
    validate(base)
    with pytest.raises(StudyInvalid, match="线性静力"):
        validate({**base, "steps": [{"id": "s", "type": "static", "large_deformation": True}]})
    with pytest.raises(StudyInvalid, match="线弹性"):
        validate({**base, "bodies": [{**base["bodies"][0], "plasticity": {"model": "perfectly_plastic"}}]})


def test_flat_element_is_remeshed_before_solving():
    """上臂板 4 mm（固定大面、载荷在小面）：HXT 留下一个体积为 0 的单元，CalculiX 报 nonpositive jacobian——现在自动重划、能算完"""
    _need_fea()
    f = sorted(_planes(str(ARM))[1], key=lambda x: -x["area_mm2"])
    far = max(f[1:12], key=lambda x: sum((a - b) ** 2 for a, b in zip(x["center"], f[0]["center"])))
    r = _static(str(ARM), [{"type": "fixed", "body": "b1", "faces": [f[0]["id"]]}],
                [{"type": "force", "body": "b1", "faces": [far["id"]], "vector_n": [0, 0, -100]}], 4, checks={"convergence": False})
    q = r["mesh_quality"]
    assert q["inverted"] == 0 and q["gamma_min"] > solve.GAMMA_FLAT


def test_flat_element_that_stays_is_refused(monkeypatch):
    """怎么重划都有压扁的单元：拒绝，说出位置，不送去求解"""
    calls = []

    class G:
        class model:
            @staticmethod
            def getAttributeNames():
                return []

            class mesh:
                clear = staticmethod(lambda: None)
    monkeypatch.setattr(solve, "_mesh_once", lambda g, size, *a, **k: calls.append((size, k.get("algorithm"))))
    monkeypatch.setattr(solve, "_flat_elements", lambda g: [[1.0, 2.0, 3.0]])
    with pytest.raises(ValueError, match=r"压扁.*\(1\.0, 2\.0, 3\.0\)"):
        solve.mesh(G, 4.0)
    assert len(calls) == 1 + len(solve.FLAT_RETRY) and calls[1][0] < 4.0 and calls[-1][1] == 1

"""有限元网格 F5（细则-F5 PR ②）：按壁厚定尺寸、局部退回直边、坏单元位置、小圆角网格超限自动处理、ADR-0260 新写法的过渡拦截。
不联网、不调用 LLM。

参考值：开口薄壁圆筒受内压（Lamé，σz = 0）：u(r) = [(1 − ν)·A·r + (1 + ν)·B / r] / E，A = p a² / (b² − a²)，B = p a² b² / (b² − a²)。
"""

from __future__ import annotations

import pytest

from analysis.fea import study, trust
from tests.test_fea_bench import _need_fea, _static, _write

A_IN, B_OUT, P_MPA = 19.0, 20.0, 1.0


def _half_tube(o):
    a = o.addCylinder(0, 0, 0, 0, 0, 40, B_OUT)
    c = o.addCylinder(0, 0, 0, 0, 0, 40, A_IN)
    t = o.cut([(3, a)], [(3, c)])[0]
    q = o.addBox(-30, 0, 0, 60, 30, 40)
    o.intersect(t, [(3, q)])


def _lame_u_inner(E, nu):
    A = P_MPA * A_IN ** 2 / (B_OUT ** 2 - A_IN ** 2)
    B = P_MPA * A_IN ** 2 * B_OUT ** 2 / (B_OUT ** 2 - A_IN ** 2)
    return ((1 - nu) * A * A_IN + (1 + nu) * B / A_IN) / E


def _tube_study(tmp_path, size):
    """半个管（y ≥ 0）：y = 0、z = 0 两处对称面；x 向刚体平移用 x = −19.5 处端面上一条短边 ux = 0 挡住（静定，不改变 Lamé 解）；
    探针在顶上 (0, 19, 20)，径向位移就是 uy"""
    import analysis
    p = _write(tmp_path / "ht.step", _half_tube)
    d = analysis.run("fea", {"analysis": "faces", "step_path": p})["data"]
    f = d["faces"]
    inner = next(x["id"] for x in f if x["kind"] == "cylinder" and abs(x["radius_mm"] - A_IN) < 1e-6)
    sym = [x["id"] for x in f if x["kind"] == "plane" and (abs(x["center"][1]) < 1e-6 or abs(x["center"][2]) < 1e-6)]
    edge = next(e["id"] for e in d["edges"] if e["kind"] == "line" and abs(e["center"][0] + 19.5) < 1e-6
                and abs(e["center"][2]) < 1e-6)
    sups = [{"type": "symmetry", "body": "b1", "faces": [x]} for x in sym]
    sups.append({"type": "displacement", "body": "b1", "edges": [edge], "ux_mm": 0})
    return _static(p, sups, [{"type": "pressure", "body": "b1", "faces": [inner], "value_mpa": P_MPA}], size,
                   probes=[{"id": "in", "point_mm": [0.0, A_IN, 20.0]}])


def _radial(s):
    return s["probes"][0]["u_mm"][1]


def _material():
    from analysis.common import materials
    m = materials.get("45-QT")
    return m["elastic_modulus_mpa"], m["poisson_ratio"]


def test_thin_tube_sized_by_wall_not_straightened(tmp_path):
    """线索 #15：壁厚 1、内半径 19 的管，网格放粗到 7.5 mm 原来整个网格退回直边；现在按壁厚定尺寸，不翻转、不改直，内压位移对 Lamé < 1 %"""
    _need_fea()
    s = _tube_study(tmp_path, 7.5)
    q = s["mesh_quality"]
    assert not q["straight_sided"] and q["inverted"] == 0 and q["straightened"] == 0
    assert q["thin_wall"]["min_mm"] < 1.05 and q["thin_wall"]["points"] > 0
    E, nu = _material()
    assert _radial(s) == pytest.approx(_lame_u_inner(E, nu), rel=0.01)


def test_local_straightening_beats_global(tmp_path, monkeypatch):
    """线索 #12：只改直坏单元（个数、位置报出来），位移误差比整体改直小。
    算例网格本身很好，把“坏”的门槛临时抬到缩放雅可比 < 0.8，让一批单元被当成坏单元来改"""
    _need_fea()
    from analysis.fea import solve
    monkeypatch.setattr(solve, "WALL_RATIO", 1e9)
    monkeypatch.setattr(solve, "SJ_BAD", 0.8)
    E, nu = _material()
    ref = _lame_u_inner(E, nu)
    s = _tube_study(tmp_path, 15.0)
    q = s["mesh_quality"]
    assert not q["straight_sided"] and q["straightened"] > 0 and q["inverted"] == 0
    assert q["straightened"] < q["elements"] / 2
    assert len(q["straightened_at"]) == min(q["straightened"], solve.BAD_LIST_MAX)
    assert all(A_IN - 1e-6 <= (x * x + y * y) ** 0.5 <= B_OUT + 1e-6 for x, y, _z in q["straightened_at"])
    err_local = abs(_radial(s) / ref - 1)
    monkeypatch.setattr(solve, "_straighten_bad", lambda gmsh: False)   # 老办法：一个坏单元就整体改直边
    s2 = _tube_study(tmp_path, 15.0)
    assert s2["mesh_quality"]["straight_sided"]
    err_global = abs(_radial(s2) / ref - 1)
    assert err_local < err_global


def test_mesh_quality_wording_for_local_straightening():
    q = {"elements": 1000, "inverted": 0, "gamma_below_0_1": 0, "straight_sided": False, "straightened": 3,
         "straightened_at": [[1, 2, 3]]}
    it = trust.mesh_quality(q)
    assert it["verdict"] == trust.PASS and "3 个单元" in it["text"]
    q["straight_sided"] = True
    assert trust.mesh_quality(q)["verdict"] == trust.UNKNOWN


def test_straightened_near_max_stress_is_unknown():
    from analysis.fea import safety
    lq = {"最大应力": {"elements": 10, "gamma_min": 0.5, "gamma_min_at": [0, 0, 0], "dihedral_max_deg": 120.0,
                      "dihedral_max_at": [0, 0, 0], "radius_mm": 2.0, "straightened_near": 2}}
    it = safety.local_quality_item(lq)
    assert it and it["verdict"] == trust.UNKNOWN and "2 个单元" in it["text"]


def test_bad_elements_listed_with_position():
    """线索 #32、#57(3)：在孔边人为压扁一个单元，quality() 列出它的形心位置"""
    gmsh = pytest.importorskip("gmsh")
    pytest.importorskip("scipy")
    import numpy as np

    from analysis.fea import solve
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plate")
        o = gmsh.model.occ
        b = o.addBox(0, 0, 0, 100, 40, 10)
        c = o.addCylinder(50, 20, -1, 0, 0, 12, 8)
        o.cut([(3, b)], [(3, c)])
        o.synchronize()
        solve.mesh(gmsh, 4.0, max_elements=None)
        et, _etags, en = gmsh.model.mesh.getElements(3)
        k = list(et).index(11)
        conn = np.asarray(en[k], np.int64).reshape(-1, 10)
        nt, xyz, _ = gmsh.model.mesh.getNodes()
        pos = dict(zip(np.asarray(nt, np.int64).tolist(), np.asarray(xyz, float).reshape(-1, 3)))
        cen = np.array([np.mean([pos[int(n)] for n in r[:4]], axis=0) for r in conn])
        hole = np.hypot(cen[:, 0] - 50, cen[:, 1] - 20)
        i = int(np.argmin(hole))                                     # 离孔最近的单元：把第 4 个角点拉到对面三点的平面上
        a, b2, c2, d = (pos[int(n)] for n in conn[i][:4])
        nrm = np.cross(b2 - a, c2 - a)
        nrm /= np.linalg.norm(nrm)
        flat = d - 0.98 * np.dot(d - a, nrm) * nrm
        gmsh.model.mesh.setNode(int(conn[i][3]), flat.tolist(), [])
        q = solve.quality(gmsh)
        assert q["gamma_below_0_1"] >= 1 and q["bad_elements"]
        at = np.asarray(q["bad_elements"][0]["at_mm"])
        assert np.hypot(at[0] - 50, at[1] - 20) < 8 + 4.0
    finally:
        gmsh.finalize()


def test_small_fillet_over_limit_meshes_coarser_and_reports():
    """线索 #5：小圆角按曲率加密撑爆单元上限 → 抬高最小尺寸重划，算得下去；那个面点名出来，网格质量判“未知”"""
    gmsh = pytest.importorskip("gmsh")
    pytest.importorskip("scipy")
    from analysis.fea import solve
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("lbr")
        o = gmsh.model.occ
        a = o.addBox(0, 0, 0, 100, 10, 20)
        b = o.addBox(0, 0, 0, 10, 100, 20)
        v, _ = o.fuse([(3, a)], [(3, b)])
        o.synchronize()
        ed = [e for _, e in gmsh.model.getEntities(1)
              if abs(o.getCenterOfMass(1, e)[0] - 10) < 1e-6 and abs(o.getCenterOfMass(1, e)[1] - 10) < 1e-6]
        o.fillet([v[0][1]], ed, [0.5])
        o.synchronize()
        _t, _x, tets = solve.mesh(gmsh, 2.0, max_elements=30000)
        q = solve.quality(gmsh)
        assert len(tets) <= 30000
        cf = q["coarse_face"]
        assert cf["kind"] == "Cylinder" and cf["min_size_mm"] > 2.0 / 8
        assert trust.mesh_quality(q)["verdict"] == trust.UNKNOWN
        gmsh.model.mesh.clear()
        with pytest.raises(solve.TooBig, match="Cylinder"):
            solve.mesh(gmsh, 2.0, max_elements=15000)
    finally:
        gmsh.finalize()


def _base():
    return {"format": "fea-study/1", "name": "t", "bodies": [{"id": "b1", "step_path": "x.step", "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "b1", "faces": [1]}],
            "loads": [{"type": "force", "body": "b1", "faces": [2], "vector_n": [0, 0, -1]}],
            "steps": [{"id": "s1", "type": "static"}]}


def test_adr0260_not_yet_solved_says_so():
    """ADR-0260 格式先合进来、求解还没接上：明说，不悄悄按四面体 / S6 算"""
    st = _base()
    st["mesh"] = {"element": "hex"}
    with pytest.raises(study.StudyInvalid, match="六面体"):
        study.validate(st)
    st = _base()
    st["bodies"][0].update({"kind": "shell", "thickness_mm": 2, "shell_element": "S8R"})
    with pytest.raises(study.StudyInvalid, match="S8R"):
        study.validate(st)
    st = _base()
    st["bodies"][0].update({"kind": "beam", "section": {"shape": "box", "width_mm": 40, "height_mm": 60, "wall_mm": 3,
                                                         "orientation": [0, 0, 1]}})
    with pytest.raises(study.StudyInvalid, match="箱形"):
        study.validate(st)

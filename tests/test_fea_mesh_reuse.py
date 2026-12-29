"""同一套网格只划一次（ADR-0335 第四节）：结果与每次重划逐位相同；参数或零件文件变了就重划。圆角份数可以改"""

from __future__ import annotations

import shutil

import numpy as np
import pytest

pytest.importorskip("gmsh")
if shutil.which("ccx") is None:
    pytest.skip("要 CalculiX", allow_module_level=True)

import analysis
from analysis.fea import solve as S
from analysis.fea.geometry import _LOCK, _gmsh, faces


def _plate(path, r=4.0):
    with _LOCK:
        gm = _gmsh()
        gm.clear()
        gm.model.add("p")
        occ = gm.model.occ
        b = occ.addBox(0, 0, 0, 60, 30, 8)
        occ.cut([(3, b)], [(3, occ.addCylinder(30, 15, -1, 0, 0, 10, r))])
        occ.synchronize()
        gm.write(str(path))
        gm.clear()
    return str(path)


def _study(step, **mesh):
    fs, _ = faces(step)
    end = lambda x: [f["id"] for f in fs if f["kind"] == "plane" and abs(f["bbox"][0] - x) < 1e-3 and abs(f["bbox"][3] - x) < 1e-3]
    return {"format": "fea-study/1", "name": "p", "bodies": [{"id": "b", "step_path": step, "material": "HT200"}], "supports": [{"type": "fixed", "body": "b", "faces": end(0)}],
            "loads": [{"type": "force", "body": "b", "faces": end(60), "vector_n": [1000.0, 0.0, 0.0]}], "steps": [{"id": "s1", "type": "static"}],
            "mesh": {"size_mm": 8.0, **mesh}, "checks": {"convergence": False}}


@pytest.fixture
def count(monkeypatch):
    calls, real = [], S.mesh
    monkeypatch.setattr(S, "mesh", lambda *a, **k: calls.append(1) or real(*a, **k))
    S._kept.clear()
    yield calls
    S._kept.clear()


def _run(st):
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r
    s = r["data"]["steps"][0]
    return {k: s[k] for k in ("nodes", "elements", "vm_max_mpa", "vm_max_at", "u_max_mm", "mesh_quality", "surface")}


def test_reused_mesh_gives_identical_results(tmp_path, monkeypatch, count):
    step = _plate(tmp_path / "a.step")
    monkeypatch.setattr(S, "MESH_KEEP", 0)
    fresh = _run(_study(step))
    n0 = len(count)
    monkeypatch.setattr(S, "MESH_KEEP", 4)
    S._kept.clear()
    first = _run(_study(step))
    n1 = len(count) - n0
    again = _run(_study(step))
    assert first == fresh and again == fresh
    assert n1 <= n0 and len(count) == n0 + n1, "第二次不该再划网格"


def test_another_file_or_setting_is_meshed_again(tmp_path, count):
    a = _run(_study(_plate(tmp_path / "a.step")))
    n = len(count)
    b = _run(_study(_plate(tmp_path / "a.step", r=6.0)))              # 同一个文件名，内容变了
    assert len(count) > n and b["vm_max_mpa"] != a["vm_max_mpa"]
    n = len(count)
    c = _run(_study(_plate(tmp_path / "a.step"), curvature_elements=8))
    assert len(count) > n and c["nodes"] < a["nodes"]
    assert _run(_study(_plate(tmp_path / "a.step"), curvature_elements=16))["nodes"] == a["nodes"]      # 16 就是缺省


def test_straightened_mesh_can_be_put_back(tmp_path, monkeypatch, count):
    """整体改直边的网格，曲面上有的节点没有参数：放回去要和重划的一样，不能丢单元"""
    monkeypatch.setattr(S, "_straighten_bad", lambda gmsh: False)
    step = _plate(tmp_path / "a.step", r=9.0)
    monkeypatch.setattr(S, "MESH_KEEP", 0)
    fresh = _run(_study(step))
    monkeypatch.setattr(S, "MESH_KEEP", 4)
    assert _run(_study(step)) == fresh and _run(_study(step)) == fresh


def test_a_mesh_that_cannot_be_put_back_is_made_again(tmp_path, monkeypatch, count):
    step = _plate(tmp_path / "a.step")
    first = _run(_study(step))
    n = len(count)
    monkeypatch.setattr(S, "_same_mesh", lambda *_: False)
    assert _run(_study(step)) == first and len(count) > n


def test_putting_a_mesh_back_does_not_add_face_by_face(monkeypatch, tmp_path):
    """拓扑优化出来的实体有上万个小平面，逐个面加单元时 gmsh 每次重建全部索引，放回一次要两分半（细则-F21，修之前红）"""
    step = _plate(tmp_path / "a.step")
    with S._LOCK:
        g = S._gmsh()
        S._kept.clear()
        S.load_step(g, step, tmp_path)
        a = S.mesh_step(g, step, 6.0, [], 100000)
        S.load_step(g, step, tmp_path)
        monkeypatch.setattr(g.model.mesh, "addElements", lambda *_a: pytest.fail("逐个几何元素加单元"))
        monkeypatch.setattr(S, "mesh", lambda *_a, **_k: pytest.fail("重新划了网格"))
        b = S.mesh_step(g, step, 6.0, [], 100000)
    assert all(np.array_equal(x, y) for x, y in zip(a, b))


def test_outward_side_matches_asking_every_face(tmp_path):
    """面网格封闭且走向一致时，一整片只问一次朝向；和逐面问“在不在零件里”的结果相同，内腔也对"""
    with S._LOCK:
        g = S._gmsh()
        g.clear()
        g.model.add("p")
        o = g.model.occ
        o.cut([(3, o.addBox(0, 0, 0, 60, 30, 20))], [(3, o.addCylinder(15, 15, -1, 0, 0, 30, 5)), (3, o.addSphere(42, 15, 10, 6))])
        o.synchronize()
        g.option.setNumber("Mesh.MeshSizeMax", 2.0)                 # 与正式网格一样够细，球面三角形的形心才离曲面不远
        g.model.mesh.generate(2)
        g.option.setNumber("Mesh.MeshSizeMax", 1e22)
        nt, x, _ = g.model.mesh.getNodes()
        pos = dict(zip(nt.tolist(), x.reshape(-1, 3)))
        tri, owner = [], []
        for _, f in g.model.getEntities(2):
            n = g.model.mesh.getElements(2, f)[2][0].reshape(-1, 3).tolist()
            tri, owner = tri + n, owner + [f] * len(n)
        P = np.array([[pos[k] for k in t] for t in tri])
        nrm = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
        ln = np.linalg.norm(nrm, axis=1)
        nrm, C, tri, owner, vol = nrm / ln[:, None], P.mean(1), np.array(tri), np.array(owner), g.model.getEntities(3)[0][1]
        got = S._outward(g, tri, owner, C, nrm, ln, vol, 5.0)
        want = {}
        for f in set(owner.tolist()):
            k = np.nonzero(owner == f)[0][0]
            want[f] = -1 if g.model.isInside(3, vol, (C[k] + 0.5 * nrm[k]).tolist()) else 1
        assert got == want and len(got) == 8
        assert S._outward(g, tri[:-1], owner[:-1], C[:-1], nrm[:-1], ln[:-1], vol, 5.0) == {}          # 不封闭：不猜，交回逐面问

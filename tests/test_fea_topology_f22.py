"""拓扑优化结果变成光滑曲面实体（细则-F22 PR 2，ADR-0362）：处处相切、贴住已知形状、没有碎片，没过核查就退回小平面版"""

from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("gmsh")

from analysis.fea import geometry, trust
from analysis.fea.topology import patches, skin, smooth, solid
from analysis.fea.topology import study as TS


def _cube(n: int = 3):
    """立方体表面分成 n×n 的四边形，鼓成球：八个角是三条棱相交的点"""
    key, pts, quads = {}, [], []

    def at(p):
        k = tuple(p)
        if k not in key:
            key[k] = len(pts)
            pts.append(np.array(p) / n * 2 - 1)
        return key[k]
    for ax in range(3):
        for side in (0, n):
            for i in range(n):
                for j in range(n):
                    c = []
                    for a, b in ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)):
                        p = [0, 0, 0]
                        p[ax], p[(ax + 1) % 3], p[(ax + 2) % 3] = side, a, b
                        c.append(at(p))
                    quads.append(c if side else c[::-1])
    x = np.array(pts)
    return x / np.linalg.norm(x, axis=1)[:, None] * 10, np.array(quads)


def _field(fn, half=20.0, h=1.0):
    """已知形状的光滑场：fn(点) 给出带符号的距离（里面为正），等值 0.5"""
    n = round(2 * half / h)
    base = np.full(3, -half + h / 2)
    x = np.stack(np.meshgrid(*[base[k] + h * np.arange(n) for k in range(3)], indexing="ij"), -1)
    return smooth.Field(np.clip(0.5 + fn(x) / (4 * h), 0, 1), base, np.full(3, h), 0.5)


BOX = [-14.0, -14.0, -14.0, 14.0, 14.0, 14.0]


def _volume(p, t):
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    return abs(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6)


def test_surfaces_are_tangent_around_irregular_points():
    """三条棱相交的点周围，常规拼法有折角（真零件上到 25°）（应力奇异线，网格越密应力越高）；重解后折角为 0，形状几乎不动"""
    x, f = _cube()
    Q = patches.Quads(f, len(x))
    B = patches.cubic(Q, patches.fit(Q, x))
    before, _ = patches.folds(Q, list(B))
    _, net = skin.nets(x, f, x)
    after, _ = patches.folds(Q, net)
    assert (Q.valence == 3).sum() == 8 and before.max() > 1 and after.max() < 1e-3
    p, t = skin.sample(net)
    assert np.abs(np.linalg.norm(p, axis=1) - 10).max() < 0.35
    assert np.linalg.norm(Q.limit() @ patches.fit(Q, x) - x, axis=1).max() < 0.03          # 角点落在要求的位置
    assert _volume(p, t) == pytest.approx(4 / 3 * math.pi * 1000, rel=0.03)


def test_two_neighbouring_irregular_points_are_solved_together():
    x, f = _cube(1)                                                 # 每条棱两头都是三条棱相交的点
    _, net = skin.nets(x, f, x)
    ang, _ = patches.folds(patches.Quads(f, len(x)), net)
    assert ang.max() < 1e-3 and all(len(n) == patches.DEGREE + 1 for n in net)


@pytest.mark.parametrize("name,fn,volume", [
    ("球", lambda x: 10 - np.linalg.norm(x, axis=-1), 4 / 3 * math.pi * 1000),
    ("圆环", lambda x: 4 - np.hypot(np.hypot(x[..., 0], x[..., 1]) - 9, x[..., 2]), 2 * math.pi**2 * 9 * 16),
])
def test_known_shapes(name, fn, volume):
    """标准题 1：球、圆环。体积对解析值 0.5 %，偏差在十分之一格以内，最尖处不比真形状尖太多"""
    S = skin.Shape(_field(fn), BOX)
    p, t = S.triangles()
    q, f = skin.quads(p, t, 2.5)
    Q, net = skin.nets(q, f, skin._relax(S, S.pull(q), f))
    x, tri = skin.sample(net, 13)
    assert _volume(x, tri) == pytest.approx(volume, rel=5e-3), name
    assert np.abs(fn(x)).max() < 0.15 and patches.folds(Q, net)[0].max() < 1e-3
    assert min(patches.sharpest(np.stack([n for n in net if len(n) == d]))[0].min() for d in {len(n) for n in net}) > 1.5


def test_flattened_quads_are_evened_out_before_fitting():
    """压扁的四边形让曲面打结，曲率半径小到微米，网格划不动（12-29）：抹匀后恢复；不抹能被尖锐检查发现"""
    S = skin.Shape(_field(lambda x: 10 - np.linalg.norm(x, axis=-1)), BOX)
    x, f = _cube(5)
    bad = x.copy()
    r = f[0]
    bad[r[0]] = bad[r[2]] + 0.03 * (bad[r[0]] - bad[r[2]])           # 把一个角拉到对角旁边
    bad = S.pull(bad)
    tight = lambda y: min(patches.sharpest(np.stack([n for n in skin.nets(y, f, y)[1] if len(n) == d]))[0].min() for d in (4, 6))
    assert tight(bad) < 0.5 and tight(skin._relax(S, bad, f)) > 3


def test_bad_quad_meshes():
    x, f = _cube(2)
    with pytest.raises(patches.PatchFailed, match="没有封闭"):
        patches.Quads(f[:-1], len(x))
    with pytest.raises(patches.PatchFailed, match="三角形"):
        patches.Quads(np.vstack([f[:-1], [f[-1][0], f[-1][1], f[-1][2], f[-1][2]]]), len(x))
    # 一个四边形拆成两个、中间夹一个只连两条棱的点：合回去
    a, b, c, d = f[0]
    y = np.vstack([x, x[[a, c]].mean(0)])
    g = np.vstack([f[1:], [a, b, c, len(x)], [a, len(x), c, d]])
    q, k = skin._drop_doublets(y, g)
    assert len(q) == len(x) and len(k) == len(f) and patches.Quads(k, len(q)).valence.min() == 3


def _part(tmp_path, box=(-14, -14, -14, 28, 28, 8)):
    """方板（球从上面冒出去）：求交后留下球冠以下的一块"""
    p = tmp_path / "part.step"
    with geometry._LOCK:
        g = geometry._gmsh()
        g.clear()
        g.model.add("p")
        g.model.occ.addBox(*box)
        g.model.occ.synchronize()
        g.write(str(p))
        g.clear()
    f, info = geometry.faces(str(p))
    return {"step_path": str(p), "bbox": info["bbox_mm"], "faces": {q["id"]: q for q in f}}


def test_solid_has_no_leftovers_or_slivers(tmp_path):
    """与零件求交：体积对解析值，文件里只有这一个实体的面（散的曲面片混进去，网格去划它们就停不下来，12-29），没有零点零几毫米的棱"""
    M = _part(tmp_path)
    F = _field(lambda x: 10 - np.linalg.norm(x, axis=-1))
    got = skin.build(M, F, 8.0, tmp_path / "s.step")
    # 球 R10 在 z ≤ −6 的一截：球冠高 4
    want = math.pi * 16 * (30 - 4) / 3
    assert got["volume_mm3"] == pytest.approx(want, rel=1e-2) and got["solids"] == 1 and got["fold_max_deg"] < 1e-3
    faces, _ = geometry.faces(str(tmp_path / "s.step"))
    assert len(faces) == got["facets"] < got["patches"] and got["shortest_mm"] > skin.EDGE_MIN * got["edge_mm"]
    items = skin.checks({**M, "active": np.ones((28, 28, 8), bool), "n": (28, 28, 8), "size": (1, 1, 1), "origin": np.array([-14.0, -14, -14])}, got, want, 3.0, 0.8, 0.01)
    assert all(i["verdict"] == trust.PASS for i in items if i["name"] != "最小壁厚"), items          # 球冠的边本来就薄到 0
    assert skin.checks({**M, "active": np.ones((28, 28, 8), bool), "n": (28, 28, 8), "size": (1, 1, 1), "origin": np.array([-14.0, -14, -14])}, got, 1.1 * want, 3.0, 0.8, 0.01)[3]["verdict"] == trust.FAIL


def test_reason_is_given_when_no_density_works(tmp_path, monkeypatch):
    M, tried = _part(tmp_path), []
    monkeypatch.setattr(solid, "write_step", lambda *_a, **_k: tried.append(1) or {"shortest_mm": 0.001})
    with pytest.raises(skin.SkinFailed, match="碎片"):
        skin.build(M, _field(lambda x: 10 - np.linalg.norm(x, axis=-1)), 8.0, tmp_path / "s.step")
    assert len(tried) == len(skin.FINER)
    monkeypatch.setattr(skin, "available", lambda: False)
    with pytest.raises(skin.SkinFailed, match="没有装"):
        skin.build(M, None, 8.0, tmp_path / "s.step")


@pytest.mark.parametrize("spec,want", [({}, True), ({"cad": False}, False), ({"manufacturing": {"uniform_along": "y"}}, False), ({"manufacturing": {"access": ["+z"]}}, True)])
def test_which_results_get_smooth_surfaces(spec, want):
    assert skin.wanted(spec) is want


def test_failed_smooth_solid_falls_back_and_says_why(monkeypatch, tmp_path):
    """没做成、自己的核查没过：都不给 STEP，说明里有原因"""
    spec = {"min_size_mm": 8.0}
    monkeypatch.setattr(skin, "build", lambda *_a, **_k: (_ for _ in ()).throw(skin.SkinFailed("曲面有一处太尖")))
    cad, step = TS._smooth_solid({}, None, 1.0, spec, tmp_path, 0.35)
    assert step is None and not cad["adopted"] and "太尖" in cad["reason"] and "小平面版" in cad["reason"]
    got = {"facets": 9, "volume_mm3": 2.0, "deviation_99_mm": 0.1, "deviation_max_mm": 0.2, "fold_max_deg": 0.0, "radius_min_mm": 2.0}
    monkeypatch.setattr(skin, "build", lambda *_a, **_k: got)
    monkeypatch.setattr(skin, "checks", lambda *_a: [trust.item("体积", trust.FAIL, "与小平面版差 +9.00 %（限 2 %）")])
    cad, step = TS._smooth_solid({}, None, 1.0, spec, tmp_path, 0.35)
    assert step is None and "体积" in cad["reason"] and cad["faces"] == 9
    monkeypatch.setattr(skin, "checks", lambda *_a: [trust.item("体积", trust.PASS, "")])
    cad, step = TS._smooth_solid({}, None, 1.0, spec, tmp_path, 0.35)
    assert step and "reason" not in cad and not cad["adopted"]                 # 复核过了才算用上

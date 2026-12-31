"""等截面的优化结果变成草图加拉伸（细则-F22 PR 3，ADR-0362）：已知的半径、长度、孔距要还原回来，段与段相切，做不成就换光滑曲面"""

from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("gmsh")

from analysis.fea import geometry
from analysis.fea.topology import profile, smooth
from analysis.fea.topology import study as TS

AX = 1                                                              # 沿 y 拉伸，截面坐标 (z, x)


def _part(tmp_path, u=60.0, v=100.0, t=20.0, holes=(), extra=False):
    """u×v×t 的板，带原来就有的孔 (u, v, r)；extra：多一个只在半截厚度上的凸台"""
    with geometry._LOCK:
        gmsh = geometry._gmsh()
        gmsh.clear()
        gmsh.model.add("t")
        occ = gmsh.model.occ
        body = [(3, occ.addBox(0, 0, 0, v, t, u))]
        for a, b, r in holes:
            body, _ = occ.cut(body, [(3, occ.addCylinder(b, 0, a, 0, t, 0, r))])
        if extra:
            body, _ = occ.fuse(body, [(3, occ.addBox(v, 0, 10, 5, t / 2, 20))])
        occ.synchronize()
        path = str(tmp_path / "part.step")
        gmsh.write(path)
    fs, info = geometry.faces(path)
    return {"faces": {f["id"]: f for f in fs}, "bbox": info["bbox_mm"], "step_path": path}


def _field(sdf, h=1.0, lo=(-15, -5, -15), hi=(115, 25, 75)):
    lo, hi = np.array(lo, float), np.array(hi, float)
    n = np.round((hi - lo) / h).astype(int)
    x = np.stack(np.meshgrid(*[lo[k] + h / 2 + h * np.arange(n[k]) for k in range(3)], indexing="ij"), -1)
    return smooth.Field(np.clip(0.5 + sdf(x[..., 2], x[..., 0]) / (6 * h), 0, 1), lo + h / 2, np.full(3, h), 0.5)


def _box(u, v, c, half, r):
    """圆角矩形，里面为正"""
    a, b = np.abs(u - c[0]) - half[0] + r, np.abs(v - c[1]) - half[1] + r
    return r - np.hypot(np.maximum(a, 0), np.maximum(b, 0)) - np.minimum(np.maximum(a, b), 0)


def _disk(u, v, c, r):
    return r - np.hypot(u - c[0], v - c[1])


def _turn(e, at):
    """一条边在起点（0）或终点（1）处的走向"""
    p = np.array(e["start"] if at == 0 else e["end"])
    if e["kind"] == "line":
        d = np.array(e["end"]) - np.array(e["start"])
    else:
        r = p - np.array(e["center"])
        d = np.array([-r[1], r[0]]) * (1 if e["ccw"] else -1)
    return d / np.hypot(*d)


def test_known_plate_comes_back(tmp_path):
    """圆角矩形外形 R10、两个 φ16 孔、孔距 40：全在板里面，一条原来的边都没有借到"""
    f = _field(lambda u, v: np.minimum(_box(u, v, (30, 50), (22, 42), 10), -np.maximum(_disk(u, v, (30, 30), 8), _disk(u, v, (30, 70), 8))))
    got = profile.build(_part(tmp_path), f, 10.0, AX, tmp_path / "o.step")
    outer, *inner = got["sketch"]["rings"]
    arcs = [e for e in outer if e["kind"] == "arc"]
    lines = sorted(math.dist(e["start"], e["end"]) for e in outer if e["kind"] == "line")
    assert len(arcs) == 4 and len(lines) == 4
    assert all(abs(a["radius_mm"] - 10) < 0.1 for a in arcs)
    p = np.array([e["start"] for e in outer])
    assert np.allclose(np.ptp(p, axis=0), [44, 84], atol=0.1)
    assert np.allclose(lines, [24, 24, 64, 64], atol=0.6)
    assert [len(r) for r in inner] == [1, 1] and all(r[0]["kind"] == "circle" and abs(r[0]["radius_mm"] - 8) < 0.1 for r in inner)
    c = sorted((r[0]["center"] for r in inner), key=lambda c: c[1])
    assert abs(math.dist(*c) - 40) < 0.1
    area = 44 * 84 - (4 - math.pi) * 100 - 2 * math.pi * 64
    assert abs(got["volume_mm3"] / (20 * area) - 1) < 0.005


def test_similar_arcs_side_by_side_become_one():
    """椭圆：四段圆弧就够。起点把一段切成两半（半径一样的两段弧接在一起），人改其中一个半径草图就接不上（12-29 界面走查发现，修之前是 5 段）"""
    f = _field(lambda u, v: (1 - np.hypot((u - 30) / 26, (v - 50) / 20)) * math.sqrt(26 * 20))
    s = profile.Section(f, [0, 0, 0, 100, 20, 60], AX)
    _l, k, _start, off = profile._fit(s, profile._along(s.outlines(0.5)[0], 1.0, True), True, 0.5, 2.0)
    assert len(k) == 4 and off < 0.15
    assert min(max(a / b, b / a) for a, b in zip(k, np.roll(k, 1))) > 1.2


def test_walls_and_holes_of_the_part_are_kept_exactly(tmp_path):
    """通到板边的臂：板边用原来的直线，原来的孔一丝不动；新边之间处处相切"""
    part = _part(tmp_path, holes=((30, 12, 6),))
    f = _field(lambda u, v: np.maximum(_box(u, v, (30, -10), (18, 45), 12), _box(u, v, (30, 60), (8, 80), 4)))
    got = profile.build(part, f, 8.0, AX, tmp_path / "o.step")
    outer, hole = got["sketch"]["rings"]
    assert hole == [{"kind": "circle", "center": pytest.approx([30, 12], abs=1e-6), "radius_mm": pytest.approx(6, abs=1e-6)}]
    p = np.array([e["start"] for e in outer])
    assert p[:, 1].min() == pytest.approx(0, abs=1e-6) and p[:, 1].max() == pytest.approx(100, abs=1e-6)
    wall = lambda q: min(abs(q[1]), abs(q[1] - 100)) < 1e-6
    for a, b in zip(outer, outer[1:] + outer[:1]):
        assert np.allclose(a["end"], b["start"], atol=1e-6)
        if not wall(a["end"]):
            assert _turn(a, 1) @ _turn(b, 0) > 1 - 1e-9


def test_step_has_only_the_solid(tmp_path):
    f = _field(lambda u, v: _box(u, v, (30, 50), (22, 42), 10))
    out = tmp_path / "o.step"
    got = profile.build(_part(tmp_path), f, 10.0, AX, out)
    fs, _info = geometry.faces(str(out))
    assert len(fs) == got["facets"] == 10 and {f["kind"] for f in fs} == {"plane", "cylinder"}
    assert not (text := out.read_text()).count("GEOMETRIC_CURVE_SET") and text.count("MANIFOLD_SOLID_BREP") == 1


def test_one_arc_is_one_face_even_past_a_half_turn(tmp_path):
    """大半圈的弧在草图里是一段，实体上也只能是一个面：不然放进 FreeCAD 时面对不上号（12-29 界面走查发现）"""
    f = _field(lambda u, v: np.maximum(_disk(u, v, (30, 70), 18), _box(u, v, (30, 30), (8, 50), 3)))
    out = tmp_path / "o.step"
    sk = profile.build(_part(tmp_path), f, 10.0, AX, out)["sketch"]
    big = [e for e in sk["rings"][0] if e["kind"] == "arc" and e["radius_mm"] > 15]
    assert len(big) == 1 and abs(big[0]["radius_mm"] - 18) < 0.2
    assert len(geometry.faces(str(out))[0]) == 2 + sum(len(r) for r in sk["rings"])


def test_part_that_is_not_a_plain_extrusion_says_so(tmp_path):
    part = _part(tmp_path, extra=True)
    with pytest.raises(profile.ProfileFailed, match="不是沿y 方向一拉到底"):
        profile.build(part, _field(lambda u, v: _box(u, v, (30, 50), (22, 42), 10)), 10.0, AX, tmp_path / "o.step")


def test_two_pieces_are_refused(tmp_path):
    with pytest.raises(profile.ProfileFailed, match="断成 2 块"):
        profile.build(_part(tmp_path), _field(lambda u, v: np.maximum(_disk(u, v, (30, 25), 15), _disk(u, v, (30, 75), 15))), 10.0, AX, tmp_path / "o.step")


@pytest.mark.parametrize("spec,want", [({}, ["surface"]), ({"manufacturing": {"access": ["+z"]}}, ["surface"]), ({"manufacturing": {"uniform_along": "y"}}, ["sketch", "surface"])])
def test_which_model_is_tried(monkeypatch, spec, want):
    """等截面先试草图；没做成换光滑曲面，两边的原因都留着"""
    tried = []
    monkeypatch.setattr(TS, "_sketch_solid", lambda *a: tried.append("sketch") or ({"kind": "sketch", "adopted": False, "reason": "甲"}, None))
    monkeypatch.setattr(TS, "_smooth_solid", lambda *a: tried.append("surface") or ({"kind": "surface", "adopted": False, "reason": "乙"}, None))
    cad, step = TS._cad({}, None, 1.0, spec, "", 0.35)
    assert tried == want and step is None and cad["reason"] == "乙" and cad.get("sketch_reason") == ("甲" if "sketch" in want else None)


@pytest.mark.parametrize("flip", [False, True])
def test_holes_are_cut_whichever_way_the_outline_runs(flip):
    """外圈顺着走、倒着走，孔都是挖掉（12-29 L 形支架查出：倒着走时孔被加了上去，退到了光滑曲面）"""
    p = [[0, 0], [60, 0], [60, 40], [0, 40]]
    p = p[::-1] if flip else p
    ring = [{"kind": "line", "start": a, "end": b} for a, b in zip(p, p[1:] + p[:1])]
    with geometry._LOCK:
        gmsh = geometry._gmsh()
        gmsh.clear()
        gmsh.model.add("t")
        n = profile._face(gmsh, [ring, [{"kind": "circle", "center": [20, 20], "radius_mm": 5}], [{"kind": "circle", "center": [45, 20], "radius_mm": 8}]], AX, 3.0)
        assert gmsh.model.occ.getMass(2, n) == pytest.approx(2400 - math.pi * (25 + 64), rel=1e-9)

"""ADR-0260 S40：提速不改结果；模型歪一点点先转正。零件都是现场搭的"""

from __future__ import annotations

import json
import math
import random

import pytest

pytest.importorskip("OCP")

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import (
    BRepPrimAPI_MakeBox,
    BRepPrimAPI_MakeCylinder,
    BRepPrimAPI_MakeSphere,
)
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Lin, gp_Pnt, gp_Trsf
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopAbs import TopAbs_IN

from tools.fixture_m1 import extract_part_occ as X
from tools.fixture_m1 import rays as RY
from tools.fixture_m1 import redesign as RD


def _hub():
    """带孔、带键槽、带一个球窝的盘"""
    z = gp_Dir(0, 0, 1)
    s = BRepAlgoAPI_Fuse(BRepPrimAPI_MakeCylinder(60.0, 12.0).Shape(), BRepPrimAPI_MakeCylinder(25.0, 40.0).Shape()).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(12.0, 40.0).Shape()).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeBox(gp_Pnt(10, -3, -1), gp_Pnt(16, 3, 41)).Shape()).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeSphere(gp_Pnt(-45, 0, 12), 6.0).Shape()).Shape()
    for k in range(5):
        a = 0.3 + 2 * math.pi * k / 5
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(42 * math.cos(a), 42 * math.sin(a), 0), z), 4.0, 12.0).Shape()).Shape()
    return s


def _turn(s, deg, axis=(0.3, 1.0, 0.0)):
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(*axis)), math.radians(deg))
    return BRepBuilderAPI_Transform(s, t, True).Shape()


def _step(s, path) -> str:
    w = STEPControl_Writer()
    w.Transfer(s, STEPControl_AsIs)
    w.Write(str(path))
    return str(path)


@pytest.fixture(scope="module")
def hub():
    return _hub()


def test_rays_match_the_kernel(hub):
    """筛过面的求交、判里外，和几何库原来的逐条对：一条都不许差。有一批点专门放在离表面零点零几毫米的地方"""
    q, rnd, old = RY.Rays(hub), random.Random(40), IntCurvesFace_ShapeIntersector()
    old.Load(hub, 1e-4)
    dirs = [(0.0, 0.0, 1.0), (0.0, -1.0, 0.0), (0.6, 0.8, 0.0), RY.Rays(hub).skew[0]]
    seen = set()
    for i in range(400):
        p, d = [rnd.uniform(-62, 62), rnd.uniform(-62, 62), rnd.uniform(-2, 42)], dirs[i % 4]
        a, b = (-1e5, 1e5) if i % 3 else (0.05, rnd.uniform(1, 60))
        old.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), a, b)
        want = sorted(old.WParameter(k + 1) for k in range(old.NbPnt()))
        got = q.line(p, d, a, b)
        assert len(got) == len(want) and all(abs(x - y) < 1e-7 for x, y in zip(got, want, strict=True)), (p, d)
        if want and i % 2:
            w = rnd.choice(want) + rnd.choice((-1, 1)) * rnd.choice((5e-5, 5e-4, 3e-3, 0.05))
            p = [x + w * y for x, y in zip(p, d, strict=True)]
        q.at.Perform(gp_Pnt(*p), 1e-4)
        inside = q.at.State() == TopAbs_IN
        seen.add(inside)
        assert q.inside(p) is inside, p
    assert seen == {True, False} and 0 < q.asked < 100                 # 贴着面的才退回几何库


def test_part_hits_do_not_depend_on_where_the_ray_starts(hub, tmp_path):
    q = RD.Part(_step(hub, tmp_path / "hub.step"))
    full = q.hits((-30.0, -70.0, 6.0), (0.0, 1.0, 0.0), 140.0)
    assert len(full) >= 2 and len(full) % 2 == 0
    part = q.hits((-30.0, -70.0 + full[0] + 1.0, 6.0), (0.0, 1.0, 0.0), 1e3)
    assert part == pytest.approx([w - full[0] - 1.0 for w in full[1:]]) and len(q.lines) == 1
    assert q.hits((-30.0, -70.0, 6.0), (0.0, 1.0, 0.0), full[0] / 2) == []
    with pytest.raises(ValueError, match="坐标轴"):
        q.hits((0.0, 0.0, 0.0), (0.6, 0.8, 0.0), 10.0)


def test_a_slightly_tilted_model_is_straightened_and_keeps_its_shape(hub, tmp_path):
    """赛车制动盘歪 0.04° 就认不出朝下的端面（修之前红）：转正以后端面法向正好在轴上，体积、面数不变"""
    a, b = X.extract(_step(hub, tmp_path / "a.step")), X.extract(_step(_turn(hub, 0.04), tmp_path / "b.step"))
    assert "turned_deg" not in a and b["turned_deg"] == pytest.approx(0.04, abs=1e-3)
    assert len(a["faces"]) == len(b["faces"]) and b["volume_mm3"] == pytest.approx(a["volume_mm3"], rel=1e-6)
    for g in (a, b):
        big = max((f for f in g["faces"] if f["surface"] == "plane"), key=lambda f: f["area_mm2"])
        assert max(abs(x) for x in big["normal"]) == pytest.approx(1.0, abs=1e-12)


def test_designed_slopes_and_big_tilts_are_left_alone(hub):
    assert X.straight(hub)[1] == 0.0 and X.straight(_turn(hub, 0.3))[1] == 0.0
    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(100, 60, 20)).Shape()
    wedge = _turn(BRepPrimAPI_MakeBox(gp_Pnt(-5, -5, 19.9), gp_Pnt(50, 65, 30)).Shape(), 0.05, (0.0, 1.0, 0.0))
    assert X.straight(BRepAlgoAPI_Cut(box, wedge).Shape())[1] == 0.0          # 底面在轴上，只有半个顶面斜 0.05°：是设计的
    got, deg = X.straight(_turn(_turn(box, 0.05, (0.0, 1.0, 0.0)), 0.03, (0.0, 0.0, 1.0)))      # 两个方向都歪，两个都转正
    assert deg == pytest.approx(math.hypot(0.05, 0.03), abs=2e-3)
    assert all(max(abs(d)) == pytest.approx(1.0, abs=1e-12) for d, _ in X._directions(got))


def test_tidied_model_is_reused_and_reads_back_the_same(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(X.tempfile, "tempdir", str(tmp_path))
    f = _step(hub, tmp_path / "hub.step")
    first = X.extract(f)
    monkeypatch.setattr(X, "raw_step", lambda p: pytest.fail("第二次不该再整理"))
    assert json.dumps(X.extract(f)) == json.dumps(first)
    monkeypatch.undo()
    monkeypatch.setattr(X.tempfile, "tempdir", str(tmp_path))
    other = X.extract(_step(_turn(hub, 90, (0.0, 0.0, 1.0)), f))               # 同名、内容换了：不许拿旧的
    assert other["step_sha256"] != first["step_sha256"] and other["centroid_mm"] != first["centroid_mm"]

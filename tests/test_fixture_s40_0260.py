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


@pytest.mark.parametrize("deg", [0.05, 0.09])
def test_a_wedge_keeps_its_flat_base(deg):
    """整个顶面设计成斜的，面积比底面大一点点：修之前把整件转到斜面上，底面反而歪了"""
    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(100, 60, 20)).Shape()
    cut = _turn(BRepPrimAPI_MakeBox(gp_Pnt(-5, -5, 19.5), gp_Pnt(105, 65, 30)).Shape(), deg, (0.0, 1.0, 0.0))
    assert X.straight(BRepAlgoAPI_Cut(box, cut).Shape())[1] == 0.0


def test_unfinished_merge_is_not_kept(tmp_path, monkeypatch):
    """机器忙、并面没算完的样子不许存下来：修之前以后每次都读到它"""
    monkeypatch.setattr(X.tempfile, "tempdir", str(tmp_path))
    two = BRepAlgoAPI_Fuse(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(20, 20, 20)).Shape(), BRepPrimAPI_MakeBox(gp_Pnt(20, 0, 0), gp_Pnt(50, 20, 20)).Shape()).Shape()
    f = _step(two, tmp_path / "two.step")
    monkeypatch.setattr(X, "UNIFY_S", 0.0)
    assert len(X.extract(f)["faces"]) == 10
    monkeypatch.setattr(X, "UNIFY_S", 60.0)
    X._STUCK.clear()
    assert len(X.extract(f)["faces"]) == 6
    for p in (tmp_path / f"fap-tidy-{X.os.getuid()}").iterdir():         # 存坏了：重算，不报错
        p.write_bytes(p.read_bytes()[: p.stat().st_size // 2])
    assert len(X.extract(f)["faces"]) == 6


def test_weak_roots_are_told_without_merging(tmp_path, monkeypatch):
    """提前判“耳根不够”和先合并再判，逐个摆法对"""
    monkeypatch.setattr(RD, "STEPS", tmp_path)
    monkeypatch.setattr(RD, "HOME", tmp_path)
    monkeypatch.setattr(RD.I, "_write", lambda *a, **k: None)
    s = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(150, 90, 60)).Shape()
    for x in range(20, 150, 22):                               # 侧面开槽：耳只接上一部分
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeBox(gp_Pnt(x, -1, -1), gp_Pnt(x + 9, 30, 61)).Shape()).Shape()
    f, p, seen = _step(s, tmp_path / "rack.step"), RD.rules(), []
    q, g = RD.Part(f), X.extract(f)
    for th, t in (("M12", 12), ("M16", 25)):
        for k, r in enumerate(RD.plate_lugs_at(q, th, p, t)[:6]):
            early = RD.too_weak(r, "rack", q, g, p["embed_mm"])
            g2, turn = RD.saved(RD.fused(q, r["boxes"]), f"{th}-{k}")[2], RD._turn(r["up"], r["sign"])
            late = RD.root_check(r, "rack", g2, turn, (0.0, 0.0, 0.0))["status"] != "pass"
            if not late:
                r = {**r, "roots": RD.joined(q, r, p["embed_mm"])}
                late = any(min(x[3]) <= 0 for x in r["roots"]) or RD.root_check(r, "rack", g2, turn, (0.0, 0.0, 0.0))["status"] != "pass"
            touch = max(r["sign"] * x[r["up"]] for b in r["boxes"] for x in b) > max(r["sign"] * v[r["up"]] for v in g["bbox_mm"]) - 0.1
            assert early == (late and not touch)
            seen.append(early)
    assert set(seen) == {True, False}


def test_a_part_exported_as_it_sits_in_the_assembly(hub):
    """整件斜着放（赛车轮毂歪 0.12°、1°，别的有歪 40° 的）：第八、九次盲测里两件因此被说成没有竖直的圆柱（修之前红）"""
    for deg in (0.12, 1.0, 40.0):
        got, turned = X.straight(_turn(hub, deg))
        assert turned > 0.1 and max(abs(X._directions(got)[0][0])) == pytest.approx(1.0, abs=1e-12)
        assert X._volume(got) == pytest.approx(X._volume(hub), rel=1e-6)


def test_designed_slopes_are_left_alone(hub):
    assert X.straight(hub)[1] == 0.0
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

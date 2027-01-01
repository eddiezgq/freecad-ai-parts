"""ADR-0260 S25：盲测 20 件。读件（样条写的标准面、切成两半的圆柱）、轴模板的三档 V 形块、带偏心孔的圆件、成绩单。"""
import itertools
import json
import math
from pathlib import Path

import pytest

from engine.fixture import axle as AX
from engine.fixture import family as F
from engine.fixture import site as T
from tests.test_fixture_axle_bore_0260 import _run, _shaft
from tests.test_fixture_endcyl_0260 import kit  # noqa: F401
from tools.fixture_m1 import blind as B
from tools.fixture_m1 import drilled as DR

ROOT = Path(__file__).resolve().parents[1]
S25 = ROOT / "examples/fixtures/blind-s25"
S26 = ROOT / "examples/fixtures/blind-s26"
S27 = ROOT / "examples/fixtures/blind-s27"
S28 = ROOT / "examples/fixtures/blind-s28"


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 读件
@pytest.fixture(scope="module")
def occ():
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from tools.fixture_m1 import extract_part_occ as X
    block = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(60.0, 40.0, 20.0).Shape(), BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 20, -1), gp_Dir(0, 0, 1)), 6.0, 30.0).Shape()).Shape()
    return X, block


def _faces(X, shape):
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    return [X.face_summary(i, TopoDS.Face_s(f)) for i, f in enumerate(X._items(shape, TopAbs_FACE))]


def test_planes_and_holes_written_as_splines_are_read_as_planes_and_holes(occ):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    X, block = occ
    spl = BRepBuilderAPI_NurbsConvert(block, True).Shape()
    assert {f["surface"] for f in _faces(X, spl)} == {"other"}
    was, got = _faces(X, block), _faces(X, X.canonical(spl))
    assert sorted(f["surface"] for f in got) == sorted(f["surface"] for f in was) == ["cylinder"] + ["plane"] * 6
    hole = next(f for f in got if f["surface"] == "cylinder")
    assert hole["inner"] and hole["radius_mm"] == pytest.approx(6.0, abs=1e-6)                  # 还是孔，没翻成凸台
    a, b = ([(f["normal"], f["center"]) for f in q if f["surface"] == "plane"] for q in (got, was))
    for n, c in b:                                             # 法向都还朝外，位置没动（面心是数值积分，差百分之几毫米）
        assert sum(math.dist(n, m) < 1e-6 and math.dist(c, e) < 0.02 for m, e in a) == 1
    assert X._volume(X.canonical(spl)) == pytest.approx(60 * 40 * 20 - math.pi * 36 * 20, rel=1e-6)


def test_real_freeform_and_clean_parts_are_left_alone(occ):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    X, block = occ
    assert X.canonical(block).IsSame(block) and X.whole(block).IsSame(block)
    ring = BRepBuilderAPI_NurbsConvert(BRepPrimAPI_MakeTorus(30.0, 5.0).Shape(), True).Shape()
    assert X.canonical(ring).IsSame(ring)                                                      # 圆环不换：换了也用不上，不动


def test_a_cylinder_cut_in_halves_is_joined(occ):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    X, _ = occ
    half = lambda s: BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1), gp_Dir(s, 0, 0)), 10.0, 30.0, math.pi).Shape()
    two = BRepAlgoAPI_Fuse(half(1), half(-1)).Shape()
    assert sum(f["surface"] == "cylinder" for f in _faces(X, two)) == 2
    one = _faces(X, X.whole(two))
    assert sorted(f["surface"] for f in one) == ["cylinder", "plane", "plane"]
    assert next(f for f in one if f["surface"] == "cylinder")["area_mm2"] == pytest.approx(2 * math.pi * 10 * 30, rel=1e-6)


def test_face_numbers_given_to_the_fem_match_the_file_it_reads(occ, tmp_path):
    """整理过的零件面号和原文件不同：有限元要读对得上号的那份，否则力会加到别的面上"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    X, block = occ

    def write(shape, name):
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        w.Write(str(tmp_path / name))
        return str(tmp_path / name)
    half = lambda s: BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1), gp_Dir(s, 0, 0)), 10.0, 30.0, math.pi).Shape()
    split = BRepAlgoAPI_Cut(BRepAlgoAPI_Fuse(half(1), half(-1)).Shape(), BRepPrimAPI_MakeBox(gp_Pnt(-20, 6, 20), 40.0, 20.0, 20.0).Shape()).Shape()
    p = write(split, "split.step")
    g = X.extract(p)
    assert len(g["faces"]) < len(X._items(X.raw_step(p), X.TopAbs_FACE))
    path, h = X.matched_step(p, g, str(tmp_path / "out.step"))
    assert path != p
    got = _faces(X, X.raw_step(path))
    for f in h["faces"]:
        assert math.dist(got[f["index"]]["center"], f["center"]) < 0.02 and got[f["index"]]["surface"] == f["surface"]
    q = write(block, "clean.step")                             # 本来就整齐的零件照旧读原文件
    g = X.extract(q)
    assert X.matched_step(q, g, str(tmp_path / "o2.step")) == (q, g)
    with pytest.raises(ValueError, match="对不上号"):
        X.matched_step(q, {**g, "faces": g["faces"][:-1]}, str(tmp_path / "o3.step"))


def test_a_face_that_cannot_be_meshed_rejects_the_conversion(occ, monkeypatch):
    """有的锥面换完几何检查、体积都对，却剖不出网格：先退到不换锥面，再不行用原样"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    X, block = occ
    spl = BRepBuilderAPI_NurbsConvert(block, True).Shape()
    monkeypatch.setattr(X, "_meshed", lambda s: False)
    assert X.canonical(spl).IsSame(spl)
    n = []
    monkeypatch.setattr(X, "_meshed", lambda s: n.append(1) or len(n) == 2)
    assert not X.canonical(spl).IsSame(spl) and len(n) == 2


# ---------------------------------------------------------------- 模板：碰了换下一种
def test_exact_recheck_moves_on_to_the_next_layout(occ, kit, tmp_path):  # noqa: F811
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from tools.fixture_m1 import crush as KR
    w = STEPControl_Writer()
    w.Transfer(BRepPrimAPI_MakeBox(160.0, 120.0, 30.0).Shape(), STEPControl_AsIs)
    w.Write(str(tmp_path / "b.step"))
    g = occ[0].extract(str(tmp_path / "b.step"))
    got = {}
    for k in (0, 2):                                           # 复核先否掉前 k 套
        f, seen = KR.firm(str(tmp_path / "b.step")), []
        real = f.exact
        f.exact = lambda p, k=k, seen=seen, real=real: seen.append(p) or (["支承1 和零件重叠 9.9 mm³"] if len(seen) <= k else real(p))
        p = _run(T, "site-S3", g, kit, firm=f, need=1.0, hold=lambda q: 2.0)
        assert p.ok and len(seen) == k + 1 and p is seen[-1]
        got[k] = [(q.name, q.origin) for q in p.pieces]
    assert got[0] != got[2]


# ---------------------------------------------------------------- 轴
def test_v_block_length_steps(kit):  # noqa: F811
    p = DR.first_plates(_shaft(), kit[0])[0]
    plate = F.drilled_plate(400.0, 300.0, p).comp
    Ls = [F.v_block_side_flange(20.0, 20.0, plate, None, 60.0, True, k)[1].L for k, _n in AX.SHAPES]
    d = F._plate_thread(plate)[2]
    assert Ls[0] == F.v_block_side_flange(20.0, 20.0, plate, None, 60.0, True)[1].L and Ls[1] < Ls[0] < Ls[2]
    assert all(q >= k * d and q % 5 == 0 for q, (k, _n) in zip(Ls, AX.SHAPES, strict=True))


def test_long_vees_carry_two_straps_each_right_above_their_contacts(kit):  # noqa: F811
    seen = []
    p = _run(AX, "axle-VV", _shaft([(0.0, 160.0, 30.0), (160.0, 200.0, 36.0), (200.0, 360.0, 30.0)]), kit, need=10.0, hold=lambda q: seen.append(q) or float(len([r for r in q.system.rows if r.role == "clamp"])))
    assert p.ok, p.why
    cl = [r for r in p.system.rows if r.role == "clamp"]
    assert len(cl) == 4 and not p.clashes                      # 一块压板的先试过，不够才换成两块
    assert len([r for r in seen[0].system.rows if r.role == "clamp"]) == 2
    vee = [r for r in p.system.rows if r.contact == "short_v"]
    assert len(vee) == 8 and len({r.name for r in vee}) == 8 and sum(r.in_rank for r in vee) == 4      # 同一条接触线上的第二组只传力，不算多出来的定位
    for r in cl:
        assert len([q for q in vee if abs(q.point[0] - r.point[0]) < 1e-6]) == 2
    boxes = [(q.name, b) for q in p.pieces for b in q.boxes]
    assert all(b.hi[2] > b.lo[2] for _n, b in boxes)
    xs = sorted(r.point[0] for r in cl)
    assert min(b - a for a, b in itertools.pairwise(xs)) >= AX.STRAP_W_MM[12]


def test_small_end_face_gets_a_post_that_touches_it(kit):  # noqa: F811
    g = _shaft([(0.0, 70.0, 5.0), (70.0, 90.0, 9.0), (90.0, 160.0, 5.0)])
    p = _run(AX, "axle-VV", g, kit)
    assert p.ok, p.why
    post = next(q for q in p.pieces if q.name == "端面定位柱")
    row = next(r for r in p.system.rows if r.name == "端面定位柱")
    D = p.designed[post.comp_id]["params"]["length_mm"]["value"]
    assert abs(abs(row.point[0] - post.origin[0]) - D / 2) < 1e-6 and row.point[2] == pytest.approx(p.axis[0][2])
    ends = [b for bs in p.part_boxes for b in (bs.lo[0], bs.hi[0])]
    assert min(abs(row.point[0] - e) for e in (min(ends), max(ends))) < 0.01 and (row.normal[0] > 0) == (post.origin[0] < row.point[0])


# ---------------------------------------------------------------- 带偏心孔的圆件、成绩单
def test_round_part_with_off_centre_holes_says_the_angle_is_not_located():
    e = [q for q in T.table()["entries"] if q["by"] == "turned"]
    assert [q["id"] for q in e] == ["site-T3"] and T.table()["entries"][-1]["id"] == "site-T3"      # 别的都定不住才轮到它
    assert "没有定位" in e[0]["condition"] and "找正" in e[0]["condition"]


def test_list_was_fixed_and_the_first_score_is_kept():
    lst, first = load(S25 / "list.json"), load(S25 / "first.json")
    assert len(lst["parts"]) == 20 and len({p["kind"] for p in lst["parts"]}) == 7 and all(len(p["sha256"]) == 64 for p in lst["parts"])
    assert [p["id"] for p in first["parts"]] == [p["id"] for p in lst["parts"]]
    assert first["passed"] == 7 == sum(p["verdict"] == "passed" for p in first["parts"])            # 盲测成绩只有一次，以后不改


@pytest.mark.parametrize(("home", "before", "passed", "now"), [(S26, (S25,), 10, "second.json"), (S27, (S25, S26), 14, "first.json"), (S28, (S25, S26, S27), 16, "first.json")])
def test_later_blind_lists_and_scores_are_kept(home, before, passed, now):
    """ADR-0260 S26、S27、S28：第二、三、四次盲测。名单里没有以前用过的件；第一次的成绩不改，最新一次重跑和存下的送件记录对得上。叶轮壳 S39 重算后改判会压坏，成绩单是当时的，不改"""
    lst, first, last = load(home / "list.json"), load(home / "first.json"), load(home / now)
    assert len(lst["parts"]) == 20 and len({p["kind"] for p in lst["parts"]}) == 7
    assert not {p["sha256"] for p in lst["parts"]} & {p["sha256"] for d in before for p in load(d / "list.json")["parts"]}
    rows = [json.loads(json.dumps(B.row(p))) for p in lst["parts"]]
    later = [(a["id"], a["verdict"], b["verdict"]) for a, b in zip(last["parts"], rows, strict=True) if a != b]
    assert later == ([("edm_impeller_hsg", "passed", "crushed")] if home == S27 else [])
    assert first["passed"] == passed == sum(p["verdict"] == "passed" and p["crush"] == "pass" for p in first["parts"])


def test_no_code_knows_the_blind_parts_by_name():
    ids = [p["id"] for d in (S25, S26, S27, S28) for p in load(d / "list.json")["parts"]]
    for d in ("engine/fixture", "tools/fixture_m1"):
        for f in (ROOT / d).glob("*.py"):
            text = f.read_text(encoding="utf-8")
            assert not [i for i in ids if i in text], f


def test_latest_score_matches_the_records():
    """S27 的程序重跑（fourth.json）；second、third 是 S25、S26 当时的，留着对比"""
    lst, second = load(S25 / "list.json"), load(S25 / "fourth.json")
    assert second["parts"] == [json.loads(json.dumps(B.row(p))) for p in lst["parts"]]
    for p in second["parts"]:
        if p["verdict"] == "passed":
            assert p["crush"] == "pass"


def test_cases_first_against_the_fixed_order():
    """ADR-0260 S28：同一批零件两种做法。过关数不低，两边都过的件上试过的族数少一半以上，勉强的件数不增加"""
    from engine.fixture import casebase as CB
    a, b = load(S28 / "first.json"), load(S28 / "fixed.json")
    assert [p["id"] for p in a["parts"]] == [p["id"] for p in b["parts"]] and (a["passed"], b["passed"]) == (16, 15)
    tried = lambda p: sum(t["outcome"] != "not_tried" for t in p["templates"])
    both = [(x, y) for x, y in zip(a["parts"], b["parts"], strict=True) if x["verdict"] == y["verdict"] == "passed"]
    assert len(both) == 15 and sum(tried(x) for x, _ in both) * 2 < sum(tried(y) for _, y in both)
    crush = {p["id"]: load(ROOT / f"examples/fixtures/intake/{p['id']}/intake.json").get("crush", {}) for p in a["parts"]}
    narrow = lambda t, hand: CB.width(t, 0.0 if hand else 0.4) < CB.WIDE
    hand = {i for i, c in crush.items() if c.get("share_of")}
    assert sum(narrow([crush[x["id"]]["torque_low"], crush[x["id"]]["torque_high"]], x["id"] in hand) for x, _ in both) <= sum(narrow(y["torque"], False) for _, y in both)

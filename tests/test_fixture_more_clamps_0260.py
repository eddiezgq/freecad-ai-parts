"""ADR-0260 S5 第七步：力不够自动加压紧点、支承点盖住压紧面。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace as NS

from engine.fixture import zone2d as Z
from tools.fixture_m1 import auto_plan as AU

ROOT = Path(__file__).resolve().parent.parent
AUTO = ROOT / "examples" / "fixtures" / "auto"


def _res(s, ok=False, gap=None, fails=()):
    f3 = NS(status="pass" if ok else "fail", findings=[NS(measured=s, status="pass" if ok else "fail", message="F3：…")])
    items = {"装得上": NS(findings=[NS(status="fail", message=m) for m in fails])}
    return NS(checks={"F3": f3}, force_gap=gap, items=items, notes=[])


def test_more_clamps_stops_at_first_pass_and_keeps_it():
    seen = []
    runs = {4: _res(2.0, gap=2.0), 6: _res(4.5, ok=True)}
    rounds = [(2, 1.0, "")]
    got = AU.more_clamps(_res(1.0, gap=4.0), rounds, lambda m: seen.append(m) or runs[m])
    assert seen == [4, 6] and got is runs[6]
    assert [r[0] for r in rounds] == [2, 4, 6] and "采用 6 点" in got.notes[-1]


def test_more_clamps_rejects_new_failures_and_hopeless_tries():
    base = _res(1.0, gap=4.0, fails=("旧问题",))
    runs = {4: _res(3.0, gap=1.3, fails=("旧问题", "压紧件碰定位板")), 6: _res(2.5, gap=1.6, fails=("旧问题",))}
    rounds = [(2, 1.0, "")]
    got = AU.more_clamps(base, rounds, lambda m: runs[m])
    assert got is runs[6]                                    # 4 点多了新的不通过，不用；留 6 点
    assert "新的不通过" in rounds[1][2]
    rounds2 = [(2, 0.4, "")]
    called = []
    AU.more_clamps(_res(0.4, gap=10.0), rounds2, lambda m: called.append(m))
    assert called == [] and all(r[2].startswith("没试") for r in rounds2[1:])   # 按比例放宽 2 倍也够不着


def test_cover_check():
    tri = [(0, 0), (100, 0), (0, 100)]
    assert Z.covers(tri, [[(10, 10), (20, 10), (20, 20), (10, 20)]], 5)
    assert not Z.covers(tri, [[(80, 80), (90, 80), (90, 90), (80, 90)]], 5)
    assert not Z.covers([(0, 0), (1, 1), (2, 2)], [[(0, 0), (1, 0), (1, 1)]], 0)   # 退化三角形


def test_corpus_lower_housing_and_plate_pass_after_adding_clamps():
    """记录（auto_plan 重跑后）：真件库机壳下件加到 6 点（ADR-0260 S16 换系列压板、用标准底板；S14 是 3 点、专用底板）、FTC-09 加到 4 点，F3 示意通过"""
    for part, n in (("wqls_l", 6), ("nist_ftc_09", 4)):
        p = AUTO.parents[2] / "tests/fixtures/fixture-causes/nist_ftc_09_before_s23.json" if part == "nist_ftc_09" else AUTO.parents[2] / f"tests/fixtures/before_s24/auto/{part}_auto.json"      # 板 S23 起、机壳下件 S24 起改用模板，不再靠加压板
        v = json.loads(p.read_text(encoding="utf-8"))["runs"]["real"]
        assert v["items"]["夹得住"].get("label") == "示意通过", part
        used = [r for r in v["clamp_rounds"] if not r["note"]]
        assert used[-1]["clamps"] == n
        assert sum(1 for x in v["system"]["rows"] if x["role"] == "clamp") == n


def _rail(fid, x0, x1, y0, y1, z=0.0):
    from engine.workholding.faces import Face
    pts = ((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z))
    return Face.make(fid, pts[0], (0.0, 0.0, -1.0), pts)


def test_coplanar_rails_spread_supports_0260_s5_step9():
    """两条共面底脚（ADR-0260 S5 第九步）：三个支承点两条底脚都要占到，不挤在面积大的那一条上"""
    from engine.fixture import realpart as R
    a, b = _rail("A", 0, 240, 0, 44), _rail("B", 0, 200, 440, 484)
    pts = R.pick3_coplanar([a, b], 5.0)
    assert pts is not None and len(pts) == 3
    ys = [p[1] for p in pts]
    assert any(y <= 44 for y in ys) and any(y >= 440 for y in ys)
    assert all(abs(p[2]) < 1e-9 for p in pts)


def test_support_home_face_falls_back_to_nearest_0260_s5_step9():
    """支承点哪块面都没判进时算到离它最近的那块（不一律算到最大那块）"""
    from engine.fixture import realpins as RP
    a, b = _rail("A", 0, 240, 0, 44), _rail("B", 0, 200, 440, 484)
    assert RP._home((100.0, 470.0, 0.0), [a, b]) == "B"
    assert RP._home((100.0, 484.0 + 1e-7, 0.0), [a, b]) == "B"
    assert RP._home((10.0, 10.0, 0.0), [a, b]) == "A"


def _fake(s, gap=1.02, fails=(), forces=(1000.0,)):
    from engine.fixture.family import Check
    f3 = NS(status="fail", findings=[NS(measured=s, message="F3：x", status="fail")])
    items = {"夹得住": NS(findings=[NS(status="fail", message=m) for m in fails])}
    sm = NS(checks=tuple(Check("strap_clamp_force", "pass", "x", v) for v in forces))
    return NS(checks={"F3": f3}, force_gap=gap, designed=[("s1", sm)], assembly=NS(bom={"s1": 4}), items=items, notes=[])


def test_stronger_straps_asks_family_for_force_0260_s5_step10():
    """力差一点时给自研压板夹紧力下限 a·Fmax 重拼（ADR-0260 S5 第十步）：变好才用，出新的不通过不用"""
    asked = []
    better = _fake(5.0)
    out = AU.stronger_straps(_fake(3.87, forces=(900.0, 1000.0)), lambda f: asked.append(f) or better)
    assert asked == [1020.0] and out is better and "第十步" in out.notes[-1]
    base = _fake(3.87)
    assert AU.stronger_straps(base, lambda f: _fake(5.0, fails=("新碰撞",))) is base
    assert AU.stronger_straps(base, lambda f: _fake(3.0)) is base
    assert AU.stronger_straps(_fake(3.87, gap=None), lambda f: 1 / 0).notes == []


def test_stronger_straps_keeps_notes_and_filters_unused_0260_s5_step10():
    """采用重拼结果时第七步的说明搬过去；没上清单的自研压板不算 Fmax；F3 已通过不重拼"""
    from engine.fixture.family import Check
    base = _fake(3.87)
    base.notes.append("力不够自动加压紧点（ADR-0260 S5 第七步）：4 点")
    base.designed.append(("s2", NS(checks=(Check("strap_clamp_force", "pass", "x", 9000.0),))))
    asked = []
    out = AU.stronger_straps(base, lambda f: asked.append(f) or _fake(5.0))
    assert asked == [1020.0]
    assert any("第七步" in t for t in out.notes) and "第十步" in out.notes[-1]
    done = _fake(5.0)
    done.checks["F3"].status = "pass"
    assert AU.stronger_straps(done, lambda f: 1 / 0) is done and done.notes == []


def test_force_levels_try_fmin_after_fmax_0260_s5_step11():
    """先 a·Fmax，不行再 a·Fmin（ADR-0260 S5 第十、十一步）；相同的只试一次"""
    assert [n for _, n in AU._force_levels(1.3, [12560.0, 8525.0])] == [16328, 11083]
    assert [n for _, n in AU._force_levels(1.02, [1000.0])] == [1020]
    asked = []
    out = AU.stronger_straps(_fake(3.87, forces=(800.0, 1000.0)),
                             lambda f: asked.append(f) or (_fake(3.0) if f > 1000 else _fake(4.5)))
    assert asked == [1020.0, 816.0] and _s(out) == 4.5 and "→ 4.5" in out.notes[-1]


def _s(res):
    return res.checks["F3"].findings[0].measured


def test_inside_supports_0260_s5_step13():
    """压点在不在支承点凸包向里缩余量的范围里（ADR-0260 S5 第十三步）"""
    from engine.fixture import zone2d as Z
    sup = [(236.0, -81.0), (-230.0, -93.0), (-230.0, 140.0)]
    assert not Z.inside_supports((175.0, 75.0), sup, 5.0)
    assert Z.inside_supports((-180.0, -25.0), sup, 5.0)
    assert not Z.inside_supports((-228.0, 0.0), sup, 5.0)          # 离边不到余量
    assert not Z.inside_supports((0.0, 0.0), sup[:2], 5.0)          # 两个点围不成范围


def _flat_face(fid, z, x0, x1, y0, y1, down=True):
    from engine.workholding.faces import Face
    pts = ((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z))
    return Face.make(fid, pts[0], (0.0, 0.0, -1.0 if down else 1.0), pts)


def _aux_asm(rot=0, press=((20.0, 20.0, 88.0), (150.0, 150.0, 88.0))):
    from engine.fixture import assemble as A
    t = (0.0, 0.0, 10.0)
    col = lambda p: NS(press=A._pose_point(p, rot, t), press_dir=(0.0, 0.0, -1.0), target="压紧 F7", cell=(0, 0),
                       parts=[NS(elem=NS(comp_id="csh1"))])
    sup = [(0.0, 0.0, 0.0), (100.0, 0.0, 0.0), (0.0, 100.0, 0.0)]
    return NS(pose=(rot, *t), contacts=[(f"L{k}", A._pose_point(q, rot, t), (0, 0, 1)) for k, q in enumerate(sup)],
              columns=[*(col(p) for p in press), NS(press=None), NS(press=(0, 0, 50.0), press_dir=(1.0, 0.0, 0.0))],
              status="ok"), (lambda p: A._pose_point(p, rot, t))


def test_aux_under_clamps_adds_support_below_outside_press_0260_s5_step13():
    """压点在支承范围外：正下方朝下的面上加往上推的辅助支承，承载上限取该压点夹紧力；范围内、侧压的不加；
    下面有零件挡着、正下方没有朝下的面、落在内孔里、离边不够、夹紧力不知道的都不加（ADR-0260 S5 第十三步）"""
    from engine.fixture import realpins as RP
    from engine.workholding.faces import Face
    top = _flat_face("F8", 76.0, -50, 200, -50, 200)
    by = {"F8": top, "F1": _flat_face("F1", 0.0, -10, 110, -10, 110)}
    f = {"csh1": 5000.0}
    for rot in (0, 90, 270):
        a, place = _aux_asm(rot)
        out, notes = RP.aux_under_clamps(a, by, {"F1"}, [], 5.0, place, f)
        assert len(out) == 1 and all(abs(u - v) < 1e-9 for u, v in zip(out[0][1], place((150.0, 150.0, 76.0)), strict=True))
        assert out[0][2] == (0.0, 0.0, 1.0) and out[0][3] == 5000.0 and notes[-1].status == "warn"
    a, place = _aux_asm()
    assert RP.aux_under_clamps(a, by, {"F1"}, [], 5.0, place, {})[0] == []                     # 夹紧力不知道
    out, notes = RP.aux_under_clamps(a, {"F1": by["F1"]}, {"F1"}, [], 5.0, place, f)
    assert out == [] and "没有零件朝下的平面" in notes[-1].message
    edge = _flat_face("F8", 76.0, -50, 155, -50, 200)          # 正下方离边 5 mm：往里挪 5 mm 顶，写明离压点多远
    out, notes = RP.aux_under_clamps(a, {**by, "F8": edge}, {"F1"}, [], 5.0, place, f)
    assert len(out) == 1 and out[0][1][0] == 145.0 and "离压点 5 mm" in notes[-1].message
    strip = _flat_face("F8", 76.0, 141, 159, -50, 200)         # 18 mm 宽的窄条：哪儿都顶不实
    out, notes = RP.aux_under_clamps(a, {**by, "F8": strip}, {"F1"}, [], 5.0, place, f)
    assert out == [] and "顶不实" in notes[-1].message
    hole = ((140.0, 140.0, 76.0), (160.0, 140.0, 76.0), (160.0, 160.0, 76.0), (140.0, 160.0, 76.0))
    holed = Face.make("F8", top.origin, top.normal, top.outline, (hole,))
    out, notes = RP.aux_under_clamps(a, {**by, "F8": holed}, {"F1"}, [], 5.0, place, f)
    assert out == [] and "没有零件朝下的平面" in notes[-1].message
    rib = _flat_face("F9", 30.0, 140, 160, 140, 160, down=False)    # 正下方一块凸台的顶面
    box = NS(lo=(140.0, 140.0, 0.0), hi=(160.0, 160.0, 30.0))
    out, notes = RP.aux_under_clamps(a, {**by, "F9": rib}, {"F1"}, [box], 5.0, place, f)
    assert out == [] and "挡着" in notes[-1].message
    out, notes = RP.aux_under_clamps(a, by, {"F1"}, [box], 5.0, place, f)   # 长方体挡着、平面查得通：加，写要人看
    assert len(out) == 1 and "要人看" in notes[-1].message


def test_aux_under_clamps_autoplan_keeps_better_0260_s5_step13():
    """自动出方案第十三步：有范围外压点才重拼；变好才用，第七步说明搬过去"""
    base = _fake(2.97)
    base.assembly, _ = _aux_asm()
    base.notes.append("第七步：2 点")
    got = AU.aux_under_clamps(base, lambda f: _fake(16.3), 5.0)
    assert _s(got) == 16.3 and got.notes[0] == "第七步：2 点" and "第十三步" in got.notes[-1]
    keep = _fake(2.97)
    keep.assembly, _ = _aux_asm()
    assert AU.aux_under_clamps(keep, lambda f: _fake(2.97, gap=None), 5.0) is keep and "没变好" in keep.notes[-1]
    inside = _fake(2.97)
    inside.assembly, _ = _aux_asm(press=((20.0, 20.0, 88.0),))
    assert AU.aux_under_clamps(inside, lambda f: 1 / 0, 5.0) is inside and inside.notes == []


def test_aux_on_primary_face_and_side_contacts_ignored_0260_s5_step14():
    """第十四步：正下方就是主基准面时也加（同高辅助支承）；3-2-1 的侧面挡块接触不算进支承范围"""
    from engine.fixture import realpins as RP
    a, place = _aux_asm(press=((150.0, 50.0, 88.0),))
    a.contacts.append(("L3.1", place((200.0, 50.0, 22.0)), (-1.0, 0.0, 0.0)))     # 侧面挡块：不该把压点围进去
    base = _flat_face("F1", 0.0, -10, 210, -10, 110)
    out, notes = RP.aux_under_clamps(a, {"F1": base}, {"F1"}, [], 5.0, place, {"csh1": 4000.0})
    assert len(out) == 1 and abs(out[0][1][2] - place((0.0, 0.0, 0.0))[2]) < 1e-9 and "主基准面 F1 上" in notes[-1].message


def test_press_outside_ignores_side_contacts_and_uncovered_primary_0260_s5_step14():
    """_press_outside 只用底面支承围范围；主基准面在但盖不住压点时判“没有朝下的面”"""
    from engine.fixture import realpins as RP
    a, place = _aux_asm(press=((150.0, 50.0, 88.0),))
    res = NS(assembly=a)
    assert AU._press_outside(res, 5.0)
    a.contacts.append(("L3.1", place((200.0, 50.0, 22.0)), (-1.0, 0.0, 0.0)))
    assert AU._press_outside(res, 5.0)
    small = _flat_face("F1", 0.0, -10, 110, -10, 110)
    out, notes = RP.aux_under_clamps(a, {"F1": small}, {"F1"}, [], 5.0, place, {"csh1": 4000.0})
    assert out == [] and "没有零件朝下的平面" in notes[-1].message


def test_two_straps_cannot_press_the_same_spot_0260_s6():
    """两块压板压点离得不到板宽一半算压同一处、算碰（ADR-0260 S6 审图：挑线杆曾两块压板从两边压同一点）；侧推、离得够远的不算"""
    from engine.fixture import assemble as A
    elem = NS(L=170.0, W=40.0)
    col = lambda p, d=(0.0, 0.0, -1.0): NS(press=p, press_dir=d, parts=[NS(elem=elem)])
    assert A._same_press(col((16.0, -20.0, 14.0)), col((16.0, -20.0, 14.0)))
    assert A._same_press(col((0.0, 0.0, 14.0)), col((15.0, 0.0, 14.0)))
    assert not A._same_press(col((0.0, 0.0, 14.0)), col((30.0, 0.0, 14.0)))
    assert not A._same_press(col((0.0, 0.0, 14.0)), col((0.0, 0.0, 14.0), (1.0, 0.0, 0.0)))

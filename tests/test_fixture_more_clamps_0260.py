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
    """记录（auto_plan 重跑后）：真件库机壳下件加到 6 点、FTC-09 加到 4 点，F3 示意通过"""
    for part, n in (("wqls_l", 6), ("nist_ftc_09", 4)):
        v = json.loads((AUTO / f"{part}_auto.json").read_text(encoding="utf-8"))["runs"]["real"]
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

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

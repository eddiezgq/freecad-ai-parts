"""ADR-0218 S1 缺口反推：夹紧拼不出时推出缺什么侧压件，并用同一套搜索验证。

工序 10（问渠机壳下件）：测试库只有往下压的测试压板（朝上的 F80、F73 放不下两个压紧点），没有能侧压的件——
反推出三个侧压点各缺一件“功能面水平、能夹紧、孔系 M12”的侧压件，接触点高度由定位拼好的位姿定；
公开库的可调挡块 03083 顶丝孔高度对不上（反推写明对不上多少）；按需求改了顶丝孔高度的测试件加进去，拼得上。
带真实可调挡块的那套：左侧压点外侧只剩 18 mm，挡块本体放不下——反例，写明卡在底板边。
"""

import copy
import json
from pathlib import Path

import pytest

from engine.fixture import realpart as R
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parent.parent
JOB = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10.json"
REC = json.loads((ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json").read_text(encoding="utf-8"))


def test_needs_for_test_library():
    g = REC["runs"]["test"]["gap"]
    by = {n["point"]: n for n in g["needs"]}
    assert set(by) == {"C2.1", "C2.2", "C3.1"}
    assert by["C2.1"]["push"] == [0.0, -1.0, 0.0] and by["C3.1"]["push"] == [1.0, 0.0, 0.0]
    assert all(n["height_mm"] == pytest.approx(19.0) for n in g["needs"])
    assert all("M12" in n["interface"] and "孔距 50" in n["interface"] for n in g["needs"])
    assert all(n["force"].startswith("判不了") for n in g["needs"])          # 没给切削力：不给夹紧力区间
    assert g["ok_with"] is None
    assert any("03083-12050" in c and "顶丝孔离本体底面 32、40、50 mm" in t and "要 19 mm" in t for c, t in g["supplied"])


def test_counterexample_body_does_not_fit_before_plate_edge():
    """反例：只给最小的底板（600 × 400），左端侧压点外侧只剩 18 mm，可调挡块本体放不下——写明卡在底板边"""
    job, geom, setup, feats, rj = J.load(JOB)
    real_plates, real_comps = J.real_library()
    lib = job["libraries"]["adjstop"]
    _, stock, comps, _ = J.D.load_stock(ROOT / lib["stock"])
    comps = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] in lib["test_kinds"]}
    stock = {k: n for k, n in stock.items() if k in comps}
    for k, c in real_comps.items():
        if c["params"]["element_kind"]["value"] in lib["real_kinds"]:
            comps[k], stock[k] = c, J.REAL_STOCK
    small = [min(real_plates, key=lambda p: R.A._num(p, "length_mm") * R.A._num(p, "width_mm"))]
    res = R.run(geom, setup, feats, rj, small, stock, comps, candidates={})
    assert res.gap is not None and res.gap.ok_with is None
    assert any("C3.1 外侧只有 18 mm" in t and "卡在底板边" in t for _, t in res.gap.supplied)


def test_adjstop_library_now_clamps_in_main_search():
    """带真实可调挡块的那套：S4b 前主搜索在 600×400 底板上把位置上限用完、侧压拼不上，靠缺口反推补；
    S4b 起底板必要条件先剪掉放不下的底板，主搜索在 800×400 底板上直接拼上侧压，不再需要缺口反推"""
    r = REC["runs"]["adjstop"]
    a = r["assembly"]
    assert a["status"] == "ok" and a["plate"].endswith("01126-21240080")
    assert sum(1 for c in a["columns"] if c.get("press")) == 3
    assert "gap" not in r
    assert any("21240060" in n and "放不下" in n and "孔网跨" in n for n in a["notes"])


def test_report_lists_needs_under_library_item():
    lib = REC["runs"]["test"]["items"]["库里的件够不够拼"]["findings"]
    assert sum(1 for _, m in lib if m.startswith("缺口反推：C")) == 3
    assert any(m.startswith("缺口反推验证：") for _, m in lib)


def test_a_part_built_to_the_need_makes_it_assemble():
    """按需求（顶丝孔离底板 19 mm）改的测试件——外形借 03083-12050，只改顶丝孔高度，id 标明是测试件、不是厂商数据——
    作为候选加进去，同一套搜索拼得上"""
    job, geom, setup, feats, rj = J.load(JOB)
    real_plates, real_comps = J.real_library()
    _, stock, comps, _ = J.D.load_stock(ROOT / job["libraries"]["test"]["stock"])
    base = next(c for k, c in real_comps.items() if k.endswith("03083-12050"))
    t = copy.deepcopy(base)
    t["id"] = "fixture_element.test-only.side-clamp-h19"
    t["vendor"] = "测试件（按缺口反推的需求改顶丝孔高度，不是厂商数据）"
    t["params"]["stop_screw_heights_mm"]["value"] = [19.0]
    res = R.run(geom, setup, feats, rj, real_plates, stock, comps, candidates={t["id"]: t})
    assert res.gap is not None and res.gap.ok_with == t["id"]
    a = res.gap.assembly
    assert a.status == "ok" and sum(1 for c in a.columns if c.press is not None) == 3
    assert a.bom[t["id"]] == 3


def test_no_gap_when_clamping_was_assembled():
    """夹紧拼上了（公开库那套侧压拼上）就不做缺口反推"""
    assert "gap" not in REC["runs"]["real"]


def test_tip_clear_catches_a_boss_smaller_than_the_cover():
    """外包长方体分不清比它多出的那一层还小的凸台（端头豁免会放过）：取侧压点时用真实的面查——
    接触点外侧 3 mm 处、接触点旁边有一个朝外的面（凸台顶面），这个点不能用"""
    F = R.Face.make
    boss = F("B1", (-3.0, 4.0, 30.0), (-1, 0, 0), [(-3.0, 1.0, 25.0), (-3.0, 7.0, 25.0), (-3.0, 7.0, 35.0), (-3.0, 1.0, 35.0)])
    far = F("B2", (-3.0, 40.0, 30.0), (-1, 0, 0), [(-3.0, 37.0, 25.0), (-3.0, 43.0, 25.0), (-3.0, 43.0, 35.0), (-3.0, 37.0, 35.0)])
    q, d = (0.0, 0.0, 30.0), (1.0, 0.0, 0.0)                   # 推力 +x：零件在 +x 一侧，外面是 −x
    assert R._tip_clear(q, d, [far], 5.4)
    assert not R._tip_clear(q, d, [boss], 5.4)


def test_no_spurious_unknown_when_supplied():
    """补件验证拼得上时，不能再报“库里和候选里都没有能侧压的元件”"""
    lib = REC["runs"]["test"]["items"]["库里的件够不够拼"]["findings"]
    assert not any("都没有能侧压的元件" in m for _, m in lib)
    assert any("夹紧力没算，F3 判不了，拼得上不等于夹得住" in m for _, m in lib)


def test_plate_bound_numbers():
    """S4b 必要条件：工序 10 带真实可调挡块那套，0° 时零件加两侧可调挡块最少 598.7 mm 长、两侧安装孔最少跨 562.7 mm；
    600×400 底板孔网只跨 550 mm，剪掉；800×400 孔网跨 750，留着"""
    r = REC["runs"]["adjstop"]["assembly"]
    note = next(n for n in r["notes"] if "21240060" in n and "放不下" in n)
    assert "孔网跨 550×350" in note and "562.7" in note

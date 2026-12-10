"""ADR-0218 S3 补件决策：同一个缺口，三条路（现有件 / 目录件 / 自研）都试，按代价从低到高选一条，写明理由。

验收（ADR-0218 第 S3 条）：同一个需求、三种库各跑一次，分别选出现有件、目录件、自研：
- 现有件：带真实可调挡块的那套（库存里的 03083-12050 换用法当侧压就够）；
- 目录件：测试件那套，候选里给一件顶丝孔正好 19 mm 的测试件当“目录件”（外形借 03083-12050，id 标明测试件，不是厂商数据）；
- 自研：测试件那套，公开库候选的孔高都对不上 → 按族自研。
另：选法与候选顺序无关（打乱顺序结论不变）。
"""

import copy
import json
import random
from pathlib import Path

from engine.fixture import decide as DC
from engine.fixture import realpart as R
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parent.parent
JOB = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10.json"
REC = json.loads((ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json").read_text(encoding="utf-8"))


def test_existing_route_for_adjstop_library(monkeypatch):
    """主搜索没拼上侧压时（模拟），库存里的 03083-12050 换用法当侧压就够：选现有件"""
    res = _adjstop_run(monkeypatch, simulate_miss=True)
    d = res.gap.decision
    # 原 test_adjstop_library_supplied_on_a_bigger_plate、test_no_spurious_unknown_when_supplied 对这套库的断言，移到模拟结果上照样断言
    assert res.gap.ok_with.endswith("03083-12050")
    assert "库存原有" in res.gap.supplied[0][1] and "拼得上" in res.gap.supplied[0][1]
    lib = res.items["库里的件够不够拼"].findings
    assert not any("都没有能侧压的元件" in f.message for f in lib)
    assert d.choice.route == "现有件" and d.choice.comp_id.endswith("03083-12050")
    assert d.choice.new_pieces == 0
    assert "不用买、不用做" in d.reason


def test_design_route_for_test_library():
    d = REC["runs"]["test"]["gap"]["decision"]
    assert d["choice"]["route"] == "自研" and "sc-m12-h19-" in d["choice"]["comp"]
    assert any(o[0] == "目录件" and not o[2] for o in d["options"])        # 目录件试过、拼不上
    lib = REC["runs"]["test"]["items"]["库里的件够不够拼"]["findings"]
    assert any(m.startswith("补件决策：选自研——") for _, m in lib)


def test_catalog_route_when_a_catalog_part_fits():
    job, geom, setup, feats, rj = J.load(JOB)
    real_plates, real_comps = J.real_library()
    _, stock, comps, _ = J.D.load_stock(ROOT / job["libraries"]["test"]["stock"])
    base = next(c for k, c in real_comps.items() if k.endswith("03083-12050"))
    t = copy.deepcopy(base)
    t["id"] = "fixture_element.test-only.side-clamp-h19"
    t["vendor"] = "测试件（当目录件用，按需求改顶丝孔高度，不是厂商数据）"
    t["params"]["stop_screw_heights_mm"]["value"] = [19.0]
    res = R.run(geom, setup, feats, rj, real_plates, stock, comps, candidates={t["id"]: t})
    d = res.gap.decision
    assert d.choice.route == "目录件" and d.choice.comp_id == t["id"] and d.choice.new_pieces == 3
    assert any(o.route == "自研" and o.ok for o in d.options)              # 自研也拼得上，但目录件优先
    assert "也拼得上但没选：自研" in d.reason


def _opt(route, cid, ok=True, new=0, total=10):
    return DC.Option(route, cid, ok, new, total, "")


def test_order_and_independence_from_input_order():
    opts = [_opt("自研", "fixture_element.fap-design.sc-a", new=3), _opt("目录件", "fixture_element.v.b", new=3),
            _opt("现有件补同型号", "fixture_element.v.c", new=1), _opt("现有件", "fixture_element.v.d", ok=False),
            _opt("目录件", "fixture_element.v.e", new=2, total=12), _opt("现有件", "fixture_element.v.f", new=0, total=11)]
    want = DC.decide(opts).choice.comp_id
    assert want == "fixture_element.v.f"
    for seed in range(20):
        random.Random(seed).shuffle(opts)
        assert DC.decide(opts).choice.comp_id == want
    assert DC.decide([o for o in opts if o.route != "现有件"]).choice.comp_id == "fixture_element.v.c"   # 补同型号先于买新型号
    assert DC.decide([o for o in opts if o.route in ("目录件", "自研")]).choice.comp_id == "fixture_element.v.e"
    assert DC.decide([_opt("自研", "fixture_element.fap-design.x", ok=False)]).choice is None


def test_short_keeps_decimal_in_model():
    assert DC.short("fixture_element.fap-design.sc-m12-h39.5-k70-ab") == "sc-m12-h39.5-k70-ab"


def test_option_routes():
    from engine.fixture import assemble as A
    a = A.Assembly("ok", "p", (0, 0, 0, 0), [], {"p": 1, "x": 3, "y": 4})
    assert DC.option("x", a, {"x": 6}, False, "").route == "现有件"
    o = DC.option("x", a, {"x": 1}, False, "")
    assert o.route == "现有件补同型号" and o.new_pieces == 2
    assert DC.option("x", a, {}, False, "").route == "目录件"
    assert DC.option("x", a, {}, True, "").route == "自研"
    assert not DC.option("z", a, {}, False, "").ok                       # 拼上了却没用到这一件：不算
    assert not DC.option("x", A.Assembly("stuck"), {"x": 6}, False, "").ok


def test_supply_uses_only_the_candidate(monkeypatch):
    """比较时只用这一种件：自研件那条拼出来的侧压全是自研件，不混用库存里的 03083"""
    res = _adjstop_run(monkeypatch, simulate_miss=True)
    a = res.gap.design_assembly
    assert a is not None
    clamps = [c.parts[-1].elem.comp_id for c in a.columns if c.press is not None]
    assert clamps and all(cid == res.gap.design["id"] for cid in clamps)
    assert "拼得上不等于夹得住" in res.gap.decision.reason


def _adjstop_run(monkeypatch=None, simulate_miss=False):
    """带真实可调挡块的那套。S4b 起主搜索自己就拼得上侧压；simulate_miss 时模拟“主搜索在位置上限内没拼上侧压”
    （多块底板一起搜、带侧压点的那一次直接返回拼不出），用来验证缺口反推与补件决策这条路"""
    from engine.fixture import assemble as A
    job, geom, setup, feats, rj = J.load(JOB)
    real_plates, real_comps = J.real_library()
    lib = job["libraries"]["adjstop"]
    _, stock, comps, _ = J.D.load_stock(ROOT / lib["stock"])
    comps = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] in lib["test_kinds"]}
    stock = {k: n for k, n in stock.items() if k in comps}
    for k, c in real_comps.items():
        if c["params"]["element_kind"]["value"] in lib["real_kinds"]:
            comps[k], stock[k] = c, J.REAL_STOCK
    hit = []
    if simulate_miss:
        orig = A.search

        def miss(plates, prob):
            if prob.side_clamps and len(plates) > 1:
                hit.append(1)
                return A.Assembly("stuck", stuck={"侧压": "模拟：主搜索在位置上限内没拼上"})
            return orig(plates, prob)
        monkeypatch.setattr(A, "search", miss)
    res = R.run(geom, setup, feats, rj, real_plates, stock, comps, candidates={})
    assert not simulate_miss or hit, "模拟没触发：缺口反推的调用方式变了，这条测试测的已不是“主搜索没拼上”那条路"
    return res

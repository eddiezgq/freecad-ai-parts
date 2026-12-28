"""ADR-0260 S11：按零件开孔的底板（外形系列、候选孔位格、开孔表）、窄等高支承、和标准底板并排比。"""
import itertools
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from assist import fixture_explain as FX
from engine.fixture import assemble as A
from engine.fixture import connect as K
from engine.fixture import family as F
from engine.result import PASS
from tests.test_schema import _validator
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import drilled as DR

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"
PRE = "fixture_element.norelem-normelemente-gmbh-co-kg."


def lib(m):
    return json.loads((LIB / f"{PRE}{m}.json").read_text(encoding="utf-8"))


def port(c, pid):
    return next(p for p in c["ports"] if p["id"] == pid)


REF = {12: lib("01126-21240060"), 16: lib("01126-21640060")}
PADS = [lib("02040-115"), lib("02040-110"), lib("02040-1201")]


def test_size_series():
    assert F.drill_size(250, 180) == (300, 200) and F.drill_size(180, 250) == (300, 200)
    assert F.drill_size(301, 200) == (400, 200) and F.drill_size(650, 601) is None and F.drill_size(1201, 300) is None
    assert F.drilled_plate(350, 200, REF[12]).comp is None and F.drilled_plate(300, 400, REF[12]).comp is None


@pytest.mark.parametrize("d", [12, 16])
def test_plate(d):
    c = F.drilled_plate(600, 400, REF[d]).comp
    _validator("component.schema.json").validate(c)
    pl = A.plate_info(c)
    assert F.is_drilled(c) and not F.is_drilled(REF[d]) and (pl.L, pl.W, pl.H, pl.px, pl.py) == (600, 400, 50, 25, 25)
    for i, j in ((0, 0), (pl.nx - 1, pl.ny - 1)):                                 # R2：最外一排孔离板边不小于 2d
        x, y = pl.hole(i, j)
        assert min(300 - abs(x), 200 - abs(y)) >= 2 * d - 1e-9
    assert port(c, "grid_top")["spec"]["thread"]["value"] == f"M{d}"
    w = 5 * math.ceil((3 * d + 2) / 5)
    assert 3 * pl.clamp_step_mm == pytest.approx(w + 2)                           # 并排的压板隔三格留 2 mm
    assert A.plate_info(REF[d]).clamp_step_mm == 0.0                               # 标准底板照旧只落孔网


def test_clamp_range():
    pl = A.plate_info(F.drilled_plate(600, 400, REF[12]).comp)
    ys = [pl.hole(0, j)[1] for j in pl.clamp_range(1, -1e9, 1e9)]
    assert ys[0] == pytest.approx(pl.y0) and ys[-1] <= pl.y0 + (pl.ny - 1) * 25 + 1e-6
    assert all(b - a == pytest.approx(14.0, abs=1e-4) for a, b in itertools.pairwise(ys))
    std = A.plate_info(REF[12])
    assert list(std.clamp_range(1, -60, 60)) == list(A._range(-60, 60, std.y0, std.py, std.ny))


@pytest.mark.parametrize("d", [12, 16])
def test_rear_riser(d):
    plate = F.drilled_plate(800, 600, REF[d]).comp
    c = F.riser_block_rear(90, plate).comp
    _validator("component.schema.json").validate(c)
    L, W = c["params"]["length_mm"]["value"], c["params"]["width_mm"]["value"]
    m, top = port(c, "mount"), port(c, "grid_top")
    xs = [m["frame"]["origin_mm"][0] + p[0] for p in m["spec"]["positions_mm"]]
    xt, cb = top["frame"]["origin_mm"][0], F.SHCS_HEAD_MM[d][0] + 2
    assert xt == L / 2 - 2 * d and xs[0] < xs[1] < xt and xs[0] >= -L / 2 + 2 * d - 1e-9      # 三个孔一条线，两头各留 2d
    assert xt - xs[1] - cb / 2 - (d + 1) / 2 >= 3 and xs[1] - xs[0] - cb >= 3 and (W - cb) / 2 >= 3   # 沉孔、螺纹孔之间和侧面的壁厚
    assert all(abs((xt - x) / 25 - round((xt - x) / 25)) < 1e-9 for x in xs)
    assert K.check(port(plate, "grid_top"), m).status == PASS


def test_strap_on_drilled_plate():
    plate = F.drilled_plate(800, 600, REF[12]).comp
    sm = F.clamp_strap(107.8, 30.0, plate, PADS)
    std = F.clamp_strap(107.8, 30.0, REF[12], PADS)
    assert sm.comp and std.comp and sm.comp["id"] == std.comp["id"]                # 压板一样，只是后端支承和装它的孔不同
    ps = port(sm.comp, "mount")["spec"]["positions_mm"]
    assert [p[1] for p in ps] == [0.0] * 4 and [p[0] for p in ps] == [0.0, -50.0, -75.0, -100.0]
    (lo, hi), w = sm.riser_box, sm.comp["params"]["width_mm"]["value"]
    assert hi[1] - lo[1] == w                                                        # 后端支承不比压板宽
    xb = port(sm.comp, "mount")["frame"]["origin_mm"][0]
    assert hi[0] == pytest.approx(xb - 50 + 24) and lo[0] == pytest.approx(hi[0] - sm.riser["params"]["length_mm"]["value"])
    assert port(std.comp, "mount")["spec"]["positions_mm"][2:] == [[-50.0, -50.0], [-50.0, 50.0]]


def test_holes_table_and_walls():
    plate = F.drilled_plate(600, 400, REF[12]).comp
    hs, bad = F.drilled_holes(plate, [((0, 0), False, "支承"), ((4, 0), True, "定位"), ((4, 0), False, "支承"), ((0, 2.24), False, "压板")])
    assert not bad and [(h.no, h.x_mm, h.y_mm, h.bore_mm, h.used_by) for h in hs] == [
        ("H1", 25.0, 25.0, None, "支承"), ("H2", 125.0, 25.0, 12.0, "定位、支承"), ("H3", 25.0, 81.0, None, "压板")]
    assert F.drilled_holes(plate, [((0, 0), False, "a"), ((0, 0.9), False, "b")])[1]          # 孔边相距 10.5 < 12


def test_steps_and_table_in_run():
    plate = F.drilled_plate(600, 400, REF[12]).comp
    run = {"assembly": {"steps": ["压紧：在底板第 (4, 2.24) 孔装 压板。"], "shown": []}, "items": {}, "bom_lines": [{"id": plate["id"], "source": "底板（库存没登记件数）"}]}
    DR.add_table(run, [([(4, 2.24)], (4, 2.24), "x", "压紧")], plate, {})
    assert run["assembly"]["steps"] == ["压紧：在底板 H1 孔装 压板。"] and "missing" not in run["drill"]
    assert run["bom_lines"][0]["source"] == "要做（自研设计件）"
    run["items"] = {"夹得住": {"findings": [["warn", "压点 a 在支承点围成的范围外：自动加辅助支承"]]}}
    DR.add_table(run, [([(4, 2.24)], (4, 2.24), "x", "压紧")], plate, {})
    assert "辅助支承" in run["drill"]["missing"]


def test_no_hole_under_heel_pad_on_riser():
    """支承钉拧在等高支承顶上时，它正下方板上不打孔；没有等高支承时支承钉直接拧进板，要孔"""
    def col(holes, cid, kind, cell=(4, 2.24)):
        return SimpleNamespace(holes=frozenset(holes), cell=cell, target="压紧 F8", parts=[SimpleNamespace(elem=SimpleNamespace(comp_id=cid, kind=kind))])
    strap = A.DESIGN_PREFIX + "m12-x"
    four = DR.uses_of(SimpleNamespace(columns=[col([(4, 2.24), (8, 2.24), (9, 2.24), (10, 2.24)], strap, "clamp_strap")]))
    assert [h for hs, *_ in four for h in hs] == [(4, 2.24), (9, 2.24), (10, 2.24)]
    two = DR.uses_of(SimpleNamespace(columns=[col([(4, 2.24), (6, 2.24)], strap, "clamp_strap")]))
    assert [h for hs, *_ in two for h in hs] == [(4, 2.24), (6, 2.24)] and two[1][3].endswith("支承钉")
    pad = DR.uses_of(SimpleNamespace(columns=[col([(1, 1)], "x", "rest_pad", (1, 1))]))
    assert pad[0][0] == [(1, 1)] and pad[0][3].endswith("支承钉")


def _s(**k):
    return {"assembled": True, "other_fails": 0, "label": "示意不通过", "s": 1.0, "cover": 0.0, "clamps": 2, **k}


def test_better_keeps_standard_when_both_pass():
    ok = _s(label="示意通过", s=4.0)
    assert not DR.better(ok, _s(label="示意通过", s=9.0))[0] and DR.better(_s(), ok)[0] and not DR.better(ok, _s())[0]
    assert DR.better(_s(assembled=False), _s())[0] and not DR.better(_s(assembled=False), _s(assembled=False))[0]
    assert DR.better(_s(), _s(s=2.0))[0] and not DR.better(_s(s=2.0), _s())[0]


def _res(s, need=3.9, force=1e4, gap=None, bad=()):
    f = SimpleNamespace(measured=s, limit=None, status="pass" if s and s >= need else "fail", message=f"F3：载荷还能放大到 {s} 倍（要求不小于 {need} 倍）")
    r = SimpleNamespace(checks={"F3": SimpleNamespace(findings=[f], status=f.status)} if s else {}, items={}, notes=[], force_gap=gap, assembly=None,
                        designed=[("c", SimpleNamespace(checks=[SimpleNamespace(id="strap_clamp_force", value=force)]))])
    return r


def test_drilled_clamps_fewest_that_pass(monkeypatch):
    """逐档加压板，加力有希望够得着的当场加力，第一档过关的就用：不再加到更多块"""
    monkeypatch.setattr(AU, "_f3_pass", lambda r: bool(r.checks) and r.checks["F3"].status == "pass")
    monkeypatch.setattr(AU, "_other_fails", lambda r: set())
    seen = []

    def go(**kw):
        n, f = kw["clamp_count"], kw.get("strap_force_n")
        seen.append((n, f))
        s = 0.6 * n * (1.7 if f else 1.0)
        r = _res(s, gap=None if s >= 3.9 else 3.9 / s)
        r.run_kw = kw
        return r
    first = _res(0.3)
    first.run_kw = {}
    rounds = [(2, 0.3, "")]
    got = AU.drilled_clamps(first, rounds, go, {"aux_under_clamps": True})
    assert [n for n, _, _ in rounds[1:]] == [2, 3, 4] and next(x for x in seen if x[1])[0] == 4      # 2、3 块加力也够不着，不试
    assert got.run_kw["clamp_count"] == 4 and got.run_kw["strap_force_n"] and got.run_kw["aux_under_clamps"]
    assert "加长后端 → 4.08" in got.notes[-1] and max(n for n, _ in seen) == 4


def test_strap_force_max_above_min():
    plate = F.drilled_plate(800, 600, REF[12]).comp
    sm = F.clamp_strap(107.8, 30.0, plate, PADS)
    dp = F._num_param(next(p for p in PADS if p["id"] == sm.pad), "contact_diameter_mm")
    a = sm.comp["params"]["clamp_reach_mm"]["value"]
    hi, low = F.strap_force_max(sm.comp, dp), next(c.value for c in sm.checks if c.id == "strap_clamp_force")
    assert low < hi < F.PROOF_LOAD_N[12] and hi == pytest.approx(48361 * (50 + dp / 2) / (a - 5 + 50 + dp / 2), rel=1e-3)   # 48361：M12、65 N·m 的 FM,max，手算；a − 5：合力在凸台后沿时最大（ADR-0260 S14）


def test_scheme_heel_hole():
    pc = lambda role, group, holes: SimpleNamespace(role=role, group=group, holes=holes, comp_id="x", name=role)
    p = SimpleNamespace(pieces=[pc("riser", "a", ((1, 1),)), pc("heel", "a", ((2, 2),)), pc("heel", "b", ((3, 3),))])
    assert [h for hs, *_ in DR.scheme_uses(p) for h in hs] == [(1, 1), (3, 3)]


def test_depends_and_riser_step():
    plate = F.drilled_plate(600, 400, REF[12]).comp
    run = {"assembly": {"steps": ["压紧 F8：在底板第 (4, 2.24) 孔装 压板。"], "shown": [], "columns": [{"press": [0, 0, 1], "press_dir": [-1, 0, 0]}, {"press": [0, 0, 1]}]},
           "items": {}, "bom_lines": [{"id": "辅助支承（x）", "count": 4, "note": "离底板只有 10 mm"}]}
    DR.add_table(run, [([(4, 2.24)], (4, 2.24), "x", "压紧 F8：压板螺柱"), ([(9, 2.24), (10, 2.24)], None, "x", "压紧 F8：后端支承块螺钉")], plate, {})
    assert run["assembly"]["steps"] == ["压紧 F8：在底板 H1 孔装 压板。先用 H2、H3 两个孔把后端支承块装好，支承钉拧在块顶。"]
    assert "4 个辅助支承" in DR.depends(run) and "侧压器" in DR.depends(run)
    run["bom_lines"], run["assembly"]["columns"] = [], [{"press": [0, 0, 1]}]
    assert DR.depends(run) == ""


def test_smaller_sizes():
    """从装得下的最小一档往上，都比现在的小，最多三档"""
    plate = F.drilled_plate(800, 600, REF[12]).comp
    geom = {"bbox_mm": [[0, 0, 0], [100, 80, 30]]}
    run = {"rotation": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "assembly": {"pose": [0, 0.0, 0.0, 10.0], "columns": [], "shown": []},
           "drill": {"holes": [{"x_mm": 300.0, "y_mm": 300.0}, {"x_mm": 650.0, "y_mm": 380.0}]}}
    got = [(A.plate_info(c).L, A.plate_info(c).W) for c in DR.smaller(run, geom, plate, list(REF.values()))]
    assert got == [(400, 200), (500, 200), (400, 300)]


def test_explain_must_name_aux_supports():
    """结论靠辅助支承的案例，讲解里不说就退回"""
    case = json.loads((ROOT / "tests/fixtures/before_s24/cases/nist_ftc_06.json").read_text(encoding="utf-8"))
    case["bricks"] = [*case["bricks"], {"id": "辅助支承（x）", "count": 4, "kind": "其他"}]       # S12 后 FTC-06 不靠辅助支承了，要靠的例子在副本里设
    fs = FX.facts(case)
    assert fs["aux_need"]["value"] == 4 and fs["plate_holes"]["value"] == len(case["drill"]["holes"]) and fs["std_s"]["value"] < 3.93
    secs = {"sections": [{"title": t, "text": "示意。"} for t in FX.SECTIONS]}
    assert any("aux_need" in b for b in FX.audit(secs, case)["bad"])
    secs["sections"][2]["text"] = "这要靠{{aux_need}}个辅助支承。"
    assert not any("aux_need" in b for b in FX.audit(secs, case)["bad"])


def test_committed_case_is_consistent():
    """提交的 FTC-06 案例：标准底板没过关、开孔底板过关，孔壁合规，依赖写明"""
    run = json.loads((ROOT / "tests/fixtures/before_s24/auto/nist_ftc_06_auto.json").read_text(encoding="utf-8"))["runs"]["real"]
    dr, tab = run["drill"], run["plates"]["table"]
    assert run["plates"]["used"] == "按零件开孔" and tab["标准底板"]["label"] == "示意不通过" and tab["按零件开孔"]["label"] == "示意通过"
    assert not dr["bad"] and "辅助支承" not in dr.get("depends", "") + dr.get("missing", "")          # S12：支承放到压板下面，不再靠辅助支承
    assert DR.run_aux(run) == 0 and not any(b["id"].startswith("辅助支承") for b in run["bom_lines"]) and len(dr["pad_loads"]) == 3
    assert sum(c["press"] is not None and c["press_dir"][2] < 0 for c in run["assembly"]["columns"]) == tab["按零件开孔"]["clamps"]
    ps = [(h["x_mm"], h["y_mm"]) for h in dr["holes"]]
    assert min(math.dist(a, b) for a, b in itertools.combinations(ps, 2)) >= 24 - 1e-6


def test_drilled_clamps_prefers_no_aux(monkeypatch):
    """过关但要靠辅助支承的先记下，再加一块不用靠的就用不靠的；都要靠就用第一档过关的（ADR-0260 S12）"""
    monkeypatch.setattr(AU, "_f3_pass", lambda r: bool(r.checks) and r.checks["F3"].status == "pass")
    monkeypatch.setattr(AU, "_other_fails", lambda r: set())
    for free, want in ((5, 5), (99, 4)):
        def go(free=free, **kw):
            n = kw["clamp_count"]
            r = _res(1.0 * n)
            r.run_kw = kw
            if n < free:
                r.items = {"x": SimpleNamespace(findings=[SimpleNamespace(message="压点 a：自动加辅助支承往上顶")])}
            return r
        first = _res(0.3)
        first.run_kw = {}
        rounds = [(2, 0.3, "")]
        assert AU.drilled_clamps(first, rounds, go, {}).run_kw["clamp_count"] == want
        assert any("要辅助支承" in w for _, _, w in rounds)

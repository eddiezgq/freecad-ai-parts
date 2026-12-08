"""B1c 第 2 步：机壳逐道定位误差（ADR-0164 第 13.2.2 节“B1c-2 分方案”）。不读 STEP、不用 FreeCAD。

记录 examples/process/wqls_hsg_f7.json 由 tools/process_hsg/build_f7.py 生成；这里核对记录与重算一致、关键数值与手算一致，
并对每类算法做故意改错 / 手算对照。
"""

import copy
import json
import math
from pathlib import Path

import pytest

from engine.process.check import check, content_sha256
from engine.process.locating import (
    CHAIN,
    COINCIDENT,
    MEASURED,
    SAME_SETUP,
    UNRELATED,
    evaluate,
    support_coefficients,
)
from engine.result import FAIL, NA, PASS, UNKNOWN, WARN
from tools.process_hsg.build_f7 import build

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples" / "process"


def _plan():
    return json.loads((EX / "wqls_hsg_plan.json").read_text(encoding="utf-8"))


def _reqs():
    return {k: json.loads((ROOT / "examples" / "partreq" / f"wqls_hsg_{k}.json").read_text(encoding="utf-8")) for k in "ulp"}


def _rows(plan=None, reqs=None):
    rep = evaluate(plan or _plan(), reqs or _reqs())
    return {r.char: r for r in rep.rows}, rep


def _loc(plan, seq, lid, sid="S1"):
    op = next(o for o in plan["operations"] if o["seq"] == seq)
    s = next(s for s in op["setups"] if s["id"] == sid)
    return next(x for x in s["locating"] if x["id"] == lid)


# ---------------------------------------------------------------- 记录
def test_record_matches_rebuild():
    plan, reqs = _plan(), _reqs()
    rec = json.loads((EX / "wqls_hsg_f7.json").read_text(encoding="utf-8"))
    assert rec["plan_content_sha256"] == content_sha256(plan)
    assert rec["requirements_content_sha256"] == {k: content_sha256(v) for k, v in reqs.items()}
    assert rec == json.loads(json.dumps(build(plan, reqs), ensure_ascii=False)), "记录与重算不一致：重跑 build_f7.py"


def test_every_realized_characteristic_has_one_row():
    plan = _plan()
    realized = [r for o in plan["operations"] for s in o.get("setups", []) for st in s["steps"] for r in st.get("realizes", [])]
    rows, rep = _rows(plan)
    assert len(rep.rows) == len(realized) == len(rows)


# ---------------------------------------------------------------- 机壳结果
def test_housing_classes():
    rows, rep = _rows()
    cls = {k: r.cls for k, r in rows.items()}
    assert {k for k, v in cls.items() if v == MEASURED} == {"p:C1", "p:C2"}
    assert {k for k, v in cls.items() if v == COINCIDENT} == {"l:C4", "l:C6", "l:C9", "p:C9", "p:C15"}
    assert not [k for k, v in cls.items() if v == CHAIN]
    # 同一次装夹的：上件针杆孔对接合面、压脚杆孔对针杆孔；合件一次装夹里的孔系；下件两工艺孔距
    for k in ("u:C6", "u:C11", "l:C7", "l:C10", "l:C12", "p:C7", "p:C8", "p:C12", "p:C16", "p:C17", "p:C18", "p:C21", "p:C22",
              "p:C32", "p:C35", "p:C38", "p:C39"):
        assert cls[k] == SAME_SETUP, k
        assert rows[k].delta_mm == 0.0 and rows[k].status == PASS
    for k, r in rows.items():
        if r.cls == UNRELATED:
            assert r.status == NA, k
    assert rep.status == UNKNOWN


def _probe_delta(z):
    """手算：两测点 z 30、z 190，下塞规定心 ±0.002 与测头 ±0.0015 在下测点，上面同样两项在上测点，外推到 z。"""
    k = (z - 30.0) / 160.0
    return 2 * (0.002 + 0.0015) * (abs(1 - k) + abs(k))


def test_probed_axis_extrapolation_matches_hand_calculation():
    rows, _ = _rows()
    c1, c2 = rows["p:C1"], rows["p:C2"]
    assert c1.delta_mm == pytest.approx(_probe_delta(-21.5), abs=1e-12)        # 旋梭轴孔 z −21.5：放大 1.64
    assert c2.delta_mm == pytest.approx(_probe_delta(200.0), abs=1e-12)        # 上轴两孔 z 200：放大 1.125
    assert c1.delta_mm == pytest.approx(0.01150625) and c2.delta_mm == pytest.approx(0.007875)
    assert c1.status == c2.status == PASS
    k = (-21.5 - 30) / 160
    assert c1.rss_mm == pytest.approx(2 * math.sqrt(2 * (0.002 ** 2 + 0.0015 ** 2) / 2 * ((1 - k) ** 2 + k ** 2) * 1), rel=1e-9)
    names = {t.name for t in c1.terms}
    assert not any("热漂移" in n or "机床" in n for n in names), "机床、热漂移不是定位误差"


def test_plane_datum_rows_unknown_with_lower_bound_from_flatness():
    """下件底面 A 平面度 0.05：基准重合时各支承独立 ±0.025，尺寸至少 0.05（占 ±0.05 的一半），不会判通过；缺支承位置和等高"""
    rows, _ = _rows()
    for k in ("l:C6", "p:C9", "p:C15"):
        r = rows[k]
        assert r.status == UNKNOWN and r.lower_mm == pytest.approx(0.05), k
        assert any("支承位置" in m for m in r.missing) and any("等高" in m for m in r.missing)
        assert "不会判通过" in r.message
    for k in ("l:C4", "l:C9"):
        assert rows[k].status == UNKNOWN and rows[k].lower_mm is None


def test_record_lists_missing_data():
    rec = json.loads((EX / "wqls_hsg_f7.json").read_text(encoding="utf-8"))
    whats = " ".join(m["what"] for m in rec["missing"])
    assert "support_height_tol_mm" in whats and "points_mm" in whats


def test_p70_pin_elements_cite_wenquest():
    plan = _plan()
    for seq in (2030, 3070, 3080):
        for lid, x in (("L2", 0.003), ("L3", 0.004)):
            el = _loc(plan, seq, lid)["element"]
            assert el["diametral_clearance_mm"] == {"min": 0.0, "max": x}
            assert "g5_precision.py fixture_pair" in el["source"]["ref"]


# ---------------------------------------------------------------- 故意改错 / 补数
def test_probe_terms_without_applies_to_are_unknown():
    plan = _plan()
    for e in _loc(plan, 3070, "L4")["error_sources"]:
        e.pop("applies_to")
    rows, _ = _rows(plan)
    assert rows["p:C1"].status == UNKNOWN and any("applies_to" in m for m in rows["p:C1"].missing)


def test_probe_term_without_value_is_unknown_with_lower_bound():
    plan = _plan()
    _loc(plan, 3070, "L4")["error_sources"].append({"name": "测头其他", "kind": "random"})
    rows, _ = _rows(plan)
    r = rows["p:C1"]
    assert r.status == UNKNOWN and r.lower_mm == pytest.approx(_probe_delta(-21.5))


def test_bigger_probe_error_warns_and_fails():
    plan = _plan()
    for e in _loc(plan, 3070, "L4")["error_sources"]:
        e["half_width_mm"] *= 2                         # 0.023 > 0.05/3
    assert _rows(plan)[0]["p:C1"].status == WARN
    for e in _loc(plan, 3070, "L4")["error_sources"]:
        e["half_width_mm"] *= 3
    assert _rows(plan)[0]["p:C1"].status == FAIL


def test_applies_to_must_be_a_measured_feature():
    plan = _plan()
    _loc(plan, 3070, "L4")["error_sources"][0]["applies_to"] = "p:hook"
    st = {r.check: r.status for r in check(plan, _reqs()).results}
    assert st["process_sequence"] == FAIL


def _with_supports(plan, pts, eq=0.004):
    loc = _loc(plan, 3070, "L1")
    loc["element"] = {"support_height_tol_mm": eq, "points_mm": pts, "source": {"kind": "design_doc", "ref": "测试用"}}
    return plan


def test_plane_datum_with_supports_matches_barycentric_hand_calculation():
    """补上支承位置与等高：4 个支承，零件落在其中三个上，取每三点组合里最坏的；与手算的重心坐标一致"""
    pts = [[-80, -40, -62], [400, -40, -62], [400, 90, -62], [-80, 90, -62]]
    rows, _ = _rows(_with_supports(_plan(), pts))
    half = 0.05 / 2 + 0.004 / 2                     # 底面 A 平面度 0.05 / 2 + 等高 0.004 / 2
    centers = [f["faces"][0]["center"] for f in _reqs()["p"]["features"] if f["id"] in ("b40", "b32")]
    want = 0.0
    for q in centers:
        for tri in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)):
            (x1, y1), (x2, y2), (x3, y3) = [(pts[i][0], pts[i][1]) for i in tri]
            det = (y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3)
            l1 = ((y2 - y3) * (q[0] - x3) + (x3 - x2) * (q[1] - y3)) / det
            l2 = ((y3 - y1) * (q[0] - x3) + (x1 - x3) * (q[1] - y3)) / det
            want = max(want, abs(l1) + abs(l2) + abs(1 - l1 - l2))
    r = rows["p:C9"]
    assert want > 1                                  # 有的三点组合盖不住孔：放大
    assert r.delta_mm == pytest.approx(2 * half * want, rel=1e-12)
    assert r.status == (WARN if r.delta_mm <= 0.1 else FAIL)
    assert not r.missing


def test_support_coefficients():
    n = (0.0, 0.0, 1.0)
    tri = [(0, 0, 0), (100, 0, 0), (0, 100, 0)]
    c = support_coefficients(tri, n, (20, 20, 5))
    assert len(c) == 1 and sum(c[0]) == pytest.approx(1) and all(x >= 0 for x in c[0])
    c = support_coefficients(tri, n, (200, 200, 0))          # 在三角形外：系数有负，绝对值和 > 1
    assert sum(abs(x) for x in c[0]) == pytest.approx(7.0)
    assert support_coefficients([(0, 0, 0), (50, 0, 0), (100, 0, 0)], n, (10, 10, 0)) == []   # 共线
    four = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)]
    assert len(support_coefficients(four, n, (50, 50, 0))) == 4


def test_open_question_on_feature_makes_row_unknown():
    plan = _plan()
    plan["open_questions"].append({"id": "QX", "text": "测试", "refs": ["p:hook"], "ask": "测试"})
    rows, _ = _rows(plan)
    assert rows["p:C1"].status == UNKNOWN and "QX" in rows["p:C1"].questions
    assert rows["p:C2"].status == PASS


def test_datum_made_in_another_setup_is_a_chain():
    """针杆孔不经在机测量：基准 E（旋梭轴孔）在这次装夹做成、针杆孔在上件工序 50 做成，又没按它定位 → 交尺寸链"""
    plan = _plan()
    op = next(o for o in plan["operations"] if o["seq"] == 3070)
    for st in op["setups"][0]["steps"]:
        st["datums"] = [d for d in st["datums"] if d != "L4"]
    rows, _ = _rows(plan)
    assert rows["p:C1"].cls == CHAIN and rows["p:C1"].status == UNKNOWN and "B1c-3" in rows["p:C1"].message


def test_missing_requirements_file_is_unknown():
    reqs = _reqs()
    del reqs["u"]
    rows, _ = _rows(reqs=reqs)
    assert rows["u:C6"].status == UNKNOWN


# ---------------------------------------------------------------- 小例子：销孔作基准
def _mini(clearance):
    face = lambda x: {"surface": "cylinder", "center": [x, 0, 0], "area_mm2": 100, "axis_point": [x, 0, -5],
                      "axis_dir": [0, 0, 1], "radius_mm": 5}
    req = {"features": [{"id": "h1", "kind": "hole", "faces": [face(0)]}, {"id": "h2", "kind": "hole", "faces": [face(80)]},
                        {"id": "base", "kind": "plane", "faces": [{"surface": "plane", "center": [40, 0, -10], "area_mm2": 1e4,
                                                                     "normal": [0, 0, -1], "point": [40, 0, -10]}]}],
           "datums": [{"label": "A", "feature": "h1"}], "datum_systems": [{"id": "DS-A", "refs": ["A"]}],
           "characteristics": [{"id": "C1", "type": "geometric", "features": ["h2"], "symbol": "position",
                                "tolerance_mm": 0.03, "zone": "diameter", "datum_system": "DS-A"}]}
    el = {"source": {"kind": "design_doc", "ref": "测试用"}}
    if clearance is not None:
        el["diametral_clearance_mm"] = {"min": 0.0, "max": clearance}
    plan = {"workpieces": [{"id": "w", "kind": "part"}], "operations": [{"seq": 10, "workpiece": "w", "setups": [{
        "id": "S1", "locating": [{"id": "L1", "method": "plane", "features": ["w:base"]},
                                 {"id": "L2", "method": "round_pin", "features": ["w:h1"], "element": el}],
        "steps": [{"id": "W1", "datums": ["L1", "L2"], "produces": [{"feature": "w:h2", "state": "finish"}], "realizes": ["w:C1"]}]}]}]}
    return plan, {"w": req}


@pytest.mark.parametrize("clr,status", [(0.008, PASS), (0.02, WARN), (0.04, FAIL), (None, UNKNOWN)])
def test_pin_datum(clr, status):
    plan, reqs = _mini(clr)
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == COINCIDENT and r.status == status
    if clr is not None:
        assert r.delta_mm == pytest.approx(clr)


def test_mini_same_setup_when_datum_made_here():
    plan, reqs = _mini(0.01)
    plan["operations"][0]["setups"][0]["steps"][0]["produces"].append({"feature": "w:h1", "state": "finish"})
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == SAME_SETUP and r.delta_mm == 0


def test_record_is_independent_of_input_mutation():
    plan = _plan()
    before = copy.deepcopy(plan)
    evaluate(plan, _reqs())
    assert plan == before

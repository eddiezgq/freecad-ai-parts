"""B1c 第 2 步：机壳逐道定位误差（ADR-0164 第 13.2.2 节“B1c-2 分方案”）。不读 STEP、不用 FreeCAD。

记录 examples/process/wqls_hsg_f7.json 由 tools/process_hsg/build_f7.py 生成；这里核对记录与重算一致、关键数值与手算一致，
并对每类算法、每条分支做故意改错 / 独立手算对照（小例子 _mini 的数都是手算的整数关系，不照代码公式抄）。
"""

import copy
import json
from pathlib import Path

import pytest

from engine.process.check import check, content_sha256
from engine.process.locating import (
    CHAIN,
    COINCIDENT,
    MEASURED,
    SAME_SETUP,
    TEXT,
    UNRELATED,
    evaluate,
    support_coefficients,
)
from engine.result import FAIL, NA, PASS, UNKNOWN, WARN
from tools.process_hsg.build_f7 import build

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples" / "process"
SRC = {"kind": "design_doc", "ref": "测试用"}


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


def _drop_q(plan, *ids):
    plan["open_questions"] = [q for q in plan["open_questions"] if q["id"] not in ids]
    return plan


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
    for k in ("u:C6", "u:C11", "l:C7", "l:C10", "l:C12", "p:C7", "p:C8", "p:C12", "p:C16", "p:C17", "p:C18", "p:C21", "p:C22",
              "p:C32", "p:C35", "p:C38", "p:C39", "p:C40", "p:C43", "p:C44", "p:C45", "p:C46", "p:C47"):
        assert cls[k] == SAME_SETUP, k
        # 零件要求有待定项的（公差带形状 p Q3 / u Q1、P27 基准体系 p Q6、下件工艺孔中心距 l Q1）判 unknown，其余通过
        assert rows[k].delta_mm == 0.0 and rows[k].status == (UNKNOWN if rows[k].req_questions else PASS), k
    assert {k for k in rows if rows[k].req_questions and cls[k] == SAME_SETUP} == {
        "u:C11", "l:C12", "p:C17", "p:C18", "p:C38", "p:C39", "p:C40", "p:C43", "p:C44", "p:C45", "p:C46", "p:C47"}
    texts = {k for k, v in cls.items() if v == TEXT}
    assert {"p:C24", "p:C41"} <= texts and "p:C40" not in texts      # C40 已结构化（ADR-0199）
    for k in texts:
        assert rows[k].status == NA and rows[k].missing, k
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
    # 算出来在 1/3 以内，但合件工序 70 有待定项 Q10（测出的轴线用在哪些工步），判 unknown
    assert c1.status == c2.status == UNKNOWN and "Q10" in c1.op_questions
    rows, _ = _rows(_drop_q(_plan(), "Q1", "Q2", "Q7", "Q8", "Q10"))
    assert rows["p:C1"].status == rows["p:C2"].status == PASS
    k = (-21.5 - 30) / 160
    assert c1.rss_mm == pytest.approx(2 * ((0.002 ** 2 + 0.0015 ** 2) * ((1 - k) ** 2 + k ** 2)) ** 0.5, rel=1e-9)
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


def test_questions_via_process_dims_are_listed():
    """问渠高度链待定项 Q8 指的是工序尺寸（顶面到底面），下件 62 ± 0.05 那一行要列出它"""
    rows, _ = _rows()
    assert "Q8" in rows["l:C6"].questions


def test_same_setup_rows_only_list_questions():
    rows, _ = _rows()
    r = rows["p:C7"]
    assert r.status == PASS and (r.questions or r.op_questions)


def test_record_lists_missing_data():
    rec = json.loads((EX / "wqls_hsg_f7.json").read_text(encoding="utf-8"))
    whats = " ".join(m["what"] for m in rec["missing"])
    assert "support_height_tol_mm" in whats and "points_mm" in whats and "只有文字" in whats


def test_p70_pin_elements_cite_wenquest():
    plan = _plan()
    for seq in (2030, 3070, 3080):
        for lid, x in (("L2", 0.003), ("L3", 0.004)):
            el = _loc(plan, seq, lid)["element"]
            assert el["diametral_clearance_mm"] == {"min": 0.0, "max": x}
            assert "g5_precision.py fixture_pair" in el["source"]["ref"]


# ---------------------------------------------------------------- 在机测量：故意改错
def test_probe_terms_without_applies_to_act_on_whole_datum():
    """ADR-0191 修订 2：不写 applies_to = 作用在整个基准上，系数 1（确定的算法，不判 unknown）"""
    plan = _drop_q(_plan(), "Q1", "Q2", "Q7", "Q8", "Q10")
    for e in _loc(plan, 3070, "L4")["error_sources"]:
        e.pop("applies_to")
    rows, _ = _rows(plan)
    for k in ("p:C1", "p:C2"):
        assert rows[k].delta_mm == pytest.approx(2 * (0.002 + 0.002 + 0.0015 + 0.0015))
        assert rows[k].status == PASS and not rows[k].missing


def test_probe_term_without_value_is_unknown_with_lower_bound():
    plan = _plan()
    _loc(plan, 3070, "L4")["error_sources"].append({"name": "测头其他", "kind": "random"})
    rows, _ = _rows(plan)
    r = rows["p:C1"]
    assert r.status == UNKNOWN and r.lower_mm == pytest.approx(_probe_delta(-21.5))


def test_bigger_probe_error_warns_and_fails():
    plan = _drop_q(_plan(), "Q1", "Q2", "Q7", "Q8", "Q10")
    for e in _loc(plan, 3070, "L4")["error_sources"]:
        e["half_width_mm"] *= 2                         # 0.023 > 0.05/3
    assert _rows(plan)[0]["p:C1"].status == WARN
    for e in _loc(plan, 3070, "L4")["error_sources"]:
        e["half_width_mm"] *= 3
    assert _rows(plan)[0]["p:C1"].status == FAIL


def test_fail_stays_fail_with_open_question():
    plan = _plan()
    for e in _loc(plan, 3070, "L4")["error_sources"]:
        e["half_width_mm"] *= 6
    r = _rows(plan)[0]["p:C1"]
    assert r.status == FAIL and "Q10" in r.message


def test_applies_to_must_be_a_measured_feature():
    plan = _plan()
    _loc(plan, 3070, "L4")["error_sources"][0]["applies_to"] = "p:hook"
    st = {r.check: r.status for r in check(plan, _reqs()).results}
    assert st["process_sequence"] == FAIL


def test_measured_needs_the_making_step_to_use_the_probe():
    """旋梭轴孔精镗那一步不按测出的轴线：不算在机测量，基准不重合，交尺寸链"""
    plan = _plan()
    op = next(o for o in plan["operations"] if o["seq"] == 3070)
    for st in op["setups"][0]["steps"]:
        if any(p["feature"] == "p:hook" for p in st.get("produces", [])):
            st["datums"] = [d for d in st["datums"] if d != "L4"]
    r = _rows(plan)[0]["p:C1"]
    assert r.cls == CHAIN and r.status == UNKNOWN


def test_datum_made_in_another_setup_is_a_chain():
    plan = _plan()
    op = next(o for o in plan["operations"] if o["seq"] == 3070)
    for st in op["setups"][0]["steps"]:
        st["datums"] = [d for d in st["datums"] if d != "L4"]
    rows, _ = _rows(plan)
    assert rows["p:C1"].cls == CHAIN and rows["p:C1"].status == UNKNOWN and "B1c-3" in rows["p:C1"].message


def test_open_question_on_feature_makes_row_unknown():
    plan = _drop_q(_plan(), "Q1", "Q2", "Q7", "Q8", "Q10")
    plan["open_questions"].append({"id": "QX", "text": "测试", "refs": ["p:hook"], "ask": "测试"})
    rows, _ = _rows(plan)
    assert rows["p:C1"].status == UNKNOWN and "QX" in rows["p:C1"].questions
    assert rows["p:C2"].status == PASS


def test_missing_requirements_file_is_unknown():
    reqs = _reqs()
    del reqs["u"]
    rows, _ = _rows(reqs=reqs)
    assert rows["u:C6"].status == UNKNOWN


# ---------------------------------------------------------------- 支承
def test_support_coefficients():
    n = (0.0, 0.0, 1.0)
    tri = [(0, 0, 0), (100, 0, 0), (0, 100, 0)]
    c = support_coefficients(tri, n, (20, 20, 5))
    assert len(c) == 1 and c[0] == pytest.approx([0.6, 0.2, 0.2])
    c = support_coefficients(tri, n, (200, 200, 0))          # 在三角形外：λ = (−3, 2, 2)
    assert c[0] == pytest.approx([-3, 2, 2])
    assert support_coefficients([(0, 0, 0), (50, 0, 0), (100, 0, 0)], n, (10, 10, 0)) == []   # 共线
    four = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)]
    assert len(support_coefficients(four, n, (50, 50, 0))) == 4


def test_housing_supports_filled_in_gives_value_not_below_lower_bound():
    """补上 4 个支承和等高：算出的数 ≥ 之前给的下限，且不会是通过"""
    plan = _drop_q(_plan(), "Q1", "Q2", "Q7", "Q8", "Q10")
    loc = _loc(plan, 3070, "L1")
    loc["element"] = {"support_height_tol_mm": 0.004, "flatness_mm": 0.0, "points_mm": [[-80, -40, -62], [400, -40, -62],
                                                                                         [400, 90, -62], [-80, 90, -62]],
                      "source": SRC}
    r = _rows(plan)[0]["p:C9"]
    assert not r.missing and r.delta_mm >= 0.05 + 0.004 - 1e-12
    assert r.status in (WARN, FAIL)


# ---------------------------------------------------------------- 小例子（手算）
def _cyl(x, y, z, axis):
    return {"surface": "cylinder", "center": [x, y, z], "area_mm2": 100, "axis_point": [x, y, z], "axis_dir": axis, "radius_mm": 5}


def _mini(char, locating, produces, datums=("L1", "L2"), flat=0.02, extra_q=None):
    """底面 base（z = 0，法向 −z）、孔 h1、h2（竖直，x 0 / 80）、横孔 h3（沿 x，在 (150, 50, 20)）。"""
    feats = [{"id": "h1", "kind": "hole", "faces": [_cyl(0, 0, 0, [0, 0, 1])]},
             {"id": "h2", "kind": "hole", "faces": [_cyl(80, 0, 0, [0, 0, 1])]},
             {"id": "h3", "kind": "hole", "faces": [_cyl(150, 50, 20, [1, 0, 0])]},
             {"id": "base", "kind": "plane", "faces": [{"surface": "plane", "center": [40, 40, 0], "area_mm2": 1e4,
                                                        "normal": [0, 0, -1], "point": [40, 40, 0]}]}]
    chars = [char]
    if flat is not None:
        chars.append({"id": "CF", "type": "geometric", "features": ["base"], "symbol": "flatness", "tolerance_mm": flat})
    req = {"features": feats, "characteristics": chars,
           "datums": [{"label": "A", "feature": "base"}, {"label": "B", "feature": "h1"}, {"label": "C", "feature": "h2"}],
           "datum_systems": [{"id": "DS-A", "refs": ["A"]}, {"id": "DS-B", "refs": ["B"]}, {"id": "DS-ABC", "refs": ["A", "B", "C"]}]}
    plan = {"workpieces": [{"id": "w", "kind": "part"}], "operations": [{"seq": 10, "workpiece": "w", "setups": [{
        "id": "S1", "locating": locating,
        "steps": [{"id": "W1", "datums": list(datums), "produces": [{"feature": f"w:{f}", "state": "finish"} for f in produces],
                   "realizes": [f"w:{char['id']}"]}]}]}], "open_questions": extra_q or []}
    return plan, {"w": req}


def _pin(method="round_pin", clr=None, fid="h1", lid="L2"):
    el = {"source": SRC}
    if clr is not None:
        el["diametral_clearance_mm"] = {"min": 0.0, "max": clr}
    return {"id": lid, "method": method, "features": [f"w:{fid}"], "element": el}


def _base(points=None, eq=None, fl=None, method="point_supports"):
    el = {"source": SRC}
    if points is not None:
        el["points_mm"] = points
    if eq is not None:
        el["support_height_tol_mm"] = eq
    if fl is not None:
        el["flatness_mm"] = fl
    return {"id": "L1", "method": method, "features": ["w:base"], "element": el}


POS_B = {"id": "C1", "type": "geometric", "features": ["h2"], "symbol": "position", "tolerance_mm": 0.03, "zone": "diameter",
         "datum_system": "DS-B"}
SIZE_A_H3 = {"id": "C1", "type": "size", "features": ["base", "h3"], "nominal_mm": 20, "upper_mm": 0.1, "lower_mm": -0.1,
             "size_kind": "distance"}


@pytest.mark.parametrize("clr,status", [(0.008, PASS), (0.02, WARN), (0.04, FAIL), (None, UNKNOWN)])
def test_pin_datum(clr, status):
    """孔 h1 是基准 B，又是圆柱销定位孔；h2 这次做出来：ΔD = 直径间隙上限（Ø 带 = 2 × 半径 Xmax/2）"""
    plan, reqs = _mini(POS_B, [_base(), _pin(clr=clr)], ["h2"])
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == COINCIDENT and r.status == status
    if clr is not None:
        assert r.delta_mm == pytest.approx(clr)


def test_reverse_coincident_target_is_locating_hole():
    """被测要素 h1 正是这次的定位孔、基准 h2 这次做出来：也是基准重合，误差同样是间隙"""
    char = dict(POS_B, features=["h1"], datum_system="DS-C")
    char["datum_system"] = "DS-C"
    plan, reqs = _mini(char, [_base(), _pin(clr=0.008)], ["h2"])
    reqs["w"]["datum_systems"].append({"id": "DS-C", "refs": ["C"]})
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == COINCIDENT and r.delta_mm == pytest.approx(0.008)


def test_multiple_datums_on_several_locators_are_coincident_but_unknown():
    """A|B|C 对应底面 + 圆柱销 + 削边销：基准重合（不是“基准在另一次装夹”），合成要雅可比法，判不了"""
    char = dict(POS_B, features=["h3"], datum_system="DS-ABC")
    plan, reqs = _mini(char, [_base(), _pin(clr=0.008), _pin("diamond_pin", fid="h2", lid="L3")], ["h3"],
                       datums=("L1", "L2", "L3"))
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == COINCIDENT and r.status == UNKNOWN and any("雅可比" in m for m in r.missing)


def test_diamond_pin_datum_is_unknown():
    char = dict(POS_B, datum_system="DS-C", features=["h3"])
    plan, reqs = _mini(char, [_base(), _pin("diamond_pin", fid="h2", lid="L3")], ["h3"], datums=("L1", "L3"))
    reqs["w"]["datum_systems"].append({"id": "DS-C", "refs": ["C"]})
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == COINCIDENT and r.status == UNKNOWN and any("削边销" in m for m in r.missing)


def test_plane_datum_independent_hand_calculation():
    """支承 (0,0)、(100,0)、(0,100)，横孔 h3 在 (150, 50)：λ = (−1, 1.5, 0.5)，|λ| 和 = 3；
    每个支承 ±(0.02/2 + 0.004/2) = ±0.012 → 尺寸 ΔD = 2 × 3 × 0.012 = 0.072（T 0.2，占 36%，提醒）"""
    plan, reqs = _mini(SIZE_A_H3, [_base([[0, 0, 0], [100, 0, 0], [0, 100, 0]], eq=0.004)], ["h3"], datums=("L1",))
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == COINCIDENT and r.delta_mm == pytest.approx(0.072) and r.status == WARN


def test_plane_datum_lower_bound_never_above_full_value():
    plan, reqs = _mini(SIZE_A_H3, [_base()], ["h3"], datums=("L1",))
    low = evaluate(plan, reqs).rows[0]
    assert low.status == UNKNOWN and low.lower_mm == pytest.approx(0.02)
    for pts in ([[0, 0, 0], [100, 0, 0], [0, 100, 0]], [[0, 0, 0], [300, 0, 0], [0, 300, 0]],
                [[-50, -50, 0], [300, -50, 0], [300, 300, 0], [-50, 300, 0]]):
        plan, reqs = _mini(SIZE_A_H3, [_base(pts, eq=0.0)], ["h3"], datums=("L1",))
        full = evaluate(plan, reqs).rows[0]
        assert full.delta_mm >= low.lower_mm - 1e-12


def test_plane_datum_without_flatness_is_unknown():
    plan, reqs = _mini(SIZE_A_H3, [_base([[0, 0, 0], [100, 0, 0], [0, 100, 0]], eq=0.004)], ["h3"], datums=("L1",), flat=None)
    r = evaluate(plan, reqs).rows[0]
    assert r.status == UNKNOWN and any("平面度" in m for m in r.missing)


def test_fixture_plane_without_points_needs_its_flatness():
    plan, reqs = _mini(SIZE_A_H3, [_base(eq=0.004, method="plane")], ["h3"], datums=("L1",))
    r = evaluate(plan, reqs).rows[0]
    assert any("flatness_mm" in m for m in r.missing)


def test_op_level_question_holds_locating_rows_not_same_setup():
    q = [{"id": "QO", "text": "用哪种销", "ask": "测试", "operations": [10]}]
    plan, reqs = _mini(POS_B, [_base(), _pin(clr=0.008)], ["h2"], extra_q=q)
    r = evaluate(plan, reqs).rows[0]
    assert r.status == UNKNOWN and r.op_questions == ["QO"]
    plan, reqs = _mini(POS_B, [_base(), _pin(clr=0.008)], ["h1", "h2"], extra_q=q)
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == SAME_SETUP and r.status == PASS and r.op_questions == ["QO"]


def _probe(meas=2, sources=None, directions=("y",), method="probed"):
    lo, up = [0, 0, 30], [0, 0, 190]
    m = [{"feature": "w:h1", "points_mm": [lo]}, {"feature": "w:h1", "points_mm": [up]}, {"feature": "w:h1", "points_mm": [[0, 0, 100]]}]
    d = {"id": "L4", "method": method, "features": ["w:h1"], "directions": list(directions),
         "error_sources": sources or [{"name": "e", "half_width_mm": 0.002, "kind": "random", "source": SRC}]}
    if method == "probed":
        d["measurements"] = m[:meas]
    return d


H3_TO_B = dict(POS_B, features=["h1"], datum_system="DS-H3")


def _probe_case(**kw):
    plan, reqs = _mini(H3_TO_B, [_base(), _probe(**kw)], ["h3"], datums=("L1", "L4"))
    reqs["w"]["datums"].append({"label": "H", "feature": "h3"})
    reqs["w"]["datum_systems"].append({"id": "DS-H3", "refs": ["H"]})
    return evaluate(plan, reqs).rows[0]


def test_aligned_without_measurements_coefficient_one():
    r = _probe_case(method="aligned")
    assert r.cls == MEASURED and r.delta_mm == pytest.approx(0.004)


def test_probe_extrapolation_small_example():
    """不写 applies_to 的误差项作用在整个基准上，系数 1：Ø 带 2 × 0.002 = 0.004（按测点分配的情形由机壳 p:C1、p:C2 手算核对）"""
    r = _probe_case()
    assert r.cls == MEASURED and r.delta_mm == pytest.approx(0.004)


def test_probe_three_measurement_groups_unknown():
    r = _probe_case(meas=3)
    assert r.status == UNKNOWN and any("测点 3 组" in m for m in r.missing)


def test_probe_rotation_direction_unknown():
    r = _probe_case(directions=("y", "rz"))
    assert r.status == UNKNOWN and any("转动" in m for m in r.missing)


def test_probe_axis_parallel_to_target_is_unknown():
    """被加工的孔与测出的轴线平行：沿轴线外推到哪里不定，判不了"""
    plan, reqs = _mini(H3_TO_B, [_base(), _probe()], ["h3"], datums=("L1", "L4"))
    reqs["w"]["features"][2]["faces"][0].update(axis_dir=[0, 0, 1])
    reqs["w"]["datums"].append({"label": "H", "feature": "h3"})
    reqs["w"]["datum_systems"].append({"id": "DS-H3", "refs": ["H"]})
    r = evaluate(plan, reqs).rows[0]
    assert r.status == UNKNOWN


def test_general_tolerance_realized_is_unknown():
    char = {"id": "C1", "type": "general_tolerance", "standard": "ISO 2768-mK"}
    plan, reqs = _mini(char, [_base()], ["h3"], datums=("L1",))
    assert evaluate(plan, reqs).rows[0].status == UNKNOWN


def test_text_requirement_is_listed_as_missing():
    char = {"id": "C1", "type": "note", "text": "各孔位置 ± 0.1"}
    plan, reqs = _mini(char, [_base()], ["h3"], datums=("L1",))
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == TEXT and r.status == NA and r.missing


def test_evaluate_does_not_mutate_input():
    plan = _plan()
    before = copy.deepcopy(plan)
    evaluate(plan, _reqs())
    assert plan == before


# ---------------------------------------------------------------- 宽度带方向（ADR-0199）
POS_A_H3 = {"id": "C1", "type": "geometric", "features": ["h3"], "symbol": "position", "tolerance_mm": 0.2, "zone": "width",
            "datum_system": "DS-A"}


@pytest.mark.parametrize("zd", [[0, 0, 1], [0, 0, -2]])
def test_plane_datum_width_zone_direction_along_normal(zd):
    """同 test_plane_datum_independent_hand_calculation：沿支承法向的偏移 3 × 0.012 = 0.036（单边）；宽度带沿法向 → ΔD = 0.072"""
    char = dict(POS_A_H3, zone_direction=zd)
    plan, reqs = _mini(char, [_base([[0, 0, 0], [100, 0, 0], [0, 100, 0]], eq=0.004)], ["h3"], datums=("L1",))
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == COINCIDENT and not r.missing and r.delta_mm == pytest.approx(0.072)


@pytest.mark.parametrize("zd,lower", [([0, 1, 0], 0.0), ([0, 0.6, 0.8], 0.8 * 0.072)])
def test_plane_datum_width_zone_direction_off_normal_is_unknown(zd, lower):
    """方向不沿法向：零件倾斜带来的面内横移（约 θ·h，h3 离支承面 20）本步没算，不能判通过；下限只取沿法向的分量 |cos| × 0.072"""
    char = dict(POS_A_H3, zone_direction=zd)
    plan, reqs = _mini(char, [_base([[0, 0, 0], [100, 0, 0], [0, 100, 0]], eq=0.004)], ["h3"], datums=("L1",))
    r = evaluate(plan, reqs).rows[0]
    assert r.status == UNKNOWN and r.delta_mm is None and r.lower_mm == pytest.approx(lower)
    assert any("面内偏移" in m for m in r.missing)


def test_requirement_question_holds_same_setup_row():
    """零件要求的待定项涉及这条（如基准体系没定）：同一次装夹也判 unknown，并列出待定项"""
    plan, reqs = _mini(POS_B, [_base(), _pin(clr=0.008)], ["h1", "h2"])
    assert evaluate(plan, reqs).rows[0].status == PASS
    reqs["w"]["open_questions"] = [{"id": "Q1", "text": "基准体系是不是 A|B", "ask": "测试", "characteristics": ["C1"]}]
    r = evaluate(plan, reqs).rows[0]
    assert r.cls == SAME_SETUP and r.delta_mm == 0.0 and r.status == UNKNOWN and r.req_questions == ["w Q1"]


def test_probe_width_zone_direction_only_that_direction():
    """被测 h1 竖直（z）、基准 H 沿 x：Ø 带要看 y（x 沿基准不受约束）；宽度带写 y 也只看 y，测量给了 y → 0.004；
    写 x：这个方向不由在机测量决定，判不了"""
    def case(zd):
        char = dict(H3_TO_B, zone="width", zone_direction=zd)
        plan, reqs = _mini(char, [_base(), _probe()], ["h3"], datums=("L1", "L4"))
        reqs["w"]["datums"].append({"label": "H", "feature": "h3"})
        reqs["w"]["datum_systems"].append({"id": "DS-H3", "refs": ["H"]})
        return evaluate(plan, reqs).rows[0]
    r = case([0, 1, 0])
    assert r.cls == MEASURED and r.status == PASS and r.delta_mm == pytest.approx(0.004)
    r = case([1, 0, 0])
    assert r.status == UNKNOWN and any("不全由在机测量决定" in m for m in r.missing)


def test_probe_width_zone_direction_projected_off_axis():
    """写的方向带一点沿被测轴线（z）的分量：先投影到垂直于轴线的平面再比；全沿轴线的判不了"""
    def case(zd):
        char = dict(H3_TO_B, zone="width", zone_direction=zd)
        plan, reqs = _mini(char, [_base(), _probe()], ["h3"], datums=("L1", "L4"))
        reqs["w"]["datums"].append({"label": "H", "feature": "h3"})
        reqs["w"]["datum_systems"].append({"id": "DS-H3", "refs": ["H"]})
        return evaluate(plan, reqs).rows[0]
    r = case([0, 0.6, 0.8])
    assert r.status == PASS and r.delta_mm == pytest.approx(0.004)
    r = case([0, 0, 1])
    assert r.status == UNKNOWN and any("沿被测轴线" in m for m in r.missing)

"""B1c-3 余量、工序尺寸链、覆盖、基准原则（ADR-0164 第 13.2.2 节“B1c-3 分方案”）。

教材对照：问渠《机械制造技术》算例 57.2.1（SH-101 三个磨削外圆，_calc57.sheet 算出的余量）与算例 53.7.1（SH-301 轴向跟踪图，
问渠 factory/digital/std/SH-301_process.yaml 的 tolerance_chart，问渠 hub 跟踪图程序 chart_from_plan 算出的余量与图纸尺寸），
期望值都是在问渠 42a09ee 上运行问渠自己的程序得到的。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from engine.process.chain import ALLOWANCE, COVERAGE, DATUM, DESIGN, evaluate
from engine.process.check import content_sha256
from engine.result import FAIL, NA, PASS, UNKNOWN, WARN
from tools.process_hsg.build_chain import OUT, PLAN, build

ROOT = Path(__file__).resolve().parents[1]
SRC = {"kind": "design_doc", "ref": "测试"}


def _load():
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    reqs = {w["id"]: json.loads((ROOT / w["requirements"]["path"]).read_text(encoding="utf-8")) for w in plan["workpieces"]}
    return plan, reqs


@pytest.fixture(scope="module")
def housing():
    plan, reqs = _load()
    return plan, reqs, evaluate(plan, reqs)


def _row(rep, section, item_part, op=None):
    rows = [r for r in rep.rows if r.section == section and item_part in r.item and (op is None or r.op == op)]
    assert len(rows) == 1, [r.item for r in rows]
    return rows[0]


# ---------------------------------------------------------------- 记录
def test_record_is_rebuilt_from_plan_and_requirements():
    plan, reqs = _load()
    rec = json.loads(OUT.read_text(encoding="utf-8"))
    assert rec["plan_content_sha256"] == content_sha256(plan)
    assert rec["requirements_content_sha256"] == {w: content_sha256(d) for w, d in sorted(reqs.items())}
    assert rec == json.loads(json.dumps(build(plan, reqs), ensure_ascii=False))


# ---------------------------------------------------------------- 机壳
def test_housing_upper_joint_finish_allowance_has_no_chain(housing):
    """上件工序 50 精铣接合面：从轴承孔量 200，可轴承孔在工序 20 重新粗镗过、那一次没写它到接合面的尺寸——连不上"""
    _, _, rep = housing
    r = _row(rep, ALLOWANCE, "u:joint 平面：第 2 次 → 第 3 次")
    assert r.status == UNKNOWN and "工序 1020 工步 W5 重新加工过" in r.message


def test_housing_upper_joint_semi_allowance_lower_bound(housing):
    """半精铣留 0.5、半精铣尺寸 200.5 ± 0.5：已知各环的最小余量就是 0，不会判通过"""
    _, _, rep = housing
    r = _row(rep, ALLOWANCE, "u:joint 平面：第 1 次 → 第 2 次")
    assert r.status == UNKNOWN and r.data["z_min_known_mm"] == pytest.approx(0.0) and "不会判通过" in r.message


def test_housing_lower_height_chain_shows_q8(housing):
    """下件高度链：工序 20 顶面按 62.5 做，推得余量 3.8（规程 3.5）；工序 50 顶面只剩 0.2（规程 0.5）——就是待定项 Q8"""
    _, _, rep = housing
    top20 = _row(rep, ALLOWANCE, "l:top 平面：第 0 次 → 第 1 次")
    assert top20.data["z_nominal_mm"] == pytest.approx(3.8) and top20.data["planned_mm"] == 3.5
    top50 = _row(rep, ALLOWANCE, "l:top 平面：第 1 次 → 第 2 次")
    assert top50.data["z_nominal_mm"] == pytest.approx(0.2) and top50.data["planned_mm"] == 0.5
    bot50 = _row(rep, ALLOWANCE, "l:bottom 平面：第 2 次 → 第 3 次")
    assert bot50.data["z_nominal_mm"] == pytest.approx(0.3)
    for r in (top20, top50, bot50):
        assert "Q8" in r.questions and r.status == UNKNOWN


def test_housing_bearing_bore_allowances(housing):
    """前轴承孔：粗镗 Ø39 (+0.1/0) → 半精镗 Ø39.7 (+0.039/0) → Ø40 H7：直径余量 0.600–0.739、0.261–0.325；挂 Q1、Q2"""
    _, _, rep = housing
    semi = _row(rep, ALLOWANCE, "p:b40 直径：工序尺寸 u20_4 → 工序尺寸 p70_2")
    assert (semi.data["z2_min_mm"], semi.data["z2_max_mm"]) == pytest.approx((0.6, 0.739))
    fin = _row(rep, ALLOWANCE, "p:b40 直径：工序尺寸 p70_2 → 零件要求 p:C3")
    assert (fin.data["z2_min_mm"], fin.data["z2_max_mm"]) == pytest.approx((0.261, 0.325))
    assert set(fin.questions) == {"Q2", "Q7"} and fin.status == UNKNOWN     # Q2 指 p70_2；Q7 指前轴承孔这个要素
    assert set(semi.questions) == {"Q1", "Q2", "Q7"}
    assert fin.op_questions == ["Q10"]      # 只写了工序号的待定项：只列出


def test_housing_semi_and_final_in_same_step(housing):
    """同一步写了半精尺寸、又挂了最终特性：最后一刀照样有一行（上件针杆上孔 Ø9.85 → Ø10 H7）；
    一步做成、没写尺寸的孔也有一行（抬牙摆轴后孔 Ø14 H7）"""
    _, _, rep = housing
    r = _row(rep, ALLOWANCE, "u:needle_up 直径：工序尺寸 u50_2 → 零件要求 u:C4")
    assert r.status == PASS and (r.op, r.step) == (1050, "W2")
    assert (r.data["z2_min_mm"], r.data["z2_max_mm"]) == pytest.approx((0.128, 0.165))
    r = _row(rep, ALLOWANCE, "p:lift_r 直径")
    assert r.status == UNKNOWN and "第一刀" in r.message
    r = _row(rep, ALLOWANCE, "p:feed#1 直径：工序尺寸 p70_7 → 零件要求 p:C31")
    assert r.step == "W15"                  # 记在铰这个孔的工步，不是特性挂的 W17


def test_housing_cast_hole_and_drilled_hole(housing):
    """铸出孔有毛坯孔径的算得出（旋梭轴孔 Ø9 ± 0.6 → Ø13 +0.1/0：3.4–4.7）；没有的判不了"""
    _, _, rep = housing
    r = _row(rep, ALLOWANCE, "p:hook 直径：毛坯 lb_1 → 工序尺寸 l30_1")
    assert r.status == PASS and (r.data["z2_min_mm"], r.data["z2_max_mm"]) == pytest.approx((3.4, 4.7))
    r = _row(rep, ALLOWANCE, "u:needle_up 直径：毛坯 → 工序尺寸 u20_7")
    assert r.status == UNKNOWN


def test_housing_design_dims(housing):
    _, _, rep = housing
    c12 = _row(rep, DESIGN, "l:C12")        # 两工艺孔 507.9 ± 0.02：工序尺寸 l10_7 同公差，但零件要求待定项 Q1（模型 507.856）
    assert c12.status == UNKNOWN and c12.questions == ["零件要求 l Q1"]
    c6 = _row(rep, DESIGN, "l:C6")
    assert c6.status == UNKNOWN and "Q8" in c6.questions        # 62 ± 0.05 = 工序尺寸 l50_2，但挂 Q8
    assert _row(rep, DESIGN, "p:C9").status == NA               # 262 ± 0.05 在合件工序 70 直接做出（定位误差看 B1c-2）


def test_housing_coverage(housing):
    _, _, rep = housing
    assert _row(rep, COVERAGE, "u:C2").status == WARN           # 粗糙度：规程里没有检验，只有零件要求写首件粗糙度仪
    for c in ("u:C12", "u:C13", "l:C18", "l:C19"):              # 未注公差、铸件公差：哪儿都没有检验
        assert _row(rep, COVERAGE, c).status == FAIL
    assert _row(rep, COVERAGE, "p:C24").status == PASS


def test_housing_datum_principles(housing):
    _, _, rep = housing
    r = _row(rep, DATUM, "粗基准只用一次：u:arm_top")
    assert r.status == WARN and "工序 1010" in r.message and "工序 1050" in r.message
    assert "可调支承" in r.message
    u = _row(rep, DATUM, "基准统一：u")      # 工序 20 按接合面 + 两工艺孔、工序 50 按轴承孔（涨套）：换了基准
    assert u.status == WARN and "u:joint" in u.message and "p:b40" in u.message
    assert _row(rep, DATUM, "基准统一：l").status == WARN
    p = _row(rep, DATUM, "基准统一：p")      # 找正（3060）、在机测量（3070）不算定位组合：三道工序都是底面 A + 两工艺孔
    assert p.status == PASS
    assert _row(rep, DATUM, "基准重合").status == PASS


# ---------------------------------------------------------------- 教材算例 57.2.1：外圆直径余量
def _cyl(r, x=0.0, axis=(1, 0, 0)):
    return {"surface": "cylinder", "center": [x, 0, 0], "area_mm2": 100.0, "axis_point": [x, 0, 0], "axis_dir": list(axis),
            "radius_mm": r}


def _shaft(fit="k6", d=25.0, rough=(26.5, 0, -0.2), semi=(25.4, 0, -0.05), blank=None, realize=True):
    feats = [{"id": "j", "kind": "cylinder", "faces": [_cyl(d / 2)]}]
    chars = [{"id": "C1", "type": "fit", "features": ["j"], "nominal_mm": d, "fit": fit, "size_kind": "diameter",
              "inspection": {"method": "micrometer", "sampling": {"kind": "all"}}}]

    def dim(i, v, st):
        out = {"id": i, "features": ["w:j"], "kind": "diameter", "state": st, "nominal_mm": v[0], "source": SRC}
        if v[1] is not None:
            out.update(upper_mm=v[1], lower_mm=v[2])
        return out

    steps = [{"id": "W1", "datums": ["L1"], "produces": [{"feature": "w:j", "state": "rough"}], "process_dims": [dim("d1", rough, "rough")]},
             {"id": "W2", "datums": ["L1"], "produces": [{"feature": "w:j", "state": "semi_finish"}],
              "process_dims": [dim("d2", semi, "semi_finish")]},
             {"id": "W3", "datums": ["L1"], "produces": [{"feature": "w:j", "state": "finish"}]}]
    if realize:
        steps[2]["realizes"] = ["w:C1"]
    plan = {"workpieces": [{"id": "w", "kind": "part"}],
            "operations": [{"seq": 10, "workpiece": "w", "setups": [{"id": "S1", "locating": [
                {"id": "L1", "method": "centers", "features": ["w:j"]}], "steps": steps}],
                "inspect": [{"characteristics": ["w:C1"], "method": "micrometer", "sampling": {"kind": "all"}, "source": SRC}]}],
            "open_questions": []}
    if blank:
        plan["blanks"] = [{"workpiece": "w", "process": "bar", "dims": [dim("b1", blank, "stock")], "source": SRC}]
    return plan, {"w": {"features": feats, "characteristics": chars, "datums": [], "datum_systems": []}}


@pytest.mark.parametrize("fit,d,rough,semi,grind,semi_z", [
    # 算例 57.2.1：轴承位 Ø25 k6、密封轴颈 Ø24 h8、轴伸 Ø20 j6（问渠 _calc57.sheet：粗车 0/−0.2、半精车 0/−0.05）
    ("k6", 25.0, (26.5, 0, -0.2), (25.4, 0, -0.05), (0.335, 0.398), (0.90, 1.15)),
    ("h8", 24.0, (25.5, 0, -0.2), (24.4, 0, -0.05), (0.350, 0.433), (0.90, 1.15)),
    ("j6", 20.0, (21.5, 0, -0.2), (20.4, 0, -0.05), (0.341, 0.404), (0.90, 1.15)),
])
def test_textbook_57_2_1_shaft_allowances(fit, d, rough, semi, grind, semi_z):
    plan, reqs = _shaft(fit, d, rough, semi)
    rows = [r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE]
    first, r2, r3 = rows
    assert first.status == UNKNOWN                     # 没有坯料尺寸：第一刀判不了
    assert (r2.data["z2_min_mm"], r2.data["z2_max_mm"]) == pytest.approx(semi_z)
    assert (r3.data["z2_min_mm"], r3.data["z2_max_mm"]) == pytest.approx(grind)
    assert r2.status == PASS and r3.status == PASS
    assert "配合代号" in r3.data["hole_or_shaft"]


def test_shaft_bar_stock_first_cut_and_negative_allowance():
    """坯料 Ø30 ± 0.5 → 粗车 Ø26.5 0/−0.2：3.0–4.2；半精车写成 Ø26.4 0/−0.05：直径余量最小 26.3 − 26.4 = −0.1，不通过"""
    plan, reqs = _shaft(blank=(30.0, 0.5, -0.5), semi=(26.4, 0, -0.05))
    rows = [r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE]
    assert (rows[0].data["z2_min_mm"], rows[0].data["z2_max_mm"]) == pytest.approx((3.0, 4.2))
    assert rows[1].status == FAIL and rows[1].data["z2_min_mm"] == pytest.approx(-0.1)


def test_hole_or_shaft_unknown_without_fit_and_not_inbody():
    plan, reqs = _shaft(rough=(26.5, 0.1, -0.1), semi=(25.4, 0.02, -0.02))
    reqs["w"]["characteristics"][0] = {"id": "C1", "type": "size", "features": ["j"], "nominal_mm": 25, "upper_mm": 0.02,
                                       "lower_mm": -0.02, "size_kind": "diameter"}
    rows = [r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE]
    assert all(r.status == UNKNOWN for r in rows[1:]) and "孔还是轴" in rows[1].message


def test_inbody_rule_identifies_hole_without_fit():
    """零件要求里没有配合代号、各道都是 +T/0：按入体原则认作孔（57.2.1 节），余量按孔算"""
    plan, reqs = _shaft(rough=(9.5, 0.1, 0.0), semi=(9.85, 0.022, 0.0), realize=False)
    reqs["w"]["characteristics"] = []
    rows = [r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE]
    assert "入体原则" in rows[1].data["hole_or_shaft"]
    assert (rows[1].data["z2_min_mm"], rows[1].data["z2_max_mm"]) == pytest.approx((0.25, 0.372))


def test_unsupported_fit_is_unknown_not_guessed():
    plan, reqs = _shaft(fit="H11", d=20.0, rough=(19.0, 0.1, 0.0), semi=(19.6, 0.05, 0.0))
    rows = [r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE]
    assert rows[-1].status == UNKNOWN and "ISO 286" in rows[-1].message


# ---------------------------------------------------------------- 教材算例 53.7.1：SH-301 轴向跟踪图
X = {"L": 0.0, "S1": 40.0, "S2": 52.0, "S3": 112.0, "S4": 137.0, "R": 167.0}
OUTWARD = {"L": -1, "S1": -1, "S2": -1, "S3": 1, "S4": 1, "R": 1}     # 问渠 cut_dir 的反向：加工时面向里移
CUTS = [  # (序号, 量起, 做出, 尺寸（不带号）, ±公差, 状态)；问渠 SH-301_process.yaml tolerance_chart.cuts
    ("20.1", "L", "R", 175, 0.2, "rough"), ("20.3", "R", "S3", 54.7, 0.1, "rough"), ("20.31", "R", "S4", 29.7, 0.1, "rough"),
    ("20.4", "R", "L", 168, 0.2, "rough"), ("20.6", "L", "S2", 51.7, 0.1, "rough"), ("20.61", "L", "S1", 39.7, 0.1, "rough"),
    ("40.2", "L", "R", 167.5, 0.1, "finish"), ("40.21", "R", "S3", 55, 0.05, "finish"), ("40.22", "R", "S4", 30, 0.05, "finish"),
    ("40.3", "R", "L", 167, 0.2, "finish"), ("40.31", "L", "S2", 52, 0.05, "finish"), ("40.32", "L", "S1", 40, 0.05, "finish"),
]
DRAWING = [  # 问渠 drawing 的 tol 是 ± 值（问渠 chart_from_plan 判 60 ± 0.3 合格、初稿 ± 0.4 不合格）
    ("L", "S1", 40, 0.3), ("S1", "S2", 12, 0.2), ("S2", "S3", 60, 0.3), ("S3", "S4", 25, 0.2), ("L", "R", 167, 0.5)]


def _sh301(cuts=CUTS):
    feats = [{"id": k, "kind": "plane", "faces": [{"surface": "plane", "center": [x, 5.0, 0.0], "area_mm2": 100.0,
                                                   "normal": [OUTWARD[k], 0, 0], "point": [x, 5.0, 0.0]}]} for k, x in X.items()]
    chars = [{"id": f"D{i}", "type": "size", "features": [a, b], "nominal_mm": n, "upper_mm": t, "lower_mm": -t,
              "size_kind": "distance", "inspection": {"method": "caliper", "sampling": {"kind": "all"}}}
             for i, (a, b, n, t) in enumerate(DRAWING, 1)]
    steps = {("20", "S1"): [], ("20", "S2"): [], ("40", "S1"): [], ("40", "S2"): []}
    for seq, ref, surf, n, t, st in cuts:       # 问渠：工序 20 安装 1 / 安装 2（20.4 起）、工序 40 调头（40.3 起）
        su = "S2" if seq.split(".")[1][0] in ("4", "6") or seq.startswith("40.3") else "S1"
        steps[(seq.split(".")[0], su)].append({"id": "W" + seq.replace(".", "_"), "datums": ["L1"],
                                         "produces": [{"feature": f"w:{surf}", "state": st}],
                                         "process_dims": [{"id": "c" + seq.replace(".", "_"), "features": [f"w:{surf}"], "from": [f"w:{ref}"],
                                                           "kind": "distance", "state": st, "nominal_mm": n, "upper_mm": t,
                                                           "lower_mm": -t, "source": SRC}]})
    loc = {"S1": "w:L", "S2": "w:R"}
    ops = [{"seq": int(k), "workpiece": "w", "setups": [
        {"id": su, "locating": [{"id": "L1", "method": "centers", "features": [loc[su]]}], "steps": steps[(k, su)]}
        for su in ("S1", "S2")]} for k in ("20", "40")]
    plan = {"workpieces": [{"id": "w", "kind": "part"}], "operations": ops, "open_questions": [],
            "blanks": [{"workpiece": "w", "process": "bar", "source": SRC, "dims": [
                {"id": "b1", "features": ["w:R"], "from": ["w:L"], "kind": "distance", "state": "stock", "nominal_mm": 182,
                 "upper_mm": 1.0, "lower_mm": -1.0, "source": SRC}]}]}
    return plan, {"w": {"features": feats, "characteristics": chars, "datums": [], "datum_systems": []}}


# 问渠 chart_from_plan 的结果（问渠 42a09ee）：每次加工的余量（最小, 最大）
SH301_ALLOW = {"20.1": (5.8, 8.2), "20.4": (6.6, 7.4), "40.2": (0.2, 0.8), "40.21": (0.35, 1.25), "40.22": (0.35, 1.25),
               "40.3": (0.2, 0.8), "40.31": (0.35, 1.25), "40.32": (0.35, 1.25)}


def _allow_by_cut(rep):
    out = {}
    for r in rep.rows:
        if r.section == ALLOWANCE and "z_min_mm" in r.data:
            out[r.step[1:].replace("_", ".")] = (r.data["z_min_mm"], r.data["z_max_mm"], r.status)
    return out


def test_textbook_53_7_1_tolerance_chart_allowances():
    rep = evaluate(*_sh301())
    got = _allow_by_cut(rep)
    assert set(got) == set(SH301_ALLOW)        # 粗车轴肩（20.3 等）是第一刀、坯料只有总长：判不了，不在问渠的余量表里
    for k, (lo, hi) in SH301_ALLOW.items():
        assert got[k][:2] == pytest.approx((lo, hi)), k
        assert got[k][2] == PASS


def test_textbook_53_7_1_drawing_dims_by_chain():
    """图纸尺寸都没有哪一步直接做出：按跟踪图找路径，极值法封闭环 40 ± 0.05、12 ± 0.1、60 ± 0.3、25 ± 0.1、167 ± 0.2"""
    rep = evaluate(*_sh301())
    want = {"w:D1": (39.95, 40.05), "w:D2": (11.9, 12.1), "w:D3": (59.7, 60.3), "w:D4": (24.9, 25.1), "w:D5": (166.8, 167.2)}
    for r in rep.rows:
        if r.section == DESIGN:
            assert r.data["closing_mm"] == pytest.approx(want[r.item]) and r.status == PASS, r.item


def test_textbook_53_7_1_draft_fails():
    """问渠算例的“初稿”：工序 40 总长放宽到 ±0.3、轴肩粗车只留 0.5——S1、S2 精车余量最小 −0.05 不通过，S3、S4 0.05 为正；
    60 的封闭环 ±0.4 超出图纸 ±0.3。数值与问渠 chart_from_plan 同输入逐项相同；判法不同：问渠另用 min_allowance 0.1
    判 S3、S4 的 0.05 不够，本程序没有所需最小余量的数据，只判“尺寸上为正”"""
    cuts = []
    for seq, ref, surf, n, t, st in CUTS:
        if seq == "40.3":
            t = 0.3
        if seq.startswith("20.") and surf in ("S1", "S2", "S3", "S4"):
            n = n + 0.3      # 粗车位置离终值 0.5（原 0.8）：从 L 量的（S1、S2）、从 R 量的（S3、S4）都长 0.3
        cuts.append((seq, ref, surf, n, t, st))
    rep = evaluate(*_sh301(cuts))
    got = _allow_by_cut(rep)
    assert got["40.31"][0] == pytest.approx(-0.05) and got["40.31"][2] == FAIL
    assert got["40.32"][0] == pytest.approx(-0.05) and got["40.32"][2] == FAIL
    assert got["40.21"][0] == pytest.approx(0.05) and got["40.21"][2] == PASS
    assert got["40.22"][0] == pytest.approx(0.05) and got["40.31"][1] == pytest.approx(1.05)
    assert got["40.3"][:2] == pytest.approx((0.1, 0.9))
    d3 = next(r for r in rep.rows if r.item == "w:D3")
    assert d3.status == FAIL and d3.data["closing_mm"] == pytest.approx((59.6, 60.4))


def test_chart_missing_tolerance_gives_nominal_and_lower_bound():
    """调头车左端面（40.3）不写公差：只出名义余量 0.5；已知的 40.2（± 0.1）给下限 0.4"""
    plan, reqs = _sh301()
    d = _step(plan, "W40_3")["process_dims"][0]
    del d["upper_mm"], d["lower_mm"]
    rep = evaluate(plan, reqs)
    r = next(r for r in rep.rows if r.section == ALLOWANCE and r.step == "W40_3")
    assert r.status == UNKNOWN and r.data["z_nominal_mm"] == pytest.approx(0.5)
    assert r.data["z_min_known_mm"] == pytest.approx(0.4)      # 路径：L 第 1 次 →（40.2）R 第 2 次 →（40.3）L 第 2 次


def test_chart_planned_allowance_mismatch_warns():
    plan, reqs = _sh301()
    d = _step(plan, "W40_2")["process_dims"][0]                                # 40.2 车右端面
    d["planned_allowance"] = {"value_mm": 0.8, "per": "side", "source": SRC}
    r = next(r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE and r.step == "W40_2")
    assert r.status == WARN and "对不上" in r.message


def test_chart_question_on_dim_holds_pass_and_op_question_only_lists():
    plan, reqs = _sh301()
    plan["open_questions"] = [{"id": "Q1", "text": "t", "refs": ["w:c40_32"]}, {"id": "Q2", "text": "t", "operations": [40]}]
    rep = evaluate(plan, reqs)
    r = next(r for r in rep.rows if r.section == ALLOWANCE and r.step == "W40_32")
    assert r.status == UNKNOWN and r.questions == ["Q1"] and r.op_questions == ["Q2"]
    r = next(r for r in rep.rows if r.section == ALLOWANCE and r.step == "W40_31")
    assert r.status == PASS and r.questions == [] and r.op_questions == ["Q2"]


def test_design_process_dim_outside_drawing_fails():
    """图纸尺寸在某一步直接做出、又有同一对要素的工序尺寸：工序公差带超出图纸的不通过"""
    plan, reqs = _sh301()
    st = _step(plan, "W40_32")                                                 # 40.32 精车 S1，从 L 量 40 ± 0.05
    st["realizes"] = ["w:D1"]
    st["process_dims"][0]["upper_mm"], st["process_dims"][0]["lower_mm"] = 0.4, -0.4
    r = next(r for r in evaluate(plan, reqs).rows if r.item == "w:D1")
    assert r.status == FAIL and r.data["process_mm"] == pytest.approx((39.6, 40.4))


# ---------------------------------------------------------------- 覆盖、基准原则
def test_coverage_rules():
    plan, reqs = _sh301()
    chars = reqs["w"]["characteristics"]
    chars.append({"id": "R1", "type": "roughness", "features": ["S1"], "ra_um": 1.6,
                  "inspection": {"method": "roughness_tester", "sampling": {"kind": "first_article"}}})
    chars.append({"id": "G1", "type": "general_tolerance", "scope": "part", "standard": "ISO 2768-m"})
    chars.append({"id": "G2", "type": "general_tolerance", "scope": "part", "standard": "ISO 2768-m",
                  "inspection": {"method": "cmm", "sampling": {"kind": "first_article"}}})
    plan["operations"][1]["setups"][0]["steps"][-1]["realizes"] = ["w:R1"]
    plan["operations"][1]["inspect"] = [{"characteristics": ["w:D1"], "method": "caliper", "sampling": {"kind": "all"}, "source": SRC}]
    rep = evaluate(plan, reqs)
    cov = {r.item: r for r in rep.rows if r.section == COVERAGE}
    assert cov["w:R1"].status == WARN                # 做出了、只有零件要求写了检验方法
    assert cov["w:G1"].status == FAIL                # 整件要求，但哪儿都没检验
    assert cov["w:G2"].status == WARN and "整件要求" in cov["w:G2"].message
    assert cov["w:D2"].status == FAIL                # 没有工步做出（这个例子的图纸尺寸都是间接得到的）
    assert cov["w:D1"].status == FAIL and "没有工步做出" in cov["w:D1"].message   # 检验了但没有工步做出


def test_datum_rough_reuse_and_unify_and_coincidence():
    plan, reqs = _sh301()
    s20, s40 = plan["operations"][0]["setups"][0], plan["operations"][1]["setups"][0]
    s20["locating"] = [{"id": "L1", "method": "point_supports", "features": ["w:S2"], "surface_state": "as_cast"}]
    s40["locating"] = [{"id": "L1", "method": "point_supports", "features": ["w:S2"], "surface_state": "as_cast"}]
    rep = evaluate(plan, reqs)
    dat = {r.item: r for r in rep.rows if r.section == DATUM}
    # S2 在工序 20 的第五刀才做出，工序 20 定位时还是毛坯面；工序 40 时已加工——只算一次粗基准
    assert dat["粗基准只用一次"].status == PASS
    # 工序 40 从 L、R 量起的尺寸：L、R 都不是工序 40 的定位面（S2）、又不是这次装夹最先做出的
    assert any(r.item == "基准重合：工序尺寸 c40_2" and r.status == WARN for r in rep.rows)
    s20["locating"] = [{"id": "L1", "method": "point_supports", "features": ["w:S4"], "surface_state": "as_cast"}]
    s40["locating"] = [{"id": "L1", "method": "point_supports", "features": ["w:S4"], "surface_state": "as_cast"}]
    s40["steps"] = [st for st in s40["steps"] if "S4" not in st["produces"][0]["feature"]]
    s20["steps"] = [st for st in s20["steps"] if "S4" not in st["produces"][0]["feature"]]
    rep = evaluate(plan, reqs)
    r = next(r for r in rep.rows if r.item == "粗基准只用一次：w:S4")
    assert r.status == WARN and "2 次装夹" in r.message


def test_datum_unify_lists_sets():
    plan, reqs = _sh301()
    plan["operations"].append(copy.deepcopy(plan["operations"][1]))
    plan["operations"][2]["seq"] = 50
    plan["operations"][1]["setups"][0]["locating"] = [{"id": "L1", "method": "centers", "features": ["w:R"]}]
    rep = evaluate(plan, reqs)
    r = next(r for r in rep.rows if r.item == "基准统一：w")
    assert r.status == WARN and "2 种组合" in r.message


def _draft():
    cuts = []
    for seq, ref, surf, n, t, st in CUTS:
        if seq == "40.3":
            t = 0.3
        if seq.startswith("20.") and surf in ("S1", "S2", "S3", "S4"):
            n = n + 0.3
        cuts.append((seq, ref, surf, n, t, st))
    return _sh301(cuts)


def _step(plan, sid):
    return next(st for op in plan["operations"] for su in op["setups"] for st in su["steps"] if st["id"] == sid)


def test_realized_on_one_side_is_still_a_chain():
    """审查查出：D3（S2–S3 60）挂在做 S2 的 40.31——这一步按 L 定位、S3 也不是这次做出的，仍要按跟踪图算链，照样不通过"""
    plan, reqs = _draft()
    _step(plan, "W40_31")["realizes"] = ["w:D3"]
    rep = evaluate(plan, reqs)
    d3 = next(r for r in rep.rows if r.item == "w:D3")
    assert d3.status == FAIL and d3.data["closing_mm"] == pytest.approx((59.6, 60.4)) and "挂在这一步" in d3.message
    # 图纸尺寸不进余量用的图：40.31 的余量还是问渠的值（初稿 −0.05–1.05）
    a = next(r for r in rep.rows if r.section == ALLOWANCE and r.step == "W40_31")
    assert (a.data["z_min_mm"], a.data["z_max_mm"]) == pytest.approx((-0.05, 1.05))


def test_realized_directly_is_direct():
    """图纸尺寸两端都在这次装夹做出（D4：S3、S4 都在工序 40 调头前）、或一端是这一步的定位面：直接保证（定位误差看 B1c-2）"""
    plan, reqs = _sh301()
    _step(plan, "W40_22")["realizes"] = ["w:D4"]
    assert next(r for r in evaluate(plan, reqs).rows if r.item == "w:D4").status == NA
    _step(plan, "W40_31")["realizes"] = ["w:D3"]                 # S2–S3：S3 不是这次装夹做的……
    assert next(r for r in evaluate(plan, reqs).rows if r.item == "w:D3").status == PASS          # 走链（± 0.3 正好）
    plan["operations"][1]["setups"][1]["locating"] = [{"id": "L1", "method": "centers", "features": ["w:S3"]}]
    assert next(r for r in evaluate(plan, reqs).rows if r.item == "w:D3").status == NA            # ……改成按 S3 定位：直接


def test_redundant_dims_make_a_loop_and_are_unknown():
    """同一对面写了两条工序尺寸（跟踪图成环）：两点之间不止一条路，不任取一条，判不了"""
    plan, reqs = _sh301()
    st = _step(plan, "W40_32")
    st["process_dims"].append({"id": "c40_33", "features": ["w:S1"], "from": ["w:S2"], "kind": "distance", "state": "finish",
                               "nominal_mm": 12, "upper_mm": 0.05, "lower_mm": -0.05, "source": SRC})
    rep = evaluate(plan, reqs)
    r = next(r for r in rep.rows if r.section == ALLOWANCE and r.step == "W40_32")
    assert r.status == UNKNOWN and "不止一条路" in r.message


def test_semi_and_final_in_same_step_shaft():
    plan, reqs = _shaft()
    _step(plan, "W2")["realizes"] = ["w:C1"]
    plan["operations"][0]["setups"][0]["steps"].pop()          # 没有 W3：W2 写半精尺寸又挂最终特性
    rows = [r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE]
    last = rows[-1]
    assert "零件要求 w:C1" in last.item and (last.data["z2_min_mm"], last.data["z2_max_mm"]) == pytest.approx((0.335, 0.398))


def test_bare_hole_without_any_size_has_a_row():
    plan, reqs = _shaft()
    reqs["w"]["features"].append({"id": "h", "kind": "hole", "faces": [_cyl(4.0, x=50.0, axis=(0, 0, 1))]})
    _step(plan, "W1")["produces"].append({"feature": "w:h", "state": "finish"})
    rows = [r for r in evaluate(plan, reqs).rows if r.section == ALLOWANCE and r.data.get("feature") == "w:h"]
    assert len(rows) == 1 and rows[0].status == UNKNOWN


def test_requirement_question_on_characteristic_holds_design_row():
    plan, reqs = _sh301()
    reqs["w"]["open_questions"] = [{"id": "Q9", "text": "图纸 40 对不上模型", "characteristics": ["D1"]}]
    r = next(r for r in evaluate(plan, reqs).rows if r.item == "w:D1")
    assert r.status == UNKNOWN and r.questions == ["零件要求 w Q9"]


def test_datum_unify_ignores_cast_and_measurement_locators():
    """混了铸面的装夹按其中的已加工面比；在机测量（probed）不算定位组合"""
    plan, reqs = _sh301()
    reqs["w"]["features"].append({"id": "X", "kind": "plane", "faces": [{"surface": "plane", "center": [80.0, 20.0, 0.0],
                                  "area_mm2": 50.0, "normal": [0, 1, 0], "point": [80.0, 20.0, 0.0]}]})
    plan["operations"][0]["setups"][1]["locating"] = [{"id": "L1", "method": "centers", "features": ["w:L"]}]
    plan["operations"].append(copy.deepcopy(plan["operations"][1]))
    plan["operations"][2]["seq"] = 50
    for su in plan["operations"][1]["setups"] + plan["operations"][2]["setups"]:
        su["locating"] = [{"id": "L1", "method": "centers", "features": ["w:L"]}]
    plan["operations"][1]["setups"][0]["locating"].append(
        {"id": "L2", "method": "adjustable_support", "features": ["w:X"], "surface_state": "as_cast"})
    plan["operations"][2]["setups"][0]["locating"].append({"id": "L2", "method": "probed", "features": ["w:S3"]})
    rep = evaluate(plan, reqs)
    u = next(r for r in rep.rows if r.item == "基准统一：w")
    assert u.status == PASS and "w:L" in u.message

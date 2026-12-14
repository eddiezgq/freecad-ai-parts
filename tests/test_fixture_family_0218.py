"""ADR-0218 S2b：按自研元件族生成元件、算夹紧力。

- 手算对照题：M12（P 1.75），拧紧力矩 20 N·m，μG = μT = 0.16——
  d2 = 12 − 0.649519 × 1.75 = 10.86334；分母 = 0.16 × 1.75 + 0.58 × 10.86334 × 0.16 + 4 × 0.16 = 1.92812 mm；
  F = 20000 / 1.92812 = 10372.8 N。代码与它相差不超过 0.5%（ADR-0218 S2 验收）
- 生成的件：status design、厂家“问渠自研设计”、设计值都写族表规则号；照底板螺纹、照需求高度；格式合法；同样的需求生成同一件
- 反例：顶丝孔高小于螺纹公称直径（R2）不生成，写明原因
- 工序 10 测试件那套：现有件、公开库件都不行时按族生成，拼得上；用一组带出处的测试工况算出 F3
"""

import json
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import family as FM
from engine.workholding.clamping import Friction, Load, LoadCase
from tests.test_schema import _validator
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parent.parent
REC = json.loads((ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json").read_text(encoding="utf-8"))


def _plate():
    plates, _ = J.real_library()
    return min(plates, key=lambda p: A._num(p, "length_mm") * A._num(p, "width_mm"))


def test_hand_calculation():
    f, text = FM.set_screw_push(20.0, 12.0, 1.75, 0.16, 0.16)
    d2 = 12 - 0.649519 * 1.75
    hand = 20000 / (0.16 * 1.75 + 0.58 * d2 * 0.16 + 4 * 0.16)
    assert hand == pytest.approx(10372.8, abs=0.1)
    assert f == pytest.approx(hand, rel=0.005)
    assert "计算值、未经实物试验" in text


def test_generated_part_is_a_labelled_design():
    m = FM.side_clamp(19.0, 137.0, _plate())
    c = m.comp
    assert c["status"] == "design" and c["vendor"].startswith("问渠自研设计")
    assert not list(_validator("component.schema.json").iter_errors(c))
    p = c["params"]
    assert p["stop_screw_thread"]["value"] == "M12" and p["stop_screw_heights_mm"]["value"] == [19.0]
    assert p["body_across_flats_mm"]["value"] == 36.0 and p["height_mm"]["value"] == 31.0
    assert p["stop_screw_length_mm"]["value"] == 70.0          # F 36 + 伸出上限 min(137, 36) = 72 → 向下圆整到 70
    for k in ("body_across_flats_mm", "height_mm", "stop_screw_length_mm", "material"):
        assert p[k]["method"] == "design" and p[k]["source"]["doc"] == "src-fap-fixture-families"
        assert " R" in p[k]["source"]["note"]
    assert "clamping_force_n" not in p                          # 没给拧紧力矩和端头摩擦：不算
    assert FM.side_clamp(19.0, 137.0, _plate()).comp["id"] == c["id"]        # 同样的需求同一件
    with_force = FM.side_clamp(19.0, 137.0, _plate(), torque_nm=20.0, tip_mu=(0.16, "测试工况")).comp
    assert with_force["id"] == c["id"]                          # 给不给力矩是用法，不是另一件
    assert "平端" in c["note"]


def test_r3_rounding_and_empty_reach():
    m = FM.side_clamp(19.0, 20.0, _plate())                     # 外侧只有 20：K = 36 + 20 = 56 → 55，伸出 ≤ 20
    assert m.comp["params"]["stop_screw_length_mm"]["value"] == 55.0
    m = FM.side_clamp(19.0, 5.0, _plate())                      # K = 41 → 40，40 − 12 = 28 ≥ 螺母高 10.8：仍可
    assert m.comp is not None
    assert FM.side_clamp(19.0, None, _plate()).comp["params"]["stop_screw_length_mm"]["value"] == 70.0


def test_m16_hand_point():
    """第二个手算点：M16（P 2），30 N·m，μG = μT = 0.16——d2 = 16 − 1.299038 = 14.700962；
    分母 = 0.32 + 0.58 × 14.700962 × 0.16 + 16/3 × 0.16 = 0.32 + 1.364249 + 0.853333 = 2.537582；F = 30000 / 2.537582 = 11822.3 N"""
    f, _ = FM.set_screw_push(30.0, 16.0, 2.0, 0.16, 0.16)
    assert f == pytest.approx(11822.3, rel=0.005)


def test_force_written_only_with_inputs():
    c = FM.side_clamp(19.0, 137.0, _plate(), torque_nm=20.0, tip_mu=(0.16, "测试工况")).comp
    f = c["params"]["clamping_force_n"]
    assert f["method"] == "computed" and f["value"] == pytest.approx(10372.8, abs=0.1)
    assert "测试工况" in f["source"]["formula"]


def test_too_low_hole_is_refused():
    m = FM.side_clamp(10.0, 137.0, _plate())
    assert m.comp is None and "R2" in m.why


def test_op10_test_library_gets_a_designed_side_clamp():
    g = REC["runs"]["test"]["gap"]
    assert g["ok_with"] is None and g["design"]["status"] == "design"
    assert g["design"]["model"].startswith("SC-M12-H19-K70-")
    assert "拼得上" in g["design_why"]
    lib = REC["runs"]["test"]["items"]["库里的件够不够拼"]["findings"]
    assert any(s == "warn" and m.startswith("自研设计：") and "未经实物验证" in m for s, m in lib)


def test_f3_with_designed_part_under_test_conditions():
    """测试工况（不是机壳的真实工况）：零件与支承的摩擦 0.15、端头摩擦 0.16、拧紧力矩 20 N·m、切削力 300/200/−100 N——
    出处都写“测试工况”。F3 用自研件算出的夹紧力算出结论"""
    job, geom, setup, feats, rj = J.load(ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10.json")
    real_plates, _ = J.real_library()
    _, stock, comps, _ = J.D.load_stock(ROOT / job["libraries"]["test"]["stock"])
    from engine.fixture import realpart as R
    res = R.run(geom, setup, feats, rj, real_plates, stock, comps)
    plate = next(p for p in real_plates if p["id"] == res.assembly.plate)
    made = FM.side_clamp(19.0, min(n.room_mm for n in res.gap.needs), plate, torque_nm=20.0, tip_mu=(0.16, "测试工况"))
    a = res.gap.design_assembly
    assert a is not None and a.status == "ok"
    # 把夹紧力换成带输入算出的那一件的数（同一外形，只多了 clamping_force_n）
    cols = []
    for c in a.columns:
        if c.press is not None:
            top = c.parts[-1]
            e = A.elem_info(made.comp)
            assert e.adj == top.elem.adj
            c = A.replace(c, parts=[*c.parts[:-1], A.replace(top, elem=e)])
        cols.append(c)
    a2 = A.replace(a, columns=cols)
    for c in a2.columns:
        if c.press is not None:
            assert c.parts[-1].elem.force == pytest.approx(10372.8, abs=0.1)          # F3 取用的就是自研件算出的夹紧力
    p = (a2.pose[1] + 250, a2.pose[2] + 90, a2.pose[3] + 60)
    cases = [LoadCase("测试铣削", (Load("Fc", (300.0, 200.0, -100.0), p),))]
    r = A.checks(a2, Friction(0.15, "测试工况"), cases)
    assert r["F3"].status == "pass"                         # 有结论（不再是“缺夹紧力，判不了”）
    # 对照：拧紧力矩小到 0.01 N·m（夹紧力约 5 N），同样工况必须不通过——证明 F3 真用了这个夹紧力
    weak = FM.side_clamp(19.0, min(n.room_mm for n in res.gap.needs), plate, torque_nm=0.01, tip_mu=(0.16, "测试工况")).comp
    ew = A.elem_info(weak)
    cols_w = [A.replace(c, parts=[*c.parts[:-1], A.replace(c.parts[-1], elem=ew)]) if c.press is not None else c
              for c in a2.columns]
    assert A.checks(A.replace(a2, columns=cols_w), Friction(0.15, "测试工况"), cases)["F3"].status == "fail"

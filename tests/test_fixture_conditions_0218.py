"""ADR-0218 S7：判不了的项用有出处的数、理论计算或示意值补上，结论照算，示意值旁边写明；
夹不住时按 s* 与夹紧力成正比反算要多大夹紧力（供人迭代）。不联网、不需要 FreeCAD。"""

import json
import math
from pathlib import Path

import pytest
import yaml

from engine.fixture import family as FM
from engine.fixture import realpart as R
from engine.result import FAIL, UNKNOWN, WARN
from engine.workholding.clamping import Clamp, Load, LoadCase, check_clamping
from tests.test_workholding_clamping import MU, C, bottom
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]
JOB = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10.json"
REC = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json"


@pytest.fixture(scope="module")
def rec():
    return json.loads(REC.read_text(encoding="utf-8"))


def test_cutting_force_hand_calculation():
    """Kienzle（GJL250 那一行，数从表里读）：fz = 1.8 / 10、ap 2.2、κ 45°、ae = D（满刀宽，同时 5 齿）：
    每齿 kc1.1 · ap/sin κ · (fz · sin κ)^(1 − mc)，合力 = 5 × 每齿"""
    row = next(r for r in yaml.safe_load((ROOT / "analysis/common/kienzle.yaml").read_text(encoding="utf-8"))["rows"]
               if r["key"] == "GJL250")
    k = math.radians(45)
    tooth = row["kc11_MPa"] * (2.2 / math.sin(k)) * (0.18 * math.sin(k)) ** (1 - row["mc"])
    st, cond = J.conditions(json.loads(JOB.read_text(encoding="utf-8")))
    assert cond.cutting.fc_n == pytest.approx(5 * tooth) and cond.cutting.d_mm == 100
    assert (cond.cutting.radial_ratio, cond.cutting.axial_ratio) == (0.5, 0.5)
    assert st.friction_by_rule and st.safety_factor["K2"] == {"row": "face_mill_fc", "material": "cast_iron"}
    assert st.self_lock_friction["thread"]["mu"] == FM.mu_thread()
    assert cond.tip_mu[0] == 0.25 and cond.side_torque_nm == 20
    names = [w for _, w, *_ in cond.illustrative]
    assert any(w.startswith("主偏角 ° 45") for w in names) and any(w.startswith("径向力比 0.5") for w in names)
    job = json.loads(JOB.read_text(encoding="utf-8"))["conditions"]      # 作业里凡标了示意值的都列出
    flat = [*job["cutting"].values(), *(d for d in job.values() if isinstance(d, dict) and "tier" in d)]
    assert sum(d["tier"] == "示意值" for d in flat) == len(cond.illustrative)
    assert not any("kc1.1" in w or "f 1.8" in w for w in names)          # 有出处的数不算示意值


def test_no_conditions_means_nothing_filled():
    st, cond = J.conditions({})
    assert cond == R.Conditions() and st.safety_factor is None and not st.friction_by_rule


def test_set_screw_force_for_stops_without_rated_force():
    """可调挡块的顶丝当侧压用、没有标定夹紧力：按族表 set_screw_push 算，记为计算值并写公式；有标定力的不动；没工况不算"""
    stop = {"id": "s", "params": {"element_kind": {"value": "stop"}, "stop_screw_thread": {"value": "M16"}}}
    rated = {"id": "r", "params": {"element_kind": {"value": "stop"}, "stop_screw_thread": {"value": "M16"},
                                   "clamping_force_n": {"value": 1.0}}}
    cond = R.Conditions(side_torque_nm=20.0, tip_mu=(0.2, "表"))
    got = R._screw_forces({"s": stop, "r": rated}, cond)
    f, _ = FM.set_screw_push(20.0, 16, 2.0, FM.mu_thread(), 0.2)
    assert got["s"]["params"]["clamping_force_n"]["value"] == pytest.approx(round(f, 1))
    assert got["s"]["params"]["clamping_force_n"]["method"] == "computed" and "20 N·m" in got["s"]["params"]["clamping_force_n"]["source"]["formula"]
    assert got["r"] is rated and "clamping_force_n" not in stop["params"]
    assert R._screw_forces({"s": stop}, R.Conditions())["s"] is stop


def test_s_star_is_proportional_to_clamp_force():
    """反算的依据：没有不放大的载荷时，夹紧力 × α，s* 也 × α"""
    case = [LoadCase("侧推", (Load("F", (300.0, 0.0, 0.0), (50.0, 30.0, 20.0)),))]
    s = [check_clamping(bottom(), [Clamp(C("Q", (50, 30, 40), (0, 0, -1)), q, MU, "测试用")], case).s_star for q in (1000.0, 2500.0)]
    assert s[1] == pytest.approx(2.5 * s[0], rel=1e-6)


def test_every_run_has_a_hold_conclusion(rec):
    """有工况数据后，工序 10 每套库的“夹得住”都有结论（不是判不了）；不通过的写明反算；示意值逐条列出"""
    for k, r in rec["runs"].items():
        hold = r["items"]["夹得住"]
        assert hold["status"] != UNKNOWN, k
        assert any(s == WARN and m.startswith("用了示意值：径向力比") for s, m in hold["findings"]), k
        if hold["status"] == FAIL:
            assert any(m.startswith("反算：夹紧力要放大到") for _, m in hold["findings"]), k


def test_catalog_route_has_no_screw_torque(rec):
    """目录件加转接板那套没用顶丝式侧压件：不列拧紧力矩示意值，反算不说改力矩"""
    hold = rec["runs"]["catalog_side"]["items"]["夹得住"]["findings"]
    assert not any("拧紧力矩 N·m" in m for _, m in hold)
    hint = next(m for _, m in hold if m.startswith("反算："))
    assert "顶丝" not in hint and "加夹紧点" in hint
    test = rec["runs"]["test"]["items"]["夹得住"]["findings"]
    assert any("顶丝式侧压件拧紧力矩 N·m 20" in m for _, m in test)
    assert any(m.startswith("反算：") and "力矩要从 20 提到约" in m for _, m in test)


def test_reach_has_a_conclusion(rec):
    """刀够得着不碰：元件都在加工面上方禁区外，给结论（提醒），写明还要接问渠CAM 复查、现场试切"""
    for k, r in rec["runs"].items():
        it = r["items"]["刀够得着不碰"]
        assert it["status"] == WARN, k
        assert any("现场试切" in m for _, m in it["findings"])


def test_solution_book_lists_what_people_confirm(rec):
    """方案书开头列出要人确认、现场标定的数（示意值、工艺选定、理论取值），每个写明是哪一种、出处或理由"""
    md = (REC.with_suffix(".md")).read_text(encoding="utf-8")
    head = md.split("\n## ", 1)[0]
    assert "### 要人确认、现场标定的数" in head
    assert "| 示意值 | 径向力比" in head and "| 工艺选定 | 安全系数选档" in head and "| 理论计算 | 铣削宽度" in head
    assert "| 出处 |" not in head


def test_milling_cases_tool_centres_follow_the_pose():
    """刀心放在加工面四角和形心，按拼装位姿（转 90°、平移）换到底板坐标"""
    from types import SimpleNamespace

    f = R.Face.make("F7", (0.0, 0.0, 10.0), (0, 0, 1), [(0.0, 0.0, 10.0), (40.0, 0.0, 10.0), (40.0, 20.0, 10.0), (0.0, 20.0, 10.0)])
    a = SimpleNamespace(pose=(90, 100.0, 50.0, 5.0))
    cases = R._milling_cases(R.Cutting(1000.0, 20.0, 0.5, 0.5, ""), a, [7], {"F7": f})
    assert len(cases) == 5 * 96
    # 零件里的 (40, 0, 10) 转 90° 是 (0, 40, 10)，加平移 (100, 50, 5) → (100, 90, 15)；刀心在 (100, 90, 15) 时切削点离它 D/2
    pts = {tuple(round(v, 6) for v in c.loads[0].point) for c in cases if c.name.startswith("铣 F7 位置 2 ")}
    assert all(math.isclose(math.dist(q, (100.0, 90.0, 15.0)), 10.0, abs_tol=1e-5) for q in pts)
    assert R._milling_cases(R.Cutting(1000.0, 20.0, 0.5, 0.5, ""), a, [8], {"F7": f}) == []


def test_force_hint_preconditions():
    """反算只在齐次时给：有不放大的载荷、或有承载上限的支承（液压支撑）不给；力矩一句只在全是顶丝式时说；
    要求的倍数与 F3 同口径（安全系数和 required_safety 取大）"""
    from dataclasses import replace

    from engine.fixture import plan as P
    from engine.result import CheckResult, Finding
    f3 = CheckResult("F3")
    f3.findings.append(Finding(FAIL, "夹不住", measured=0.5))
    st = P.Settings(required_safety=2.0, cases=(LoadCase("c", (Load("F", (1.0, 0, 0), (0, 0, 0)),)),))
    cond = R.Conditions(side_torque_nm=20.0)
    h = R._force_hint(f3, st, cond, screw=True)
    assert h and "放大到 4 倍" in h[0] and "提到约 80 N·m" in h[0]
    assert "N·m" not in R._force_hint(f3, st, cond, screw=False)[0]
    assert R._force_hint(f3, st, cond, screw=True, capped=True) == []
    grav = replace(st, cases=(LoadCase("c", (Load("G", (0, 0, -1.0), (0, 0, 0), False),)),))
    assert R._force_hint(f3, grav, cond, screw=True) == []
    ok = CheckResult("F3")
    ok.findings.append(Finding(UNKNOWN, "判不了"))
    assert R._force_hint(ok, st, cond, screw=True) == []
    big = replace(st, required_safety=10.0, safety_factor={"K0": "base", "K1": "rough",
                  "K2": {"row": "face_mill_fc", "material": "cast_iron"}, "K3": "interrupted", "K4": "manual",
                  "K5": "handle_convenient", "K6": "contact_definite"})
    assert "放大到 20 倍" in R._force_hint(f3, big, cond, screw=False)[0]

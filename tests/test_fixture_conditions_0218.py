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
    assert cond.tip_mu[0] == 0.2 and cond.side_torque_nm == 20
    names = [w for _, w, *_ in cond.illustrative]
    assert any(w.startswith("主偏角 45") for w in names) and any(w.startswith("径向力比 0.5") for w in names)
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

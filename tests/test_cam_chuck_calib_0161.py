"""ADR-0161 实现 ②：卡盘与标定（B1–B6、C1–C2、G1）。

标准题的数取《数控编程与 CAM》书稿：第 31 章 31.5 节与附录 F.31.3 第 1 条（例子 1 调头装夹夹 M24 螺纹、粗车 Ø44；
MMK ZA5-6-46 公开说明书：最大夹持力 4800 kgf、最高转速 6000 rpm、“最高转速时动态夹持力降到静态的 1/3”反推全部卡爪质量矩 79.49 kg·mm；
安全系数 1.5、进给力 = 0.4 主切削力 是本书设定，只出现在测试里，不是哪家企业的值）、第 18 章 18.7 节（式 18.7.4）、第 37 章 37-④。
示例机床 EX-* 文件不改：每题用它的副本，副本里补的新字段只在测试里；作业里的摩擦系数、安全系数没有缺省，缺了一律报未知。
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import fixture as FX
from analysis.cam import kinematics as K
from tests.verification import record_verdict

ROOT = Path(__file__).resolve().parents[1]
KGF = 9.80665
F0_N = 4800.0 * KGF                        # ZA5-6-46 最大夹持力 4800 kgf（Haas 网站公开说明书）
N_MAX = 6000.0
MR_TOTAL = 2.0 * F0_N / (3.0 * (math.pi * N_MAX / 30.0) ** 2) * 1e3     # 1/3 规则反推：Σ m r = 2F0 / (3ω²)，kg·mm
KC11, MC = 2220.0, 0.14                    # C45E，analysis/common/kienzle.yaml
MU, S_Z, S_SP, FF = 0.1, 1.5, 1.5, 0.4     # 全是本书设定
SRC = {"kind": "catalog", "ref": "MMK ZA5-6-46 说明书（Haas 网站公开）"}
CHUCK = {"max_clamp_force_n": round(F0_N, 1), "max_rpm": N_MAX, "jaw_mass_moment_kg_mm": round(MR_TOTAL, 2), "jaw_type": "hard"}


def _model(name="EX-LATHE"):
    return json.loads((ROOT / "analysis" / "cam" / "machines" / f"{name}.json").read_text(encoding="utf-8"))


def _install(tmp_path, monkeypatch, model):
    d = tmp_path / "machines"
    d.mkdir(exist_ok=True)
    (d / f"{model['id']}.json").write_text(json.dumps(model), encoding="utf-8")
    monkeypatch.setenv("FAP_MACHINES_DIR", str(d))
    monkeypatch.setenv("FAP_MACHINES", str(tmp_path / "none.yaml"))


def _lathe(chuck=CHUCK, **kw):
    """EX-LATHE 副本，同 id（企业的覆盖示例，按真实机床读）：卡盘一组带出处"""
    m = _model()
    m["example"] = False
    if chuck is not None:
        m["spindle"]["chuck"] = dict(chuck)
        m["field_sources"] = {"spindle.chuck": SRC}
    m.update(kw)
    return m


def _setup(ap=2.5, chamfer=0.0, mu=MU, safety=True, ratio=FF, jaw_len=15):
    ch = {"jaw_len": jaw_len, "jaw_d": 80}
    if mu is not None:
        ch.update(friction_coeff=mu, friction_source="测试：本书设定")
    if ratio is not None:
        ch["feed_force_ratio"] = ratio
    ms = {"chuck": ch}
    if safety:
        ms["safety"] = {"s_z": S_Z, "s_sp": S_SP, "source": "测试：本书设定"}
    return {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]], "chamfer_mm": chamfer,
            "stock_d_mm": 44, "kienzle": "C45E", "cut": {"rough": {"vc": 200, "f": 0.275, "ap": ap}}, "machine_sim": ms}


def _texts(r, level, side=None):
    return [c["text"] for p in r["data"]["programs"] if side in (None, p["side"]) for c in p["checks"] if c["level"] == level]


def _run(setup):
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]
    return r


# ---------------------------------------------------------------- 出处规则
def test_chuck_fields_follow_the_source_rule():
    m = _model()
    m["spindle"]["chuck"] = dict(CHUCK)
    m["example"] = True
    assert FX.chuck_data(m)["max_clamp_force_n"] == pytest.approx(F0_N, abs=0.1) and FX.chuck_data(m)["jaw_type"] == "hard"
    m["example"] = False                                     # 真实机床没有出处：当它不存在
    assert set(FX.chuck_data(m).values()) == {None}
    assert FX.unsourced_fields(m) == [f"spindle.chuck.{k}" for k in CHUCK]
    m["field_sources"] = {"spindle.chuck": {"kind": "example", "ref": "x"}}      # example 不算出处
    assert FX.chuck_data(m)["max_rpm"] is None
    m["field_sources"] = {"spindle.chuck.max_rpm": SRC}      # 逐字段：只有这一个有出处
    d = FX.chuck_data(m)
    assert d["max_rpm"] == N_MAX and d["max_clamp_force_n"] is None
    m["field_sources"] = {"spindle.chuck": SRC}
    m["spindle"]["chuck"]["max_rpm"] = -5                    # 不是正数：当没有
    assert FX.chuck_data(m)["max_rpm"] is None and FX.chuck_data(m)["max_clamp_force_n"] is not None
    # 副主轴的卡盘各读各的
    m["sub_spindle"] = {"chuck": {"max_rpm": 3000.0}}
    assert FX.chuck_data(m, "sub_spindle")["max_rpm"] is None
    m["field_sources"]["sub_spindle.chuck"] = SRC
    assert FX.chuck_data(m, "sub_spindle")["max_rpm"] == 3000.0


def test_job_inputs_have_no_defaults():
    assert FX.job_chuck({})["mu"] is None and FX.job_chuck({"friction_coeff": 0.1})["mu"] is None       # 没写出处
    assert FX.job_chuck({"friction_coeff": 0.1, "friction_source": "  "})["mu"] is None
    assert FX.job_chuck({"friction_coeff": 1.2, "friction_source": "x"})["mu"] is None                  # 要在 (0, 1)
    assert FX.job_chuck({"friction_coeff": 0.1, "friction_source": "车间标定"})["mu"] == 0.1
    assert FX.job_chuck({})["ff_ratio"] is None and FX.job_chuck({"feed_force_ratio": 0.4})["ff_ratio"] == 0.4
    assert FX.safety_factors(None) == {"s_z": None, "s_sp": None, "source": None}
    assert FX.safety_factors({"s_z": 1.5, "s_sp": 1.5})["s_z"] is None                                   # 没写出处
    assert FX.safety_factors({"s_z": 0.5, "s_sp": 1.5, "source": "x"})["s_z"] is None                    # 要 ≥ 1
    assert FX.safety_factors({"s_z": 1.5, "s_sp": 2.0, "source": "x"}) == {"s_z": 1.5, "s_sp": 2.0, "source": "x"}


# ---------------------------------------------------------------- 31-①：公式与书中的数
def test_31_5_formulas_match_the_book_numbers():
    # 1/3 规则反推质量矩 79.49 kg·mm；最高转速处离心力占 2/3 F0（书表 31.5.1：31.381 kN）
    assert MR_TOTAL == pytest.approx(79.49, abs=0.01)
    assert FX.centrifugal_n(MR_TOTAL, N_MAX) == pytest.approx(2.0 / 3.0 * F0_N, rel=1e-9)
    assert FX.centrifugal_n(MR_TOTAL, N_MAX) / 1000 == pytest.approx(31.381, abs=0.005)
    assert FX.n_allow_rpm(F0_N, MR_TOTAL, F0_N / 3.0) == pytest.approx(N_MAX, rel=1e-9)
    assert FX.n_allow_rpm(F0_N, MR_TOTAL, F0_N) == 0.0
    # 例子 1（κr = 95°）：F_c = 1829.6 N、F_f = 0.4 F_c；调头夹 Ø24、粗车 Ø44、μ 0.1（表 31.5.3）
    fc = FX.cutting_force_n(KC11, MC, 2.5, 0.275, 95.0)
    assert fc == pytest.approx(1829.6, abs=0.1)
    f_sp = FX.grip_required_n(fc, 44.0, 24.0, 0.1, 1.5, FF * fc)
    assert f_sp / 1000 == pytest.approx(51.497, abs=0.01)
    n = 1000.0 * 200.0 / (math.pi * 44.0)
    f_sp0 = S_SP * (f_sp + FX.centrifugal_n(MR_TOTAL, n))
    assert f_sp0 / 1000 == pytest.approx(79.983, abs=0.05) and f_sp0 > F0_N                  # 夹不住
    # 同样的力，夹 Ø40 比夹 Ø24 需要的小（D/d 最要紧）
    assert FX.grip_required_n(fc, 44.0, 40.0, 0.1, 1.5, FF * fc) < f_sp


def test_grip_diameter_is_the_smallest_in_the_jaws():
    prof = [(0, 30), (40, 30), (40, 40), (100, 40), (100, 35), (125, 35), (125, 24), (155, 24)]
    assert FX.grip_diameter(prof, 15, "right") == 24 and FX.grip_diameter(prof, 15, "left") == 30
    assert FX.grip_diameter(prof, 50, "right") == 24                       # 夹到 Ø35 段也取最小
    assert FX.grip_diameter([(0, 30), (10, 22)], 5, "right") == pytest.approx(22.0)


# ---------------------------------------------------------------- 31-①：整条车削流程
def test_31_1_turned_end_in_the_chuck_cannot_hold_then_halved_cut_passes(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _lathe())
    r = _run(_setup())
    errs = _texts(r, "error", "left")
    assert len(errs) == 1 and "粗车夹不住" in errs[0] and "夹 Ø24、切 Ø44" in errs[0] and "μ = 0.1" in errs[0]
    cc = next(p for p in r["data"]["programs"] if p["side"] == "left")["chuck_check"]
    case = next(c for c in cc["cases"] if c["name"] == "粗车")
    assert case["d_grip"] == 24 and case["f_sp0_n"] > case["f0_n"] and cc["status"] == "error"
    assert case["f_sp0_n"] / 1000 == pytest.approx(79.9, abs=1.0)           # 书 79.983（κr 95°），这里 κr 取 90°
    # 右端（夹毛坯 Ø44）不报这条
    assert not [t for t in _texts(r, "error", "right") if "夹不住" in t]
    # ap 减半：调头夹得住（书：ap 减半后通过）
    r2 = _run(_setup(ap=1.25))
    assert not [t for t in _texts(r2, "error") if "夹不住" in t]
    c2 = next(p for p in r2["data"]["programs"] if p["side"] == "left")["chuck_check"]
    assert c2["status"] == "pass" and c2["cases"][0]["verdict"] == "pass"
    record_verdict(("例 1 调头夹 Ø24、μ 0.1：夹持力不够（31-①）", "example 1 flip setup on Ø24, μ 0.1: clamp force insufficient (31-①)"), "fail", "fail")
    record_verdict(("ap 减半后夹持力够（31-①）", "clamp force sufficient with ap halved (31-①)"), "pass", "pass")


def test_31_1_grip_on_a_larger_diameter_needs_less_force(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _lathe())
    s = _setup()
    s["segments"] = [[30, 40], [44, 60], [40, 25]]                          # 调头夹的右端是 Ø40 段
    r = _run(s)
    cc = next(p for p in r["data"]["programs"] if p["side"] == "left")["chuck_check"]
    assert cc["cases"][0]["d_grip"] == 40
    r24 = _run(_setup())
    c24 = next(p for p in r24["data"]["programs"] if p["side"] == "left")["chuck_check"]
    assert cc["cases"][0]["f_sp0_n"] < c24["cases"][0]["f_sp0_n"] * 0.7


def test_missing_inputs_are_unknown_not_pass(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _lathe())
    # 不填 μ：未知，写明没填摩擦系数，不当通过
    r = _run(_setup(ap=1.25, mu=None))
    u = [t for t in _texts(r, "unknown") if "夹持力没查" in t]
    assert u and all("没填摩擦系数" in t for t in u) and not [t for t in _texts(r, "error") if "夹不住" in t]
    assert all("chuck_check" in p and p["chuck_check"]["status"] == "unknown" for p in r["data"]["programs"])
    record_verdict(("不填摩擦系数：夹持力报未知（31-①）", "no friction coefficient: clamp force is unknown (31-①)"), "unknown", "unknown")
    # 不填安全系数：未知（没有缺省）
    r = _run(_setup(ap=1.25, safety=False))
    u = [t for t in _texts(r, "unknown") if "夹持力没查" in t]
    assert u and all("安全系数" in t and "没有缺省" in t and "摩擦系数" not in t for t in u)
    record_verdict(("不填安全系数：夹持力报未知（31-①、ADR-0161 决定 3）", "no safety factors: clamp force is unknown (31-①, ADR-0161 decision 3)"),
                   "unknown", "unknown")
    # 摩擦系数填 1.2（要在 (0, 1)）：当没填
    r = _run(_setup(ap=1.25, mu=1.2))
    assert [t for t in _texts(r, "unknown") if "夹持力没查" in t]
    # 没选材料：切削力算不出
    s = _setup(ap=1.25)
    del s["kienzle"]
    assert [t for t in _texts(_run(s), "unknown") if "夹持力没查" in t and "没选材料" in t]
    # 没写 chuck 的作业（没有装夹要查）：不报这几条
    s = _setup()
    del s["machine_sim"]["chuck"]
    r = _run(s)
    assert not [t for t in _texts(r, "unknown") + _texts(r, "error") if "夹持力" in t or "卡盘最高转速" in t]
    assert all("chuck_check" not in p for p in r["data"]["programs"])


def test_machine_without_chuck_data_is_unknown(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _lathe(chuck=None))                     # 机床文件没有卡盘一组
    r = _run(_setup(ap=1.25))
    assert [t for t in _texts(r, "unknown") if "夹持力没查" in t and "没写卡盘最大夹持力" in t]
    assert [t for t in _texts(r, "unknown") if "没写卡盘最高转速" in t and "只与主轴最高转速比过" in t]
    # 真实机床里写了但没出处：同样当不存在
    m = _lathe()
    del m["field_sources"]
    _install(tmp_path, monkeypatch, m)
    assert [t for t in _texts(_run(_setup(ap=1.25)), "unknown") if "没写卡盘最大夹持力" in t]


def test_b2_chuck_speed_and_b3_centrifugal(tmp_path, monkeypatch):
    # B2：卡盘最高转速比工序最高转速（G50 缺省 3000 与机床取小）低：错误
    _install(tmp_path, monkeypatch, _lathe(chuck={**CHUCK, "max_rpm": 2000.0}))
    r = _run(_setup(ap=1.25))
    assert [t for t in _texts(r, "error") if "超过卡盘最高转速 2000 rpm" in t]
    # B2 缺：另报卡盘转速未知，夹持力照查
    ck = {k: v for k, v in CHUCK.items() if k != "max_rpm"}
    _install(tmp_path, monkeypatch, _lathe(chuck=ck))
    r = _run(_setup(ap=1.25))
    assert [t for t in _texts(r, "unknown") if "没写卡盘最高转速" in t]
    assert next(p for p in r["data"]["programs"] if p["side"] == "left")["chuck_check"]["status"] == "pass"
    # B3 缺：离心力报未知；静态就已经不够的，仍是错误（没算的离心力只会更大）
    ck = {k: v for k, v in CHUCK.items() if k != "jaw_mass_moment_kg_mm"}
    _install(tmp_path, monkeypatch, _lathe(chuck=ck))
    r = _run(_setup(ap=1.25))
    assert [t for t in _texts(r, "unknown") if "没写卡爪质量矩，离心力没算" in t]
    assert next(p for p in r["data"]["programs"] if p["side"] == "left")["chuck_check"]["status"] == "unknown"
    errs = _texts(_run(_setup()), "error", "left")
    assert len(errs) == 1 and "夹不住" in errs[0] and "离心力" in errs[0]
    # 进给力与主切削力之比没填：扭矩部分够也只能报未知；扭矩部分就不够的仍是错误
    _install(tmp_path, monkeypatch, _lathe())
    assert [t for t in _texts(_run(_setup(ap=1.25, ratio=None)), "unknown") if "进给力" in t and "没计入" in t]
    assert [t for t in _texts(_run(_setup(ratio=None)), "error", "left") if "夹不住" in t and "进给力" in t]


def test_b4_soft_jaw_asks_for_the_mass_moment_and_b6_overrides_b3(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _lathe(chuck={**CHUCK, "jaw_type": "soft"}))
    r = _run(_setup(ap=1.25))
    assert [t for t in _texts(r, "warn") if "软爪" in t and "jaw_mass_moment_kg_mm" in t]
    # 作业里另填质量矩（B6）：覆盖 B3，不再提示；离心力按新值算（书表 31.5.2：质量矩 × 1.5）
    s = _setup(ap=1.25)
    s["machine_sim"]["chuck"]["jaw_mass_moment_kg_mm"] = round(MR_TOTAL * 1.5, 2)
    r2 = _run(s)
    assert not [t for t in _texts(r2, "warn") if "软爪" in t]
    a = next(p for p in r["data"]["programs"] if p["side"] == "left")["chuck_check"]["cases"][0]
    b = next(p for p in r2["data"]["programs"] if p["side"] == "left")["chuck_check"]["cases"][0]
    assert b["f_cen_n"] == pytest.approx(a["f_cen_n"] * 1.5, rel=1e-4)
    # 硬爪不提示
    _install(tmp_path, monkeypatch, _lathe())
    assert not [t for t in _texts(_run(_setup(ap=1.25)), "warn") if "软爪" in t]
    # B4 缺：不提示
    ck = {k: v for k, v in CHUCK.items() if k != "jaw_type"}
    _install(tmp_path, monkeypatch, _lathe(chuck=ck))
    assert not [t for t in _texts(_run(_setup(ap=1.25)), "warn") if "软爪" in t]


# ---------------------------------------------------------------- 18-③：回转轴零点与标定
def _ac(measured=True, offset=0.01, example=True, sourced=False):
    m = _model("EX-5AX-AC")
    m["example"] = example
    if measured:
        m["calibration"] = {"kind": "measured", "date": "2026-11-20", "by": "测试员", "method": "球杆仪 + 标定球", "items": ["axes.A.zero_offset_deg"]}
    for ax in m["axes"]:
        if ax["id"] == "A":
            ax["zero_offset_deg"] = offset
    if sourced:
        m["field_sources"] = {"calibration": {"kind": "measured", "ref": "测试员 2026-11-20 球杆仪"}, "axes.A": {"kind": "measured", "ref": "同上"}}
    return m


def _tip_shift(m, q):
    base = copy.deepcopy(m)
    for ax in base["axes"]:
        ax.pop("zero_offset_deg", None)
    base.pop("calibration", None)
    p0, _ = K.forward(base, q)
    p1, _ = K.forward(m, q)
    return float(np.linalg.norm(p1 - p0))


def test_18_3_zero_offset_shifts_the_tip_by_the_first_order_formula():
    m = _ac()
    q = {"X": 12.0, "Y": -30.0, "Z": 20.0, "A": 35.0, "C": 70.0}
    # 式 (18.7.4)：|δp| = ρ·|δθ0|，ρ 是刀尖到该轴轴线的距离（A 在工件链最外一根，轴线固定在机床里）
    tool, _ = K.chains(m)
    tip = (K._chain(tool, q) @ np.append(K._tool0(m, 0.0)[0], 1.0))[:3]
    a = next(x for x in m["axes"] if x["id"] == "A")
    d = np.asarray(a["direction"], float) / np.linalg.norm(a["direction"])
    v = tip - np.asarray(a["point_mm"], float)
    rho = float(np.linalg.norm(v - (v @ d) * d))
    assert rho > 100.0
    assert _tip_shift(m, q) == pytest.approx(rho * math.radians(0.01), rel=1e-6)
    # 零点修正翻倍，偏移翻倍
    assert _tip_shift(_ac(offset=0.02), q) == pytest.approx(2 * _tip_shift(m, q), rel=1e-6)
    record_verdict(("zero_offset 0.01° 的刀尖偏移与一阶公式一致（18-③、式 18.7.4）", "tip shift from a 0.01° zero offset agrees with the first-order formula (18-③, eq. 18.7.4)"),
                   "pass", "pass")


def test_zero_offset_only_applies_when_measured_and_sourced():
    q = {"X": 0.0, "Y": 0.0, "Z": 0.0, "A": 30.0, "C": 0.0}
    assert _tip_shift(_ac(), q) > 0.01
    m = _ac(measured=False)                                            # 没有 calibration：按名义值（零点修正不生效）
    assert FX.zero_offsets(m) == {} and K.forward(m, q)[0] == pytest.approx(K.forward(_ac(offset=0.0, measured=False), q)[0])
    m = _ac()
    m["calibration"]["kind"] = "nominal"
    assert FX.zero_offsets(m) == {} and FX.calibration_info(m) == {"kind": "nominal", "text": "名义值"}
    # 真实机床：measured 也要有出处；没有就按名义值，机床窗口标没出处
    r = _ac(example=False)
    assert FX.zero_offsets(r) == {} and FX.calibration_info(r)["kind"] == "nominal"
    assert set(FX.unsourced_fields(r)) == {"calibration", "axes.A.zero_offset_deg"}
    r = _ac(example=False, sourced=True)
    assert FX.zero_offsets(r) == {"A": 0.01} and FX.unsourced_fields(r) == []
    # 直线轴上写了也不认
    m = _ac()
    m["axes"][0]["zero_offset_deg"] = 1.0
    assert FX.zero_offsets(m) == {"A": 0.01}


def test_inverse_returns_commands_so_forward_of_inverse_is_the_same_point():
    m = _ac(offset=0.05)
    q = {"X": 5.0, "Y": 7.0, "Z": 3.0, "A": 30.0, "C": 20.0}
    tip, axis = K.forward(m, q)
    s = K.inverse(m, tip, axis, 0.0, prefer={"A": 30.0, "C": 20.0})
    p2, a2 = K.forward(m, s)
    assert np.allclose(p2, tip, atol=1e-6) and np.allclose(a2, axis, atol=1e-9)
    assert s["A"] == pytest.approx(30.0, abs=1e-6)                       # 指令值，不含修正：RTCP 程序（刀尖点路径）不受零点影响


def test_report_says_nominal_or_measured_with_date_and_who():
    assert FX.calibration_info({}) == {"kind": "nominal", "text": "名义值"}
    info = FX.calibration_info(_ac())
    assert info["kind"] == "measured" and info["text"] == "实测（2026-11-20，测试员）" and info["items"] == ["axes.A.zero_offset_deg"]
    # 整机仿真结果里带上
    from tests.test_cam_machine_sim import MILL, OK
    p = cam.run({**MILL, "machine_sim": OK})["data"]["programs"][0]
    assert p["machine_sim"]["calibration"] == {"kind": "nominal", "text": "名义值"}


def test_report_of_a_measured_machine_in_a_full_run(tmp_path, monkeypatch):
    from tests.test_cam_machine_sim import MILL, OK
    m = _model("EX-VMC")
    m["example"] = False
    m["calibration"] = {"kind": "measured", "date": "2026-11-20", "by": "测试员"}
    m["field_sources"] = {"calibration": {"kind": "measured", "ref": "测试员 2026-11-20"}}
    _install(tmp_path, monkeypatch, m)
    p = cam.run({**MILL, "machine_sim": OK})["data"]["programs"][0]
    assert p["machine_sim"]["calibration"]["text"] == "实测（2026-11-20，测试员）"


# ---------------------------------------------------------------- G1：刀补寄存器
def test_37_4_lathe_x_wear_reader():
    m = {"example": True, "offsets": {"lathe_x_wear": "radius"}}
    assert FX.lathe_x_wear(m) == "radius"
    assert FX.lathe_x_wear({"example": True, "offsets": {"lathe_x_wear": "diameter"}}) == "diameter"
    assert FX.lathe_x_wear({"example": True}) is None                                # 没写：未知（补偿提议对 X 报未知）
    assert FX.lathe_x_wear({"example": True, "offsets": {"lathe_x_wear": "bogus"}}) is None
    r = {"example": False, "offsets": {"lathe_x_wear": "radius"}}
    assert FX.lathe_x_wear(r) is None and FX.unsourced_fields(r) == ["offsets.lathe_x_wear"]     # 真实机床没出处：当不存在
    r["field_sources"] = {"offsets": {"kind": "manual", "ref": "FANUC 0i-TF 说明书 刀补一章"}}
    assert FX.lathe_x_wear(r) == "radius" and FX.unsourced_fields(r) == []
    record_verdict(("lathe_x_wear 读取：直径 / 半径 / 未知（37-④）", "lathe_x_wear reader: diameter / radius / unknown (37-④)"), "pass", "pass")


def test_37_4_lathe_x_wear_by_machine_id(tmp_path):
    """按机床编号读 G1：取机床文件本身；旧字段视图（machines.get）顶层没有 offsets，以前读出来永远是未知（刀补提议规则起草用）"""
    from analysis.cam import machines as M

    env = {"FAP_MACHINES_DIR": str(tmp_path / "machines"), "FAP_MACHINES": str(tmp_path / "none.yaml")}
    m = M.copy_model("EX-LATHE", "WQ-L1", "演示数控车床（虚构）", env)
    m["offsets"] = {"lathe_x_wear": "diameter"}
    m["field_sources"] = {"offsets.lathe_x_wear": {"kind": "manual", "ref": "FANUC 车床刀补画面（演示）"}}
    M.save_model(m, env)
    assert "offsets" not in M.get("WQ-L1", env)                    # 旧字段视图里没有：不能从这里读
    assert FX.lathe_x_wear_of("WQ-L1", env) == "diameter"
    del m["field_sources"]
    M.save_model(m, env)
    assert FX.lathe_x_wear_of("WQ-L1", env) is None                # 真实机床没出处：仍是未知
    assert FX.lathe_x_wear_of("EX-LATHE", env) is None             # 示例车床没写：未知
    assert FX.lathe_x_wear_of("NO-SUCH", env) is None

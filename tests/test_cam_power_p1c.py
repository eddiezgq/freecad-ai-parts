"""M49 P1 包 C：功率与扭矩（书 1 章⑦、4 章①～⑤、11 章②）——主偏角、铣削平均切屑厚度精确式、钻头顶角进公式；
比主轴扭矩；缺传动效率时超额定照样判错误；车削的钻孔、镗孔、切槽、切断都算功率，算不了的列待确认；程序模式也查功率。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import machine_model as MM
from analysis.cam import machines, power
from assist import cam_process as CP
from tests.verification import record

K11, MC = 2220.0, 0.14            # C45E（kienzle.yaml）


def _st20():
    """Haas ST-20 的旧视图：14.9 kW、最大扭矩 203 N·m（机床文件 source 里的规格页原文），没有传动效率"""
    return MM.legacy_view(machines.model("HAAS-ST-20"))


def test_turning_power_uses_cutting_edge_angle():
    """κr = 45°：b = a_p / sin κr、h = f · sin κr，F_c = k_c1.1 · b · h^(1−m_c)（书 (4.3.3)）"""
    ap, f, vc, kr = 2.0, 0.3, 120.0, 45.0
    s = math.sin(math.radians(kr))
    hand = K11 * (ap / s) * (f * s) ** (1 - MC) * vc / 60000.0
    got = power.turning_kw(K11, MC, ap, f, vc, kr)
    record(("车削功率计主偏角 κr = 45°", "turning power with cutting edge angle 45°"), got, hand, tol=1e-9, unit="kW",
           formula="Fc = kc1.1·(ap/sin κr)·(f·sin κr)^(1−mc); P = Fc·vc/60000")
    assert got == pytest.approx(hand, rel=1e-12)
    assert got / power.turning_kw(K11, MC, ap, f, vc) == pytest.approx(s ** -MC, rel=1e-12)     # C45E 大约 5%


def test_milling_mean_chip_thickness_exact_and_continuous():
    """h_m = 2·f_z·a_e / (D·φ)，φ = arccos(1 − 2a_e/D)：与 h = f_z·sin θ 在切入角上的数值平均一致；a_e 到 D 时连续到 2f_z/π"""
    fz, d = 0.1, 10.0
    worst = 0.0
    for u in np.linspace(0.01, 1.0, 34):
        phi = math.acos(1 - 2 * u)
        th = np.linspace(0.0, phi, 20001)
        num = float(np.trapezoid(fz * np.sin(th), th) / phi)
        worst = max(worst, abs(power.mean_chip_mm(fz, u * d, d) / num - 1))
    record(("铣削平均切屑厚度（精确式与数值平均）", "milling mean chip thickness (exact vs numerical mean)"), worst, 0.0, tol=1e-6,
           unit="", formula="hm = 2·fz·ae/(D·arccos(1 − 2ae/D)) vs mean of fz·sin θ over the engagement")
    assert worst < 1e-6
    assert power.mean_chip_mm(fz, d, d) == pytest.approx(2 * fz / math.pi, rel=1e-12)
    a = power.milling_kw(K11, MC, fz, 5, d - 1e-6, d, 500)
    b = power.milling_kw(K11, MC, fz, 5, d, d, 500)
    assert a == pytest.approx(b, rel=1e-4)                       # 原来在 a_e = D 处跳 5% 左右


def test_drilling_power_uses_tip_angle():
    """顶角 118°（κ = 59°）：h = f/2 · sin κ，k_c = k_c1.1 · h^(−m_c)，P = f · D · k_c · v_c / 240 000（书 (4.3.5)）"""
    f, d, vc, tip = 0.12, 10.0, 20.0, 118.0
    h = f / 2 * math.sin(math.radians(tip / 2))
    hand = f * d * K11 * h ** -MC * vc / 240000.0
    got = power.drilling_kw(K11, MC, f, d, vc, tip)
    record(("钻孔功率计顶角 118°", "drilling power with 118° point angle"), got, hand, tol=1e-9, unit="kW",
           formula="h = f/2·sin(σ/2); kc = kc1.1·h^−mc; P = f·D·kc·vc/240000")
    assert got == pytest.approx(hand, rel=1e-12)
    assert power.drilling_kw(K11, MC, f, d, vc) == pytest.approx(0.3292, rel=1e-3)               # 不给顶角同以前


def test_torque_limited_rough_turning_is_error_on_st20():
    """书例 4 A：Haas ST-20 车 Ø200 C45E，a_p 4、f 0.4、v_c 200：F_c = 2220·4·0.4^0.86 ≈ 4038 N，
    M = F_c·d/2000 ≈ 404 N·m，是最大扭矩 203 N·m 的 2 倍；功率 13.5 kW 没超 14.9 kW——以前判“通过”"""
    m = _st20()
    assert m["torque_nm"] == 203.0 and "eff" not in m
    x = {"vc": 200.0, "f": 0.4, "ap": 4.0, "d": 200.0}
    checks, det = power.check("C45E", m, [("粗车", "turn", x)])
    hand = K11 * 4.0 * 0.4 ** (1 - MC) * 200.0 / 2000.0
    got = det["items"][0]["torque_nm"]
    record(("车削主轴扭矩 M = F_c·d/2000", "turning spindle torque M = Fc·d/2000"), got, hand, tol=0.01, unit="N·m",
           formula="Fc = kc1.1·ap·f^(1−mc); M = Fc·d/2000")
    assert got == pytest.approx(hand, abs=0.01)
    err = [c for c in checks if c["level"] == "error"]
    assert len(err) == 1 and "扭矩受限" in err[0]["text"] and "203" in err[0]["text"]
    assert not any(c["level"] == "error" and "kW" in c["text"] for c in checks)
    # 书例 4 B：Ø60 的扭矩 121 N·m 在 203 N·m 以内——没写效率，不判通过也不判错，给要的最低效率
    checks, _ = power.check("C45E", m, [("粗车", "turn", {**x, "d": 60.0})])
    assert not [c for c in checks if c["level"] == "error"]
    assert any(c["level"] == "unknown" and "效率不低于" in c["text"] for c in checks)


def test_over_rated_power_is_error_without_efficiency():
    """η ≤ 1：切削功率已超过额定，不论效率多少都超（书 F.4.3 第 2 条：ST-20、a_p 6、f 0.5、v_c 200 → 24.5 kW > 14.9 kW）"""
    m = _st20()
    checks, _ = power.check("C45E", m, [("粗车", "turn", {"vc": 200.0, "f": 0.5, "ap": 6.0})])
    err = [c for c in checks if c["level"] == "error"]
    assert err and "与传动效率无关" in err[0]["text"]
    checks, _ = power.check("C45E", m, [("精车", "turn", {"vc": 200.0, "f": 0.1, "ap": 0.5})])
    unk = [c["text"] for c in checks if c["level"] == "unknown"]
    assert not [c for c in checks if c["level"] == "error"] and any("效率不低于" in t for t in unk)


LT = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]], "chamfer_mm": 1,
      "grooves": [{"z": -27, "width": 3, "d": 20}], "threads": [{"z_start": 0, "z_end": -26, "d": 24, "pitch": 1.5}],
      "bore": {"segments": [[16, 20], [12, 15]], "drill_d": 10}, "kienzle": "C45E"}


def test_turning_power_covers_drill_bore_groove_and_lists_thread_unknown():
    """书 F.1.3 第 7 条：车削一支也算钻孔、镗孔、切槽；车螺纹没算，列为待确认（不再只算粗车、精车）"""
    r = cam.run(LT)
    names, unk = set(), []
    for p in r["data"]["programs"]:
        names |= {it["name"] for it in p["power"]["items"]}
        unk += [c["text"] for c in p["checks"] if c["level"] == "unknown"]
    assert {"粗车", "精车", "钻孔", "镗孔", "切槽 1"} <= names
    assert any(t.startswith("车螺纹 1：切削功率与扭矩没算") for t in unk)
    assert any("没写主轴最大扭矩" in t for t in unk)                 # 示例车床没写扭矩：扭矩待确认，不判通过


def test_program_mode_checks_power_with_simulated_engagement():
    """书 F.11.3 第 2 条：程序模式按仿真量出的每段 a_p、a_e 算功率（f_z = 进给 / (转速 · 齿数)），取最大那段；
    刀具没写齿数报待确认。与同一段的 a_p、a_e 手算核对，并与满槽精确值比（≤ 5 %，a_e 按接触角量，包 G）"""
    prog = {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "d": 10.0, "kind": "endmill", "name": "EM10", "flutes": 4},
                                                "spindle": {"rpm": 3183},
                                                "moves": [{"t": "rapid", "x": -6, "y": 20, "z": 5}, {"t": "feed", "x": -6, "y": 20, "z": -5, "f": 200},
                                                          {"t": "feed", "x": 66, "y": 20, "z": -5, "f": 509}], "title": "slot"}]}
    seen = {}
    orig = cam.program_power_items

    def spy(parsed, tools, info):
        seen["mv"] = max((mv for mv in parsed["moves"] if mv.get("ae")), key=lambda mv: mv["ap"] * mv["ae_peak"] * mv["f"])
        return orig(parsed, tools, info)

    cam.program_power_items = spy
    try:
        r = cam.run({"mode": "program", "machine": "EX-VMC", "kienzle": "C45E", "program": prog,
                     "stock": {"box": [0, 0, 60, 40], "height": 20}, "post": "fanuc"})
    finally:
        cam.program_power_items = orig
    p = r["data"]["programs"][0]
    mv = seen["mv"]
    fz = 509.0 / (3183.0 * 4)
    hm = 2 * fz * mv["ae_peak"] / (10.0 * math.acos(1 - 2 * mv["ae_peak"] / 10.0))
    hand = mv["ap"] * mv["ae_peak"] * 509.0 * K11 * hm ** -MC / 60e6
    got = p["power"]["items"][0]["cut_kw"]
    record(("程序模式切削功率（仿真量出的 a_p、a_e）", "program-mode cutting power (simulated ap, ae)"), got, hand, tol=1e-3, unit="kW",
           formula="fz = vf/(n·z); hm = 2·fz·ae/(D·φ); P = ap·ae·vf·kc1.1·hm^−mc/6e7")
    assert got == pytest.approx(hand, abs=1e-3)
    exact = 5.0 * 10.0 * 509.0 * K11 * (2 * fz / math.pi) ** -MC / 60e6     # 满槽：a_e = D（包 G 改按接触角量之后，书 11 章②验收 ≤ 5 %）
    assert got == pytest.approx(exact, rel=0.05)
    assert p["power"]["status"] == "unknown"                       # 示例加工中心没写扭矩
    prog["ops"][0]["tool"].pop("flutes")
    r = cam.run({"mode": "program", "machine": "EX-VMC", "kienzle": "C45E", "program": prog,
                 "stock": {"box": [0, 0, 60, 40], "height": 20}, "post": "fanuc"})
    assert any(c["text"] == "T1：刀具没写齿数，切削功率与扭矩没算" for c in r["data"]["programs"][0]["checks"])


def test_fit_power_lowers_feed_not_vc_when_torque_limited(monkeypatch):
    """扭矩受限时降 v_c 没用（书推论 4.5.2）：起草按毛坯直径上的扭矩先降 f（再降 a_p），v_c 不动；降完不超最大扭矩的 80%"""
    m = _st20()
    monkeypatch.setattr(machines, "get", lambda _id: m)
    tool = next(t for t in CP.TL.load()["tools"] if t["id"] == "TR-CNMG")
    part = {"mode": "turn", "machine": "HAAS-ST-20", "kienzle": "C45E", "segments": [[196, 100]]}
    p0 = {"vc": 200.0, "f": 0.4, "ap": 4.0}
    q, notes = CP._fit_power(part, tool, "P", p0)
    assert q["vc"] == 200.0 and q["f"] < 0.4
    kr = tool["insert"]["cutting_edge_angle_deg"]
    assert power.turning_force_n(K11, MC, q["ap"], q["f"], kr) * 200.0 / 2000.0 <= 0.8 * 203.0 * 1.001
    assert any("扭矩受限" in n for n in notes) and any("没写传动效率" in n for n in notes)

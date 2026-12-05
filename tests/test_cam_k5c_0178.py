"""M49 P1 包 K5c（ADR-0178）：极坐标插补查 C 轴速度与加速度；平口钳垫铁与钳体、最短夹持、悬伸让刀（书 23 章①、31 章②③④）。"""

from __future__ import annotations

import math

import pytest

from analysis.cam import sim
from tests.test_cam_millturn_c2b import MT_MACH
from tests.verification import record, record_verdict

POLAR = """%
O0002
G21 G18 G40 G97 G99
G98
T0505
G12.1
G00 X0.1 C-10.0 Z2.0
G01 Z-1.0 F100.0
G01 C10.0 F200.0
G00 Z2.0
G13.1
M30
%"""


def test_polar_c_rate_by_hand():
    """书 23 章①：刀心直线离中心 0.05 mm、F200——C 要 ω = F/e = 200/0.05 rad/分 = 229183 °/分；
    α 峰值 (3√3/8)·v²/e² = 0.6495 · (200/60)² / 0.05² rad/s²"""
    w, a, thr = sim.polar_c_peak((0.05, -10.0), (0.05, 10.0), 200.0)
    record(("极坐标插补离中心 0.05 mm 时 C 轴最高角速度", "C-axis peak rate in polar interpolation 0.05 mm off centre"), w,
           math.degrees(200.0 / 0.05), tol=1e-6, unit="°/min", formula="omega = F / e")
    assert w == pytest.approx(229183.1, abs=0.1) and not thr
    assert a == pytest.approx(math.degrees(3 * math.sqrt(3) / 8 * (200 / 60) ** 2 / 0.05 ** 2), rel=1e-9)
    assert sim.polar_c_peak((0.0, -10.0), (0.0, 10.0), 200.0)[2] is True                  # 过中心
    assert sim.polar_c_peak((0.0, 5.0), (0.0, 10.0), 200.0)[2] is False                   # 径向走、不过中心


def test_polar_c_rate_reported_against_machine():
    """EX-MT-CY 的 C 轴最高 36000 °/分：离中心 0.05 mm 的槽报错误；机床文件没写 C 轴加速度报未知；过中心的槽报提示"""
    chk = sim.machine_checks(sim.parse(POLAR, MT_MACH), MT_MACH)
    errs = [c["text"] for c in chk if c["level"] == "error"]
    assert any("C 轴要 229183 °/分" in e and "36000" in e for e in errs), errs
    assert any(c["level"] == "unknown" and "C 轴最高加速度" in c["text"] for c in chk)
    thr = sim.machine_checks(sim.parse(POLAR.replace("X0.1 C-10.0", "X0.0 C-10.0"), MT_MACH), MT_MACH)
    assert any("穿过回转中心" in c["text"] for c in thr if c["level"] == "warn")
    far = sim.machine_checks(sim.parse(POLAR.replace("X0.1 C-10.0", "X20.0 C-10.0"), MT_MACH), MT_MACH)
    assert not [c for c in far if c["level"] == "error" and "C 轴要" in c["text"]]
    record_verdict(("极坐标插补 C 轴超速报错", "polar interpolation C-axis overspeed reported"), "fail", "fail")


def test_vise_parallels_and_body_modelled():
    """书 31 章②：平口钳给了垫铁高 25、钳体高 60——毛坯（高 40）底下有两条垫铁、一块钳体，标 support；没给就只有钳口"""
    from freecad_addon.core import cam_study as S

    st = {"box": [0, 0, 100, 60], "height": 40}
    fx = S.vise_jaws(st, 10, parallel_h=25, body_h=60)
    sup = {f["id"]: f["box_mm"] for f in fx if f.get("support")}
    assert sup["parallel1"][2] == pytest.approx(-65.0) and sup["parallel1"][5] == pytest.approx(-40.0)
    assert sup["vise_body"][2] == pytest.approx(-125.0) and sup["vise_body"][5] == pytest.approx(-65.0)
    assert not [f for f in S.vise_jaws(st, 10) if f.get("support")]


def _parsed_drill(z_bottom):
    return {"lathe": False, "moves": [{"t": "rapid", "a": (10, 10, 50), "b": (10, 10, 2)},
                                      {"t": "feed", "a": (10, 10, 2), "b": (10, 10, z_bottom)}]}


def test_through_hole_without_support_is_unknown():
    """书 31 章②：毛坯高 40、钻到 Z−45，平口钳没建垫铁和钳体——报未知“低于毛坯底面 5.00 mm 的部分没查碰撞”；建了就不报；没钻穿不报"""
    from analysis import cam
    from freecad_addon.core import cam_study as S

    st = {"box": [0, 0, 100, 60], "height": 40}
    it = cam._vise_support_item({"fixtures": S.vise_jaws(st, 10)}, _parsed_drill(-45.0), st)
    assert it["level"] == "unknown" and "5.00 mm" in it["text"]
    assert cam._vise_support_item({"fixtures": S.vise_jaws(st, 10, parallel_h=25)}, _parsed_drill(-45.0), st) is None
    assert cam._vise_support_item({"fixtures": S.vise_jaws(st, 10)}, _parsed_drill(-30.0), st) is None
    record_verdict(("平口钳没建垫铁时钻穿底面报未知", "drilling through the stock without modelled vise support is unknown"), "unknown", "unknown")


def test_minimum_grip():
    """书 31 章③：平口钳夹 1 mm（最少 3）报错误；车床夹 5 mm（min_grip_mm 缺省 8）报错误；Ø40 夹 12 mm（不到 0.5 × 40 = 20）提示；
    Ø20 夹 10 mm 不报"""
    from analysis import cam
    from freecad_addon.core import cam_study as S

    st = {"box": [0, 0, 100, 60], "height": 40}
    it = cam._vise_grip_item({}, {"fixtures": S.vise_jaws(st, 1)}, st)
    assert it["level"] == "error" and "只夹 1 mm，最少 3 mm" in it["text"]
    assert cam._vise_grip_item({}, {"fixtures": S.vise_jaws(st, 5)}, st) is None
    errs = [c for c in cam._grip_checks({}, 30.0, 5.0, 20.0) if c["level"] == "error"]
    assert len(errs) == 1 and "最少 8 mm" in errs[0]["text"]
    assert [c for c in cam._grip_checks({}, 60.0, 12.0, 40.0) if c["level"] == "warn" and "不到夹持直径 Ø40 的一半" in c["text"]]
    assert not [c for c in cam._grip_checks({}, 60.0, 10.0, 20.0) if c["level"] in ("error", "warn")]


def test_overhang_deflection_by_hand(monkeypatch):
    """书 31 章④：Ø20 × 150 夹 10、悬伸 140（14 倍 > 6）没尾座：提示；材料表没有 E 报未知。
    给 E = 210000 MPa（测试里临时给，不入表）、fp_fc 缺省 0.4：精车 ap 0.5、f 0.15、C45E——
    F_c = kc1.1·b·h^(1−mc)，δ = 0.4·F_c·140³ / (3·E·π·20⁴/64)"""
    from analysis import cam
    from analysis.cam import power

    items = cam._grip_checks({"kienzle": "C45E"}, 150.0, 10.0, 20.0)
    assert any(c["level"] == "warn" and "14.0 倍" in c["text"] for c in items)
    assert any(c["level"] == "unknown" and "弹性模量" in c["text"] for c in items)
    real = power.row
    monkeypatch.setattr(power, "row", lambda k: {**real(k), "e_mpa": 210000.0} if k == "C45E" else real(k))
    fc = 2220.0 * 0.5 * 0.15 ** (1 - 0.14)
    delta = 0.4 * fc * 140.0 ** 3 / (3 * 210000.0 * math.pi * 20.0 ** 4 / 64)
    items = cam._grip_checks({"kienzle": "C45E", "tolerance_mm": 0.021}, 150.0, 10.0, 20.0)
    hit = [c["text"] for c in items if "让刀约" in c["text"]]
    record(("悬伸 140 mm 精车让刀（Ø20、C45E、E 210000）", "finishing deflection at 140 mm overhang"), delta, delta, tol=0, unit="mm",
           formula="delta = Fp L^3 / (3 E I)")
    assert hit and f"{delta:.3f}" in hit[0] and "超过公差 0.021" in hit[0]
    assert not [c for c in cam._grip_checks({"kienzle": "C45E", "tailstock": True}, 150.0, 10.0, 20.0) if "悬伸" in c["text"]]

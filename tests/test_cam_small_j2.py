"""M49 P1 包 J 第二批：小错（书 1 章⑤、3 章⑨、5 章④⑦、7 章⑤、9 章⑤⑥、22 章⑤、23 章②④⑥、25 章⑤）。"""

from __future__ import annotations

import math

import pytest

from analysis import cam
from analysis.cam import dexel as DX
from analysis.cam import holders as H
from analysis.cam import machine_sim as MS
from analysis.cam import machines, paths, rs274, sim
from tests.test_cam_millturn_c2b import MT_MACH
from tests.verification import record, record_verdict

LATHE = machines.get("EX-LATHE")


def _lathe(body: str) -> dict:
    return sim.parse("%\nO1\nG21 G18 G40 G97 G99\n" + body + "\nM30\n%", LATHE)


def test_bore_layers_stop_at_each_step_and_leave_axial_allowance():
    """书 1 章⑤：Ø16 × 20 + Ø12 × 15，预孔 Ø10、ap 1、余量 0.3。粗镗每层不跨过各段留余量后的直径（Ø11.4 那一层要有），
    台阶端面也留 0.3；精镗处处切 0.3"""
    inner = [(0.0, 16.0), (-20.0, 16.0), (-20.0, 12.0), (-35.0, 12.0)]
    mv = paths.turn_bore(inner, 10.0, 1.0, 0.1, 0.3)
    rough = [(m["x"], m["z"]) for m in mv[:mv.index({"t": "comment", "text": "精镗内轮廓"})] if m.get("t") == "feed" and m["z"] < -1 and
             abs(m["x"] - round(m["x"], 1)) < 1e-9 and m["x"] in (11.4, 13.4, 15.4)]
    assert (11.4, -34.7) in rough and (13.4, -19.7) in rough and (15.4, -19.7) in rough, rough
    record(("镗孔 Ø12 段精镗径向余量", "finish-bore radial stock on the Ø12 step"), (12.0 - max(x for x, z in rough if z < -20)) / 2, 0.3,
           tol=1e-9, rel=False, unit="mm", formula="(12 − 11.4) / 2")


def test_lathe_drill_pecks_when_deeper_than_three_diameters():
    """书 9 章⑤：Ø10 钻 35 深（3.5 倍径）——车床缺省也按 1 倍径啄钻（与铣床同）；写 peck 0 照旧一刀钻到底"""
    base = {"mode": "turn", "machine": "EX-LATHE", "segments": [[40, 60]], "bore": {"segments": [[16, 20], [12, 15]], "drill_d": 10}}
    g = cam.run(base)["data"]["programs"][0]["gcode"]
    seg = g[g.index("(钻孔"):g.index("(粗镗")]
    feeds = [ln for ln in seg.splitlines() if ln.startswith("G01")]
    assert len(feeds) >= 4, seg
    one = cam.run({**base, "bore": {**base["bore"], "drill_cut": {"peck": 0}}})["data"]["programs"][0]["gcode"]
    seg1 = one[one.index("(钻孔"):one.index("(粗镗")]
    assert len([ln for ln in seg1.splitlines() if ln.startswith("G01")]) == 1, seg1
    record_verdict(("车床深孔（>3 倍径）缺省啄钻", "lathe deep hole (>3D) pecks by default"), "pass" if len(feeds) >= 4 else "fail", "pass")


BACK = """T0505
G96 S100 M03
G00 X18.0 Z2.0
Z-37.5
G01 X29.0 F0.1
Z-21.0
X18.0
G00 Z2.0
T0606
G96 S100 M03
G00 X18.0 Z2.0
Z-38.0
G01 X30.0 F0.1
Z-20.0
X20.0
G00 X18.0
Z2.0"""


def test_back_boring_nose_follows_tip_orientation():
    """书 9 章⑥：Ø20 孔口后面 Ø30 内台阶，rε 0.8 反镗刀（方位 1）沿 Ø30、台阶面车到 Ø20——圆心在假想刀尖 −Z 一侧，
    不碰孔口；按方位 2（缺省）算圆心在 +Z 一侧，会报孔口镗大（这正是给 tip 的理由）"""
    st = {"d": 50.0, "bore_d": 20.0, "z_right": 0.0, "z_left": -50.0}
    tgt = {"inner": [(0.0, 20.0), (-20.0, 20.0), (-20.0, 30.0), (-38.0, 30.0)], "nose_inner": 0.8}
    p = _lathe(BACK)
    ok = sim.simulate_turn(p, st, {5: {"kind": "bore"}, 6: {"kind": "bore", "nose_r": 0.8, "tip": 1}}, target=tgt, h=0.01)
    bad = sim.simulate_turn(p, st, {5: {"kind": "bore"}, 6: {"kind": "bore", "nose_r": 0.8}}, target=tgt, h=0.01)
    assert not [i for i in ok["issues"] if "镗大" in i["text"]], ok["issues"]
    assert [i for i in bad["issues"] if "镗大" in i["text"]], bad["issues"]
    record_verdict(("反镗（刀尖方位 1）不误报镗大", "back boring (tip 1) not flagged oversize"),
                   "pass" if not [i for i in ok["issues"] if "镗大" in i["text"]] else "fail", "pass")


def test_holder_and_insert_clearance_and_size_must_match():
    """书 5 章④：SVJBR（法后角 B 5°）配 VNMG（N 0°）装不上，不给角度；尺寸位 16 配 11 也不给"""
    assert H.turn_angles("SVJBR 2525 M 16", "VNMG160404") is None
    assert H.turn_angles("SVJBR 2525 M 16", "VBMT160404") == (93.0, 52.0)
    assert H.turn_angles("MVJNR 2525 M 16", "VNMG160404") == (93.0, 52.0)
    assert H.turn_angles("MVJNR 2525 M 16", "VNMG110304") is None


def test_iso6261_bar_keeps_catalogue_length():
    """书 5 章⑦：ISO 6261 镗杆配进刀具时带上样本全长 l1_mm（原来丢了，按长度字母算）"""
    h = {"id": "X", "use": "internal", "iso6261": "E16R-SCLCR06", "f_mm": 11.0, "bar_d_mm": 16.0, "min_bore_mm": 20.0, "l1_mm": 130.0}
    d = H.as_tool_holder(h)
    assert d["l1_mm"] == 130.0
    boxes, _ = H.boxes(d)
    assert boxes[0][5] == pytest.approx(130.0)


@pytest.mark.parametrize("zs", [-12.43, -12.44, -12.45, -12.47, -12.5])
def test_step_face_on_cell_centre_is_not_overcut(zs):
    """书 7 章⑤：Ø30 / Ø40 台阶落在仿真格心上（毛坯左端 Z−41、格宽 0.02）时原来报过切 5 mm；台阶位置按 0.01 扫，结论不随位置变"""
    tgt = [(0.0, 30.0), (zs, 30.0), (zs, 40.0), (-41.0, 40.0)]
    p = _lathe(f"T0101\nG97 S500 M03\nG00 X42.0 Z2.0\nX30.0\nG01 Z{zs} F0.1\nX42.0\nG00 Z2.0")
    r = sim.simulate_turn(p, {"d": 40.0, "z_right": 0.0, "z_left": -41.0}, {1: {"kind": "turn"}}, target=tgt, h=0.02)
    assert not r["issues"], r["issues"]
    p2 = _lathe(f"T0101\nG97 S500 M03\nG00 X42.0 Z2.0\nX29.0\nG01 Z{zs} F0.1\nX42.0\nG00 Z2.0")
    r2 = sim.simulate_turn(p2, {"d": 40.0, "z_right": 0.0, "z_left": -41.0}, {1: {"kind": "turn"}}, target=tgt, h=0.02)
    assert any(i["text"].startswith("过切") for i in r2["issues"]) and r2["dev_min"] == pytest.approx(-0.5, abs=1e-6)


def test_ball_effective_diameter_by_hand():
    """书 22 章⑤（第 5 章命题 5.5.2）：Ø6 球头、ap 0.2：不倾斜 D_eff = 2√(ap(D − ap)) = 2.154；前倾 10° 时 D·sin(10° + arccos(1 − 2ap/D))"""
    assert paths.ball_eff_d(6.0, 0.2, 0.0) == pytest.approx(2 * math.sqrt(0.2 * 5.8), rel=1e-12)
    want = 6.0 * math.sin(math.radians(10.0) + math.acos(1 - 0.4 / 6.0))
    record(("球头前倾 10° 有效直径", "ball-nose effective diameter at 10° lead"), paths.ball_eff_d(6.0, 0.2, 10.0), want, tol=1e-12,
           unit="mm", formula="D·sin(β + arccos(1 − 2ap/D))")
    assert paths.ball_eff_d(6.0, 0.2, 10.0) == pytest.approx(want, rel=1e-12)
    assert paths.ball_eff_d(6.0, 3.0, 10.0) == 6.0


CYL = """T0505
G98
G97 S1000 M03
G00 X42.0 Z-10.0
G07.1 C20.0
G01 X36.0 F100.0
G01 C90.0 F100.0
G00 X42.0
G07.1 C0
"""


def test_cylinder_interpolation_time_by_reference_radius():
    """书 23 章②：G7.1 C20（参考半径 20）、槽底在 r = 18 处走 90°——F 是参考半径展开面上的速度：
    t = 20·π/2 / 100 分，原来按刀尖半径 18 算少 10%"""
    p = sim.parse("%\nO1\nG21 G18 G40 G97 G99\n" + CYL + "M30\n%", MT_MACH)
    mv = next(m for m in p["moves"] if m.get("cyl") and abs(m["cyl"][1] - 90.0) < 1e-9)
    t = sim.move_time(mv, MT_MACH, True)
    want = 60.0 * 20.0 * math.pi / 2 / 100.0
    record(("圆柱插补走 90° 的时间", "cylindrical interpolation 90° time"), t, want, tol=1e-9, unit="s", formula="t = r_ref·Δθ / F")
    assert t == pytest.approx(want, rel=1e-9)


def test_index_milling_y_overtravel_reported():
    """书 23 章④：车铣中心 C 分度后 Y 轴铣（G19），程序 Y 超出机床 Y 行程——原来只比 X、Z"""
    y_hi = float(MT_MACH["y"][1])
    prog = (f"T0505\nG98\nG97 S1000 M03\nG00 X60.0 Y0 Z-10.0 C0\nG19\nG01 X40.0 F100.0\nG01 Y{y_hi + 5:.1f} F100.0\nG00 X60.0\nG18\n")
    p = sim.parse("%\nO1\nG21 G18 G40 G97 G99\n" + prog + "M30\n%", MT_MACH)
    if not any(m.get("y_prog") for m in p["moves"]):
        pytest.skip("这台示例车铣中心的读程序没认分度铣")
    out = sim.machine_checks(p, MT_MACH)
    assert any(i["text"].startswith("Y 超程") for i in out), out


def test_polar_c_is_continuous_across_180():
    """书 23 章⑥：极坐标插补点从 (−10, 0.1) 走到 (−10, −0.1)，C 从 −179.4° 到 +179.4°——连续化后取 −180.6°，只差 1.15°"""
    c0 = MS.polar_c(-10.0, 0.1)
    c1 = MS.polar_c(-10.0, -0.1, c0)
    assert abs(c1 - c0) == pytest.approx(2 * math.degrees(math.atan2(0.1, 10.0)), rel=1e-9)
    assert MS.polar_c(-10.0, -0.1) - c0 == pytest.approx(360.0 - abs(c1 - c0), abs=1e-9)


def test_dexel_grid_on_stock_faces_and_z_volume():
    """书 25 章⑤：毛坯各面落在格边界上；三轴竖直刀具只用 Z 组量体积。Ø10 平底槽深 2.5、长 20（h 0.2）：
    体积 = 20·10·2.5 + π·5²·2.5（两头半圆）"""
    dx = DX.Dexel.box([0.0, 0.0, -20.0], [40.0, 30.0, 0.0], 0.2, pad=10.0)
    for i, (a, b) in enumerate(((0.0, 40.0), (0.0, 30.0), (-20.0, 0.0))):
        for face in (a, b):
            k = (face - dx.lo[i]) / dx.h
            assert abs(k - round(k)) < 1e-6, (i, face, k)
    dx.vol_k = 2
    v0 = dx.volume()
    tl = DX.Tool.from_spec({"kind": "endmill", "d": 10.0})
    r = dx.cut(tl, (10.0, 15.0, -2.5), (30.0, 15.0, -2.5))
    want = 20 * 10 * 2.5 + math.pi * 25 * 2.5
    record(("平底槽去除体积（Z 组）", "slot removed volume (Z family)"), r["volume"], want, tol=0.01, unit="mm³",
           formula="L·D·a + π·R²·a")
    assert r["volume"] == pytest.approx(want, rel=0.01) and v0 - dx.volume() == pytest.approx(r["volume"], rel=1e-9)


def test_to_ngc_keeps_lead_on_modal_g32():
    """书 3 章⑨：G32 是模态的，后面只写坐标的段也要补 K（LinuxCNC 的 G33 每段要 K）"""
    n = rs274.to_ngc("G99\nG00 X20 Z5\nG32 Z-10 F1.5\nX22\nG00 Z5\nX19\nG32 Z-10\nG0 X30\n", True)
    lines = n.splitlines()
    assert "G33 Z-10 K1.5" in lines and "X22 K1.5" in lines and lines.count("G33 Z-10 K1.5") == 2 and "G0 X30" in lines


@pytest.mark.skipif(rs274.find() is None, reason="没有 rs274")
def test_rs274_inch_program_read_back_in_mm():
    """书 3 章⑨：G20 程序 rs274 按英寸输出，换回毫米"""
    out = rs274.run("G20\nG0 X1 Y0 Z0.1\nG1 X2 F10\nG2 X3 Y1 I0 J1\nM2\n")
    assert out[1]["b"] == pytest.approx((50.8, 0.0, 2.54)) and out[2]["c"] == pytest.approx((50.8, 25.4))

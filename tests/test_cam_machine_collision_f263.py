"""整机碰撞的修正（cam-ai-textbook 附录 F.26.3 第 1–6 条）：换组快移、按机床各轴走法取姿态、保守推进、缺部件报未知、
工件一侧 ↔ 床身部件、刀柄对剩料的间隙。场景（立柱、床身护板、几段快移）照书里的本书设定，机床、刀具是示例（虚构）。"""

from __future__ import annotations

import copy

import numpy as np
import pytest

from analysis import cam
from analysis.cam import collide as CL
from analysis.cam import kinematics as K
from analysis.cam import machine_sim as MS
from analysis.cam import machines, sim
from analysis.cam import tools as TL

OFF = np.array([0.0, 0.0, 100.0])                 # 例 03 的工件零点
POST = [132.0, -12.0, -100.0, 152.0, 12.0, 100.0]  # 本书设定的立柱（程序坐标）
BED = {"id": "bed", "name": "床身护板", "attached_to": "base", "box_mm": [-400, -300, -420, 400, 300, -250]}


def _g(lines: list[str]) -> str:
    head = ["%", "O2601", "G21 G17 G40 G49 G80 G90 G94", "T1 M06", "G54", "S6000 M03", "G00 A-15.0 C90.0", "G43.4 H01"]
    return "\n".join(head + lines + ["G49", "M30", "%"]) + "\n"


def _msim(gcode: str, fixtures=(), model=None, **cfg_extra):
    mach = machines.get("EX-5AX-AC")
    if model is not None:
        mach = {**mach, "model": model}
    parsed = sim.parse(gcode, mach)
    cfg = {"work_offset_mm": list(OFF), "tools": {"1": {"tool": "EM10", "length_mm": 120.0}},
           "fixtures": [{"id": f"f{i}", "name": f"夹具{i}", "box_mm": list(f)} for i, f in enumerate(fixtures)], **cfg_extra}
    return MS.run(mach["model"], parsed, cfg, {"box": [-90, -90, 90, 90], "height": 30}, gcode), parsed


def _errors(res):
    return [c["text"] for c in res["checks"] if c["level"] == "error"]


# ---------------- 第 1 条：换组快移 ----------------

@pytest.mark.parametrize("flip", ["G00 A15.0 C270.0", "G00 Z40.0 A15.0 C270.0"])
def test_flip_rapid_is_checked(flip):
    """刀尖不动（或只抬刀）、A −15 → 15、C 90 → 270：前后刀轴一样，中途刀柄竖起来扫进立柱（书里压进 9.75 mm）。
    原来：变体 A 这一段整段丢掉，变体 B 刀轴两头一样、取样不转，都是 unknown、没有错误"""
    res, parsed = _msim(_g(["G00 X110 Y0 Z10 A-15.0 C90.0 M08", flip, "G00 Z80.0"]), [POST])
    mv = [m for m in parsed["moves"] if m["line"] == 10]
    assert len(mv) == 1 and mv[0]["rot_a"] != mv[0]["rot_b"]
    assert res["status"] == "error"
    assert any(e.startswith("刀柄碰到夹具“夹具0”") and "第 10 行" in e for e in _errors(res))


def test_flip_far_from_post_passes_collision():
    """同样的换组、立柱挪开 300 mm：不误报"""
    far = [POST[0] + 300, *POST[1:3], POST[3] + 300, *POST[4:]]
    res, _ = _msim(_g(["G00 X110 Y0 Z10 A-15.0 C90.0 M08", "G00 A15.0 C270.0", "G00 Z80.0"]), [far])
    assert not _errors(res)


# ---------------- 第 2 条：取样姿态按回转轴角度插补 ----------------

def test_rtcp_poses_follow_axis_interpolation_random_pins():
    """本书设定的五轴快移 MV（刀尖 (110,0,10) → (40,95,10)，A −15 → −40、C 90 → 160）：沿真轨迹（角度线性插补 + 正解）
    在刀杆、刀柄侧面放 2 mm 小方块、压进 0.3 mm，要全部报出来。原来（刀轴 slerp + 逆解、2° 一个取样）20 个漏 11 个"""
    ac = machines.model("EX-5AX-AC")
    gc = _g(["G00 X110 Y0 Z10 A-15.0 C90.0", "G00 X40 Y95 Z10 A-40.0 C160.0"])
    p0, p1 = np.array([110.0, 0, 10]), np.array([40.0, 95, 10])
    r0, r1 = {"A": -15.0, "C": 90.0}, {"A": -40.0, "C": 160.0}
    parts, _ = MS.tool_parts(TL.get(TL.load(), "EM10"))
    d0 = np.asarray(ac["tool"]["direction"], float)
    tip0 = np.asarray(ac["tool"]["gauge_point_mm"], float) - 120.0 * d0

    def rel(s):
        q = K._linear_solve(ac, {k: r0[k] + (r1[k] - r0[k]) * s for k in r0}, p0 + (p1 - p0) * s + OFF, 120.0, {})
        return K.relative(ac, q)

    # 取样姿态与“角度插补 + 正解”一致：刀尖在程序坐标里走直线、刀轴就是正解的刀轴
    for s in (0.0, 0.37, 1.0):
        q = MS._solve_rot(ac, {k: r0[k] + (r1[k] - r0[k]) * s for k in r0}, p0 + (p1 - p0) * s + OFF, 120.0)
        tip, _ = K.forward(ac, q, 120.0)
        assert np.allclose(tip - OFF, p0 + (p1 - p0) * s, atol=1e-6)
    parsed = sim.parse(gc, machines.get("EX-5AX-AC"))
    rng = np.random.default_rng(26)
    missed = 0
    for _ in range(20):
        s = rng.uniform(0.1, 0.9)
        pt = parts[1 + rng.integers(len(parts) - 1)]
        z = rng.uniform(pt["z0"], pt["z1"])
        Ta, Tb = rel(s), rel(s + 1e-5)
        x0 = tip0 + z * d0
        zc = Ta[:3, :3] @ x0 + Ta[:3, 3]
        vel = (Tb[:3, :3] @ x0 + Tb[:3, 3] - zc) / 1e-5
        nn = np.cross(Ta[:3, :3] @ d0, vel)
        nn = nn / np.linalg.norm(nn) * rng.choice([-1, 1])       # 扫掠体边界上（刀具侧面、法向与速度垂直）
        c = zc + nn * (pt["r"] + 1.0 - 0.3) - OFF
        cfg = {"work_offset_mm": list(OFF), "tools": {"1": {"tool": "EM10", "length_mm": 120.0}},
               "fixtures": [{"id": "pin", "name": "销", "box_mm": [*(c - 1.0), *(c + 1.0)]}]}
        r = MS.run(ac, parsed, cfg, None, gc)
        missed += not any("碰到夹具“销”" in e for e in _errors(r))
    assert missed == 0


# ---------------- 第 3 条：距离与保守推进 ----------------

def test_lower_distance_is_a_lower_bound():
    a = CL.Box.from_minmax([0, 0, 0, 10, 10, 10])
    assert CL.lower_distance(a, CL.Box.from_minmax([10.5, 0, 0, 20, 10, 10])) == pytest.approx(0.5, abs=1e-6)
    c = CL.Cylinder(np.array([15.0, 5, 0]), np.array([15.0, 5, 10]), 4.0)
    assert CL.lower_distance(a, c) == pytest.approx(1.0, abs=1e-6)
    assert CL.lower_distance(a, CL.Box.from_minmax([5, 5, 5, 15, 15, 15])) == 0.0
    rng = np.random.default_rng(3)
    for _ in range(500):
        b = CL.Box(rng.uniform(-3, 3, 3), K.rot(rng.normal(size=3), rng.uniform(0, 360)), rng.uniform(0.2, 1, 3))
        cy = CL.Cylinder(rng.uniform(-3, 3, 3), rng.uniform(-3, 3, 3), rng.uniform(0.1, 1))
        d = CL.lower_distance(b, cy)
        assert CL.hit(b, cy, d * 1.02 + 1e-6)                    # 下界不比真距离大
        assert d <= 1e-6 or not CL.hit(b, cy, d * 0.98)           # 也不是随便给个小数


def test_thin_pin_between_samples_is_caught():
    """三轴快移 100 mm、step_mm 取 50：原来只查 x = 0、50、100 三处，x = 25 处的 2 mm 销子漏掉；保守推进不漏"""
    g = "%\nO0001\nG21 G17 G90\nT1 M06\nS3000 M03\nG00 X0 Y20 Z5\nG00 X100\nG00 Z50\nM30\n%\n"
    setup = {"mode": "check", "machine": "EX-VMC", "gcode": g, "stock": {"box": [0, 0, 100, 60]},
             "tools": {"1": {"kind": "endmill", "d": 10}},
             "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}, "step_mm": 50,
                             "fixtures": [{"id": "pin", "name": "销子", "box_mm": [24, 25.2, 0, 26, 27.2, 30]}]}}
    p = cam.run(setup)["data"]["programs"][0]
    assert any("销子" in c["text"] for c in p["checks"] if c["level"] == "error")


def test_too_many_poses_is_unknown_not_pass(monkeypatch):
    """要查的姿态超过上限：报未知，不当通过"""
    monkeypatch.setattr(MS, "MAX_EVALS_PER_MOVE", 3)
    res, _ = _msim(_g(["G00 X110 Y0 Z10 A-15.0 C90.0", "G00 X40 Y95 Z10 A-40.0 C160.0"]), [POST])
    assert any("整机碰撞没查完" in c["text"] for c in res["checks"] if c["level"] == "unknown")
    assert res["status"] != "pass"


# ---------------- 第 4 条：机床文件没写部件 ----------------

def test_machine_without_components_is_unknown():
    """HAAS-VF-2 文件里没有部件：刃部切进工作台 3 mm 也查不出来——原来报“通过”，现在报未知"""
    mill = {"mode": "mill", "machine": "HAAS-VF-2", "stock": {"box": [0, 0, 100, 60], "height": 40},
            "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8, "tool_d": 10}],
            "machine_sim": {"work_offset_mm": [0, 0, 5], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    p = cam.run(mill)["data"]["programs"][0]
    assert p["machine_sim"]["status"] == "unknown"
    assert any("机床文件没写部件" in c["text"] for c in p["checks"] if c["level"] == "unknown")
    # 只有摇篮、转台、床身，没有主轴头（ADR-0152 起示例 EX-5AX-AC 画了主轴头，这里去掉刀具一侧的部件）
    m2 = copy.deepcopy(machines.model("EX-5AX-AC"))
    m2["components"] = [c for c in m2["components"] if c["attached_to"] != "spindle"]
    assert any("刀具一侧的部件" in n for n in MS.component_gaps(m2))
    assert not MS.component_gaps(machines.model("EX-5AX-AC"))
    assert not MS.component_gaps(machines.model("EX-VMC"))


# ---------------- 第 5 条：工件一侧 ↔ 床身部件 ----------------

@pytest.mark.parametrize("a_deg, hit", [(0, False), (-30, True), (-60, True)])
def test_cradle_vs_bed_guard(a_deg, hit):
    """本书设定的床身护板（摇篮下方）：A 转到 −30°、−60° 时摇篮压进护板（书里 1.96、约 60 mm），A 0° 不碰"""
    m2 = copy.deepcopy(machines.model("EX-5AX-AC"))
    m2["components"] = m2["components"] + [BED]
    res, _ = _msim(_g(["G00 X110 Y0 Z10 A-15.0 C90.0", f"G00 X0 Y-110 Z-40 A{a_deg} C0.0", "G00 Z80"]), model=m2)
    errs = [e for e in _errors(res) if "床身护板" in e]
    assert bool(errs) == hit
    if hit:
        assert errs[0].startswith("机床的摇篮碰到床身护板")


def test_base_part_missing_when_work_rotates_is_unknown():
    """机床文件没写床身（不动的）部件、工件一侧的回转轴转了：摇篮碰床身没查，报未知（示例 EX-5AX-AC 去掉床身部件）"""
    m2 = copy.deepcopy(machines.model("EX-5AX-AC"))
    m2["components"] = [c for c in m2["components"] if c["attached_to"] != "base"]
    res, _ = _msim(_g(["G00 X110 Y0 Z10 A-15.0 C90.0", "G00 X40 Y95 Z10 A-40.0 C160.0"]), model=m2)
    assert any("没写床身" in c["text"] for c in res["checks"] if c["level"] == "unknown")


# ---------------- 第 6 条：刀柄对剩料用同一个安全间隙 ----------------

def _pocket(depth, **ms):
    setup = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 100, 60], "height": 40},
             "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": depth, "tool_d": 10}],
             "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}, **ms}}
    return cam.run(setup)["data"]["programs"][0]


def test_holder_vs_stock_uses_clearance():
    """EM10 伸出 35：型腔深 34.6 时刀柄底面离剩料 0.4 mm——原来门槛 0.05 报通过（同样的距离若是夹具则报碰），
    现在按安全间隙 1 mm 报；间隙设 0.3 就不报"""
    errs = [c["text"] for c in _pocket(34.6)["checks"] if c["level"] == "error" and c["text"].startswith("刀柄碰到工件")]
    assert len(errs) == 1 and "最近只有 0.40 mm" in errs[0] and "不到安全间隙 1 mm" in errs[0]
    assert not [c for c in _pocket(34.6, clearance_mm=0.3)["checks"] if c["text"].startswith("刀柄碰到工件")]

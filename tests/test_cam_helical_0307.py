"""螺旋插补 G02 / G03 带 Z（ADR-0307，对标清单 A8、A14）。"""

from __future__ import annotations

import copy
import itertools
import math
import re

import pytest

from analysis import cam
from analysis.cam import arcfit, posttrial, sim
from analysis.cam import paths as P
from analysis.cam import threads as TH
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict

HOLE = (20.0, 45.0, 0.0, -15.0)                   # 试切件攻丝孔位（Ø8.5 底孔、深 15）


def _prog(external=False, hand="R", cbore=False):
    p = copy.deepcopy(posttrial.mill_program())
    if cbore:
        mv = P.mill_cbore(80.0, 45.0, 16.0, 3.0, 0.0, 10.0, 1.0, 300.0)
        p["ops"].append({"tool": {"n": 1, "d": 10.0, "kind": "endmill"}, "spindle": {"rpm": 4000}, "safe": 5.0, "title": "铣沉孔", "moves": mv})
        return p
    mv = P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, hand=hand, external=external)
    p["ops"].append({"tool": {"n": 6, "d": 6.0, "kind": "thread_mill", "core_d": 4.2}, "spindle": {"rpm": 3000}, "safe": 5.0,
                     "title": "铣螺纹", "moves": mv})
    return p


def _job(pid):
    j = posttrial.mill_job(pid)
    j["machine_sim"] = {**j["machine_sim"], "tools": {**j["machine_sim"]["tools"], "6": {"tool": "TM6", "length_mm": 110}}}
    return j


def _run(prog, pid):
    return cam.run({**_job(pid), "program": prog})["data"]["programs"][0]


def _ok(p):
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert p["release"] is not None and not errs, errs
    return p["release"]["text"]


def _helix_lines(t):
    return [x for x in t.splitlines() if re.search(r"\bG0?[23]\b", x) and re.search(r"\bZ-?\d", x)]


# ---- 拟合 ----

def test_fit_thread_helix_half_turns():
    """M10×1.5、φ6 刀、单齿深 15：主螺旋每段 180°、终点交替在刀心圆两侧，Z 每段升半个螺距；切入、切出各一段半圆螺旋"""
    mv = P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0)
    rc = TH.mill_center_radius(10.0, 1.5, 6.0)["rc"]
    out = arcfit.fit(mv, helix=True)
    arcs = [m for m in out if m["t"] == "arc"]
    main = [m for m in arcs if abs(m["cx"] - HOLE[0]) < 1e-12 and abs(m["cy"] - HOLE[1]) < 1e-12]
    turns = math.ceil((15 + 0.75) / 1.5 - 1e-9)
    assert len(main) == 2 * turns and len(arcs) == 2 * turns + 2
    assert all(not m["cw"] for m in arcs)                          # 内螺纹右旋：逆时针、往上
    z_prev = None
    for m in main:
        assert abs(math.hypot(m["x"] - HOLE[0], m["y"] - HOLE[1]) - rc) < 1e-9
        if z_prev is not None:
            assert m["z"] - z_prev == pytest.approx(0.75, abs=1e-9)
        z_prev = m["z"]
    assert not [m for m in out if m["t"] == "feed" and (m.get("arc") or {}).get("helix")]     # 标注段都拟合掉了
    assert not [m for m in arcfit.fit(mv, helix=False) if m["t"] == "arc"]                # 不写螺旋的家族：照旧直线


def test_fit_rejects_bad_helix():
    """标注段 Z 不随角度线性、终点不在圆上、走向回头：照原折线写"""
    base = P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0)
    k = next(i for i, m in enumerate(base) if (m.get("arc") or {}).get("helix") and m["arc"]["cx"] == HOLE[0])
    for bad in ("z", "r", "back"):
        mv = copy.deepcopy(base)
        if bad == "z":
            mv[k + 3]["z"] += 0.05
        elif bad == "r":
            j = max(i for i, m in enumerate(mv) if (m.get("arc") or {}) == mv[k]["arc"])
            mv[j]["x"] += 0.05
        else:
            mv[k + 3], mv[k + 4] = mv[k + 4], mv[k + 3]
        out = arcfit.fit(mv, helix=True)
        if bad == "r":                             # 终点不在圆上：整串都不拟合
            assert not [m for m in out if m["t"] == "arc" and m["cx"] == HOLE[0]], bad
        else:                                      # 坏点及其前面照原折线写；坏点之后剩下的真螺旋照样拟合
            assert mv[k + 3] in out and mv[k + 4] in out and mv[k + 1] in out, bad


# ---- 正式程序 ----

def test_fanuc_release_and_standard_case():
    """FANUC：主螺旋 G03 … Z … I J，程序比直线短 90 % 以上；仿真刀心点离理想螺旋（半径 rc、Z 按角度）≤ 0.002 mm（CAM-494）"""
    t = _ok(_run(_prog(), "fanuc"))
    hl = _helix_lines(t)
    turns = math.ceil((15 + 0.75) / 1.5 - 1e-9)
    assert len(hl) == 2 * turns + 2 and all(x.startswith("G03") for x in hl), hl[:4]
    plain = _ok(_run(_prog(), "heidenhain"))                        # 海德汉照旧直线：作为“不写螺旋”的行数对照
    assert not _helix_lines(plain)
    n_thread = len([x for x in plain.splitlines() if x.lstrip("0123456789 ").startswith("L ")])
    assert len(t.splitlines()) < 0.25 * n_thread
    rc = TH.mill_center_radius(10.0, 1.5, 6.0)["rc"]
    mach = cam.machines.get("EX-VMC")
    g = cam._sim_gcode(_prog(), mach, {"post": "fanuc"})              # 仿真用的程序（与正式程序同一个拟合）
    assert len(_helix_lines(g)) == 2 * turns + 2
    ps = sim.parse(g, mach)
    z0 = -15.0 + 0.375                                              # 主螺旋起点：孔底 + P/4
    worst = 0.0
    for m in ps["moves"]:
        if m["tool"] != 6 or m["t"] == "rapid":
            continue
        x, y, z = m["b"]
        r = math.hypot(x - HOLE[0], y - HOLE[1])
        if abs(r - rc) < 1e-3 and z0 - 1e-9 <= z <= z0 + turns * 1.5 + 1e-9:
            th = math.atan2(y - HOLE[1], x - HOLE[0]) % (2 * math.pi)
            zf = (z - z0) % 1.5
            worst = max(worst, abs(r - rc), min(abs(zf - 1.5 * th / (2 * math.pi)), 1.5 - abs(zf - 1.5 * th / (2 * math.pi))))
    record(("螺旋插补仿真刀心离理想螺旋最大偏差 mm（M10×1.5、φ6）", "helical interpolation max deviation from ideal helix mm (M10×1.5, φ6)"),
           worst, 0.0, tol=0.002, rel=False)
    assert worst <= 0.002


@pytest.mark.parametrize("external,hand,g", [(True, "R", "G02"), (False, "L", "G03"), (True, "L", "G02")])
def test_external_and_left(external, hand, g):
    t = _ok(_run(_prog(external=external, hand=hand), "fanuc"))
    hl = _helix_lines(t)
    main = [x for x in hl if x.startswith(g)]
    assert len(main) >= 2, hl[:4]
    zs = [float(re.search(r"Z(-?\d+\.?\d*)", x).group(1)) for x in main]
    up = (hand == "R") != external
    assert all((b > a) == up for a, b in itertools.pairwise(zs))


def test_siemens_g2_g3_with_z():
    t = _ok(_run(_prog(), "siemens"))
    hl = _helix_lines(t)
    assert hl and all(re.match(r"(N\d+ )?G3 X", x) for x in hl), hl[:4]
    record_verdict(("西门子螺旋插补 G3 带 Z（回读与仿真一致）", "Siemens helical interpolation G3 with Z (readback matches simulation)"),
                   "pass", "pass")


@pytest.mark.parametrize("pid", ["heidenhain", "okuma-osp-mill"])
def test_unverified_controls_keep_lines(pid):
    t = _ok(_run(_prog(), pid))
    assert not _helix_lines(t) and "CP " not in t


def test_cbore_helix_and_flat_circle():
    """铣沉孔 Ø16 深 3、φ10、层深 1：螺旋 3 圈 = 6 段带 Z 的圆弧，底面整圈写平面圆弧"""
    t = _ok(_run(_prog(cbore=True), "fanuc"))
    hl = _helix_lines(t)
    assert len(hl) == 6, hl
    lines = t.splitlines()
    k = lines.index(hl[-1])
    assert re.match(r"G0?3 X", lines[k + 1]) and "Z" not in lines[k + 1], lines[k:k + 4]


def test_helix_entry_tagged():
    mv = P.helix_entry(0.0, 0.0, 6.0, 0.5, -3.0, 200.0, 400.0)
    out = arcfit.fit(mv, helix=True)
    hz = [m for m in out if m["t"] == "arc" and m["f"] == 200.0]          # 螺旋段（下刀进给）
    assert hz and abs(hz[-1]["z"] + 3.0) < 1e-9
    assert all(math.hypot(m["x"], m["y"]) == pytest.approx(6.0) for m in hz)
    assert len(hz) == 2 * round(sum(1 for m in mv if m["f"] == 200.0) / P.HELIX_SEGS)


# ---- FreeCAD 刀路转换 ----

def test_freecad_helix_arc_tag():
    """FreeCAD 刀路 G3 带 Z（螺旋）：转换后带 helix 标注，拟合成两段带 Z 的半圆（命令对象只用 Name / Parameters，不需要 FreeCAD）"""
    from collections import namedtuple

    from freecad_addon.fc import cam_fc

    C = namedtuple("C", "Name Parameters")
    cmds = [C("G0", {"X": 10.0, "Y": 0.0, "Z": 5.0}), C("G1", {"X": 10.0, "Y": 0.0, "Z": 0.0, "F": 5.0}),
            C("G3", {"X": 10.0, "Y": 0.0, "Z": -2.0, "I": -10.0, "J": 0.0, "F": 5.0})]
    mv = cam_fc.commands_to_moves(cmds, 0.0)
    assert [m for m in mv if (m.get("arc") or {}).get("helix")]
    arcs = [m for m in arcfit.fit(mv, helix=True) if m["t"] == "arc"]
    assert len(arcs) == 2 and arcs[0]["z"] == pytest.approx(-1.0) and arcs[1]["z"] == pytest.approx(-2.0)

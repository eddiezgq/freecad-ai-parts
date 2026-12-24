"""铣多头螺纹（ADR-0310，对标清单 A8）。"""

from __future__ import annotations

import copy
import json
import math
import re

import pytest

from analysis import cam
from analysis.cam import arcfit, posttrial
from analysis.cam import paths as P
from analysis.cam import threads as TH
from analysis.cam.paths import CamError
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict

HOLE = (20.0, 45.0, 0.0, -15.0)                   # 试切件攻丝孔位（Ø8.5 底孔、深 15）


def _main(mv):
    """主螺旋点（圆心孔中心、带 helix 标注）"""
    return [m for m in mv if m["t"] == "feed" and (m.get("arc") or {}).get("helix") and not m["arc"].get("out")
            and m["arc"]["cx"] == HOLE[0] and m["arc"]["cy"] == HOLE[1]]


def _passes(mv):
    """按“下到孔里的进给”切成每一遍"""
    out, cur = [], None
    for i, m in enumerate(mv):
        if m["t"] == "rapid" and m["z"] == 5.0 and i + 1 < len(mv) and mv[i + 1]["t"] == "rapid" and mv[i + 1]["z"] == 1.0:
            cur = []
            out.append(cur)
        if cur is not None:
            cur.append(m)
    return out


def _prog(starts, teeth=0.0):
    p = copy.deepcopy(posttrial.mill_program())
    mv = P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, teeth_len=teeth, starts=starts)
    p["ops"].append({"tool": {"n": 6, "d": 6.0, "kind": "thread_mill", "core_d": 4.2}, "spindle": {"rpm": 3000}, "safe": 5.0,
                     "title": "铣螺纹", "moves": mv})
    return p


def _run(prog, pid):
    j = posttrial.mill_job(pid)
    j["machine_sim"] = {**j["machine_sim"], "tools": {**j["machine_sim"]["tools"], "6": {"tool": "TM6", "length_mm": 110}}}
    return cam.run({**j, "program": prog})["data"]["programs"][0]


def _ok(p):
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert p["release"] is not None and not errs, errs
    return p["release"]["text"]


def _helix_lines(t):
    return [x for x in t.splitlines() if re.search(r"\bG0?[23]\b", x) and re.search(r"\bZ-?\d", x)]


# ---- 刀路 ----

@pytest.mark.parametrize("kw", [{}, {"external": True}, {"hand": "L"}, {"teeth_len": 20.0}])
def test_single_start_unchanged(kw):
    assert P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, **kw) == P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, starts=1, **kw)


def test_two_start_single_tooth_standard_case():
    """单齿 M10×1.5 双头（L = 3）：两遍，第二遍是第一遍绕轴转 180°；每圈升 3；所有主螺旋点 Z − L·θ/2π 对 P 取余只有一个值（CAM-496）"""
    mv = P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, starts=2)
    ps = _passes(mv)
    assert len(ps) == 2
    a, b = [[m for m in p if m["t"] == "feed"] for p in ps]
    assert len(a) == len(b)
    for m, n in zip(a, b, strict=True):                  # 绕孔中心转 180°：XY 关于孔中心对称、Z 相同
        assert n["x"] - HOLE[0] == pytest.approx(-(m["x"] - HOLE[0]), abs=1e-9)
        assert n["y"] - HOLE[1] == pytest.approx(-(m["y"] - HOLE[1]), abs=1e-9)
        assert n["z"] == pytest.approx(m["z"], abs=1e-12)
    L, Pt = 3.0, 1.5
    turns = math.ceil((15 + L / 2) / L - 1e-9)
    ma = _main(ps[0])
    assert len(ma) == turns * 72 and ma[-1]["z"] - ma[0]["z"] == pytest.approx((turns - 1 / 72) * L)
    worst, ref = 0.0, None                              # 牙槽相位：Z − L·θ/2π（θ 连续累加）对 P 取余
    for p in ps:
        th_prev, acc = None, 0.0
        for m in _main(p):
            th = math.atan2(m["y"] - HOLE[1], m["x"] - HOLE[0])
            if th_prev is not None:
                acc += (th - th_prev + math.pi) % (2 * math.pi) - math.pi
            else:
                acc = th
            th_prev = th
            ph = (m["z"] - L * acc / (2 * math.pi)) % Pt
            ref = ph if ref is None else ref
            d = abs(ph - ref)
            worst = max(worst, min(d, Pt - d))
    record(("双头螺纹各遍牙槽相位差（对螺距取余）mm（M10×1.5×2 头）", "two-start thread groove phase spread mod pitch mm (M10×1.5, 2 starts)"),
           worst, 0.0, tol=1e-6, rel=False)
    assert worst < 1e-6


def test_multi_tooth_one_orbit_lead():
    mv = P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, teeth_len=20.0, starts=3)
    assert len(_passes(mv)) == 1
    ma = _main(mv)
    assert len(ma) == 72 and ma[-1]["z"] - ma[0]["z"] == pytest.approx(4.5 * 71 / 72)
    assert any("切完 3 头" in m["text"] for m in mv if m["t"] == "comment")


def test_external_left_three_start():
    mv = P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, external=True, hand="L", starts=3)
    ps = _passes(mv)
    assert len(ps) == 3
    for p in ps:                                         # 左旋外螺纹往上
        z = [m["z"] for m in _main(p)]
        assert z[-1] > z[0]


def test_center_radius_by_lead():
    """lead = pitch 与原来相同；L = 2P、3P 收得更多，等于独立按导程代入公式迭代的手算值"""
    base = TH.mill_center_radius(10.0, 1.5, 6.0)
    assert TH.mill_center_radius(10.0, 1.5, 6.0, lead=1.5) == base
    assert TH.mill_center_radius_ext(10.0, 1.5, 6.0, lead=1.5) == TH.mill_center_radius_ext(10.0, 1.5, 6.0)

    def hand(L, D=10.0, Pt=1.5, T=6.0):
        r = D / 2 - 3 * math.sqrt(3) / 2 * Pt / 8
        tb, cot = math.tan(math.radians(30)), 1 / math.tan(math.radians(30))
        rc0 = (D - T) / 2
        rc = rc0
        for _ in range(3):
            g = max(L * ph / (2 * math.pi) - tb * (rho - abs(r - rc))
                    for ph in (math.pi * k / 40000 for k in range(40001))
                    for rho in [math.sqrt(max(0.0, r * r + rc * rc - 2 * r * rc * math.cos(ph)))] if rho <= T / 2)
            rc = rc0 - g * cot
        return rc

    prev = base["dr"]
    for n in (2, 3):
        c = TH.mill_center_radius(10.0, 1.5, 6.0, lead=1.5 * n)
        assert c["dr"] > prev
        prev = c["dr"]
        assert c["rc"] == pytest.approx(hand(1.5 * n), abs=2e-5)


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "2"])
def test_bad_starts_refused(bad):
    with pytest.raises(CamError, match="头数"):
        P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, starts=bad)


# ---- 正式程序 ----

def test_fanuc_two_start_helical_release():
    """FANUC 双头：每遍都写螺旋圆弧 G03 … Z … I J，两遍行数相同；海德汉照旧直线、照常出（CAM-497）"""
    t = _ok(_run(_prog(2), "fanuc"))
    hl = _helix_lines(t)
    turns = math.ceil((15 + 1.5) / 3.0 - 1e-9)
    assert len(hl) == 2 * (2 * turns + 2) and all(x.startswith("G03") for x in hl), hl[:4]
    h = _ok(_run(_prog(2), "heidenhain"))
    assert not _helix_lines(h)
    record_verdict(("双头铣螺纹：FANUC 每遍螺旋插补、海德汉直线，回读与仿真一致", "two-start thread milling: FANUC helical per pass, Heidenhain lines, readback matches simulation"),
                   "pass", "pass")


def test_arcfit_per_pass():
    out = arcfit.fit(P.mill_thread([HOLE], 10.0, 1.5, 6.0, 120.0, starts=2), helix=True)
    assert not [m for m in out if m["t"] == "feed" and (m.get("arc") or {}).get("helix")]


# ---- FreeCAD ----

@pytest.mark.freecad
def test_freecad_workbench_starts():
    """CAM 工作台：铣内螺纹 ThreadStarts = 2 → 刀路两遍；头数 0 拒算"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    V = App.Vector
    doc = App.newDocument("cammulti")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        op = CO.add_op(s, "thread_mill")
        assert op.ThreadStarts == 1
        one = json.loads(op.Moves)
        op.ThreadStarts = 2
        CO.regenerate(op)
        two = json.loads(op.Moves)
        assert any("2 头" in x.get("text", "") for x in two if x["t"] == "comment")
        assert sum(1 for x in two if x["t"] == "comment" and x["text"].startswith("第 ")) == 2 * sum(
            1 for x in one if x["t"] == "comment" and x["text"].startswith("刀心半径"))
        op.ThreadStarts = 0
        with pytest.raises(CO.CamObjError, match="头数"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_freecad_panel_starts_field():
    import os

    import FreeCAD as App
    import FreeCADGui
    import Part

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as PN

    V = App.Vector
    doc = App.newDocument("cammultipanel")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        op = CO.add_op(s, "thread_mill")
        pn = PN.edit(op)
        assert pn.th_starts is not None and pn.th_starts.value() == 1
        pn.th_starts.setValue(3)
        assert pn.apply() is True, pn.status.text()
        assert op.ThreadStarts == 3
        PN._close()
        tp = CO.add_op(s, "tap")
        pn = PN.edit(tp)
        assert pn.th_starts is None                       # 攻丝不接受多头
        PN._close()
    finally:
        App.closeDocument(doc.Name)

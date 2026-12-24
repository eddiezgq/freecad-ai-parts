"""铣锥螺纹与 55° 管螺纹（ADR-0311，对标清单 A8）。"""

from __future__ import annotations

import copy
import json
import math
import re

import pytest

from analysis import cam
from analysis.cam import paths as P
from analysis.cam import posttrial
from analysis.cam import threads as TH
from analysis.cam.paths import CamError
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict

NPT_P = 25.4 / 14                                 # NPT 1/2"-14
NPT_HOLE = (20.0, 45.0, 0.0, -13.6)
TAPER = 1 / 16


def _main(mv, hole):
    """主螺旋点：离孔中心超过刀心半径一半、不带螺旋标注的进给"""
    x, y = hole[0], hole[1]
    return [m for m in mv if m["t"] == "feed" and not m.get("arc") and math.hypot(m["x"] - x, m["y"] - y) > 2.0
            and hole[3] - 2 < m["z"] < hole[2] + 2 and m is not mv[0]]


def _fit(pts, hole):
    """最小二乘：到轴距离 = a + b·z"""
    z = [m["z"] for m in pts]
    r = [math.hypot(m["x"] - hole[0], m["y"] - hole[1]) for m in pts]
    n, sz, sr = len(z), sum(z), sum(r)
    szz, szr = sum(v * v for v in z), sum(a * b for a, b in zip(z, r, strict=True))
    b = (n * szr - sz * sr) / (n * szz - sz * sz)
    return (sr - b * sz) / n, b, z, r


# ---- 刀路 ----

@pytest.mark.parametrize("kw", [{}, {"external": True}, {"hand": "L"}, {"teeth_len": 20.0}, {"starts": 2}])
def test_iso_straight_unchanged(kw):
    h = (20.0, 45.0, 0.0, -15.0)
    assert P.mill_thread([h], 10.0, 1.5, 6.0, 120.0, **kw) == P.mill_thread([h], 10.0, 1.5, 6.0, 120.0, form="iso", taper=0.0, **kw)


def test_npt_internal_standard_case():
    """NPT 1/2"-14 内螺纹单齿：刀心到轴距离随 Z 线性变、往下变小；顶、底等于按该处大径独立算的刀心半径（CAM-498）"""
    D, T = 21.4, 12.0
    mv = P.mill_thread([NPT_HOLE], D, NPT_P, T, 300.0, form="npt", taper=TAPER)
    pts = _main(mv, NPT_HOLE)
    _a, b, z, r = _fit(pts, NPT_HOLE)
    top = TH.mill_center_radius(D, NPT_P, T, form="npt")["rc"]
    bot = TH.mill_center_radius(D - TAPER * 13.6, NPT_P, T, form="npt")["rc"]
    assert b == pytest.approx((top - bot) / 13.6, rel=1e-9) and b == pytest.approx(TAPER / 2, rel=0.01)
    worst = max(abs(ri - (top + (bot - top) * (0.0 - zi) / 13.6)) for zi, ri in zip(z, r, strict=True))
    assert worst < 1e-9
    # 逐点独立：每个 Z 按该处大径算的刀心半径与线性插值之差（Δ 随直径缓变）
    dev = max(abs(ri - TH.mill_center_radius(D - TAPER * (0.0 - zi), NPT_P, T, form="npt")["rc"]) for zi, ri in list(zip(z, r, strict=True))[::24])
    record(("NPT 1/2\"-14 铣内锥螺纹：刀心半径线性插值与逐点独立计算之差 mm", "NPT 1/2\"-14 internal taper thread mill: linear centre radius vs per-point independent mm"),
           dev, 0.0, tol=1e-3, rel=False)
    assert dev < 1e-3
    zs = [m["z"] for m in pts]
    assert zs[-1] > zs[0]                                  # 右旋内螺纹往上
    assert any("ASME B1.20.1 NPT 60°，锥度 1:16" in m["text"] for m in mv if m["t"] == "comment")


def test_r_external_55deg():
    """R 外锥螺纹（55°）：往下变大；刀心半径用 β = 27.5°、d − d2 = 0.640327P，与独立暴力扫掠对照"""
    d, Pt, T = 20.955, 1.814, 14.0
    hole = (0.0, 0.0, 10.0, -5.0)
    mv = P.mill_thread([hole], d, Pt, T, 300.0, external=True, form="r", taper=TAPER)
    a, b, _z, _r = _fit(_main(mv, hole), hole)
    assert b < 0 and b == pytest.approx(-TAPER / 2, rel=0.01)

    def hand(dm):
        rp = dm / 2 - 0.640327 * Pt / 2
        beta = math.radians(27.5)
        tb, cot = math.tan(beta), 1 / math.tan(beta)
        rc0 = (dm + T) / 2 - 0.640327 * Pt
        rc = rc0
        for _ in range(3):
            g = max(Pt * ph / (2 * math.pi) - tb * (rho - abs(rp - rc))
                    for ph in (math.pi * k / 40000 for k in range(40001))
                    for rho in [math.sqrt(max(0.0, rp * rp + rc * rc - 2 * rp * rc * math.cos(ph)))] if rho <= T / 2)
            rc = rc0 + g * cot
        return rc

    assert TH.mill_center_radius_ext(d, Pt, T, form="r")["rc"] == pytest.approx(hand(d), abs=2e-5)
    top = a + b * hole[2]
    assert top == pytest.approx(hand(d), abs=2e-5)


def test_g_parallel_55deg():
    """G 圆柱 55°：taper = 0、form = r，刀心半径与 ISO 不同、与按 55° 手算一致；主螺旋仍是圆弧"""
    h = (0.0, 0.0, 0.0, -12.0)
    g = P.mill_thread([h], 20.955, 1.814, 12.0, 300.0, form="r")
    iso = P.mill_thread([h], 20.955, 1.814, 12.0, 300.0)
    assert g != iso
    rc = TH.mill_center_radius(20.955, 1.814, 12.0, form="r")
    assert rc["rc0"] == pytest.approx((20.955 - 12.0) / 2)
    assert rc["rc"] != TH.mill_center_radius(20.955, 1.814, 12.0)["rc"]
    assert any((m.get("arc") or {}).get("helix") and not m["arc"].get("out") and m["arc"]["cx"] == 0.0 for m in g if m["t"] == "feed")
    assert any("刀齿要按 55° 牙型磨" in m.get("text", "") for m in g)


def test_taper_main_helix_not_arc():
    mv = P.mill_thread([NPT_HOLE], 21.4, NPT_P, 12.0, 300.0, form="npt", taper=TAPER)
    main_tag = [m for m in mv if (m.get("arc") or {}).get("cx") == NPT_HOLE[0] and m["arc"].get("cy") == NPT_HOLE[1]]
    assert not main_tag
    assert [m for m in mv if (m.get("arc") or {}).get("helix")]       # 切入 / 切出半圆仍带标注


def test_taper_two_start():
    mv = P.mill_thread([NPT_HOLE], 21.4, NPT_P, 12.0, 300.0, form="npt", taper=TAPER, starts=2)
    assert sum(1 for m in mv if m["t"] == "comment" and m["text"].startswith("第 ")) == 2


@pytest.mark.parametrize("kw,msg", [({"form": "npt", "taper": TAPER, "teeth_len": 20.0}, "多齿"), ({"form": "acme"}, "牙型"),
                                    ({"taper": -0.0625}, "锥度")])
def test_refused(kw, msg):
    with pytest.raises(CamError, match=msg):
        P.mill_thread([NPT_HOLE], 21.4, NPT_P, 12.0, 300.0, **kw)


def test_tool_too_big_at_bottom_refused():
    with pytest.raises(CamError, match="进不了孔"):
        P.mill_thread([(0.0, 0.0, 0.0, -40.0)], 12.5, 1.5, 10.0, 300.0, form="npt", taper=TAPER)


# ---- 正式程序 ----

def _prog(mv):
    p = copy.deepcopy(posttrial.mill_program())
    p["ops"].append({"tool": {"n": 6, "d": 6.0, "kind": "thread_mill", "core_d": 4.2}, "spindle": {"rpm": 3000}, "safe": 5.0,
                     "title": "铣锥螺纹", "moves": mv})
    return p


def _run(prog, pid):
    j = posttrial.mill_job(pid)
    j["machine_sim"] = {**j["machine_sim"], "tools": {**j["machine_sim"]["tools"], "6": {"tool": "TM6", "length_mm": 110}}}
    return cam.run({**j, "program": prog})["data"]["programs"][0]


def test_fanuc_taper_release():
    """FANUC NPT 1/8"-27 锥螺纹：主螺旋写直线，只有切入 / 切出各一段 G03 带 Z；照常出（CAM-499）"""
    hole = (20.0, 45.0, 0.0, -10.0)
    mv = P.mill_thread([hole], 10.3, 25.4 / 27, 6.0, 120.0, form="npt", taper=TAPER)
    p = _run(_prog(mv), "fanuc")
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert p["release"] is not None and not errs, errs
    hl = [x for x in p["release"]["text"].splitlines() if re.search(r"\bG0?[23]\b", x) and re.search(r"\bZ-?\d", x)]
    assert len(hl) == 2, hl
    record_verdict(("NPT 铣锥螺纹：FANUC 主螺旋直线、切入切出螺旋插补，照常出", "NPT taper thread milling: FANUC main helix as lines, helical lead-in/out, released"),
                   "pass", "pass")


# ---- FreeCAD ----

@pytest.mark.freecad
def test_freecad_workbench_form():
    """CAM 工作台：铣内螺纹 ThreadForm = npt → 刀路半径随 Z 变；不认识的牙型拒算"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    V = App.Vector
    doc = App.newDocument("camtaper")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        op = CO.add_op(s, "thread_mill")
        assert op.ThreadForm == "iso"
        op.ThreadForm = "npt"
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        assert any("锥度 1:16" in x.get("text", "") for x in mv if x["t"] == "comment")
        assert any(x.get("text", "").startswith("锥螺纹刀心半径") for x in mv if x["t"] == "comment")
        op.ThreadForm = "acme"
        with pytest.raises(CO.CamObjError, match="牙型"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_freecad_panel_form_field():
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
    doc = App.newDocument("camtaperpanel")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        op = CO.add_op(s, "thread_mill")
        pn = PN.edit(op)
        assert pn.th_form is not None and pn.th_form.currentData() == "iso"
        pn.th_form.setCurrentIndex(pn.th_form.findData("g"))
        assert pn.apply() is True, pn.status.text()
        assert op.ThreadForm == "g"
        PN._close()
        tp = CO.add_op(s, "tap")
        pn = PN.edit(tp)
        assert pn.th_form is None
        PN._close()
    finally:
        App.closeDocument(doc.Name)

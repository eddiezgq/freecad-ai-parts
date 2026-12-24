"""啄式攻丝（ADR-0295，对标清单 A8）。"""

from __future__ import annotations

import copy
import json

import pytest

from analysis import cam
from analysis.cam import klartext, post, postproc, posttrial, sim
from analysis.cam import paths as P
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict

Q = 5.0
CUTS = [-2.0, -7.0, -12.0, -15.0]                  # 试切程序的攻丝孔：R3、孔底 Z−15，每次 5 → R − 5、R − 10、R − 15、孔底


def _prog(q=Q, hand=None):
    p = copy.deepcopy(posttrial.mill_program())
    for m in p["ops"][2]["moves"]:
        if m["t"] == "tap":
            m["q"] = q
            if hand:
                m["hand"] = hand
    return p


def _run(prog, post_id):
    r = cam.run({**posttrial.mill_job(post_id), "program": prog})
    return r["data"]["programs"][0]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def _ok(p):
    assert p["release"] is not None and not _errs(p), _errs(p)
    return p


def _tap_feeds(moves):
    return [m["b"][2] for m in moves if m.get("tap") is not None]


# ---- 刀位、每刀深度 ----

def test_tap_path_peck():
    mv = P.mill_tap([(0.0, 0.0, 0.0, -20.0), (30.0, 0.0, 0.0, -2.0)], 1.5, peck=8.0)
    assert mv[0]["text"] == "攻丝 P1.5 啄式每次 8"
    deep, shallow = (m for m in mv[1:] if m["t"] == "tap")
    assert deep["q"] == 8.0 and "q" not in shallow        # 浅孔 R4.5 → Z−2 只有 6.5 深：不写 q
    assert "q" not in P.mill_tap([(0.0, 0.0, 0.0, -20.0)], 1.5)[1]
    assert P.mill_tap([(0.0, 0.0, 0.0, -20.0)], 1.5, hand="L", peck=8.0)[0]["text"] == "攻丝 P1.5（左旋）啄式每次 8"
    with pytest.raises(P.CamError, match="负数"):
        P.mill_tap([(0.0, 0.0, 0.0, -20.0)], 1.5, peck=-1.0)


def test_peck_depths_standard_case():
    """标准题：M10×1.5 盲孔 R 平面 Z4.5、孔底 Z−20、每次 8 → 攻到 Z−3.5、Z−11.5、Z−19.5、Z−20（手算）"""
    got = P.tap_pecks(4.5, -20.0, 8.0)
    want = [-3.5, -11.5, -19.5, -20.0]
    assert len(got) == len(want) and all(abs(a - b) < 1e-12 for a, b in zip(got, want, strict=True))
    record(("啄式攻丝第三刀深度 Z（R4.5、每次 8）", "peck tapping third-cut depth Z (R4.5, 8 per cut)"), got[2], -19.5, tol=1e-9, rel=False)
    assert P.tap_pecks(4.5, -20.0, 0.0) == [-20.0] and P.tap_pecks(4.5, -20.0, 30.0) == [-20.0]


# ---- 仿真 ----

def test_sim_g84_q_expansion():
    """仿真程序写 G84 … Q5 F；仿真每刀攻进、按同螺距退回 R（中间不插快移），最后到孔底；不带 Q 的照旧一刀"""
    mach = cam.machines.get("EX-VMC")
    g = post.post(_prog(), mach)
    assert "G98 G84 X20.0 Y45.0 Z-15.0 R3.0 Q5.0 F600.0" in g, g
    taps = _tap_feeds(sim.parse(g, mach)["moves"])
    holes = len([m for m in _prog()["ops"][2]["moves"] if m["t"] == "tap"])
    per = [z for c in CUTS for z in (c, 3.0)]
    assert taps == per * holes, taps
    one = _tap_feeds(sim.parse(post.post(posttrial.mill_program(), mach), mach)["moves"])
    assert one == [-15.0, 3.0] * holes
    record_verdict(("仿真展开 G84 Q（每刀退回 R）", "simulation expands G84 Q (retract to R every cut)"), "pass", "pass")


def test_sim_g74_q_left():
    mach = cam.machines.get("EX-VMC")
    g = post.post(_prog(hand="L"), mach)
    assert "G98 G74 X20.0 Y45.0 Z-15.0 R3.0 Q5.0 F600.0" in g, g
    assert _tap_feeds(sim.parse(g, mach)["moves"])[:8] == [z for c in CUTS for z in (c, 3.0)]


# ---- 各系统写法、回读 ----

@pytest.mark.parametrize("pid,want", [
    ("fanuc", ["M29 S400", "G98 G84 X20.0 Y45.0 Z-15.0 R3.0 Q5.0 F600.0"]),
    ("siemens", ["SPOS=0", "G331 Z-2.0 K1.5 S400", "G332 Z3.0 K1.5", "G331 Z-7.0 K1.5", "G331 Z-12.0 K1.5", "G331 Z-15.0 K1.5"]),
    ("heidenhain", ["CYCL DEF 209 TAPPING W/ CHIP BRKG ~", "Q257=+5.0 ;DEPTH FOR CHIP BRKNG ~", "Q256=+0.0 ;DIST FOR CHIP BRKNG ~",
                    "Q336=+0.0 ;ANGLE OF SPINDLE ~", "Q403=+1.0 ;RPM FACTOR"]),
])
def test_peck_release_and_readback(pid, want):
    """FANUC G84 Q、西门子 G331 / G332 逐刀、海德汉 209；正式程序出得来就说明回读与仿真刀路逐段一致"""
    p = _ok(_run(_prog(), pid))
    t = p["release"]["text"]
    lines = [x.strip() for x in t.splitlines()]
    for w in want:
        assert any(x.endswith(w) for x in lines), (w, [x for x in lines if "33" in x or "84" in x or "Q2" in x or "Q4" in x])
    assert any("啄式攻丝" in c["text"] for c in p["checks"] if c["level"] == "warn")
    if pid == "siemens":
        assert sum(x.endswith(("G332 Z3.0 K1.5",)) for x in lines) == 4 * len([m for m in _prog()["ops"][2]["moves"] if m["t"] == "tap"])
    if pid == "heidenhain":
        iso = postproc.to_fanuc(t, pid, False)
        assert " Q5 " in iso and "G84" in iso, iso
    record_verdict((f"{pid} 啄式攻丝", f"{pid} peck tapping"), "pass", "pass")


@pytest.mark.parametrize("pid", ["fanuc", "siemens", "heidenhain"])
def test_peck_left_hand(pid):
    t = _ok(_run(_prog(hand="L"), pid))["release"]["text"]
    assert {"fanuc": "G74", "siemens": "K-1.5", "heidenhain": "Q239=-1.5"}[pid] in t
    assert {"fanuc": "Q5.0", "siemens": "G331 Z-7.0", "heidenhain": "Q257=+5.0"}[pid] in t


@pytest.mark.parametrize("pid,name", [
    ("hnc", "华中啄式攻丝"), ("mazak-smooth-mill", "这家数控系统啄式攻丝"),
    ("mitsubishi-m800-mill", "这家数控系统啄式攻丝"), ("syntec-mill", "这家数控系统啄式攻丝"), ("knd-fi-mill", "这家数控系统啄式攻丝"),
    ("okuma-osp-mill", "大隈啄式攻丝"), ("fagor-8065", "发格啄式攻丝"), ("num-flexium", "NUM啄式攻丝"),
])
def test_peck_refused(pid, name):
    p = _run(_prog(), pid)
    assert p["release"] is None and any(name in e and "ADR-0295" in e for e in _errs(p)), _errs(p)
    _ok(_run(posttrial.mill_program(), pid))             # 一次攻到底照出
    record_verdict((f"{pid} 啄式攻丝拒出", f"{pid} peck tapping refused"), "fail", "fail")


def test_klartext_209_readback():
    q = {200: 2.0, 201: -18.0, 239: 1.5, 203: 1.0, 204: 4.0, 257: 5.0, 256: 0.0, 336: 0.0, 403: 1.0}
    st = {"cyc": (209, dict(q)), "z": 5.0, "rpm": 400.0}
    assert klartext._cycle(st) == ["M29 S400", "G98 G84 Z-17 R3 Q5 F600", "G80"]
    for k, v in ((256, 4.0), (256, -1.0), (336, 90.0), (403, 2.0), (257, 0.0)):   # Q256 > 0 断屑式要 Q256 × 螺距 < Q257（ADR-0306）
        st = {"cyc": (209, {**q, k: v}), "z": 5.0, "rpm": 400.0}
        with pytest.raises(klartext.KlartextError, match="209"):
            klartext._cycle(st)


# ---- FreeCAD ----

@pytest.mark.freecad
def test_freecad_workbench_peck_tap():
    """CAM 工作台：M10 底孔板，攻丝工序 TapPeck = 4 → 刀位带 q、正式程序 G84 … Q4.0"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    V = App.Vector
    shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
    doc = App.newDocument("campeck")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        assert "drill" in [o.OpKind for o in CO.ops(s)]
        for o in list(CO.ops(s)):
            if o.OpKind != "drill":
                doc.removeObject(o.Name)
        tp = CO.add_op(s, "tap")
        assert tp.TapPeck == 0.0
        tp.TapPeck = 4.0
        CO.regenerate(tp)
        assert all(x.get("q") == 4.0 for x in json.loads(tp.Moves) if x["t"] == "tap")
        job.ToolLengths = json.dumps({k: 130 for k in {o.ToolId for o in CO.ops(s)}})
        for o in CO.ops(s):
            CO.confirm(o)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert not errs, errs
        t = p["release"]["text"]
        assert "G98 G84" in t and " Q4.0 " in t, t
        tp.TapPeck = -1.0
        with pytest.raises(CO.CamObjError, match="负数"):
            CO.regenerate(tp)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_freecad_panel_peck_field():
    """工序窗口“螺纹”页：攻丝有“啄式每次攻进”一栏，应用后写进 TapPeck；铣螺纹没有这一栏"""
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
    doc = App.newDocument("campeckgui")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        tp = CO.add_op(s, "tap")
        pn = PN.edit(tp)
        assert pn.th_peck is not None and pn.th_peck.value() == 0.0
        pn.th_peck.setValue(6.0)
        assert pn.apply() is True, pn.status.text()
        assert tp.TapPeck == 6.0 and all(x.get("q") == 6.0 for x in json.loads(tp.Moves) if x["t"] == "tap")
        PN._close()
    finally:
        App.closeDocument(doc.Name)

"""断屑式啄攻（ADR-0306，对标清单 A8）。"""

from __future__ import annotations

import copy
import json

import pytest

from analysis import cam
from analysis.cam import klartext, postproc, posttrial
from analysis.cam import paths as P
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict

Q, D = 5.0, 1.0                                    # 试切程序的攻丝孔：R3、孔底 Z−15，每次 5 → Z−2、−7、−12、−15


def _prog(q=Q, d=D, hand=None):
    p = copy.deepcopy(posttrial.mill_program())
    for m in p["ops"][2]["moves"]:
        if m["t"] == "tap":
            m["q"] = q
            if d is not None:
                m["retract"] = d
            if hand:
                m["hand"] = hand
    return p


def _holes():
    return len([m for m in posttrial.mill_program()["ops"][2]["moves"] if m["t"] == "tap"])


def _run(prog, post_id):
    return cam.run({**posttrial.mill_job(post_id), "program": prog})["data"]["programs"][0]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def _ok(p):
    assert p["release"] is not None and not _errs(p), _errs(p)
    return p


def _lines(p):
    return [x.strip() for x in p["release"]["text"].splitlines()]


# ---- 刀位 ----

def test_tap_path_retract():
    mv = P.mill_tap([(0.0, 0.0, 0.0, -20.0), (30.0, 0.0, 0.0, -2.0)], 1.5, peck=8.0, peck_retract=0.5)
    assert mv[0]["text"] == "攻丝 P1.5 啄式每次 8 断屑退 0.5"
    deep, shallow = (m for m in mv[1:] if m["t"] == "tap")
    assert deep["q"] == 8.0 and deep["retract"] == 0.5
    assert "q" not in shallow and "retract" not in shallow      # 浅孔一次攻到底：两个都不写
    assert "retract" not in P.mill_tap([(0.0, 0.0, 0.0, -20.0)], 1.5, peck=8.0)[1]
    for d in (8.0, 9.0):
        with pytest.raises(P.CamError, match="要小于"):
            P.mill_tap([(0.0, 0.0, 0.0, -20.0)], 1.5, peck=8.0, peck_retract=d)
    with pytest.raises(P.CamError, match="负数"):
        P.mill_tap([(0.0, 0.0, 0.0, -20.0)], 1.5, peck=8.0, peck_retract=-0.5)


def test_standard_case_siemens_blocks():
    """标准题：M10×1.5 盲孔 R4.5、孔底 Z−20、每次 8、断屑退 0.5 → 西门子逐段（手算），海德汉 Q256 = 0.5 / 1.5"""
    prog = copy.deepcopy(posttrial.mill_program())
    ops = prog["ops"]
    taps = [m for m in ops[2]["moves"] if m["t"] == "tap"]
    for m in taps:
        m.update({"z": -20.0, "r": 4.5, "pitch": 1.5, "q": 8.0, "retract": 0.5})
    p = _ok(_run(prog, "siemens"))
    ln = _lines(p)
    k = next(j for j, x in enumerate(ln) if x.endswith("G331 Z-3.5 K1.5 S400") or "G331 Z-3.5 K1.5" in x)
    got = [x.split(" ", 1)[1] if x.startswith("N") else x for x in ln[k:k + 8]]
    want = ["G331 Z-3.5 K1.5", "G332 Z-3.0 K1.5", "G331 Z-11.5 K1.5", "G332 Z-11.0 K1.5",
            "G331 Z-19.5 K1.5", "G332 Z-19.0 K1.5", "G331 Z-20.0 K1.5", "G332 Z4.5 K1.5"]
    assert [g.replace(" S400", "") for g in got] == want, got
    record(("断屑式啄攻第二次退刀到 Z（R4.5、每次 8、退 0.5）", "chip-break tapping second retract Z (R4.5, 8 per peck, retract 0.5)"),
           float(want[3].split()[1][1:]), -11.0, tol=1e-9, rel=False)
    h = _ok(_run(prog, "heidenhain"))["release"]["text"]
    assert "Q256=+0.3333 ;DIST FOR CHIP BRKNG" in h, h


# ---- 各系统写法、回读 ----

def test_siemens_chip_break_release():
    p = _ok(_run(_prog(), "siemens"))
    ln = _lines(p)
    for w in ("G331 Z-2.0 K1.5 S400", "G332 Z-1.0 K1.5", "G331 Z-7.0 K1.5", "G332 Z-6.0 K1.5", "G332 Z-11.0 K1.5", "G331 Z-15.0 K1.5"):
        assert any(x.endswith(w) for x in ln), w
    assert sum(x.endswith("G332 Z3.0 K1.5") for x in ln) == _holes()     # 每孔只有最后一刀退回 R
    assert any("断屑式啄攻" in c["text"] and "ADR-0306" in c["text"] for c in p["checks"] if c["level"] == "warn")
    record_verdict(("西门子断屑式啄攻（回读与仿真一致）", "Siemens chip-break peck tapping (readback matches simulation)"), "pass", "pass")


def test_siemens_readback_rejects_bad_chain():
    t = _ok(_run(_prog(), "siemens"))["release"]["text"]
    back = postproc.to_fanuc(t, "siemens", False)
    assert back.count("G01 Z3.0") >= 4 * _holes()        # 中间几次退刀回读成退回 R
    for old, new in (("G332 Z-6.0 K1.5", "G332 Z-5.5 K1.5"),      # 退刀距离不相同
                     ("G331 Z-7.0 K1.5", "G331 Z-1.5 K1.5")):     # 下一刀没更深
        with pytest.raises(postproc.ReleaseError, match="断屑式啄攻回读不了"):
            postproc.to_fanuc(t.replace(old, new, 1), "siemens", False)


def test_heidenhain_q256_and_readback():
    p = _ok(_run(_prog(), "heidenhain"))
    t = p["release"]["text"]
    assert "Q256=+0.6667 ;DIST FOR CHIP BRKNG" in t and "Q257=+5.0" in t, t
    iso = postproc.to_fanuc(t, "heidenhain", False)
    assert " Q5 " in iso and "G84" in iso
    q = {200: 2.0, 201: -18.0, 239: 1.5, 203: 1.0, 204: 4.0, 257: 5.0, 256: 0.6667, 336: 0.0, 403: 1.0}
    assert klartext._cycle({"cyc": (209, dict(q)), "z": 5.0, "rpm": 400.0}) == ["M29 S400", "G98 G84 Z-17 R3 Q5 F600", "G80"]
    with pytest.raises(klartext.KlartextError, match="209"):
        klartext._cycle({"cyc": (209, {**q, 256: 10 / 3}), "z": 5.0, "rpm": 400.0})       # 退 5 = 每刀攻进：不认


def test_fanuc_same_program_with_parameter_hint():
    plain = _ok(_run(_prog(d=None), "fanuc"))["release"]["text"]
    p = _ok(_run(_prog(), "fanuc"))
    assert "G98 G84 X20.0 Y45.0 Z-15.0 R3.0 Q5.0 F600.0" in p["release"]["text"]
    assert [x for x in p["release"]["text"].splitlines() if "G84" in x] == [x for x in plain.splitlines() if "G84" in x]
    w = [c["text"] for c in p["checks"] if c["level"] == "warn" and "断屑式啄攻" in c["text"]]
    assert w and "PCP" in w[0] and "5213 设成 1" in w[0], w
    assert not any("断屑式啄攻" in c["text"] for c in _run(_prog(d=None), "fanuc")["checks"])


@pytest.mark.parametrize("pid", ["fanuc", "siemens", "heidenhain"])
def test_left_hand_chip_break(pid):
    t = _ok(_run(_prog(hand="L"), pid))["release"]["text"]
    assert {"fanuc": "G74", "siemens": "G332 Z-1.0 K-1.5", "heidenhain": "Q239=-1.5"}[pid] in t


def test_haas_refused_with_reason():
    p = _run(_prog(), "haas-mill")
    assert p["release"] is None and any("哈斯" in e and "断屑" in e and "ADR-0306" in e for e in _errs(p)), _errs(p)
    _ok(_run(_prog(d=None), "haas-mill"))                 # 排屑式照出（ADR-0296）
    record_verdict(("哈斯断屑式啄攻拒出", "Haas chip-break peck tapping refused"), "fail", "fail")


@pytest.mark.parametrize("pid", ["hnc", "okuma-osp-mill", "mazak-smooth-mill"])
def test_other_controls_refused(pid):
    p = _run(_prog(), pid)
    assert p["release"] is None and any("ADR-0295" in e for e in _errs(p)), _errs(p)


@pytest.mark.parametrize("pid", ["fanuc", "siemens", "heidenhain"])
def test_bad_retract_refused(pid):
    for q, d in ((5.0, 5.0), (5.0, -1.0)):
        p = _run(_prog(q=q, d=d), pid)
        assert p["release"] is None and any("断屑式啄攻退刀距离" in e for e in _errs(p)), (pid, _errs(p))
    prog = _prog()
    for m in prog["ops"][2]["moves"]:
        m.pop("q", None)
    p = _run(prog, pid)
    assert p["release"] is None and any("没有 q" in e for e in _errs(p)), (pid, _errs(p))


# ---- FreeCAD ----

@pytest.mark.freecad
def test_freecad_workbench_chip_break():
    """CAM 工作台：攻丝工序 TapPeck = 4、TapPeckRetract = 0.5 → 刀位带 retract，西门子正式程序中间退到 深 + 0.5"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    V = App.Vector
    shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
    doc = App.newDocument("cambrk")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="siemens")
        CO.draft(job)
        s = CO.setups(job)[0]
        for o in list(CO.ops(s)):
            if o.OpKind != "drill":
                doc.removeObject(o.Name)
        tp = CO.add_op(s, "tap")
        assert tp.TapPeckRetract == 0.0
        tp.TapPeck, tp.TapPeckRetract = 4.0, 0.5
        CO.regenerate(tp)
        taps = [x for x in json.loads(tp.Moves) if x["t"] == "tap"]
        assert taps and all(x.get("q") == 4.0 and x.get("retract") == 0.5 for x in taps)
        job.ToolLengths = json.dumps({k: 130 for k in {o.ToolId for o in CO.ops(s)}})
        for o in CO.ops(s):
            CO.confirm(o)
        p = CO.calculate(job)["data"]["programs"][0]
        errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert not errs, errs
        t = p["release"]["text"]
        z1 = taps[0]["r"] - 4.0
        assert f"G332 Z{z1 + 0.5:.1f}" in t or f"G332 Z{z1 + 0.5:g}" in t, t
        tp.TapPeckRetract = 4.0
        with pytest.raises(CO.CamObjError, match="要小于"):
            CO.regenerate(tp)
        tp.TapPeckRetract = -0.5
        with pytest.raises(CO.CamObjError, match="负数"):
            CO.regenerate(tp)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_freecad_panel_chip_break_field():
    """工序窗口“螺纹”页：攻丝有“断屑退刀”一栏，应用后写进 TapPeckRetract"""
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
    doc = App.newDocument("cambrkpanel")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(4.25, 16, V(30, 30, 4)))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        tp = CO.add_op(s, "tap")
        pn = PN.edit(tp)
        assert pn.th_brk is not None and pn.th_brk.value() == 0.0
        pn.th_peck.setValue(6.0)
        pn.th_brk.setValue(0.75)
        assert pn.apply() is True, pn.status.text()
        assert abs(tp.TapPeckRetract - 0.75) < 1e-9
        assert all(x.get("retract") == 0.75 for x in json.loads(tp.Moves) if x["t"] == "tap" and x.get("q"))
        PN._close()
    finally:
        App.closeDocument(doc.Name)

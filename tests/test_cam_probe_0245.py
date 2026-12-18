"""ADR-0245：测头在线测量——动作模型、三家写法（雷尼绍 Inspection Plus、西门子 CYCLE977 / 978、海德汉 TCH PROBE）、回读、仿真、FreeCAD 工序与界面。"""

from __future__ import annotations

import copy
import os

import pytest

from analysis import cam
from analysis.cam import machines, post, postproc, posttrial, sim
from analysis.cam import probe as PR

BALL = 6.0
R = BALL / 2
SIM_OK = {"fingerprint": "x", "status": "pass"}


def _probe_op(items, wcs=None, tool_n=20):
    op = {"title": "测头", "tool": {"n": tool_n, "d": BALL, "kind": "probe", "name": "PR6"}, "spindle": {"rpm": 0}, "safe": 50.0,
          "moves": [], "probe": items}
    if wcs:
        op["wcs"] = wcs
    return op


ALL = [{"kind": "bore", "x": 30, "y": 30, "z": -10, "d": 20},
       {"kind": "boss", "x": -30, "y": 30, "z": -8, "d": 30, "top": 0},
       {"kind": "pocket", "x": 0, "y": -30, "z": -5, "w": 16, "axis": "x"},
       {"kind": "web", "x": 40, "y": -30, "z": -5, "w": 12, "axis": "y", "top": 0},
       {"kind": "surface", "x": -50, "y": 0, "z": -5, "axis": "x", "sign": 1},
       {"kind": "surface", "x": 10, "y": -40, "z": -5, "axis": "y", "sign": -1},
       {"kind": "surface", "x": 0, "y": 0, "z": 0, "axis": "z", "sign": -1}]


def _mach():
    return {**machines.get("BROTHER-S500XD2"), "probe_balls": {20: BALL}}


# ---------------------------------------------------------------- 动作模型
def test_expand_bore_touch_points():
    pts = PR.expand(PR.P_BORE, {"D": 20.0, "S": 1}, (30.0, 30.0, -10.0), R)
    touch = [p for p, t in pts if t]
    assert touch == [(37.0, 30.0, -10.0), (23.0, 30.0, -10.0), (30.0, 37.0, -10.0), (30.0, 23.0, -10.0)]
    assert pts[-1] == ((30.0, 30.0, -10.0), False)            # 测完回到中心


def test_expand_boss_goes_over_and_touches_outside():
    pts = PR.expand(PR.P_BORE, {"D": 30.0, "Z": -8.0}, (0.0, 0.0, 5.0), R)
    touch = [p for p, t in pts if t]
    assert touch[0] == (15.0 + R, 0.0, -8.0) and len(touch) == 4
    far = 15.0 + PR.RENISHAW_R_MM + R
    assert pts[0] == ((far, 0.0, 5.0), False) and pts[1] == ((far, 0.0, -8.0), False)    # 先在上面走出去，再下到测量高度


def test_expand_slot_web_surface():
    slot = [p for p, t in PR.expand(PR.P_WEB, {"X": 16.0}, (0.0, 0.0, -5.0), R) if t]
    assert slot == [(5.0, 0.0, -5.0), (-5.0, 0.0, -5.0)]
    web = [p for p, t in PR.expand(PR.P_WEB, {"Y": 12.0, "Z": -5.0}, (0.0, 0.0, 5.0), R) if t]
    assert web == [(0.0, 6.0 + R, -5.0), (0.0, -6.0 - R, -5.0)]
    sx = PR.expand(PR.P_SURF, {"X": -50.0}, (-58.0, 0.0, -5.0), R)
    assert sx[0] == ((-50.0 - R, 0.0, -5.0), True) and sx[1] == ((-58.0, 0.0, -5.0), False)
    sz = PR.expand(PR.P_SURF, {"Z": 0.0}, (0.0, 0.0, 5.0), R)
    assert sz[0] == ((0.0, 0.0, 0.0), True)                       # Z 写刀尖：球最低点碰面
    assert PR.expand(PR.P_SURF, {"Z": 0.0}, (0.0, 0.0, 5.0), None) == []      # 球径没给：测量动作不展开


def test_start_points():
    assert PR.start(ALL[0], R) == (30, 30, -10)
    assert PR.start(ALL[1], R) == (-30, 30, PR.RENISHAW_R_MM)           # 外圆从顶面以上 R 处
    assert PR.start(ALL[4], R) == (-50 - PR.RENISHAW_R_MM - R, 0, -5)    # 单面：离面 R + 球半径
    assert PR.start(ALL[6], R) == (0, 0, PR.RENISHAW_R_MM)


@pytest.mark.parametrize("bad, msg", [
    ({"kind": "bore", "x": 0, "y": 0, "z": -5, "d": 7}, "放不下"),
    ({"kind": "pocket", "x": 0, "y": 0, "z": -5, "w": 7, "axis": "x"}, "放不下"),
    ({"kind": "web", "x": 0, "y": 0, "z": -5, "w": 7, "axis": "z", "top": 0}, "X 或 Y"),
    ({"kind": "surface", "x": 0, "y": 0, "z": 0, "axis": "z", "sign": 1}, "向下"),
    ({"kind": "boss", "x": 0, "y": 0, "z": -1, "d": 20, "top": 0}, "低于顶面"),
    ({"kind": "bore", "x": 0, "y": 0, "z": -5, "d": 20, "action": "inspect"}, "公差"),
    ({"kind": "hole", "x": 0, "y": 0, "z": -5}, "不认识"),
])
def test_validate_rejects(bad, msg):
    with pytest.raises(PR.ProbeError, match=msg):
        PR.validate(bad, R)


# ---------------------------------------------------------------- 三家写法（按手册的参数顺序）
def _fmt(v, nd=None):
    return postproc.num(v)


def test_renishaw_words():
    n = postproc.num
    assert PR.iso_cycle({**ALL[0], "wcs": 54}, n) == "G65 P9814 D20.0 S1"
    assert PR.iso_cycle({**ALL[1], "wcs": 56}, n) == "G65 P9814 D30.0 Z-8.0 S3"
    assert PR.iso_cycle({**ALL[2], "wcs": 54}, n) == "G65 P9812 X16.0 S1"
    assert PR.iso_cycle({**ALL[3], "wcs": 54}, n) == "G65 P9812 Y12.0 Z-5.0 S1"
    assert PR.iso_cycle({**ALL[4], "wcs": 59}, n) == "G65 P9811 X-50.0 S6"
    assert PR.iso_cycle({**ALL[0], "action": "inspect", "tol": 0.02}, n) == "G65 P9814 D20.0 H0.02"


def test_siemens_words():
    n = postproc.num
    assert PR.sie_cycle({**ALL[0], "wcs": 54}, R, n) == "CYCLE977(101,1,0,1,20.0,0,0,10.0,5.0,0,0.0,0,0,0)"
    # 外圆：从顶面以上 5 下降到 Z-8 → S_ID = −13
    assert PR.sie_cycle({**ALL[1], "wcs": 55}, R, n) == "CYCLE977(102,2,0,1,30.0,0,0,10.0,5.0,0,-13.0,0,0,0)"
    assert PR.sie_cycle({**ALL[2], "wcs": 54}, R, n).startswith("CYCLE977(103,1,") and PR.sie_cycle({**ALL[2]}, R, n).endswith(",1)")
    assert PR.sie_cycle({**ALL[3], "wcs": 54}, R, n).endswith(",-10.0,0,0,2)")
    assert PR.sie_cycle({**ALL[4], "wcs": 54}, R, n) == "CYCLE978(100,1,0,1,-50.0,10.0,5.0,1,1)"     # S_MD 1 = 正向
    assert PR.sie_cycle({**ALL[5], "wcs": 54}, R, n) == "CYCLE978(100,1,0,1,-40.0,10.0,5.0,2,2)"     # S_MD 2 = 负向
    assert PR.sie_cycle({**ALL[0], "action": "inspect", "tol": 0.02}, R, n).startswith("CYCLE977(1,0,")    # 只测量：百位 0、S_KNUM 0


# TNC 640 测量循环手册示例程序段的参数顺序
KL_ORDER = {"412": [321, 322, 262, 325, 247, 261, 320, 260, 301, 305, 331, 332, 303, 381, 382, 383, 384, 333, 423, 365],
            "413": [321, 322, 262, 325, 247, 261, 320, 260, 301, 305, 331, 332, 303, 381, 382, 383, 384, 333, 423, 365],
            "408": [321, 322, 311, 272, 261, 320, 260, 301, 305, 405, 303, 381, 382, 383, 384, 333],
            "409": [321, 322, 311, 272, 261, 320, 260, 305, 405, 303, 381, 382, 383, 384, 333],
            "419": [263, 264, 261, 320, 260, 272, 267, 305, 333, 303],
            "417": [263, 264, 294, 320, 260, 305, 333, 303]}


@pytest.mark.parametrize("item, cyc", [(ALL[0], "412"), (ALL[1], "413"), (ALL[2], "408"), (ALL[3], "409"), (ALL[4], "419"), (ALL[6], "417")])
def test_heidenhain_parameter_order(item, cyc):
    import re

    blk = PR.kl_cycle({**item, "wcs": 55}, R, 50.0, postproc.num, lambda s: s if s.startswith("-") else "+" + s)
    assert blk[0].startswith(f"TCH PROBE {cyc} ")
    qs = [int(re.match(r"\s*Q(\d+)=", x).group(1)) for x in blk[1:]]
    assert qs == KL_ORDER[cyc]
    vals = {int(m.group(1)): m.group(2) for m in (re.match(r"\s*Q(\d+)=(\S+)", x) for x in blk[1:])}
    assert vals[305] == "2"                                          # 工位 2 = 预设点表第 2 行
    if cyc in ("412", "413", "408"):
        assert vals[261] == f"{item['z'] + R:+.1f}"                   # Q261 是球心高度


# ---------------------------------------------------------------- 出程序与回读
@pytest.mark.parametrize("ctl", ["fanuc", "haas-mill", "mitsubishi-m800-mill", "mazak-smooth-mill", "knd-fi-mill", "syntec-mill",
                                 "siemens", "heidenhain"])
def test_release_reads_back_same_path(ctl):
    mach = _mach()
    prog = {"number": 1, "title": "t", "ops": [_probe_op(copy.deepcopy(ALL))]}
    g = post.post(prog, mach)
    rel = postproc.render(prog, mach, ctl, SIM_OK)
    back = postproc.to_fanuc(rel["text"], ctl, False, probes=postproc.probes_of(prog))
    assert cam._same_path(g, back, mach, iso=ctl not in ("siemens", "heidenhain"))
    assert "M03" not in rel["text"] and "M3\n" not in rel["text"] and "M08" not in rel["text"]    # 测头不开主轴、不开冷却
    if ctl not in ("siemens", "heidenhain"):
        assert "G65 P9832" in rel["text"] and "G65 P9833" in rel["text"] and "INSPECTION PLUS" in rel["text"]


def test_inspect_reads_back_fanuc_and_siemens():
    mach = _mach()
    items = [{**ALL[0], "action": "inspect", "tol": 0.02}, {**ALL[4], "action": "inspect", "tol": 0.05}]
    prog = {"number": 1, "title": "t", "ops": [_probe_op(items)]}
    g = post.post(prog, mach)
    for ctl in ("fanuc", "siemens"):
        rel = postproc.render(prog, mach, ctl, SIM_OK)
        assert cam._same_path(g, postproc.to_fanuc(rel["text"], ctl, False), mach)
    assert "H0.02" in postproc.render(prog, mach, "fanuc", SIM_OK)["text"]


@pytest.mark.parametrize("ctl", ["hnc", "okuma-osp-mill", "num-flexium", "fagor-8065"])
def test_unsupported_controls_refuse(ctl):
    prog = {"number": 1, "title": "t", "ops": [_probe_op([ALL[0]])]}
    with pytest.raises(postproc.ReleaseError, match="测头循环还没做"):
        postproc.render(prog, _mach(), ctl, SIM_OK)


def test_heidenhain_inspect_refuses():
    prog = {"number": 1, "title": "t", "ops": [_probe_op([{**ALL[0], "action": "inspect", "tol": 0.02}])]}
    with pytest.raises(postproc.ReleaseError, match="421"):
        postproc.render(prog, _mach(), "heidenhain", SIM_OK)


def test_post_without_g65_in_code_table_refuses(posts_dir):  # noqa: F811
    cid = posts_dir("noG65", codes={"g": ["00", "01", "17", "21", "28", "40", "43", "49", "54", "80", "90", "91", "94"], "m": ["06", "30"]})
    prog = {"number": 1, "title": "t", "ops": [_probe_op([ALL[0]])]}
    with pytest.raises(postproc.ReleaseError, match="G65"):
        postproc.render(prog, _mach(), cid, SIM_OK)


def test_readback_rejects_foreign_cycles():
    assert PR.sie_to_iso("CYCLE977(101,1,0,2,20,0,0,10,5,0,0,0,0,0)", (0, 0, 0), postproc.num) is None     # S_PRNUM 不是 1
    assert PR.sie_to_iso("CYCLE978(100,1,0,1,-50,7,5,1,1)", (0, 0, 0), postproc.num) is None              # S_FA 不是问渠写的
    with pytest.raises(PR.ProbeError):
        PR.kl_to_iso("414 PRESET OUTS. CORNER", {"305": 1, "303": 1}, R, str)


def test_parse_without_ball_reports_unknown():
    g = "T20 M06\nG54\nG00 X30. Y30.\nG43 Z50. H20\nG65 P9832\nG65 P9810 Z-10. F3000.\nG65 P9814 D20. S1\nG00 Z50.\nG65 P9833\nM30\n"
    ps = sim.parse(g, machines.get("BROTHER-S500XD2"))           # 外来程序（没有测头工序）：G65 照旧报未知，不展开
    assert any("G65 宏程序调用" in w["text"] for w in ps["warnings"])
    assert not any(mv.get("probe") for mv in ps["moves"])
    ps1 = sim.parse(g, {**machines.get("BROTHER-S500XD2"), "probe_balls": {7: BALL}})   # 有测头工序但这把刀的球径没给
    assert any("球径没给" in w["text"] for w in ps1["warnings"]) and not any(mv.get("touch") for mv in ps1["moves"])
    ps2 = sim.parse(g, _mach())
    assert sum(1 for mv in ps2["moves"] if mv.get("touch")) == 4
    assert not any(w["level"] == "error" for w in sim.machine_checks(ps2, _mach()))       # 测头不开主轴不报“主轴没转”


# ---------------------------------------------------------------- 仿真
def _hole_op():
    """Ø10 平底刀在 (50, 30) 铣一个 Ø20 深 15 的孔（刀心走半径 5 的圆）"""
    import math

    mv = [{"t": "rapid", "x": 50, "y": 30, "z": 5}, {"t": "feed", "x": 50, "y": 30, "z": -15, "f": 200}]
    for k in range(73):
        a = 2 * math.pi * k / 72
        mv.append({"t": "feed", "x": 50 + 5.05 * math.cos(a), "y": 30 + 5.05 * math.sin(a), "z": -15, "f": 400})
    mv.append({"t": "rapid", "x": 50 + 5.05, "y": 30, "z": 50})
    return {"title": "铣孔", "tool": {"n": 1, "d": 10.0, "kind": "endmill"}, "spindle": {"rpm": 3000}, "safe": 50.0, "moves": mv}


def _run(ops, post_id=None):
    s = {"mode": "program", "machine": "EX-VMC", "program": {"number": 1, "title": "t", "ops": ops},
         "stock": {"box": [0, 0, 100, 60], "height": 40}, "machine_sim": {**posttrial.MSIM_MILL,
                                                                        "tools": {**posttrial.MSIM_MILL["tools"],
                                                                                  "20": {"tool": "PR6", "length_mm": 100}}}}
    if post_id:
        s["post"] = post_id
    return cam.run(s)["data"]["programs"][0]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def test_probe_into_unmachined_stock_is_error():
    p = _run([_probe_op([{"kind": "bore", "x": 50, "y": 30, "z": -10, "d": 20}])])
    assert any("测头碰到工件" in t for t in _errs(p))


def test_probe_after_machining_passes_and_releases():
    p = _run([_hole_op(), _probe_op([{"kind": "bore", "x": 50, "y": 30, "z": -10, "d": 20}])], post_id="fanuc")
    assert not any("测头" in t for t in _errs(p)), _errs(p)
    assert p["release"] and "G65 P9814 D20.0 S1" in p["release"]["text"]


def test_probe_does_not_cut():
    import numpy as np

    m = {**machines.get("EX-VMC"), "probe_balls": {20: BALL}}
    tools = {1: {"kind": "endmill", "d": 10.0}, 20: {"kind": "probe", "d": BALL}}
    hs = []
    for ops in ([_hole_op()], [_hole_op(), _probe_op([{"kind": "bore", "x": 50, "y": 30, "z": -10, "d": 20}])]):
        ps = sim.parse(post.post({"number": 1, "title": "t", "ops": ops}, m), m)
        r = sim.simulate_mill(ps, {"box": (0, 0, 100, 60), "top": 0, "height": 40}, tools)
        assert not r["issues"]
        hs.append(r["H"])
    assert np.array_equal(hs[0], hs[1])                               # 测头走过，高度图一格不变


def test_program_rejects_probe_misuse():
    def msgs(ops):
        s = {"mode": "program", "machine": "EX-VMC", "program": {"number": 1, "title": "t", "ops": ops},
             "stock": {"box": [0, 0, 100, 60], "height": 40}}
        r = cam.run(s)
        assert r["status"] == "failed"
        return " ".join(r["messages"])

    op = _probe_op([ALL[0]])
    op["tool"]["kind"] = "endmill"
    assert "要是测头" in msgs([op])
    cut = _hole_op()
    cut["tool"]["kind"] = "probe"
    assert "测头不能切削" in msgs([cut])
    assert "放不下" in msgs([_probe_op([{"kind": "bore", "x": 50, "y": 30, "z": -10, "d": 7}])])


# ---------------------------------------------------------------- FreeCAD
def _probe_lib(tmp_path):
    import json
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "analysis/cam/tools_example.json"
    lib = json.loads(src.read_text(encoding="utf-8"))
    assert any(t["kind"] == "probe" for t in lib["tools"])
    p = tmp_path / "tools.json"
    p.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _block_job(doc):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    box = Part.makeBox(100, 60, 30)
    hole = Part.makeCylinder(10, 20, App.Vector(30, 30, 10))
    slot = Part.makeBox(16, 30, 10, App.Vector(62, 15, 20))
    shape = box.cut(hole).cut(slot)
    part = doc.addObject("Part::Feature", "Part")
    part.Shape = shape
    doc.recompute()
    job = CO.new_job(doc, part, "mill")
    return job, part


def top_face(part):
    return _face(part, lambda f: type(f.Surface).__name__ == "Plane" and abs(f.BoundBox.ZMin - 30) < 1e-9 and abs(f.BoundBox.ZMax - 30) < 1e-9)


def _face(part, pred):
    for i, f in enumerate(part.Shape.Faces):
        if pred(f):
            return f"Face{i + 1}"
    raise AssertionError("face not found")


@pytest.mark.freecad
def test_fc_probe_items_from_faces():
    import FreeCAD as App

    from freecad_addon.fc import cam_fc

    doc = App.newDocument("pr0245a")
    try:
        _job, part = _block_job(doc)
        cyl = _face(part, lambda f: type(f.Surface).__name__ == "Cylinder")
        it = cam_fc.probe_items(part.Shape, [cyl], BALL)[0]
        assert it["kind"] == "bore" and abs(it["d"] - 20) < 1e-9 and abs(it["x"] - 30) < 1e-9 and abs(it["y"] - 30) < 1e-9
        assert abs(it["z"] - (-10.0 - R)) < 1e-9                     # 孔 Z10–30 → 程序 −20–0，球心在中间 −10，Z 写刀尖
        lo = _face(part, lambda f: type(f.Surface).__name__ == "Plane" and abs(f.BoundBox.XMin - 62) < 1e-9 and f.BoundBox.XMax - f.BoundBox.XMin < 1e-9)
        hi = _face(part, lambda f: type(f.Surface).__name__ == "Plane" and abs(f.BoundBox.XMin - 78) < 1e-9 and f.BoundBox.XMax - f.BoundBox.XMin < 1e-9)
        sl = cam_fc.probe_items(part.Shape, [lo, hi], BALL)[0]
        assert sl["kind"] == "pocket" and sl["axis"] == "x" and abs(sl["w"] - 16) < 1e-9 and abs(sl["x"] - 70) < 1e-9
        xp = _face(part, lambda f: type(f.Surface).__name__ == "Plane" and abs(f.BoundBox.XMin - 100) < 1e-9)
        sx = cam_fc.probe_items(part.Shape, [xp], BALL)[0]
        assert sx["kind"] == "surface" and sx["axis"] == "x" and sx["sign"] == -1 and abs(sx["x"] - 100) < 1e-9
        ex = _face(part, lambda f: type(f.Surface).__name__ == "Plane" and abs(f.BoundBox.XMin) < 1e-9 and f.BoundBox.XMax < 1e-9)
        assert cam_fc.probe_items(part.Shape, [ex, xp], BALL)[0]["kind"] == "web"          # 零件两端外侧面：凸台
        bot = _face(part, lambda f: type(f.Surface).__name__ == "Plane" and f.BoundBox.ZMax < 1e-9)
        with pytest.raises(cam_fc.CamFcError, match="朝下"):          # 底面朝下：测不到
            cam_fc.probe_items(part.Shape, [bot], BALL)
        with pytest.raises(cam_fc.CamFcError, match="平行"):          # 两个不平行的面
            cam_fc.probe_items(part.Shape, [lo, top_face(part)], BALL)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_fc_probe_op_calculates_and_releases(tmp_path):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("pr0245b")
    doc.UndoMode = 1
    try:
        job, part = _block_job(doc)
        job.ToolLibrary = _probe_lib(tmp_path)
        s = CO.setups(job)[0]
        cyl = _face(part, lambda f: type(f.Surface).__name__ == "Cylinder")
        op = CO.add_op(s, "probe", edges=[cyl])
        assert op.OpKind == "probe" and op.ToolId == "PR6" and op.ToolNumber == 30
        pd = CO._js(op, "ProbeData", {})
        assert pd["items"][0]["kind"] == "bore"
        assert CO._js(op, "Moves", [])                              # 显示用的测针路径
        with pytest.raises(CO.CamObjError):                          # 斜面 / 不认的选择整步撤回
            CO.add_op(s, "probe", edges=[])
        n_ops = len(CO.ops(s))
        op.ProbeAction, op.ProbeTol = "inspect", 0.0
        with pytest.raises(CO.CamObjError, match="公差"):
            CO.regenerate(op)
        op.ProbeAction = "set_wcs"
        CO.regenerate(op)
        assert len(CO.ops(s)) == n_ops
        assert CO.check_op(op) == []
        # 孔还没加工就测：测针下到毛坯里，报“测头碰到工件”
        r = CO.calculate(job)
        errs = [c["text"] for p in r["data"]["programs"] for c in p["checks"] if c["level"] == "error"]
        assert any("测头碰到工件" in t for t in errs), errs
        # 改测零件 +X 外侧面（毛坯本来就有这个面）：算完没有错误，确认后出程序有 G65 P9811
        xp = _face(part, lambda f: type(f.Surface).__name__ == "Plane" and abs(f.BoundBox.XMin - 100) < 1e-9)
        op.Geometry = [(part, [xp])]
        CO.regenerate(op)
        r = CO.calculate(job)
        errs = [c["text"] for p in r["data"]["programs"] for c in p["checks"] if c["level"] == "error"]
        assert not errs, errs
        job.Post = "fanuc"
        CO.confirm(op)
        r = CO.calculate(job)
        rel = r["data"]["programs"][0].get("release") or {}
        assert "G65 P9811 X100.0 S1" in (rel.get("text") or ""), [c["text"] for c in r["data"]["programs"][0]["checks"] if c["level"] == "error"]
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_fc_panel_probe_tab(tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("要图形界面")
    import FreeCAD as App
    import FreeCADGui

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    FreeCADGui.showMainWindow()
    doc = App.newDocument("pr0245c")
    try:
        job, part = _block_job(doc)
        job.ToolLibrary = _probe_lib(tmp_path)
        cyl = _face(part, lambda f: type(f.Surface).__name__ == "Cylinder")
        op = CO.add_op(CO.setups(job)[0], "probe", edges=[cyl])
        panel = P.OpPanel(op)
        names = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]
        assert "测量" in names and "切削参数" not in names
        assert "孔 Ø20" in panel.pr_what.text()
        panel.pr_action.setCurrentIndex(panel.pr_action.findData("inspect"))
        panel.pr_tol.setValue(0.0)
        assert not panel.apply()                                     # 只测量不填公差：应用失败
        panel.pr_tol.setValue(0.02)
        assert panel.apply()
        assert op.ProbeAction == "inspect" and abs(op.ProbeTol - 0.02) < 1e-12
        assert CO._js(op, "ProbeData", {})["items"][0]["tol"] == 0.02
        panel.pr_chars.setText("3")                                  # 气泡号：结果打印出来回传质量（ADR-0265 65d）
        assert panel.apply()
        assert op.ProbeChars == "3" and CO._js(op, "ProbeData", {})["items"][0]["char"] == "3"
    finally:
        App.closeDocument(doc.Name)


from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)


# ---------------------------------------------------------------- 测量结果打印回传质量（ADR-0265 65d）
def _printing_items():
    return [{**ALL[0], "action": "inspect", "tol": 0.02, "char": "3"}, {**ALL[4], "action": "inspect", "tol": 0.05, "char": "7A"},
            {**ALL[1], "action": "inspect", "tol": 0.02}]                       # 没写气泡号的不打印


@pytest.mark.parametrize("ctl", ["fanuc", "haas-mill", "mitsubishi-m800-mill", "mazak-smooth-mill", "knd-fi-mill", "syntec-mill"])
def test_print_words_and_char_tags_read_back(ctl):
    """手册第 7 章 O9811 / O9812 / O9814 的可选输入 W：第一个 W2.（新的一件），其余 W1.；前一行注释写气泡号；回读刀路不变"""
    from analysis.cam import quality_link as Q

    mach = _mach()
    prog = {"number": 1, "title": "t", "ops": [_probe_op(_printing_items())]}
    g = post.post(prog, mach)
    rel = postproc.render(prog, mach, ctl, SIM_OK)
    assert cam._same_path(g, postproc.to_fanuc(rel["text"], ctl, False, probes=postproc.probes_of(prog)), mach)
    ws = [ln for ln in rel["text"].splitlines() if " W1." in ln or " W2." in ln]
    assert len(ws) == 2 and ws[0].rstrip().endswith("W2.") and ws[1].rstrip().endswith("W1.")
    assert "O9730" in rel["text"]                                               # 程序头：要装打印宏
    plan = Q.print_plan(rel["text"])
    assert [(p["feature"], p["char"], p["what"], p["axis"]) for p in plan] == [(1, "3", "SIZE", None), (2, "7A", "POSN", "X")]
    assert "W1." not in post.post(prog, mach) and "(CHAR" not in post.post(prog, mach)   # 内部仿真程序不打印


def test_siemens_does_not_print_yet_and_bad_char_refused():
    mach = _mach()
    prog = {"number": 1, "title": "t", "ops": [_probe_op(_printing_items())]}
    txt = postproc.render(prog, mach, "siemens", SIM_OK)["text"]
    assert "(CHAR" not in txt and "W2" not in txt
    bad = {"number": 1, "title": "t", "ops": [_probe_op([{**ALL[0], "action": "inspect", "tol": 0.02, "char": "3 (x)"}])]}
    with pytest.raises(postproc.ReleaseError, match="气泡号"):
        postproc.render(bad, mach, "fanuc", SIM_OK)


def test_printing_program_runs_through_checks():
    """整条流水线（仿真、独立解释器核对）不因 W 与注释报错"""
    p = _run([_hole_op(), _probe_op([{"kind": "bore", "x": 50, "y": 30, "z": -10, "d": 20, "action": "inspect", "tol": 0.02,
                                      "char": "3"}])], post_id="fanuc")
    assert not _errs(p), _errs(p)
    assert p["release"] and "(CHAR 3)" in p["release"]["text"] and "W2." in p["release"]["text"]

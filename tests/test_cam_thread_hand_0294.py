"""左旋攻丝、左旋铣内螺纹、铣外螺纹（ADR-0294，对标清单 A8）。"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import klartext, post, postproc, posttrial, sim
from analysis.cam import paths as P
from analysis.cam import threads as TH
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict

ROOT = Path(__file__).resolve().parent.parent


def _prog(hand="L"):
    p = copy.deepcopy(posttrial.mill_program())
    for m in p["ops"][2]["moves"]:
        m["hand"] = hand
    return p


def _run(prog, post_id):
    r = cam.run({**posttrial.mill_job(post_id), "program": prog})
    return r["data"]["programs"][0]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def _ok(p):
    assert p["release"] is not None and not _errs(p), _errs(p)
    return p["release"]["text"]


def _helix(mv, cx, cy, rc):
    hel = [m for m in mv if m["t"] == "feed" and abs(math.hypot(m["x"] - cx, m["y"] - cy) - rc) < 1e-9]
    ang = np.unwrap(np.arctan2([m["y"] - cy for m in hel], [m["x"] - cx for m in hel]))
    zs = np.array([m["z"] for m in hel])
    return ang, zs


def _tangent_ok(mv, cx, cy):
    """切入、切出段与螺旋相切：相邻两段方向夹角都小于 seg_deg 的两倍（5° 一段）"""
    xy = [(m["x"], m["y"]) for m in mv if m["t"] == "feed"]
    for a, b, c in zip(xy, xy[1:], xy[2:], strict=False):
        u, v = (b[0] - a[0], b[1] - a[1]), (c[0] - b[0], c[1] - b[1])
        nu, nv = math.hypot(*u), math.hypot(*v)
        if nu < 1e-9 or nv < 1e-9:
            continue
        cos = (u[0] * v[0] + u[1] * v[1]) / (nu * nv)
        assert cos > math.cos(math.radians(10.01)), (a, b, c)


# ---- 左旋攻丝 ----

def test_tap_path_hand():
    mv = P.mill_tap([(0.0, 0.0, 0.0, -10.0)], 1.5, hand="L")
    assert mv[0]["text"] == "攻丝 P1.5（左旋）" and mv[1]["hand"] == "L"
    assert "hand" not in P.mill_tap([(0.0, 0.0, 0.0, -10.0)], 1.5)[1]
    with pytest.raises(P.CamError, match="旋向"):
        P.mill_tap([(0.0, 0.0, 0.0, -10.0)], 1.5, hand="X")


def test_sim_program_g74():
    """仿真程序写 M29 + G98 G74，F = 螺距 × 转速；仿真按 G74 进到底、按同螺距退回"""
    mach = cam.machines.get("EX-VMC")
    g = post.post(_prog(), mach)
    assert "G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F600.0" in g and "G84" not in g, g
    ps = sim.parse(g, mach)
    taps = [m for m in ps["moves"] if m.get("tap") is not None]
    assert taps and all(abs(m["tap"] - 1.5) < 1e-9 for m in taps)
    assert min(m["b"][2] for m in taps) == pytest.approx(-15.0)


@pytest.mark.parametrize("pid,want", [
    ("fanuc", ["M29 S400", "G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F600.0"]),
    ("haas-mill", ["G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F600.0"]),
    ("hnc", ["G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F600.0"]),
    ("mazak-smooth-mill", ["G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F1.5 S400"]),
    ("mitsubishi-m800-mill", ["G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F1.5 S400 ,R1"]),
    ("syntec-mill", ["G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F1.5 S400"]),
    ("knd-fi-mill", ["G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F1.5 S400"]),
    ("siemens", ["G331 Z-15.0 K-1.5 S400", "G332 Z3.0 K-1.5"]),
    ("heidenhain", ["Q239=-1.5 ;THREAD PITCH ~"]),
])
def test_left_tap_release_and_readback(pid, want):
    """各家左旋写法；正式程序出得来就说明回读（模板 G74、哈斯补 M29、207 负螺距、G331 负 K）与仿真刀路一致"""
    t = _ok(_run(_prog(), pid))
    lines = [x.strip() for x in t.splitlines()]
    for w in want:
        assert any(x.endswith(w) for x in lines), (w, [x for x in lines if "74" in x or "33" in x or "239" in x])
    assert not any("G84" in x for x in lines)
    if pid == "heidenhain":
        iso = postproc.to_fanuc(t, pid, False)
        assert "G74" in iso and "G84" not in iso, iso
    record_verdict((f"{pid} 左旋攻丝", f"{pid} left-hand tapping"), "pass", "pass")


@pytest.mark.parametrize("pid,name", [("okuma-osp-mill", "大隈"), ("fagor-8065", "发格"), ("num-flexium", "NUM")])
def test_left_tap_refused(pid, name):
    p = _run(_prog(), pid)
    assert p["release"] is None and any(f"{name}左旋攻丝" in e for e in _errs(p)), _errs(p)
    _ok(_run(_prog("R"), pid))                     # 右旋照出
    record_verdict((f"{pid} 左旋攻丝拒出", f"{pid} left-hand tapping refused"), "fail", "fail")


def test_klartext_207_negative_pitch():
    st = {"cyc": (207, {200: 2.0, 201: -18.0, 239: -1.5, 203: 1.0, 204: 4.0}), "z": 5.0, "rpm": 400.0}
    assert klartext._cycle(st) == ["M29 S400", "G98 G74 Z-17 R3 F600", "G80"]


def test_left_tap_template_readback_roundtrip():
    """攻丝模板左旋变体换回 FANUC 的 M29 / G98 G74 / G80"""
    from analysis.cam import postcfg

    tpl = json.loads((ROOT / "analysis" / "cam" / "posts" / "mazak-smooth-mill.json").read_text(encoding="utf-8"))["dialect"]["tap"]
    lines = [postcfg.fill_tap(t, {"x": "20.0", "y": "45.0", "z": "-15.0", "r": "3.0", "s": "400", "p": "1.5"}) for t in postcfg.left_tap(tpl)]
    assert lines[1] == "G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F1.5 S400"
    back = postcfg._undo_tap(lines, postcfg.left_tap(tpl), g="G74")
    assert back == ["M29 S400", "G98 G74 X20.0 Y45.0 Z-15.0 R3.0 F600", "G80"]


# ---- 铣螺纹：左旋内螺纹、外螺纹 ----

@pytest.mark.parametrize("hand,external,ccw,up", [("R", False, True, True), ("L", False, True, False),
                                                    ("R", True, False, False), ("L", True, False, True)])
def test_thread_mill_direction(hand, external, ccw, up):
    """内螺纹逆时针、外螺纹顺时针（都是 M3 顺铣）；右旋内 / 左旋外往上，左旋内 / 右旋外往下；每圈一个螺距、圈数相同"""
    mv = P.mill_thread([(30.0, 30.0, 0.0, -15.0)], 10.0, 1.5, 6.0, 120.0, hand=hand, external=external)
    rc = (TH.mill_center_radius_ext if external else TH.mill_center_radius)(10.0, 1.5, 6.0)["rc"]
    ang, zs = _helix(mv, 30.0, 30.0, rc)
    d_ang = np.diff(ang)
    assert np.all(d_ang > 0) if ccw else np.all(d_ang < 0)
    rise = np.polyfit(ang, zs, 1)[0] * 2 * math.pi           # 每转一圈（按转角正方向）升多少
    turns = abs(ang[-1] - ang[0]) / (2 * math.pi)
    assert turns == pytest.approx(11, abs=0.05)
    dz = zs[-1] - zs[0]
    assert (dz > 0) == up and abs(dz) == pytest.approx(11 * 1.5, abs=1.5 / 72 + 1e-9)
    # 逆时针往上 / 顺时针往下 = 右旋螺旋线：rise 按转角计，右旋为正
    assert (rise > 0) == (hand == "R") and abs(rise) == pytest.approx(1.5)
    feeds = [m for m in mv if m["t"] == "feed"]
    assert min(m["z"] for m in feeds) == pytest.approx(-15.0)
    assert max(m["z"] for m in feeds) == pytest.approx(-15.0 + 1.5 / 2 + 11 * 1.5)
    _tangent_ok([m for m in mv if m["t"] == "feed"][1:], 30.0, 30.0)
    if external:
        start = next(m for m in mv if m["t"] == "rapid")
        assert math.hypot(start["x"] - 30, start["y"] - 30) >= 10.0 / 2 + 6.0 / 2 + 1.0 - 1e-9   # 下刀点在大径 + 刀半径外 1 mm
        assert min(math.hypot(m["x"] - 30, m["y"] - 30) for m in mv if "x" in m) >= rc - 1e-9          # 刀心不进刀心圆以内
    lr = "左旋" if hand == "L" else "右旋"
    assert ("左旋" in mv[0]["text"]) == (hand == "L") and ("外螺纹" if external else "内螺纹") in mv[0]["text"]
    record((f"铣螺纹螺旋每圈（{lr}{'外' if external else '内'}，M10×1.5）",
            f"thread milling rise per turn ({hand}H {'external' if external else 'internal'}, M10×1.5)"),
           abs(rise), 1.5, tol=1e-9, rel=False, unit="mm", formula="Δz = P / 圈")


def _groove_width(d, pitch, dt, rc):
    """扫掠数值积分：齿形（60°，中径线在齿顶往里 3H/8，中径线处半宽 P/4）沿刀心螺旋线扫过，螺纹中径圆上一点处的牙槽宽"""
    h = math.sqrt(3) / 2 * pitch
    r = d / 2 - 3 * h / 8
    rho_p = dt / 2 - 3 * h / 8
    th = np.linspace(-math.pi, math.pi, 400001)
    rho = np.sqrt(r * r + rc * rc - 2 * r * rc * np.cos(th))
    zt = pitch * th / (2 * math.pi)
    w = pitch / 4 + math.tan(math.radians(30)) * (rho_p - rho)
    ok = (rho <= dt / 2) & (w > 0)
    return float(np.max((zt + w)[ok]) - np.min((zt - w)[ok]))


@pytest.mark.parametrize("d,pitch,dt", [(10.0, 1.5, 6.0), (8.0, 1.25, 6.0), (20.0, 2.5, 12.0)])
def test_external_center_radius_against_sweep(d, pitch, dt):
    """外螺纹刀心半径：理想 rc0 = (d + d_t)/2 − 3H/4 扫出的牙槽在中径处比 P/2 宽；往外放 δr 后与 P/2 差 < 0.002 mm（内螺纹同理）"""
    ce = TH.mill_center_radius_ext(d, pitch, dt)
    ci = TH.mill_center_radius(d, pitch, dt)
    assert ce["rc0"] == pytest.approx((d + dt) / 2 - 3 * math.sqrt(3) / 8 * pitch)
    assert ce["rc"] > ce["rc0"] and ce["dr"] < 0
    w0, w1 = _groove_width(d, pitch, dt, ce["rc0"]), _groove_width(d, pitch, dt, ce["rc"])
    assert w0 - pitch / 2 > 0.005 and abs(w1 - pitch / 2) < 0.002
    assert abs(_groove_width(d, pitch, dt, ci["rc"]) - pitch / 2) < 0.002
    if (d, pitch, dt) == (10.0, 1.5, 6.0):
        record(("外螺纹铣牙槽宽（M10×1.5，Ø6，放 δr 后，中径处）", "external thread-mill groove width at pitch diameter (M10×1.5, Ø6, compensated)"),
               w1, pitch / 2, tol=0.002, rel=False, unit="mm", formula="扫掠包络数值积分，牙槽宽 = P/2")
    with pytest.raises(P.CamError, match="太小"):
        TH.mill_center_radius_ext(d, pitch, 1.2 * pitch)


def test_external_thread_program_sim_no_overcut():
    """外螺纹刀路进中间格式程序、仿真：螺纹铣刀按刚好扫到大径的圆柱去料，Ø10 螺柱不报过切"""
    from freecad_addon.fc import cam_fc

    mv = P.mill_thread([(50.0, 30.0, 0.0, -12.0)], 10.0, 1.5, 6.0, 120.0, external=True)
    core = cam_fc.thread_core_d("thread_ext", 6.0, {"d": 10.0, "pitch": 1.5})
    rc = TH.mill_center_radius_ext(10.0, 1.5, 6.0)["rc"]
    assert rc - core / 2 == pytest.approx(5.0)
    prog = {"number": 6002, "title": "外螺纹", "ops": [
        {"tool": {"n": 7, "d": 6.0, "kind": "thread_mill", "core_d": core}, "spindle": {"rpm": 3000}, "safe": 5.0, "title": "铣外螺纹",
         "moves": mv}]}
    g = post.post(prog, cam.machines.get("EX-VMC"))
    ps = sim.parse(g, cam.machines.get("EX-VMC"))
    assert not [w for w in ps["warnings"] if w["level"] == "error"]


@pytest.mark.freecad
def test_freecad_external_thread_and_left_tap():
    """FreeCAD：底板上 Ø10 × 12 的螺柱推测 M10×1.5 外螺纹，起草出铣外螺纹（刀路在螺柱外）；左旋攻丝出 G74"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc, cam_fc

    shape = Part.makeBox(100, 60, 10).fuse(Part.makeCylinder(5.0, 12.0, FreeCAD.Vector(50, 30, 10))).removeSplitter()
    bs = cam_doc.mill_bosses(shape)
    assert len(bs) == 1 and bs[0]["thread"] == {"d": 10.0, "pitch": 1.5, "guess": True}
    assert (bs[0]["x"], bs[0]["y"], bs[0]["z_top"], bs[0]["z_bottom"]) == (50.0, 30.0, 22.0, 10.0)
    lib = copy.deepcopy(TL.load())
    lib["tools"].append({"id": "TM6", "number": 36, "kind": "thread_mill", "diameter_mm": 6.0, "flutes": 3, "thread_angle_deg": 60,
                         "source": {"kind": "example", "ref": "测试"}})
    pl = cam_doc.mill_plan(shape, lib, "P", pocket=False, profile=False, drill=False, holes=False, chamfer=False, spot=False,
                           ream=False, thread_ext=True)
    sp = [o for o in pl["ops"] if o["type"] == "thread_ext"]
    assert len(sp) == 1 and sp[0]["holes"] == [(50.0, 30.0, 0.0, -12.0)] and sp[0]["pitch"] == 1.5
    prog, _st = cam_fc.program(shape, [{**sp[0], "hand": "L"}])
    mv = prog["ops"][0]["moves"]
    assert min(math.hypot(m["x"] - 50, m["y"] - 30) for m in mv if "x" in m) > 5.0
    assert "左旋" in mv[0]["text"]
    tp = {"type": "tap", "tool": {"id": "T10", "kind": "tap", "diameter_mm": 10.0, "pitch_mm": 1.5}, "number": 5, "rpm": 400,
          "holes": [(20.0, 45.0, 0.0, -15.0)], "d": 10.0, "pitch": 1.5, "hand": "L", "feed_mm_min": 0.0}
    g = post.post({"number": 1, "title": "t", "ops": [{"tool": cam_fc.sim_tool(tp["tool"], 5), "spindle": {"rpm": 400}, "safe": 5.0,
                                                       "title": "攻丝", "moves": cam_fc.own_moves(tp)}]}, cam.machines.get("EX-VMC"))
    assert "G98 G74" in g, g


@pytest.mark.freecad
def test_freecad_workbench_thread_ext_and_left_tap():
    """CAM 工作台：带 Ø10 螺柱和 M10 底孔的板，“新建工序 → 铣外螺纹”推测 M10×1.5；攻丝工序旋向改左旋，算出的正式程序是 G74，
    铣外螺纹刀路是顺时针、全程在螺柱外"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    V = App.Vector
    shape = Part.makeBox(100, 60, 10).cut(Part.makeCylinder(4.25, 10, V(20, 20, 0)))
    shape = shape.fuse(Part.makeCylinder(5.0, 12.0, V(60, 30, 10))).removeSplitter()
    doc = App.newDocument("camthread")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        assert "drill" in [o.OpKind for o in CO.ops(s)]       # 底孔先钻（攻丝核对底孔钻到位）；外轮廓等别的工序不要（薄板外轮廓碰钳口，与本题无关）
        for o in list(CO.ops(s)):
            if o.OpKind != "drill":
                doc.removeObject(o.Name)
        te = CO.add_op(s, "thread_ext")
        assert te.ToolId == "TM6" and "推测" in te.Reason and json.loads(te.HoleData)["pitch"] == pytest.approx(1.5)
        assert te.ThreadHand == "right"
        tp = CO.add_op(s, "tap")
        tp.ThreadHand = "left"
        CO.regenerate(tp)
        assert any(x.get("hand") == "L" for x in json.loads(tp.Moves) if x["t"] == "tap")
        mv = [x for x in json.loads(te.Moves) if "x" in x]
        ang = np.unwrap([math.atan2(x["y"] - 30, x["x"] - 60) for x in mv if x["t"] == "feed"])
        assert ang[-1] < ang[0] and min(math.hypot(x["x"] - 60, x["y"] - 30) for x in mv) > 5.0
        job.ToolLengths = json.dumps({k: 130 for k in {o.ToolId for o in CO.ops(s)}})
        for o in CO.ops(s):
            CO.confirm(o)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert not errs, errs
        t = p["release"]["text"]
        assert "G98 G74" in t and "G84" not in t, t
    finally:
        App.closeDocument(doc.Name)

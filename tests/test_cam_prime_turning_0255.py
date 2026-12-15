"""ADR-0255 高效车削：全向反向纵车（从轴肩切入、往 +Z 车出，进给按切屑变薄 f = hex ÷ sin κ）、变切深分散沟槽磨损"""
import functools
import itertools
import math
import re

import pytest

from analysis import cam
from analysis.cam import paths as P

# 一型阶梯轴：左 Ø40×30、中 Ø30×40、右 Ø24×30（右端第一次装夹车 Ø24、Ø30 两段和 Ø40 的一部分）
SHAFT = {"mode": "turn", "machine": "EX-LATHE", "segments": [[40, 30], [30, 40], [24, 30]], "chamfer_mm": 1,
         "machine_sim": {"tools": {str(i): {"tool": "TR-CNMG"} for i in range(1, 7)}}}
# 二型（有凹槽）：从左端量 t 的轮廓 Ø36×10 → Ø24 凹槽 → Ø30 右端
LT2 = {"mode": "turn", "machine": "EX-LATHE", "stock_d_mm": 40,
       "profile": [[0, 36], [10, 36], [10, 24], [20, 24], [20, 30], [35, 30]]}


@functools.cache
def _run(**rough):
    return cam.run({**SHAFT, "cut": {"rough": dict(rough)}})


def _first(r):
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def _rough_block(g):
    lines = g.splitlines()
    a = next(i for i, ln in enumerate(lines) if ln.startswith("(粗车)"))
    b = next(i for i, ln in enumerate(lines) if ln.startswith("(精车)"))
    return lines[a:b]


# ---------------------------------------------------------------- 标准题：切屑厚度公式（山特维克车削公式 h_ex = f_n × sin κ_r）
def test_prime_feed_formula():
    f, note = P.prime_feed(30.0, hex_mm=0.3)
    assert f == pytest.approx(0.6) and "0.3 ÷ sin 30°" in note       # sin 30° = 0.5：同样的切屑厚度进给是 90° 的 2 倍
    f2, _ = P.prime_feed(45.0, hex_mm=0.2)
    assert f2 == pytest.approx(0.2 / math.sin(math.radians(45)))
    f3, note3 = P.prime_feed(25.0, f=0.4)
    assert f3 == 0.4 and f"{0.4 * math.sin(math.radians(25)):.4g}" in note3
    for bad in (0, 90, 120, None, True):
        with pytest.raises(P.CamError):
            P.prime_feed(bad, hex_mm=0.3)


def test_turn_prime_moves():
    """每层：在这层车到的左端上方进给切入，再沿 +Z 进给车出端面以外；最后沿轮廓一刀用切入进给"""
    prof = [(0.0, 24.0), (-30.0, 24.0), (-30.0, 30.0), (-70.0, 30.0), (-70.0, 40.0), (-90.0, 40.0)]
    mv = P.turn_prime(prof, 44.0, 2.5, 0.6, 30.0, allow_r=0.5, allow_z=0.1, clear=2.0, retract=0.5)
    feeds = [m for m in mv if m["t"] == "feed"]
    fp = 0.6 * math.sin(math.radians(30))
    plunges = [(a, b) for a, b in itertools.pairwise(mv) if a["t"] == "rapid" and b["t"] == "feed" and b["f"] == pytest.approx(fp)
               and abs(a["z"] - b["z"]) < 1e-9 and b["x"] < a["x"]]
    outs = [m for m in feeds if m["f"] == pytest.approx(0.6)]
    assert outs and all(m["z"] == pytest.approx(2.0) for m in outs)    # 放大的 f 只用在往 +Z 车出那一刀
    assert len(plunges) == len(outs)
    tgt = P.with_allowance(prof, 0.5, 0.1)
    for _a, b in plunges:                                             # 切入点就是留余量轮廓碰到这层直径的地方
        assert b["z"] == pytest.approx(P.z_reach(tgt, b["x"] + 1e-6))
    depths = [(a["x"] - 1.0 - b["x"]) / 2 for a, b in plunges]        # 切入前在上一层 + 2×retract 处
    assert max(depths) <= 2.5 + 1e-9
    tail = mv[next(i for i, m in enumerate(mv) if m["t"] == "comment" and "沿留余量" in m["text"]):]
    assert all(m["f"] == pytest.approx(fp) for m in tail if m["t"] == "feed")


def test_turn_prime_type2_refused():
    prof = [(0.0, 30.0), (-20.0, 30.0), (-20.0, 24.0), (-40.0, 24.0), (-40.0, 40.0), (-60.0, 40.0)]
    with pytest.raises(P.CamError, match="只做一型轮廓"):
        P.turn_prime(prof, 44.0, 2.0, 0.5, 30.0)


def test_ap_vary_layers():
    """变切深：各层直径差轮流 2×ap、2×ap×(1−v)"""
    prof = [(0.0, 20.0), (-50.0, 20.0)]
    mv = P.turn_rough(prof, 44.0, 2.0, 0.3, allow_r=0.0, allow_z=0.0, profile_pass=False, ap_vary=0.25)
    ds = [a["x"] for a, b in itertools.pairwise(mv) if a["t"] == "rapid" and b["t"] == "feed" and b["x"] == a["x"]]
    steps = [round((a - b) / 2, 6) for a, b in zip([44.0, *ds], ds, strict=False)]
    assert steps[:4] == [2.0, 1.5, 2.0, 1.5] and steps[-1] <= 2.0
    with pytest.raises(P.CamError, match="0 ~ 0.5"):
        P.turn_rough(prof, 44.0, 2.0, 0.3, ap_vary=0.6)
    same = P.turn_rough(prof, 44.0, 2.0, 0.3)
    assert same == P.turn_rough(prof, 44.0, 2.0, 0.3, ap_vary=0.0)


# ---------------------------------------------------------------- 整个流程
def test_prime_program_and_sim():
    """反向纵车出的程序：仿真车得干净、没有过切；进给 0.6 写进程序；按同一切屑厚度比常规分层（f 0.3）节拍短"""
    base = _first(_run())
    p = _first(_run(strategy="prime", kappa_deg=30, hex=0.3))
    assert p["sim"]["under_mm"] == 0.0 and p["sim"]["dev_min_mm"] > -0.01
    assert not [c for c in p["checks"] if c["level"] == "error"]
    blk = _rough_block(p["gcode"])
    assert any("全向反向纵车" in ln and "0.3 ÷ sin 30° = 0.6" in ln for ln in blk)
    assert any(re.search(r"\bF0\.6\b", ln) for ln in blk)
    face = blk[next(i for i, ln in enumerate(blk) if "车端面" in ln):next(i for i, ln in enumerate(blk) if "全向" in ln)]
    assert not any(re.search(r"\bF0\.6\b", ln) for ln in face)        # 车端面不用放大的 f
    assert p["time"]["total_s"] < base["time"]["total_s"]
    assert p["gcode"].split("(精车)")[1] == base["gcode"].split("(精车)")[1]   # 精车不受影响


def test_prime_power_uses_kappa_and_feed(monkeypatch):
    """功率按 +Z 那一刀：f = 0.6、ap = 设定 2.5、κ = 30°（Kienzle：h = f·sin κ）；示例车床补一个主电机功率（只为算这一项）"""
    from analysis.cam import machines, power

    m = {**machines.get("EX-LATHE"), "power_kw": 11.0}
    monkeypatch.setattr(machines, "get", lambda _id: m)
    r = cam.run({**SHAFT, "kienzle": "C45E", "cut": {"rough": {"strategy": "prime", "kappa_deg": 30, "hex": 0.3}}})
    p = _first(r)
    row = next(x for x in p["power"]["items"] if x["name"] == "粗车")
    assert row["kr_deg"] == 30.0
    k11, mc = p["power"]["kc11_mpa"], p["power"]["mc"]
    want = power._kw(k11, mc, "turn", {"vc": 120.0, "f": 0.6, "ap": 2.5, "d": 44.0, "kr_deg": 30.0})
    assert row["cut_kw"] == pytest.approx(round(want, 4))


@pytest.mark.parametrize("rough, msg", [
    ({"strategy": "prime"}, "要写 kappa_deg"),
    ({"strategy": "dynamic"}, "只能是 layers"),
    ({"strategy": "prime", "kappa_deg": 30, "cycles": True}, "G71 固定循环"),
    ({"ap_vary": 0.2, "cycles": True}, "按固定切深分层"),
    ({"strategy": "prime", "kappa_deg": 95}, "0 ~ 90°"),
])
def test_setup_errors(rough, msg):
    r = cam.run({**SHAFT, "cut": {"rough": rough}})
    assert r["status"] != "ok" and any(msg in m for m in r["messages"]), r["messages"]


def test_prime_type2_setup_error():
    r = cam.run({**LT2, "cut": {"rough": {"strategy": "prime", "kappa_deg": 30, "f": 0.4}}})
    assert r["status"] != "ok" and any("只做一型轮廓" in m for m in r["messages"]), r["messages"]


def test_default_unchanged_and_ap_vary_program():
    """不写 strategy / ap_vary 程序不变；写了 ap_vary 仍车得干净"""
    assert _first(_run(strategy="layers"))["gcode"] == _first(_run())["gcode"]
    p = _first(_run(ap_vary=0.3))
    assert p["sim"]["under_mm"] == 0.0 and any("变切深" in ln for ln in _rough_block(p["gcode"]))


@pytest.mark.freecad
def test_workbench_rough_properties():
    """工作台：粗车工序填 TurnStrategy = prime、KappaPrime、Hex、ApVary 后切削参数带上对应项"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("prime0255")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = Part.makeCylinder(15, 40).fuse(Part.makeCylinder(20, 60, App.Vector(0, 0, 40)))
        doc.recompute()
        job = CO.new_job(doc, m, "turn")
        CO.draft(job)
        op = next(o for s in CO.setups(job) for o in CO.ops(s) if o.OpKind == "rough")
        c0 = CO._turn_cut(job, op)
        assert not {"strategy", "kappa_deg", "hex", "ap_vary"} & set(c0)
        op.TurnStrategy, op.KappaPrime, op.Hex, op.ApVary = "prime", 30.0, 0.3, 0.2
        c = CO._turn_cut(job, op)
        assert c["strategy"] == "prime" and c["kappa_deg"] == 30.0 and c["hex"] == 0.3 and c["ap_vary"] == 0.2
    finally:
        App.closeDocument(doc.Name)

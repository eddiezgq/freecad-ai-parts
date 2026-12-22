"""钻孔全套（ADR-0288，对标清单 A7）：点钻、铰孔 G85、精镗 G86 / G76，铰孔路线自动排（点钻 → 小一号钻头 → 铰刀）。"""

from __future__ import annotations

import copy
import math

import pytest

from analysis import cam
from analysis.cam import paths as P
from analysis.cam import post, postproc, posttrial, sim
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict


def test_ream_predrill_allowance():
    """铰前钻头：余量（直径上）在推荐范围 × 0.5 ~ × 1.5 的窗口里、离推荐中值最近（Alvord-Polk 滑动标尺）"""
    assert P.ream_stock(10.0) == pytest.approx((0.305, 0.381))
    assert P.ream_predrill(10.0, [9.0, 9.5, 9.7, 9.8]) == 9.7            # 余量 0.3，中值 0.343
    assert P.ream_predrill(6.0, [5.5, 5.8, 5.9]) == 5.8                 # 窗口 0.10 ~ 0.38
    assert P.ream_predrill(20.0, [19.0, 19.5, 19.8]) == 19.5
    assert P.ream_predrill(10.0, [8.5, 9.9]) is None                    # 余量 1.5 太多、0.1 太少
    record(("铰 Ø10 的铰前钻头直径", "Pre-ream drill diameter for a Ø10 hole"), P.ream_predrill(10.0, [9.0, 9.5, 9.7, 9.8]), 9.7,
           tol=1e-9, rel=False, unit="mm", formula="余量 0.305 ~ 0.381 的中值 0.343 最近")


def _prog(cycle, shift=0.0):
    p = copy.deepcopy(posttrial.mill_program())
    p["ops"] = [o for o in p["ops"] if o["title"] != "攻丝"]
    holes = [(20.0, 45.0, 0.0, -20.0), (80.0, 45.0, 0.0, -20.0)]
    if cycle == "ream":
        p["ops"][1]["moves"] = P.mill_ream(holes, 120.0)
    else:
        p["ops"][1]["moves"] = P.mill_fine_bore(holes, 120.0, cycle, shift)
    return p


def _run(prog, post_id):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": posttrial.MSIM_MILL, "post": post_id})
    return r["data"]["programs"][0]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def test_sim_program_g85_g86_g76():
    """仿真程序：铰孔 G85（进给退出）、G86（快退）、G76 Q = 偏移量；sim 展开退刀方式，G76 报偏移方向未知"""
    mach = cam.machines.get("EX-VMC")
    g = post.post(_prog("ream"), mach)
    assert "G98 G85 X20.0 Y45.0 Z-20.0 R2.0 F120.0" in g
    ps = sim.parse(g, mach)
    hole = [m for m in ps["moves"] if m.get("cycle") and abs(m["b"][0] - 20) < 1e-9]
    assert [(m["t"], m["b"][2]) for m in hole[-3:]] == [("feed", -20.0), ("feed", 2.0), ("rapid", 5.0)]
    g = post.post(_prog("stop"), mach)
    assert "G98 G86 X20.0 Y45.0 Z-20.0 R2.0 F120.0" in g
    hole = [m for m in sim.parse(g, mach)["moves"] if m.get("cycle") and abs(m["b"][0] - 20) < 1e-9]
    assert [(m["t"], m["b"][2]) for m in hole[-2:]] == [("feed", -20.0), ("rapid", 5.0)]
    g = post.post(_prog("orient", 0.15), mach)
    assert "G98 G76 X20.0 Y45.0 Z-20.0 R2.0 Q0.15 F120.0" in g
    ps = sim.parse(g, mach)
    hole = [m for m in ps["moves"] if m.get("cycle") and abs(m["b"][0] - 20) < 1e-9]
    assert [(m["t"], m["b"][2]) for m in hole[-2:]] == [("feed", -20.0), ("rapid", 5.0)]     # Q 不当成啄钻
    assert any("G76 精镗" in w["text"] and w["level"] == "unknown" for w in ps["warnings"])
    record_verdict(("G76 精镗偏移方向（由机床参数定）", "G76 fine-boring shift direction (set by a CNC parameter)"), "unknown", "unknown")


def test_fine_bore_needs_shift():
    with pytest.raises(P.CamError, match="偏移量"):
        P.mill_fine_bore([(0, 0, 0, -5)], 100.0, "orient", 0.0)
    with pytest.raises(P.CamError, match="不认识"):
        P.mill_fine_bore([(0, 0, 0, -5)], 100.0, "lift")


@pytest.mark.parametrize("cyc", [True, False])
def test_fanuc_release_ream_and_bore(posts_dir, cyc):  # noqa: F811
    """FANUC：开钻孔循环写 G85 / G86 / G76 Q；关循环铰孔按 G01 进、G01 出展开，G86 / G76 拒出并说明"""
    posts_dir("f-rb", family="fanuc", kinds=("mill",), cycles={"drill": cyc})
    p = _run(_prog("ream"), "f-rb")
    assert p["release"] is not None, _errs(p)
    t = p["release"]["text"]
    assert ("G85" in t) == cyc
    if not cyc:
        assert "G01 Z-20.0 F120.0\nZ2.0\nG00 Z5.0" in t, t           # 进给到底、进给退回 R 平面、快退
    for mode, g in (("stop", "G86"), ("orient", "G76")):
        p = _run(_prog(mode, 0.1), "f-rb")
        if cyc:
            assert p["release"] is not None, _errs(p)
            assert g in p["release"]["text"]
        else:
            assert p["release"] is None and any(g in e and "cycles.drill" in e for e in _errs(p)), _errs(p)


@pytest.mark.parametrize("fam", ["siemens", "heidenhain"])
def test_siemens_heidenhain_ream_expanded_bore_refused(posts_dir, fam):  # noqa: F811
    """西门子、海德汉开了钻孔循环：铰孔不写成会快退的钻孔循环（CYCLE81 / CYCL DEF 200）。
    ADR-0289 起铰孔写成进给退出的 CYCLE85 / CYCL DEF 201（回读是 G85）；示例机床没写主轴定向角，G86 / G76 仍拒出（这里取代 ADR-0288 第 4 条该半句）"""
    posts_dir(f"{fam[0]}-rb", family=fam, kinds=("mill",), cycles={"drill": True})
    p = _run(_prog("ream"), f"{fam[0]}-rb")
    assert p["release"] is not None, _errs(p)
    t = p["release"]["text"]
    assert "CYCLE81" not in t and "CYCL DEF 200" not in t
    assert ("CYCLE85(" if fam == "siemens" else "CYCL DEF 201 REAMING") in t
    assert "G85" in postproc.to_fanuc(t, f"{fam[0]}-rb", False)
    p = _run(_prog("orient", 0.1), f"{fam[0]}-rb")
    assert p["release"] is None and any("G85" in e and "G76" in e for e in _errs(p)), _errs(p)


@pytest.mark.freecad
def test_plan_spot_predrill_ream():
    """铰孔路线（ADR-0288）：刀具库有 Ø10 铰刀、Ø9.7 钻头、90° 点钻刀，Ø10 通孔 + Ø10 平底盲孔：
    起草 = 点钻（锥口 Ø9.7）→ 钻 Ø9.7 → 铰 Ø10（G85），通孔铰出 1 mm、盲孔铰到孔底；铰孔待确认（模型不带公差）"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc, cam_fc

    V = FreeCAD.Vector
    shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(5.0, 20, V(30, 30, 0))).cut(Part.makeCylinder(5.0, 12, V(70, 30, 8)))
    shape = shape.removeSplitter()
    lib = copy.deepcopy(TL.load())
    src = {"kind": "example", "ref": "测试"}
    lib["tools"] += [{"id": "DR9.7", "number": 31, "kind": "drill", "diameter_mm": 9.7, "tip_angle_deg": 118.0, "source": src},
                     {"id": "CD10", "number": 32, "kind": "center_drill", "diameter_mm": 10.0, "tip_angle_deg": 90.0, "source": src},
                     {"id": "RM10", "number": 33, "kind": "reamer", "diameter_mm": 10.0, "source": src}]
    p = cam_doc.mill_plan(shape, lib, "P", pocket=False, profile=False, drill=True, holes=False, chamfer=False)
    assert [c["title"] for c in p["card"]] == ["点钻 Ø9.7", "钻孔 Ø9.7（铰 Ø10 前）", "铰孔 Ø10"], p["card"]
    assert p["card"][2]["status"] == "unknown" and "公差" in p["card"][2]["reason"]
    prog, _st = cam_fc.program(shape, p["ops"])
    dz = dict(zip(("spot", "drill", "ream"), (sorted(round(m["z"], 3) for m in o["moves"] if m["t"] == "drill") for o in prog["ops"]),
                  strict=True))
    tip = 4.85 / math.tan(math.radians(59.0))               # Ø9.7、118° 钻尖长 = 4.85 / tan 59°
    assert dz["spot"] == [-4.85, -4.85]               # 90° 锥口 Ø9.7 深 4.85
    assert dz["drill"] == pytest.approx([round(-20 - tip, 3), -12.0], abs=1e-3)
    assert dz["ream"] == [-21.0, -12.0]
    assert all(m.get("cycle") == "ream" for m in prog["ops"][2]["moves"] if m["t"] == "drill")
    g = post.post(prog, cam.machines.get("EX-VMC"))
    assert g.count("G85") == 2 and "Z-21.0" in g                 # 两个孔深不同：各起一段循环
    record(("铰孔路线：通孔铰到 Z", "Ream route: through-hole ream depth Z"), dz["ream"][0], -21.0, tol=1e-6, rel=False, unit="mm",
           formula="孔底 −20 − 铰出 1")
    with pytest.raises(cam_doc.CamDocError, match="没有调到这个直径的镗刀"):
        cam_doc.mill_plan(shape, lib, "P", pocket=False, profile=False, drill=False, holes=False, chamfer=False, spot=False, ream=False,
                          fine_bore=True)
    lib["tools"].append({"id": "BH10", "number": 34, "kind": "bore", "diameter_mm": 10.0, "source": src})
    fb = cam_doc.mill_plan(shape, lib, "P", pocket=False, profile=False, drill=False, holes=False, chamfer=False, spot=False, ream=False,
                           fine_bore=True)
    assert [c["title"] for c in fb["card"]] == ["精镗孔 Ø10"]
    prog, _st = cam_fc.program(shape, fb["ops"])
    g = post.post(prog, cam.machines.get("EX-VMC"))
    assert "G98 G76 X30.0 Y30.0 Z-21.0 R2.0 Q0.1" in g, g

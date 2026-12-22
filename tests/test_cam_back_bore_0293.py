"""背镗（ADR-0293，对标清单 A7）：FANUC 系 G87、海德汉 CYCL DEF 204，西门子 / 没开钻孔循环拒出；仿真不去底面的料、报未知。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import klartext, post, postproc, posttrial, sim
from analysis.cam import paths as P
from analysis.cam import rough3d as R3
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record_verdict

ROOT = Path(__file__).resolve().parent.parent
HOLES = [(20.0, 45.0, 0.0, -40.0), (80.0, 45.0, 0.0, -40.0)]   # 上表面 Z0、底面 Z-40 的通孔
BB = {"d": 16.0, "thru_d": 10.0, "depth": 5.0, "offset": 4.0, "edge": 10.0}


def _bb(dwell=0.0, **kw):
    a = {**BB, **kw}
    return P.mill_back_bore(HOLES, a["d"], a["thru_d"], a["depth"], a["offset"], a["edge"], 80.0, dwell=dwell)


def _prog(dwell=0.0):
    p = copy.deepcopy(posttrial.mill_program())
    p["ops"] = [o for o in p["ops"] if o["title"] != "攻丝"]
    p["ops"][1]["moves"] = _bb(dwell)
    return p


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """EX-VMC 副本（同 id，用户文件夹覆盖示例）：spindle 写不写定向角、让刀方向"""
    def put(angle=None, lift=None):
        m = json.loads((ROOT / "analysis" / "cam" / "machines" / "EX-VMC.json").read_text(encoding="utf-8"))
        if angle is not None:
            m["spindle"]["orient_angle_deg"] = angle
        if lift is not None:
            m["spindle"]["bore_lift_dir"] = lift
        d = tmp_path / "machines"
        d.mkdir(exist_ok=True)
        (d / "EX-VMC.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv("FAP_MACHINES_DIR", str(d))
        monkeypatch.setenv("FAP_MACHINES", str(tmp_path / "none.yaml"))
    return put


def _run(prog, post_id):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": posttrial.MSIM_MILL, "post": post_id})
    return r["data"]["programs"][0]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def _ok(p):
    assert p["release"] is not None and not _errs(p), _errs(p)
    return p["release"]["text"]


def test_path_heights_and_checks():
    """r = 底面 − 刀刃高度 − 2，z = 底面 + 沉孔深 − 刀刃高度；穿孔、尺寸、没填参数都拒算"""
    mv = _bb(0.5)
    assert mv[0]["text"] == "背镗 Ø16 深 5（G87）"
    m = mv[1]
    assert (m["cycle"], m["r"], m["z"], m["shift"], m["dwell_s"]) == ("back_bore", -52.0, -45.0, 4.0, 0.5)
    for kw, msg in (({"offset": 3.0}, "过不去"), ({"offset": 4.9}, "过不去"), ({"d": 9.0}, "比通孔"),
                    ({"depth": 40.0}, "材料厚度"), ({"offset": None}, "刀具样本"), ({"edge": 0.0}, "大于 0")):
        with pytest.raises(P.CamError, match=msg):
            _bb(**kw)
    with pytest.raises(P.CamError, match="负数"):
        _bb(-1.0)


def test_sim_program_g87_not_cut_and_unknown():
    """仿真程序写 G98 G87 … Q P F；仿真只在初始平面定位、不去料，报一条未知；G99 报错"""
    mach = cam.machines.get("EX-VMC")
    g = post.post(_prog(0.5), mach)
    assert "G98 G87 X20.0 Y45.0 Z-45.0 R-52.0 Q4.0 P500 F80.0" in g, g
    assert "G98 G87 X20.0 Y45.0 Z-45.0 R-52.0 Q4.0 F80.0" in post.post(_prog(), mach)
    ps = sim.parse(g, mach)
    hole = [m for m in ps["moves"] if m.get("cycle")]
    assert hole and all(abs(m["a"][2] - 5.0) < 1e-9 and abs(m["b"][2] - 5.0) < 1e-9 for m in hole)
    assert sum("G87 背镗" in w["text"] and w["level"] == "unknown" for w in ps["warnings"]) == 1
    assert ps["dwell_s"] >= 2 * (0.5 + 7.0 / 80.0 * 60.0) - 1e-6          # 往上进给 7 mm + 暂停按时间记
    bad = sim.parse(g.replace("G98 G87", "G99 G87"), mach)
    assert any(w["level"] == "error" and "G98" in w["text"] for w in bad["warnings"])


@pytest.mark.parametrize("cyc", [True, False])
def test_fanuc_release(posts_dir, cyc):  # noqa: F811
    """FANUC：开钻孔循环写 G87；关着拒出（背镗要主轴定向停、偏移，写不成直线）"""
    posts_dir("f-87", family="fanuc", kinds=("mill",), cycles={"drill": cyc})
    p = _run(_prog(0.5), "f-87")
    if cyc:
        t = _ok(p)
        assert "G98 G87 X20.0 Y45.0 Z-45.0 R-52.0 Q4.0 P500 F80.0" in t, t
        assert any("G87" in c["text"] and "刀刃高度" in c["text"] for c in p["checks"] if c["level"] == "warn")
    else:
        assert p["release"] is None and any("G87" in e and "cycles.drill" in e for e in _errs(p)), _errs(p)


def test_haas_code_table_refuses(posts_dir):  # noqa: F811
    """代码表里没有 G87 的（哈斯背镗是 G77）照代码表规则拒出"""
    cfg = json.loads((ROOT / "analysis" / "cam" / "posts" / "haas-mill.json").read_text(encoding="utf-8"))
    posts_dir("haas-87", family="fanuc", kinds=("mill",), cycles={"drill": True}, dialect=cfg["dialect"])
    p = _run(_prog(), "haas-87")
    assert p["release"] is None and any("G87" in e for e in _errs(p)), _errs(p)


def test_heidenhain_204_written_and_read_back(posts_dir, machine):  # noqa: F811
    """海德汉：CYCL DEF 204 的 Q 行按手册顺序，Q214 / Q336 读机床文件；klartext 回读换回 G98 G87"""
    machine(angle=90, lift="-X")
    posts_dir("h-87", family="heidenhain", kinds=("mill",), cycles={"drill": True})
    t = _ok(_run(_prog(0.5), "h-87"))
    want = ["CYCL DEF 204 BACK BORING ~", "Q200=+2.0 ;SET-UP CLEARANCE ~", "Q249=+5.0 ;DEPTH OF COUNTERBORE ~",
            "Q250=+40.0 ;MATERIAL THICKNESS ~", "Q251=+4.0 ;OFF-CENTER DISTANCE ~", "Q252=+10.0 ;TOOL EDGE HEIGHT ~",
            "Q253=+99999.0 ;F PRE-POSITIONING ~", "Q254=+80.0 ;F COUNTERBORING ~", "Q255=+0.5 ;DWELL TIME ~",
            "Q203=+0.0 ;SURFACE COORDINATE ~", "Q204=+5.0 ;2ND SET-UP CLEARANCE ~", "Q214=+1 ;DISENGAGING DIRECTN ~",
            "Q336=+90.0 ;ANGLE OF SPINDLE"]
    lines = [x.strip() for x in t.splitlines()]
    i = next(k for k, x in enumerate(lines) if x.endswith(want[0]))
    lines[i] = want[0]                                       # 前面带程序段号
    assert lines[i:i + len(want)] == want, lines[i:i + len(want)]
    iso = postproc.to_fanuc(t, "h-87", False)
    assert "G98 G87 Z-45 R-52 Q4 P500 F80" in iso, iso
    record_verdict(("海德汉背镗 CYCL DEF 204", "Heidenhain back boring CYCL DEF 204"), "pass", "pass")


def test_heidenhain_204_readback_only_our_parameters():
    st = {"cyc": None, "z": 5.0, "rpm": 1000.0}
    q = {200: 2.0, 249: 5.0, 250: 40.0, 251: 4.0, 252: 10.0, 253: 99999.0, 254: 80.0, 255: 0.0, 203: 0.0, 204: 5.0, 214: 1.0, 336: 90.0}
    st["cyc"] = (204, q)
    assert klartext._cycle(dict(st)) == ["G98 G87 Z-45 R-52 Q4 F80", "G80"]
    for k, v in ((253, 750.0), (214, 0.0), (336, 400.0), (249, -5.0)):
        st["cyc"] = (204, {**q, k: v})
        with pytest.raises(klartext.KlartextError, match="204"):
            klartext._cycle(dict(st))
    st["cyc"] = (204, q)
    with pytest.raises(klartext.KlartextError, match="G98"):
        klartext._cycle({**st, "z": 20.0})


@pytest.mark.parametrize("fam", ["siemens", "heidenhain"])
def test_refusals(posts_dir, machine, fam):  # noqa: F811
    """西门子没有背镗循环拒出；海德汉没写定向角 / 让刀方向拒出"""
    posts_dir(f"{fam[0]}-87", family=fam, kinds=("mill",), cycles={"drill": True})
    machine()
    p = _run(_prog(), f"{fam[0]}-87")
    want = "没有背镗" if fam == "siemens" else "orient_angle_deg"
    assert p["release"] is None and any(want in e for e in _errs(p)), _errs(p)
    if fam == "heidenhain":
        machine(angle=0)
        p = _run(_prog(), f"{fam[0]}-87")
        assert p["release"] is None and any("bore_lift_dir" in e for e in _errs(p)), _errs(p)
    record_verdict((f"{fam} 背镗拒出", f"{fam} back boring refused"), "fail", "fail")


def test_rest_stock_ignores_back_bore():
    """残料开粗算前面工序料顶时跳过背镗（去的是底面的料，从上往下看不到）"""
    g = R3.Grid(0.0, 0.0, 1.0, 100, 60)
    top0 = np.zeros((100, 60))
    spec = {"kind": "flat_endmill", "d": 16.0}
    after = R3.stock_top_after([(spec, _bb()[1:])], g, top0)
    assert np.array_equal(after, top0)


@pytest.mark.freecad
def test_freecad_detects_bottom_counterbore_and_plans():
    """FreeCAD：通孔 Ø10 底面带 Ø16 × 5 沉孔，认出 bcbore，起草出背镗工序；工序参数没填偏心距时拒算，填了出 G87"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc, cam_fc

    blk = Part.makeBox(100, 60, 30)
    shape = blk.cut(Part.makeCylinder(5.0, 30, FreeCAD.Vector(30, 30, 0))).cut(Part.makeCylinder(8.0, 5, FreeCAD.Vector(30, 30, 0)))
    shape = shape.removeSplitter()
    h = next(x for x in cam_doc.mill_holes(shape) if abs(x["x"] - 30) < 1e-6)
    assert h["through"] and h["bcbore"] == {"d": 16.0, "depth": 5.0, "z_under": 0.0}
    lib = copy.deepcopy(TL.load())
    lib["tools"].append({"id": "BB16", "number": 35, "kind": "bore", "diameter_mm": 16.0, "source": {"kind": "example", "ref": "测试"}})
    pl = cam_doc.mill_plan(shape, lib, "P", pocket=False, profile=False, drill=False, holes=False, chamfer=False, spot=False,
                           ream=False, back_bore=True)
    sp = [o for o in pl["ops"] if o["type"] == "back_bore"]
    assert len(sp) == 1 and sp[0]["holes"] == [(30.0, 30.0, 0.0, -30.0)] and (sp[0]["thru_d"], sp[0]["depth"]) == (10.0, 5.0)
    with pytest.raises(P.CamError, match="刀具样本"):
        cam_fc.program(shape, sp)
    prog, _st = cam_fc.program(shape, [{**sp[0], "offset_mm": 4.0, "edge_mm": 10.0}])
    g = post.post(prog, cam.machines.get("EX-VMC"))
    assert "G98 G87 X30.0 Y30.0 Z-35.0 R-42.0 Q4.0" in g, g

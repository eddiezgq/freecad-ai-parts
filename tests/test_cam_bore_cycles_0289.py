"""钻镗循环补全（ADR-0289，对标清单 A7）：G89、西门子 CYCLE82 / 85 / 86、海德汉 200（Q211）/ 201 / 202，
主轴定向角与让刀方向从机床文件读、没写就拒出。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import paths as P
from analysis.cam import post, postproc, posttrial, sim
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record_verdict

ROOT = Path(__file__).resolve().parent.parent
HOLES = [(20.0, 45.0, 0.0, -20.0), (80.0, 45.0, 0.0, -20.0)]


def _prog(kind, shift=0.1, dwell=0.0):
    p = copy.deepcopy(posttrial.mill_program())
    p["ops"] = [o for o in p["ops"] if o["title"] != "攻丝"]
    if kind == "ream":
        p["ops"][1]["moves"] = P.mill_ream(HOLES, 120.0)
    elif kind == "dwell":                                   # 一次钻到底 + 孔底暂停（G82）
        mv = P.mill_ream(HOLES, 120.0)
        for m in mv[1:]:
            m.pop("cycle")
            m["dwell_s"] = 0.5
        p["ops"][1]["moves"] = mv
    else:
        p["ops"][1]["moves"] = P.mill_fine_bore(HOLES, 120.0, kind, shift, dwell=dwell)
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


def test_g89_path_and_sim_program():
    """精镗进给退出 + 孔底暂停 → G89 P（毫秒）；暂停只配进给退出"""
    mv = P.mill_fine_bore(HOLES, 120.0, "feed", dwell=0.3)
    assert mv[0]["text"] == "精镗孔（G89）" and all(m["dwell_s"] == 0.3 for m in mv[1:])
    with pytest.raises(P.CamError, match="G89"):
        P.mill_fine_bore(HOLES, 120.0, "orient", 0.1, dwell=0.3)
    with pytest.raises(P.CamError, match="负数"):
        P.mill_fine_bore(HOLES, 120.0, "feed", dwell=-1)
    mach = cam.machines.get("EX-VMC")
    g = post.post(_prog("feed", dwell=0.3), mach)
    assert "G98 G89 X20.0 Y45.0 Z-20.0 R2.0 P300 F120.0" in g
    hole = [m for m in sim.parse(g, mach)["moves"] if m.get("cycle") and abs(m["b"][0] - 20) < 1e-9]
    assert [(m["t"], m["b"][2]) for m in hole[-3:]] == [("feed", -20.0), ("feed", 2.0), ("rapid", 5.0)]


@pytest.mark.parametrize("cyc", [True, False])
def test_fanuc_g89_release(posts_dir, cyc):  # noqa: F811
    """FANUC：开钻孔循环写 G89 P；关着拒出（同 G82，没有 G04 展开）"""
    posts_dir("f-89", family="fanuc", kinds=("mill",), cycles={"drill": cyc})
    p = _run(_prog("feed", dwell=0.3), "f-89")
    if cyc:
        assert "G98 G89 X20.0 Y45.0 Z-20.0 R2.0 P300 F120.0" in _ok(p)
    else:
        assert p["release"] is None and any("G89" in e and "cycles.drill" in e for e in _errs(p)), _errs(p)


def test_siemens_cycles_written_and_read_back(posts_dir, machine):  # noqa: F811
    """西门子：G82 → CYCLE82、G85 / G89 → CYCLE85（RFF = FFR）、G76 / G86 → CYCLE86（POSS、RPA / RPO 按机床文件），回读换回 ISO"""
    machine(angle=90, lift="+X")
    posts_dir("s-89", family="siemens", kinds=("mill",), cycles={"drill": True})
    want = {
        "dwell": ("CYCLE82(5.0,2.0,0,-20.0,,0.5,0,1,12)", "G82"),
        "ream": ("CYCLE85(5.0,2.0,0,-20.0,,0.0,120.0,120.0,0,1,12)", "G85"),
        "feed": ("CYCLE85(5.0,2.0,0,-20.0,,0.3,120.0,120.0,0,1,12)", "G89"),
        "orient": ("CYCLE86(5.0,2.0,0,-20.0,,0,3,0.1,0.0,0,90.0,0,1,12)", "G76"),
        "stop": ("CYCLE86(5.0,2.0,0,-20.0,,0,3,0.0,0.0,0,90.0,1,1,12)", "G86"),
    }
    for kind, (line, g) in want.items():
        t = _ok(_run(_prog(kind, dwell=0.3 if kind == "feed" else 0.0), "s-89"))
        assert line in t, (kind, t)
        iso = postproc.to_fanuc(t, "s-89", False)
        assert f"G98 {g} X20 Y45 Z-20 R2" in iso, (kind, iso)
    iso = postproc.to_fanuc(_ok(_run(_prog("orient", 0.15), "s-89")), "s-89", False)
    assert "Q0.15" in iso
    t = _ok(_run(_prog("feed", dwell=0.3), "s-89"))
    assert "P300" in postproc.to_fanuc(t, "s-89", False)


@pytest.mark.parametrize("lift,rpa,rpo,q214", [("-X", "-0.1", "0.0", 1), ("-Y", "0.0", "-0.1", 2), ("+Y", "0.0", "0.1", 4)])
def test_lift_directions(posts_dir, machine, lift, rpa, rpo, q214):  # noqa: F811
    machine(angle=180, lift=lift)
    posts_dir("s-dir", family="siemens", kinds=("mill",), cycles={"drill": True})
    posts_dir("h-dir", family="heidenhain", kinds=("mill",), cycles={"drill": True})
    assert f",0,3,{rpa},{rpo},0,180.0,0,1,12)" in _ok(_run(_prog("orient"), "s-dir"))
    assert f"Q214=+{q214} ;DISENGAGING DIRECTN" in _ok(_run(_prog("orient"), "h-dir"))


def test_heidenhain_cycles_written_and_read_back(posts_dir, machine):  # noqa: F811
    """海德汉：G82 → 200 Q211、G85 / G89 → 201、G76 → 202 Q214 / Q336 / Q357、G86 → 202 Q214 = 0；klartext 回读换回 ISO"""
    machine(angle=90, lift="+X")
    posts_dir("h-89", family="heidenhain", kinds=("mill",), cycles={"drill": True})
    t = _ok(_run(_prog("dwell"), "h-89"))
    assert "CYCL DEF 200 DRILLING" in t and "Q211=+0.5 ;DWELL TIME AT DEPTH" in t
    assert "G82" in postproc.to_fanuc(t, "h-89", False)
    t = _ok(_run(_prog("ream"), "h-89"))
    assert "CYCL DEF 201 REAMING" in t and "Q208=+120.0 ;RETRACTION FEED RATE" in t
    assert "G98 G85" in postproc.to_fanuc(t, "h-89", False)
    t = _ok(_run(_prog("feed", dwell=0.3), "h-89"))
    assert "Q211=+0.3" in t and "G89" in postproc.to_fanuc(t, "h-89", False)
    t = _ok(_run(_prog("orient", 0.15), "h-89"))
    for s in ("CYCL DEF 202 BORING", "Q208=+99999.0 ;RETRACTION FEED RATE", "Q214=+3 ;DISENGAGING DIRECTN",
              "Q336=+90.0 ;ANGLE OF SPINDLE", "Q357=+0.15 ;CLEARANCE TO SIDE"):
        assert s in t, (s, t)
    iso = postproc.to_fanuc(t, "h-89", False)
    assert "G76" in iso and "Q0.15" in iso
    t = _ok(_run(_prog("stop"), "h-89"))
    assert "Q214=+0 ;DISENGAGING DIRECTN" in t and "Q357" not in t
    assert "G86" in postproc.to_fanuc(t, "h-89", False)


@pytest.mark.parametrize("fam", ["siemens", "heidenhain"])
def test_bore_refused_without_machine_fields(posts_dir, machine, fam):  # noqa: F811
    """机床文件没写定向角（或 G76 没写让刀方向）：西门子 / 海德汉精镗循环拒出，说明去填哪一项；铰孔照出"""
    posts_dir(f"{fam[0]}-no", family=fam, kinds=("mill",), cycles={"drill": True})
    machine()
    for kind in ("orient", "stop"):
        p = _run(_prog(kind), f"{fam[0]}-no")
        assert p["release"] is None and any("orient_angle_deg" in e and "ADR-0289" in e for e in _errs(p)), _errs(p)
    assert _ok(_run(_prog("ream"), f"{fam[0]}-no"))
    machine(angle=0)                                          # 只有角度：G86 能出，G76 还缺让刀方向
    assert _ok(_run(_prog("stop"), f"{fam[0]}-no"))
    p = _run(_prog("orient"), f"{fam[0]}-no")
    assert p["release"] is None and any("bore_lift_dir" in e for e in _errs(p)), _errs(p)
    record_verdict((f"{fam} 精镗循环缺主轴定向角", f"{fam} boring cycle without spindle orientation angle"), "fail", "fail")


def test_siemens_readback_rejects_foreign_parameters():
    """回读只认问渠写的参数：RFF ≠ FFR、斜向让刀、_GMODE 1 却有让刀量都不认"""
    for line in ("CYCLE85(5.0,2.0,0,-20.0,,0,120.0,200.0,0,1,12)", "CYCLE86(5.0,2.0,0,-20.0,,0,3,0.1,0.1,0,90.0,0,1,12)",
                 "CYCLE86(5.0,2.0,0,-20.0,,0,3,0.1,0.0,0,90.0,1,1,12)", "CYCLE82(5.0,2.0,0,-20.0,,0.5,0,1,2)"):
        with pytest.raises(postproc.ReleaseError, match="CYCLE8"):
            postproc._sie_drill_back(line[:7], line[8:-1].split(","), [20.0, 45.0, 5.0], 120.0, line)


@pytest.mark.freecad
def test_freecad_fine_bore_dwell_g89():
    """FreeCAD：精镗孔工序“进给退出 + 孔底暂停 0.3 s”→ G89 P300（工序规格的 dwell_s 传到刀路）"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc, cam_fc

    shape = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(5.0, 20, FreeCAD.Vector(30, 30, 0))).removeSplitter()
    lib = copy.deepcopy(TL.load())
    lib["tools"].append({"id": "BH10", "number": 34, "kind": "bore", "diameter_mm": 10.0, "source": {"kind": "example", "ref": "测试"}})
    fb = cam_doc.mill_plan(shape, lib, "P", pocket=False, profile=False, drill=False, holes=False, chamfer=False, spot=False, ream=False,
                           fine_bore=True)
    fb["ops"][0].update(retract="feed", dwell_s=0.3)
    prog, _st = cam_fc.program(shape, fb["ops"])
    g = post.post(prog, cam.machines.get("EX-VMC"))
    assert "G98 G89 X30.0 Y30.0 Z-21.0 R2.0 P300" in g, g


def test_chip_break_readback_only_our_parameters():
    """断屑：西门子 CYCLE83 VARI = 0 只认 _VRT = 0.5（同仿真 G73 回退量）；海德汉 203 只认 Q256 = 0.5、不递减、Q213 不少于啄钻次数"""
    from analysis.cam import klartext

    ok = "CYCLE83(5.0,2.0,0,-20.0,,,6.0,100,0,0,1,0,0,6.0,0.5,0,0.5,0,1,2211112)"
    args = ok[8:-1].split(",")
    assert postproc._sie_drill_back("CYCLE83", args, [80.0, 45.0, 5.0], 300.0, ok).startswith("G98 G73")
    bad = ok.replace(",6.0,0.5,0,0.5,", ",6.0,1.0,0,0.5,")
    with pytest.raises(postproc.ReleaseError, match="CYCLE83"):
        postproc._sie_drill_back("CYCLE83", bad[8:-1].split(","), [80.0, 45.0, 5.0], 300.0, bad)
    st = {"cyc": None, "z": 5.0, "rpm": 1000.0}
    q = {200: 2.0, 201: -20.0, 206: 300.0, 202: 6.0, 210: 0.0, 203: 0.0, 204: 5.0, 212: 0.0, 213: 4.0, 205: 0.0, 211: 0.0,
         208: 99999.0, 256: 0.5, 395: 0.0}
    st["cyc"] = (203, q)
    assert klartext._cycle(dict(st))[0] == "G98 G73 Z-20 R2 Q6 F300"
    for k, v in ((256, 0.2), (212, 1.0), (213, 2.0)):
        st["cyc"] = (203, {**q, k: v})
        with pytest.raises(klartext.KlartextError, match="203"):
            klartext._cycle(dict(st))

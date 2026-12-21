"""FreeCAD 钻孔的断屑 G73、孔底暂停 G82（书 12-④，ADR-0179 第 3 条）：读进来不再当成 G83 / G81，各后处理照写或明确拒出。"""

from __future__ import annotations

import copy

import pytest

from analysis import cam
from analysis.cam import post, postproc, posttrial, sim
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)


def _prog(chip=False, dwell=0.0):
    p = copy.deepcopy(posttrial.mill_program())
    p["ops"] = [o for o in p["ops"] if o["title"] != "攻丝"]
    for mv in p["ops"][1]["moves"]:
        if chip and mv["q"]:
            mv["chip_break"] = True
        if dwell and not mv["q"]:
            mv["dwell_s"] = dwell
    return p


def _run(prog, post_id):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": posttrial.MSIM_MILL, "post": post_id})
    return r["data"]["programs"][0]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def test_sim_program_writes_g73_and_g82():
    """仿真用的程序：断屑写 G73 Q、孔底暂停写 G82 P（毫秒）；sim 展开 G73 每次回退 0.5、不退回 R，G82 记暂停时间"""
    mach = cam.machines.get("EX-VMC")
    g = post.post(_prog(chip=True, dwell=0.5), mach)
    assert "G98 G82 X20.0 Y45.0 Z-20.0 R2.0 P500 F300.0" in g and "G98 G73 X80.0 Y45.0 Z-20.0 R2.0 Q6.0 F300.0" in g
    ps = sim.parse(g, mach)
    assert ps["dwell_s"] == pytest.approx(0.5)
    hole = [m for m in ps["moves"] if m.get("cycle") and abs(m["b"][0] - 80) < 1e-9]
    ups = [m["b"][2] for m in hole if m["t"] == "rapid" and -20 < m["b"][2] < 2]
    assert ups == pytest.approx([-4 + 0.5, -10 + 0.5, -16 + 0.5])          # 断屑：每 6 mm 回退 0.5，不回 R 平面


@pytest.mark.parametrize("cyc", [True, False])
def test_fanuc_release_g73_g82(posts_dir, cyc):  # noqa: F811
    """FANUC：开钻孔循环时正式程序写 G73 / G82 P，回读与仿真一致；关循环时断屑按 G01 展开（每次回退 0.5），暂停拒出并说明"""
    posts_dir("f-dr", family="fanuc", kinds=("mill",), cycles={"drill": cyc})
    p = _run(_prog(chip=True), "f-dr")
    assert p["release"] is not None, _errs(p)
    t = p["release"]["text"]
    assert ("G73" in t) == cyc and "G83" not in t
    p = _run(_prog(dwell=0.5), "f-dr")
    if cyc:
        assert p["release"] is not None and "G82" in p["release"]["text"] and "P500" in p["release"]["text"], _errs(p)
    else:
        assert p["release"] is None and any("孔底暂停" in e for e in _errs(p))


def test_heidenhain_dwell_q211_and_chip_break_refused(posts_dir):  # noqa: F811
    """海德汉：孔底暂停写进 CYCL DEF 200 的 Q211，回读成 G82 P；断屑写 CYCL DEF 203（ADR-0289），回读成 G73"""
    posts_dir("h-dr", family="heidenhain", kinds=("mill",), cycles={"drill": True})
    p = _run(_prog(dwell=0.5), "h-dr")
    assert p["release"] is not None, _errs(p)
    assert "Q211=+0.5" in p["release"]["text"] or "Q211=0.5" in p["release"]["text"], p["release"]["text"]
    assert "G82" in postproc.to_fanuc(p["release"]["text"], "h-dr", False)
    p = _run(_prog(chip=True), "h-dr")               # ADR-0289 起断屑写 CYCL DEF 203（取代原来“拒出”的断言）
    assert p["release"] is not None, _errs(p)
    t = p["release"]["text"]
    for s_ in ("CYCL DEF 203 UNIVERSAL DRILLING", "Q202=+6.0 ;PLUNGING DEPTH", "Q213=+4 ;NR OF BREAKS", "Q256=+0.5 ;DIST FOR CHIP BRKNG"):
        assert s_ in t, (s_, t)
    assert "G73" in postproc.to_fanuc(t, "h-dr", False)


def test_siemens_chip_break_dwell_refused(posts_dir):  # noqa: F811
    """ADR-0289 起：西门子断屑写 CYCLE83 VARI = 0、_VRT = 0.5（回读 G73），孔底暂停写 CYCLE82（取代原来“都拒出”的断言）"""
    posts_dir("s-dr", family="siemens", kinds=("mill",), cycles={"drill": True})
    p = _run(_prog(chip=True), "s-dr")
    assert p["release"] is not None and not _errs(p), _errs(p)
    assert "CYCLE83(5.0,2.0,0,-20.0,,,6.0,100,0,0,1,0,0,6.0,0.5,0,0.5,0,1,2211112)" in p["release"]["text"], p["release"]["text"]
    assert "G98 G73" in postproc.to_fanuc(p["release"]["text"], "s-dr", False)
    p = _run(_prog(dwell=0.5), "s-dr")
    assert p["release"] is not None and not _errs(p), _errs(p)
    assert "CYCLE82(" in p["release"]["text"]


def test_freecad_commands_keep_g73_and_g82():
    """FreeCAD Path 的 G73 带 Q、G82 带 P（秒）：读成断屑、孔底暂停，不再当成 G83、丢掉暂停"""
    from types import SimpleNamespace as C

    from freecad_addon.fc.cam_fc import commands_to_moves

    cmds = [C(Name="G0", Parameters={"X": 0.0, "Y": 0.0, "Z": 15.0}),
            C(Name="G73", Parameters={"X": 10.0, "Y": 5.0, "Z": -10.0, "R": 12.0, "Q": 3.0, "F": 5.0}),
            C(Name="G82", Parameters={"X": 20.0, "Y": 5.0, "Z": -10.0, "R": 12.0, "P": 0.8, "F": 5.0}),
            C(Name="G83", Parameters={"X": 30.0, "Y": 5.0, "Z": -10.0, "R": 12.0, "Q": 3.0, "F": 5.0})]
    mv = [m for m in commands_to_moves(cmds, 10.0) if m["t"] == "drill"]
    assert mv[0]["chip_break"] and mv[0]["q"] == 3.0 and "dwell_s" not in mv[0]
    assert mv[1]["dwell_s"] == 0.8 and not mv[1].get("chip_break") and mv[1]["q"] == 0.0
    assert not mv[2].get("chip_break") and mv[2]["q"] == 3.0
    assert [post.drill_g(m) for m in mv] == ["G73", "G82", "G83"]

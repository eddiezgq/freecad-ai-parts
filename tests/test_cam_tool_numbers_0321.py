"""工序改刀号后程序按工序的刀号出（ADR-0321，平缝机实战卡点 ⑥）：内部按固定刀号算，出程序换成工序刀号；
程序里的刀号与工序不一致就不出正式程序；同类两个刀号、两类同一刀号报错。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from tests.verification import record_verdict


def test_tool_numbers_validation():
    assert cam.tool_numbers({}) == {}
    assert cam.tool_numbers({"tool_numbers": {"2": 12, "1": 1}}) == {2: 12, 1: 1}
    with pytest.raises(cam.SetupError, match="同一个刀号"):
        cam.tool_numbers({"tool_numbers": {"1": 3, "2": 3}})
    with pytest.raises(cam.SetupError):
        cam.tool_numbers({"tool_numbers": {"2": 0}})
    with pytest.raises(cam.SetupError):
        cam.tool_numbers({"tool_numbers": {"x": 2}})


@pytest.mark.freecad
def test_changed_tool_number_reaches_program():
    """例子阶梯轴：右端精车改成 T12、粗车改成 T11 → 正式程序与仿真程序里是 T11 / T12，没有 T1 / T2；
    精车刀尖圆弧、副偏角照样按刀具库那把刀（仿真指纹里的刀不丢）；同类两个刀号、两类同号报错"""
    import FreeCAD as App

    from analysis.cam import machines, sim
    from freecad_addon.fc import cam_objects as CO
    from tests.test_fc_cam_tree import _turn_job

    doc = App.newDocument("camtn")
    try:
        job = _turn_job(doc)
        CO.draft(job)
        right, left = CO.setups(job)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        job.Fixture = "15, 80"
        r0 = CO.calculate(job)
        g0 = next(p for p in r0["data"]["programs"] if p.get("side") == "right")["gcode"]
        fin = next(o for o in CO.ops(right) if o.OpKind == "finish")
        rough = next(o for o in CO.ops(right) if o.OpKind == "rough")
        # 两次装夹的同类工序要一样（单主轴调头）：左端也改
        for s in (right, left):
            next(o for o in CO.ops(s) if o.OpKind == "finish").ToolNumber = 12
            next(o for o in CO.ops(s) if o.OpKind == "rough").ToolNumber = 11
        r = CO.calculate(job)
        mach = machines.get(job.Machine)
        for p in r["data"]["programs"]:
            tools = set(sim.parse(p["gcode"], mach)["tools"]) - {0}
            st = next(s for s in CO.setups(job) if s.Side == p["side"])
            assert tools == {o.ToolNumber for o in CO.ops(st)}, (p["side"], tools)
            assert not any("不一致" in c["text"] for c in p["checks"])
        g = next(p for p in r["data"]["programs"] if p.get("side") == "right")["gcode"]
        assert re.search(r"\bT0*12\b|T1212", g) and not re.search(r"\bT0*2\b|T0202", g)
        # 精车走的刀路与改号前一样（只换了刀号）
        strip = lambda t: re.sub(r"T\d+|D\d+|H\d+", "", t)
        assert strip(g) == strip(g0)
        # 同类两个刀号
        next(o for o in CO.ops(left) if o.OpKind == "finish").ToolNumber = 22
        with pytest.raises(CO.CamObjError, match="同类车削工序"):
            CO.build_setup(job)
        next(o for o in CO.ops(left) if o.OpKind == "finish").ToolNumber = 12
        # 两类同一刀号
        fin.ToolNumber = rough.ToolNumber
        for o in CO.ops(left):
            if o.OpKind == "finish":
                o.ToolNumber = rough.ToolNumber
        with pytest.raises(CO.CamObjError, match="不是同一把刀"):
            CO.build_setup(job)
        record_verdict(("工序改刀号后程序按工序刀号出（车削，T11 / T12）", "changed operation tool numbers reach the program (turning)"), True, True)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_mismatch_blocks_release(monkeypatch):
    """核对本身：程序里的刀号与工序不一致（模拟分析层漏换）→ 错误、正式程序作废"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_fc_cam_tree import _turn_job

    doc = App.newDocument("camtn2")
    try:
        job = _turn_job(doc)
        CO.draft(job)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        job.Fixture = "15, 80"
        real = CO._turn_numbers
        monkeypatch.setattr(CO, "_turn_numbers", lambda job, mode: {})      # 模拟漏传：分析层照固定刀号出
        for s in CO.setups(job):
            next(o for o in CO.ops(s) if o.OpKind == "finish").ToolNumber = 12
        r = CO.calculate(job)
        for p in r["data"]["programs"]:
            assert p.get("release") is None and any("不一致" in c["text"] and c["level"] == "error" for c in p["checks"])
        monkeypatch.setattr(CO, "_turn_numbers", real)
    finally:
        App.closeDocument(doc.Name)


def _l_prism(z0=-40.0, z1=0.0):
    """L 形棱柱（程序坐标，顶面 Z0）：(0,0)-(100,0)-(100,60)-(30,60)-(30,35)-(0,35)，三角网格封闭、朝外"""
    import numpy as np

    P = [(0, 0), (100, 0), (100, 60), (30, 60), (30, 35), (0, 35)]
    fan = [(4, 0, 1), (4, 1, 2), (4, 2, 3)] + [(4, 5, 0)]            # 从凹角 (30, 35) 扇形分
    tris = []
    for a, b, c in fan:
        tris.append([(*P[a], z1), (*P[b], z1), (*P[c], z1)])
        tris.append([(*P[a], z0), (*P[c], z0), (*P[b], z0)])
    for i in range(len(P)):
        a, b = P[i], P[(i + 1) % len(P)]
        tris.append([(*a, z0), (*b, z0), (*b, z1)])
        tris.append([(*a, z0), (*b, z1), (*a, z1)])
    return np.array(tris, float)


def test_replay_stock_model_solid():
    """平缝机卡点 ⑧：回放、三维比对的初始毛坯按毛坯模型的网格（L 形），不再按包围盒方料——
    缺的那一角（30 × 25 × 40）是空气；型腔、孔照样铣掉；体积少的正好是那一角"""
    import numpy as np

    from analysis.cam import machines
    from analysis.cam import replay as R

    setup = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 100, 60], "height": 40},
             "features": [{"type": "pocket", "rect": [50, 15, 90, 45], "corner_r": 6, "depth": 8, "tool_d": 10},
                          {"type": "holes", "points": [[10, 10], [90, 50]], "d": 8.5, "depth": 15}],
             "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120},
                                                                      "2": {"tool": "DR8.5", "length_mm": 140}}}}
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    vmc = machines.get("EX-VMC")
    box = R.Replay(p["gcode"], vmc, p["replay_in"], h=0.5).final_stock()
    rin = {**p["replay_in"], "stock": {**p["replay_in"]["stock"], "triangles": _l_prism()}}
    sol = R.Replay(p["gcode"], vmc, rin, h=0.5).final_stock()

    def has(dx, x, y, z):
        u, v = round((x - dx.lo[0]) / dx.h - 0.5), round((y - dx.lo[1]) / dx.h - 0.5)
        s, e = dx.S[2][u, v], dx.E[2][u, v]
        return bool(np.any((np.nan_to_num(s, nan=np.inf) <= z) & (z <= np.nan_to_num(e, nan=-np.inf))))

    assert has(box, 15, 50, -20) and not has(sol, 15, 50, -20)            # 缺角：方料有料，毛坯模型是空气
    assert not has(sol, 70, 30, -4) and has(sol, 70, 30, -12)              # 型腔照样铣到 8 深
    assert not has(sol, 90, 50, -10) and not has(sol, 10, 10, -10)          # 两个孔
    dv = box.volume() - sol.volume()
    assert abs(dv - 30 * 25 * 40) / (30 * 25 * 40) < 0.01, dv
    record_verdict(("回放、三维比对的初始毛坯按毛坯模型（L 形）而不是包围盒", "replay and 3D comparison start from the stock model (L shape), not its bounding box"),
                   True, True)


@pytest.mark.freecad
def test_stock_model_save_and_compare(tmp_path):
    """平缝机卡点 ⑦⑧：铣削作业选了圆棒毛坯模型——保存程序与工艺卡时出处账写出来（原来报 ndarray 写不进 JSON）；
    三维比对按圆棒算：包围盒四角（圆棒外）不再算多留的料"""
    import json

    import FreeCAD as App
    import Part

    from analysis.cam import machines
    from analysis.cam import replay as R
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_deviation as CD
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camstockmodel")
    try:
        V = App.Vector
        m = doc.addObject("Part::Feature", "P")
        m.Shape = Part.makeBox(40, 40, 20, V(-20, -20, 0))
        st = doc.addObject("Part::Feature", "Bar")
        st.Shape = Part.makeCylinder(30, 22, V(0, 0, 0))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        job.StockModel = st
        CO.draft(job)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        r = CO.calculate(job)
        CO.acknowledge_unknowns(job, [u["id"] for u in S.unconfirmed(r)])
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert p.get("release"), [c["text"] for c in p["checks"] if c["level"] == "error"]
        files = S.save(r, tmp_path, draft_doc=CO.card_doc(job), lang="zh", pdf=False)
        led = [f for f in files if f.name.endswith(".ledger.json")]
        assert led and json.loads(led[0].read_text(encoding="utf-8"))["numbers"] is not None
        # 三维比对的毛坯：圆棒
        mach = machines.get(job.Machine)
        rin = CO.replay_input(job, p["replay_in"])
        assert len(rin["stock"]["triangles"]) and "triangles" not in p["replay_in"]["stock"]
        raw = CD.mill_deviation(R.Replay(p["gcode"], mach, p["replay_in"]), m.Shape, 20.0, mesh=False)
        fix = CD.mill_deviation(R.Replay(p["gcode"], mach, rin), m.Shape, 20.0, mesh=False)
        assert fix["under_max"] < raw["under_max"], (fix["under_max"], raw["under_max"])
        print("under_max box / model:", raw["under_max"], fix["under_max"])
    finally:
        App.closeDocument(doc.Name)

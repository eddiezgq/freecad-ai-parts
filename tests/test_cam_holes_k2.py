"""M49 P1 包 K2：孔深口径（ADR-0174，书 12 章②、1 章①、12 章③）——铣削孔写明全径深 / 钻尖深，全径深按顶角加钻尖长度；
顶角没写不出程序、报未知；旧作业（没写口径）结果不变但报未知；通孔按毛坯高加破出量；仿真按真钻尖锥，攻丝底孔核对看全径段。"""

from __future__ import annotations

import math

import pytest

from analysis import cam
from analysis.cam import machines, paths, sim
from tests.test_cam_mill_q3b import _tap_prog
from tests.verification import record, record_verdict

VMC = machines.get("EX-VMC")
BASE = {"mode": "mill", "machine": "EX-VMC", "kienzle": "C45E", "stock": {"box": [0, 0, 60, 40], "height": 30}}


def _run(*feats, **kw):
    r = cam.run({**BASE, **kw, "features": list(feats)})
    assert r["status"] == "ok", r.get("messages")
    return r["data"]["programs"][0]


def _drill_z(p):
    zs = [m["b"][2] for m in sim.parse(p["gcode"], VMC)["moves"] if m["t"] != "rapid" and m["tool"] == 1]
    return min(zs)


def test_full_diameter_depth_adds_drill_point_length():
    """Ø10、顶角 118°、全径深 20：钻尖到 −(20 + 5 / tan 59°) = −23.004；仿真按钻尖锥、与目标（全径段 + 锥）比对不过切也不残留"""
    p = _run({"type": "holes", "d": 10, "points": [[20, 20]], "depth": 20, "depth_ref": "full", "tip_angle_deg": 118})
    hand = -(20 + 5 / math.tan(math.radians(59)))
    got = _drill_z(p)
    record(("全径深 20 的 Ø10 孔钻尖 Z（顶角 118°）", "drill point Z for a Ø10 hole 20 deep at full diameter (118° point)"), got, hand,
           tol=1e-3, unit="mm", formula="Z = −(depth + d/2 / tan(σ/2))")
    assert got == pytest.approx(hand, abs=1e-3)
    assert paths.drill_tip_len(8.5, 118) == pytest.approx(2.554, abs=1e-3)      # 书 12 章：M10 底孔
    assert p["sim"]["over_cells"] == 0 and p["sim"]["under_cells"] == 0
    assert not [c for c in p["checks"] if "孔" in c["text"]]


def test_full_depth_without_point_angle_is_not_programmed():
    """全径深但钻头没写顶角：这组孔不出程序、报未知（不用 118° 之类的缺省值）；同一作业里的别的特征照出"""
    p = _run({"type": "pocket", "rect": [30, 5, 55, 35], "corner_r": 5, "depth": 5},
             {"type": "holes", "d": 10, "points": [[15, 20]], "depth": 20, "depth_ref": "full"})
    unk = [c["text"] for c in p["checks"] if c["level"] == "unknown"]
    assert "钻孔 Ø10（第 2 项）：刀具没写顶角，钻尖长度算不出，孔没出程序；在刀具库或特征里写 tip_angle_deg" in unk
    assert "G81" not in p["gcode"] and "G83" not in p["gcode"]
    assert p["sim"]["over_cells"] == 0                                        # 没出程序的孔不算进目标
    record_verdict(("全径深但没写顶角：不出程序、报未知", "full-depth hole without point angle: not programmed, unknown"),
                   "unknown", "unknown")
    r = cam.run({**BASE, "features": [{"type": "holes", "d": 10, "points": [[15, 20]], "depth": 20, "depth_ref": "full"}]})
    assert r["status"] != "ok" and "没有能出程序的工序" in "；".join(r["messages"])


def test_old_job_without_depth_ref_keeps_result_but_is_unknown():
    """旧作业（没写 depth_ref）：照旧按钻尖深（Z = −depth）出程序，不静默多钻；报未知并写出全径段浅多少（L = 3.00）"""
    p = _run({"type": "holes", "d": 10, "points": [[20, 20]], "depth": 20, "tip_angle_deg": 118})
    assert _drill_z(p) == pytest.approx(-20.0)
    assert ("钻孔 Ø10（第 1 项）：孔深口径没写：按钻尖深出程序，盲孔全径段比 depth 浅 L = 3.00 mm；照图纸填的请写 depth_ref: full"
            in [c["text"] for c in p["checks"] if c["level"] == "unknown"])
    assert p["sim"]["over_cells"] == 0 and p["sim"]["under_cells"] == 0      # 目标按钻出来的锥算
    q = _run({"type": "holes", "d": 10, "points": [[20, 20]], "depth": 20, "depth_ref": "tip"})
    assert _drill_z(q) == pytest.approx(-20.0) and not [c for c in q["checks"] if "孔深口径" in c["text"]]
    r = cam.run({**BASE, "features": [{"type": "holes", "d": 10, "points": [[20, 20]], "depth": 20, "depth_ref": "deep"}]})
    assert r["status"] != "ok"


def test_through_hole_uses_stock_height_and_breakthrough():
    """通孔：钻尖到 −(毛坯高 30 + 破出 + L)；破出量没写按缺省教学示意值 1 mm 并报未知；毛坯没写高度报错"""
    L = 5 / math.tan(math.radians(59))
    p = _run({"type": "holes", "d": 10, "points": [[20, 20]], "through": True, "tip_angle_deg": 118, "breakthrough_mm": 2})
    assert _drill_z(p) == pytest.approx(-(30 + 2 + L), abs=1e-3)
    assert not [c for c in p["checks"] if "破出量" in c["text"]]
    p = _run({"type": "holes", "d": 10, "points": [[20, 20]], "through": True, "tip_angle_deg": 118})
    assert _drill_z(p) == pytest.approx(-(30 + 1 + L), abs=1e-3)
    assert any(c["level"] == "unknown" and "破出量没写，按缺省教学示意值 1 mm" in c["text"] for c in p["checks"])
    r = cam.run({**BASE, "stock": {"box": [0, 0, 60, 40]}, "features": [{"type": "holes", "d": 10, "points": [[20, 20]], "through": True,
                                                                         "tip_angle_deg": 118}]})
    assert r["status"] != "ok" and "stock.height" in "；".join(r["messages"])


def test_tap_drill_point_cone_is_checked():
    """书 12 章③：M10 攻到 Z−15。Ø8.5 钻头（118°）钻尖只到 Z−15（钻尖深）：钻尖锥里小径处还有料，报“底孔没钻到位”（原来按平底判过）；
    钻尖到 Z−15 − 2.554 − 1（全径段比攻丝深 1 mm）就过。钻头没写顶角按平底：不判通过，报未知"""
    tools = {4: {"kind": "drill", "d": 8.5, "tip_angle": 118.0}, 5: {"kind": "tap", "d": 10.0, "pitch": 1.5}}
    stock = {"box": [0, 0, 100, 60], "top": 0.0}
    s = sim.simulate_mill(sim.parse(cam.post.post(_tap_prog(drill_depth=15.0), VMC), VMC), stock, tools)
    assert any("底孔没钻到位" in i["text"] for i in s["issues"])
    record_verdict(("钻尖深等于攻丝深：钻尖锥里底孔不够，必须报出", "drill point at tap depth: cone leaves too little hole, reported"),
                   "fail", "fail")
    s = sim.simulate_mill(sim.parse(cam.post.post(_tap_prog(drill_depth=15.0 + paths.drill_tip_len(8.5, 118) + 1.0), VMC), VMC), stock, tools)
    assert not [i for i in s["issues"] if "底孔" in i["text"]]
    flat = {4: {"kind": "drill", "d": 8.5}, 5: tools[5]}
    s = sim.simulate_mill(sim.parse(cam.post.post(_tap_prog(drill_depth=20.0), VMC), VMC), stock, flat)
    unk = [i for i in s["issues"] if i["level"] == "unknown"]
    assert len(unk) == 1 and "钻头没写顶角，按平底算够深；钻尖锥里底孔够不够深没查" in unk[0]["text"] and "2 处" in unk[0]["text"]


def test_dialog_hole_line_keywords():
    """数控编程窗口的孔一行：末尾写 全径深 / 钻尖深、顶角、通孔、破出（ADR-0174）"""
    from freecad_addon.core.cam_input import parse_features

    f = parse_features("孔 8.5 22 15 -35 15 35 全径深 顶角 118")[0]
    assert f == {"type": "holes", "d": 8.5, "depth": 22.0, "points": [[15.0, -35.0], [15.0, 35.0]], "depth_ref": "full", "tip_angle_deg": 118.0}
    f = parse_features("孔 8.5 0 15 -35 通孔 顶角 118 破出 1")[0]
    assert f["through"] is True and "depth" not in f and f["breakthrough_mm"] == 1.0
    assert "depth_ref" not in parse_features("孔 8.5 22 15 -35")[0]

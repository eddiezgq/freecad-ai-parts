"""ADR-0188（书 31 章⑤）：装夹草稿——车削卡爪夹持长度与调头次序，铣削平口钳夹持深度；人确认才写进作业。"""

from __future__ import annotations

from analysis import cam
from assist import cam_process as CP
from tests.verification import record

SHAFT = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]], "chamfer_mm": 1}


def test_turn_fixture_draft_example1_geometry():
    """例子 1 的阶梯轴（毛坯 Ø44）：夹持长度 max(8, ⌈0.5 × 44⌉) = 22，调头夹右端；确认后写进 machine_sim.chuck.jaw_len，
    原来手写的 15 mm 报“夹持偏短”，按草稿的 22 不再报；草稿不确认不改作业"""
    fx = cam.fixture_draft(SHAFT)
    record(("车削装夹草稿夹持长度", "turning fixture draft grip length"), fx["jaw_len_mm"], 22.0, tol=1e-9, unit="mm",
           formula="max(8, ⌈0.5·D⌉)")
    assert fx["status"] == "draft" and fx["jaw_len_mm"] == 22.0 and len(fx["grips"]) == 2
    assert fx["order"] == ["右端（第一次装夹）", "左端（调头装夹）"]
    base = {**SHAFT, "machine_sim": {"chuck": {"jaw_d": 80.0}}}
    assert "jaw_len" not in base["machine_sim"]["chuck"]
    s2 = cam.apply_fixture(base, fx)
    assert s2["machine_sim"]["chuck"]["jaw_len"] == 22.0 and "jaw_len" not in base["machine_sim"]["chuck"]
    short = lambda r: [c for p in r["data"]["programs"] for c in p["checks"] if "夹持偏短" in c["text"]]
    assert short(cam.run({**SHAFT, "machine_sim": {"chuck": {"jaw_len": 15.0, "jaw_d": 80.0}}}))
    assert not short(cam.run(s2))


def test_mill_fixture_draft_vise():
    """铣削：毛坯高 30、型腔深 8 → 平口钳夹 21 mm；最深 28 时只能夹 1 mm，不到 3 mm 报未知"""
    st = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 100, 60], "height": 30},
          "features": [{"type": "pocket", "rect": [30, 20, 70, 40], "corner_r": 6, "depth": 8, "tool_d": 10}]}
    fx = cam.fixture_draft(st)
    assert fx["status"] == "draft" and fx["grip_mm"] == 21.0
    st["features"][0]["depth"] = 28
    assert cam.fixture_draft(st)["status"] == "unknown"


def test_draft_carries_fixture():
    """规则起草的结果里带装夹草稿（和刀具一样只是草稿）"""
    from analysis.cam import tools as TL

    part = {**SHAFT, "kienzle": "C45E"}
    d = CP.draft(part, "P", TL.load())
    assert d["fixture"]["kind"] == "chuck" and d["fixture"]["status"] == "draft"
    assert "jaw_len" not in ((d["setup"].get("machine_sim") or {}).get("chuck") or {})

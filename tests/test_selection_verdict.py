"""选型结论（ADR-0319）：分得清“按图订货”和“缺数据”；没有带得动的驱动器时也给电机与减速器；订货图的数照电机样本。"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from engine.verdict import classify
from freecad_addon.core import order_flange, selection
from kb.library import JsonLibrary
from mcp_server import tools

LIB = JsonLibrary(Path(__file__).resolve().parent.parent / "data" / "library")


def _find(cont, peak, rpm, temp=None, **kw):
    req = {"output_torque_cont_nm": cont, "output_torque_peak_nm": peak, "output_speed_rpm": rpm, "safety_factor": 1.2}
    if temp is not None:
        req["ambient_temp_c"] = temp
    return tools.compose_chain(LIB, req, top_n=20, include_unknown=True, allow_missing_drive=True, **kw)


@pytest.mark.parametrize("case", [(10, 25, 30), (15, 35, 30), (30, 80, 25)])
def test_catalogue_joints_are_order_to_drawing(case):
    rows = selection.candidate_rows(_find(*case), LIB.get, limit=5)
    assert rows[0].status == "通过，法兰按图订货" and rows[0].overall == "unknown"   # 引擎的 C3 判定不变
    keys = [r.verdict["key"] for r in rows]
    assert keys == sorted(keys, key=lambda k: k == "unknown")                       # 缺数据的排后面
    order = rows[0].verdict["order"][0]
    motor = LIB.get(order["mate"]["component_id"])
    spec = next(p for p in motor["ports"] if p["id"] == "mount_flange")["spec"]
    d = order_flange.flange_data(order, LIB.get)
    assert (d["pcd"], d["holes"], d["hole"], d["pilot"]) == (spec["pcd_mm"]["value"], spec["hole_count"]["value"], spec["hole_diameter_mm"]["value"],
                                                             spec["pilot_diameter_mm"]["nominal"])
    assert len(d["centres"]) == d["holes"] and all(abs((x * x + y * y) ** 0.5 - d["pcd"] / 2) < 1e-9 for x, y in d["centres"])


@pytest.mark.parametrize("case", [(60, 150, 20), (100, 250, 15, 20)])
def test_no_strong_enough_drive_still_gives_motor_and_reducer(case):
    out = _find(*case)
    assert out["count"] >= 1
    c = out["candidates"][0]
    assert all(i["instance"] != "drive" for i in c["system"]["components"])
    assert c["needs_drive"]["rated_current_a"] == 4.2 and c["verdict"]["key"] == "unknown"
    assert any("额定电流 ≥ 4.2 A" in m["message"] for m in c["verdict"]["missing"])
    assert selection.candidate_rows(out, LIB.get, show_missing=False) == []


def test_missing_drive_is_off_by_default():
    req = {"output_torque_cont_nm": 60, "output_torque_peak_nm": 150, "output_speed_rpm": 20, "safety_factor": 1.2}
    assert tools.compose_chain(LIB, req, include_unknown=True)["count"] == 0


def test_other_unknowns_are_not_hidden_behind_the_flange():
    """转速超出效率曲线：C4–C6 查不到效率，是真缺数据"""
    c = _find(5, 12, 60)["candidates"][0]
    assert c["verdict"]["key"] == "unknown" and any("效率" in m["message"] for m in c["verdict"]["missing"])
    assert c["verdict"]["order"] == []


def test_motor_without_the_number_is_data_missing():
    c = _find(10, 25, 30)["candidates"][0]
    mid = next(i["component"] for i in c["system"]["components"] if i["instance"] == "motor")
    motor = copy.deepcopy(LIB.get(mid))
    next(p for p in motor["ports"] if p["id"] == "mount_flange")["spec"].pop("pcd_mm")
    def get(cid):
        return motor if cid == mid else LIB.get(cid)
    v = classify({"overall": "unknown", "checks": [{"check": "C3", "status": "unknown", "message": "缺少分度圆直径", "ports": ["motor.mount_flange", "reducer.motor_flange"]}]},
                 c["system"], get)
    assert v["key"] == "unknown" and "分度圆直径" in v["missing"][0]["message"]
    with pytest.raises(order_flange.OrderDataError, match="分度圆直径"):
        order_flange.flange_data(c["verdict"]["order"][0], get)


def test_fail_stays_fail():
    assert classify({"overall": "fail", "checks": []}, {"components": [], "connections": []}, LIB.get)["key"] == "fail"

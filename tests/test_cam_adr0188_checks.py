"""ADR-0188 第一节：检查条目带离限值多远、不确定度上界的三值判定、网格与比对公差挂钩（书 25 章⑥、29 章③、36 章②）。"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import power
from analysis.cam import tools as TL
from tests.verification import record, record_verdict

RNG = {"min": 150.0, "max": 300.0}


def test_range_item_carries_limit_value_margin():
    """书 36 章②：条目带 limit、value、margin = (限值 − 值)/|限值|；vc 250、样本 150–300：离上限近，margin = 50/300"""
    it = TL._range_item("vc", 250.0, RNG, "m/min")
    record(("范围条目的裕量", "margin of a range item"), it["margin"], 50 / 300, tol=1e-6, unit="1", formula="(300 − 250) / 300")
    assert (it["level"], it["limit"], it["value"]) == ("pass", 300.0, 250.0)
    lo = TL._range_item("vc", 160.0, RNG, "m/min")
    assert lo["limit"] == 150.0 and lo["margin"] == pytest.approx(10 / 150, abs=1e-6)
    assert TL._range_item("vc", 330.0, RNG, "m/min")["margin"] == pytest.approx(-0.1, abs=1e-6)


@pytest.mark.parametrize("v,g,want", [(290.0, 5.0, "pass"), (290.0, 20.0, "unknown"), (310.0, 20.0, "unknown"),
                                      (330.0, 20.0, "error"), (140.0, 5.0, "error"), (140.0, 20.0, "unknown"), (301.0, None, "error")])
def test_guard_three_valued(v, g, want):
    """书 29 章 29.9 节的三值规则：值 ± guard 都在范围里通过，都在外面错误，跨线未知；没给 guard 照旧"""
    assert TL._range_item("vc", v, RNG, "m/min", g)["level"] == want


def test_check_cutting_accepts_guard():
    t = {"id": "X", "kind": "turn", "cutting": [{"iso_group": "P", "vc_m_min": dict(RNG), "f_mm_rev": {"min": 0.2, "max": 0.5}, "ap_max_mm": 3.0}]}
    res = TL.check_cutting(t, "P", vc=295.0, f=0.3, guard={"vc": 10.0})
    vc = next(i for i in res if i["item"].startswith("切削速度"))
    assert vc["level"] == "unknown" and vc["guard"] == 10.0
    record_verdict(("带不确定度上界的切削速度跨线判未知", "cutting speed with a guard across the limit is unknown"), vc["level"], "unknown")


MACH = {"name": "测试机", "power_kw": 10.0, "eff": 0.8, "torque_nm": 100.0}


def _items(guard=None):
    x = {"ap": 3.0, "f": 0.3, "vc": 200.0, "d": 60.0, "kr_deg": 95.0}           # 要约 8.5 kW，过主电机 10 kW 的 80%
    if guard is not None:
        x["guard_kw"] = guard
    return [("粗车", "turn", x)]


def test_power_guard_replaces_eighty_percent_warning():
    """书 36 章②：带认证上界时按三值判，不再一律“到 80% 提醒”；没带照旧。功率 p 按 Kienzle 算出后，
    guard 取让 (p + g)/η 刚好低于、高于主电机的两种"""
    _out, det = power.check("C45E", MACH, _items())
    p = det["items"][0]["cut_kw"]
    eff, cap = MACH["eff"], MACH["power_kw"]
    if p / eff <= 0.8 * cap:
        pytest.skip("这组参数离 80% 太远，换参数")
    lo = cap * eff - p - 0.01                    # (p + g)/η 略低于额定 → 通过
    hi = cap * eff - p + 0.5                      # 跨线 → 未知
    ok, _ = power.check("C45E", MACH, _items(max(lo, 0.001)))
    un, _ = power.check("C45E", MACH, _items(hi))
    assert not [c for c in ok if "kW" in c["text"] and c["level"] in ("warn", "error", "unknown")]
    u = [c for c in un if "跨在主电机" in c["text"]]
    assert u and u[0]["level"] == "unknown" and u[0]["limit"] == cap and "margin" in u[0]
    plain, _ = power.check("C45E", MACH, _items())
    w = [c for c in plain if c["level"] in ("warn", "error") and "kW" in c["text"]]
    assert w and "margin" in w[0] and w[0]["limit"] == cap


def test_compare_tol_links_grid():
    """书 25 章⑥：作业给比对公差 0.01 时，铣削高度图网格比 0.005 粗，报一条未知“采样点之间没下结论”；车削网格自动取 ≤ 0.005"""
    mill = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 100, 60], "height": 40}, "compare_tol_mm": 0.01,
            "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8, "tool_d": 10}]}
    p = cam.run(mill)["data"]["programs"][0]
    assert any(c["level"] == "unknown" and "采样点之间" in c["text"] for c in p["checks"])
    p0 = cam.run({k: v for k, v in mill.items() if k != "compare_tol_mm"})["data"]["programs"][0]
    assert not any("采样点之间" in c["text"] for c in p0["checks"])
    assert cam.resolution_unknown(0.005, 0.01, "x") == [] and cam.resolution_unknown(0.0051, 0.01, "x")
    t = cam.run({"mode": "turn", "machine": "EX-LATHE", "segments": [[40, 40], [24, 30]], "chamfer_mm": 1, "compare_tol_mm": 0.01})
    assert t["status"] == "ok" and not any("采样点之间" in c["text"] for pr in t["data"]["programs"] for c in pr["checks"])
    bad = cam.run({**mill, "compare_tol_mm": -1})
    assert bad["status"] != "ok" and any("compare_tol_mm" in m for m in bad["messages"])

"""ADR-0243 更正（2027-01-01，问渠 CAD 细则-功能平衡误报与回放窗口 第一节）：HHT 每步末尾把速度投影回约束上，驱动在投影里做的功
原来漏记，匀速驱动的快转机构（平缝机整机 5000 r/min）功能平衡误报“不通过”。算例：匀速驱动的曲柄滑块，HHT 与 DOP853 对照。
不联网、不调用 LLM。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.mbd.dae import run as R

pytest.importorskip("scipy")
RPM = 5000.0


def crank_slider(integrator):
    def body(i, m, cm, izz, ixx=1e-6):
        return {"id": i, "mass_kg": m, "cm_mm": cm, "inertia_kg_m2": {"ixx": ixx, "iyy": izz, "izz": izz}}

    def joint(i, kind, a, b, at, axis):
        return {"id": i, "type": kind, "body_i": a, "body_j": b, "point_mm": at, "axis": axis}

    return {"format": "mbd-model/1", "name": "曲柄滑块（匀速驱动）", "gravity_mm_s2": [0, 0, 0],
            "bodies": [body("crank", 0.3, [5, 0, 0], 2e-5), body("rod", 0.05, [43, 0, 0], 1.5e-5), body("slider", 0.1, [70.5, 0, 0], 1e-5),
                       body("idler", 0.1, [0, 200, 0], 1e-5)],          # 空转轮：留一个自由度，不然全被驱动定死，要用运动学分析
            "joints": [joint("O", "revolute", "ground", "crank", [0, 0, 0], [0, 0, 1]),
                       joint("A", "cylindrical", "crank", "rod", [15.5, 0, 0], [0, 0, 1]),
                       joint("B", "spherical", "rod", "slider", [70.5, 0, 0], [0, 0, 1]),
                       joint("S", "translational", "ground", "slider", [70.5, 0, 0], [1, 0, 0]),
                       joint("I", "revolute", "ground", "idler", [0, 200, 0], [0, 0, 1])],
            "motions": [{"id": "drive", "joint": "O", "dof": "rotation", "speed": RPM}],
            "analysis": {"type": "dynamic", "end_time_s": 2 * 60 / RPM, "output_steps": 120, "integrator": integrator}}


def _run(integrator, monkeypatch):
    got, real = [], R._work_balance

    def keep(sysm, rec, hht_alpha=None):
        got.append((sysm, rec, hht_alpha))
        return real(sysm, rec, hht_alpha)

    monkeypatch.setattr(R, "_work_balance", keep)
    d, _ = R.run_model(crank_slider(integrator))
    monkeypatch.setattr(R, "_work_balance", real)
    return d, next(v for v in d["verification"] if v["key"] == "energy_drift"), got[-1]


def test_drive_work_in_the_velocity_projection_is_counted(monkeypatch):
    d0, e0, _ = _run("DOP853", monkeypatch)
    d1, e1, _ = _run("HHT", monkeypatch)
    print("DOP853", e0["value"], "HHT", e1["value"])
    assert e0["status"] == "pass"
    assert e1["status"] == "pass" and e1["work_method"] == "按积分步累加"
    assert e1["value"] < 1e-4                                  # 漏记时约 5e-3，限值 1e-3
    a, b = (np.array(d["motions"]["drive"]["effort"]) for d in (d0, d1))
    assert np.abs(a - b).max() < 1e-3 * np.abs(a).max()        # 驱动力矩本来就对


def test_a_wrong_motion_is_still_reported(monkeypatch):
    """补记以后核查没有变松：速度错 0.5 % 就判不通过"""
    _, _, (sysm, rec, alpha) = _run("HHT", monkeypatch)
    rec.qd = [np.asarray(v) * (1 + 0.005 * i / len(rec.qd)) for i, v in enumerate(rec.qd)]
    assert R._work_balance(sysm, rec, alpha)["status"] == "fail"

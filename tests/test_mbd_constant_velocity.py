"""ADR-0198 恒速副（constant_velocity，对标 Adams 1.4 CONVEL；wenquest-cad 细则-0.7.6 第八节）的标准题：
① 挂在机架上的零件结构自由度 2；② 两根轴夹角 30°，输入匀速 360 °/s，输出转速每步等于输入（万向副则在 cos β ~ 1/cos β 间变）；
③ 输出端 0.5 N·m 负载，输入驱动力矩整圈 0.5 N·m（万向副按功率守恒随速比变）；④ 两轴共线时与两轴焊死一样。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae.model import ModelError
from analysis.mbd.dae.run import run_model
from analysis.mbd.mates import DOF_OF
from tests.test_mbd_dae import box, model, rev
from tests.verification import record

BETA = math.radians(30)
AX2 = (math.cos(BETA), math.sin(BETA), 0.0)


def cv(ax_j=AX2, i="in", j="out"):
    return {"id": "C", "type": "constant_velocity", "body_i": i, "body_j": j, "point_mm": [0, 0, 0],
            "axis_i": [1, 0, 0], "axis_j": list(ax_j)}


def universal():
    return {"id": "C", "type": "universal", "body_i": "in", "body_j": "out", "point_mm": [0, 0, 0],
            "axis_i": [0, 1, 0], "axis_j": [0, 0, 1]}


def shafts(joint, ax2=AX2, kind="kinematic", inertia=1e-4, forces=(), steps=360):
    return model([box("in", 0.5, (-50, 0, 0), inertia), box("out", 0.5, (50 * ax2[0], 50 * ax2[1], 50 * ax2[2]), inertia)],
                 [rev("A", "ground", "in", (-100, 0, 0), (1, 0, 0)),
                  rev("B", "ground", "out", (100 * ax2[0], 100 * ax2[1], 100 * ax2[2]), ax2), joint],
                 [{"id": "m", "joint": "A", "dof": "rotation", "speed": 60}], forces,
                 analysis_={"type": kind, "end_time_s": 1, "output_steps": steps})


def dof(d):
    return next(v for v in d["verification"] if v["key"] == "dof")


def test_constant_velocity_leaves_two_rotations():
    md = model([box("out", 0.5, (50, 0, 0))], [cv(i="ground")], analysis_={"type": "dynamic", "end_time_s": 0.05})
    v = dof(run_model(md)[0])
    assert v["value"] == 2 and v["redundant"] == 0 and v["status"] == "pass"
    assert DOF_OF["constant_velocity"] == 2


def test_output_speed_equals_input_at_30_degrees():
    data, _ = run_model(shafts(cv()))
    w2 = np.array(data["bodies"]["out"]["w_deg_s"]) @ np.array(AX2)
    err = float(np.max(np.abs(w2 / 360.0 - 1.0)))
    record(("恒速副 30° 速比误差", "CV joint speed ratio error at 30°"), err, 0.0, tol=1e-9, formula="ω_out / ω_in = 1")
    assert err < 1e-9
    # 同一个模型换成万向副：速比在 cos β 与 1 / cos β 之间（见 test_mbd_dae），说明两者确实不同
    data_u, _ = run_model(shafts(universal()))
    ru = np.array(data_u["bodies"]["out"]["w_deg_s"]) @ np.array(AX2) / 360.0
    assert ru.min() == pytest.approx(math.cos(BETA), rel=1e-4) and ru.max() == pytest.approx(1 / math.cos(BETA), rel=1e-4)


def test_input_torque_equals_load_torque():
    load = [{"id": "load", "type": "torque", "body": "out", "tx_n_m": -0.5 * AX2[0], "ty_n_m": -0.5 * AX2[1], "tz_n_m": 0.0}]
    d, _ = run_model(shafts(cv(), inertia=1e-9, forces=load, steps=90))
    e = np.abs(np.array(d["motions"]["m"]["effort"]))
    record(("恒速副输入力矩", "CV input torque"), float(e.mean()), 0.5, tol=1e-6, formula="T_in = T_out（功率守恒，速比 1）")
    assert np.max(np.abs(e - 0.5)) < 1e-6
    # 万向副：T_in = T_out · ω_out / ω_in（转动惯量取 1e-9 kg·m²，惯性力矩可忽略）
    du, _ = run_model(shafts(universal(), inertia=1e-9, forces=load, steps=90))
    eu = np.abs(np.array(du["motions"]["m"]["effort"]))
    ru = np.array(du["bodies"]["out"]["w_deg_s"]) @ np.array(AX2) / 360.0
    assert np.max(np.abs(eu - 0.5 * ru)) < 1e-4
    assert eu.max() - eu.min() > 0.1


def test_collinear_shafts_turn_together():
    d, _ = run_model(shafts(cv((1, 0, 0)), ax2=(1, 0, 0)))
    w_in = np.array(d["bodies"]["in"]["w_deg_s"])
    w_out = np.array(d["bodies"]["out"]["w_deg_s"])
    assert np.max(np.abs(w_out - w_in)) < 1e-9
    assert np.max(np.abs(w_out[:, 0] - 360.0)) < 1e-9


def test_ninety_degrees_and_drives_are_rejected():
    with pytest.raises(ModelError, match="90°"):
        run_model(shafts(cv((0, 1, 0)), ax2=(0, 1, 0)))
    md = shafts(cv())
    md["motions"].append({"id": "bad", "joint": "C", "dof": "rotation", "speed": 10})
    with pytest.raises(ModelError, match="不能加"):
        run_model(md)

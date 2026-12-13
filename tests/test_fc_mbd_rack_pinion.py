"""齿轮齿条从真的 FreeCAD 装配体来（wenquest-cad 细则-0.7.6 第十节 ①）：RackPinion 关节 + 转动副 + 移动副 → 传动比约束；
小齿轮 60 rpm、节圆半径 20 mm、齿条在上方：齿条速度 −2π·20 = −125.66 mm/s（沿 x）"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_assembly import (  # noqa: F401 — env 是 fixture
    box,
    env,
    export,
    ground,
    joint,
    run,
)

pytestmark = pytest.mark.freecad


def test_rack_pinion_joint_from_assembly(env):  # noqa: F811
    e = env
    App = e["App"]
    frame = box(e, "Frame", (10, 10, 10), (-5, -60, -5))
    ground(e, frame)
    pin = box(e, "Pinion", (10, 10, 10), (-5, -5, 0))
    rack = box(e, "Rack", (40, 5, 10), (-20, 17.5, 0))
    joint(e, "RP", 1, frame, pin, (0, 0, 0))
    joint(e, "SL", 3, frame, rack, (0, 20, 5), (1, 0, 0))
    rp = joint(e, "G", e["JO"].JointTypes.index("RackPinion"), rack, pin, (0, 20, 5), (1, 0, 0))
    rp.Placement2 = pin.Placement.inverse() * App.Placement(App.Vector(0, 0, 0), App.Rotation())
    rp.Distance = 20.0
    e["doc"].recompute()
    model, msgs = export(e)
    assert len(model["couplers"]) == 1 and any("纯滚动" in m for m in msgs), msgs
    model["gravity_mm_s2"] = [0, 0, 0]
    rid = next(j["id"] for j in model["joints"] if j["type"] == "revolute")
    model["motions"] = [{"id": "m", "joint": rid, "dof": "rotation", "speed": 60}]
    model["analysis"] = {"type": "kinematic", "end_time_s": 0.1, "output_steps": 10}
    d = run(model)
    rb = next(b["id"] for b in model["bodies"] if "Rack" in b.get("source", ""))
    x = np.array(d["bodies"][rb]["cm_mm"])[:, 0]
    v = (x[-1] - x[0]) / (d["times_s"][-1] - d["times_s"][0])
    assert v == pytest.approx(-2 * math.pi * 20.0, rel=1e-6)

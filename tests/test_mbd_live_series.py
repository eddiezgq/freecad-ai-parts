"""边算边画（wenquest-cad 细则-0.7.6 第十一节 ⑤，对标 Adams 1.17、2.2）：算线程里分段交出的结果，拼起来和算完的结果逐点一致。"""

from __future__ import annotations

import numpy as np

from analysis.mbd.dae import run as R
from analysis.mbd.dae import solve as SV
from tests.test_mbd_dae import box, model, rev


def _pendulum():
    m = model([box("bar", 0.2, (50, 0, 0))], [rev("J", "ground", "bar", (0, 0, 0), axis=(0, 1, 0))],
              analysis_={"type": "dynamic", "end_time_s": 0.5, "output_steps": 200})
    m["measures"] = [{"id": "ang", "type": "joint_angle", "joint": "J"}]
    return m


def test_live_series_pieces_add_up_to_the_final_result():
    pieces, state = [], {"i0": 0}

    def on_record(rec):
        part = R.live_series(rec, state["i0"])
        if part is not None:
            state["i0"] = part["end"]
            pieces.append(part)

    with SV.live(lambda t, q: None, every_s=0.0, on_record=on_record, record_every_s=0.0):
        data, _ = R.run_model(_pendulum())
    assert len(pieces) > 1
    t = [x for p in pieces for x in p["times_s"]]
    n = len(t)
    assert 1 < n <= len(data["times_s"]) and np.allclose(t, data["times_s"][:n])
    cm = [x for p in pieces for x in p["bodies"]["bar"]["cm_mm"]]
    assert np.allclose(cm, data["bodies"]["bar"]["cm_mm"][:n], rtol=0, atol=1e-12)
    ang = [x for p in pieces for x in p["measures"]["ang"]["values"]]
    assert np.allclose(ang, data["measures"]["ang"]["values"][:n], rtol=0, atol=1e-12)
    f = [x for p in pieces for x in p["joints"]["J"]["force_n"]]
    assert np.allclose(f, data["joints"]["J"]["force_n"][:n], rtol=0, atol=1e-12)


def test_no_hook_no_cost():
    with SV.live(lambda t, q: None):
        data, _ = R.run_model(_pendulum())
    assert len(data["times_s"]) == 201

"""计算中实时显示（对标 Adams 2.2，问渠 CAD 0.7.3）：求解器边算边把时刻、位形交给界面；按“停止”停在下一个输出点，
已算的部分照常出结果并标“没算完”；暂停 = 回调不返回（这里用短暂阻塞模拟）。不联网、不调用 LLM。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from analysis.mbd.dae import run as R
from analysis.mbd.dae import solve as S

FIX = Path(__file__).resolve().parent / "fixtures" / "mbd-model" / "valid"


def _model(name, typ=None, integ=None):
    m = json.loads((FIX / name).read_text(encoding="utf-8"))["instance"]
    if typ:
        m["analysis"]["type"] = typ
    if integ:
        m["analysis"]["integrator"] = integ
    m["analysis"]["end_time_s"] = 1.0
    m["analysis"]["output_steps"] = 100
    return m


@pytest.mark.parametrize("integ", ["DOP853", "HHT"])
def test_live_callback_sees_time_advance_and_full_run_unchanged(integ):
    seen = []
    m = _model("pendulum.json", "dynamic", integ)
    ref, _ = R.run_model(m)
    with S.live(lambda t, q: seen.append((t, len(q))), every_s=0.0):
        data, _ = R.run_model(_model("pendulum.json", "dynamic", integ))
    assert len(seen) > 50 and seen[-1][0] == pytest.approx(1.0)
    assert data["bodies"] == ref["bodies"]                       # 看着算不改变结果


@pytest.mark.parametrize("typ,name,integ", [("dynamic", "pendulum.json", "DOP853"), ("dynamic", "pendulum.json", "HHT"),
                                            ("kinematic", "slider_crank_all_d1.json", None)])
def test_stop_keeps_what_was_computed_and_says_it_did_not_finish(typ, name, integ):
    def cb(t, q):
        return "stop" if t >= 0.3 else None
    with S.live(cb, every_s=0.0):
        data, msgs = R.run_model(_model(name, typ, integ))
    t = data["times_s"]
    assert 0.29 <= t[-1] < 0.5 and len(t) < 101
    assert any("停止" in x for x in msgs)
    comp = [v for v in data.get("verification", []) if v.get("key") == "completed"]
    assert comp and comp[0]["status"] != "pass"


def test_pause_blocks_the_solver_until_released():
    state = {"n": 0, "slept": 0.0}

    def cb(t, q):
        state["n"] += 1
        if state["n"] == 3:                                  # “暂停” 0.3 s 再继续
            t0 = time.monotonic()
            time.sleep(0.3)
            state["slept"] = time.monotonic() - t0
    with S.live(cb, every_s=0.0):
        data, _ = R.run_model(_model("pendulum.json", "dynamic", "DOP853"))
    assert state["slept"] >= 0.3 and data["times_s"][-1] == pytest.approx(1.0)

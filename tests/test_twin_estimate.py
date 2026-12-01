"""数字孪生的状态估计、参数识别、变化检测（《多体动力学》书第 48 章线索第 88 条；问渠 CAD 0.7 细则第 3 项）。

书里的对象（本书设定，量测是合成的）：竖直面内的摆臂，臂 5 kg、质心 0.3 m、按 0.6 m 均匀杆算惯量，0.6 m 处挂负载；
粘性摩擦 1 N·m·s/rad，库仑摩擦 fc（tanh 平滑，0.01 rad/s）；θ = 0.8 sin(πt)（周期 2 s），1 kHz 采 300 s，
角度噪声 2e-5 rad、力矩噪声 0.3 N·m。60 s 时负载 0 → 3 kg；120–240 s 库仑摩擦 2 → 4 N·m 线性增加。
书的结果：角加速度误差均方根 0.387 rad/s²；记忆 10 s 时 110 s 认出 2.98 kg、60 s 后摩擦误差均方根 0.119 N·m；
报警 62 s（负载，一个周期内）、124 s（摩擦，增 0.067 N·m）……；无变化 300 s 误报 0。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from analysis import twin as WT
from analysis.twin import estimate as E

FS, G0 = 1000.0, 9.81
MA, LA, L, FV, A, W, EPS = 5.0, 0.3, 0.6, 1.0, 0.8, np.pi, 0.01


def J_of(mp):
    return MA * L ** 2 / 3 + mp * L ** 2


def G_of(mp):
    return G0 * (MA * LA + mp * L)


def scenario(change=True, seed=48):
    t = np.arange(0.0, 300.0, 1 / FS)
    th, om, al = A * np.sin(W * t), A * W * np.cos(W * t), -A * W ** 2 * np.sin(W * t)
    mp = np.where(change & (t >= 60.0), 3.0, 0.0)
    fc = np.full_like(t, 2.0)
    if change:
        fc = np.where(t < 120, 2.0, np.where(t > 240, 4.0, 2.0 + 2.0 * (t - 120) / 120))
    tau = J_of(mp) * al + G_of(mp) * np.cos(th) + FV * om + fc * np.tanh(om / EPS)
    rng = np.random.default_rng(seed)
    z, y = th + rng.normal(0, 2e-5, t.size), tau + rng.normal(0, 0.3, t.size)
    return {"t": t, "th": th, "om": om, "al": al, "mp": mp, "fc": fc,
            "est": {"instance": "j2", "samples": {"t_s": t, "angle_rad": z, "torque_nm": y}, "period_s": 2.0}}


@pytest.fixture(scope="module")
def changed():
    sc = scenario()
    return sc, E.run(sc["est"])


def test_kalman_acceleration_error_and_steady_gain():
    sc = scenario()
    xe = E.states(sc["est"])
    e = xe[5000:, 2] - sc["al"][5000:]
    assert np.sqrt(np.mean(e ** 2)) == pytest.approx(0.387, abs=0.02)


def test_identification_load_and_friction(changed):
    sc, out = changed
    t = np.asarray(out["identified"]["t_s"])
    vals = np.asarray(out["identified"]["values"])
    k = int(np.searchsorted(t, 110.0))
    mp = (vals[k, 1] - G0 * MA * LA) / (G0 * L)
    assert mp == pytest.approx(2.98, abs=0.03)
    sel = t >= 60.0                                                      # 库仑摩擦的跟踪误差（书：0.119 N·m）
    rms = np.sqrt(np.mean((vals[sel, 3] - np.interp(t[sel], sc["t"], sc["fc"])) ** 2))
    assert rms == pytest.approx(0.12, abs=0.03)
    assert out["kalman"]["gain_rel_err"] < 1e-6


def test_alarms_load_within_one_cycle_and_friction(changed):
    sc, out = changed
    al = out["alarms"]
    assert al[0]["t_s"] - 60.0 <= 2.0 and al[0]["kind"] == "负载等偏差"
    fr = next(a for a in al if a["t_s"] > 120 and "摩擦" in a["kind"])
    dfc = float(np.interp(fr["t_s"], sc["t"], sc["fc"]) - 2.0)
    assert dfc == pytest.approx(0.067, abs=0.01)


def test_no_change_no_false_alarm():
    sc = scenario(change=False, seed=49)
    assert E.run(sc["est"])["alarms"] == []


def test_records_feed_the_life_module(changed):
    _, out = changed
    recs = out["records"]
    assert len(recs) == len(out["alarms"]) + 1 and all(r["source"] == "estimate" for r in recs)
    assert recs[0]["to_s"] == out["alarms"][0]["t_s"]
    assert recs[0]["identified"]["gravity_nm"] == pytest.approx(G_of(0), rel=0.02)
    assert recs[-1]["identified"]["gravity_nm"] == pytest.approx(G_of(3.0), rel=0.02)
    assert recs[-1]["output_torque_avg_nm"] > recs[0]["output_torque_avg_nm"]       # 加了负载
    assert sum(r["hours"] for r in recs) == pytest.approx(300 / 3600, rel=1e-3)


def test_twin_run_with_estimate():
    comp = json.loads((Path(__file__).resolve().parent.parent / "data/library/reducer/reducer.harmonic-drive-llc.csf-25-100-2uh.json")
                      .read_text(encoding="utf-8"))
    sc = scenario()
    est = dict(sc["est"], hours_per_s=2000 / 300)                   # 300 s 的量测当作 2000 h 的运行
    r = WT.run({"parts": [{"instance": "j2", "component": comp}], "records": [], "estimate": est})
    assert r["status"] != "failed"
    d = r["data"]
    assert d["parts"][0]["hours"] == pytest.approx(2000, rel=1e-3) and d["parts"][0]["status"] in ("ok", "warn", "severe")
    assert any("编码器噪声" in x for x in d["estimate"]["defaults"])
    assert r["setup"]["estimate"]["samples"].endswith("个点")


def test_missing_instance_or_samples_is_a_setup_error():
    comp = {"id": "x", "category": "reducer", "params": {}}
    r = WT.run({"parts": [{"instance": "j2", "component": comp}], "estimate": {"instance": "j2"}})
    assert r["status"] == "failed" and "samples" in r["messages"][0]
    r = WT.run({"parts": [{"instance": "j2", "component": comp}], "estimate": {"instance": "j9", "samples": {}}})
    assert r["status"] == "failed" and "j9" in r["messages"][0]

"""事实清单加“为什么”（《多体动力学》书第 45 章线索第 84 条；问渠 CAD 0.7 细则第 2 项）。

用书里的 R1（竖直两杆臂，五次多项式各转 90° 与 −45°，1 s，运动学）：
- 峰值时刻、同类最大者之比与独立计算一致；
- 重力份额：同一模型重力置零再算一遍，差 = 解析的重力矩（运动学分析严格叠加，相对误差 < 1e-9）；
- 程序算好的原因给到 AI，照着说的解释逐句核对全部通过、没有交人看的。
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from analysis.mbd.dae.run import run_model
from assist import mbd_report as R
from tests.test_mbd_report_sentences import ARM


@pytest.fixture(scope="module")
def ctx():
    data, _ = run_model(ARM)
    return data, R.facts(data), R.insight(ARM, data)


def test_peak_time_and_ratio_facts(ctx):
    data, F, _ = ctx
    t = np.asarray(data["times_s"])
    for mid in ("d1", "d2"):
        e = np.asarray(data["motions"][mid]["effort"])
        assert F[f"drive_{mid}_peak_t"]["value"] == t[int(np.argmax(np.abs(e)))]
        assert R.apply_op(data, F[f"drive_{mid}_peak_t"]["ptr"], F[f"drive_{mid}_peak_t"]["op"]) == F[f"drive_{mid}_peak_t"]["value"]
    p1, p2 = (np.max(np.abs(data["motions"][m]["effort"])) for m in ("d1", "d2"))
    assert F["ratio_drive_d1_d2"]["value"] == pytest.approx(p1 / p2, rel=1e-12)
    f1, f2 = (np.max(np.linalg.norm(data["joints"][j]["force_n"], axis=1)) for j in ("j1", "j2"))
    assert F["ratio_force_j1_j2"]["value"] == pytest.approx(f1 / f2, rel=1e-12)


def test_gravity_share_is_exact_superposition(ctx):
    data, _, _ = ctx
    m0 = json.loads(json.dumps(ARM))
    m0["gravity_mm_s2"] = [0.0, 0.0, 0.0]
    d0, _ = run_model(m0)
    t = np.asarray(data["times_s"])
    s = 10 * t ** 3 - 15 * t ** 4 + 6 * t ** 5
    th1, th2 = np.radians(90 * s), np.radians(-45 * s)
    g = 9.81
    tau1 = g * (4.0 * 0.2 * np.cos(th1) + 2.0 * (0.4 * np.cos(th1) + 0.15 * np.cos(th1 + th2)))
    tau2 = g * 2.0 * 0.15 * np.cos(th1 + th2)
    for mid, tau in (("d1", tau1), ("d2", tau2)):
        grav = np.asarray(data["motions"][mid]["effort"]) - np.asarray(d0["motions"][mid]["effort"])
        assert np.max(np.abs(grav - tau)) < 1e-9 * np.max(np.abs(tau))          # 相对误差


def test_why_lines_go_to_the_ai(ctx):
    data, F, I = ctx
    req = R.build_request(data, F, I=I)
    assert R.PROMPT_VERSION == "mbd-explain/2"
    assert "程序算好的原因" in req["user"]
    assert "峰值出现在 {{drive_d1_peak_t}} 时刻，出现在加速段，有正有负，峰值主要来自重力" in req["user"]
    assert "驱动最大的是 d1，最小的是 d2；与其余之比见 {{ratio_drive_d1_d2}}" in req["user"]
    assert "模型含：无；不含：摩擦、阻尼、弹簧、接触、柔性" in req["user"]


class _Fake:
    def __init__(self, paras):
        self.paras = paras

    def complete(self, req):
        self.req = req
        return {"tool_input": {"paragraphs": self.paras}, "model": "fake", "id": "r1"}


def test_explanation_following_the_reasons_passes_without_review(ctx):
    data, F, _ = ctx
    paras = ["驱动 d1 的力矩峰值为 {{drive_d1_peak}}，峰值时刻为 {{drive_d1_peak_t}}，出现在加速段。驱动 d1 的峰值主要来自重力。",
             "驱动 d1 的力矩有正有负。驱动 d2 的力矩始终为正。j1 的反力是所有运动副中最大的，为 {{joint_j1_force}}。",
             "驱动 d1 与 d2 的峰值之比为 {{ratio_drive_d1_d2}}。各项核查都通过。计算没有考虑摩擦。"]
    out = R.explain(data, F, _Fake(paras), mbd_model=ARM)
    assert out["paragraphs"] == paras and not out["rejected"] and not out["review"]
    assert math.isfinite(F["ratio_drive_d1_d2"]["value"])


def test_ratio_skips_values_at_noise_level():
    """0.7 走查（2026-12-02）：一句话起草的曲柄滑块（冗余约束删掉的方向反力矩是 1e-29 量级的噪声），
    “最大反力矩之比”算出 5e29——AI 照着说就是笑话。比最大者小一百万倍以上的当作 0、不算比值（同原来对 0 的处理）"""
    d = {"joints": {"a": {"force_n": [[1, 0, 0]], "torque_n_m": [[10, 0, 0]]},
                    "b": {"force_n": [[0.5, 0, 0]], "torque_n_m": [[1e-20, 0, 0]]},
                    "c": {"force_n": [[0.2, 0, 0]], "torque_n_m": [[2, 0, 0]]}}}
    F = R.facts(d)
    assert F["ratio_torque_a_c"]["value"] == pytest.approx(5.0)
    assert "ratio_torque_a_b" not in F
    assert F["ratio_force_a_b"]["value"] == pytest.approx(2.0)

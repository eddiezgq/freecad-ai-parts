"""细则-F13 PR ⑥：分析设置的参数文字（随机振动、响应谱、完全法瞬态）、结果曲线、报告。不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from freecad_addon.fc import fem_curves as C
from freecad_addon.fc import fem_setup as S


def test_step_parameters_round_trip():
    rows = {
        "random": ("方向=0, 0, 1；功率谱表 频率 Hz:(m/s²)²/Hz=5:1, 2000:1.5；阻尼比=0.02",
                   {"type": "random", "direction": [0, 0, 1], "damping_ratio": 0.02,
                    "asd": [{"frequency_hz": 5, "asd_m2_s4_per_hz": 1}, {"frequency_hz": 2000, "asd_m2_s4_per_hz": 1.5}]}),
        "response_spectrum": ("谱表 频率 Hz:加速度 m/s²=1:10, 33:4；阻尼比=0.05；方向=1, 0, 0 / 0, 0, 1 * 0.65；各阶合并=SRSS；补缺失质量=否；零周期加速度 m/s²=4",
                              {"type": "response_spectrum", "damping_ratio": 0.05, "mode_combination": "srss", "missing_mass": False, "zpa_m_s2": 4,
                               "spectrum": [{"frequency_hz": 1, "accel_m_s2": 10}, {"frequency_hz": 33, "accel_m_s2": 4}],
                               "directions": [{"direction": [1, 0, 0]}, {"direction": [0, 0, 1], "scale": 0.65}]}),
        "transient_direct": ("结束时间 s=0.02；输出间隔 s=0.001；步长上限 s=0.0005；幅值表 时间:系数=0:1, 1:1；瑞利阻尼 阻尼比,频率1,频率2=0.02, 50, 500；大变形=是；步长核查=否",
                             {"type": "transient", "method": "direct", "end_time_s": 0.02, "time_step_s": 0.001, "max_increment_s": 0.0005, "large_deformation": True,
                              "increment_check": False, "amplitude": [{"time_s": 0, "factor": 1}, {"time_s": 1, "factor": 1}],
                              "rayleigh": {"damping_ratio": 0.02, "f1_hz": 50, "f2_hz": 500}})}
    for kind, (text, want) in rows.items():
        st = S.step_of(kind, S.parse_params(kind, text))
        assert st == want
        assert S.step_kind(st) == kind
        assert S.step_of(kind, S.parse_params(kind, S.format_params(st))) == want       # 写回面板再读，不走样


def test_shortest_period_becomes_increment():
    p = S.parse_params("transient_direct", "最短周期 s=0.02")
    assert p == {"max_increment_s": 0.001}
    with pytest.raises(S.SetupError, match="只写一样"):
        S.parse_params("transient_direct", "步长上限 s=0.001；最短周期 s=0.02")


@pytest.mark.parametrize(("kind", "text"), [("random", "方向=0, 1"), ("response_spectrum", "谱表 频率 Hz:加速度 m/s²=1:10"),
                                            ("response_spectrum", "方向=1, 0"), ("response_spectrum", "各阶合并=abs"), ("transient_direct", "瑞利阻尼 阻尼比,频率1,频率2=0.02")])
def test_wrong_values_are_refused(kind, text):
    with pytest.raises(S.SetupError, match="写得不对"):
        S.parse_params(kind, text)


def _direct():
    return {"id": "t", "type": "transient", "method": "direct", "times_s": [0, 1, 2], "u_max_curve_mm": [0, 1, 0.5], "vm_max_curve_mpa": [0, 9, 4],
            "contact_forces": [{"id": "c1", "normal_force_n": [None, 5, 0]}], "u_max_mm": 1, "u_max_time_s": 1, "vm_max_mpa": 9, "vm_max_time_s": 1,
            "probes": [], "nodes": 10, "elements": 5, "u_max_at_mm": [1, 2, 3], "vm_max_at_mm": [0, 0, 0], "notes": ["没有给阻尼：自由振动不会衰减"],
            "increment_check": {"u_max_mm": 1.01, "vm_max_mpa": 9.1}, "trust": {"verdict": "pass", "items": [{"name": "步长", "verdict": "pass", "text": "没有做步长减半核查，步长够不够细没有核实"}]}}


def _linear():
    import numpy as np

    from analysis.fea import linearize as LN

    s = np.zeros((LN.N_POINTS, 6))
    x = np.linspace(0, 10, LN.N_POINTS)
    s[:, 1] = 100 + 20 * (1 - x / 5)
    m, b = LN.split(s, 10.0)
    names = ("radial", "hoop", "axial", "radial_hoop", "hoop_axial", "axial_radial")
    f = lambda v: {**LN._named(v, names), **LN.equivalents(v)}
    return {"id": "scl1", "thickness_mm": 10.0, "membrane": f(m), "bending_start": f(b), "membrane_bending": [f(m + b), f(m - b)], "peak": [f(s[0] - m - b), f(s[-1] - m + b)],
            "curve": {"distance_mm": list(x), "hoop": list(s[:, 1])}, "assessment": {"verdict": "pass", "text": "各项都不超过限值"}, "warnings": []}


def test_curves(tmp_path):
    res = {"data": {"steps": [_direct(), {"id": "s", "type": "static", "linearized": [_linear(), {"id": "x", "error": "两个端点重合"}]},
                              {"id": "r", "type": "response_spectrum", "modes": [{"hz": 5, "accel_m_s2": 10}, {"hz": 50, "accel_m_s2": 4}]}]}}
    items = C.charts(res)
    assert [i["step"] for i in items] == ["t", "t", "t", "s", "r"]
    assert items[3]["y2"][0] == pytest.approx(120) and items[3]["y2"][-1] == pytest.approx(80)
    assert C.draw(items, tmp_path / "c.png").stat().st_size > 5000


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_covers_new_steps(tmp_path, lang):
    """报告里四种动力学步、线性化都有数，数字都在出处账里；英文版不剩中文"""
    from docx import Document

    from assist import fea_report as R
    from tests.test_assist_fea_report import ROOT, _docx_text

    s, r = R.load_fixture(R.fixture_names()[0])
    keep = [x for x in r["data"]["steps"] if x["type"] == "static"][:1]
    base = {"nodes": 10, "elements": 5, "damping_ratio": 0.05, "trust": {"verdict": "unknown", "items": [
        {"name": "模态够不够", "verdict": "unknown", "text": "没有读到有效质量", "fix": "加阶数"}]}}
    rs = {**base, "id": "r1", "type": "response_spectrum", "u_max_mm": 0.12, "vm_max_mpa": 33.1, "base_force_n": [1.5, 0.0, 2.5], "u_max_at_mm": [0, 0, 1], "vm_max_at_mm": [0, 0, 2],
          "modes": [{"mode": 1, "hz": 12.5, "accel_m_s2": 9.1}], "notes": ["没有分离中频段的刚性响应（Gupta、Lindley-Yow 法）"]}
    rv = {**base, "id": "r2", "type": "random", "u_rms_max_mm": 0.02, "vm_rms_max_mpa": 3.3, "vm_3sigma_mpa": 9.9}
    keep[0]["linearized"] = [_linear(), {"id": "x", "error": "两个端点重合", "assessment": {"verdict": "unknown", "text": "两个端点重合"}}]
    r["data"]["steps"] = [*keep, rs, rv, _direct()]
    s["steps"] = [{"id": keep[0]["id"], "type": "static"}, {"id": "r1", "type": "response_spectrum"}, {"id": "r2", "type": "random"}, {"id": "t", "type": "transient", "method": "direct"}]
    r["setup"] = s
    got = R.build(s, r, tmp_path / "a.docx", base_dir=ROOT, lang=lang)
    text = _docx_text(got["docx"])
    assert "33.1" in text and "120" in text and "scl1" in text and "9.9" in text and "12.5" in text
    want = ("应力线性化", "响应谱", "随机振动", "瞬态（完全法）") if lang == "zh" else ("Stress linearization", "Response spectrum", "Random vibration", "Full transient")
    for w in want:
        assert w.lower() in text.lower(), w
    assert Document(str(got["docx"])).tables

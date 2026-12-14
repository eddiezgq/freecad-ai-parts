"""结果曲线（细则-F2.5 G2、G3）与分析步参数的文字写法：不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from freecad_addon.fc import fem_curves as C
from freecad_addon.fc import fem_setup as S


def test_harmonic_and_transient_charts_take_numbers_from_the_result(tmp_path):
    res = {"data": {"steps": [
        {"id": "h1", "type": "harmonic", "frequencies_hz": [10, 50, 100], "u_amp_max_mm": [0.1, 2.0, 0.3],
         "vm_amp_max_mpa": [5, 80, 9], "peak": {"frequency_hz": 50, "u_amp_mm": 2.0}, "stress_peak": {"frequency_hz": 50, "vm_amp_max_mpa": 80}},
        {"id": "t1", "type": "transient", "times_s": [0, 0.1], "probes": [{"id": "p1", "u_mm": [[0, 3], [0, 4], [0, 0]]}]},
        {"id": "s1", "type": "static"}]}}
    items = C.charts(res)
    assert [c["step"] for c in items] == ["h1", "h1", "t1"]
    assert items[0]["y"] == [0.1, 2.0, 0.3] and items[0]["mark"] == (50, 2.0)
    assert items[1]["y"] == [5, 80, 9] and items[1]["mark"] == (50, 80)
    assert items[2]["y"] == pytest.approx([0, 5])
    png = C.draw(items, tmp_path / "c.png")
    assert png.is_file() and png.stat().st_size > 5000
    assert C.charts({"data": {"steps": [{"id": "s1", "type": "static"}]}}) == []


def test_thermal_series_chart():
    res = {"data": {"series": [[0.0, 20, 20], [1.0, 80, 40], [2.0, 95, 60]]}}
    (c,) = C.thermal_charts(res)
    assert c["x"] == [0.0, 1.0, 2.0] and c["y"] == [20, 80, 95] and c["y2"] == [20, 40, 60]
    assert C.thermal_charts({"data": {}}) == []


def test_step_params_round_trip_and_errors():
    st = {"id": "h1", "type": "harmonic", "f_min_hz": 10.0, "f_max_hz": 2000.0, "damping_ratio": 0.02, "n_points": 200}
    text = S.format_params(st)
    assert text == "最低频率 Hz=10；最高频率 Hz=2000；阻尼比=0.02；点数=200"
    assert S.parse_params("harmonic", text) == {k: v for k, v in st.items() if k not in ("id", "type")}
    tr = S.parse_params("transient", "结束时间 s=0.1; 时间步长 s=0.001；阻尼比=0.02；幅值表 时间:系数=0:0, 0.001:1")
    assert tr["amplitude"] == [{"time_s": 0.0, "factor": 0.0}, {"time_s": 0.001, "factor": 1.0}]
    assert S.parse_params("static", "大变形=是；组合=c1") == {"large_deformation": True, "combination": "c1"}
    assert S.parse_params("static", "大变形=否") == {}
    with pytest.raises(S.SetupError, match="没有参数"):
        S.parse_params("modal", "阻尼比=0.02")
    with pytest.raises(S.SetupError, match="写得不对"):
        S.parse_params("harmonic", "最低频率 Hz=十")
    with pytest.raises(S.SetupError, match="名字=值"):
        S.parse_params("harmonic", "10")


def test_step_params_in_english(monkeypatch):
    from assist import i18n

    monkeypatch.setattr(i18n, "lang", lambda: "en")
    st = {"id": "s1", "type": "static", "large_deformation": True}
    assert S.format_params(st) == "large deformation=yes"
    assert S.parse_params("harmonic", "Min frequency Hz=10; Max frequency Hz=2000; Damping ratio=0.02") == \
        {"f_min_hz": 10.0, "f_max_hz": 2000.0, "damping_ratio": 0.02}
    assert S.parse_params("harmonic", "f_min_hz=5") == {"f_min_hz": 5.0}

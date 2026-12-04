"""曲线运算与 CSV 导出（问渠 CAD 0.7.4，对标 Adams 3.10、3.11）：对解析解"""

import csv
import io
import math

import numpy as np
import pytest

from freecad_addon.core import mbd_curves as C

T = np.linspace(0.0, 2.0, 2001)          # 1 kHz 采样
W = 2 * math.pi * 5.0                    # 5 Hz


def test_derivative_of_sine_is_cosine():
    d = np.asarray(C.derivative(T, np.sin(W * T)))
    assert np.max(np.abs(d - W * np.cos(W * T))) < 1e-3 * W


def test_derivative_on_uneven_time():
    t = np.sort(np.concatenate([[0, 1], np.random.default_rng(1).uniform(0, 1, 400)]))
    d = np.asarray(C.derivative(t, t ** 2))
    assert np.max(np.abs(d - 2 * t)) < 1e-9


def test_integral_back_to_the_function():
    y = np.asarray(C.integral(T, W * np.cos(W * T)))
    assert y[0] == 0.0
    assert np.max(np.abs(y - np.sin(W * T))) < 1e-4


def test_integral_of_derivative_round_trip():
    y = 3 + np.sin(W * T) + 0.5 * T ** 2
    back = np.asarray(C.integral(T, C.derivative(T, y))) + y[0]
    assert np.max(np.abs(back - y)) < 5e-4                      # 差分、梯形各一阶 O(dt²) 误差累积（实测 2.5e-4）


def test_fft_peak_frequency_and_amplitude():
    y = 2.5 * np.sin(W * T) + 0.4 * np.sin(2 * math.pi * 40 * T) + 7.0
    f, a, peak = C.fft(T, y)
    assert peak == pytest.approx(5.0, abs=0.5)                  # 频率分辨率 0.5 Hz
    k = int(np.argmin(np.abs(np.asarray(f) - 5.0)))
    assert a[k] == pytest.approx(2.5, rel=0.02)                 # 汉宁窗相干增益还原后，峰值 = 振幅
    k40 = int(np.argmin(np.abs(np.asarray(f) - 40.0)))
    assert a[k40] == pytest.approx(0.4, rel=0.05)
    assert a[0] < 1e-6 * 7                                      # 去了均值


def test_lowpass_keeps_slow_kills_fast():
    slow, fast = np.sin(W * T), 0.5 * np.sin(2 * math.pi * 200 * T)
    y = np.asarray(C.lowpass(T, slow + fast, 20.0))
    mid = slice(200, -200)                                      # 两端过渡段不比
    assert np.max(np.abs(y[mid] - slow[mid])) < 0.01            # 5 Hz 不衰减、不移相（零相位）
    _f, a, _p = C.fft(T, y)
    k = int(np.argmin(np.abs(np.asarray(_f) - 200.0)))
    assert a[k] < 0.5 * 1e-3                                    # 200 Hz 衰减到千分之一以下（4 阶，10 倍截止频率）


def test_lowpass_cutoff_checked():
    with pytest.raises(C.CurveError, match="截止频率要低于"):
        C.lowpass(T, np.sin(W * T), 600.0)
    with pytest.raises(C.CurveError, match="大于 0"):
        C.lowpass(T, np.sin(W * T), 0)


def test_bad_input():
    with pytest.raises(C.CurveError, match="点太少"):
        C.derivative([0, 1], [0, 1])
    with pytest.raises(C.CurveError, match="递增"):
        C.integral([0, 1, 1], [0, 1, 2])
    with pytest.raises(C.CurveError, match="点数"):
        C.derivative([0, 1, 2], [0, 1])


def test_units_and_names():
    assert C.unit_of("derivative", "mm") == "mm/s"
    assert C.unit_of("derivative", "mm/s") == "mm/s²"
    assert C.unit_of("integral", "mm/s²") == "mm/s"
    assert C.unit_of("integral", "N") == "N·s"
    assert C.unit_of("lowpass", "N") == "N"
    name, unit, v = C.apply("derivative", "crank 质心 x（mm）", "mm", T, T)
    assert name == "crank 质心 x（mm） → 微分（mm/s）" and unit == "mm/s" and len(v) == len(T)
    assert C.name_of("lowpass", "接触 c 法向力（N）", "N", 50.0) == "接触 c 法向力（N） → 低通 50 Hz"


def test_names_translate():
    from assist.i18n import t

    assert t("crank 质心 x（mm） → 微分（mm/s）", "en") == "crank centre of mass x (mm) → derivative (mm/s)"
    assert t("接触 c 法向力（N） → 低通 50 Hz", "en") == "Contact c normal force (N) → low-pass 50 Hz"


def test_csv_round_trip(tmp_path):
    curves = {"a（mm）": ("mm", [1.0, 2.0, 3.0]), "b（N）": ("N", [0.5, float("nan"), 1.5])}
    p = tmp_path / "out.csv"
    C.write_csv(p, [0.0, 0.1, 0.2], curves)
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                       # BOM：Excel 认 UTF-8
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert rows[0] == ["t (s)", "a（mm）", "b（N）"]
    assert [float(x) for x in rows[2][:2]] == [0.1, 2.0] and rows[2][2] == ""
    assert len(rows) == 4
    text = C.to_csv([0.0], {"a（mm）": ("mm", [1.0])}, tr=lambda s: s.replace("（mm）", " (mm)"))
    assert text.splitlines()[0] == "t (s),a (mm)"

"""结果曲线的运算与导出（问渠 CAD 0.7.4，对标 Adams 后处理 3.10 曲线运算、3.11 导出 CSV）。

不依赖 FreeCAD：输入是时间列和数值列（同长），输出新的一条曲线（单位跟着换）或 CSV 文字。
- 微分：二阶中心差分（端点一阶单侧，np.gradient），时间可以不等距；
- 积分：累积梯形，从 0 起；
- FFT：单边幅值谱（去均值、汉宁窗、幅值按窗的相干增益还原，正弦波峰值读出就是它的振幅）；时间不等距时先线性插值到等距；
- 低通滤波：4 阶 Butterworth、零相位（filtfilt，不移相），截止频率要低于奈奎斯特频率。
"""

from __future__ import annotations

import csv
import io
import math

import numpy as np


class CurveError(ValueError):
    """算不了（点太少、截止频率不对……），消息直接给用户看"""


def _check(t, y):
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    if t.shape != y.shape or t.ndim != 1:
        raise CurveError("时间和数值的点数不一样")
    if len(t) < 3:
        raise CurveError("点太少（至少 3 个）")
    if not np.all(np.isfinite(t)) or np.any(np.diff(t) <= 0):
        raise CurveError("时间不是递增的")
    if not np.all(np.isfinite(y)):
        raise CurveError("数值里有无穷大或非数")
    return t, y


def derivative(t, y):
    t, y = _check(t, y)
    return np.gradient(y, t, edge_order=2).tolist()


def integral(t, y):
    t, y = _check(t, y)
    out = np.concatenate([[0.0], np.cumsum(0.5 * (y[1:] + y[:-1]) * np.diff(t))])
    return out.tolist()


def _uniform(t, y):
    """不等距 → 等距（步长取平均步长）；返回 (等距时间, 数值, 采样频率 Hz)"""
    dt = (t[-1] - t[0]) / (len(t) - 1)
    if np.max(np.abs(np.diff(t) - dt)) > 1e-6 * dt:
        tu = t[0] + dt * np.arange(len(t))
        y = np.interp(tu, t, y)
        t = tu
    return t, y, 1.0 / dt


def fft(t, y):
    """单边幅值谱：(频率 Hz 列表, 幅值列表, 峰值频率 Hz)；峰值不算 0 Hz"""
    t, y = _check(t, y)
    _t, y, fs = _uniform(t, y)
    n = len(y)
    w = np.hanning(n)
    spec = np.fft.rfft((y - y.mean()) * w)
    amp = np.abs(spec) * 2.0 / w.sum()
    freq = np.fft.rfftfreq(n, 1.0 / fs)
    k = int(np.argmax(amp[1:])) + 1 if n > 2 else 0
    return freq.tolist(), amp.tolist(), float(freq[k])


def lowpass(t, y, cutoff_hz, order=4):
    from scipy.signal import butter, filtfilt

    t, y = _check(t, y)
    _t, yu, fs = _uniform(t, y)
    if not cutoff_hz or cutoff_hz <= 0:
        raise CurveError("截止频率要大于 0")
    if cutoff_hz >= 0.5 * fs:
        raise CurveError(f"截止频率要低于 {0.5 * fs:.4g} Hz（输出点的采样频率的一半）")
    b, a = butter(order, cutoff_hz, btype="low", fs=fs)
    padlen = min(3 * max(len(a), len(b)), len(yu) - 1)
    out = filtfilt(b, a, yu, padlen=padlen)
    if _t is not t:
        out = np.interp(t, _t, out)
    return np.asarray(out).tolist()


def unit_of(op: str, unit: str) -> str:
    """运算后的单位：mm → mm/s → mm/s²；积分 N → N·s"""
    if op == "derivative":
        if unit.endswith("/s"):
            return unit[:-2] + "/s²"
        if unit.endswith("/s²"):
            return unit[:-3] + "/s³"
        return f"{unit}/s"
    if op == "integral":
        if unit.endswith("/s²"):
            return unit[:-3] + "/s"
        if unit.endswith("/s"):
            return unit[:-2]
        return f"{unit}·s"
    return unit


def name_of(op: str, name: str, unit: str, cutoff_hz=None) -> str:
    """新曲线的名字：原名照留（里面带原单位，英文界面整句翻得到）+ 运算 + 新单位"""
    if op == "derivative":
        return f"{name} → 微分（{unit_of(op, unit)}）"
    if op == "integral":
        return f"{name} → 积分（{unit_of(op, unit)}）"
    if op == "lowpass":
        return f"{name} → 低通 {cutoff_hz:g} Hz"
    raise CurveError(f"不认识的运算 {op}")


def apply(op: str, name: str, unit: str, t, y, cutoff_hz=None):
    """一条曲线做一次运算 → (新名字, 新单位, 新数值)"""
    if op == "derivative":
        v = derivative(t, y)
    elif op == "integral":
        v = integral(t, y)
    elif op == "lowpass":
        v = lowpass(t, y, cutoff_hz)
    else:
        raise CurveError(f"不认识的运算 {op}")
    return name_of(op, name, unit, cutoff_hz), unit_of(op, unit), v


def to_csv(times, curves: dict, names=None, tr=lambda s: s) -> str:
    """曲线 → CSV 文字：第一列时间（s），每条曲线一列，表头带单位；tr 翻译表头（英文界面）"""
    names = list(names) if names is not None else list(curves)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["t (s)", *[tr(n) for n in names]])
    cols = [curves[n][1] for n in names]
    for k, tt in enumerate(times):
        w.writerow([repr(float(tt)), *[("" if k >= len(c) or not math.isfinite(c[k]) else repr(float(c[k]))) for c in cols]])
    return buf.getvalue()


def write_csv(path, times, curves: dict, names=None, tr=lambda s: s):
    """写 UTF-8 带 BOM 的 CSV（Excel 直接双击打开中文不乱码）"""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(to_csv(times, curves, names, tr))

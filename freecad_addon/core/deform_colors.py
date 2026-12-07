"""F9 零件变形的着色（ADR-0184 实现记录 PR ④）。纯函数，不用 FreeCAD。

沿加工面法向的位移有正负（离开、压进），用发散色：蓝 ↔ 灰 ↔ 红，中点是中性灰（0 不着色）；两边按同一个最大值对称，
深浅只表示大小。颜色值取自 dataviz 参考色板的蓝阶（#0f4a96）、中性灰（#efefef）和红（#b42323）。
"""

from __future__ import annotations

NEG = (0x0F / 255, 0x4A / 255, 0x96 / 255)       # 负：沿法向反向（压进）
MID = (0xEF / 255, 0xEF / 255, 0xEF / 255)
POS = (0xB4 / 255, 0x23 / 255, 0x23 / 255)       # 正：沿法向


def _mix(a, b, t: float) -> tuple[float, float, float]:
    return tuple(float(x + (y - x) * t) for x, y in zip(a, b, strict=True))


def diverging(values, vmax: float | None = None) -> list[tuple[float, float, float]]:
    """每个值一个 RGB（0–1）；vmax 不给取 |值| 的最大；超出 ±vmax 的截到端点"""
    vals = [float(v) for v in values]
    m = vmax if vmax is not None else max((abs(v) for v in vals), default=0.0)
    if m <= 0:
        return [MID] * len(vals)
    out = []
    for v in vals:
        t = max(-1.0, min(1.0, v / m))
        out.append(_mix(MID, POS, t) if t >= 0 else _mix(MID, NEG, -t))
    return out


def legend_stops(vmax: float, n: int = 5) -> list[tuple[float, tuple[float, float, float]]]:
    """图例的刻度：从 −vmax 到 +vmax 等分 n 个点"""
    if n < 2:
        raise ValueError("图例至少两个刻度")
    vs = [-vmax + 2 * vmax * k / (n - 1) for k in range(n)]
    return list(zip(vs, diverging(vs, vmax), strict=True))

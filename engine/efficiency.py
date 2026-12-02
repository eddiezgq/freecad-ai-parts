"""效率曲线查表（ADR-0047）。纯函数。

目录只以曲线给出效率时，组件的 efficiency_curve 存的是图上网格温度的读点（环境温度、输入转速、效率）。
- 取不低于所需输入转速的最低一条转速曲线；所需转速高于图上最高转速时查不到
- 给了环境温度：相邻网格温度之间线性插值；超出图的温度范围时查不到
- 没给环境温度：取这条曲线上的最低值（偏保守）；对需要效率上端的公式（C6）取最高值
- 所需输入转速离某条曲线的转速不到 2 %：结论对转速敏感（差一点就换一条曲线），说明里写出两侧曲线的效率
  （《多体动力学》书第 40 章线索第 55 条，问渠 CAD 0.5 细则 A5-17；取法本身不变）
- 查不到时 out_of_range() 说明原因（线索第 73 条：原来 C4、C5 写成“缺少减速比或效率”）
- 需求没给转速（模板关节换件，人没填）：whole_curve() 取整条曲线最低（C4、C5）与最高（C6），都偏保守（ADR-0142 第 11 节）
"""

from __future__ import annotations

from itertools import pairwise

SENSITIVE_REL = 0.02     # 所需输入转速离曲线转速不到这个比例：结论对转速敏感


def _on_line(pts, speed, ambient_temp_c):
    """一条转速曲线上按环境温度取 (下端, 上端, 温度说明)；查不到返回 None"""
    line = sorted((p["ambient_temp_c"], p["efficiency_ratio"]) for p in pts if p["input_speed_rpm"] == speed)
    if len(line) < 2:
        return None
    if ambient_temp_c is None:
        lo, hi = min(e for _, e in line), max(e for _, e in line)
        return lo, hi, f"需求未给环境温度，取最低 {lo:g}"
    if not line[0][0] <= ambient_temp_c <= line[-1][0]:
        return None
    for (t0, e0), (t1, e1) in pairwise(line):
        if t0 <= ambient_temp_c <= t1:
            eta = e0 if t1 == t0 else e0 + (e1 - e0) * (ambient_temp_c - t0) / (t1 - t0)
            return eta, eta, f"环境温度 {ambient_temp_c:g} °C，取 {eta:.3g}"
    return None


def lookup(curve: dict | None, input_speed_rpm: float | None,
           ambient_temp_c: float | None) -> tuple[float, float, str] | None:
    """返回 (效率下端, 效率上端, 说明)；查不到时返回 None。"""
    if not curve or input_speed_rpm is None:
        return None
    pts = curve.get("points") or []
    speeds = sorted({p["input_speed_rpm"] for p in pts})
    speed = next((s for s in speeds if s >= input_speed_rpm * (1 - 1e-12)), None)
    if speed is None:
        return None
    hit = _on_line(pts, speed, ambient_temp_c)
    if hit is None:
        return None
    lo, hi, how = hit
    note = f"效率按曲线取（ADR-0047）：{speed:g} rpm 曲线，{how}"
    k = speeds.index(speed)
    # 所需转速贴着曲线转速：在它之下一点取的是这一条，再高一点就换下一条；在它之上一点取的是这一条，再低一点就换上一条
    other = None
    if k + 1 < len(speeds) and input_speed_rpm >= speed * (1 - SENSITIVE_REL):
        other = speeds[k + 1]
    elif k > 0 and input_speed_rpm <= speeds[k - 1] * (1 + SENSITIVE_REL):
        other = speeds[k - 1]
    if other is not None:
        alt = _on_line(pts, other, ambient_temp_c)
        if alt is not None:
            note += (f"；所需输入转速 {input_speed_rpm:.4g} rpm 离曲线转速不到 {SENSITIVE_REL:.0%}，结论对转速敏感："
                     f"按 {other:g} rpm 曲线效率是 {alt[0]:.3g}")
    return lo, hi, note


def whole_curve(curve: dict | None, ambient_temp_c: float | None) -> tuple[float, float, str] | None:
    """不知道所需转速时：所有转速曲线里的最低、最高效率（按环境温度取，没给温度同 lookup）；查不到返回 None"""
    if not curve:
        return None
    pts = curve.get("points") or []
    hits = [h for h in (_on_line(pts, s, ambient_temp_c) for s in sorted({p["input_speed_rpm"] for p in pts}))
            if h is not None]
    if not hits:
        return None
    lo, hi = min(h[0] for h in hits), max(h[1] for h in hits)
    return lo, hi, f"效率按曲线取（ADR-0047）：需求没给转速，取整条曲线最低 {lo:g}（过载保护取最高 {hi:g}）"


def out_of_range(curve: dict | None, input_speed_rpm: float | None, ambient_temp_c: float | None) -> str | None:
    """lookup 查不到时说原因（线索第 73 条）"""
    if not curve or input_speed_rpm is None:
        return None
    pts = curve.get("points") or []
    speeds = sorted({p["input_speed_rpm"] for p in pts})
    if speeds and input_speed_rpm > speeds[-1] * (1 + 1e-12):
        return (f"所需输入转速 {input_speed_rpm:.4g} rpm 超出效率曲线范围（最高 {speeds[-1]:g} rpm），查不到效率")
    temps = sorted({p["ambient_temp_c"] for p in pts})
    if ambient_temp_c is not None and temps and not temps[0] <= ambient_temp_c <= temps[-1]:
        return f"环境温度 {ambient_temp_c:g} °C 超出效率曲线的温度范围（{temps[0]:g}–{temps[-1]:g} °C），查不到效率"
    return None

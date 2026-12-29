"""刀具与刀柄的图形化编辑（ADR-0324，对标清单 E1）。纯函数，不用 FreeCAD、不用 Qt。

- outline(tool)：刀具库里的一把刀 → 半剖面轮廓（离刀尖的距离 z 向上，半径 r 向外）：刃部、刀杆、刀柄三段折线。
  刃部的形状直接取仿真用的刀具（dexel.Tool，与回放、过切检查是同一个形状），看到的就是算的。
- check_profile(tool)：刀柄外形 holder.profile_mm 的毛病（顺序、半径、与伸出长 / 柄径对不上），只提示不拦。
- envelope_profile(segments)：三维模型过刀轴的半剖面线段 → 外包络回转轮廓 [[r, z], …]（从模型取刀柄外形用）。
"""

from __future__ import annotations

import math
from itertools import pairwise

ARC_SEG = 16


def _cutter(tool: dict) -> tuple[list[tuple[float, float]], list[str]]:
    """刃部轮廓 [(r, z)]，从刀尖轴线上（或刀尖外缘）往上到刃长 / 伸出长，再回到轴线"""
    from analysis.cam import dexel as DX
    from freecad_addon.fc.cam_fc import sim_tool

    if tool.get("diameter_mm") is None:
        return [], ["没写直径，刃部画不出来"]
    L = tool.get("flute_length_mm") or tool.get("stickout_mm")
    try:
        spec = sim_tool(tool, 1)
        if L:
            spec["L"] = float(L)
        t = DX.Tool.from_spec(spec)
    except (KeyError, ValueError, TypeError) as exc:
        return [], [f"刃部数据不全或不合理，画不出来（{exc}）"]
    pts: list[tuple[float, float]] = []
    if t.sphere:
        c, r = t.sphere
        for i in range(ARC_SEG + 1):
            a = -math.pi / 2 + i * (math.pi / 2) / ARC_SEG
            pts.append((0.0 if i == 0 else r * math.cos(a), c + r * math.sin(a)))   # 刀尖点精确在轴线上
    for z0, z1, r0, r1 in t.frusta:
        if not pts or abs(pts[-1][1] - z0) > 1e-9 or abs(pts[-1][0] - r0) > 1e-9:
            pts.append((r0, z0))
        pts.append((r1, z1))
    if pts[0][0] > 1e-9:
        pts.insert(0, (0.0, pts[0][1]))
    pts.append((0.0, pts[-1][1]))
    notes = [] if L else ["没写刃长和伸出长，刃部按 3 倍直径画"]
    return pts, notes


def outline(tool: dict) -> dict:
    """{"cutter", "shank", "holder"：[(r, z)] 折线（空 = 不画）, "notes": [缺数据说明], "dims": {...}}"""
    cutter, notes = _cutter(tool)
    flute, stick, sd = tool.get("flute_length_mm"), tool.get("stickout_mm"), tool.get("shank_diameter_mm")
    shank: list[tuple[float, float]] = []
    if stick is not None and flute is not None and stick > flute:
        if sd is None:
            notes.append("没写柄径，刀杆不画")
        else:
            r = float(sd) / 2
            shank = [(0.0, float(flute)), (r, float(flute)), (r, float(stick)), (0.0, float(stick))]
    prof = [(float(r), float(z)) for r, z in ((tool.get("holder") or {}).get("profile_mm") or [])]
    holder = [(0.0, prof[0][1]), *prof, (0.0, prof[-1][1])] if len(prof) >= 2 else []
    if not holder:
        notes.append("没写刀柄外形，刀柄碰撞不查")
    dims = {k: tool.get(k) for k in ("diameter_mm", "flute_length_mm", "stickout_mm", "overall_length_mm", "shank_diameter_mm")
            if tool.get(k) is not None}
    return {"cutter": cutter, "shank": shank, "holder": holder, "notes": notes, "dims": dims}


def check_profile(tool: dict) -> list[str]:
    """刀柄外形的毛病（空 = 没毛病）"""
    prof = (tool.get("holder") or {}).get("profile_mm") or []
    if not prof:
        return []
    out = []
    if len(prof) < 2:
        out.append("刀柄外形至少要两个点")
        return out
    if any(len(p) != 2 for p in prof):
        return ["刀柄外形每个点是（半径, 离刀尖的距离）两个数"]
    if any(r < 0 or z < 0 for r, z in prof):
        out.append("刀柄外形的半径、离刀尖的距离不能是负的")
    if any(z1 < z0 - 1e-9 for (_r0, z0), (_r1, z1) in pairwise(prof)):
        out.append("刀柄外形要从刀尖一端往上排（离刀尖的距离不能往回走）")
    if prof[-1][1] - prof[0][1] <= 1e-9:
        out.append("刀柄外形没有长度")
    stick, sd = tool.get("stickout_mm"), tool.get("shank_diameter_mm")
    if stick is not None and prof[0][1] < float(stick) - 1e-6:
        out.append(f"刀柄从离刀尖 {prof[0][1]:g} mm 开始，比伸出长 {float(stick):g} mm 还低：伸出长或刀柄位置不对")
    if sd is not None and stick is not None and abs(prof[0][1] - float(stick)) <= 1e-6 and max(prof[0][0], prof[1][0]) < float(sd) / 2 - 1e-6:
        out.append(f"刀柄夹持端半径 {max(prof[0][0], prof[1][0]):g} mm 比刀杆半径 {float(sd) / 2:g} mm 还小")
    return out


def _env_at(segs, z: float, side: int) -> float | None:
    """z 处的最大半径；side = −1 取从下面趋近的值，+1 取从上面趋近的值（竖直线段不算，零厚度）"""
    best = None
    for (r0, z0), (r1, z1) in segs:
        if z1 - z0 <= 1e-9:
            continue
        if (side < 0 and z0 < z <= z1 + 1e-12) or (side > 0 and z0 - 1e-12 <= z < z1):
            r = r0 + (r1 - r0) * (min(max(z, z0), z1) - z0) / (z1 - z0)
            best = r if best is None else max(best, r)
    return best


def envelope_profile(segments, tol: float = 1e-4) -> list[list[float]]:
    """半剖面线段 [((r0, z0), (r1, z1)), …]（r ≥ 0 一侧）→ 外包络轮廓 [[r, z], …]，z 从小到大，台阶处同一个 z 两个点；
    共线的中间点去掉。线段少于一条有长度的返回 []"""
    segs = []
    for a, b in segments:
        (r0, z0), (r1, z1) = (a, b) if a[1] <= b[1] else (b, a)
        segs.append(((max(float(r0), 0.0), float(z0)), (max(float(r1), 0.0), float(z1))))
    if not any(z1 - z0 > 1e-9 for (_a, z0), (_b, z1) in segs):
        return []
    zs = {z for s in segs for _r, z in s}
    sl = [s for s in segs if s[1][1] - s[0][1] > 1e-9]
    for i, ((a0, b0), (a1, b1)) in enumerate(sl):                 # 线段两两相交处是包络的拐点
        for (c0, d0), (c1, d1) in sl[i + 1:]:
            lo, hi = max(b0, d0), min(b1, d1)
            if hi - lo <= 1e-9:
                continue
            def f(s, z):
                (r0, z0), (r1, z1) = s
                return r0 + (r1 - r0) * (z - z0) / (z1 - z0)
            g0 = f(((a0, b0), (a1, b1)), lo) - f(((c0, d0), (c1, d1)), lo)
            g1 = f(((a0, b0), (a1, b1)), hi) - f(((c0, d0), (c1, d1)), hi)
            if g0 * g1 < 0:
                zs.add(lo + (hi - lo) * g0 / (g0 - g1))
    pts: list[list[float]] = []
    for z in sorted(zs):
        lo, hi = _env_at(segs, z, -1), _env_at(segs, z, 1)
        for r in (lo, hi):
            if r is not None and not (pts and abs(pts[-1][0] - r) <= tol and abs(pts[-1][1] - z) <= tol):
                pts.append([r, z])
    out: list[list[float]] = []
    for p in pts:                                                 # 去掉共线的中间点
        if len(out) >= 2:
            (ra, za), (rb, zb) = out[-2], out[-1]
            cross = (rb - ra) * (p[1] - za) - (zb - za) * (p[0] - ra)
            if abs(cross) <= tol * max(1.0, math.hypot(p[0] - ra, p[1] - za)):
                out[-1] = p
                continue
        out.append(p)
    return [[round(r, 4), round(z, 4)] for r, z in out]

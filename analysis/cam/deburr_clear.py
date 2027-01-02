"""倒角刀去毛刺时，刀身会不会切进零件（ADR-0392）。

去毛刺是有意切进零件模型（模型上没画倒角），三维比对按刻字豁免、不报过切；所以刀身碰不碰零件必须在出刀路时自己查：
锐边旁边有立壁（台阶、凸台）、孔口对面的壁，刀的锥面或刀杆会切进去。

刀身 = 锥面（刀尖 → 直径 D 处）+ 圆柱（D，往上）。锥面本来就要切掉 w 宽的倒角，所以锥面沿刀轴往后退到刚好不碰那条锐边再查：
锥面切进别处不到约 w 深的查不出；圆柱部分不退，碰到就算。刀柄不在这里查（整机仿真按刀具的刀柄外形查）。
"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import collide as CL

CONE_SLABS = 4          # 锥面切成几段圆柱（每段取小端半径：偏小，不误报）
SHRINK = 0.03           # 圆柱半径收一点：贴着面走、网格弦高不算碰（mm）
CONE_GAP = 0.05         # 锥面退到离锐边多远（mm）


class Body:
    """一把倒角刀对一个零件网格：ok(刀尖中心, 刀轴) → 刀身不碰零件"""

    def __init__(self, tris, w: float, half_deg: float, r0: float, d_tool: float, length: float):
        self.mesh = CL.Mesh(tris)
        al = math.radians(half_deg)
        R = d_tool / 2
        h = max(0.0, (R - r0) / math.tan(al))
        back = (w + CONE_GAP) / math.sin(al)          # 两面夹角再尖，锐边高出倒角面也不超过 w
        self.parts = []
        for k in range(CONE_SLABS):
            z0, z1 = h * k / CONE_SLABS, h * (k + 1) / CONE_SLABS
            self.parts.append((z0 + back, z1 + back, max(r0 + z0 * math.tan(al) - SHRINK, 1e-3)))
        self.parts.append((h + SHRINK, max(length, h + 1.0), R - SHRINK))

    def ok(self, C, a) -> bool:
        C, a = np.asarray(C, float), np.asarray(a, float)
        return not any(CL.hit(self.mesh, CL.Cylinder(C + z0 * a, C + z1 * a, r)) for z0, z1, r in reversed(self.parts))


def body_length(tool: dict) -> float:
    """刀身查到离刀尖多高：伸出长；没写时取刃长与 2 倍直径里大的"""
    return float(tool.get("stickout_mm") or max(float(tool.get("flute_length_mm") or 0.0), 2 * float(tool["diameter_mm"])))


def runs(flags) -> list[tuple[int, int]]:
    """连续为真的段 → [(起, 止)]（止含在内），只有一个点的段不要"""
    out, i, n = [], 0, len(flags)
    while i < n:
        if not flags[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and flags[j + 1]:
            j += 1
        if j > i:
            out.append((i, j))
        i = j + 1
    return out

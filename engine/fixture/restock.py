"""补货单（ADR-0260 S31）：照以前用过的件，估后面若干件零件大概会用到哪几种常备件，架上没有的列出来。

纯函数：不联网、不调 AI、不读写文件；数从规则表 fixture-kit 来，由调用方给。
- 只往同系列、同螺纹的邻近高度（销是邻近直径）推：用过一次，本档算 1，隔一档、两档按表递减；
- 估的次数 = 加起来的数 × 往后看几件 ÷ 已经做过几件。不小于门槛、架上又没有的才补；
- 补几件：照用过的邻档里一次用得最多的件数。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

_SERIES = re.compile(r"^(sp-m\d+-d[\d.]+x|rp-m\d+-d[\d.]+x|hb-m\d+-[\d.]+x[\d.]+x|pin-[cr])([\d.]+)(-r)?$")


def place(kind: str, series: Mapping[str, Sequence[float]]) -> tuple[str, str, int, Sequence[float]] | None:
    """这种件在哪个系列的第几档：(前半截, 后半截, 第几档, 系列)；不成系列、不在系列里的返回 None"""
    m = _SERIES.match(kind)
    if m is None:
        return None
    s = [float(v) for v in series.get(m[1].split("-")[0], ())]
    return (m[1], m[3] or "", s.index(float(m[2])), s) if float(m[2]) in s else None


def order(used: Sequence[Mapping[str, int]], shelf: Mapping, series: Mapping[str, Sequence[float]], ahead: float, near: Sequence[float], min_use: float) -> list[dict]:
    """used：做过的零件各用了哪些件、几件（一件零件一个）。返回补货单 [{what, count, expect, because: {用过的件: 几件零件用过}}]，估得多的先"""
    if not used:
        return []
    score: dict[str, float] = {}
    count: dict[str, int] = {}
    why: dict[str, dict[str, int]] = {}
    for u in used:
        for k, n in u.items():
            if (at := place(k, series)) is None:
                continue
            head, tail, i, s = at
            for j in range(max(0, i - len(near) + 1), min(len(s), i + len(near))):
                t = f"{head}{s[j]:g}{tail}"
                score[t] = score.get(t, 0.0) + near[abs(j - i)]
                count[t] = max(count.get(t, 0), n)
                why.setdefault(t, {})[k] = why.get(t, {}).get(k, 0) + 1
    out = [{"what": t, "count": count[t], "expect": round(v * ahead / len(used), 2), "because": dict(sorted(why[t].items()))}
           for t, v in score.items() if not shelf["kit"].get(t) and v * ahead / len(used) >= min_use - 1e-9]
    return sorted(out, key=lambda r: (-r["expect"], r["what"]))


def stocked(shelf: Mapping, items: Sequence[Mapping]) -> dict:
    """补完货的架子（新的一份）"""
    kit = dict(shelf["kit"])
    for r in items:
        kit[r["what"]] = kit.get(r["what"], 0) + int(r["count"])
    return {**shelf, "kit": dict(sorted(kit.items()))}


__all__ = ["order", "place", "stocked"]

"""补货单（ADR-0260 S31）：照以前用过的件，估后面若干件零件大概会用到哪几种常备件，架上没有的、不够一套的列出来。

纯函数：不联网、不调 AI、不读写文件；数从规则表 fixture-kit 来，由调用方给。
- 只往同系列、同螺纹的邻近高度（销是邻近直径）推：用过一次，本档算 1，隔一档、两档按表递减；
- 估的次数 = 加起来的数 × 往后看几件 ÷ 已经做过几件。不小于门槛、架上又没有的才补；
- 补几件：同一类、同一种螺纹的件，一件零件里单一种最多一次用过几件，就补到几件（成套）；架上有、但不够一套，估计还会用到的也补足。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence

_SERIES = re.compile(r"^(sp-m\d+-d[\d.]+x|rp-m\d+-d[\d.]+x|hb-m\d+-[\d.]+x[\d.]+x|pin-[cr])([\d.]+)(-r)?$")


def place(kind: str, series: Mapping[str, Sequence[float]]) -> tuple[str, str, int, Sequence[float]] | None:
    """这种件在哪个系列的第几档：(前半截, 后半截, 第几档, 系列)；不成系列、不在系列里的返回 None"""
    m = _SERIES.match(kind)
    if m is None:
        return None
    s = [float(v) for v in series.get(m[1].split("-")[0], ())]
    return (m[1], m[3] or "", s.index(float(m[2])), s) if float(m[2]) in s else None


def _group(kind: str) -> str:
    """同一类、同一种螺纹的件算一组，看一套要几件；目录件各算各的"""
    m = re.match(r"^(css|hb|sp|rp|seat)-(m\d+)-", kind)
    return f"{m[1]}-{m[2]}" if m else re.sub(r"[\d.]+$", "", kind) if kind.startswith("pin-") else kind


def order(used: Sequence[Mapping[str, int]], shelf: Mapping, series: Mapping[str, Sequence[float]], ahead: float, near: Sequence[float], min_use: float,
          makes: Callable[[str], bool] = lambda _k: True) -> list[dict]:
    """makes：这种件做不做得出来（太细太高、这种螺纹没有这一档的不列）。used：做过的零件各用了哪些件、几件（一件零件一个）。返回补货单 [{what, count, expect, because: {用过的件: 几件零件用过}}]，估得多的先"""
    if not used:
        return []
    score: dict[str, float] = {}
    most: dict[str, int] = {}                                      # 每组一件零件最多用过几件
    for u in used:
        for k, n in u.items():
            most[_group(k)] = max(most.get(_group(k), 0), n)
    why: dict[str, dict[str, int]] = {}
    for u in used:
        for k, n in u.items():
            if (at := place(k, series)) is None:                   # 不成系列的件只推它自己
                score[k] = score.get(k, 0.0) + near[0]
                why.setdefault(k, {})[k] = why.get(k, {}).get(k, 0) + 1
                continue
            head, tail, i, s = at
            for j in range(max(0, i - len(near) + 1), min(len(s), i + len(near))):
                t = f"{head}{s[j]:g}{tail}"
                score[t] = score.get(t, 0.0) + near[abs(j - i)]
                why.setdefault(t, {})[k] = why.get(t, {}).get(k, 0) + 1
    lack = lambda t: most[_group(t)] - shelf["kit"].get(t, 0)
    out = [{"what": t, "count": lack(t), "expect": round(v * ahead / len(used), 2), "because": dict(sorted(why[t].items()))}
           for t, v in score.items() if lack(t) > 0 and makes(t) and v * ahead / len(used) >= min_use - 1e-9]
    return sorted(out, key=lambda r: (-r["expect"], r["what"]))


def stocked(shelf: Mapping, items: Sequence[Mapping]) -> dict:
    """补完货的架子（新的一份）"""
    kit = dict(shelf["kit"])
    for r in items:
        kit[r["what"]] = kit.get(r["what"], 0) + int(r["count"])
    return {**shelf, "kit": dict(sorted(kit.items()))}


__all__ = ["order", "place", "stocked"]

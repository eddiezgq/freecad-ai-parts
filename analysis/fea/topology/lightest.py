"""按安全系数找最轻的形状（细则-F23，ADR-0366）：外层来回试用料比。这里只有“下一次试多少”的判断，不碰有限元，好单独测。

每试一次得到“余量”：安全系数 ÷ 要求（填了最大位移的，再和 限值 ÷ 实际位移 取小的）。不小于 1 就是达标；没做成形状的没有余量，算不达标；
做成了但壁太薄的也算不达标，记下 wall = 最薄处 ÷ 允许的最薄，下一次按它加料。
"""

from __future__ import annotations

import math

MOST = 5                                               # 最多试几次
CLOSE = 0.03                                           # 达标的和没达标的相差不超过这么多，就算找准了
GROW = 1.2                                             # 只有一个点时：余量大约按用料的 1.2 次方变
FIRST = 0.6                                            # 第一次最多留这么多：原零件常常卡在一个尖角上，优化后应力分得匀，不能照原零件的余量推
AIM = 1.02                                             # 瞄准时多留一点


def margin(goal: dict, safety: float | None, move: float | None) -> float | None:
    if safety is None:
        return None
    m = safety / goal["safety_factor"]
    top = goal.get("displacement_max_mm")
    return m if top is None else min(m, top / move) if move else None


def _pair(tries):
    good = [t for t in tries if t["margin"] is not None and t["margin"] >= 1]
    hi = min(good, key=lambda t: t["ratio"]) if good else None
    bad = [t for t in tries if t not in good and (hi is None or t["ratio"] < hi["ratio"])]
    return hi, max(bad, key=lambda t: t["ratio"]) if bad else None


def _for_wall(t: dict) -> float:
    """壁不够厚的那次：壁厚大约和用料成正比，差多少补多少"""
    return t["ratio"] * AIM / t["wall"]


def best(tries: list[dict]) -> dict | None:
    return _pair(tries)[0]


def state(tries: list[dict], floor: float) -> str | None:
    """found 找准了；floor 用料最少的也达标（强度不是瓶颈）；rough 达标但没找准；none 一个都没达标；None 还要试"""
    hi, lo = _pair(tries)
    if hi and hi["ratio"] <= floor + 1e-6:
        return "floor"
    if hi and lo and hi["ratio"] - lo["ratio"] <= CLOSE + 0.005:
        return "found"
    if len(tries) >= MOST or (hi is None and tries and max(t["ratio"] for t in tries) >= 0.95 - 1e-6):
        return "rough" if hi else "none"
    return None


def ask(tries: list[dict], start_margin: float, floor: float) -> float:
    """下一次试多少用料。start_margin：原零件自己的余量"""
    known = [t for t in tries if t["margin"]] or [{"ratio": 1.0, "margin": start_margin}]
    near = sorted(known, key=lambda t: abs(math.log(t["margin"])))
    k = GROW
    if len(near) > 1 and abs(near[0]["ratio"] - near[1]["ratio"]) > 0.02:
        k = math.log(near[0]["margin"] / near[1]["margin"]) / math.log(near[0]["ratio"] / near[1]["ratio"])
        k = min(max(k, 0.5), 4.0)
    aim = near[0]["ratio"] * (AIM / near[0]["margin"]) ** (1 / k)
    hi, lo = _pair(tries)
    a = max(floor, lo["ratio"] + CLOSE if lo else floor)
    b = hi["ratio"] - CLOSE if hi else 0.95 if tries else FIRST
    if hi and lo:                                                   # 夹住了：不贴着边试，除非已经很近
        gap = hi["ratio"] - lo["ratio"]
        a = min(b, lo["ratio"] + max(CLOSE, 0.25 * gap))
        if lo["margin"] is None:                                    # 下面那个是断的、做不成的：对半试
            aim = max(aim, _for_wall(lo) if lo.get("wall") else (hi["ratio"] + lo["ratio"]) / 2)
    elif lo and lo["margin"] is None:
        aim = max(aim, max(_for_wall(lo), lo["ratio"] + 0.05) if lo.get("wall") else lo["ratio"] + 0.1)
    return round(min(max(aim, a), max(a, b)), 3)

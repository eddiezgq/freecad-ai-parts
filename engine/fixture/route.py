"""一个零件走哪条路、为什么（ADR-0260 S34）。纯函数：只在算好的结果里挑，不联网、不调用 AI、不重新算能不能夹。

五条路便宜的在前：现成夹具 → 标准底板 → 现成的改一改 → 加工艺耳 → 专用件。头一条走得通的就是推荐；
同一条路里有几套，挑要做的东西少的，再挑板上打孔少的，再挑夹得住倍数大的。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.fixture import casebase as CB

ROUTES = {"ready": "现成夹具", "plate": "标准底板", "adapt": "现成的改一改", "lug": "加工艺耳", "special": "专用件"}
NOTHING_MADE = ("ready", "plate", "lug")          # 夹具这边什么都不用做：不打孔、不做件
JAWS = "照零件加工的钳口、爪"
SHELF = ("架上没有", "架上不够", "现有底板放不下，起一块新的")   # 不算专做：常备件、共用底板


@dataclass(frozen=True)
class Option:
    """一套过关的做法。make：要照零件专做的 [(什么, 几件, 为什么)]；holes：板上打几个孔"""

    route: str
    family: str
    s_star: float
    kit: Mapping[str, int] = field(default_factory=dict)
    make: tuple[tuple[str, int, str], ...] = ()
    holes: int = 0
    notes: tuple[str, ...] = ()


def kind(family: str, make: Sequence[tuple[str, int, str]]) -> str:
    """不改零件、板可以打孔的一套做法算哪条路。make 只含照零件专做的"""
    if any(why != JAWS for _, _, why in make):
        return "special"
    return "adapt" if make or family not in ("vise", "chuck") else "ready"


def pick(options: Sequence[Option]) -> Option | None:
    order = list(ROUTES)
    return min(options, key=lambda o: (order.index(o.route), len(o.make), o.holes, -o.s_star, o.family), default=None)


def explain(best: Option | None, why: Mapping[str, str]) -> list[dict]:
    """推荐之前的每条路为什么没走。why：每条路没成的原话；没算过的要写明没算，不许当成走不通"""
    stop = list(ROUTES).index(best.route) if best else len(ROUTES)
    return [{"route": r, "why": why.get(r, "没有算过")} for r in list(ROUTES)[:stop]]


def guess(near: Sequence[tuple[str, float]], routes: Mapping[str, str], fallback: Sequence[str]) -> list[str]:
    """先试哪条：最像的几个案例按远近投票（越近票越重），再加上各条路平时占几成；算法和常数同案例库给夹法族投票（casebase.vote）。
    near：[(案例, 距离)]；fallback：一样多时的次序，也是全部可猜的路"""
    n, base = max(len(routes), 1), min((d for _, d in near), default=0.0) + CB.NEAR
    votes = Counter({r: CB.PRIOR * sum(x == r for x in routes.values()) / n for r in fallback})
    for i, d in near:
        if i in routes:
            votes[routes[i]] += base / (d + CB.NEAR)
    return sorted(fallback, key=lambda r: (-votes[r], list(fallback).index(r)))


__all__ = ["JAWS", "NOTHING_MADE", "ROUTES", "SHELF", "Option", "explain", "guess", "kind", "pick"]

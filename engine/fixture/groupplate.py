"""成组底板和换型表（ADR-0260 S15c）。确定性，纯函数：不联网、不调用 AI、不读写文件。

同一族几个零件的夹具各自拼好、校核过，每套要的孔不同。把每套夹具**整体**在一块底板上平移（不行再整体转 180°），让孔尽量重合，
并成一块底板。整体平移、转 180° 不改夹具内部的相对位置，也不改和底板顶面的关系，原来的校核结论照用；要重新查的只有两件：
孔（重合的并一个（两种不同直径的定位孔不并），不重合的孔边相距不小于 1d、孔中心离板边不小于 2d，同族规则 drilled_base_plate R2），和元件、零件不伸出板边。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

SAME_MM = 0.05                     # 两孔中心差这么小就是同一个孔
TURNS = (0, 180)


@dataclass(frozen=True)
class Hole:
    x: float                       # 以这套夹具原来的底板中心为原点
    y: float
    bore: float | None             # 孔口定位孔直径，不要就 None
    use: str


@dataclass(frozen=True)
class Fixture:
    """一个零件的一套夹具：要的孔、元件和零件在板面上的范围 (x0, y0, x1, y1)"""

    id: str
    holes: tuple[Hole, ...]
    box: tuple[float, float, float, float]
    feet: tuple[tuple[float, float, float], ...] = ()    # 直接顶在板面上的脚 (x, y, 离别的零件的孔中心至少多远)：系列压板的调高螺钉（ADR-0260 S16）


@dataclass(frozen=True)
class Spot:
    """这套夹具在共用底板上的位置：先绕原点转 turn 度（0 或 180），再平移"""

    id: str
    turn: int
    dx: float
    dy: float

    def at(self, x: float, y: float) -> tuple[float, float]:
        s = -1.0 if self.turn == 180 else 1.0
        return s * x + self.dx, s * y + self.dy


@dataclass
class Shared:
    """一块共用底板：holes 每个 [x, y, 定位孔直径, {夹具: 用途}]，板中心为原点"""

    size: tuple[float, float]
    d: float
    spots: dict[str, Spot] = field(default_factory=dict)
    holes: list[list] = field(default_factory=list)
    feet: list[tuple[float, float, float]] = field(default_factory=list)


def _free(feet, pts) -> bool:
    """脚不踩孔"""
    return all(math.hypot(x - p[0], y - p[1]) >= r - 1e-6 for x, y, r in feet for p in pts)


def _moved(f: Fixture, s: Spot) -> list[tuple[float, float, Hole]]:
    return [(*s.at(h.x, h.y), h) for h in f.holes]


def _inside(f: Fixture, s: Spot, pts, size, d: float) -> bool:
    hx, hy = size[0] / 2, size[1] / 2
    (a, b), (c, e) = s.at(f.box[0], f.box[1]), s.at(f.box[2], f.box[3])
    if max(abs(a), abs(c)) > hx + 1e-6 or max(abs(b), abs(e)) > hy + 1e-6:
        return False
    return all(abs(x) <= hx - 2 * d + 1e-6 and abs(y) <= hy - 2 * d + 1e-6 for x, y, _ in pts)


def _join(pts, holes, d: float) -> int | None:
    """这些孔并进去：返回要新打几个孔；有孔挨得太近返回 None"""
    new = 0
    for x, y, g in pts:
        near, at = min(((math.hypot(x - h[0], y - h[1]), k) for k, h in enumerate(holes)), default=(math.inf, -1))
        if near <= SAME_MM:
            if g.bore is not None and holes[at][2] not in (None, g.bore):        # 两种直径的定位孔不能共一个孔
                return None
            continue
        if near < 2 * d - 1e-6:                    # 中心距 < 2d 就是孔边相距 < 1d
            return None
        new += 1
    return new


def _span(f: Fixture, turn: int, size) -> tuple[float, float, float, float]:
    """平移量的范围：元件、零件不伸出板边"""
    x0, y0, x1, y1 = f.box if turn == 0 else (-f.box[2], -f.box[3], -f.box[0], -f.box[1])
    return -size[0] / 2 - x0, size[0] / 2 - x1, -size[1] / 2 - y0, size[1] / 2 - y1


def best_spot(f: Fixture, holes, size, d: float, turns: Sequence[int] = TURNS, step: float = 5.0, feet: Sequence = ()) -> tuple[int, Spot] | None:
    """这套夹具放哪儿新打的孔最少（并列取不转的、挪得少的）。先试“某个孔正好重合”的位置，一个都不行再按 step 逐格找"""
    best = None
    for turn in turns:
        s0 = -1.0 if turn == 180 else 1.0
        ax, bx, ay, by = _span(f, turn, size)
        if ax > bx + 1e-6 or ay > by + 1e-6:
            continue
        cand = {(0.0, 0.0)} | {(round(h[0] - s0 * g.x, 3), round(h[1] - s0 * g.y, 3)) for h in holes for g in f.holes}
        for grid in (False, True):
            if grid:
                nx, ny = int((bx - ax) / step + 1e-6), int((by - ay) / step + 1e-6)
                cand = {(round(ax + i * step, 3), round(ay + j * step, 3)) for i in range(nx + 1) for j in range(ny + 1)}
            for dx, dy in cand:
                s = Spot(f.id, turn, dx, dy)
                pts = _moved(f, s)
                if not _inside(f, s, pts, size, d) or (n := _join(pts, holes, d)) is None:
                    continue
                if not _free(feet, pts) or not _free([(*s.at(x, y), r) for x, y, r in f.feet], holes):
                    continue
                key = (n, round(math.hypot(dx, dy), 3), dx, dy)
                if best is None or key < best[0]:
                    best = (key, s)
            if best is not None:
                break
    return None if best is None else (best[0][0], best[1])


def _add(sh: Shared, f: Fixture, s: Spot) -> None:
    sh.spots[f.id] = s
    sh.feet += [(*s.at(x, y), r) for x, y, r in f.feet]
    for x, y, h in _moved(f, s):
        got = next((g for g in sh.holes if math.hypot(x - g[0], y - g[1]) <= SAME_MM), None)
        if got is None:
            got = [round(x, 3), round(y, 3), None, {}]
            sh.holes.append(got)
        if h.bore is not None:
            got[2] = h.bore
        old = got[3].get(f.id)
        got[3][f.id] = h.use if old is None else f"{old}、{h.use}"


def share(fixtures: Sequence[Fixture], size, d: float, turns: Sequence[int] = TURNS) -> Shared:
    """在这么大的板上尽量多放几套：每一套轮流打头，后面每次加新打孔最少的那套；放得最多、孔最少的留下"""
    best = None
    for first in fixtures:
        sh = Shared(tuple(size), d)
        left = [first, *(f for f in fixtures if f is not first)]
        while left:
            opts = [(b[0], k, b[1]) for k, f in enumerate(left[:1] if not sh.spots else left) if (b := best_spot(f, sh.holes, size, d, turns, feet=sh.feet)) is not None]
            if not opts:
                break
            _, k, s = min(opts, key=lambda o: (o[0], o[1]))
            _add(sh, left.pop(k), s)
        key = (-len(sh.spots), len(sh.holes))
        if best is None or key < best[0]:
            best = (key, sh)
    return best[1]


def plates(fixtures: Sequence[Fixture], sizes: Sequence[tuple[float, float]], d: float) -> tuple[list[Shared], list[str]]:
    """把这些夹具并到尽量少的底板上：从小到大找第一档全放得下的；都放不下时取放得最多的一档，剩下的另起一块。
    先都不转（转了加工程序要跟着转、操作的人要换边），不转并不到一块才许转 180°。
    返回 (底板, 一档都放不下的夹具)"""
    left, out = list(fixtures), []
    while left:
        got = None
        for turns, size in itertools.product(((0,), TURNS), sorted(sizes, key=lambda s: (s[0] * s[1], s[0]))):
            sh = share(left, size, d, turns)
            if got is None or len(sh.spots) > len(got.spots):
                got = sh
            if len(got.spots) == len(left):
                break
        if got is None or not got.spots:
            break
        out.append(got)
        left = [f for f in left if f.id not in got.spots]
    return out, [f.id for f in left]


def problems(sh: Shared, fixtures: Sequence[Fixture]) -> list[str]:
    """从头再查一遍（不靠上面搜索时的判断）：每套的孔都在、孔距、板边、不伸出板外"""
    bad = []
    hx, hy = sh.size[0] / 2, sh.size[1] / 2
    for i, a in enumerate(sh.holes):
        if hx - abs(a[0]) < 2 * sh.d - 1e-6 or hy - abs(a[1]) < 2 * sh.d - 1e-6:
            bad.append(f"孔 ({a[0]:g}, {a[1]:g}) 中心离板边不到 2d")
        for b in sh.holes[i + 1:]:
            if math.hypot(a[0] - b[0], a[1] - b[1]) - sh.d < sh.d - 1e-6:
                bad.append(f"孔 ({a[0]:g}, {a[1]:g}) 和 ({b[0]:g}, {b[1]:g}) 孔边相距不到 1d")
    for f in fixtures:
        s = sh.spots.get(f.id)
        if s is None:
            continue
        for x, y, h in _moved(f, s):
            g = next((g for g in sh.holes if math.hypot(x - g[0], y - g[1]) <= SAME_MM), None)
            if g is None or f.id not in g[3]:
                bad.append(f"{f.id} 要的孔（{h.use}）板上没有")
            elif h.bore is not None and g[2] != h.bore:
                bad.append(f"{f.id} 要的定位孔（{h.use}）没做，或直径不对")
        if not _free([(*s.at(x, y), r) for x, y, r in f.feet], [g for g in sh.holes if f.id not in g[3]]):
            bad.append(f"{f.id} 的调高螺钉踩到别的零件的孔")
        pts = [s.at(f.box[0], f.box[1]), s.at(f.box[2], f.box[3])]
        if any(abs(x) > hx + 1e-6 or abs(y) > hy + 1e-6 for x, y in pts):
            bad.append(f"{f.id} 的元件或零件伸出板边")
    return bad


# ---------------------------------------------------------------- 换型表
@dataclass(frozen=True)
class Item:
    """夹具上的一件（一根元件柱算一件）：编号、族、干什么用、在板上的位置（装它的螺柱或底座中心；说不出的给 None）、朝向"""

    id: str
    family: str
    what: str
    at: tuple[float, float] | None
    rot: int
    holes: tuple[str, ...] = ()    # 共用底板上的孔号
    setting: tuple | None = None   # 能调的件调到哪（系列压板：伸出量、压紧点高；ADR-0260 S16）


def _apart(x: Item, y: Item) -> float:
    return math.dist(x.at, y.at) if x.at is not None and y.at is not None else 0.0 if x.at == y.at else math.inf


def changeover(a: Sequence[Item], b: Sequence[Item]) -> dict[str, list]:
    """从夹具 a 换到夹具 b：不动（同一件、同位置、同朝向、调得一样）、调（同一件原地重调）、挪（同一件换位置）、换（同族换规格）、拆、装；一对多时就近配"""
    left, right = list(a), list(b)
    out: dict[str, list] = {"stay": [], "adjust": [], "move": [], "swap": [], "off": [], "on": []}

    def pair(name: str, ok) -> None:
        while got := min(((_apart(x, y), i, j) for i, x in enumerate(left) for j, y in enumerate(right) if ok(x, y)), default=None):
            out[name].append((left.pop(got[1]), right.pop(got[2])))
    pair("stay", lambda x, y: x.id == y.id and x.rot == y.rot and _apart(x, y) <= 2 * SAME_MM and x.setting == y.setting)
    pair("adjust", lambda x, y: x.id == y.id and x.rot == y.rot and _apart(x, y) <= 2 * SAME_MM)
    pair("move", lambda x, y: x.id == y.id)
    pair("swap", lambda x, y: x.family == y.family)
    out["off"], out["on"] = left, right
    return out


def as_fixture(fid: str, drill: Mapping, box, feet=()) -> Fixture:
    """开孔表（从板左下角量起）→ 以板中心为原点的孔"""
    L, W, _ = drill["size_mm"]
    return Fixture(fid, tuple(Hole(round(h["x_mm"] - L / 2, 4), round(h["y_mm"] - W / 2, 4), h["bore_mm"], h["use"]) for h in drill["holes"]), tuple(box), tuple(feet))


__all__ = ["Fixture", "Hole", "Item", "Shared", "Spot", "as_fixture", "best_spot", "changeover", "plates", "problems", "share"]

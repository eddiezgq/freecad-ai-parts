"""借零件自己的孔锁紧的直接模板（ADR-0260 S41，规则表 scheme-bolt）：照孔位做一块锁紧座，每个螺钉孔下面一个凸台，凸台托住孔口。
bolt-P、bolt-S：光孔，螺钉从上面穿过零件拧进凸台，零件在凸台和垫圈之间直上直下受压。
bolt-U：螺纹孔，螺钉从锁紧座背面穿上来拧进零件，把零件拉在凸台上，上面什么都不占。
定位靠另外两个孔插销，或者中心孔套凸台，或者外圆落进止口。
高件光靠底下夹不住的，再加扶正架（engine/fixture/steady.py，S42）。

往严里算：横向力靠零件和凸台之间的摩擦，加上定位的销、止口；销、止口顶多大的力有上限（孔壁压强、自己的弯曲），螺钉头下的摩擦不算。确定性，纯函数。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

from engine import rules
from engine.fixture import arbor as AR
from engine.fixture import assemble as A
from engine.fixture import bore as BO
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import matrices as M
from engine.fixture import pins as PN
from engine.fixture import scheme as S
from engine.fixture import steady as SY

table = M.bolt_table
WORDS = ("零件的孔对准凸台，套上定位的销或凸台，落平", "")
UP, DOWN = (0.0, 0.0, 1.0), (0.0, 0.0, -1.0)
RIM = 4.0                                       # 圆底外边留多宽


def _p(name: str):
    return table()["params"][name]["value"]


@dataclass(frozen=True)
class Hole:
    """一个竖直的孔：同一轴线上最细的一段"""

    c: tuple[float, float]
    r: float
    z0: float                                   # 最细那段孔壁的下端、上端
    z1: float


@dataclass(frozen=True)
class Grip:
    """孔口一圈怎么夹：托在 b、压在 a（从背面拉的：螺纹吃进去的那头），碰得到料的是半径 rin–R 的一圈里 on 这几个方向（30° 一档的序号），凸台半径 rp"""

    b: float
    a: float
    rin: float
    R: float
    rp: float
    washer: bool
    on: tuple[int, ...]
    bite: float = 1.0                           # 力矩先打几折：零件上的螺纹吃进去不到 1 倍直径的，按长度比例


@dataclass(frozen=True)
class Lay:
    d: int
    grip: Grip
    at: tuple[tuple[float, float], ...]         # 螺钉孔
    on: tuple[tuple[int, ...], ...]             # 各孔口哪几个方向碰得到料
    pins: tuple[Hole, ...]                      # 插销的两个孔，或者中心孔、外圆一个
    up: bool                                    # 从背面往上拧
    rim: bool                                   # pins 是外圆（落进止口）
    share: float                                # 力矩拧到几成
    pitch: float
    wall: tuple[float, float, float] | None     # 凸台连成一圈：圆心、半径；None：各立各的
    low: float                                  # 零件最低处
    lim: float                                  # 孔壁许用压强
    T: float = 0.0                              # 圆底多厚
    steady: SY.Frame | None = None              # 扶正架
    squeeze: float = 0.0                        # 拧到位时孔周围实体的压应力（MPa，按整颗螺钉的力）


def fastener(d: int) -> dict:
    return next(f for f in table()["fasteners"] if f["d_mm"] == d)


def holes(v: EC.View) -> list[Hole]:
    """竖直的孔，同一轴线并成一个，取最细的一段；一样细的分成几截、中间空着的，只取最低的一截"""
    by: dict[tuple, list[tuple[float, float, float]]] = {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "cylinder" and f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            by.setdefault((round(a[0] + v.off[0], 1), round(a[1] + v.off[1], 1)), []).append((round(f["radius_mm"], 3), v.fb[i][0][2], v.fb[i][1][2], a[0] + v.off[0], a[1] + v.off[1]))
    out = []
    for q in by.values():
        r = min(x[0] for x in q)
        s = [x for x in q if x[0] == r]
        s.sort(key=lambda x: x[1])
        z0, z1 = s[0][1:3]
        for x in s:
            z1 = max(z1, x[2]) if x[1] <= z1 + 0.5 else z1
        out.append(Hole((round(s[0][3], 4), round(s[0][4], 4)), r, z0, z1))
    return sorted(out, key=lambda h: (h.c, h.r))


def _spans(col: AR.Column, r: float) -> list[list[tuple[float, float]]]:
    """半径 r 的一圈，各个方向上竖直穿过零件的各段 [(下, 上)]，从低到高"""
    n = int(_p("ring_points"))
    at = lambda g: (col.c[0] + r * math.cos(g), col.c[1] + r * math.sin(g), 0.0)
    return [sorted(col.firm.chords(col.firm._back(col.v, at(2 * math.pi * k / n)), col.up)) for k in range(n)]


def _level(col: AR.Column, r: float) -> tuple[float, float, tuple[int, ...]] | None:
    """半径 r 的一圈夹在中间：(下, 上, 哪几个方向碰得到)。垫圈落在最高处，凸台托在它下面那一层；别的方向可以矮一截、空着，不许比这更高、更低"""
    got, tol = _spans(col, r), _p("level_mm")
    a = max((q[-1][1] for q in got if q), default=None)
    if a is None:
        return None
    b = min(q[0][0] for q in got if q)
    on = tuple(k for k, q in enumerate(got) if len(q) == 1 and q[0][1] >= a - tol and q[0][0] <= b + tol)
    return (b, a, on) if len(on) >= _p("ring_share") * len(got) else None


def _seat_ring(col: AR.Column, h: Hole, R: float, level) -> tuple[float, float, float, tuple[int, ...]] | None:
    """外半径 R 的一圈：(下, 上, 从多大半径起碰得到, 哪几个方向)。倒角、圆角让开；里、中、外三圈都要碰得到"""
    if (z := level(col, R)) is None:
        return None
    same = lambda q: q is not None and max(abs(q[0] - z[0]), abs(q[1] - z[1])) <= _p("level_mm")
    rs = (h.r + 0.05 + 0.25 * k for k in range(int((R - h.r) / 0.25) + 1))
    for r in rs:
        if r >= R - 0.5:
            return None
        if same(q := level(col, r)) and same(w := level(col, (r + R) / 2)):
            on = tuple(sorted(set(z[2]) & set(q[2]) & set(w[2])))
            return (z[0], z[1], r, on) if len(on) >= _p("ring_share") * _p("ring_points") else None
    return None


def _pillar(col: AR.Column, r: float, low: float, b: float) -> float | None:
    """凸台的半径：下面让得开就取大的"""
    return next((r + e for e in _p("pillar_over_mm") if not col.solid(r + e, low - 1.0, b - 0.1)), None)


def grip(v: EC.View, firm, h: Hole, d: int, low: float, high: float, col: AR.Column | None = None) -> Grip | str:
    """M d 的螺钉从上面穿过孔 h 怎么夹；夹不了返回原因。能用垫圈就用，垫圈放不平的用螺钉头直接压"""
    f, col = fastener(d), col or AR.Column(v, firm, h.c)
    if col.solid(h.r - 0.05, low - 1.0, high + 1.0):
        return "孔没有上下打通，或者中间有东西挡着"
    flat = False
    for dia, lid, washer in ((f["washer_d_min_mm"], f["washer_d_mm"], True), (f["head_d_mm"], f["head_d_mm"], False)):
        if dia / 2 < h.r + 0.8 or (q := _seat_ring(col, h, dia / 2, _level)) is None:
            continue
        flat = True
        if not col.solid(lid / 2 + 0.3, q[1] + 0.1, high + 1.0) and (rp := _pillar(col, lid / 2, low, q[0])) is not None:
            return Grip(round(q[0], 4), round(q[1], 4), round(q[2], 3), dia / 2, rp, washer, q[3])
    return "孔口是平的，可是上面放不下螺钉头，或者下面放不下凸台" if flat else "孔口没有一圈平的地方"


def thread_of(h: Hole, blind: bool) -> tuple[int, float] | None:
    """模型里的孔径多半是螺纹多大：底孔直径（d − P）、小径（d − 1.0825P）或者公称直径。公称直径的只认盲孔，通孔和过孔一样大的当光孔；几种都对得上取细的，
    同样粗的先粗牙。返回 (直径, 螺距)；认出来的也要人看图确认"""
    D, tol = 2 * h.r, _p("thread_tol_mm")
    if not blind and any(abs(D - q) <= 0.02 for q in rules.iso273_all()):
        return None                                         # 通孔正好是哪种螺钉的过孔：当光孔
    return next(((d, p) for f in sorted(table()["fasteners"], key=lambda f: f["d_mm"]) for d in [f["d_mm"]] for p in (f["pitch_mm"], *f["fine_pitch_mm"])
                 if blind and abs(D - d) <= 0.02 or d - 1.0825 * p - tol <= D <= d - p + tol), None)


def pull(v: EC.View, firm, h: Hole, low: float, high: float, col: AR.Column) -> tuple[int, float, Grip] | str:
    """螺纹孔 h：螺钉从背面拧进去，凸台托住孔口。返回 (直径, 螺距, 怎么夹) 或者原因"""
    blind = col.solid(h.r - 0.05, low - 1.0, high + 1.0)
    if (got := thread_of(h, blind)) is None:
        return "孔径对不上螺纹"
    (d, pitch), least = got, _p("bite_min_d")
    if col.solid(h.r - 0.05, low - 1.0, h.z1 - 0.1):
        return "孔不朝下，或者下面挡着"
    def level(c: AR.Column, r: float):
        got, tol = _spans(c, r), _p("level_mm")
        b = min((q[0][0] for q in got if q), default=None)
        on = () if b is None else tuple(k for k, q in enumerate(got) if q and q[0][0] <= b + tol and q[0][1] >= b + least * d)
        return (b, b + least * d, on) if len(on) >= _p("ring_share") * len(got) else None
    for R in (d * 1.0, d * 0.8):
        if R >= h.r + 0.8 and (q := _seat_ring(col, h, R, level)) is not None:
            z0 = max(q[0], h.z0)                            # 螺纹从哪里开始：孔口有沉孔、让位的要往里数
            deep = min(h.z1 - z0 - (pitch if blind else 0.0), 1.5 * d)            # 盲孔底上留一扣
            rin = max(q[2], rules.iso273_medium()[f"M{d}"] / 2)                    # 凸台上开的是过孔，比螺纹孔大
            if deep < least * d:
                return f"螺纹只有 {deep:.3g} mm 深，不够 {least:g} 倍直径"
            if (rp := _pillar(col, R, low, q[0])) is None:
                return "孔口下面放不下凸台"
            return d, pitch, Grip(round(q[0], 4), round(z0 + deep, 4), round(rin, 3), R, rp, False, q[3], min(1.0, round(deep / d, 3)))
    return "孔口没有一圈平的地方"


def preload(d: int, pitch: float | None = None) -> tuple[float, float]:
    """(额定力矩 N·m, 摩擦取下端时的最大预紧力 N)：头下摩擦半径取最小可能值 d/2，最大预紧力不超过 8.8 级保证载荷，力矩向下取到 0.1。
    pitch：细牙的螺距；细牙的保证载荷比粗牙大，这里照粗牙的用（偏安全）"""
    f, mu = fastener(d), F._strap_value("strap_bolt_tension", "μmin")
    P = pitch or f["pitch_mm"]
    den = 0.16 * P + 0.58 * (d - 0.649519 * P) * mu + d / 2 * mu
    t = math.floor(f["proof_n"] * den / 100.0 + 1e-9) / 10.0
    return t, F.screw_preload(t, d, P, mu, d / 2)[0]


def share(v: EC.View, firm, c, g: Grip, d: int, pitch: float | None = None) -> tuple[float, str, float]:
    """力矩最多拧到几成才不把孔口压坏：垫圈、凸台压着的一圈的平均压应力、孔周围一圈实体按合力算的压应力，都不超过许用"""
    top = preload(d, pitch)[1]
    p = top / (math.pi * (g.R**2 - g.rin**2) * len(g.on) / _p("ring_points"))
    mid = (g.rin + g.R) / 2
    ring = [firm._back(v, (c[0] + mid * math.cos(k * math.pi / 4), c[1] + mid * math.sin(k * math.pi / 4), g.a)) for k in range(8)]
    q = CR.column({"normal": [-v.m[2][k] for k in range(3)], "point_mm": firm._back(v, (*c, g.a))}, {"point_mm": firm._back(v, (*c, g.b))}, top, firm.chords, ring)
    lim = bearing_limit(firm)
    return min(g.bite, lim / p, firm.allow / q), f"孔口的压应力：压着的一圈 {p:.0f} MPa（许用 {lim:.0f}），孔周围 {q:.0f} MPa（许用 {firm.allow:.0f}），全力矩时" + (f"；螺纹吃进去只有 {g.bite:g} 倍直径" if g.bite < 1 else ""), q


def bearing_limit(firm) -> float:
    """螺钉头下、孔壁上的许用压强：屈服强度的几倍（VDI 2230 对 St37 的 260 MPa）"""
    return _p("bearing_yield_ratio") * firm.allow * CR._p("yield_safety")


def hold_cap(h: Hole, z0: float, rim: bool, lim: float) -> float:
    """定位的销、凸台、止口最多顶多大的横向力：孔壁（外圆）的投影压强，和它们自己从座面 z0 起当悬臂的弯曲，取小的；两个方向会一起用，除以 √2"""
    top, allow = tip(h, rim), _p("allow_mpa")
    arm = (h.z0 + top) / 2 - z0
    bent = allow * RIM**2 / (6 * arm) * h.r * math.pi / 3 if rim else allow * math.pi * h.r**3 / 4 / arm      # 止口：只算正对着的 60° 一段墙
    return min(lim * 2 * h.r * (top - h.z0), bent) / math.sqrt(2)


def bend(g: Grip, d: int, tall: float, pitch: float | None = None) -> float:
    """凸台（高 tall，中间攻丝）受滑动极限的横向力时，根部的弯曲应力"""
    w = math.pi / 32 * ((2 * g.rp) ** 4 - d**4) / (2 * g.rp)
    return _p("friction") * preload(d, pitch)[1] * tall / w


def ring_bend(wall, g: Grip, d: int, tall: float, pitch: float | None = None) -> float:
    """连成一圈的墙：最多几颗螺钉的横向力一起推，根部的弯曲应力"""
    a, b = 2 * (wall[2] + g.rp), 2 * (wall[2] - g.rp)
    return max(_p("screws")) * _p("friction") * preload(d, pitch)[1] * tall / (math.pi / 32 * (a**4 - b**4) / a)


def _wall(v: EC.View, firm, hs: Sequence[Hole], g: Grip, low: float) -> tuple[float, float, float] | None:
    """各孔在一个圆上、下面整圈让得开时，凸台连成一圈墙：(圆心 x, y, 半径)"""
    c = [sum(h.c[k] for h in hs) / len(hs) for k in (0, 1)]
    r = sum(math.dist(h.c, c) for h in hs) / len(hs)
    if r < 1.5 * g.rp or any(abs(math.dist(h.c, c) - r) > 0.3 for h in hs):
        return None
    col, k = AR.Column(v, firm, tuple(c)), max(2, math.ceil(2 * g.rp / _p("step_mm")))
    for i in range(k + 1):
        q = r - g.rp + 2 * g.rp * i / k
        for j in range(m := max(24, math.ceil(2 * math.pi * q / _p("step_mm")))):
            a = 2 * math.pi * j / m
            if any(z1 > low - 1.0 and z0 < g.b - 0.1 for z0, z1 in firm.chords(firm._back(v, (c[0] + q * math.cos(a), c[1] + q * math.sin(a), 0.0)), col.up)):
                return None
    return round(c[0], 4), round(c[1], 4), round(r, 4)


def _pick(at: Sequence[tuple[float, float]], n: int, c) -> tuple | None:
    """从一组孔里挑 n 个：绕一圈匀着挑，重心离边最远的"""
    o = [sum(p[k] for p in at) / len(at) for k in (0, 1)]
    q = sorted(at, key=lambda p: (round(math.atan2(p[1] - o[1], p[0] - o[0]), 6), p))
    sets = [q] if n == len(q) else [[q[(s + round(k * len(q) / n)) % len(q)] for k in range(n)] for s in range(len(q))]
    got = max(((PN._margin(s, c), [(-x, -y) for x, y in sorted(s)], tuple(s)) for s in sets), default=None)
    return got[2] if got and got[0] >= _p("cog_margin_mm") else None


def _pin_ok(col: AR.Column, h: Hole, low: float, top: float) -> bool:
    """孔 h 能不能从下面插销、套凸台：从座面到伸进去的一截都没有零件挡着。top：座面的高"""
    return into(h) >= _p("pin_into_min_mm") and not col.solid(h.r - 0.05, low - 1.0, h.z0 + into(h))


def into(h: Hole) -> float:
    """薄板的孔差半毫米到顶，厚的伸进七成"""
    return min(max(0.7 * (h.z1 - h.z0), h.z1 - h.z0 - 0.5), _p("pin_into_mm"))


def lays(fid: str, v: EC.View, firm, why: list[str]) -> Iterator[Lay]:
    low, high = min(b[0][2] for b in v.fb), max(b[1][2] for b in v.fb)
    hs, cog = holes(v), v.ends[0].c
    cols = {h: AR.Column(v, firm, h.c) for h in hs}
    top, got = low - _p("seat_gap_mm"), []
    for r in sorted({h.r for h in hs}, reverse=True):
        same = [h for h in hs if h.r == r]
        if len(same) < _p("holes_min"):
            continue
        if fid == "bolt-U":
            by, bad = {}, []
            for h in same:
                if isinstance(g := pull(v, firm, h, low, high, cols[h]), str):
                    bad.append(g)
                else:
                    by.setdefault((g[0], g[1], round(g[2].b, 1), g[2].R), []).append((h, g[2]))
            ok = [(k[0], k[1], q) for k, q in by.items() if len(q) >= _p("holes_min")]
            got += ok
            why += [] if ok else [f"{len(same)} 个 Ø{2 * r:g} 的孔：{w}" for w in dict.fromkeys(bad)]
            continue
        for f in sorted(table()["fasteners"], key=lambda f: -f["d_mm"]):
            d, by = f["d_mm"], {}
            if rules.iso273_fine()[f"M{d}"] > 2 * r + 0.01:
                continue
            bad = []
            for h in same:
                if isinstance(g := grip(v, firm, h, d, low, high, cols[h]), str):
                    bad.append(g)
                else:
                    by.setdefault((round(g.b, 1), round(g.a, 1), g.R, g.washer), []).append((h, g))
            ok = [q for q in by.values() if len(q) >= _p("holes_min")]
            if ok:
                got += [(d, f["pitch_mm"], q) for q in ok]
                break                                       # 穿得过、压得住的最大一号
            why += [f"{len(same)} 个 Ø{2 * r:g} 的孔：{w}" for w in dict.fromkeys(bad)]
    if not got:
        return
    span = lambda q: max(math.dist(a[0].c, b[0].c) for a in q for b in q)
    for d, pitch, q in sorted(got, key=lambda x: (-x[0], -round(span(x[2]), 3), x[2][0][0].c))[:int(_p("groups_max"))]:
        g = replace(q[0][1], rin=max(x[1].rin for x in q), rp=min(x[1].rp for x in q), a=min(x[1].a for x in q), on=min((x[1].on for x in q), key=len), bite=min(x[1].bite for x in q))
        tall, wall = g.b - top, None
        if (s := bend(g, d, tall, pitch)) > _p("allow_mpa") and ((wall := _wall(v, firm, [h for h, _ in q], g, low)) is None or ring_bend(wall, g, d, tall, pitch) > _p("allow_mpa")):
            why.append(f"M{d} 的凸台要高 {tall:.3g} mm，根部弯曲 {s:.0f} MPa，太细太高")
            continue
        sh, text, full = min(share(v, firm, h.c, g, d, pitch) for h, _ in q)
        if sh < _p("torque_min_share"):
            why.append(f"M{d} 拧到四成还会压坏孔口：{text}")
            continue
        for n in (n for n in _p("screws") if n <= len(q)):
            if (at := _pick([h.c for h, _ in q], n, cog)) is None:
                why.append(f"{n} 颗螺钉围不住重心")
                continue
            mid = [sum(h.c[k] for h, _ in q) / len(q) for k in (0, 1)]
            on = {h.c: x.on for h, x in q}
            rim = False
            if fid == "bolt-P":
                pins = _two(hs, cols, at, g, low, top, why)
            elif not (pins := _bore(hs, cols, at, g, (cog, mid), low, top)):
                pins, rim = _rim(v, firm, at, g, (cog, mid), low), True
                if not pins:
                    why.append("中间没有能从下面套上凸台的孔，外圆也落不进止口")
            if pins:
                yield Lay(d, g, at, tuple(on[p] for p in at), pins, fid == "bolt-U", rim, sh, pitch, wall, low, bearing_limit(firm), squeeze=round(full * sh, 1))


def _two(hs, cols, at, g: Grip, low: float, top: float, why: list[str]) -> tuple[Hole, ...]:
    """插销的两个孔：不是锁螺钉的，离得最远的一对"""
    a, b = _p("pin_d_mm")
    ok = [h for h in hs if a <= 2 * h.r <= b and h.z0 - top <= _p("pin_out_d") * 2 * h.r and all(math.dist(h.c, p) >= g.rp + h.r + 0.5 for p in at) and _pin_ok(cols[h], h, low, top)]
    far = max(((round(math.dist(p.c, q.c), 3), p.c, q.c, p, q) for p, q in itertools.combinations(ok, 2)), key=lambda x: x[:3], default=None)
    if far is None or far[0] < _p("pin_apart_mm"):
        why.append("除了锁螺钉的孔，没有另外两个能从下面插销的孔")
        return ()
    return far[3:]


def _bore(hs, cols, at, g: Grip, near, low: float, top: float) -> tuple[Hole, ...]:
    """中间的孔：最粗的先"""
    a, b = _p("bore_d_mm")
    for h in sorted((h for h in hs if a <= 2 * h.r <= b and min(math.dist(h.c, c) for c in near) <= _p("hole_center_max_mm")), key=lambda h: -h.r):
        if all(math.dist(h.c, p) >= g.rp + h.r + 0.5 for p in at) and _pin_ok(cols[h], h, low, top):
            return (h,)
    return ()


def _rim(v: EC.View, firm, at, g: Grip, near, low: float) -> tuple[Hole, ...]:
    """托的这一层上的外圆：锁紧座上一圈止口包住它，零件落进去定心。细的先（止口小）"""
    for i in sorted((i for i, f in enumerate(v.geom["faces"]) if f["surface"] == "cylinder" and not f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6), key=lambda i: v.geom["faces"][i]["radius_mm"]):
        f, a = v.geom["faces"][i], S._rot(v.m, v.geom["faces"][i]["axis_point"])
        h = Hole((round(a[0] + v.off[0], 4), round(a[1] + v.off[1], 4)), f["radius_mm"], v.fb[i][0][2], v.fb[i][1][2])
        z = min(h.z0 + _p("rim_into_mm"), h.z1)
        if min(math.dist(h.c, c) for c in near) > _p("hole_center_max_mm") or h.z0 > g.b + 2.5 or z < h.z0 + 2.0 or any(math.dist(h.c, p) + g.R > h.r + 0.1 for p in at):
            continue
        col = AR.Column(v, firm, h.c)
        if _round(col, h, h.z0 + 0.3, z) and not any(a_ < z and b_ > low - 1.0 for r in (h.r + 0.1, h.r + RIM / 2, h.r + RIM) for q in _spans(col, r) for a_, b_ in q):
            return (h,)
    return ()


def _round(col: AR.Column, h: Hole, z0: float, z1: float) -> bool:
    """外圆是不是一整圈（缺口不超过三分之一）"""
    got = _spans(col, h.r - 0.05)
    return sum(any(a <= z0 and b >= z1 for a, b in q) for q in got) >= _p("ring_share") * len(got)


def mounts(keep: Sequence[tuple[float, float, float]], r0: float, n: int, d: int, free: Callable | None = None) -> list[tuple[float, float]] | None:
    """装底板的 n 颗螺钉放哪：让开凸台、销（keep：圆心、半径），离得越开越好。r0：圆底现在的半径，放不下就往外放一圈；free(点)：这里从上面下得去扳手（零件先装在座上的）"""
    hd = F.SHCS_HEAD_MM[d][0] / 2
    for grow in range(0, 161 if free else 61, 5):
        rs = [r0 + grow - hd - RIM - 5 * k for k in range(40) if r0 + grow - hd - RIM - 5 * k > hd]
        c = [p for r in rs for k in range(36) for p in [(round(r * math.cos(k * math.pi / 18), 1), round(r * math.sin(k * math.pi / 18), 1))] if all(math.dist(p, q[:2]) >= q[2] + hd + 1.5 for q in keep) and (free is None or free(p))]
        if not c:
            continue
        out = [c[0]]
        while len(out) < n and (far := max(c, key=lambda p: (round(min(math.dist(p, q) for q in out), 3), p))):
            if min(math.dist(far, q) for q in out) < 3 * d:
                break
            out.append(far)
        if len(out) == n:
            return out
    return None


def _cyl(x: float, y: float, r: float, z0: float, z1: float) -> A.Box:
    """圆柱的外切盒子；精确复核时按圆柱算"""
    return A.Box((x - r, y - r, z0), (x + r, y + r, z1))


def _build(q: Lay, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    t, db, f, g = EC.Try(), F._plate_thread(plate)[2], fastener(q.d), q.grip
    T = q.T
    pin, wall = len(q.pins) == 2, RIM if q.rim else 0.0
    keep = [*((*p, g.rp) for p in q.at), *((*h.c, h.r + wall) for h in q.pins)]
    ring = _round_wall(q, T) if q.wall else ()
    keep += [((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2, g.rp) for b in ring]
    keep += [(*p, q.steady.D / 2) for p in q.steady.at] if q.steady else []
    r0 = max(math.hypot(x, y) + r for x, y, r in keep) + RIM
    if q.steady:                                            # 圆底不小于扶正板，底板才铺得够大
        r0 = max(r0, math.hypot(*q.steady.band.c) + q.steady.R)
    n = next((k for k in (2, 3, 4, 6) if k * db**2 >= len(q.at) * q.d**2), 6)
    hd = F.SHCS_HEAD_MM[db][0] / 2
    free = (lambda p: not any(b.lo[0] - hd < p[0] < b.hi[0] + hd and b.lo[1] - hd < p[1] < b.hi[1] + hd for b in v.cover)) if q.up else None
    if (scr := mounts(keep, r0, n, db, free)) is None:
        return "锁紧座上放不下装底板的螺钉"
    r0 = max(r0, *(math.hypot(*p) + F.SHCS_HEAD_MM[db][0] / 2 + RIM for p in scr))
    L = screw_up(q) if q.up else 0.0
    mk = EP.bolt_seat(r0, T, g.b, [*q.at], q.d, 2 * g.rp, [(*h.c, 2 * h.r, tip(h, q.rim)) for h in q.pins], scr, plate, q.up, q.rim, q.pitch, bool(q.wall), g.a - L if q.up else 0.0, (q.steady.at, SY.post(q.steady.D)["foot_d_mm"]) if q.steady else None)
    sm = EP.hole_screw(f, g.washer, L if q.up else g.a - g.b, plate, None if q.pitch == f["pitch_mm"] else q.pitch, q.up)
    cid, sid = mk.comp["id"], sm.comp["id"]
    t.made |= {cid: mk.comp, sid: sm.comp}
    t.pieces.append(S.Piece("锁紧座", cid, "locating_plate", "locate", tuple(EC._cell(pl, *h) for h in scr), (0.0, 0.0, 0.0), 0,
                            (_cyl(0.0, 0.0, r0, 0.0, T), *(_cyl(*p, g.rp, T, g.b) for p in q.at), *ring, *(() if q.rim else (_cyl(*h.c, h.r, T, tip(h, False)) for h in q.pins)), *(_lip(q.pins[0], T, tip(q.pins[0], True)) if q.rim else ())), "锁紧座", True, mk.why))
    wr, wh = (f["washer_d_mm"] / 2, f["washer_h_mm"]) if g.washer else (f["head_d_mm"] / 2, 0.0)
    mid = (g.rin + g.R) / 2
    for i, (x, y) in enumerate(q.at, 1):
        t.pieces.append(S.Piece(f"螺钉{i}", sid, "clamp_strap", "clamp", (), (x, y, g.a), 0,
                                (_cyl(x, y, (q.d - 1.0825 * f["pitch_mm"]) / 2 - 0.1, g.b, g.a),) if q.up else (*((_cyl(x, y, wr, g.a, g.a + wh),) if wh else ()), _cyl(x, y, f["head_d_mm"] / 2, g.a + wh, g.a + wh + f["head_h_mm"])), "螺钉", True, sm.why))
        ks = [2 * math.pi * k / _p("ring_points") for k in spread4(q.on[i - 1])]
        ring = [(x + mid * math.cos(k), y + mid * math.sin(k)) for k in ks]
        t.rows += [M.Row(f"凸台{i}-{k + 1}", "support", "point", (*p, g.b), UP, cid, "locating_plate", True, True) for k, p in enumerate(ring)]
        t.rows += [M.Row(f"螺钉{i}-{k + 1}", "clamp", M.contact_of("clamp_strap"), (*p, g.a), DOWN, sid, "clamp_strap", False, True, True) for k, p in enumerate(ring)]
    a = q.pins[0]
    kind = "locating_pin_round"
    t.rows += [M.Row(f"{'圆柱销' if pin else '止口' if q.rim else '中心凸台'}-{k + 1}", "locate", M.contact_of(kind), (*a.c, (a.z0 + tip(a, q.rim)) / 2), m, cid, kind, True, False, cap_n=hold_cap(a, T, q.rim, q.lim)) for k, m in enumerate(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)))]
    if pin:
        b, L = q.pins[1], math.dist(a.c, q.pins[1].c)
        kind = "locating_pin_diamond"
        t.rows.append(M.Row("菱形销", "locate", M.contact_of(kind), (*b.c, b.z0 + into(b) / 2), (-(b.c[1] - a.c[1]) / L, (b.c[0] - a.c[0]) / L, 0.0), cid, kind, True, False, cap_n=hold_cap(b, T, False, q.lim)))
    if not q.up:
        t.steps.append(f"锁紧座 {S.short(cid)}（要做）：{len(scr)} 颗 M{db} 内六角螺钉装在底板上")
    if q.steady:
        _prop(t, q.steady, plate)
    t.geo.append(f"{'两根销和零件的孔' if pin else '止口和零件的外圆' if q.rim else '中间的凸台和零件的孔'}名义相等，配合出图定，套上 {tip(a, q.rim) - a.z0:.3g} mm；螺钉杆在零件的孔里，不按包络查；凸台、螺钉头和零件别的地方按真实形状查过，不碰")
    return t, []


def _prop(t: EC.Try, s: SY.Frame, plate) -> None:
    """扶正架的件、受力、步骤"""
    b, w = s.band, SY.post(s.D)
    mk = EP.steady_frame(s.D, b.z0 - s.foot, s.at, s.R, 2 * b.r, b.z1 - b.z0, w, s.pinch[0], s.slit, s.side, plate)
    cid, z = mk.comp["id"], (b.z0 + b.z1) / 2
    t.made[cid] = mk.comp
    t.pieces.append(S.Piece("扶正架", cid, "locating_pin_round", "locate", (), (*b.c, s.foot), 0, (*(_cyl(*p, s.D / 2, s.foot, b.z0) for p in s.at), *_lip(Hole(b.c, b.r + 0.1, b.z0, b.z1), b.z0, b.z1)), "扶正架", True, mk.why))
    toward = [((b.c[0] - x) / (n := math.dist(b.c, (x, y))), (b.c[1] - y) / n, 0.0) for x, y in s.at]      # 每半块两处，正对着立柱
    t.rows += [M.Row(f"扶正板-{k + 1}", "locate", "point", (b.c[0] - b.r * m[0], b.c[1] - b.r * m[1], z), m, cid, "locating_pin_round", False, True, cap_n=s.cap) for k, m in enumerate(toward)]
    t.geo.append(f"扶正板的孔和零件外圆 Ø{2 * b.r:.4g} 名义相等，配合出图定；扶在离底板 {b.z0:.4g}–{b.z1:.4g} mm 高，抱紧以后每处的正压力按 {s.cap:.0f} N 算（{s.lim}定的）")


def screw_up(q: Lay) -> float:
    """从背面拧的螺钉多长：长度系列里最长的一档，头正好沉进圆底；沉孔挖多深跟着它定，螺纹吃进零件的长度就不差"""
    most = q.grip.a - fastener(q.d)["head_h_mm"] - 1.0
    return float(max(x for s in F.ISO4762_LENGTHS.values() for x in s if x <= most))


def tip(h: Hole, rim: bool) -> float:
    """销、凸台、止口顶到多高"""
    return min(h.z0 + _p("rim_into_mm"), h.z1) if rim else h.z0 + into(h)


def _round_wall(q: Lay, z0: float) -> tuple[A.Box, ...]:
    """连成一圈的墙：沿圆排一串圆柱，中间的缝不到半径的一成"""
    x, y, r = q.wall
    n = max(24, math.ceil(2 * math.pi * r / (0.8 * q.grip.rp)))
    return tuple(_cyl(x + r * math.cos(2 * math.pi * k / n), y + r * math.sin(2 * math.pi * k / n), q.grip.rp, z0, q.grip.b) for k in range(n))


def _lip(h: Hole, z0: float, z1: float) -> tuple[A.Box, ...]:
    """止口一圈：沿圆排一串圆柱，都在外圆外面"""
    out, n = [], max(24, math.ceil(2 * math.pi * (h.r + RIM / 2) / (0.4 * RIM)))
    for k in range(n):
        g, w = 2 * math.pi * k / n, RIM / 2 - 0.05
        x, y = h.c[0] + (h.r + RIM / 2) * math.cos(g), h.c[1] + (h.r + RIM / 2) * math.sin(g)
        out.append(A.Box((x - w, y - w, z0), (x + w, y + w, z1)))
    return tuple(out)


def spread4(on: Sequence[int]) -> list[int]:
    """碰得到的方向里匀着挑四个"""
    return [on[round(k * len(on) / 4) % len(on)] for k in range(4)]


def thick(d: int, db: int, up: bool = False) -> float:
    """圆底多厚：螺纹旋合够、装底板的螺钉头沉得下；从背面拧的，头沉进底面，头下面还留 1 倍直径的料"""
    return max(EP.seat_flange(db), EP._ceil5(fastener(d)["head_h_mm"] + 1.0 + d if up else 1.2 * d + 5.0))


def _torque(d: int) -> float:
    return preload(d)[0]


def _prop_steps(p: S.Placement, s: SY.Frame) -> None:
    w, (d, tq, _f), cid = SY.post(s.D), s.pinch, next(x.comp_id for x in p.pieces if x.name == "扶正架")
    p.steps.append(f"零件锁紧以后装扶正架（{S.short(cid)}，要做）：{len(s.at)} 根立柱用扳手卡住扁位拧进锁紧座，到 {_torque(w['foot_d_mm']):g} N·m；扶正板的两半从两边合上，套住外圆、落在立柱顶上；先把两颗 M{d} 螺钉交替拧到 {tq:g} N·m 抱紧零件，再拧紧 {len(s.at)} 颗 M{w['top_d_mm']} 螺钉到 {_torque(w['top_d_mm']):g} N·m，把板锁在立柱上，别把零件别歪")
    p.notes.append("扶正架挡着零件的四周，这次装夹只铣顶面；扶正板抱的外圆要先加工过，板孔照它的实测尺寸配，间隙不超过 0.03 mm（匀着抱才不会把薄壁压扁）")


def _tighten(p: S.Placement, q: Lay) -> None:
    f, n, full = fastener(q.d), 4 * len(q.at), preload(q.d, q.pitch)[0]
    t = math.floor(full * q.share * 10 + 1e-9) / 10
    sid = next(x for x in p.pieces if x.role == "clamp").comp_id
    p.straps[sid] = {"d": q.d, "bolts": len(q.at), "torque": t, "max": full, "points": n, "lean": 0.0, "pitch": q.pitch, "squeeze_mpa": q.squeeze, "arm": [q.d / 2, f["head_d_mm"] / 2 if q.up else q.grip.R], **({"rated": full} if t < full else {})}
    w = CR.press_min(p.straps[sid])
    p.clamp_force_n = [w] * n
    name = f"M{q.d}" + (f"×{q.pitch:g}" if q.pitch != f["pitch_mm"] else "")
    p.clamp_force = [f"螺钉：{len(q.at)} 颗 {name} 各拧 {t:g} N·m，每颗至少 {4 * w:.0f} N"] * n
    less = f"（全力矩 {full:g}，再紧会压坏孔口或者拉坏螺纹）" if t < full else ""
    if q.up:
        p.steps[:] = [x for x in p.steps if x != WORDS[0]]
        p.steps.insert(1, f"先在台子上把零件装到锁紧座（{S.short(next(x for x in p.pieces if x.name == '锁紧座').comp_id)}，要做）上：{WORDS[0]}；{len(q.at)} 颗 {name} 内六角螺钉从座的背面穿上来拧进零件的螺纹孔，对角交替拧到 {t:g} N·m{less}；再把座装到底板上，螺钉从零件外面下扳手")
        p.notes.append("螺钉全在零件下面，顶面、四周都空着；借来的孔要是没有螺纹，这套不能用")
        return
    p.steps.append(f"{len(q.at)} 颗 M{q.d} 内六角螺钉{'加平垫圈' if q.grip.washer else '（不加垫圈，孔口放不下）'}，穿过零件的孔拧进凸台，对角交替拧到 {t:g} N·m{less}")
    p.notes.append("螺钉头占着的地方这次装夹铣不到；借来锁螺钉的孔要是螺纹孔，这套不能用")


def _base(plates: Sequence[Mapping], d: int) -> Mapping:
    """装底板的螺纹：不细于锁零件的，至少 M8；没有就取最粗的"""
    q = sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2])
    return next((p for p in q if F._plate_thread(p)[2] >= max(d, 8)), q[-1])


def _head_top(q: Lay) -> float:
    f = fastener(q.d)
    return q.grip.a + f["washer_h_mm"] + f["head_h_mm"]


def _taken(q: Lay) -> list[tuple[float, float, float]]:
    """座面上凸台、销、止口、螺钉头占着的圆"""
    f = fastener(q.d)
    out = [*((*p, max(q.grip.rp, 0.0 if q.up else f["washer_d_mm"] / 2)) for p in q.at), *((*h.c, h.r + (RIM if q.rim else 0.0)) for h in q.pins)]
    return out + [((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2, q.grip.rp) for b in (_round_wall(q, q.T) if q.wall else ())]


def _lift(q: Lay, dz: float) -> Lay:
    """圆底加厚 dz，零件跟着抬高"""
    return replace(q, T=q.T + dz, grip=replace(q.grip, b=q.grip.b + dz, a=q.grip.a + dz), pins=tuple(Hole(h.c, h.r, h.z0 + dz, h.z1 + dz) for h in q.pins), low=q.low + dz)


def _hit(firm, got: S.Placement, why: list[str], s: SY.Frame | None = None) -> bool:
    """按真实实体精确复核：碰了记下原因。s：扶正架，它的板按整块圆环和零件求交"""
    over = getattr(firm, "overlap", None)
    if s is not None and over is not None and (x := over(got.rotation, got.offset, s.band.r + 0.05, s.R, s.band.z0, s.band.z1, s.band.c)) > 1.0:
        why.append(f"精确复核没过：扶正板和零件重叠 {x:.1f} mm³")
        return True
    if firm.exact is not None and (hit := firm.exact(got)):
        why.append("精确复核没过：" + "；".join(hit[:2]))
        return True
    return False


def _try(fid: str, geom: Mapping, w: Lay, v: EC.View, plate, i) -> S.Placement | str:
    """一种摆法搭起来；不行返回原因"""
    got = EC._finish(fid, w, v, [(replace(v.ends[0], c=(0.0, 0.0)), None)], plate, {}, None, 0.0, {}, _build, WORDS, replace(i, W=i.L, y0=i.x0, ny=i.nx, py=i.px))
    if isinstance(got, str):
        return got
    _tighten(got, w)
    if w.steady:
        _prop_steps(got, w.steady)
    heads = [x for x in got.pieces if x.role == "clamp"]
    got.lids = [(*x.origin[:2], max(b.hi[0] for b in x.boxes) - x.origin[0] + _p("edge_mm"), max(b.hi[2] for b in x.boxes)) for x in heads if not w.up]
    if len(S.top_spots(geom, got)[0]) < 4:
        return "螺钉头占到了最高那个面的边上，刀没地方切"
    return got


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None, firm=None) -> S.Placement:
    """按模板放件，参数同 site.place。倍数到了 need 就停，都不到取最大的"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm") or firm is None:
        out.why.append(F4.NO_COG if firm else "没给零件实体，孔口平不平、通不通查不了")
        return out
    why, best, tried, seen, ran = [], None, 0, set(), []
    good = lambda: best is not None and (hold is None or need is not None and (best[0] or 0.0) >= need)
    for v0 in BO.views(geom):
        if v0.m in seen or good():
            continue
        seen.add(v0.m)
        for q in lays(fid, v0, firm, why):
            first = _base(plates, q.d)
            db = F._plate_thread(first)[2]
            plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
            i = A.plate_info(plate)
            o = [sum(p[k] for p in q.at) / len(q.at) for k in (0, 1)] if fid == "bolt-P" else q.pins[0].c      # 不限转动的那根轴要正好是定心的孔、外圆
            q = replace(q, T=thick(q.d, db, q.up))
            m = (-o[0], -o[1], q.T + _p("seat_gap_mm") - q.low)
            mv = lambda c, m=m: (c[0] + m[0], c[1] + m[1])
            w = replace(q, grip=replace(q.grip, b=q.grip.b + m[2], a=q.grip.a + m[2]), at=tuple(mv(c) for c in q.at), pins=tuple(Hole(mv(h.c), h.r, h.z0 + m[2], h.z1 + m[2]) for h in q.pins), wall=q.wall and (*mv(q.wall[:2]), q.wall[2]), low=q.low + m[2])
            e = replace(v0.ends[0], z=q.grip.b)
            v = EC.moved(replace(v0, ends=[e]), m)
            tried += 1
            if isinstance(got := _try(fid, geom, w, v, plate, i), str):
                why.append(got)
                continue
            s = hold(got) if hold else None
            ran.append((s or 0.0, len(ran), w, v, plate, i))
            if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:      # 先算力，比手上的好才精确复核（慢）
                if _hit(firm, got, why):
                    ran.pop()
                else:
                    best = (s, got)
            if good():
                break
    least = (need or 0.0) / _p("stop_margin")                    # 要求的倍数，不带余量
    if hold is not None and need is not None and (best is None or (best[0] or 0.0) < least):     # 底下夹不住的：最好的几种摆法再加扶正架
        for _s, _n, w, v, plate, i in sorted(ran, key=lambda x: (-x[0], x[1]))[:int(_p("steady_tries"))]:
            dz = max(w.T, _p("steady_seat_mm")) - w.T           # 立柱要拧进圆底，圆底不够厚的加厚
            w, v = _lift(w, dz), EC.moved(v, (0.0, 0.0, dz))
            fs, done = [f for f in SY.frames(v, firm, w.grip.b, w.T, _taken(w), w.lim) if w.up or f.band.z0 > _head_top(w) + 1.0], False      # 板要高过螺钉头
            for f in [*fs[-1:], *fs[:-1]]:                       # 先试最粗的：它都不够，细的不用试；够了再从细的找起
                tried += 1
                if isinstance(got := _try(fid, geom, replace(w, steady=f), v, plate, i), str):
                    why.append(got)
                    continue
                s = hold(got) or 0.0
                if (best is None or s > (best[0] or 0.0) + 1e-6 or done and s >= least) and not _hit(firm, got, why, f):
                    best = (s, got)
                    if done and s >= least:
                        break
                if s < least and not done:
                    break
                done = True
            if best is not None and (best[0] or 0.0) >= least:
                break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["没有三个以上同规格、同一层的竖直孔"]
        return out
    best[1].notes += [f"借孔锁紧的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
    return best[1]


__all__ = ["Grip", "Hole", "Lay", "bend", "fastener", "grip", "holes", "lays", "mounts", "place", "preload", "pull", "share", "table", "thread_of"]

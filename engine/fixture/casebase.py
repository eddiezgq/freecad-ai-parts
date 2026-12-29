"""案例库（ADR-0260 S28）：按“怎么夹”找像的案例，由它们投票排出先试哪族模板。

纯函数：不联网、不调 AI、不读写文件。
- **特征**：只取夹具用得上的量，每个都折成 0–1：大平面、能插销的孔、中间的孔、两侧平行面、长外圆、短外圆、斜面曲面占多少、三边比例、实心度、大小。
  和 partfamily 的拓扑指纹是两把尺：指纹认“是不是同一个零件的变型”，这里认“能不能用同一种夹法”。
- **找**：特征逐项比，差的平方取平均再开方；0 是一样，1 是处处相反。说得出像在哪、差在哪。
- **投票**：最像的 K 个案例，每族模板行就投赞成、不行就投反对，越像票越重；再掺一点全库的平均（案例少的时候不至于一票定音）。
- 只管先后，不管能不能用：能不能用一律由新零件上的全部校核定。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.fixture import clampcode as C
from engine.fixture import topology as T

K = 7                       # 看最像的几个
PRIOR = 1.0                 # 全库平均算几票
NEAR = 0.05                 # 票重 = 1 / (距离 + NEAR)，再按最像的那个归一；距离为 0 时不至于无穷大
WIDE = 1.25                 # 力矩上限是下限的这么多倍以上算宽裕（ADR-0260 S28 设计值）
PIN_D = (5.0, 60.0)         # 能插定位销的孔径，mm
BORE_MAX = 120.0            # 能套定心轴头的孔径上限，mm（S27）

NAMES = {"size": "大小", "flat": "扁", "long": "细长", "fill": "实心", "wall": "壁厚", "base": "大平面", "pins": "同一面上有两个能插销的孔", "bore": "中间有孔",
         "sides": "两侧有平行面", "shaft": "长外圆", "disc": "短外圆", "odd": "斜面和曲面多"}


def _unit(x: float) -> float:
    return round(min(1.0, max(0.0, x)), 4)


def features(geom: Mapping) -> dict[str, float]:
    """零件几何 → 夹具用得上的特征，每项 0–1"""
    rec = T.recognize(geom)
    m, ax = C.measures(geom, rec), geom["obb"]["axes"]
    L, M, S = m["L"], m["M"], m["S"]
    by: dict[str, list] = {}
    for c in rec["clamp_candidates"]:
        by.setdefault(c["kind"], []).append(c)
    big = by.get("plane", [])
    base = big[0] if big else None
    near = [h for h in rec["features"] if h["kind"] == "hole"]
    pins = _pin_pairs(geom, rec, {c["plane"] for c in big})
    bore = [min(h["diameters_mm"]) for h in near if h.get("through") and min(h["diameters_mm"]) <= BORE_MAX and _central(h, geom, ax)]
    boss = [f for f in rec["features"] if f["kind"] == "boss"]
    total = sum(f["area_mm2"] for f in geom["faces"])
    odd = sum(f["area_mm2"] for f in geom["faces"] if not _square(f, ax))
    return {"size": _unit(math.log10(max(L, 10.0) / 10.0) / 2.0), "flat": _unit(1 - S / M), "long": _unit(1 - M / L), "fill": _unit(m["fill"]), "wall": _unit(m["ts"]),
            "base": _unit(base["area_mm2"] / (L * M) if base else 0.0), "pins": _unit(max(pins, default=0.0) / L), "bore": _unit(max(bore, default=0.0) / M),
            "sides": _unit(C.opposite_pairs(rec) / 3), "shaft": _unit(max((f["length_mm"] / L for f in boss if f["length_mm"] >= max(f["diameters_mm"])), default=0.0)),
            "disc": _unit(max((max(f["diameters_mm"]) / L for f in boss if f["length_mm"] < max(f["diameters_mm"])), default=0.0)), "odd": _unit(odd / total)}


def _pin_pairs(geom: Mapping, rec: Mapping, planes) -> list[float]:
    """同一个大平面上、孔径都能插销的两个孔的距离。候选表只留孔距最大的几对，会把合用的截掉，所以从全部孔里重数"""
    nb, ps = T.neighbors(geom), [f for f in rec["features"] if f["kind"] == "plane" and f["id"] in planes]
    on: dict[str, list] = {}
    for h in rec["features"]:
        if h["kind"] == "hole" and PIN_D[0] <= min(h["diameters_mm"]) <= PIN_D[1]:
            for p in T._opens_on(h, ps, nb):
                on.setdefault(p, []).append(h)
    return [T._line_dist(a["axis_point"], a["axis_dir"], b["axis_point"]) for hs in on.values() for a, b in itertools.combinations(hs, 2)]


def _central(h: Mapping, geom: Mapping, ax) -> bool:
    """孔的轴线从零件中间穿过：离有向外包中心的距离不到垂直方向尺寸的一成"""
    v = [a - b for a, b in zip(geom["obb"]["center"], h["axis_point"], strict=True)]
    d = h["axis_dir"]
    k = sum(a * b for a, b in zip(v, d, strict=True))
    off = math.sqrt(sum((a - k * b) ** 2 for a, b in zip(v, d, strict=True)))
    side = [s for a, s in zip(ax, geom["obb"]["size_mm"], strict=True) if abs(sum(x * y for x, y in zip(a, d, strict=True))) < C.AXIS_COS]
    return off <= 0.1 * max(side, default=0.0)


def _square(f: Mapping, ax) -> bool:
    """正着的平面，或者轴线正着的圆柱面：夹具的元件碰得正"""
    d = f.get("normal") if f["surface"] == "plane" else f.get("axis_dir") if f["surface"] == "cylinder" else None
    return d is not None and any(abs(sum(x * y for x, y in zip(d, a, strict=True))) >= C.AXIS_COS for a in ax)


def distance(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    return math.sqrt(sum((a[k] - b[k]) ** 2 for k in NAMES) / len(NAMES))


@dataclass(frozen=True)
class Near:
    id: str
    distance: float
    card: Mapping
    like: tuple[str, ...] = ()          # 像在哪：两边都明显有的
    unlike: tuple[str, ...] = ()        # 差在哪：差得最多的


def nearest(f: Mapping[str, float], cards: Sequence[Mapping], k: int = K, skip: Sequence[str] = ()) -> list[Near]:
    """最像的 k 个案例，近的在前"""
    got = sorted((distance(f, c["features"]), c["id"], c) for c in cards if c["id"] not in skip)[:k]
    out = []
    for d, i, c in got:
        g = c["features"]
        like = sorted((n for n in NAMES if n != "size" and min(f[n], g[n]) >= 0.4 and abs(f[n] - g[n]) <= 0.2), key=lambda n: -min(f[n], g[n]))
        far = sorted((n for n in NAMES if abs(f[n] - g[n]) > 0.25), key=lambda n: -abs(f[n] - g[n]))
        out.append(Near(i, round(d, 4), c, tuple(NAMES[n] for n in like[:3]), tuple(NAMES[n] for n in far[:2])))
    return out


@dataclass(frozen=True)
class Pick:
    family: str
    score: float                        # 0–1：像的案例里这族行得通的份量
    yes: tuple[str, ...] = field(default=())      # 投赞成的案例，近的在前
    no: tuple[str, ...] = field(default=())


def vote(near: Sequence[Near], cards: Sequence[Mapping], families: Sequence[str], skip: Sequence[str] = ()) -> list[Pick]:
    """各族模板按份量从高到低排；一样的照 families 的次序。没试出结果的（到时间、出错）不投票"""
    ok = lambda c, f: {"passed": 1.0, "failed": 0.0, "crushed": 0.0}.get(c["methods"].get(f, {}).get("outcome"))
    base = min((n.distance for n in near), default=0.0) + NEAR
    out = []
    for f in families:
        all_ = [v for c in cards if c["id"] not in skip and (v := ok(c, f)) is not None]
        num, den = PRIOR * (sum(all_) / len(all_) if all_ else 0.0), PRIOR
        yes, no = [], []
        for n in near:
            v = ok(n.card, f)
            if v is None:
                continue
            w = base / (n.distance + NEAR)
            num, den = num + w * v, den + w
            (yes if v else no).append(n.id)
        out.append(Pick(f, round(num / den, 4), tuple(yes), tuple(no)))
    return sorted(out, key=lambda p: (-p.score, list(families).index(p.family)))


def width(torque: Sequence[float | None] | None, floor: float = 0.0) -> float:
    """力矩范围有多宽：上限 / 下限；没有就是 0。floor：螺栓拧紧不许低于额定的这个份数，下限比它小按它算"""
    lo, hi = torque or (None, None)
    return hi / max(lo, floor) if lo and hi else 0.0


__all__ = ["NAMES", "WIDE", "K", "Near", "Pick", "distance", "features", "nearest", "vote", "width"]

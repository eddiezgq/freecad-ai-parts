"""拼装搜索（ADR-0164 第 4、4a 节）：给定零件、定位点、压紧要求和有货的元件，在孔系底板上找一组“元件柱”把每个点都够到，
互不干涉、孔不重用、库存够；目标依次是元件个数最少、压紧点间距最大。确定性，纯函数：不联网、不调用 AI、不读数据库。

坐标：底板顶面中心为原点，z 向上（底板顶面 z = 0）。转角都是从上往下看逆时针。几何按长方体包络（偏保守）；
精确距离和刀具扫掠区在第 6 步做。拼不出时逐点写明卡在哪里，不猜。
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property

from engine.fixture import connect
from engine.fixture.elements import KIND_TEXT
from engine.values import nominal

TOL = 1e-3                 # 高度、平面重合的数值容差（mm）
OVERLAP = 1e-6             # 重叠体积判定容差（mm）
MAX_BASE = 3               # 一根柱子下面最多垫几件
NODE_LIMIT = 200_000       # 分支限界的结点上限
ROTS = (0, 90, 180, 270)
RIGID = ("support_block", "spacer")
SIDE = ("stop", "locating_plate")
CLAMPS = ("clamp_strap", "toggle_clamp")


# ---------------------------------------------------------------- 输入
@dataclass(frozen=True)
class Box:
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]


@dataclass(frozen=True)
class LocPoint:
    """定位点（零件坐标）：法向指向零件内部，只能是 +z（底面支承）或 ±x、±y（侧面挡块）。
    slide_mm：点在所在面内可以挪动的范围（各方向不超过它），由人或 AI 给；0 表示一点不能挪。
    实际接触点取元件工作面上离给定点最近的点，拼好后交给 F1"""

    name: str
    point: tuple[float, float, float]
    normal: tuple[float, float, float]
    slide_mm: float = 0.0


@dataclass(frozen=True)
class ClampZone:
    """要压的顶面区域（零件坐标，z 为顶面高度）、几个压紧点、离区域边的余量"""

    name: str
    polygon: tuple[tuple[float, float], ...]
    z: float
    count: int
    margin_mm: float


@dataclass
class Part:
    name: str
    boxes: list[Box]


# ---------------------------------------------------------------- 元件信息
def _num(comp: Mapping, name: str):
    pv = comp["params"].get(name)
    return nominal(pv) if isinstance(pv, Mapping) else None


def _pair(comp: Mapping, name: str):
    pv = comp["params"].get(name)
    v = pv.get("value") if isinstance(pv, Mapping) else None
    return (float(v[0]), float(v[1])) if isinstance(v, (list, tuple)) and len(v) == 2 else None


def _port(comp: Mapping, pid: str):
    return next((p for p in comp.get("ports", []) if p["id"] == pid), None)


@dataclass(frozen=True)
class Elem:
    comp_id: str
    kind: str
    L: float
    W: float
    H: float
    mount: tuple[float, float]                         # mount 原点（元件坐标 xy）
    mount_pos: tuple[tuple[float, float], ...]        # mount 各位置（相对 mount 原点）
    top: tuple[float, float, int, int] | None          # 顶面孔网：第一孔 xy、孔数
    adjust: tuple[float, float] | None
    reach: float | None
    clamp_h: tuple[float, float] | None
    force: float | None


def elem_info(comp: Mapping) -> Elem:
    m = _port(comp, "mount")
    mo = m["frame"]["origin_mm"]
    raw = m["spec"]["positions_mm"]
    raw = raw.get("value") if isinstance(raw, Mapping) else raw
    pos = tuple((float(a), float(b)) for a, b in raw)
    g = _port(comp, "grid_top")
    top = None
    if g is not None:
        go = g["frame"]["origin_mm"]
        top = (float(go[0]), float(go[1]), int(nominal(g["spec"]["count_x"])), int(nominal(g["spec"]["count_y"])))
    return Elem(comp["id"], comp["params"]["element_kind"]["value"], float(_num(comp, "length_mm")),
                float(_num(comp, "width_mm")), float(_num(comp, "height_mm")), (float(mo[0]), float(mo[1])), pos, top,
                _pair(comp, "height_range_mm"), _num(comp, "clamp_reach_mm"), _pair(comp, "clamp_height_range_mm"),
                _num(comp, "clamping_force_n"))


def _rot(x: float, y: float, deg: int) -> tuple[float, float]:
    return connect._rot(x, y, deg)


@dataclass(frozen=True)
class Placed:
    elem: Elem
    origin: tuple[float, float, float]                 # 元件原点（底面中心）
    rot: int

    @cached_property
    def _box(self) -> Box:
        cx, cy = (_rot(sx * self.elem.L / 2, sy * self.elem.W / 2, self.rot) for sx, sy in ((-1, -1), (1, 1)))
        xs, ys = sorted((cx[0], cy[0])), sorted((cx[1], cy[1]))
        o = self.origin
        return Box((o[0] + xs[0], o[1] + ys[0], o[2]), (o[0] + xs[1], o[1] + ys[1], o[2] + self.elem.H))

    def box(self) -> Box:
        return self._box


@dataclass
class Column:
    """一根元件柱：底板第 (i, j) 孔、转角，自下而上的元件；够到的点"""

    target: str
    cell: tuple[int, int]
    rot: int
    parts: list[Placed]
    holes: frozenset[tuple[int, int]]
    press: tuple[float, float, float] | None = None    # 压紧点（压紧柱）
    contact: tuple[float, float, float] | None = None  # 实际接触点（定位柱）

    @property
    def count(self) -> int:
        return len(self.parts)


@dataclass
class Assembly:
    status: str                                         # "ok" | "stuck"
    plate: str | None = None
    pose: tuple[int, float, float, float] | None = None  # 零件转角、x、y、离底板高度
    columns: list[Column] = field(default_factory=list)
    bom: dict[str, int] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)
    stuck: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    contacts: list[tuple[str, tuple, tuple]] = field(default_factory=list)   # 定位点（底板坐标）：名、点、法向


# ---------------------------------------------------------------- 几何
def _overlap(a: Box, b: Box) -> bool:
    return all(a.lo[k] < b.hi[k] - OVERLAP and b.lo[k] < a.hi[k] - OVERLAP for k in range(3))


def _inside_poly(p, poly) -> bool:
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, [*poly[1:], poly[0]], strict=True):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _edge_dist(p, poly) -> float:
    best = math.inf
    for a, b in zip(poly, [*poly[1:], poly[0]], strict=True):
        ab = (b[0] - a[0], b[1] - a[1])
        ap = (p[0] - a[0], p[1] - a[1])
        L2 = ab[0] ** 2 + ab[1] ** 2
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, (ap[0] * ab[0] + ap[1] * ab[1]) / L2))
        best = min(best, math.hypot(ap[0] - t * ab[0], ap[1] - t * ab[1]))
    return best


def _pose_point(p, rot: int, t) -> tuple[float, float, float]:
    x, y = _rot(p[0], p[1], rot)
    return (x + t[0], y + t[1], p[2] + t[2])


def _pose_dir(n, rot: int) -> tuple[float, float, float]:
    x, y = _rot(n[0], n[1], rot)
    return (round(x, 9) + 0.0, round(y, 9) + 0.0, float(n[2]))


# ---------------------------------------------------------------- 底板与元件柱
@dataclass(frozen=True)
class Plate:
    comp_id: str
    L: float
    W: float
    H: float
    port: Mapping
    x0: float
    y0: float
    px: float
    py: float
    nx: int
    ny: int

    def hole(self, i: int, j: int) -> tuple[float, float]:
        return (self.x0 + i * self.px, self.y0 + j * self.py)

    def cell_of(self, x: float, y: float):
        i, j = (x - self.x0) / self.px, (y - self.y0) / self.py
        ri, rj = round(i), round(j)
        if abs(i - ri) > 1e-6 or abs(j - rj) > 1e-6 or not (0 <= ri < self.nx and 0 <= rj < self.ny):
            return None
        return (ri, rj)


def plate_info(comp: Mapping) -> Plate:
    g = _port(comp, "grid_top")
    o, s = g["frame"]["origin_mm"], g["spec"]
    return Plate(comp["id"], float(_num(comp, "length_mm")), float(_num(comp, "width_mm")),
                 float(_num(comp, "height_mm")), g, float(o[0]), float(o[1]), float(nominal(s["pitch_x_mm"])),
                 float(nominal(s["pitch_y_mm"])), int(nominal(s["count_x"])), int(nominal(s["count_y"])))


def _place_on(lower: Placed, e: Elem):
    """元件装在 lower 顶面孔网第一孔上、同转角；装不下（mount 位置超出顶面孔网）时 None"""
    if lower.elem.top is None:
        return None
    gx, gy, _, _ = lower.elem.top
    hx, hy = _rot(gx, gy, lower.rot)
    hx, hy = lower.origin[0] + hx, lower.origin[1] + hy
    mx, my = _rot(e.mount[0], e.mount[1], lower.rot)
    return Placed(e, (hx - mx, hy - my, lower.origin[2] + lower.elem.H), lower.rot)


def _fits_top(lower: Elem, upper: Elem, pitch: tuple[float, float]) -> bool:
    if lower.top is None:
        return False
    _, _, nx, ny = lower.top
    return all(round(px_ / pitch[0]) < nx and round(py_ / pitch[1]) < ny for px_, py_ in upper.mount_pos)


# ---------------------------------------------------------------- 搜索
@dataclass
class Problem:
    part: Part
    points: list[LocPoint]
    zones: list[ClampZone]
    stock: dict[str, int]                               # 元件 id → 件数
    comps: dict[str, Mapping]                           # 元件 id → 组件


@dataclass(frozen=True)
class Shape:
    """一种柱子（垫底叠法 + 工作元件 + 转角），相对“底板孔在原点”的形状"""

    rot: int
    parts: tuple[Placed, ...]
    holes: tuple[tuple[int, int], ...]                 # 占用的底板孔（相对柱子所在孔的格数）
    height: float                                       # 垫底叠法的高度（工作元件装在这个高度上）

    @property
    def top(self) -> Placed:
        return self.parts[-1]

    def at(self, plate: Plate, cell):
        hx, hy = plate.hole(*cell)
        holes = []
        for di, dj in self.holes:
            c = (cell[0] + di, cell[1] + dj)
            if not (0 <= c[0] < plate.nx and 0 <= c[1] < plate.ny):
                return None
            holes.append(c)
        parts = [Placed(p.elem, (p.origin[0] + hx, p.origin[1] + hy, p.origin[2]), p.rot) for p in self.parts]
        return parts, frozenset(holes)


def _bases(rigid: list[Elem], stock: Mapping[str, int], pitch) -> list[tuple[Elem, ...]]:
    """可作垫底的刚性叠法（自下而上，最多 MAX_BASE 件，含空）：库存够、上一件能装在下一件顶面；
    高度、最上一件、装配偏距都相同的只留件数最少的一种"""
    seen: dict = {}
    for k in range(MAX_BASE + 1):
        for seq in itertools.product(rigid, repeat=k):
            if any(Counter(e.comp_id for e in seq)[c] > stock[c] for c in {e.comp_id for e in seq}):
                continue
            if not all(_fits_top(a, b, pitch) for a, b in itertools.pairwise(seq)):
                continue
            key = (round(sum(e.H for e in seq), 6), seq[-1].comp_id if seq else None, _offset(seq))
            seen.setdefault(key, seq)
    return list(seen.values())


def _offset(seq) -> tuple[float, float]:
    """（不转时）最上一件顶面孔网第一孔相对柱子所在孔的偏距"""
    x = y = 0.0
    for e in seq:
        x, y = x - e.mount[0] + e.top[0], y - e.mount[1] + e.top[1]
    return (round(x, 6), round(y, 6))


def _shape(plate: Plate, base: Sequence[Elem], top: Elem | None, rot: int) -> Shape | None:
    seq = [*base, *([top] if top is not None else [])]
    if not seq:
        return None
    first = seq[0]
    holes = []
    for px_, py_ in first.mount_pos:
        dx, dy = _rot(px_, py_, rot)
        i, j = dx / plate.px, dy / plate.py
        if abs(i - round(i)) > 1e-6 or abs(j - round(j)) > 1e-6:
            return None
        holes.append((round(i), round(j)))
    mx, my = _rot(first.mount[0], first.mount[1], rot)
    placed = [Placed(first, (-mx, -my, 0.0), rot)]
    for e in seq[1:]:
        if not _fits_top(placed[-1].elem, e, (plate.px, plate.py)):
            return None
        placed.append(_place_on(placed[-1], e))
    return Shape(rot, tuple(placed), tuple(holes), sum(e.H for e in base))


def _clip(v: float, lo: float, hi: float) -> float:
    """v 收到 [lo + TOL, hi − TOL] 里（工作面内、不在边上）"""
    return min(max(v, lo + TOL), hi - TOL)


def _range(lo: float, hi: float, x0: float, p: float, n: int) -> range:
    """满足 lo ≤ x0 + i·p ≤ hi 的 i"""
    a = max(0, math.ceil((lo - x0) / p - 1e-9))
    b = min(n - 1, math.floor((hi - x0) / p + 1e-9))
    return range(a, b + 1)


class _Search:
    def __init__(self, plate: Plate, prob: Problem):
        self.plate, self.prob = plate, prob
        ok = {}
        for cid, comp in prob.comps.items():
            if prob.stock.get(cid, 0) <= 0:
                continue
            m = _port(comp, "mount")
            if m is None or connect.check(plate.port, m).status != "pass":
                continue
            ok[cid] = elem_info(comp)
        self.elems = ok
        self.pitch = (plate.px, plate.py)
        rigid = [e for e in ok.values() if e.kind in RIGID]
        self.bases = _bases(rigid, prob.stock, self.pitch)
        self.missing: list[str] = []
        for e in ok.values():
            if e.kind in CLAMPS and (e.reach is None or e.clamp_h is None):
                lack = [t for t, v in (("压紧距离", e.reach), ("压紧高度范围", e.clamp_h)) if v is None]
                self.missing.append(f"{KIND_TEXT[e.kind]} {e.comp_id} 缺{'、'.join(lack)}，没用")
        self.shapes: dict[str, list[Shape]] = {"rigid": [], "adjust": [], "side": [], "clamp": []}
        for base in self.bases:
            for rot in ROTS:
                if base:
                    sh = _shape(plate, base, None, rot)
                    if sh:
                        self.shapes["rigid"].append(replace(sh, height=sum(e.H for e in base[:-1])))
                for e in ok.values():
                    group = {"adjustable_support": "adjust", "stop": "side", "locating_plate": "side",
                             "clamp_strap": "clamp", "toggle_clamp": "clamp"}.get(e.kind)
                    if group is None or (group == "clamp" and (e.reach is None or e.clamp_h is None)):
                        continue
                    sh = _shape(plate, base, e, rot)
                    if sh:
                        self.shapes[group].append(sh)

    def base_heights(self) -> list[float]:
        return sorted({round(sum(e.H for e in b), 6) for b in self.bases})

    def _cols(self, name, sh: Shape, cells, press=None, contact=None):
        """contact(工作元件包络) → 实际接触点"""
        out = []
        for cell in cells:
            got = sh.at(self.plate, cell)
            if got is not None:
                parts, holes = got
                q = None
                if press is not None:
                    hx, hy = self.plate.hole(*cell)
                    q = (press[0] + hx, press[1] + hy, press[2])
                out.append(Column(name, cell, sh.rot, parts, holes, q, contact(parts[-1].box()) if contact else None))
        return out

    def columns_for_support(self, name, P, slide=0.0):
        pl, out = self.plate, []
        for sh in self.shapes["rigid"] + self.shapes["adjust"]:
            top = sh.top
            if top.elem.kind == "adjustable_support":
                need = P[2] - sh.height
                if not (top.elem.adjust[0] - TOL <= need <= top.elem.adjust[1] + TOL):
                    continue
                sh = replace(sh, parts=(*sh.parts[:-1], Placed(replace(top.elem, H=need), top.origin, top.rot)))
            elif abs(top.origin[2] + top.elem.H - P[2]) > TOL:
                continue
            b = sh.top.box()
            cells = itertools.product(
                _range(P[0] - slide - b.hi[0] + TOL, P[0] + slide - b.lo[0] - TOL, pl.x0, pl.px, pl.nx),
                _range(P[1] - slide - b.hi[1] + TOL, P[1] + slide - b.lo[1] - TOL, pl.y0, pl.py, pl.ny))
            out += self._cols(name, sh, cells, contact=lambda bx: (_clip(P[0], bx.lo[0], bx.hi[0]),
                                                                  _clip(P[1], bx.lo[1], bx.hi[1]), P[2]))
        return sorted(out, key=lambda c: c.count)

    def side_consts(self, n, z, slide=0.0):
        """挡块柱的侧面相对所在孔的偏距（沿 n 的那一轴）：[(偏距, 形状)]；z 是接触点高度"""
        axis = 0 if abs(n[0]) > 0.5 else 1
        out = []
        for sh in self.shapes["side"]:
            b = sh.top.box()
            if b.lo[2] + TOL <= z + slide and z - slide <= b.hi[2] - TOL:
                out.append((b.hi[axis] if n[axis] > 0 else b.lo[axis], sh))
        return out

    def columns_for_side(self, name, P, n, slide=0.0):
        pl, out = self.plate, []
        axis = 0 if abs(n[0]) > 0.5 else 1
        other = 1 - axis
        x0, p, cnt = (pl.x0, pl.px, pl.nx) if axis == 0 else (pl.y0, pl.py, pl.ny)
        o0, op, on = (pl.x0, pl.px, pl.nx) if other == 0 else (pl.y0, pl.py, pl.ny)
        for c, sh in self.side_consts(n, P[2], slide):
            i = (P[axis] - c - x0) / p
            if abs(i - round(i)) > TOL / p or not 0 <= round(i) < cnt:
                continue
            b = sh.top.box()
            js = _range(P[other] - slide - b.hi[other] + TOL, P[other] + slide - b.lo[other] - TOL, o0, op, on)
            cells = [(round(i), j) if axis == 0 else (j, round(i)) for j in js]

            def contact(bx, axis=axis, other=other):
                q = [0.0, 0.0, _clip(P[2], bx.lo[2], bx.hi[2])]
                q[axis] = P[axis]
                q[other] = _clip(P[other], bx.lo[other], bx.hi[other])
                return tuple(q)
            out += self._cols(name, sh, cells, contact=contact)
        return sorted(out, key=lambda c: c.count)

    def side_coords(self, n, z, slide=0.0) -> list[float]:
        pl = self.plate
        axis = 0 if abs(n[0]) > 0.5 else 1
        x0, p, cnt = (pl.x0, pl.px, pl.nx) if axis == 0 else (pl.y0, pl.py, pl.ny)
        return sorted({round(x0 + i * p + c, 6) for c, _ in self.side_consts(n, z, slide) for i in range(cnt)})

    def columns_for_clamp(self, zone: ClampZone, poly_w, z_w):
        out = []
        for sh in self.shapes["clamp"]:
            e = sh.top.elem
            if not (e.clamp_h[0] - TOL <= z_w - sh.height <= e.clamp_h[1] + TOL):
                continue
            mx, my = _rot(e.mount[0], e.mount[1], sh.rot)
            dx, dy = _rot(e.reach, 0.0, sh.rot)
            qx, qy = sh.top.origin[0] + mx + dx, sh.top.origin[1] + my + dy
            pl = self.plate
            xs, ys = [q[0] for q in poly_w], [q[1] for q in poly_w]
            box_cells = itertools.product(_range(min(xs) - qx, max(xs) - qx, pl.x0, pl.px, pl.nx),
                                          _range(min(ys) - qy, max(ys) - qy, pl.y0, pl.py, pl.ny))
            cells = [c for c in box_cells
                     if _inside_poly((qx + self.plate.hole(*c)[0], qy + self.plate.hole(*c)[1]), poly_w)
                     and _edge_dist((qx + self.plate.hole(*c)[0], qy + self.plate.hole(*c)[1]), poly_w)
                     >= zone.margin_mm - 1e-9]
            out += self._cols(zone.name, sh, cells, (qx, qy, z_w))
        return sorted(out, key=lambda c: c.count)


def _conflict(col: Column, chosen: Sequence[Column], part_boxes: Sequence[Box], stock, used: Counter) -> bool:
    for c in chosen:
        if col.holes & c.holes:
            return True
        for a in col.parts:
            if any(_overlap(a.box(), b.box()) for b in c.parts):
                return True
    clamp_top = col.press is not None
    for k, a in enumerate(col.parts):
        if clamp_top and k == len(col.parts) - 1:
            continue                                     # 压紧件压在零件上，与零件的重叠不算
        if any(_overlap(a.box(), pb) for pb in part_boxes):
            return True
    add = Counter(p.elem.comp_id for p in col.parts)
    return any(used[c] + n > stock.get(c, 0) for c, n in add.items())


def _search_pose(s: _Search, prob: Problem, rot: int, t, notes: list[str]):
    """一个位姿下的分支限界：先求元件最少，再在同样件数下让压紧点间距最大。返回 (柱子列表, 卡住的原因)"""
    part_boxes = []
    for b in prob.part.boxes:
        c1, c2 = _pose_point(b.lo, rot, t), _pose_point(b.hi, rot, t)
        part_boxes.append(Box(tuple(min(a, b_) for a, b_ in zip(c1, c2, strict=True)),
                              tuple(max(a, b_) for a, b_ in zip(c1, c2, strict=True))))
    slots: list[tuple[str, list[Column], int]] = []          # (名, 候选, 要选几个)
    stuck: dict[str, str] = {}
    free = Counter()
    order = sorted(prob.points, key=lambda p: _pose_dir(p.normal, rot) == (0.0, 0.0, 1.0))   # 挡块点先算，够不到就早停
    for p in order:
        P, n = _pose_point(p.point, rot, t), _pose_dir(p.normal, rot)
        if n == (0.0, 0.0, 1.0):
            cands = s.columns_for_support(p.name, P, p.slide_mm)
            why = f"叠不到 {P[2]:.4g} mm，或够得到的顶面盖不住该点（能叠的刚性高度：{_heights(s)}）"
        elif n[2] == 0 and (abs(n[0]) == 1 or abs(n[1]) == 1):
            cands = s.columns_for_side(p.name, P, n, p.slide_mm)
            why = "没有挡块、定位板的侧面能落在这个点上"
        else:
            raise ValueError(f"定位点 {p.name} 的法向只能是 +z 或 ±x、±y（第 4 步的范围）")
        ok = [c for c in cands if not _conflict(c, [], part_boxes, prob.stock, free)]
        if not ok:
            stuck[p.name] = why if not cands else "能够到的元件柱都和零件干涉"
            return None, stuck
        slots.append((p.name, ok, 1))
    for z in prob.zones:
        poly = [_pose_point((x, y, 0.0), rot, t)[:2] for x, y in z.polygon]
        cands = [c for c in s.columns_for_clamp(z, poly, z.z + t[2]) if not _conflict(c, [], part_boxes, prob.stock, free)]
        if len(cands) < z.count:
            stuck[z.name] = (f"压紧点落不到区域里（够到的 {len(cands)} 个，要 {z.count} 个）"
                             + ("；" + "；".join(s.missing) if s.missing else ""))
        slots.append((z.name, cands, z.count))
    if stuck:
        return None, stuck
    zones = {z.name for z in prob.zones}
    slots.sort(key=lambda sl: (sl[0] in zones, len(sl[1])))            # 压紧槽放最后
    # 下界：剩下各槽最少要几件
    lb = [0] * (len(slots) + 1)
    for k in range(len(slots) - 1, -1, -1):
        cands, many = slots[k][1], slots[k][2]
        lb[k] = lb[k + 1] + many * min(c.count for c in cands)
    best: dict = {"n": math.inf, "cols": None, "spread": -1.0}
    nodes = [0]

    def dfs(k, chosen, used, count, start=0, need=None, spread_mode=False):
        nodes[0] += 1
        if nodes[0] > NODE_LIMIT:
            return
        _name, cands, many = slots[k] if k < len(slots) else ("", [], 0)
        need = many if need is None else need
        rest = lb[k + 1] + (need - 1) * min((c.count for c in cands), default=0) if k < len(slots) else 0
        if k == len(slots):
            sp = _spread(chosen)
            if count < best["n"] or (count == best["n"] and sp > best["spread"]):
                best.update(n=count, cols=list(chosen), spread=sp)
            return
        for idx in range(start, len(cands)):
            c = cands[idx]
            total = count + c.count + rest
            if (total >= best["n"] and not spread_mode) or total > best["n"]:
                continue
            if _conflict(c, chosen, part_boxes, prob.stock, used):
                continue
            used2 = used + Counter(p.elem.comp_id for p in c.parts)
            if need > 1:
                dfs(k, [*chosen, c], used2, count + c.count, idx + 1, need - 1, spread_mode)
            else:
                dfs(k + 1, [*chosen, c], used2, count + c.count, 0, None, spread_mode)

    dfs(0, [], Counter(), 0)
    if nodes[0] > NODE_LIMIT:
        notes.append(f"搜索结点超过 {NODE_LIMIT}，在上限处停止：结果拼得出，但不一定是件数最少的")
    if best["cols"] is not None and any(z.count > 1 for z in prob.zones):
        # 同样件数下，保留非压紧柱，重选压紧柱让压紧点间距最大（结点用完就停在当前最好的）
        fixed = [c for c in best["cols"] if c.press is None]
        k0 = next(i for i, sl in enumerate(slots) if sl[0] in zones)
        used = Counter(p.elem.comp_id for c in fixed for p in c.parts)
        nodes[0] = 0
        dfs(k0, fixed, used, sum(c.count for c in fixed), spread_mode=True)
    if best["cols"] is None:
        return None, {"组合": "每个点单独都有元件柱，但互相干涉、孔位冲突或库存不够，组合不出来"}
    return best["cols"], {}


def _heights(s: _Search) -> str:
    hs = [h for h in s.base_heights() if h > 0][:12]
    return "、".join(f"{h:g}" for h in hs) or "没有"


def search(plates: Sequence[Mapping], prob: Problem) -> Assembly:
    """底板从小到大试；同一块底板上，零件离底板的高度从低到高试；每个转角取离底板中心最近的可行平移；
    第一个拼得出的高度里，各转角之间取元件最少（再取压紧点间距最大）的"""
    for z in prob.zones:
        if z.count < 1 or len(z.polygon) < 3 or not math.isfinite(z.margin_mm) or z.margin_mm < 0:
            raise ValueError(f"压紧要求 {z.name}：至少一个压紧点、区域至少三个点、余量要为不小于 0 的有限数")
    stuck_best: dict[str, str] = {}
    notes: list[str] = []
    for pc in sorted(plates, key=lambda c: _num(c, "length_mm") * _num(c, "width_mm")):
        plate = plate_info(pc)
        s = _Search(plate, prob)
        for z0 in _heights_to_try(s):
            quick = _height_check(s, prob, z0)                 # 与平移、转角无关的高度条件，先查
            if quick:
                if not stuck_best or len(quick) < len(stuck_best):
                    stuck_best = quick
                continue
            best = None
            for rot in ROTS:
                for tx, ty in _translations(s, prob, rot, z0):
                    cols, stuck = _search_pose(s, prob, rot, (tx, ty, z0), notes)
                    if cols is None:
                        if not stuck_best or len(stuck) < len(stuck_best):
                            stuck_best = stuck
                        continue
                    key = (sum(c.count for c in cols), -_spread(cols))
                    if best is None or key < best[0]:
                        best = (key, rot, (tx, ty, z0), cols)
                    break                                       # 这个转角取离中心最近的可行平移
            if best is not None:
                return _finish(plate, prob, best[1], best[2], best[3], notes + s.missing)
    return Assembly("stuck", stuck=stuck_best or {"底板": "没有可用的底板"}, notes=notes)


def _height_check(s: _Search, prob: Problem, z0: float) -> dict[str, str]:
    """零件离底板 z0 时，每个支承点的高度叠不叠得出、每个压紧区域的高度压不压得到（与平移、转角无关）"""
    stuck: dict[str, str] = {}
    for p in prob.points:
        if tuple(p.normal) != (0, 0, 1):
            continue
        need = p.point[2] + z0
        ok = any(abs(sh.top.origin[2] + sh.top.elem.H - need) <= TOL for sh in s.shapes["rigid"]) or any(
            sh.top.elem.adjust[0] - TOL <= need - sh.height <= sh.top.elem.adjust[1] + TOL for sh in s.shapes["adjust"])
        if not ok:
            stuck[p.name] = f"叠不到 {need:.4g} mm（能叠的刚性高度：{_heights(s)}" + (
                "；库里没有可调支承）" if not s.shapes["adjust"] else "；可调支承也调不到）")
    for z in prob.zones:
        zw = z.z + z0
        if not any(sh.top.elem.clamp_h[0] - TOL <= zw - sh.height <= sh.top.elem.clamp_h[1] + TOL
                   for sh in s.shapes["clamp"]):
            stuck[z.name] = f"压紧面高 {zw:.4g} mm，没有压紧件的压紧高度够得着" + (
                "；" + "；".join(s.missing) if s.missing else "")
    return stuck


def _spread(cols) -> float:
    ps = [c.press for c in cols if c.press]
    return min((math.dist(a, b) for a, b in itertools.combinations(ps, 2)), default=0.0)


def _heights_to_try(s: _Search) -> list[float]:
    """零件底面离底板顶面的高度：刚性叠法能叠出的高度，加上可调支承的最低高度"""
    rigid = [h for h in s.base_heights() if h > TOL]
    adj = [e.adjust[0] for e in s.elems.values() if e.kind == "adjustable_support" and e.adjust]
    return sorted({round(h + a, 6) for h in [0.0, *rigid] for a in [0.0, *adj] if h + a > TOL})


def _translations(s: _Search, prob: Problem, rot: int, z0: float):
    """x、y 平移由挡块决定：该方向的每个挡块点都要有侧面落在它的平面上；没有这个方向的挡块时零件居中。
    按离“零件居中”的距离从近到远给出"""
    pts = [(p, _pose_dir(p.normal, rot)) for p in prob.points]
    corners = [_rot(x, y, rot) for b in prob.part.boxes for x in (b.lo[0], b.hi[0]) for y in (b.lo[1], b.hi[1])]
    center = [(min(c[k] for c in corners) + max(c[k] for c in corners)) / 2 for k in (0, 1)]
    per_axis = []
    for axis in (0, 1):
        side = [(p, n) for p, n in pts if abs(n[axis]) == 1 and n[2] == 0]
        if not side:
            per_axis.append([-center[axis]])
            continue
        cand = None
        for p, n in side:
            P = _rot(p.point[0], p.point[1], rot)[axis]
            ts = {round(c - P, 6) for c in s.side_coords(n, p.point[2] + z0, p.slide_mm)}
            cand = ts if cand is None else cand & ts
        per_axis.append(sorted(cand, key=lambda v: abs(v + center[axis])))
    pairs = [(tx, ty) for tx in per_axis[0] for ty in per_axis[1]]
    pairs.sort(key=lambda t: math.hypot(t[0] + center[0], t[1] + center[1]))
    yield from pairs


def _finish(plate: Plate, prob: Problem, rot, t, cols: list[Column], notes) -> Assembly:
    a = Assembly("ok", plate.comp_id, (rot, t[0], t[1], t[2]), cols, notes=list(notes))
    a.bom = dict(Counter([plate.comp_id] + [p.elem.comp_id for c in cols for p in c.parts]))
    at = {c.target: c.contact for c in cols if c.contact is not None}
    a.contacts = [(p.name, at.get(p.name) or _pose_point(p.point, rot, t), _pose_dir(p.normal, rot)) for p in prob.points]
    order = {"support": 0, "side": 1, "clamp": 2}

    def kind(c: Column):
        return "clamp" if c.press else ("side" if c.parts[-1].elem.kind in SIDE else "support")
    a.steps.append(f"底板 {plate.comp_id} 放平。")
    for c in sorted(cols, key=lambda c: (order[kind(c)], c.target, c.cell)):
        stack = "，其上 ".join(f"{KIND_TEXT[p.elem.kind]} {p.elem.comp_id}" for p in c.parts)
        extra = ""
        if c.parts[-1].elem.kind == "adjustable_support":
            top = c.parts[-1]
            extra = f"，可调支承调到顶面离底板 {top.origin[2] + top.elem.H:.4g} mm"
        a.steps.append(f"{c.target}：在底板第 ({c.cell[0]}, {c.cell[1]}) 孔装 {stack}，逆时针转 {c.rot}°{extra}。")
    a.steps.append(f"零件转 {rot}° 放上，底面离底板顶面 {t[2]:.4g} mm，靠紧挡块后压紧。")
    return a


# ---------------------------------------------------------------- 校核
def checks(a: Assembly, friction=None, cases=(), required_safety: float | None = None) -> dict:
    """拼好的夹具交给 F1、F4、F5（以及给了摩擦系数和载荷时的 F3）。返回 {名: CheckResult}"""
    from engine.result import FAIL, PASS, UNKNOWN, CheckResult, Finding
    from engine.workholding.clamping import Clamp, Support, check_clamping
    from engine.workholding.contacts import Contact
    from engine.workholding.locating import check_locating

    out: dict = {}
    f5 = CheckResult("F5 拼得出来")
    if a.status != "ok":
        for k, why in a.stuck.items():
            f5.findings.append(Finding(FAIL, f"{k}：{why}"))
        out["F5"] = f5
        return out
    f5.findings.append(Finding(PASS, f"拼得出来：{sum(a.bom.values())} 件（含底板）"))
    out["F5"] = f5
    f4 = CheckResult("F4 可达与不碰")
    f4.findings.append(Finding(PASS, "元件之间、元件与零件按长方体包络查过，不干涉"))
    f4.findings.append(Finding(UNKNOWN, "刀具扫掠区没查：要接问渠CAM 的刀路（第 6 步）"))
    out["F4"] = f4
    contacts = [Contact.make(n, p, d) for n, p, d in a.contacts]
    out["F1"] = check_locating(contacts).result
    if friction is not None and cases:
        sup = [Support(k, friction) for k in contacts]
        cl = []
        for c in a.columns:
            if c.press is None:
                continue
            e = c.parts[-1].elem
            cl.append(Clamp(Contact.make(f"{c.target}@{c.cell}", c.press, (0.0, 0.0, -1.0)), e.force, friction,
                            "元件参数 clamping_force_n" if e.force is not None else None))
        out["F3"] = check_clamping(sup, cl, cases, required_safety).result
    return out

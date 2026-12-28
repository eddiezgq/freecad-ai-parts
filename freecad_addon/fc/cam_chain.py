"""按链铣轮廓（ADR-0300，对标清单 H3、A3）：点选零件上的水平边 → 自动接成链 → 判刀在哪一侧 → 偏置出刀心路径 → 分层刀路。
程序坐标 Z0 在零件顶面。要 FreeCAD（Part）。"""

from __future__ import annotations

import itertools
import math

SIDES = ("auto", "left", "right", "outside", "inside", "on")
DIRS = ("climb", "conventional")          # 走刀方向：顺铣 / 逆铣（ADR-0339）
MODES = ("auto", "window", "3d")          # 怎么接链：点一条自动接 / 只用选中的边（窗口框选，ADR-0346）/ 三维链（ADR-0347）
WIN_HOW = ("in", "in_cross", "cross", "out_cross", "out")   # 窗口判法（ADR-0353，Mastercam 的 内 / 内+相交 / 相交 / 外+相交 / 外）
WIN_HOW_ZH = {"in": "框内", "in_cross": "框内 + 相交", "cross": "相交", "out_cross": "框外 + 相交", "out": "框外"}
GUARD_SHRINK = 0.01   # 三维链防过切：刀具半径收 0.01 mm 再查（刀侧刃正好贴墙不算碰；与比对用的三角化弦高同量级，ADR-0352）
MITER_MAX = 4.0       # 三维链左右偏置：拐角处按半角放大，最多放大这么多倍（ADR-0347 第 2 条）
PROBE = 0.05          # 判料在哪一边：链两侧、链高度以上各 0.05 mm 处看在不在零件实体里
FLAT_TOL = 1e-6


class ChainError(ValueError):
    pass


def _key(v) -> tuple:
    return (round(v.x, 4), round(v.y, 4), round(v.z, 4))


def _flat(e) -> bool:
    return e.BoundBox.ZLength < FLAT_TOL


def _side_class(shape, e, z_probe: float = PROBE) -> tuple[bool, bool]:
    """(左边是实体, 右边是实体)：沿边自己的方向，在边中点两侧 PROBE、链高度以上 z_probe 处看"""
    import FreeCAD as App

    u0, u1 = e.ParameterRange
    um = 0.5 * (u0 + u1)
    p, t = e.valueAt(um), e.tangentAt(um)
    L = math.hypot(t.x, t.y) or 1.0
    n = App.Vector(-t.y / L, t.x / L, 0)
    up = App.Vector(0, 0, z_probe)
    return (shape.isInside(p + n * PROBE + up, 1e-7, True), shape.isInside(p - n * PROBE + up, 1e-7, True))


def _kind(c: tuple[bool, bool]) -> str:
    return "wall" if c[0] != c[1] else ("both" if c[0] else "free")


def window_edges(shape, names: list[str]) -> tuple[list[int], int]:
    """窗口框选（ADR-0346）：选中的子元素名 → (水平边的下标, 丢掉的个数)。面、顶点、竖直 / 斜的边丢掉，找不到的名字也算丢掉"""
    import Part

    keep, drop = [], 0
    for n in names:
        try:
            e = shape.getElement(n) if str(n).startswith("Edge") else None
        except Exception:  # noqa: BLE001 —— 找不到就是 None
            e = None
        if isinstance(e, Part.Edge) and _flat(e):
            i = int(n[4:]) - 1
            if i not in keep:
                keep.append(i)
        else:
            drop += 1
    return keep, drop


def edges3d(shape, names: list[str]) -> tuple[list[int], int]:
    """三维链（ADR-0347）：选中的子元素名 → (边的下标（任何方向）, 丢掉的个数)。面、顶点、找不到的名字丢掉"""
    import Part

    keep, drop = [], 0
    for n in names:
        try:
            e = shape.getElement(n) if n.startswith("Edge") else None
        except Exception:  # noqa: BLE001 —— 找不到就丢掉
            e = None
        if isinstance(e, Part.Edge) and int(n[4:]) - 1 not in keep:
            keep.append(int(n[4:]) - 1)
        else:
            drop += 1
    return keep, drop


def parse_start(s: str):
    """起点文字（ADR-0339 / 0346）：顶点名 → ("vertex", "VertexN")；"X12.5 Y30" → ("xy", (12.5, 30.0))；空 → None；别的报错"""
    import re

    s = (s or "").strip()
    if not s:
        return None
    if re.fullmatch(r"Vertex\d+", s):
        return ("vertex", s)
    m = re.fullmatch(r"[Xx]\s*([-+]?\d+(?:\.\d*)?|[-+]?\.\d+)\s*[, ]\s*[Yy]\s*([-+]?\d+(?:\.\d*)?|[-+]?\.\d+)", s)
    if not m:
        raise ChainError(f"起点 {s} 不是零件上的顶点，也不是坐标：写顶点名（如 Vertex7）或坐标（如 X12.5 Y30）")
    return ("xy", (float(m.group(1)), float(m.group(2))))


def parse_window(text: str) -> list[tuple]:
    """窗口文字（ADR-0353）→ 多边形顶点 [(x, y), …]（零件坐标 mm）。"X Y; X Y; X Y…" 至少 3 个点；正好 2 个点 = 矩形的两个对角。
    全角分号、逗号当分隔也认；空 → []；别的报错"""
    import re

    t = (text or "").replace(chr(0xFF1B), ";").replace(chr(0xFF0C), ",").strip()
    if not t:
        return []
    pts = []
    for g in [g for g in t.split(";") if g.strip()]:
        nums = re.findall(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", g)
        if len(nums) != 2 or re.sub(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)|[XxYy,\s]", "", g):
            raise ChainError(f"窗口 {text} 写错了：每个点写“X Y”，点之间用分号隔开（如 0 0; 40 0; 40 30）")
        pts.append((float(nums[0]), float(nums[1])))
    if len(pts) == 2:
        (x0, y0), (x1, y1) = pts
        if abs(x1 - x0) < 1e-6 or abs(y1 - y0) < 1e-6:
            raise ChainError("窗口：两个点是矩形的对角，X、Y 都要不一样")
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if len(pts) < 3:
        raise ChainError("窗口至少要 3 个点（或 2 个点当矩形对角）")
    a = 0.5 * sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(pts, pts[1:] + pts[:1], strict=True))
    if abs(a) < 1e-6:
        raise ChainError("窗口的点在一条线上，围不出面积")
    return pts


def _in_poly(p: tuple, poly: list[tuple]) -> bool:
    """点在多边形里（射线法；正好在边上算里面）"""
    x, y = p
    inside = False
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1], strict=True):
        cr = (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0)
        if abs(cr) < 1e-9 and min(x0, x1) - 1e-9 <= x <= max(x0, x1) + 1e-9 and min(y0, y1) - 1e-9 <= y <= max(y0, y1) + 1e-9:
            return True
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def _cross(a, b, c, d) -> bool:
    """线段 ab 与 cd 正经相交（端点碰到也算）"""
    def o(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)
    o1, o2, o3, o4 = o(a, b, c), o(a, b, d), o(c, d, a), o(c, d, b)
    if o1 != o2 and o3 != o4:
        return True
    def on(p, q, r):
        return min(p[0], q[0]) - 1e-12 <= r[0] <= max(p[0], q[0]) + 1e-12 and min(p[1], q[1]) - 1e-12 <= r[1] <= max(p[1], q[1]) + 1e-12
    return (o1 == 0 and on(a, b, c)) or (o2 == 0 and on(a, b, d)) or (o3 == 0 and on(c, d, a)) or (o4 == 0 and on(c, d, b))


def classify(pts: list[tuple], poly: list[tuple]) -> str:
    """一条边（折线点，XY）相对窗口：in = 全在里面 / out = 全在外面 / cross = 跨过窗口边界（ADR-0353）"""
    ins = [_in_poly(p[:2], poly) for p in pts]
    if any(ins) and not all(ins):
        return "cross"
    pe = list(zip(poly, poly[1:] + poly[:1], strict=True))
    for a, b in itertools.pairwise(pts):
        if any(_cross(a[:2], b[:2], c, d) for c, d in pe):
            return "cross"
    return "in" if ins and ins[0] else "out"


def pick(cls: str, how: str) -> bool:
    """判法下这条边要不要（Mastercam：内 / 内+相交 / 相交 / 外+相交 / 外）"""
    return cls in {"in": ("in",), "in_cross": ("in", "cross"), "cross": ("cross",),
                   "out_cross": ("out", "cross"), "out": ("out",)}[how]


def window_pick(shape, poly: list[tuple], how: str, sag: float = 0.01, zr=None) -> tuple[list[str], int]:
    """按窗口挑零件上的水平边（ADR-0353）→ (边名, 因为同一 XY 有更低的边而丢掉的个数)。
    同一条 XY 轮廓在几个高度上都有边（凸台的顶边和根部的边）只留最低的那条——铣到底。
    zr = 高度范围（ADR-0356）：先筛掉范围外的边，再挑最低的"""
    names, dup, _out = window_pick_ex(shape, poly, how, sag, zr)
    return names, dup


def window_pick_ex(shape, poly: list[tuple], how: str, sag: float = 0.01, zr=None) -> tuple[list[str], int, int]:
    """window_pick，另外给出高度范围外丢掉的边数（ADR-0356）"""
    if how not in WIN_HOW:
        raise ChainError(f"窗口判法 {how!r} 不认识：" + " / ".join(f"{k} = {v}" for k, v in WIN_HOW_ZH.items()))
    edges = shape.Edges
    sel, zout = [], 0
    for i, e in enumerate(edges):
        if not _flat(e):
            continue
        pts = [(v.x, v.y) for v in e.discretize(Deflection=sag)]
        if len(pts) >= 2 and pick(classify(pts, poly), how):
            if in_z(e, zr):
                sel.append(i)
            else:
                zout += 1

    def sig(e):
        m = e.valueAt(0.5 * sum(e.ParameterRange))
        ends = sorted((round(v.Point.x, 4), round(v.Point.y, 4)) for v in e.Vertexes)
        return (tuple(ends), round(m.x, 4), round(m.y, 4), round(e.Length, 4))

    low: dict = {}
    for i in sel:
        k = sig(edges[i])
        if k not in low or edges[i].BoundBox.ZMin < edges[low[k]].BoundBox.ZMin:
            low[k] = i
    keep = sorted(low.values())
    return [f"Edge{i + 1}" for i in keep], len(sel) - len(keep), zout


ZTOL = 1e-3                                       # 高度范围的容差 mm（ADR-0356）


def parse_zrange(text: str):
    """高度范围文字（ADR-0356）→ (低, 高)（零件坐标 mm）；空 → None。“低 高”，空格、逗号、全角逗号、~、Z 前缀可认，反着写也行；别的报错"""
    import re

    t = (text or "").replace(chr(0xFF0C), ",").replace(chr(0xFF5E), "~").strip()
    if not t:
        return None
    num = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
    nums = re.findall(num, t)
    if len(nums) != 2 or re.sub(num + r"|[Zz,~\s]", "", t):
        raise ChainError(f"高度范围 {text} 写错了：写两个高度“低 高”（零件坐标 mm，如 19 21）")
    a, b = float(nums[0]), float(nums[1])
    return (min(a, b), max(a, b))


def _zr_txt(zr) -> str:
    return f"{zr[0]:g}–{zr[1]:g}"


def in_z(e, zr) -> bool:
    """边整条落在高度范围里（ADR-0356 第 2 条）；zr 为 None 时都算"""
    if zr is None:
        return True
    b = e.BoundBox
    return b.ZMin >= zr[0] - ZTOL and b.ZMax <= zr[1] + ZTOL


def z_filter(shape, names: list[str], zr) -> tuple[list[str], int]:
    """选中的子元素名按高度范围筛（ADR-0356）→ (留下的名字, 范围外丢掉的边数)。不是边的名字原样留下（后面照旧丢掉、照旧计数）"""
    if zr is None:
        return list(names), 0
    keep, out = [], 0
    for n in names:
        try:
            e = shape.getElement(n) if str(n).startswith("Edge") else None
        except Exception:  # noqa: BLE001 —— 找不到就原样留下，后面照旧报
            e = None
        if e is not None and type(e).__name__ == "Edge" and not in_z(e, zr):
            out += 1
        else:
            keep.append(n)
    return keep, out


def window_pick3d(shape, poly: list[tuple], how: str, zr=None, sag: float = 0.01) -> tuple[list[str], int]:
    """三维链用窗口（ADR-0356 第 4 条）：零件上所有不竖直的边按 XY 投影判窗口、再按高度范围筛 → (边名, 范围外丢掉的个数)。
    不做“同一轮廓只留最低的”"""
    if how not in WIN_HOW:
        raise ChainError(f"窗口判法 {how!r} 不认识：" + " / ".join(f"{k} = {v}" for k, v in WIN_HOW_ZH.items()))
    out, keep = 0, []
    for i, e in enumerate(shape.Edges):
        pts = [(v.x, v.y) for v in e.discretize(Deflection=sag)]
        if len(pts) < 2 or sum(math.dist(a, b) for a, b in itertools.pairwise(pts)) < ZTOL:
            continue                              # 竖边投影成一个点：不要
        if not pick(classify(pts, poly), how):
            continue
        if in_z(e, zr):
            keep.append(f"Edge{i + 1}")
        else:
            out += 1
    return keep, out


def _groups(shape, chosen: set, first: int | None) -> list[list[int]]:
    """选好的边下标 → 按端点接好的链（sortEdges 分组，再按中点、长度找回下标）；含 first 的链排第一"""
    import Part

    edges = shape.Edges
    groups = Part.sortEdges([edges[i] for i in sorted(chosen)])
    out = []
    for g in groups:                              # sortEdges 给的是新边对象：按中点、长度找回下标
        def find(e):
            m = e.valueAt(0.5 * sum(e.ParameterRange))
            return next(i for i in chosen if abs(edges[i].Length - e.Length) < 1e-6
                        and edges[i].distToShape(Part.Vertex(m))[0] < 1e-6)
        out.append([find(e) for e in g])
    out.sort(key=lambda g: 0 if first in g else 1)
    return out


def _forks(edges, chosen) -> dict:
    deg: dict = {}
    for i in chosen:
        vs = edges[i].Vertexes
        if len(vs) == 2 and _key(vs[0].Point) != _key(vs[1].Point):
            for v in vs:
                deg[_key(v.Point)] = deg.get(_key(v.Point), 0) + 1
    for k, d in deg.items():
        if d > 2:
            raise ChainError(f"链有分叉：点 X{k[0]:g} Y{k[1]:g} 上接了 {d} 条选中的边")
    return deg


def grow(shape, names: list[str], mode: str = "auto") -> list[list[int]]:
    """点选的边名 → 自动接好的链（每条链是边的下标，首尾相连排好）。
    auto：只认水平边；从点选的边沿端点往外接同一高度、同一类（一侧有墙 / 两侧都空 / 两侧都实）的水平边，
    某端点上只有一条可接才接（遇分叉停，Mastercam 的做法）。
    window（ADR-0346）：只用选中的水平边（别的丢掉），不往外接，不同高度各成各的链"""
    import Part

    if mode not in MODES:
        raise ChainError(f"怎么接链 {mode!r} 不认识：auto = 点一条自动接 / window = 只用选中的边 / 3d = 三维链")
    if mode == "3d":                              # 三维链（ADR-0347）：选中的边不管方向，按三维端点接，不往外接
        keep, _ = edges3d(shape, names)
        if not keep:
            raise ChainError("按链铣轮廓（三维链）：选中里没有边——在视图里点选零件上要沿着走的边")
        _forks(shape.Edges, keep)
        return _groups(shape, set(keep), keep[0])
    if mode == "window":
        keep, _ = window_edges(shape, names)
        if not keep:
            raise ChainError("按链铣轮廓：框选里没有水平边——框住零件上要铣的那圈边（竖边、面会自动丢掉）")
        _forks(shape.Edges, keep)
        return _groups(shape, set(keep), keep[0])
    if not names:
        raise ChainError("按链铣轮廓：先在视图里点选零件上的边")
    sel = []
    for n in names:
        e = shape.getElement(n) if n.startswith("Edge") else None
        if not isinstance(e, Part.Edge):
            raise ChainError(f"按链铣轮廓只能选边：{n} 不是边")
        if not _flat(e):
            raise ChainError(f"按链铣轮廓只认水平的边（同一高度）：{n} 不水平")
        sel.append(int(n[4:]) - 1)
    edges = shape.Edges
    kind = {i: _kind(_side_class(shape, edges[i])) for i in sel}
    zs = {i: round(edges[i].BoundBox.ZMin, 6) for i in sel}
    cand = [i for i, e in enumerate(edges) if _flat(e) and round(e.BoundBox.ZMin, 6) in set(zs.values())]
    ends: dict = {}
    for i in cand:
        for v in edges[i].Vertexes:
            ends.setdefault(_key(v.Point), set()).add(i)
    chosen = set(sel)
    changed = True
    while changed:
        changed = False
        deg = _forks(edges, chosen)
        for k, d in deg.items():
            if d != 1:
                continue
            src = next(i for i in chosen if k in {_key(v.Point) for v in edges[i].Vertexes})
            nxt = [j for j in ends.get(k, ()) if j not in chosen and round(edges[j].BoundBox.ZMin, 6) == zs[src]]
            nxt = [j for j in nxt if _kind(_side_class(shape, edges[j])) == kind[src]]
            if len(nxt) == 1:
                j = nxt[0]
                chosen.add(j)
                kind[j], zs[j] = kind[src], zs[src]
                changed = True
                break
    return _groups(shape, chosen, sel[0])


def _wire(shape, chain: list[int]):
    import Part

    return Part.Wire(Part.sortEdges([shape.Edges[i] for i in chain])[0])


def _ref(shape, chain: list[int], first: int | None):
    """判左右用的边：链里有第一条点选的边就用它（沿它自己的方向），否则链的第一条边 → (中点, 左法向)"""
    import FreeCAD as App

    e = shape.Edges[first if first in chain else chain[0]]
    u0, u1 = e.ParameterRange
    um = 0.5 * (u0 + u1)
    p, t = e.valueAt(um), e.tangentAt(um)
    L = math.hypot(t.x, t.y) or 1.0
    return e, p, App.Vector(-t.y / L, t.x / L, 0)


def _pts(w, sag: float) -> list[tuple]:
    return [(p.x, p.y) for p in w.discretize(Deflection=sag)]


def _material_right(path: list[tuple], chain_w) -> bool:
    """料（链）在走刀方向右边？取路径中间一段，看链上最近点在它哪一边"""
    import FreeCAD as App
    import Part

    i = max(0, len(path) // 2 - 1)
    (x0, y0), (x1, y1) = path[i], path[i + 1]
    z = chain_w.BoundBox.ZMin
    m = App.Vector(0.5 * (x0 + x1), 0.5 * (y0 + y1), z)
    c = chain_w.distToShape(Part.Vertex(m))[1][0][0]
    return (x1 - x0) * (c.y - m.y) - (y1 - y0) * (c.x - m.x) < 0


def _straight(w) -> bool:
    """链的边全是直线、都在同一条直线上"""
    if any(type(e.Curve).__name__ not in ("Line", "LineSegment") for e in w.Edges):
        return False
    ps = [v.Point for v in w.Vertexes]
    a = ps[0]
    b = max(ps, key=lambda q: (q - a).Length)
    d = (b - a).normalize()
    return all((q - a).cross(d).Length < 1e-7 for q in ps)


def _offset(w, closed: bool, want, r_off: float, p0, n0, z_prog: float):
    """链在水平面内偏置 r_off，取刀所在那一边的一条（FreeCAD makeOffset2D：封闭链正 = 外、负 = 里）。
    链全在一条直线上时定不了平面，makeOffset2D 必然失败：直接沿水平法向平移（ADR-0309）"""
    import Part

    cands = []
    straight = _straight(w)
    for s in (1.0, -1.0):
        if straight:
            o = w.copy()
            o.translate(n0 * (s * r_off))
            cands.append((s, o))
            continue
        try:
            o = w.makeOffset2D(s * r_off, 0, False, not closed)
        except Exception:  # noqa: BLE001, S112 —— 偏置失败 = 这一边刀进不去
            continue
        if not o.isNull() and o.Edges:
            cands.append((s, o))
    if not cands:
        raise ChainError(f"刀太大：链（Z{z_prog:.3f}）偏置 {r_off:g} mm 出不来")
    if want in ("out", "in"):
        o = next((o for s, o in cands if (s > 0) == (want == "out")), None)
        if o is None:
            raise ChainError(f"刀太大：链（Z{z_prog:.3f}）里边容不下 {2 * r_off:g} mm 的刀")
        return o
    q = want[1] if isinstance(want, tuple) else (p0 + n0 * r_off if want == "left" else p0 - n0 * r_off)
    return min(cands, key=lambda so: so[1].distToShape(Part.Vertex(q))[0])[1]


def curves(shape, names: list[str], side: str, r_off: float, top: float, sag: float = 0.002,
           direction: str = "climb", start=None, mode: str = "auto") -> list[dict]:
    """→ paths.chain_contour 要的 [{"pts", "closed", "z"}]（程序坐标；z = 链高度，不含底面余量）。
    side：auto / left / right / outside / inside / on（ADR-0300 第 3 条）；r_off = 刀具半径 + 侧壁余量；
    direction：climb = 顺铣 / conventional = 逆铣；start：(x, y) 指定起点（只作用在离它最近的链上，ADR-0339）——
    那条链带 "start_set": True，开放链因起点改了顺逆铣的带 "flipped"（"逆铣" / "顺铣"）"""

    if side not in SIDES:
        raise ChainError(f"刀在链的哪一侧 {side!r} 不认识：auto / left / right / outside / inside / on")
    if direction not in DIRS:
        raise ChainError(f"走刀方向 {direction!r} 不认识：climb = 顺铣 / conventional = 逆铣")
    if mode == "window":                          # 参照边 = 第一条水平的选中边（ADR-0346）
        keep, _ = window_edges(shape, names)
        first = keep[0] if keep else None
    else:
        first = int(names[0][4:]) - 1 if names and names[0].startswith("Edge") else None
    out = []
    for chain in grow(shape, names, mode):
        w = _wire(shape, chain)
        e0, p0, n0 = _ref(shape, chain, first)
        z = w.BoundBox.ZMin
        closed = w.isClosed()
        if side == "on":
            path = _pts(w, sag)
        else:
            if side in ("outside", "inside") and not closed:
                raise ChainError("外边 / 里边只对封闭的链；开放的链选左边 / 右边")
            if side in ("left", "right"):
                want = side
            elif side == "outside":
                want = "out"
            elif side == "inside":
                want = "in"
            else:                                    # auto：料在哪边，刀走另一边
                lft, rgt = _side_class(shape, e0)
                if lft == rgt:
                    raise ChainError("按链铣轮廓：链上方两边都{}，判断不了刀走哪一边——在“链”页把“刀在哪一侧”改成左边 / 右边".format(
                        "是零件" if lft else "空着"))
                want = ("pt", p0 + n0 * r_off if rgt else p0 - n0 * r_off)    # 刀在空的那一边
            o = _offset(w, closed, want, r_off, p0, n0, z - top)
            path = _pts(o, sag)
            if not _material_right(path, w):        # 顺铣：料在走刀方向右边
                path = path[::-1]
        if direction == "conventional":            # 逆铣（ADR-0339）：整条反过来，空的一边到了走刀方向右边；刀心在链上 = 链顺序反过来
            path = path[::-1]
        out.append({"pts": path, "closed": closed, "z": z - top, "lead_side": -1 if direction == "conventional" else 1})
    if start is not None and out:                  # 指定起点（ADR-0339 第 2 条）：只改离它最近的那条链
        q = (float(start[0]), float(start[1]))
        k = min(range(len(out)), key=lambda i: _near(out[i]["pts"], q)[0])
        c = out[k]
        if c["closed"]:
            c["pts"] = _start_at(c["pts"], q)
        elif math.dist(q, c["pts"][-1]) < math.dist(q, c["pts"][0]):
            c["pts"] = c["pts"][::-1]
            c["lead_side"] = -c["lead_side"]
            if side != "on":
                c["flipped"] = "顺铣" if direction == "conventional" else "逆铣"
        c["start_set"] = True
    return out


def _near(pts: list[tuple], q: tuple) -> tuple[float, int, tuple]:
    """折线 pts 上离 q 最近的点 → (距离, 所在线段起点下标 i, 点)；首尾相连的那段不算（封闭路径首尾本来重合或另算）"""
    best = (math.inf, 0, tuple(pts[0]))
    for i in range(len(pts) - 1):
        (ax, ay), (bx, by) = pts[i], pts[i + 1]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 < 1e-24 else max(0.0, min(1.0, ((q[0] - ax) * dx + (q[1] - ay) * dy) / L2))
        p = (ax + t * dx, ay + t * dy)
        d = math.dist(p, q)
        if d < best[0] - 1e-12:
            best = (d, i, p)
    return best


def _start_at(pts: list[tuple], q: tuple) -> list[tuple]:
    """封闭路径的起点挪到路径上离 q 最近的点（投影到线段上插点，已有点就不重复插；方向不变；返回不重复首点）"""
    p = [tuple(x) for x in pts]
    if len(p) > 1 and math.dist(p[0], p[-1]) < 1e-9:
        p = p[:-1]
    if len(p) < 2:
        return p
    _d, i, m = _near(p + [p[0]], q)
    n = len(p)
    j = (i + 1) % n
    if math.dist(m, p[i]) < 1e-9:
        return p[i:] + p[:i]
    if math.dist(m, p[j]) < 1e-9:
        return p[j:] + p[:j]
    return [m] + p[i + 1:] + p[:i + 1]


def _start_mid_longest(pts: list[tuple]) -> list[tuple]:
    """封闭路径的起点挪到最长一段的中点（路径方向不变；首尾是否重复都行，返回的不重复首点）"""
    p = [tuple(q) for q in pts]
    if len(p) > 1 and math.dist(p[0], p[-1]) < 1e-9:
        p = p[:-1]
    if len(p) < 3:
        return p
    i = max(range(len(p)), key=lambda k: math.dist(p[k], p[(k + 1) % len(p)]))
    a, b = p[i], p[(i + 1) % len(p)]
    m = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
    return [m] + p[i + 1:] + p[:i + 1]


def _leads_clear(shape, pts: list[tuple], clear_r: float, z_lo: float, z_hi: float) -> bool:
    """切入切出圆弧上的刀心点不碰零件（ADR-0301 第 4 条）：在 z_lo..z_hi（模型坐标）之间最多 4 个高度取零件截面，
    刀心点在零件里面、或到截面轮廓的距离 < clear_r − 0.01 就算碰"""
    import FreeCAD as App
    import Part

    if not pts:
        return True
    n = 1 if z_hi - z_lo < 1e-6 else 4
    for h in [z_lo + (z_hi - z_lo) * i / max(n - 1, 1) for i in range(n)]:
        ws = shape.slice(App.Vector(0, 0, 1), h)
        for x, y in pts:
            v = App.Vector(x, y, h)
            if shape.isInside(v, 1e-7, True):
                return False
            if ws and min(w.distToShape(Part.Vertex(v))[0] for w in ws) < clear_r - 0.01:
                return False
    return True


def _offset3(pts: list[tuple], closed: bool, d: float) -> list[tuple]:
    """三维链的左右偏置（ADR-0347 第 2 条）：每点在水平面内沿前后两段水平法向的角平分方向移 d（> 0 = 走向左边），
    拐角按半角放大、最多 MITER_MAX 倍；水平投影长度为 0 的段（竖直段）跳过，用相邻段的方向"""
    n = len(pts)
    segs = []
    for i in range(n - 1):
        dx, dy = pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]
        L = math.hypot(dx, dy)
        segs.append((-dy / L, dx / L) if L > 1e-9 else None)
    if not any(segs):
        raise ChainError("按链铣轮廓（三维链）：链全是竖直的，判不了左边 / 右边——刀在哪一侧改成“链上”")

    def near(i, step):
        while 0 <= i < len(segs):
            if segs[i]:
                return segs[i]
            i += step
        return None

    out = []
    for i, (x, y, z) in enumerate(pts):
        a = near(i - 1, -1) if i > 0 else (near(len(segs) - 1, -1) if closed else None)
        b = near(i, 1) if i < len(segs) else (near(0, 1) if closed else None)
        a, b = a or b, b or a
        mx, my = a[0] + b[0], a[1] + b[1]
        L = math.hypot(mx, my)
        if L < 1e-9:                              # 折回 180°：取前一段的法向
            mx, my, k = a[0], a[1], 1.0
        else:
            mx, my = mx / L, my / L
            k = min(1.0 / max(mx * a[0] + my * a[1], 1e-9), MITER_MAX)
        out.append((x + d * k * mx, y + d * k * my, z))
    return out


def _start_at3(pts: list[tuple], q: tuple) -> list[tuple]:
    """三维封闭路径的起点挪到 XY 上离 q 最近的点（插点时 Z 按线段插值；返回不重复首点）"""
    p = list(pts)
    if len(p) > 1 and math.dist(p[0], p[-1]) < 1e-9:
        p = p[:-1]
    xy = [(a[0], a[1]) for a in p]
    _d, i, m = _near(xy + [xy[0]], q)
    j = (i + 1) % len(p)
    if math.dist(m, xy[i]) < 1e-9:
        return p[i:] + p[:i]
    if math.dist(m, xy[j]) < 1e-9:
        return p[j:] + p[:j]
    L = math.dist(xy[i], xy[j])
    t = math.dist(xy[i], m) / L if L > 1e-12 else 0.0
    mp = (m[0], m[1], p[i][2] + t * (p[j][2] - p[i][2]))
    return [mp] + p[i + 1:] + p[:i + 1]


def _resample3(pts: list[tuple], step: float) -> list[tuple]:
    """三维折线按 XY 长度不超过 step 加密（防过切逐点查，直线边离散后只有两个端点）"""
    out = [pts[0]]
    for a, b in itertools.pairwise(pts):
        n = max(1, math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / step))
        out += [tuple(a[k] + (b[k] - a[k]) * i / n for k in range(3)) for i in range(1, n + 1)]
    return out


def guard3(shape, pts: list[tuple], tool: dict, top: float, radial: float = 0.0, floor: float = 0.0):
    """三维链偏置刀路防过切（ADR-0352）：按 min(0.5, R/4) 加密，每点用精确刀位（零件三角化、刀轴竖直）算刀尖最低能放多高，
    低于它（+ 底面余量）的抬上来。pts 程序坐标（Z0 = 零件顶面 top）。返回 (新点, 抬了几处, 最多抬多少)"""
    import numpy as np

    from analysis.cam import finish3d as F3

    R = float(tool["diameter_mm"]) / 2
    rc = float(tool.get("corner_radius_mm") or 0.0) if tool.get("kind") == "bull_endmill" else 0.0
    Rg = max(R + radial - GUARD_SHRINK, 1e-3)
    cut = F3.Cutter(Rg, min(max(rc + radial - GUARD_SHRINK, 0.0), Rg) if rc else 0.0)
    pts = _resample3(pts, min(0.5, R / 4))
    v, fc = shape.tessellate(0.01)
    if not fc:
        return pts, 0, 0.0
    V = np.array([[p.x, p.y, p.z - top] for p in v])
    zd = F3.drop(F3.Mesh(V[np.array(fc)]), cut, [(p[0], p[1]) for p in pts])["z"] + floor
    out, k, lift = [], 0, 0.0
    for p, z in zip(pts, zd, strict=True):
        if np.isfinite(z) and p[2] < z - 1e-6:
            k += 1
            lift = max(lift, float(z) - p[2])
            out.append((p[0], p[1], float(z)))
        else:
            out.append(p)
    return out, k, lift


def moves3d(shape, spec: dict, stock_top: float, top: float, start) -> list[dict]:
    """三维链（ADR-0347）：刀尖沿选中的空间边走一层。Z = 边的高度 − 下压深度（chain_depth）+ 底面余量（程序坐标）"""
    from analysis.cam import paths as P

    t = spec["tool"]
    side = spec.get("chain_side") or "auto"
    if side in ("outside", "inside"):
        raise ChainError("按链铣轮廓（三维链）：三维链没有统一的平面、判不了外边 / 里边——刀在哪一侧选链上、左边或右边")
    on = side in ("auto", "on")
    r_off = 0.0 if on else float(t["diameter_mm"]) / 2 + float(spec.get("allow_side") or 0.0)
    depth = float(spec.get("chain_depth") or 0.0)
    if depth < 0:
        raise ChainError("按链铣轮廓（三维链）：下压深度不能是负的")
    dz = -top - depth + float(spec.get("allow_floor") or 0.0)
    names = list(spec.get("edges") or [])
    zr = parse_zrange(spec.get("chain_zrange") or "")
    wt = (spec.get("chain_window") or "").strip()
    win_note = ""
    if wt:                                        # 三维链用窗口（ADR-0356 第 4 条）：选中的边不用
        how = spec.get("chain_window_how") or "in"
        names, zout = window_pick3d(shape, parse_window(wt), how, zr)
        if not names:
            raise ChainError(f"按链铣轮廓（三维链）：窗口（{WIN_HOW_ZH.get(how, how)}）里没有边" + (f"（高度 {_zr_txt(zr)} mm 外的 {zout} 条没用）" if zout else "")
                             + "——把窗口画大些或换个判法" + ("、高度范围" if zr else ""))
        win_note = f"，窗口{WIN_HOW_ZH[how]} {len(names)} 条边"
    else:
        names, zout = z_filter(shape, names, zr)
    if zout:
        win_note += f"，高度 {_zr_txt(zr)} mm 外的 {zout} 条没用"
    keep, drop = edges3d(shape, names)
    first = keep[0] if keep else None
    cs = []
    try:
        chains = grow(shape, names, "3d")
    except ChainError as e:
        if wt and "分叉" in str(e):
            raise ChainError(f"{e}——窗口挑进了几层的边，写高度范围只挑一层") from e
        raise
    for chain in chains:
        w = _wire(shape, chain)
        closed = w.isClosed()
        pts = [(p.x, p.y, p.z + dz) for p in w.discretize(Deflection=0.002)]
        e = shape.Edges[first if first in chain else chain[0]]
        um = 0.5 * sum(e.ParameterRange)
        pm, tg = e.valueAt(um), e.tangentAt(um)     # 按第一条选中边自己的方向走（ADR-0347 第 3 条）
        i = min(range(len(pts) - 1), key=lambda k: (pts[k][0] - pm.x) ** 2 + (pts[k][1] - pm.y) ** 2 + (pts[k][2] - dz - pm.z) ** 2)
        if sum((pts[i + 1][k] - pts[i][k]) * c for k, c in enumerate((tg.x, tg.y, tg.z))) < 0:
            pts = pts[::-1]
        if not on:
            pts = _offset3(pts, closed, r_off if side == "left" else -r_off)
        if spec.get("chain_dir") == "conventional":
            pts = pts[::-1]
        cs.append({"pts": pts, "closed": closed})
    if start is not None and cs:
        q = (float(start[0]), float(start[1]))
        k = min(range(len(cs)), key=lambda i: _near([(a[0], a[1]) for a in cs[i]["pts"]], q)[0])
        c = cs[k]
        if c["closed"]:
            c["pts"] = _start_at3(c["pts"], q)
        elif math.dist(q, c["pts"][-1][:2]) < math.dist(q, c["pts"][0][:2]):
            c["pts"] = c["pts"][::-1]
    step = float(spec.get("chain_step3d") or 0.0)
    if step < 0:
        raise ChainError("按链铣轮廓（三维链）：每层下压不能是负的")
    n = max(1, math.ceil(depth / step - 1e-9)) if step > 0 and depth > step else 1
    lifted, lift = 0, 0.0
    floor = float(spec.get("allow_floor") or 0.0)
    for c in cs:                                    # 分层（ADR-0352）：第 k 层下压 depth·k/n；偏置的每层防过切
        layers = []
        for k in range(1, n + 1):
            up = depth - depth * k / n
            lp = [(x, y, z + up) for x, y, z in c["pts"]]
            if not on:
                lp, m, h = guard3(shape, lp, t, top, float(spec.get("allow_side") or 0.0), floor)
                lifted, lift = lifted + m, max(lift, h)
            layers.append(lp)
        c["layers"] = layers
    note = "按链铣轮廓（三维链）：{} 条链，刀在{}，下压 {:g} mm".format(len(cs), "链上" if on else {"left": "左边", "right": "右边"}[side], depth)
    if n > 1:
        note += f"，分 {n} 层"
    note += win_note
    if drop:
        note += f"（另有 {drop} 个不是边的没用）"
    if spec.get("chain_dir") == "conventional":
        note += "，反向走"
    if spec.get("chain_start"):
        note += f"，起点 {spec['chain_start']}"
    if not on:
        note += f"；防过切：{lifted} 处抬高，最多 {lift:.3f} mm" if lifted else "；查过切：不碰零件"
    return P.chain_trace3d(cs, float(stock_top), spec["feed_mm_min"], spec.get("plunge_mm_min", spec["feed_mm_min"]), note=note)


def moves(shape, spec: dict, stock_top: float, top: float) -> list[dict]:
    """spec：type = chain，edges（点选的边名）、tool、feed_mm_min、plunge_mm_min、step_down_mm、chain_side、allow_side、allow_floor、
    chain_lead（切入切出圆弧，缺省开）、chain_lead_r（半径，0 = 刀具半径；ADR-0301）、
    chain_ramp（斜线下刀，缺省关）、chain_ramp_deg（最大斜下角，度；ADR-0302）"""
    from analysis.cam import paths as P

    t = spec["tool"]
    side = spec.get("chain_side") or "auto"
    r_off = 0.0 if side == "on" else float(t["diameter_mm"]) / 2 + float(spec.get("allow_side") or 0.0)
    direction = spec.get("chain_dir") or "climb"
    sv = (spec.get("chain_start") or "").strip()
    start = None
    ps = parse_start(sv)
    if ps and ps[0] == "xy":                      # 链上任意点当起点（ADR-0346）：零件坐标 X Y
        start = ps[1]
    elif ps:                                      # 指定起点：零件上的顶点（ADR-0339）
        try:
            v = shape.getElement(sv)
        except Exception:  # noqa: BLE001 —— 找不到就是 None
            v = None
        if v is None or type(v).__name__ != "Vertex":
            raise ChainError(f"按链铣轮廓：起点 {sv} 不是零件上的顶点——在视图里点选零件顶点后点“取选中的点”")
        start = (v.Point.x, v.Point.y)
    mode = spec.get("chain_mode") or "auto"
    zr = parse_zrange(spec.get("chain_zrange") or "")
    if zr is not None and mode == "auto":
        raise ChainError("按链铣轮廓：高度范围只对窗口框选、三维链有用——“点一条自动接”下请清空高度范围")
    if mode == "3d":
        return moves3d(shape, spec, stock_top, top, start)
    names = list(spec.get("edges") or [])
    win_note = ""
    zout = 0
    wt = (spec.get("chain_window") or "").strip()
    if mode == "window" and wt:                   # 画 / 写一个窗口，按判法挑边（ADR-0353），选中的边不用
        how = spec.get("chain_window_how") or "in"
        names, ndup, zout = window_pick_ex(shape, parse_window(wt), how, zr=zr)
        if not names:
            raise ChainError(f"按链铣轮廓：窗口（{WIN_HOW_ZH.get(how, how)}）里没有水平边" + (f"（高度 {_zr_txt(zr)} mm 外的 {zout} 条没用）" if zout else "")
                             + "——把窗口画大些或换个判法" + ("、高度范围" if zr else ""))
        win_note = f"，窗口{WIN_HOW_ZH[how]} {len(names)} 条水平边" + (f"（同一轮廓更高的 {ndup} 条没用，铣到最低那条）" if ndup else "")
    elif mode == "window":                        # 框选的边按高度范围筛（ADR-0356）
        names, zout = z_filter(shape, names, zr)
    cs = curves(shape, names, side, r_off, top, direction=direction, start=start, mode=mode)
    fl = float(spec.get("allow_floor") or 0.0)
    notes = []
    r0 = float(spec.get("chain_lead_r") or 0.0) or float(t["diameter_mm"]) / 2
    rd = float(spec.get("chain_ramp_deg") or 2.0) if spec.get("chain_ramp") else 0.0
    for i, c in enumerate(cs, 1):
        c["z"] += fl
        st = c.pop("start_set", False)
        fp = c.pop("flipped", None)
        if fp:
            notes.append(f"第 {i} 条链按指定起点改为{fp}")
        if rd:
            c["ramp_deg"] = rd
        if side == "on" or not spec.get("chain_lead", True):
            continue
        if c["closed"] and not st:   # 封闭链：起点挪到最长一段的中点（直边上切入，不在拐角）；指定了起点就不挪（ADR-0339）
            c["pts"] = _start_mid_longest(c["pts"])
        z_lo, z_hi = c["z"] + top + PROBE, shape.BoundBox.ZMax - PROBE
        for r in (r0, r0 / 2, r0 / 4):            # 碰零件就减半，还碰就直插（ADR-0301 第 4 条）
            lin, lout = P.chain_leads(c["pts"] + ([c["pts"][0]] if c["closed"] else []), r, side=c["lead_side"])
            if _leads_clear(shape, lin + lout, r_off, z_lo, max(z_lo, z_hi)):
                c["lead_r"] = r
                break
        else:
            notes.append(f"第 {i} 条链切入切出圆弧会碰零件，改成直插")
    note = "按链铣轮廓：{} 条链，刀在{}".format(len(cs), {"auto": "空的一边", "left": "左边", "right": "右边", "outside": "外边",
                                                    "inside": "里边", "on": "链上"}[side])
    if win_note:
        note += win_note
    elif mode == "window":
        keep, drop = window_edges(shape, names)
        note += f"，框选 {len(keep)} 条水平边" + (f"（另有 {drop} 个不是水平边的没用）" if drop else "")
    if zout:
        note += f"，高度 {_zr_txt(zr)} mm 外的 {zout} 条没用"
    if direction == "conventional":
        note += "，逆铣"
    if sv:
        note += f"，起点 {sv}"
    if notes:
        note += "；" + "；".join(notes)
    return P.chain_contour(cs, float(stock_top), float(spec.get("step_down_mm") or 5.0), spec["feed_mm_min"],
                           spec.get("plunge_mm_min", spec["feed_mm_min"]), note=note)

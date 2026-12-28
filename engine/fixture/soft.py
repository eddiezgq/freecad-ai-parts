"""平口钳装软钳口的直接模板（ADR-0260 S27，规则表 scheme-soft）：小的、形状怪的零件，压板没有落脚处、平钳口贴不上时用。

两块软钳口照零件外形铣出凹槽和台阶。凹槽从钳口合拢的方向铣进去，零件总放得进、拿得出；
只在受力方向正对着、中间一路实心的地方算夹紧点；哪里有朝下的面、外侧没有更低的东西挡着，台阶就托哪里，高低可以不同。
坐标：x 沿钳口，y 是夹紧方向，z = 0 是钳身底面；固定钳口在 +y 边。确定性，纯函数。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace

from engine.fixture import assemble as A
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import flat4 as F4
from engine.fixture import grip as G
from engine.fixture import matrices as M
from engine.fixture import scheme as S
from engine.fixture import vise as VI

table = M.soft_table
LINES = 60                          # 一个方向最多取多少条线


def _p(name: str):
    return table()["params"][name]["value"]


class Skin:
    """零件表面哪里正对着某个坐标方向：平面，或者横着的外圆最外面那条线"""

    def __init__(self, v: EC.View, ax: int):
        self.v, self.ax, self.planes, self.lines = v, ax, [], []
        for i, f in enumerate(v.geom["faces"]):
            if f["surface"] == "plane":
                n = S._rot(v.m, f["normal"])
                if abs(abs(n[ax]) - 1) < 1e-6:
                    self.planes.append((round(n[ax]), v.fb[i][0][ax], S._face_poly(v.geom, i, v.m, v.off, ax), i))
            elif f["surface"] == "cylinder" and not f.get("inner"):
                d, a = S._rot(v.m, f["axis_dir"]), S._rot(v.m, f["axis_point"])
                k = max(range(3), key=lambda q: abs(d[q]))
                if abs(d[k]) > 1 - 1e-6 and k != ax:
                    o = 3 - ax - k
                    self.lines.append((a[ax] + v.off[ax], f["radius_mm"], o, a[o] + v.off[o], k, i))

    def at(self, p: Sequence[float], s: int) -> int | None:
        """表面点 p 的外法向是不是 s·轴：是就返回面号"""
        u = tuple(p[k] for k in range(3) if k != self.ax)
        for t, at, poly, i in self.planes:
            if t == s and abs(at - p[self.ax]) < 0.02 and S._inside(u, poly, 0.0):
                return i
        for c, r, o, w, k, i in self.lines:
            if abs(c + s * r - p[self.ax]) < 0.02 and abs(p[o] - w) < 0.02 and self.v.fb[i][0][k] - 0.01 <= p[k] <= self.v.fb[i][1][k] + 0.01:
                return i
        return None


def _ticks(a: float, b: float) -> list[float]:
    n = min(LINES, max(1, math.ceil((b - a) / _p("grid_mm"))))
    return [a + (b - a) * k / n for k in range(n + 1)]


def _runs(v: EC.View, firm, p: Sequence[float], ax: int) -> list[tuple[float, float]]:
    """过 p 沿坐标轴 ax 的直线落在零件里的各段（底板坐标）"""
    q = [0.0 if k == ax else p[k] for k in range(3)]
    return [(a, b) for a, b in firm.chords(firm._back(v, q), [v.m[ax][k] for k in range(3)]) if b - a > 0.05]


def bites(v: EC.View, firm, z0: float, z1: float, half: float) -> list[tuple[float, float, float, float, int, int]]:
    """能夹的地方 [(x, z, −y 面, +y 面, 面号, 面号)]：沿 y 一路实心，两头都正对钳口"""
    sk, out = Skin(v, 1), []
    lo, hi = max(min(b[0][0] for b in v.fb), -half) + 0.5, min(max(b[1][0] for b in v.fb), half) - 0.5
    if hi <= lo or z1 <= z0:
        return []
    xs, zs = _ticks(lo, hi), _ticks(z0, z1)
    cand = {(round(x, 3), round(z, 3)) for x in xs for z in zs}
    for *_, o, w, _k, _i in sk.lines:                       # 横着的圆杆只有正中一条线朝着钳口
        cand |= {(round(w, 6), round(z, 3)) for z in zs if lo <= w <= hi} if o == 0 else {(round(x, 3), round(w, 6)) for x in xs if z0 <= w <= z1}
    for x, z in sorted(cand):
        r = _runs(v, firm, (x, 0.0, z), 1)
        if len(r) == 1 and (a := sk.at((x, r[0][0], z), -1)) is not None and (b := sk.at((x, r[0][1], z), 1)) is not None:
            out.append((x, z, r[0][0], r[0][1], a, b))
    return out


def pick(good: Sequence[tuple]) -> list[tuple] | None:
    """四个角上的点：下面两个、上面两个；沿钳口方向拉不开的返回 None"""
    mid = (min(q[0] for q in good) + max(q[0] for q in good)) / 2
    k = (max(q[0] for q in good) - min(q[0] for q in good)) / max(max(q[1] for q in good) - min(q[1] for q in good), 1.0)
    out = [max(good, key=lambda q: (round(sx * (q[0] - mid) + sz * q[1] * k, 6), sx * q[0])) for sz, sx in ((-1, -1), (-1, 1), (1, -1), (1, 1))]
    return out if min(out[1][0], out[3][0]) - max(out[0][0], out[2][0]) >= _p("spread_min_mm") - 1e-9 else None


def _skin(v: EC.View, firm, p: Sequence[float], n: Sequence[float]) -> bool:
    """点 p 正好在零件表面上，顺着 n（朝里）1 mm 以内是实体"""
    d = [sum(v.m[r][k] * n[r] for r in range(3)) for k in range(3)]
    return any(abs(a) < 0.05 and b > 1.0 for a, b in firm.chords(firm._back(v, p), d))


def rests(v: EC.View, firm, top: float, half: float, mid: float) -> list[tuple[tuple, tuple]] | None:
    """台阶托的四点 [(点, 反力方向)]。横躺的圆杆最低那条线正好在合拢缝上，托在两边偏 rest_angle_deg 的槽底上。平的：朝下的面；同一 x 上往外没有更低的地方（钳口合拢时台阶要从外面推进去）；离合拢缝够远、伸得到"""
    sk, near, far = Skin(v, 2), _p("rest_gap_mm"), _p("depth_max_mm")
    lo, hi = max(min(b[0][0] for b in v.fb), -half) + 0.5, min(max(b[1][0] for b in v.fb), half) - 0.5
    y0, y1 = min(b[0][1] for b in v.fb), max(b[1][1] for b in v.fb)
    ys = {round(y, 3) for y in _ticks(y0 + 0.3, y1 - 0.3)} | {round(w, 6) for *_, o, w, _k, _i in sk.lines if o == 1}
    a = math.radians(_p("rest_angle_deg"))
    sn, cs, side, good = math.sin(a), math.cos(a), [q for q in Skin(v, 1).lines if q[4] == 0], []
    for x in _ticks(lo, hi):
        col = {y: r[0][0] for y in ys if (r := _runs(v, firm, (x, y, 0.0), 2))}
        for s, edge in ((-1, y0), (1, y1)):
            low = math.inf
            for y in sorted((q for q in col if (q - mid) * s > 0), key=lambda q: -s * q):      # 从外往里
                if col[y] <= low + 0.02 and col[y] < top - 1.0 and abs(y - mid) >= near and abs(y - edge) <= far and sk.at((x, y, col[y]), -1) is not None:
                    good.append(((x, y, col[y]), (0.0, 0.0, 1.0)))
                low = min(low, col[y])
            for yc, r, o, zc, k, i in side:                 # 横躺的圆杆
                y, z = yc + s * r * sn, zc - r * cs
                if v.fb[i][0][0] < x < v.fb[i][1][0] and near <= (y - mid) * s and abs(y - edge) <= far and z < top - 1.0 and all(col[q] >= z - 0.02 for q in col if (q - y) * s > 0.5) and _skin(v, firm, (x, y, z), (0.0, -s * sn, cs)):
                    good.append(((x, y, z), (0.0, -s * sn, cs)))
    if len(good) < 3:
        return None
    c = S._rot(v.m, v.geom["centroid_mm"])
    c = (c[0] + v.off[0], c[1] + v.off[1])
    out = list(dict.fromkeys(max(good, key=lambda q: (round(sx * (q[0][0] - c[0]) + sy * (q[0][1] - c[1]) * 2, 6), q)) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))))
    return out if len(out) >= 3 and S._inside(c, ([q[0][:2] for q in out], []), float(_p("cog_margin_mm"))) else None


def shoulder(v: EC.View, firm, front: float, zs: tuple[float, float], half: float) -> tuple[tuple, tuple] | None:
    """凹槽里能顶住的横端面 (点, 反力方向)：沿 x 从外面看过去第一个碰到的、正对 x 的平面，在固定软钳口里（front 是它的前沿）。
    挡肩这点的钢要留得住：同一处再往外不能还有零件，不然钳口推不进去"""
    sk, y1 = Skin(v, 0), max(b[1][1] for b in v.fb)
    kept = lambda x, y, z: all(b <= y + 0.05 for _, b in _runs(v, firm, (x, 0.0, z), 1))
    for z in _ticks(*zs):
        for y in _ticks(front + 1.0, y1 - 0.5) if y1 - 0.5 > front + 1.0 else ():
            r = _runs(v, firm, (0.0, y, z), 0)
            for x, s in ((r[0][0], -1), (r[-1][1], 1)) if r else ():
                if abs(x) < half - 5.0 and sk.at((x, y, z), s) is not None and kept(x + s * 0.5, y, z) and kept(x + s * 3.0, y, z):
                    return (x, y, z), (-float(s), 0.0, 0.0)
    return None


def _bored(v: EC.View, pts: Sequence[tuple], z0: float, top: float, half: float) -> list[dict]:
    """夹在圆柱面上的：每段圆柱分到几个点、抱住多长、多宽"""
    out = {}
    for q in pts:
        for side, i in enumerate(q[4:6]):
            f = v.geom["faces"][i]
            if f["surface"] == "cylinder":
                k = max(range(3), key=lambda a: abs(S._rot(v.m, f["axis_dir"])[a]))
                (lo, hi), lim, r = (v.fb[i][0], v.fb[i][1]), (-half, half) if k == 0 else (z0, top), f["radius_mm"]
                wide = 2 * r if k == 2 else min(2 * r, max(min(hi[2], top) - max(lo[2], z0), 1.0))
                e = out.setdefault((i, side), {"where": "软钳口", "points": 0, "r": r, "length": round(max(min(hi[k], lim[1]) - max(lo[k], lim[0]), 1.0), 3), "width": round(wide, 3), "inner": False})
                e["points"] += 1
    return list(out.values())


def _put(fid: str, v: EC.View, vise: Mapping, top: float, firm) -> S.Placement | str:
    """v 已经挪好：最低处在台阶高度上。top：软钳口顶"""
    q = {k: vise["params"][k]["value"] for k in ("jaw_width_mm", "jaw_opening_range_mm", "push_face_height_range_mm", "max_tightening_torque_nm")}
    half, bed, low = q["jaw_width_mm"] / 2, q["push_face_height_range_mm"][0], v.ends[0].z
    e = float(_p("edge_mm"))
    good = bites(v, firm, low + e, top - e, half)
    if len(good) < 2:
        return "钳口高度里找不到两边正对、中间一路实心的地方"
    pk = pick(good)
    if pk is None:
        return "能夹的地方沿钳口方向太窄，夹住了还会转"
    y0, y1 = min(b[0][1] for b in v.fb), max(b[1][1] for b in v.fb)
    ya, yb, far = max(p[2] for p in pk), min(p[3] for p in pk), _p("depth_max_mm")
    if yb - ya < 2 * _p("rest_gap_mm"):
        return "两边能夹的地方前后错开了，合拢缝摆不下"
    if max(ya - y0, y1 - yb) > far - 1.0:
        return "零件往两边伸出太多，软钳口铣不了那么深"
    if y1 - y0 + 2 * _p("jaw_t_mm") > q["jaw_opening_range_mm"][1]:
        return f"零件加两块软钳口宽 {y1 - y0 + 2 * _p('jaw_t_mm'):.4g} mm，平口钳开不到"
    mid = min(max((y0 + y1) / 2, ya + _p("rest_gap_mm")), yb - _p("rest_gap_mm"))      # 合拢缝：两边的夹紧点各在自己那块钳口里
    f1, f0 = max(mid + 1.0, y1 - far), min(mid - 1.0, y0 + far)      # 两块软钳口的前沿
    sup = rests(v, firm, top, half, mid)
    if sup is None:
        return "台阶托不到三处朝下的面，或者重心不在托住的范围里"
    out, vid = S.Placement(fid), vise["id"]
    out.ok, out.plate, out.plate_comp, out.rotation, out.offset = True, vid, dict(vise), v.m, v.off
    hi = max(b[1][2] for b in v.fb)
    out.part_boxes = [A.Box(tuple(min(b[0][k] for b in v.fb) for k in range(3)), tuple(max(b[1][k] for b in v.fb) for k in range(3)))]
    t, H = float(_p("jaw_t_mm")), top - bed
    mk = EP.soft_jaw_vise((q["jaw_width_mm"], t, H), f"长 {q['jaw_width_mm']:g} × 厚 {t:g} × 高 {H:.4g} mm，两块装在平口钳上照零件外形铣：凹槽最低处离导轨面 {low - bed:g} mm，间隙 {CR._p('seat_gap_mm'):g} mm")
    jid = mk.comp["id"]
    out.designed[jid] = mk.comp
    body = VI._boxes(vise, f1 + t, f0 - t)
    out.pieces = [S.Piece("平口钳", vid, "vise", "clamp", (), (0.0, 0.0, 0.0), 0, body, "平口钳", False, "装在机床工作台上"),
                  S.Piece("固定软钳口", jid, "multi_clamp_block", "locate", (), (0.0, f1 + t / 2, bed), 0, (A.Box((-half, f1, bed), (half, f1 + t, top)),), "固定软钳口", True, mk.why),
                  S.Piece("活动软钳口", jid, "multi_clamp_block", "clamp", (), (0.0, f0 - t / 2, bed), 0, (A.Box((-half, f0 - t, bed), (half, f0, top)),), "活动软钳口", True, mk.why)]
    rows = [M.Row(f"台阶{k + 1}", "support", "point", p, n, jid, "multi_clamp_block", k < 3) for k, (p, n) in enumerate(sup)]
    rows += [M.Row(f"固定软钳口{k + 1}", "locate", "point", (p[0], p[3], p[1]), (0.0, -1.0, 0.0), jid, "multi_clamp_block", k < 2) for k, p in enumerate(pk)]
    sh = shoulder(v, firm, f1, (low + e, top - e), half)
    if sh is not None:
        rows.append(M.Row("凹槽挡肩", "locate", "point", sh[0], sh[1], vid, "vise"))
    rows += [M.Row(f"活动软钳口{k + 1}", "clamp", "clamp_point", (p[0], p[2], p[1]), (0.0, 1.0, 0.0), jid, "multi_clamp_block", False) for k, p in enumerate(pk)]
    m = float(q["max_tightening_torque_nm"])
    out.straps[jid] = {"vise": vid, "torque": m, "max": m, "points": len(pk), "bored": _bored(v, pk, low, top, half)}
    out.system = G.system(v.geom, vid, out.pieces, rows, "用螺钉装在钳口上，装好再铣")
    bar = next((ln for ln in Skin(v, 1).lines if ln[4] == 0 and any(ln[5] in p[4:6] for p in pk)), None)      # 夹的是横躺的圆杆：轴线过它的中心
    x = sum(p[0] for p in pk) / 4
    out.axis = ((x, bar[0], bar[3]), (1.0, 0.0, 0.0)) if bar else ((x, mid, low), (0.0, 0.0, 1.0))
    if bar:                                                 # 载荷可以放在外圆的顶母线上
        f = v.geom["faces"][bar[5]]
        out.part_segs = S._part_boxes(S.slabs(v.geom, f["axis_point"], f["axis_dir"]), v.m, v.off, f["axis_point"], f["axis_dir"], out.part_boxes[0])
        if all(v.geom["faces"][i]["surface"] == "cylinder" for p in pk for i in p[4:6]) and all(n[2] < 1.0 for _, n in sup):      # 整根都是圆的：槽底四点定四个自由度，两侧不另算
            rows = [replace(r, in_rank=r.role == "support" or r.name == "凹槽挡肩") for r in rows]
            out.system.rows = rows
    out.by_geometry = [f"凹槽和零件外形：照零件铣、留间隙，不按包络查；从合拢方向铣进去，零件放得进；抱住 {top - low:.4g} mm 高，零件顶面高出钳口 {hi - top:.4g} mm"]
    out.steps = [f"平口钳 {vise['model']} 装在机床工作台上，用键或百分表找正固定钳口，安装孔位置照说明书图 5", "拆下原来的钳口板，装上两块软钳口，夹一块垫块，照零件的三维模型铣出凹槽和台阶",
                 "零件转成图上的方向放进凹槽，底面落在台阶上，侧面贴紧固定软钳口" + ("，端面顶住凹槽的挡肩" if sh else "，沿钳口方向按图对刀"), "转手柄夹紧，力矩照单子上的表"]
    return out


def lays(v0: EC.View, comps: Mapping, firm, why: list[str]) -> Iterator[S.Placement]:
    for vise in VI.vises(comps):
        bed, jaw = vise["params"]["push_face_height_range_mm"]["value"]
        half = vise["params"]["jaw_width_mm"]["value"] / 2
        for v in (v0, F4.turned(v0)):
            lo, hi = (tuple(f(b[j][k] for b in v.fb) for k in range(3)) for j, f in ((0, min), (1, max)))
            c = S._rot(v.m, v.geom["centroid_mm"])
            x = (lo[0] + hi[0]) / 2 if hi[0] - lo[0] <= 2 * half else c[0] + v.off[0]      # 比钳口长的：重心放在中间
            deep = min(jaw + _p("over_mm") - bed - _p("floor_mm"), hi[2] - lo[2] - _p("expose_mm"))      # 抱住多深
            top = max(jaw, bed + _p("floor_mm") + deep)      # 不低于平口钳原来的钳口顶：再低，刀会碰到钳身
            z = top - deep
            w = EC.moved(v, (-x, -(lo[1] + hi[1]) / 2, z - lo[2]))
            got = _put("soft-PP", w, vise, top, firm)
            if isinstance(got, str):
                why.append(got)
            else:
                yield got


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None, firm=None) -> S.Placement:
    """按模板放件，参数同 vise.place"""
    return G.search(fid, geom, table(), lambda v, why: lays(v, {**(cands or {}), **comps}, firm, why), hold, need, firm, "软钳口没有合用的夹法" if geom.get("centroid_mm") else F4.NO_COG)


__all__ = ["Skin", "bites", "lays", "pick", "place", "rests", "shoulder", "table"]

"""三爪卡盘的直接模板（ADR-0260 S27，规则表 scheme-chuck）：圆的、薄的、带齿的零件，端面放不下支承和压板时用。

三个软爪抱外圆（chuck-O）或者撑内孔（chuck-I），爪上的一圈台阶托端面。三个爪力相等、互成 120°，力都只有卡盘给的那么大，全靠摩擦挡刀（S39：当成反力的话，抱小圆时两个爪会互相顶死，倍数是假的）。
细的圆件用尖头爪：头削成 120°，合拢时不互相碰；端面靠里、下面有东西伸出来的，台阶加宽、垫高（S38）。
圆柱断开的（齿顶、缺口）也行，只要三处爪面下真有圆柱面，按零件真实实体查。绕轴转不定位。
坐标：轴线是 z，z = 0 是卡盘底面。卡盘平放装在机床工作台上，没有底板。确定性，纯函数。
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

from engine.fixture import assemble as A
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import flat4 as F4
from engine.fixture import grip as G
from engine.fixture import matrices as M
from engine.fixture import scheme as S

table = M.chuck_table
SKIN_MM = 0.05
_SEEN: dict = {}                 # 一次放件里查过的实体线段：换卡盘、换爪时同一点不重查
PIE = 3                          # 扇形爪算夹得住时每块沿圆周取几处；有限元里再细分（crush.spread）
FULL = False                     # 这一段里只试扇形爪（方爪夹得住、却会压坏的，换它再算）


@contextlib.contextmanager
def full_grip():
    global FULL
    old, FULL = FULL, True
    try:
        yield
    finally:
        FULL = old


def _p(name: str):
    return table()["params"][name]["value"]


def chucks(comps: Mapping) -> list[Mapping]:
    """三爪卡盘。弹簧夹头座、胀套心轴没有爪宽，不在里面"""
    return sorted((c for c in comps.values() if c["params"]["element_kind"]["value"] == "chuck" and "grip_external_range_mm" in c["params"] and "jaw_width_mm" in c["params"]), key=lambda c: c["params"]["clamping_force_n"]["value"])


@dataclass(frozen=True)
class Grip:
    """爪能抱的一段竖直圆柱"""

    c: tuple[float, float]
    r: float
    z0: float
    z1: float
    faces: tuple[int, ...]


def grips(v: EC.View, inner: bool) -> list[Grip]:
    """竖直圆柱面按轴线、半径合起来；直径大的先"""
    by: dict[tuple, list[int]] = {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "cylinder" and bool(f.get("inner")) == inner and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            by.setdefault((round(a[0] + v.off[0], 1), round(a[1] + v.off[1], 1), round(f["radius_mm"], 1)), []).append(i)
    out = []
    for idx in by.values():
        f = v.geom["faces"][idx[0]]
        a = S._rot(v.m, f["axis_point"])
        out.append(Grip((a[0] + v.off[0], a[1] + v.off[1]), f["radius_mm"], min(v.fb[i][0][2] for i in idx), max(v.fb[i][1][2] for i in idx), tuple(idx)))
    return sorted(out, key=lambda g: (-round(g.r, 2), g.z0, g.c))


def seats(v: EC.View, g: Grip, drop: float = 3.0) -> list[float]:
    """这段圆柱旁边朝下的平面有哪些高度：台阶托在这里。圆柱下端可以比它高一点（倒角）"""
    zs = {round(v.fb[i][0][2], 3) for i, f in enumerate(v.geom["faces"]) if f["surface"] == "plane" and v.up(i) < -1 + 1e-6}
    return [z for z in sorted(zs) if g.z0 - drop <= z <= g.z1 - _p("grip_min_mm")]


@dataclass(frozen=True)
class Jaw:
    """软爪的样子：台阶多宽、多高，整宽，头多宽（等于整宽就是方头），台阶外面多厚；pie：扇形爪，三块几乎包满一圈"""

    ledge: float
    seat: float
    w: float
    tip: float
    deep: float
    pie: bool = False

    def half(self, x: float) -> float:
        """离轴线 x（顺着爪量）的地方爪的半宽：尖头爪贴着 120° 扇区的边往外放宽"""
        if self.pie:                                        # 两条边和 120° 扇区的边平行，越往外越宽
            return max(self.tip / 2, math.sqrt(3) * x - 2 * _p("tip_gap_mm"))
        return self.w / 2 if self.tip >= self.w else min(self.w / 2, max(self.tip / 2, math.sqrt(3) * x - 2 * _p("tip_gap_mm")))


def pointed(r: float, w: float) -> float:
    """台阶里边在半径 r 上，三个爪不互相碰时头最多多宽"""
    return min(w, math.floor(20 * math.sqrt(3) * (r - _p("tip_gap_mm"))) / 20)


def _at(g: Grip, deg: float, r: float, w: float = 0.0) -> tuple[float, float]:
    """爪的方向 deg 上，离轴线 r、横着偏 w 的点"""
    a = math.radians(deg)
    return g.c[0] + r * math.cos(a) - w * math.sin(a), g.c[1] + r * math.sin(a) + w * math.cos(a)


def _chords(v: EC.View, firm, p, d) -> Sequence[tuple[float, float]]:
    q = firm._back(v, p)
    key = tuple(round(x, 5) + 0.0 for x in (*q, *d))
    if key not in _SEEN:
        _SEEN[key] = tuple(firm.chords(q, d))
    return _SEEN[key]


def _skin(v: EC.View, firm, p, n) -> bool:
    """点 p 正好在零件表面上，顺着 n（朝里）1 mm 以内是实体，外面是空的"""
    d = [sum(v.m[r][k] * n[r] for r in range(3)) for k in range(3)]
    return any(abs(a) < SKIN_MM and b > 1.0 for a, b in _chords(v, firm, p, d))


def _touch(v: EC.View, firm, g: Grip, inner: bool, deg: float, zs: Sequence[float], width: float, middle: bool = False, pie: int = 0) -> list[tuple[tuple, tuple]] | None:
    """一个爪和圆柱的接触点 [(点, 反力方向)]：左右各一列，拉得开的先；只有中间碰得到的取一列。middle：只看中间"""
    s = 1.0 if inner else -1.0
    top = math.degrees(math.asin(min((width / 2 - _p("edge_mm")) / g.r, 1.0)))
    if pie:
        half = math.degrees(math.asin(min(width / 2 / g.r, 1.0)))
        out = [((g.c[0] + g.r * math.cos(a), g.c[1] + g.r * math.sin(a), z), (s * math.cos(a), s * math.sin(a), 0.0)) for k in range(pie) for a in [math.radians(deg + half * ((2 * k + 1) / pie - 1))] for z in zs]
        return out if all(_skin(v, firm, p, n) for p, n in out) else None
    for q in (0.0,) if middle else (1.0, 0.6, 0.3, 0.0):
        out = []
        for side in (-1, 1) if q else (0,):
            a = math.radians(deg + side * q * top)
            n = (s * math.cos(a), s * math.sin(a), 0.0)
            out += [((g.c[0] + g.r * math.cos(a), g.c[1] + g.r * math.sin(a), z), n) for z in zs]
        if all(_skin(v, firm, p, n) for p, n in out):
            return out
    return None


def _covered(v: EC.View, firm, g: Grip, inner: bool, degs: Sequence[float], z0: float, z1: float, width: float) -> tuple[float, float]:
    """爪面真正碰到圆柱面的 (高, 宽)，三个爪里最少的：每隔 1.5 mm 查一点。齿顶、槽、缺口不算"""
    s, nz, nw, got = 1.0 if inner else -1.0, max(4, round((z1 - z0) / 1.5)), max(4, round(width / 1.5)), []
    for deg in degs:
        cols = []
        for j in range(nw):
            a = math.radians(deg) + math.asin(max(-1.0, min(1.0, (-width / 2 + width * (j + 0.5) / nw) / g.r)))
            n = (s * math.cos(a), s * math.sin(a), 0.0)
            cols.append(sum(_skin(v, firm, (g.c[0] + g.r * math.cos(a), g.c[1] + g.r * math.sin(a), z0 + (z1 - z0) * (k + 0.5) / nz), n) for k in range(nz)) * (z1 - z0) / nz)
        got.append((max(cols), sum(cols) * width / nw / max(max(cols), 1e-9)))
    return min(got, key=lambda q: q[0] * q[1])


def _clear(v: EC.View, firm, g: Grip, inner: bool, deg: float, zf: float, z0: float, z1: float, jaw: Jaw, deep: float) -> bool:
    """软爪占的地方里没有零件：台阶下面、爪面后面，每隔 3 mm 一条竖线查真实实体"""
    lg, width, up, far = jaw.ledge, jaw.tip, [v.m[2][k] for k in range(3)], g.r + deep if jaw.pie else math.inf
    a, b = (g.r - deep, g.r + lg) if inner else (g.r - lg, g.r + deep)
    a -= width * width / (8 * g.r) if width >= jaw.w else a - math.sqrt(max(a * a - width * width / 4, 0.0))      # 爪边上的弧往里缩
    nr, nw = max(2, round((b - a) / 2.5)), max(2, round(2 * jaw.half(b) / 3.0))
    for i in range(nr + 1):
        for j in range(nw + 1):
            t = a + (b - a) * i / nr
            x, y = _at(g, deg, t, jaw.half(t) * (2 * j / nw - 1))
            r = math.dist((x, y), g.c)
            if r > far or abs(r - g.r) < 0.3 or not inner and r < g.r - lg:
                continue
            top = z0 if (r > g.r) == inner else z1
            if any(t1 > 0.1 and t0 < top - zf - 0.1 for t0, t1 in _chords(v, firm, (x, y, zf), up)):
                return False
    return True


def _jaw_boxes(g: Grip, inner: bool, deg: float, zf: float, z0: float, z1: float, jaw: Jaw, deep: float) -> tuple[A.Box, ...]:
    """爪的外包（画图、记录用）：转过的方块切成小方块。和零件碰不碰另按真实形状查过"""
    lg, out = jaw.ledge, []
    if jaw.pie:                                             # 扇形的切成五小块
        top = math.degrees(math.asin(min(jaw.tip / 2 / g.r, 1.0)))
        wide = 2 * (g.r + deep) * math.sin(math.radians(top / 5))      # 外边比爪面宽，按外边算
        one = replace(jaw, pie=False, w=wide, tip=wide)
        return tuple(b for k in range(5) for b in _jaw_boxes(g, inner, deg + top * (2 * k - 4) / 5, zf, z0, z1, one, deep))
    a, b = (g.r - deep, g.r) if inner else (g.r, g.r + deep)
    for r0, r1, top in ((a, b, z1), (g.r, g.r + lg, z0) if inner else (g.r - lg, g.r, z0)):
        q = [_at(g, deg, r, w) for r in (r0, r1) for w in (-jaw.half(r1), jaw.half(r1))]
        out.append(A.Box((min(p[0] for p in q), min(p[1] for p in q), zf), (max(p[0] for p in q), max(p[1] for p in q), top)))
    return tuple(out)


def _put(fid: str, v: EC.View, g: Grip, inner: bool, z0: float, chuck: Mapping, turn: float, firm, jaw: Jaw) -> S.Placement | str:
    """v 已经挪好：轴线在原点，z0 是台阶面"""
    q = {k: chuck["params"][k]["value"] for k in ("height_mm", "jaw_width_mm", "length_mm", "clamping_force_n", "max_tightening_torque_nm")}
    zf, w, lg, e = q["height_mm"], jaw.tip, jaw.ledge, float(_p("edge_mm"))
    z1 = min(z0 + _p("grip_max_mm"), zf + _p("jaw_high_mm"), g.z1, max(b[1][2] for b in v.fb) - _p("expose_mm"))
    lo, hi = max(z0, g.z0) + e, z1 - e
    if z1 - z0 < _p("grip_min_mm") - 1e-6 or hi < lo - 1e-6:
        return "圆柱面太短，爪抱不住"
    deep = float(jaw.deep)
    if inner:
        deep = min(deep, g.r - w / math.sqrt(3) - 1.0)
        if deep < 12.0:
            return f"孔 Ø{2 * g.r:g} 里放不下三个 {w:g} mm 宽的爪"
    elif w < _p("tip_min_mm"):
        return f"外圆 Ø{2 * g.r:g} 太细，尖头爪也放不下"
    elif not jaw.pie and w >= jaw.w and g.r - lg < w / math.sqrt(3) + 1.0:
        return f"外圆 Ø{2 * g.r:g} 太细，三个 {w:g} mm 宽的爪互相碰"
    zs = [lo, hi] if hi - lo > 4.0 else [(lo + hi) / 2]
    degs = [turn + 120.0 * k for k in range(3)]
    for q_ in (0.5, 0.7, 0.9) if lg > _p("ledge_mm") else (0.5,):      # 加宽的台阶：端面靠里的，支承点跟着往里
        rest = [(*_at(g, d, g.r + q_ * lg * (1 if inner else -1)), z0) for d in degs]
        if all(_skin(v, firm, p, (0.0, 0.0, 1.0)) for p in rest):
            break
    else:
        return "爪的台阶上面没有端面可托"
    touch = [_touch(v, firm, g, inner, d, zs, w, pie=PIE if jaw.pie else 0) for d in degs]
    if any(t is None for t in touch):
        return "转到哪个角度都凑不齐三处圆柱面"
    if len({len(t) for t in touch}) > 1:                   # 三个爪的点数一样，力才分得匀
        touch = [_touch(v, firm, g, inner, d, zs, w, True) for d in degs]
        if any(t is None for t in touch):
            return "三个爪碰到的宽窄差太多"
    n = len(touch[0])
    ease = min(1.0, _p("jaw_stress_mpa") / bend(q["clamping_force_n"], (lo + hi) / 2 - zf, jaw.w, lg + deep))      # 拧满会把爪拧弯的，最多拧到几成
    most = round(math.floor(10 * ease * q["max_tightening_torque_nm"]) / 10, 1)
    if not all(_clear(v, firm, g, inner, d, zf, z0, z1, jaw, deep) for d in degs):
        return "爪的位置上有零件别的部分"
    out, cid = S.Placement(fid), chuck["id"]
    out.ok, out.plate, out.plate_comp, out.rotation, out.offset = True, cid, dict(chuck), v.m, v.off
    out.part_boxes = [A.Box(*(tuple(f(b[j][k] for b in v.fb) for k in range(3)) for j, f in ((0, min), (1, max))))]
    mk = EP.soft_jaw_chuck(2 * g.r, inner, z1 - zf, lg + deep, jaw.w, z0 - zf, lg, w, jaw.pie)
    jid = mk.comp["id"]
    out.designed[jid] = mk.comp
    R = q["length_mm"] / 2
    out.pieces = [S.Piece("三爪卡盘", cid, "chuck", "clamp", (), (0.0, 0.0, 0.0), 0, (A.Box((-R, -R, 0.0), (R, R, zf)),), "三爪卡盘", False, "装在机床工作台上")]
    rows = [M.Row(f"台阶{k + 1}", "support", "point", p, (0.0, 0.0, 1.0), jid, "multi_clamp_block") for k, p in enumerate(rest)]
    for k, (d, t) in enumerate(zip(degs, touch, strict=True)):
        out.pieces.append(S.Piece(f"软爪{k + 1}", jid, "multi_clamp_block", "locate" if k else "clamp", (), (*_at(g, d, g.r), zf), round(d % 360), _jaw_boxes(g, inner, d, zf, z0, z1, jaw, deep), f"软爪{k + 1}", True, mk.why))
        for j, (p, nn) in enumerate(t):
            rows.append(M.Row(f"软爪{k + 1}-{j + 1}", "locate" if k else "clamp", "point" if k else "clamp_point", p, nn, jid if k else cid, "multi_clamp_block" if k else "chuck", bool(k) and j == 0, pushed=bool(k)))
    high, wide = _covered(v, firm, g, inner, degs, max(z0, g.z0), z1, w)
    if high * wide < 1.0:
        return "爪面碰到的圆柱面太少"
    out.straps[cid] = {"chuck": cid, "torque": float(most), "max": float(most), "force_n": q["clamping_force_n"] / 3.0 * most / q["max_tightening_torque_nm"], "points": n, **({"full": {"r": g.r, "arc_deg": round(2 * math.degrees(math.asin(min(w / 2 / g.r, 1.0))) / PIE, 3), "over": round(math.asin(min(w / 2 / g.r, 1.0)) / min(w / 2 / g.r, 1.0), 4)}} if jaw.pie else {}),
                       "bored": [{"where": "软爪", "points": n, "r": g.r, "length": round(high, 3), "width": round(wide, 3), "inner": inner}]}
    out.system = G.system(v.geom, cid, out.pieces, rows, "装在基爪上，和卡盘一起镗")
    out.axis = ((*g.c, z0), (0.0, 0.0, 1.0))
    what = f"{'孔' if inner else '外圆'} Ø{2 * g.r:.4g}"
    out.by_geometry = [f"软爪和{what}：按直径加工，抱住 {z1 - z0:.4g} mm 高，每个爪至少碰到 {high:.3g} × {wide:.3g} mm；爪和零件别的地方按真实形状每 3 mm 查过，不碰"]
    if ease < 1.0:
        out.by_geometry.append(f"软爪根部弯曲不超过 {_p('jaw_stress_mpa'):g} MPa：这台卡盘最多拧 {most:g} N·m（目录最大 {q['max_tightening_torque_nm']:g}）")
    if jaw.pie:
        out.by_geometry.append("扇形软爪：三块几乎包满一圈，薄的环不容易压弯")
    elif w < jaw.w:
        out.by_geometry.append(f"尖头软爪：头宽 {w:g} mm，两侧按 120° 削尖，三个爪合拢时留缝")
    out.steps = [f"卡盘 {chuck['model']} 平放装在机床工作台上，百分表找正外圆，压板或过渡盘按机床定",
                 f"三个软爪装在基爪上，{'撑' if inner else '夹'}一个环，把爪面{'车' if inner else '镗'}到 Ø{2 * g.r:.5g}（按零件实际尺寸{'减' if inner else '加'} {CR._p('seat_gap_mm'):g} mm），同时加工出托端面的台阶",
                 f"零件转成图上的方向放上去，端面贴实三个台阶，{'孔套在爪外面' if inner else '外圆落在爪里面'}；要角度的先找正再夹",
                 "扳手拧紧，力矩照单子上的表"]
    return out


def bend(force_n: float, arm_mm: float, w: float, thick: float) -> float:
    """一个爪根部的弯曲应力：一个爪分到三分之一夹紧力，取上限，按悬臂"""
    return force_n / 3 * _p("force_high") * arm_mm * 6 / (w * thick * thick)


def shapes(g: Grip, inner: bool, w: float, below: float, extra: bool, room: float = 0.0) -> list[Jaw]:
    """这段圆柱用哪几种软爪试：原来的一种；extra：台阶加宽、垫高，细的换尖头，爪加厚；room：台阶外面到卡盘边还有多少"""
    deep = _p("jaw_deep_mm")
    if not extra:
        return [Jaw(_p("ledge_mm"), _p("seat_mm"), w, w, deep)] if below <= _p("seat_mm") - 1.0 else []
    seat = next((s for s in _p("seat_series_mm") if below <= s - 1.0), None)
    deep = max(deep, min(_p("jaw_deep_max_mm"), math.floor(room)))
    if seat is None:
        return []
    pie = [] if inner else [Jaw(lg, seat, q, q, deep, True) for lg in _p("ledge_series_mm") if (q := pointed(g.r - lg, math.inf)) >= _p("tip_min_mm")]
    return pie if FULL else pie + [Jaw(lg, seat, w, w if inner else pointed(g.r - lg, w), deep) for lg in _p("ledge_series_mm")]


def lays(v0: EC.View, fid: str, comps: Mapping, firm, why: list[str], extra: bool = False, done: set | None = None) -> Iterator[S.Placement]:
    """extra：第二遍，用加宽、垫高、尖头的爪；第一遍放得下的（done）不再试"""
    inner, step, done = fid == "chuck-I", _p("turn_step_deg"), set() if done is None else done
    for g in grips(v0, inner):
        rng = "grip_internal_range_mm" if inner else "grip_external_range_mm"
        fit = [c for c in chucks(comps) if c["params"][rng]["value"][0] <= 2 * g.r <= c["params"][rng]["value"][1] and (inner or g.r + _p("jaw_deep_mm") <= c["params"]["length_mm"]["value"] / 2)]
        if not extra:
            fit = [c for c in fit if c["params"]["clamping_force_n"]["value"] <= _p("strong_n")]
        if not fit:
            why.append(f"{'孔' if inner else '外圆'} Ø{2 * g.r:.4g} 不在库里卡盘的夹持范围里")
            continue
        low = min(b[0][2] for b in v0.fb)
        zs = seats(v0, g, _p("chamfer_max_mm") if extra else 3.0)
        if not zs:
            why.append(f"{'孔' if inner else '外圆'} Ø{2 * g.r:.4g} 旁边没有朝下的端面，台阶托不住")
        for z in zs:
            for c in fit:
                key, js = (str(v0.m), g, z, c["id"]), shapes(g, inner, c["params"]["jaw_width_mm"]["value"], z - low, extra, g.r if inner else c["params"]["length_mm"]["value"] / 2 - g.r)
                if key in done:
                    continue
                if not js:
                    why.append(f"端面下面还伸出 {z - low:.4g} mm，碰到卡盘面")
                    break
                for jaw in js:
                    d = (-g.c[0], -g.c[1], c["params"]["height_mm"]["value"] + jaw.seat - z)
                    v, h = EC.moved(v0, d), replace(g, c=(0.0, 0.0), z0=g.z0 + d[2], z1=g.z1 + d[2])
                    got: S.Placement | str = ""
                    for k in range(round(120 / step)):
                        got = _put(fid, v, h, inner, z + d[2], c, k * step, firm, jaw)
                        if not isinstance(got, str):
                            break
                    if not isinstance(got, str):
                        done.add(key)
                        yield got
                        break
                    why.append(got)


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None, firm=None) -> S.Placement:
    """按模板放件，参数同 vise.place。原来的爪先试一遍，没有夹得住的再试加宽、垫高、尖头的（S38）"""
    _SEEN.clear()
    if fid in ("chuck-C", "chuck-M"):
        from engine.fixture import collet as CO
        if FULL:                                            # 已经是包满一圈的，不用再换
            return S.Placement(fid)
        return G.search(fid, geom, table(), lambda v, why: CO.lays(v, fid, {**(cands or {}), **comps}, firm, why), hold, need, firm, "没有竖直的圆柱面，夹头、心轴用不上" if geom.get("centroid_mm") else F4.NO_COG)
    done: set = set()
    run = lambda extra: G.search(fid, geom, table(), lambda v, why: lays(v, fid, {**(cands or {}), **comps}, firm, why, extra, done), hold, need, firm, "没有竖直的圆柱面，卡盘夹不住" if geom.get("centroid_mm") else F4.NO_COG)
    if FULL:
        return run(True)
    a = run(False)
    s = hold(a) if a.ok and hold else None
    if a.ok and (hold is None or need is None or s is None or s >= need) or firm is None or not geom.get("centroid_mm"):
        return a
    b = run(True)
    return b if b.ok and (not a.ok or (hold(b) or 0.0) > s + 1e-6) else a if a.ok or not b.why else b


__all__ = ["Grip", "Jaw", "bend", "chucks", "full_grip", "grips", "lays", "place", "pointed", "seats", "shapes", "table"]

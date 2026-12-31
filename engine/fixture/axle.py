"""横放的轴的直接模板（ADR-0260 S22，规则表 scheme-axle）：两块 V 形块托两段外圆，两段直径可以不同，槽底各按自己的直径配，轴线等高；
端面一个可调挡块，端面太小顶不上的用一根定位柱；压板压在外圆顶上、正对 V 形块，力直接传到底板。
先每块 V 上一块压板；夹不住再换长的 V、每块上面两块压板（ADR-0260 S25）。

摆件、压板、查碰撞用 endcyl 的同一套。V 的两条接触线和压板压的顶线上不能有键槽、孔：四个滚转角里挑一个。
空心段也能托，但薄壁会不会压扁这里没有算，写进说明。确定性，纯函数。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from engine.fixture import assemble as A
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import matrices as M
from engine.fixture import scheme as S

WORDS = ("轴放进两块 V 形块里，推过去，端面靠紧端头的定位件", "压在外圆的最高线上", "V 形块")
LIFTS = tuple(range(0, 45, 5))                  # 轴线比最低高度再抬多少
OFFS = (0.0, 5.0, -5.0, 10.0, -10.0, 15.0, -15.0, 20.0, -20.0, 30.0, -30.0)      # 挡块离轴线横向多远：端面中间有孔的往旁边挪
TWIN_GAP_MM = 2.0                               # 并排两块压板之间留多少
TWIN_TRY = 4                                    # 短的、长的 V 每种底板最多试几种位置
POST_EDGE_MM = 1.0                              # 定位柱靠端面：接触线中点离端面边、中心孔边至少多少
SAME = 3                                        # 同样两段外圆，V 形块的位置最多试几种
PRESS_IN_MM = 7.0                               # 压紧点离接触段两头至少多少
STRAP_W_MM = {8: 30.0, 12: 40.0, 16: 60.0}               # 系列压板的宽
STOP_EDGE_MM = 6.0                              # 顶丝中心离端面边、孔边至少多少
SHAPES = ((4.0, 1), (2.5, 1), (8.0, 2))          # V 形块长（几倍 d）、上面几块压板：先一块，台肩短放不下的用短的，夹不住的用长的
LINES = ((-math.sqrt(0.5), -math.sqrt(0.5)), (math.sqrt(0.5), -math.sqrt(0.5)), (0.0, 1.0))      # 接触线的方向（y, z）：V 两条、压板一条

CRADLE_WORDS = ("轴放进两块半圆座里，推过去，端面靠紧端头的定位件", "隔着压瓦压在外圆的最高线上", "半圆座")

CLASP_WORDS = ("轴放进两个下半座里，推过去，端面靠紧端头的定位件，盖上上盖", "", "下半座")

table = M.axle_table


def _seat(name: str) -> float:
    return float(M.cradle_table()["params"][name]["value"])


def _gap() -> float:
    return float(CR.table()["params"]["seat_gap_mm"]["value"])


def _half(t: EC.Try, v: EC.View, rs, name: str, s: Seat, plate, pl, length_d: float) -> str | None:
    """半圆座（ADR-0260 S26）：接触按偏离正下方 contact_angle_deg 的两条线算夹得住，比真实的余弦分布偏安全"""
    y, za = v.ends[0].c[1], v.ends[0].z
    D = round(2 * s.seg.r, 4)
    mk, u = EP.half_seat(D, za, _gap(), plate, length_d)
    if mk.comp is None:
        return mk.why
    boxes = tuple(A.Box((s.x - u.L / 2, y + a, 0.0), (s.x + u.L / 2, y + b, h)) for a, b, h in ((-u.ridge_half, u.ridge_half, u.H), (-u.W / 2, -u.ridge_half, u.tf), (u.ridge_half, u.W / 2, u.tf)))
    if any(rs[i] > s.seg.r + 1e-3 and all(lo[k] < b.hi[k] - A.TOL and hi[k] > b.lo[k] + A.TOL for k in range(3)) for b in boxes for i, (lo, hi) in enumerate(v.fb)):
        return f"{name} 碰到轴上更粗的地方"
    cid, g = mk.comp["id"], math.radians(_seat("contact_angle_deg"))
    t.made[cid] = mk.comp
    t.pieces.append(S.Piece(name, cid, "v_block", "locate", tuple(EC._cell(pl, s.x, y + q) for q in (-u.half, u.half)), (s.x, y, 0.0), 0, boxes, name, True, mk.why))
    for k, m in enumerate(s.mids):
        for side, tag in ((-1.0, "a"), (1.0, "b")):
            t.rows.append(M.Row(f"{name}-{tag}" + ("2" if k else ""), "locate", "short_v", (m, y + side * D / 2 * math.sin(g), za - D / 2 * math.cos(g)), (0.0, -side * math.sin(g), math.cos(g)), cid, "v_block", not k, True))
    t.steps.append(f"{name}：半圆座 {S.short(cid)}（要做），两颗螺钉装在底板上，托外圆 Ø{D:g}")
    t.geo.append(f"{name} 的半圆槽与外圆 Ø{D:g}：按几何保证，不按包络查；接触长 {s.c1 - s.c0:.4g} mm")
    return None


def _c(name: str) -> float:
    return float(M.clasp_table()["params"][name]["value"])


def _c_list(name: str) -> list[int]:
    return [int(x) for x in M.clasp_table()["params"][name]["value"]]


def _around(s: Seat, axis, up: float) -> list[tuple[tuple, tuple]]:
    """抱紧座一半的接触点 [(点, 反力方向)]：沿轴向几个断面，每个断面偏离正下方（up = -1）或正上方（+1）的两条线"""
    n, g = int(_c("along")), math.radians(_c("contact_angle_deg"))
    xs = [s.c0 + (s.c1 - s.c0) * (k + 0.5) / n for k in range(n)]                    # 压力铺匀，分成 n 段，每段的合力在段的中间
    return [((x, axis[0] + side * s.seg.r * math.sin(g), axis[1] + up * s.seg.r * math.cos(g)), (0.0, -side * math.sin(g), -up * math.cos(g))) for x in sorted(xs, key=lambda x: abs(x - s.mid)) for side in (-1.0, 1.0)]


def _arc(v: EC.View, s: Seat, firm) -> float:
    """上下两半真正碰到外圆的圆弧占几成（取少的那半）：每 10° 一条线，沿轴向查 5 处。接触点上没有料的是 0"""
    c, top = (v.ends[0].c[1], v.ends[0].z), _c("arc_check_deg")
    if not all(firm.touch(v, p, n) for up in (-1.0, 1.0) for p, n in _around(s, c, up)):
        return 0.0
    got = []
    for up in (-1.0, 1.0):
        q = [(math.radians(a), s.c0 + (s.c1 - s.c0) * (k + 0.5) / 5) for a in range(-int(top), int(top) + 1, 10) for k in range(5)]
        got.append(sum(firm.touch(v, (x, c[0] + s.seg.r * math.sin(a), c[1] + up * s.seg.r * math.cos(a)), (0.0, -math.sin(a), -up * math.cos(a))) for a, x in q) / len(q))
    return min(got)


def _clasp(t: EC.Try, v: EC.View, rs, name: str, s: Seat, plate, pl, length_d: float) -> str | None:
    """抱紧座的下半座；上盖等挡块放好以后再放（_caps）"""
    y, za = v.ends[0].c[1], v.ends[0].z
    D = round(2 * s.seg.r, 4)
    u = EP.clasp_dims(D, plate, float(EP._ceil5(length_d * F._plate_thread(plate)[2])), _c("cap_allow_mpa"), s.stud)
    if isinstance(u, str):
        return u
    mk, cap = EP.clasp(D, za, _gap(), _c("split_mm"), plate, u)
    if mk.comp is None:
        return mk.why
    H = za - _c("split_mm")
    low = tuple(A.Box((s.x - u.L / 2, y + a, 0.0), (s.x + u.L / 2, y + b, h)) for a, b, h in ((-u.ridge_half, u.ridge_half, H), (-u.W / 2, -u.ridge_half, u.tf), (u.ridge_half, u.W / 2, u.tf)))
    d, zt = u.d, za + s.seg.r + u.cap
    top = (A.Box((s.x - u.L / 2, y - u.ridge_half, za + _c("split_mm")), (s.x + u.L / 2, y + u.ridge_half, zt)),
           *(A.Box((s.x - d, y + q - d, zt), (s.x + d, y + q + d, zt + 1.5 * d)) for q in (-u.stud, u.stud)))
    if any(rs[i] > s.seg.r + 1e-3 and all(lo[k] < b.hi[k] - A.TOL and hi[k] > b.lo[k] + A.TOL for k in range(3)) for b in (*low, *top) for i, (lo, hi) in enumerate(v.fb)):
        return f"{name} 碰到轴上更粗的地方"
    cid, zid, k = mk.comp["id"], cap.comp["id"], name[-1]
    t.made[cid], t.made[zid] = mk.comp, cap.comp
    t.pieces.append(S.Piece(name, cid, "v_block", "locate", tuple(EC._cell(pl, s.x, y + q) for q in (-u.half, u.half)), (s.x, y, 0.0), 0, low, name, True, mk.why))
    for i, (p, n) in enumerate(_around(s, (y, za), -1.0)):
        t.rows.append(M.Row(f"{name}-{'ab'[i % 2]}" + (str(i // 2 + 1) if i > 1 else ""), "locate", "short_v", p, n, cid, "v_block", i < 2, True))
    t.steps.append(f"{name}：下半座 {S.short(cid)}（要做），两颗螺钉装在底板上，托外圆 Ø{D:g}")
    t.geo.append(f"{name} 的两半圆槽与外圆 Ø{D:g}：按几何保证，不按包络查；抱住 {s.c1 - s.c0:.4g} mm")
    t.caps.append((S.Piece(f"上盖{k}", zid, "clamp_strap", "clamp", (), (s.x, y, za + _c("split_mm")), 0, top, name, True, cap.why),
                   [M.Row(f"上盖{k}-{i + 1}", "clamp", M.contact_of("clamp_strap"), p, n, zid, "clamp_strap", False, True) for i, (p, n) in enumerate(_around(s, (y, za), 1.0))], s))
    return None


def _shade(a: Seat, b: Seat, L: float) -> list[tuple[float, float]]:
    """两副抱紧座沿轴盖住的地方，两边各多留 2 mm"""
    return [(s.x - L / 2 - 2.0, s.x + L / 2 + 2.0) for s in (a, b)]


def _open(v: EC.View, a: Seat, b: Seat, L: float) -> bool:
    """最粗的外圆还露得出来，刀切得到：示意载荷就放在那里"""
    segs = segments(v)
    r = max(s.r for s in segs)
    return any(S.open_span(s.x0, s.x1, _shade(a, b, L)) for s in segs if s.r >= r - 1e-3)


def _tighten(p: S.Placement, caps) -> None:
    """上盖两根螺柱拧到规定力矩：每个接触点的力，和查压痕要的圆弧"""
    lean = _c("contact_angle_deg")
    for piece, rows, s in caps:
        n, d = len(rows), s.stud
        torque = F.strap_torque(d, d + 2.0)[0]
        was = p.straps.get(piece.comp_id, {}).get("bored", [])          # 两个盖子一样时编号相同：各抱多长分别记，压痕都要核
        p.straps[piece.comp_id] = {"d": d, "bolts": 2, "torque": torque, "max": torque, "points": n, "lean": lean,
                                   "bored": [*was, {"where": f"{piece.name} 的圆槽", "points": n, "r": s.seg.r, "length": round(s.c1 - s.c0, 3), "width": round(2 * s.seg.r * s.arc, 3), "inner": False}]}
        f = CR.press_min(p.straps[piece.comp_id])
        p.clamp_force_n += [f] * n
        p.clamp_force += [f"{piece.name}：两根 M{d} 螺柱各拧 {torque:g} N·m，每个接触点至少 {f:.0f} N"] * n
        p.steps.append(f"{piece.name}（{S.short(piece.comp_id)}，要做）盖上，两根 M{d} 螺柱的螺母交替拧到 {torque:g} N·m，两半之间的缝两边要一样宽")


def _saddles(t: EC.Try, v: EC.View, rs, press, w: float, plate) -> str | float:
    """每个压点一块压瓦；返回压板要抬高多少"""
    y, za, up = v.ends[0].c[1], v.ends[0].z, _seat("saddle_mm")
    for k, (m, s) in enumerate(press):
        L, D = min(w, 2 * min(m - s.c0, s.c1 - m)), round(2 * s.seg.r, 4)
        mk, W = EP.press_saddle(D, L, up, _gap(), plate)
        if mk.comp is None:
            return mk.why
        cid = mk.comp["id"]
        box = A.Box((m - L / 2, y - W / 2, za + s.seg.r * EP.SADDLE_COS), (m + L / 2, y + W / 2, za + s.seg.r + up))
        if any(rs[i] > s.seg.r + 1e-3 and all(lo[q] < box.hi[q] - A.TOL and hi[q] > box.lo[q] + A.TOL for q in range(3)) for i, (lo, hi) in enumerate(v.fb)):
            return "压瓦碰到轴上更粗的地方"
        t.made[cid] = mk.comp
        t.pieces.append(S.Piece(f"压板{k + 1} 压瓦", cid, "spacer", "riser", (), (m, y, box.lo[2]), 0, (box,), f"压板{k + 1}", True, mk.why))
        t.steps.append(f"压瓦 {S.short(cid)}（要做）先挂在压板{k + 1} 的鼻端下面，圆弧朝下扣在外圆 Ø{D:g} 上")
    return up


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


@dataclass(frozen=True)
class Seg:
    x0: float
    x1: float
    r: float
    ri: float                                   # 压板压的那一截里面同轴孔的最大半径，实心 0（segments 不填，seats 填）


@dataclass(frozen=True)
class Seat:
    """一块 V 形块的位置：中心 x、和外圆接触的一段、压板压在哪（接触点也按这里算：力从压板直着传到 V 上）"""

    seg: Seg
    x: float
    c0: float
    c1: float
    mid: float
    half: float = 0.0                           # 上面压两块压板时，离中间各多远；一块是 0
    arc: float = 1.0                            # 抱紧座的圆弧几成碰得到料（scheme-clasp）
    stud: int = 0                               # 抱紧座的螺柱多粗

    @property
    def mids(self) -> tuple[float, ...]:
        return (self.mid - self.half, self.mid + self.half) if self.half else (self.mid,)

    @property
    def thin(self) -> bool:
        return self.seg.ri > 0 and self.seg.r - self.seg.ri < _p("wall_ok_frac") * self.seg.r


def _coaxial(v: EC.View, i: int, c) -> bool:
    f = v.geom["faces"][i]
    if f["surface"] != "cylinder" or abs(abs(S._rot(v.m, f["axis_dir"])[0]) - 1) > 1e-6:
        return False
    a = S._rot(v.m, f["axis_point"])
    return math.dist((a[1] + v.off[1], a[2] + v.off[2]), c) < 0.02


def axes(geom: Mapping) -> list[tuple[int, tuple[float, float, float]]]:
    """能横放的轴线：同一条轴线（沿零件坐标轴）上外圆盖住的长度，长的先，最多两条"""
    by: dict[tuple, list] = {}
    for f in geom["faces"]:
        if f["surface"] == "cylinder" and not f.get("inner") and "bbox_mm" in f:
            k = max(range(3), key=lambda q: abs(f["axis_dir"][q]))
            if abs(f["axis_dir"][k]) > 1 - 1e-6:
                p = list(f["axis_point"])
                p[k] = 0.0
                by.setdefault((k, *(round(q, 2) for q in p)), []).append((f["bbox_mm"][0][k], f["bbox_mm"][1][k], tuple(p)))

    def length(q):
        end, out = -math.inf, 0.0
        for a, b, _ in sorted(q):
            out, end = out + max(0.0, b - max(a, end)), max(end, b)
        return out
    got = sorted(((round(length(q), 3), key, q[0][2]) for key, q in by.items()), key=lambda q: (-q[0], q[1]))
    return [(key[0], p) for _l, key, p in got[:2]]


def views(geom: Mapping, k: int, p) -> list[EC.View]:
    """轴线 (k, p) 转到底板 +x，绕轴线四个滚转角各一个；ends[0] 记轴线：c = (0, y)、z = 高"""
    m0 = S._frame([float(q == k) for q in range(3)], 0, 1.0)
    out = []
    for q in range(4):
        m = m0
        for _ in range(q):
            m = (m[0], tuple(-x for x in m[2]), m[1])
        fb = [EC._face_box(f, m) for f in geom["faces"]]
        if any(b is None for b in fb):
            return []
        a = S._rot(m, p)
        cover = [A.Box(*(tuple(g(c[j] for c in w) for j in range(3)) for g in (min, max))) for b in geom["cover"]["boxes"] for w in [[S._rot(m, c) for c in b]]]
        out.append(EC.View(geom, m, (0.0, 0.0, 0.0), [EC.End((0.0, a[1]), 0.0, 0.0, a[2], (), (), (a[2], a[2]))], fb, cover))
    return out


def radii(v: EC.View) -> list[float]:
    """每个面离轴线最远多少（只会偏大）"""
    c, out = (v.ends[0].c[1], v.ends[0].z), []
    for i, f in enumerate(v.geom["faces"]):
        if _coaxial(v, i, c):
            out.append(f["radius_mm"])
        elif f["surface"] == "cylinder" and f.get("inner"):
            out.append(0.0)                                 # 孔壁、键槽的圆头：离轴线最远的点总在边上，边上的点归旁边的面算
        elif f["surface"] == "plane":
            out.append(max(math.dist(q[1:], c) for p in f["outline"] for q in [[a + b for a, b in zip(S._rot(v.m, p), v.off, strict=True)]]))
        else:
            (x0, y0, z0), (x1, y1, z1) = v.fb[i]
            if f["surface"] == "cone" and abs(abs(S._rot(v.m, f["axis_dir"])[0]) - 1) < 1e-6:
                a = S._rot(v.m, f["axis_point"])
                if math.dist((a[1] + v.off[1], a[2] + v.off[2]), c) < 0.02:         # 同轴的倒角、锥面：按锥角算
                    out.append(max(abs(x - a[0] - v.off[0]) for x in (x0, x1)) * math.tan(math.radians(f["half_angle_deg"])))
                    continue
            if f.get("surface_type") == "Toroid" and max(abs(c[0] - y0 - (y1 - c[0])), abs(c[1] - z0 - (z1 - c[1])), abs(y1 - y0 - (z1 - z0))) < 0.02:
                out.append((y1 - y0) / 2)                   # 台阶根部的整圈圆角：外包是以轴线为中心的正方形
                continue
            out.append(max(math.dist((y, z), c) for y in (y0, y1) for z in (z0, z1)))
    return out


def _own(v: EC.View) -> list[int]:
    return [i for i in range(len(v.geom["faces"])) if _coaxial(v, i, (v.ends[0].c[1], v.ends[0].z))]


def _hollow(v: EC.View, own: Sequence[int], a: float, b: float) -> float:
    """轴的 a–b 这一截里面，同轴孔的最大半径"""
    fs = v.geom["faces"]
    return max((fs[i]["radius_mm"] for i in own if fs[i].get("inner") and v.fb[i][0][0] < b - 0.05 and v.fb[i][1][0] > a + 0.05), default=0.0)


def segments(v: EC.View) -> list[Seg]:
    """同轴的外圆段：半径相同、接着的几块合起来"""
    fs, own = v.geom["faces"], _own(v)
    raw = sorted((round(fs[i]["radius_mm"], 3), v.fb[i][0][0], v.fb[i][1][0]) for i in own if fs[i].get("inner") is False)
    run: list[list[float]] = []
    for r, a, b in raw:
        if run and run[-1][0] == r and a <= run[-1][2] + 0.05:
            run[-1][2] = max(run[-1][2], b)
        else:
            run.append([r, a, b])
    return [Seg(a, b, r, 0.0) for r, a, b in run]


def seats(v: EC.View, rs: Sequence[float], L: float, w: float, n: int = 1) -> list[Seat]:
    """长 L 的 V 形块能放的位置：不碰更粗的地方，碰到外圆的长度够。压在接触段中间，宽 w 的压板会碰到旁边更粗的台阶就挪开。n = 2：并排两块压板"""
    out, gap, own, half = [], _p("edge_gap_mm"), _own(v), (w + TWIN_GAP_MM) / 2 if n == 2 else 0.0
    w += 2 * half
    for s in segments(v):
        mid = (s.x0 + s.x1) / 2
        big = [v.fb[i] for i, r in enumerate(rs) if r > s.r + 1e-3]
        if any(lo[0] < mid < hi[0] for lo, hi in big):
            continue
        a = max((hi[0] + gap for lo, hi in big if hi[0] <= mid), default=-math.inf) + L / 2
        b = min((lo[0] - gap for lo, hi in big if lo[0] >= mid), default=math.inf) - L / 2
        if a > b:
            continue
        for x in dict.fromkeys(round(min(max(q, a), b), 3) for q in (mid, s.x0 + L / 2, s.x1 - L / 2)):
            c0, c1 = max(s.x0, x - L / 2), min(s.x1, x + L / 2)
            if c1 - c0 >= _p("contact_min_mm") + 2 * half:
                m = min(max((c0 + c1) / 2, a - L / 2 + w / 2), b + L / 2 - w / 2)
                m = m if c0 + PRESS_IN_MM + half <= m <= c1 - PRESS_IN_MM - half else (c0 + c1) / 2
                out.append(Seat(replace(s, ri=_hollow(v, own, max(c0, m - w / 2), min(c1, m + w / 2))), x, c0, c1, m, half))
    return out


def touches(v: EC.View, s: Seat) -> bool:
    """三条接触线上都是完整的外圆面：没有键槽、孔、扁切进来。从轴心（空心的从内孔壁）到表面、整个接触长度都查：键槽宽，槽壁、槽底可能离表面上那一点都不近"""
    c, fs, own = (v.ends[0].c[1], v.ends[0].z), v.geom["faces"], set(_own(v))
    m, r = EC.CONTACT_MM, s.seg.r
    n = math.ceil((r - s.seg.ri) / m)
    rr = [r - (r - s.seg.ri) * q / n for q in range(n)]
    rays = [(c[0] + q * ny, c[1] + q * nz) for ny, nz in LINES for q in rr]
    for i, f in enumerate(fs):
        lo, hi = v.fb[i]
        if i in own or lo[0] >= s.c1 or hi[0] <= s.c0 or f["surface"] == "plane" and abs(abs(S._rot(v.m, f["normal"])[0]) - 1) < 1e-6:
            continue
        if any(lo[1] - m <= y <= hi[1] + m and lo[2] - m <= z <= hi[2] + m for y, z in rays):
            return False
    # 整段都有这个半径的外圆面：各面接起来盖住 c0–c1
    end = s.c0
    for a, b in sorted((v.fb[i][0][0], v.fb[i][1][0]) for i in own if fs[i].get("inner") is False and abs(fs[i]["radius_mm"] - r) < 0.01):
        if a <= end + 0.05:
            end = max(end, b)
    return end >= s.c1 - 0.05


def pairs(v: EC.View, rs: Sequence[float], L: float, w: float, cog: float, n: int = 1, ok=None) -> list[tuple[Seat, Seat]]:
    """两块 V 的位置：重心在中间、离得够远；厚实的先；轴绕自己转只靠摩擦，托的外圆越粗越止得住，所以粗的先，再离得远的先。
    同样两段外圆最多留 SAME 种"""
    span = max(b[1][0] for b in v.fb) - min(b[0][0] for b in v.fb)
    g, out = _p("cog_margin_mm"), []
    for a, b in itertools.combinations(sorted(seats(v, rs, L, w, n), key=lambda s: s.mid), 2):
        if a.mid + g <= cog <= b.mid - g and b.mid - a.mid >= _p("span_min_frac") * span and b.x - a.x >= L + 10.0 and (ok is None or ok(a, b)):
            out.append((a, b))
    out.sort(key=lambda q: (q[0].thin + q[1].thin, -round(q[0].seg.r + q[1].seg.r, 2), -round(q[1].mid - q[0].mid, 1), q[0].x, q[1].x))
    seen: dict = {}
    keep = []
    for q in out:
        key = tuple((s.seg.x0, s.seg.r) for s in q)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= SAME:
            keep.append(q)
    return keep


def _vee(t: EC.Try, v: EC.View, rs, name: str, s: Seat, plate, pl, length_d: float = 4.0) -> str | None:
    y, za = v.ends[0].c[1], v.ends[0].z
    D = round(2 * s.seg.r, 4)
    mk, u = F.v_block_side_flange(D, D, plate, None, za, True, length_d)
    if mk.comp is None:
        return mk.why
    boxes = tuple(A.Box((s.x - u.L / 2, y + a, 0.0), (s.x + u.L / 2, y + b, h)) for a, b, h in ((-u.ridge_half, u.ridge_half, u.H), (-u.W / 2, -u.ridge_half, u.tf), (u.ridge_half, u.W / 2, u.tf)))
    if any(rs[i] > s.seg.r + 1e-3 and all(lo[k] < b.hi[k] - A.TOL and hi[k] > b.lo[k] + A.TOL for k in range(3)) for b in boxes for i, (lo, hi) in enumerate(v.fb)):
        return f"{name} 碰到轴上更粗的地方"
    cid = mk.comp["id"]
    t.made[cid] = mk.comp
    t.pieces.append(S.Piece(name, cid, "v_block", "locate", tuple(EC._cell(pl, s.x, y + q) for q in (-u.half, u.half)), (s.x, y, 0.0), 0, boxes, name, True, mk.why))
    t.rows += [replace(r, element=cid, name=r.name if not k else f"{r.name}2", in_rank=not k) for k, m in enumerate(s.mids) for r in S.v_contacts(name, m, y, za, D)]
    t.steps.append(f"{name}：V 形块 {S.short(cid)}（要做），两颗螺钉装在底板上，托外圆 Ø{D:g}，槽底离底板 {u.tg:g} mm")
    t.geo.append(f"{name} 的 V 口与外圆 Ø{D:g}：只在两条线上碰，按几何保证，不按包络查；接触长 {s.c1 - s.c0:.4g} mm")
    return None


def _ends(v: EC.View, post: bool = False) -> list[tuple]:
    """挡块能顶的端面：[(点 (x, y), 顶的方向, 高度范围)]，零件两头的先。post：给定位柱用，只要轴线高度上有一小块平面，只看零件两头"""
    y0, za = v.ends[0].c[1], v.ends[0].z
    lo, hi = min(b[0][0] for b in v.fb), max(b[1][0] for b in v.fb)
    out = []
    for i, f in enumerate(v.geom["faces"]):
        n = S._rot(v.m, f["normal"]) if f["surface"] == "plane" else (0.0,)
        if abs(abs(n[0]) - 1) > 1e-6:
            continue
        x, poly = v.fb[i][0][0], S._face_poly(v.geom, i, v.m, v.off, 0)
        far = x - lo if n[0] < 0 else hi - x
        if post:
            dy = next((q for r in range(int(hi - lo) + 1) for q in (float(r), -float(r)) if S._inside((y0 + q, za), poly, POST_EDGE_MM)), None)
            if far < EC.ON_MM and dy is not None:
                out.append((0.0, abs(dy), (x, y0 + dy), (-round(n[0]), 0), (za, za)))
            continue
        for dy in OFFS:
            zs = [za + k for k in range(-60, 61) if S._inside((y0 + dy, za + k), poly, STOP_EDGE_MM)]
            for _g, w in itertools.groupby(enumerate(zs), lambda q: q[1] - q[0]):
                r = [q[1] for q in w]
                out.append((round(far, 3), abs(dy), (x, y0 + dy), (-round(n[0]), 0), (r[0] - STOP_EDGE_MM, r[-1] + STOP_EDGE_MM)))
    return [q[2:] for q in sorted(out, key=lambda q: (q[0], q[1], q[2]))][:24]


def _faces(v: EC.View, cache_: dict) -> list[tuple]:
    """端面：可调挡块能顶的先，再是定位柱能靠的，末位记是哪种。换高低、左右挪只差一个平移，同一个滚转角只查一遍"""
    key, (ox, oy, oz) = ("ends", v.m), v.off
    if key not in cache_:
        cache_[key] = [((at[0] - ox, at[1] - oy), tw, (zr[0] - oz, zr[1] - oz), post) for post in (False, True) for at, tw, zr in _ends(v, post)]
    return [((at[0] + ox, at[1] + oy), tw, (zr[0] + oz, zr[1] + oz), post) for at, tw, zr, post in cache_[key]]


def _post(t: EC.Try, v: EC.View, at, tw, plate, pl) -> str | None:
    """端面太小、可调挡块的顶丝顶不上：立一根侧定位柱，端面靠在柱的外圆上（同 ADR-0260 S24 的侧定位柱）"""
    za = v.ends[0].z
    mk, D, H = EP.side_post(za, plate)
    if mk.comp is None:
        return mk.why
    c = (at[0] - tw[0] * D / 2, at[1])
    boxes = EC._round_boxes(*c, D / 2, 0.0, H)
    if any(EC._hits(v, b) for b in boxes):
        return "端面定位柱碰到零件"
    cid = mk.comp["id"]
    t.made[cid] = mk.comp
    t.pieces.append(S.Piece("端面定位柱", cid, "stop", "locate", (EC._cell(pl, *c),), (*c, 0.0), 0, boxes, "端面定位柱", True, mk.why))
    t.rows.append(M.Row("端面定位柱", "locate", M.contact_of("stop"), (*at, za), (float(tw[0]), 0.0, 0.0), cid, "stop", True, True))
    t.steps.append(f"端面定位柱 {S.short(cid)}（要做）：定位段插进底板的定位孔，拧紧，轴的端面靠在它的外圆上")
    return None


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    how, rs, (a, b), riser, length_d = kind
    t, y, za = EC.Try(), v.ends[0].c[1], v.ends[0].z
    for name, s in (("V1", a), ("V2", b)):
        if w := {"HS": _half, "CL": _clasp}.get(how, _vee)(t, v, rs, name, s, plate, pl, length_d):
            return w
    d = F._plate_thread(plate)[2]
    vb, w = [q for p in t.pieces for q in p.boxes], "零件上没有够大的端面让挡块顶"
    for at, tw, zr, post in _faces(v, cache_):
        t2 = EC.Try(list(t.pieces), list(t.rows), dict(t.made), list(t.steps), list(t.geo), list(t.caps))
        zb = 0.0 if riser is None else float(riser["params"]["height_mm"]["value"])
        if post:
            if (w2 := _post(t2, v, at, tw, plate, pl)) is not None:
                w = w2
                continue
        elif (w2 := EC._stop(t2, v, at, tw, None, zr, stops, pl, plate, zb, riser, "端面挡块", "挡块", "顶住端面", "放轴以前不用退")) is not None:
            w = w2
            continue
        if any(A._overlap(p, q) for x in t2.pieces[2:] for p in x.boxes for q in vb):
            w = "端面挡块碰到 V 形块"
            continue
        ha, hb = ([pl.hole(*h) for x in ps for h in x.holes] for ps in (t2.pieces[:2], t2.pieces[2:]))
        if any(math.dist(p, q) < 2 * d - 1e-6 for p in ha for q in hb):        # 开孔表：孔边相距不小于 1d
            w = "端面挡块的螺钉孔离 V 形块的螺钉孔太近"
            continue
        if how == "CL":
            t2.pieces += [q[0] for q in t2.caps]
            t2.rows += [r for q in t2.caps for r in q[1]]
            return t2, []
        up = 0.0
        if how == "HS":
            up = _saddles(t2, v, rs, [(m, s) for s in (a, b) for m in s.mids], STRAP_W_MM.get(d, 60.0), plate)
            if isinstance(up, str):
                return up
        press = [(m, y, za + s.seg.r + up, None, (0.0, -1.0 if k else 1.0)) for s in (a, b) for k, m in enumerate(s.mids)]
        st = EC._straps(t2, v, press, pool, plate, pl, cache_, (float(F.DRILL_LENGTHS[-1]), float(F.DRILL_WIDTHS[-1])))
        if not isinstance(st, str):
            return t2, [(ps, sm, bs, (p[0], p[1], p[2] - up), hs) for ps, sm, bs, p, hs in st]      # 零件上的压紧点在压瓦下面
        w = st
    return w


def _shift(s: Seat, dx: float) -> Seat:
    g = s.seg
    return Seat(Seg(g.x0 + dx, g.x1 + dx, g.r, g.ri), s.x + dx, s.c0 + dx, s.c1 + dx, s.mid + dx, s.half, s.arc, s.stud)


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None, firm=None) -> S.Placement:
    """按模板放件，参数同 endcyl.place。先试 M12 的底板再试 M16；倍数到了 need 就停，都不到取最大的。firm：抱紧座查圆弧上有没有料"""
    half, hug = fid.startswith("cradle-"), fid.startswith("clasp-")
    out, ent = S.Placement(fid), next(e for e in (M.cradle_table() if half else M.clasp_table() if hug else table())["entries"] if e["id"] == fid)
    if hug and firm is None:
        out.why.append("没给零件实体，圆弧上有没有料查不了")
        return out
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm"):
        out.why.append(F4.NO_COG)
        return out
    pool, why, best, tried = S._pool(comps, cands), [], None, 0
    stops = S._stops(pool, stock)
    lying = [(k, p, vs, radii(vs[0])) for k, p in axes(geom) if (vs := views(geom, k, p))]
    dia = lambda p: F._plate_thread(p)[2]
    drilled = sorted((p for p in plates if F.is_drilled(p)), key=lambda p: (dia(p) < 12, dia(p)))       # 小件的 M8 放最后
    for (length_d, ns), first in itertools.product([(a, 1) for a, _ in SHAPES] if hug else SHAPES, drilled):
        d = dia(first)
        plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
        pl, L = A.plate_info(plate), float(EP._ceil5(length_d * d))
        cache_: dict = {"force_need_n": strap_force_n, "series": series}
        for k, p, vs, rs in lying:
            n = 0
            for a, b in pairs(vs[0], rs, L, 2.0 if hug else STRAP_W_MM.get(d, 60.0), S._rot(vs[0].m, geom["centroid_mm"])[0], ns, (lambda a, b, v=vs[0], L=L: _open(v, a, b, L)) if hug else None):
                if n >= (_p("layout_try") if length_d == SHAPES[0][0] else TWIN_TRY):
                    break
                if hug:                                         # 四个滚转角里挑圆弧碰得最全的
                    arcs = [(min(q), -i, q) for i, v in enumerate(vs) for q in [(_arc(v, a, firm), _arc(v, b, firm))]]
                    low_, i, q = max(arcs)
                    v0 = vs[-i] if low_ >= _c("arc_min_share") else None
                    a, b = replace(a, arc=round(q[0], 3)), replace(b, arc=round(q[1], 3))
                else:
                    v0 = next((v for v in vs if touches(v, a) and touches(v, b)), None)
                if v0 is None:
                    why.append("四个滚转角都有键槽、孔或扁落在 V 形块或压板碰的线上")
                    continue
                n += 1
                for ds in _c_list("studs") if hug else (0,):            # 抱紧座：螺柱从细到粗，够用就停
                    if hug:
                        a, b = replace(a, stud=ds), replace(b, stud=ds)
                    u = [] if half or hug else [F.v_block_side_flange(2 * s.seg.r, 2 * s.seg.r, plate, length_d=length_d) for s in (a, b)]
                    if bad := next((mk.why for mk, w in u if w is None), None):
                        why.append(bad)
                        continue
                    need_z = [EP.seat_axis_min(2 * s.seg.r, plate, _seat("floor_mm")) for s in (a, b)] if half else [EP.seat_flange(d) + s.seg.r for s in (a, b)] if hug else [w.tf + s.seg.r * math.sqrt(2) for (_mk, w), s in zip(u, (a, b), strict=True)]
                    drop = v0.ends[0].z - min(q[0][2] for q in v0.fb)
                    low = EP._ceil5(max(drop + _p("clear_mm"), *need_z))
                    lo, hi = min(q[0][0] for q in v0.fb), max(q[1][0] for q in v0.fb)
                    dx = -(lo + hi) / 2
                    got: S.Placement | str = "放不下"
                    risers = [None, *(r.comp for h in range(int(F.riser_min_height(d)), int(F.RISER_H_MAX_MM) + 1, 10) if (r := F.riser_block_rear(float(h), plate)).comp is not None)]
                    for riser, up in itertools.product(risers, LIFTS):
                        za = low + up
                        v = EC.moved(v0, (dx, -v0.ends[0].c[1], za - v0.ends[0].z))
                        got = EC._finish(fid, ("CL" if hug else "HS" if half else "AX", rs, (_shift(a, dx), _shift(b, dx)), riser, length_d), v, [(v.ends[0], None)], plate, pool, stops, 0.0, cache_, _build, CLASP_WORDS if hug else CRADLE_WORDS if half else WORDS, pl)
                        if not isinstance(got, str) or "挡块" not in got:           # 只有挡块够不着时，抬高才有用
                            break
                    tried += 1
                    if isinstance(got, str):
                        why.append(got)
                        continue
                    _dress(got, geom, k, p, a, b)
                    if hug:
                        open_ = S.open_span(*max(((s_.x0 + dx, s_.x1 + dx) for s_ in segments(v0) if s_.r >= max(q.r for q in segments(v0)) - 1e-3), key=lambda q: q[1] - q[0]), _shade(_shift(a, dx), _shift(b, dx), L))
                        if open_:
                            got.notes.append(f"最粗的外圆露出 {open_[1] - open_[0]:.3g} mm 长：两边是上盖，刀径不能比它大；载荷仍按示意刀径算")
                        got.shade = [(x.boxes[0].lo[0] - 2.0, x.boxes[0].hi[0] + 2.0) for x in got.pieces if x.role == "clamp"]
                    if hug:
                        _tighten(got, [(x, [r for r in got.system.rows if r.role == "clamp" and r.name.startswith(x.name)], s) for x, s in zip([x for x in got.pieces if x.role == "clamp"], (a, b), strict=True)])
                    s = hold(got) if hold else None
                    if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                        best = (s, got)
                    if hold is None or need is not None and s is not None and s >= need * (_c("stud_spare") if hug else 1.0):
                        break
                if best is not None and (hold is None or need is not None and (best[0] or 0.0) >= need):
                    break
            if best is not None and (hold is None or need is not None and (best[0] or 0.0) >= need):
                break
        else:
            continue
        break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["没有两段够长、离得够远、重心在中间的外圆给抱紧座抱，又让最粗的那段露出来给刀切" if hug else "没有两段够长、离得够远、重心在中间的外圆，两块 V 形块放不下"]
        return out
    best[1].notes += [f"横放的轴的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
    return best[1]


def _dress(p: S.Placement, geom: Mapping, k: int, at, a: Seat, b: Seat) -> None:
    """补上横放的轴线、剖面（示意载荷放在最高那段外圆的顶上）、空心段的说明"""
    r = next(q for q in p.system.rows if q.name == "V1-a")
    mate = next(q for q in p.system.rows if q.name == "V1-b")
    za = r.point[2] + a.seg.r * r.normal[2]
    p.axis = ((0.0, (r.point[1] + mate.point[1]) / 2, za), (1.0, 0.0, 0.0))
    ax = tuple(float(q == k) for q in range(3))
    p.part_segs = S._part_boxes(S.slabs(geom, at, ax), p.rotation, p.offset, at, ax, p.part_boxes[0])
    for name, s in (("V1", a), ("V2", b)):
        if s.seg.ri > 0:
            p.notes.append(f"{name} 托的外圆 Ø{2 * s.seg.r:g} 是空心的，壁厚 {s.seg.r - s.seg.ri:.3g} mm：压板压下去会不会变形，这里没有算")


__all__ = ["axes", "pairs", "place", "segments", "table", "touches", "views"]

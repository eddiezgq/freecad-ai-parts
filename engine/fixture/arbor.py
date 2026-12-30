"""齿轮、环、盘用心轴和端面垫圈压紧的直接模板（ADR-0260 S35，规则表 scheme-arbor）：法兰托端面，心轴定心，
中间一根螺柱穿过孔，垫圈、螺母从上面压住孔口一圈。压板没地方压、外面是齿的也能用。

哪里碰得到料按零件真实实体查。绕孔转动不定位，靠压紧的摩擦防转。前提（模型里看不出来，由人确认）：中心孔是加工过的精孔、两端面平行。
确定性，纯函数。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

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

table = M.arbor_table
WORDS = ("零件端面朝下，中心孔套上心轴，落到法兰上", "")
UP, DOWN = (0.0, 0.0, 1.0), (0.0, 0.0, -1.0)
WALL_MM = 3.0                                   # 心轴中间打通孔以后至少剩多厚的壁
APART = 1.2                                     # 三根螺柱离中心至少几倍螺纹直径（相邻两根相距 2d 以上）
TRY = 4                                         # 垫圈的半径最多试几种


def _p(name: str):
    return table()["params"][name]["value"]


@dataclass(frozen=True)
class Lay:
    """一种压法：孔、托的一圈、压的一圈"""

    n: int                                      # 几根螺柱：1 根在中间，或者 3 根均布
    c: tuple[float, float]
    r: float                                    # 孔半径
    into: float                                 # 心轴伸进多深
    zt: float                                   # 压在多高的面上
    rf: float
    on_f: tuple[tuple[float, float], ...]       # 法兰碰到的点
    rw: float
    on_w: tuple[tuple[float, float], ...]


def flange_bolt(at: float, d: int) -> float:
    """装底板的两颗螺钉离中心多远"""
    return float(EP._ceil5(at + 2.5 * d))


def foot(rb: float, at: float, d: int) -> float | None:
    """法兰半径 rb 放不下两颗螺钉时，下面加一圈底脚的半径；放得下返回 None"""
    r = flange_bolt(at, d) + F.SHCS_HEAD_MM[d][0] / 2 + 3.0
    return r if r > rb else None


def _ring(v: EC.View, firm, c, r: float, z: float, n) -> tuple[tuple[float, float], ...]:
    """半径 r 的一圈上真正碰得到料的点"""
    k = int(_p("ring_points"))
    q = [(c[0] + r * math.cos(2 * math.pi * i / k), c[1] + r * math.sin(2 * math.pi * i / k)) for i in range(k)]
    return tuple(p for p in q if firm.touch(v, (*p, z), n))


class Column:
    """绕孔中心一圈圈竖线上的实体，算过的记住"""

    def __init__(self, v: EC.View, firm, c):
        self.v, self.firm, self.c, self.up, self.got = v, firm, c, [v.m[2][k] for k in range(3)], {}

    def solid(self, r: float, z0: float, z1: float) -> bool:
        """圆柱（半径 r，z0 到 z1）里有没有零件的实体：从外往里每隔一档半径查一圈"""
        q = r
        while q > 0:
            for k in range(24):
                if (key := (round(q, 3), k)) not in self.got:
                    g = 2 * math.pi * k / 24
                    self.got[key] = self.firm.chords(self.firm._back(self.v, (self.c[0] + q * math.cos(g), self.c[1] + q * math.sin(g), 0.0)), self.up)
                if any(b > z0 and a < z1 for a, b in self.got[key]):
                    return True
            q -= _p("step_mm")
        return False


def studs(r: float, d: int, n: int) -> float | None:
    """半径 r 的孔里 n 根 M d 螺柱离中心多远；放不下返回 None"""
    out = r - WALL_MM - (d + _p("hole_over_stud_mm")) / 2
    if n == 1:
        return 0.0 if out >= 0 else None
    return round(out, 2) if out >= APART * d else None


def bores(v: EC.View) -> list[tuple[tuple[float, float], float, float]]:
    """中间的竖孔 [(圆心, 半径, 孔壁上端的高)]：孔壁从托的那一层开始（可以有倒角），粗的先"""
    e, by = v.ends[0], {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "cylinder" and f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            c = (round(a[0] + v.off[0], 2), round(a[1] + v.off[1], 2))
            if math.dist(c, e.c) <= _p("hole_center_max_mm") and 2 * f["radius_mm"] <= _p("hole_d_max_mm"):
                by.setdefault((c, round(f["radius_mm"], 3)), []).append(i)
    out = [(c, r, max(v.fb[i][1][2] for i in idx)) for (c, r), idx in by.items() if abs(min(v.fb[i][0][2] for i in idx) - e.z) <= 3.0]
    return sorted(out, key=lambda q: -q[1])


def _spread(got: list, n: int) -> list:
    """从头到尾匀着挑 n 个"""
    return got if len(got) <= n else [got[round(k * (len(got) - 1) / (n - 1))] for k in range(n)]


def _wide(on: Sequence[tuple[float, float]], c) -> bool:
    """这几个点围得住重心"""
    n, m = len(on), _p("cog_margin_mm")
    return n >= _p("ring_min") and any(PN._margin((on[i], on[j], on[k]), c) >= m for i in range(n) for j in range(i + 1, n) for k in range(j + 1, n))


def lays(v: EC.View, firm, d: int, n: int, why: list[str]) -> Iterator[Lay]:
    """螺纹 M d、n 根螺柱时这个方向的各种压法：垫圈小的先（少占顶面）；法兰先试正对着垫圈的一圈（力一路直下，零件不弯），再试最大的（托得稳）"""
    e, edge, step = v.ends[0], _p("edge_mm"), _p("step_mm")
    far, high = max(max(abs(b[k][j] - e.c[j]) for k in (0, 1)) for b in v.fb for j in (0, 1)), max(b[1][2] for b in v.fb)
    tops: dict[float, float] = {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "plane" and v.up(i) > 1 - 1e-6:
            tops[round(v.z(i), 3)] = tops.get(round(v.z(i), 3), 0.0) + f["area_mm2"]
    for c, r, z1 in bores(v):
        if (at := studs(r, d, n)) is None:
            why.append(f"中间的孔 Ø{2 * r:.4g} 太细，穿不下 {n} 根 M{d} 的螺柱和心轴")
            continue
        col = Column(v, firm, c)
        if col.solid(at + d / 2 + 0.5, min(b[0][2] for b in v.fb) - 1.0, high + 1.0):
            why.append("中间的孔没有打通，螺柱穿不过去")
            continue
        rs = [r + edge + k * step for k in range(int((far * 1.5 - r) / step) + 1)]
        low = [(q, on) for q in reversed(rs) if _wide(on := _ring(v, firm, c, q, e.z, UP), e.c) and not col.solid(q + edge, -1e4, e.z - 0.1)]
        if not low:
            why.append("孔口四周的端面托不稳：碰得到的地方少，或者下面有零件伸出来")
            continue
        for zt in sorted((z for z in tops if z > e.z + 2.0), reverse=True):
            up = [(q, on) for q in rs if len(on := _ring(v, firm, c, q, zt, DOWN)) >= _p("ring_min")
                  and math.pi * ((q + edge) ** 2 - r * r) <= _p("washer_max_share") * tops[zt] and not col.solid(q + edge, zt + 0.1, high + 1.0)]
            if not up:
                why.append("孔口上面没有一圈平的地方给垫圈压，或者垫圈要把顶面盖掉大半")
                continue
            into = min((z1 - e.z) * 0.7, zt - e.z - 1.0)
            if into < 2.0 or col.solid(r - 0.1, e.z - 1.0, e.z + into):
                why.append("孔里有台阶挡着，心轴伸不进去")
                continue
            for q, on in _spread(up, TRY):
                near = min(low, key=lambda x: abs(x[0] - q))
                for w, of in dict.fromkeys([near, low[0]]):
                    yield Lay(n, c, r, into, zt, w, of, q, on)
            break


def _thick(force: float, r0: float, r1: float) -> float:
    """悬臂的环：力压在半径 r1 的一圈，根在螺母外圈 r0，每单位周长的弯矩 F(r1 - r0)/(2π·r0)，要多厚"""
    return math.sqrt(6 * force * max(r1 - r0, 0.0) / (2 * math.pi * r0) / _p("allow_mpa"))


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    q, base = kind
    t, d, edge = EC.Try(), F._plate_thread(plate)[2], _p("edge_mm")
    x, y = q.c
    top = F.screw_preload(F.strap_torque(d, d + 2.0)[0], d, F.ISO261_COARSE[d], F._strap_value("strap_bolt_tension", "μmin"), (d + 2.0) / 2.0)[0]
    at = studs(q.r, d, q.n)
    rn, rb = at + F.SHCS_HEAD_MM[d][0] / 2, q.rf + edge
    bolt, ft = flange_bolt(at, d), foot(rb, at, d)
    mk = EP.arbor(2 * q.r, q.into, base, rb, bolt, plate, q.n, at, ft)
    wt = float(EP._ceil5(max(_thick(q.n * top, rn, q.rw), 0.6 * d)))
    ew = EP.end_washer(q.rw + edge, 2 * q.r, wt, plate, q.n, at)
    cid, wid = mk.comp["id"], ew.comp["id"]
    t.made |= {cid: mk.comp, wid: ew.comp}
    holes = [*((x + a, y + b) for a, b in EP.stud_holes(q.n, at)), (x, y - bolt), (x, y + bolt)]
    t.pieces += [S.Piece("心轴", cid, "locating_pin_round", "locate", tuple(EC._cell(pl, *h) for h in holes), (x, y, 0.0), 0,
                         (*(EC._round_boxes(x, y, ft, 0.0, EP.seat_flange(d)) if ft else ()), *EC._round_boxes(x, y, rb, 0.0, base), A.Box((x - q.r, y - q.r, base), (x + q.r, y + q.r, base + q.into))), "心轴", True, mk.why),
                 S.Piece("垫圈", wid, "clamp_strap", "clamp", (), (x, y, q.zt), 0,
                         (*EC._round_boxes(x, y, q.rw + edge, q.zt, q.zt + wt), A.Box((x - rn, y - rn, q.zt + wt), (x + rn, y + rn, q.zt + wt + 1.5 * d))), "垫圈", True, ew.why)]
    t.rows += [M.Row(f"法兰-{k + 1}", "support", "point", (*p, base), UP, cid, "locating_pin_round", True, True) for k, p in enumerate(q.on_f)]
    t.rows += [M.Row(f"心轴-{k + 1}", "locate", M.contact_of("locating_pin_round"), (x, y, base + q.into / 2), n, cid, "locating_pin_round", True, False)
               for k, n in enumerate(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)))]
    t.rows += [M.Row(f"垫圈-{k + 1}", "clamp", M.contact_of("clamp_strap"), (*p, q.zt), DOWN, wid, "clamp_strap", False, True) for k, p in enumerate(q.on_w)]
    t.steps.append(f"心轴 {S.short(cid)}（要做）：法兰坐在底板上，两颗螺钉拧紧，"
                   f"，{q.n} 根 M{d} 螺柱从心轴里穿过去拧进底板")
    t.geo.append(f"心轴与零件的中心孔 Ø{2 * q.r:g}：名义相等，配合出图定；伸进孔 {q.into:.3g} mm，不按包络查；法兰、垫圈和零件别的地方按真实形状查过，不碰")
    return t, []


def _tighten(p: S.Placement, q: Lay, d: int) -> None:
    """螺母拧到规定力矩：每个接触点的力"""
    piece, n, torque = next(x for x in p.pieces if x.role == "clamp"), len(q.on_w), F.strap_torque(d, d + 2.0)[0]
    p.straps[piece.comp_id] = {"d": d, "bolts": q.n, "torque": torque, "max": torque, "points": n, "lean": 0.0}
    f = CR.press_min(p.straps[piece.comp_id])
    p.clamp_force_n = [f] * n
    p.clamp_force = [f"垫圈：{q.n} 个 M{d} 螺母各拧 {torque:g} N·m，每个接触点至少 {f:.0f} N"] * n
    p.steps.append(f"垫圈（{S.short(piece.comp_id)}，要做）套上螺柱压住孔口一圈，{q.n} 个螺母{'交替' if q.n > 1 else ''}拧到 {torque:g} N·m")
    p.notes.append("螺母、垫圈占着顶面中间，那一块这次装夹铣不到")


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None, firm=None) -> S.Placement:
    """按模板放件，参数同 site.place。螺纹从细到粗；倍数到了 need 就停，都不到取最大的"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm") or firm is None:
        out.why.append(F4.NO_COG if firm else "没给零件实体，端面碰不碰得到查不了")
        return out
    why, best, tried = [], None, 0
    good = lambda: best is not None and (hold is None or need is not None and (best[0] or 0.0) >= need)
    for n, first in itertools.product((1, 3), sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2])):
        if good():
            break
        d = F._plate_thread(first)[2]
        plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
        i = A.plate_info(plate)
        pl = replace(i, W=i.L, y0=i.x0, ny=i.nx, py=i.px)
        for v0 in BO.views(geom):
            if good():
                break
            hang = v0.ends[0].z - min(b[0][2] for b in v0.fb)
            for q in lays(v0, firm, d, n, why):
                under = EP.seat_flange(d) if foot(q.rf + _p("edge_mm"), studs(q.r, d, n), d) else 0.0          # 底脚上面还要让开零件垂下来的部分
                base = next((float(b) for b in _p("base_mm") if b >= hang + under + 2.0), None)
                if base is None:
                    why.append(f"托的那一层下面还垂着 {hang:.4g} mm，法兰不够高")
                    continue
                m = (-q.c[0], -q.c[1], base - v0.ends[0].z)
                on = [tuple((p[0] + m[0], p[1] + m[1]) for p in ps) for ps in (q.on_f, q.on_w)]
                w, v = replace(q, c=(0.0, 0.0), zt=q.zt + m[2], on_f=on[0], on_w=on[1]), EC.moved(v0, m)
                got = EC._finish(fid, (w, base), v, [(replace(v.ends[0], c=(0.0, 0.0)), None)], plate, {}, None, 0.0, {}, _build, WORDS, pl)
                tried += 1
                if isinstance(got, str):
                    why.append(got)
                    continue
                _tighten(got, w, d)
                at = next(x for x in got.pieces if x.role == "clamp").origin
                got.lid = (at[0], at[1], w.rw + _p("edge_mm"))
                if len(S.top_spots(geom, got)[0]) < 4:
                    why.append("垫圈盖到了最高那个面的边上，刀没地方切")
                    continue
                s = hold(got) if hold else None
                if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                    best = (s, got)
                if good():
                    break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["中间没有从端面通到底的孔，心轴穿不过去"]
        return out
    best[1].notes += [f"心轴的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
    return best[1]


__all__ = ["Lay", "bores", "flange_bolt", "foot", "lays", "place", "studs", "table"]

"""压板会不会把零件压坏（ADR-0260 S23，规则表 fixture-crush）。纯函数：不联网、不起求解器。

夹得住看压板力的下限（摩擦大时），压不坏看上限（摩擦小时）；两头之间有合适的拧紧力矩才算过关。这里做四件事：
压板力的上限、几何上能不能直接过、有限元算例怎么搭、从应力得出力矩的上下限。求解在 analysis/fea/fixture_crush.py。
"""

from __future__ import annotations

import itertools
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from functools import cache
from pathlib import Path

from engine.fixture import family as F
from engine.fixture import matrices as M

RULES = Path(__file__).resolve().parents[2] / "schema" / "rules" / "fixture-crush.json"
TOUCH_MM = 0.2              # 压点离面的高低差多少以内算碰到
UP = 0.2                    # 接触点的反力方向和压紧方向相反的程度至少多少才承力；侧面的定位点只夹紧时不受力，不放进算例


@cache
def table() -> dict:
    return json.loads(RULES.read_text(encoding="utf-8"))


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


def press_max(setting: Mapping) -> float:
    """系列压板按记下的调法（run.straps），额定力矩、摩擦取下端时压在零件上的力：同 family.strap_force_max。平口钳是每个接触点分到的力"""
    if setting.get("vise") or setting.get("chuck"):
        return _handle(setting) * _handle_share(setting, "force_high") / int(setting["points"])
    if setting.get("bolts"):
        return _bolted(setting, "strap_bolt_tension", "μmin", setting["arm"][0] if "arm" in setting else (int(setting["d"]) + 2.0) / 2.0) / math.cos(math.radians(float(setting["lean"])))      # 两条线斜着顶，每条的力比垂直分量大；算夹得住时不要这点好处
    d = int(re.search(r"css-m(\d+)", setting["body"])[1])
    fm, _ = F.screw_preload(float(setting["torque"]), d, F.ISO261_COARSE[d], F._strap_value("strap_bolt_tension", "μmin"), (d + 2.0) / 2.0)
    b = float(setting["b"]) + F.heel_dk(int(setting["heel"])) / 2.0
    return fm * b / (float(setting["a"]) - F.LAND_MM[d] / 2.0 + b)


def press_min(setting: Mapping) -> float:
    """平口钳、卡盘、抱紧座、心轴每个接触点至少分到的力（算夹得住用）"""
    if setting.get("bolts"):
        return _bolted(setting, "strap_clamp_force", "μG", setting["arm"][1] if "arm" in setting else _nut(int(setting["d"])))
    return _handle(setting) * _handle_share(setting, "force_low") / int(setting["points"])


def _nut(d: int) -> float:
    """螺母压在盖上的半径，按同规格内六角螺钉头。M6 没进尺寸表，按 ISO 4032 对边 10 mm"""
    return F.SHCS_HEAD_MM[d][0] / 2.0 if d in F.SHCS_HEAD_MM else 5.0


def _bolted(setting: Mapping, rule: str, mu: str, r_mm: float) -> float:
    """抱紧座、心轴（ADR-0260 S35）：几根螺柱直接拉，没有杠杆，分到每个接触点的力"""
    d = int(setting["d"])
    fm, _ = F.screw_preload(float(setting["torque"]), d, setting.get("pitch") or F.ISO261_COARSE[d], F._strap_value(rule, mu), r_mm)
    return fm * int(setting["bolts"]) / int(setting["points"])


def _handle(setting: Mapping) -> float:
    """手柄拧到记下的力矩时的夹紧力：平口钳查表，卡盘一个爪的力按力矩成比例"""
    if setting.get("chuck"):
        return float(setting["force_n"]) * float(setting["torque"]) / float(setting["max"])
    return vise_force(float(setting["torque"]))


def _handle_share(setting: Mapping, name: str) -> float:
    if setting.get("round"):                               # 弹簧夹头、胀套心轴：上下限按说明书（ADR-0260 S39）
        name = {"force_low": "round_low", "force_high": "round_high"}[name]
    return float((M.chuck_table() if setting.get("chuck") else M.vise_table())["params"][name]["value"])


def _vise(name: str):
    return M.vise_table()["params"][name]["value"]


def vise_force(torque: float) -> float:
    """平口钳手柄拧到这个力矩时的夹紧力（说明书的表，两档之间按直线取；比最低一档还小的按过原点的直线）"""
    pts = [(0.0, 0.0), *_vise("force_curve")]
    for (a, fa), (b, fb) in itertools.pairwise(pts):
        if torque <= b + 1e-9:
            return fa + (fb - fa) * (torque - a) / (b - a)
    return float(pts[-1][1])


def vise_torque(share: float, torque: float) -> float:
    """夹紧力要降到力矩 torque 时的 share 倍，手柄拧到多少"""
    f, pts = share * vise_force(torque), [(0.0, 0.0), *_vise("force_curve")]
    for (a, fa), (b, fb) in itertools.pairwise(pts):
        if f <= fb + 1e-9:
            return a + (b - a) * (f - fa) / (fb - fa)
    return float(pts[-1][0])


def forces(contacts: Sequence[Mapping], straps: Mapping) -> tuple[list[float], str | None]:
    """每个压紧点的力上限；有一个没数据就给原因"""
    out = []
    for c in contacts:
        if c["role"] == "clamp":
            s = straps.get(c.get("element"))
            if s is None:
                return [], f"{c['name']} 不是系列压板，压力上限没有数据"
            out.append(press_max(s))
    return out, None if out else "一块压板都没有"


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class Skew(Exception):
    """压在外圆上，但轴线不沿零件坐标轴：接触多长量不准"""


def _barrel(c: Mapping, geom: Mapping) -> tuple[float, list[float], list[float], float, float] | None:
    """接触点 c 落在哪段外圆上、是不是顺着半径压的：(半径, 轴上一点, 轴向, 这段外圆在轴上的起止)；不是返回 None。轴线斜的抛 Skew"""
    p = c["point_mm"]
    got = None
    for f in geom["faces"]:
        if f["surface"] != "cylinder" or f.get("inner") or not f.get("bbox_mm"):
            continue
        a, q = f["axis_dir"], f["axis_point"]
        d = [x - y for x, y in zip(p, q, strict=True)]
        t = _dot(d, a)
        if abs(math.dist(d, [t * x for x in a]) - f["radius_mm"]) > 0.05 or abs(_dot(c["normal"], a)) > 1e-3:
            continue
        k = max(range(3), key=lambda i: abs(a[i]))             # 轴向顺着坐标轴的才量得准起止
        if abs(a[k]) < 1 - 1e-6:
            if all(f["bbox_mm"][0][i] - 0.05 <= p[i] <= f["bbox_mm"][1][i] + 0.05 for i in range(3)):
                raise Skew
            continue
        lo, hi = sorted((f["bbox_mm"][j][k] - q[k]) / a[k] for j in (0, 1))
        if lo - 0.05 <= t <= hi + 0.05:
            got = (f["radius_mm"], q, a, min(lo, got[3]), max(hi, got[4])) if got and got[2] == a and got[1] == q else got or (f["radius_mm"], q, a, lo, hi)
    return got


def hertz(q: float, r1: float, r2: float | None, e1: float, nu1: float, e2: float, nu2: float) -> float:
    """线接触的最大压强：q 每毫米的力，r1 圆柱半径，r2 凹槽半径（None：平面）"""
    es = 1.0 / ((1 - nu1**2) / e1 + (1 - nu2**2) / e2)
    k = 1.0 / r1 - (1.0 / r2 if r2 else 0.0)
    return math.sqrt(q * es * k / math.pi)


STEEL = (206000.0, 0.3)             # 元件都是钢


def dents(contacts: Sequence[Mapping], press: Sequence[float], sch: Mapping, geom: Mapping, e_mpa: float, nu: float) -> tuple[list[tuple[str, float]], str | None]:
    """压在外圆上的每一处的最大接触压强 [(哪里, MPa)]（规则表 fixture-crush 的 dent）。sch：方案的摆放（rotation、offset、pieces）。
    压板压的都是平面返回空；压在外圆上却量不出接触多长的给原因"""
    m, off, out, gap = sch.get("rotation"), sch.get("offset"), [], _p("seat_gap_mm") / 2
    cl = [c for c in contacts if c["role"] == "clamp"]
    try:
        on = [(c, f, b, seats_) for c, f in zip(cl, press, strict=True) for b in [_barrel(c, geom)] for seats_ in [_under(c, b, contacts, geom)] if b or seats_]
    except Skew:
        return [], "压在外圆上，可是轴线不沿零件坐标轴，接触多长量不准"
    if not on:
        return [], None
    if not m or not sch.get("pieces"):
        return [], "压板压在外圆上，记录里没有件的位置，接触多长量不出来"
    pcs = {p["name"]: p for p in sch["pieces"]}

    def along(piece: Mapping, b) -> tuple[float, float]:       # 件和这段外圆在轴向上都占到的那一截
        ax = [sum(m[r][k] * b[2][k] for k in range(3)) for r in range(3)]
        q = [sum(m[r][k] * b[1][k] for k in range(3)) + off[r] for r in range(3)]
        k = max(range(3), key=lambda i: abs(ax[i]))
        ts = [(x[k] - q[k]) / ax[k] for bx in piece["boxes"] for x in bx]
        return max(min(ts), b[3]), min(max(ts), b[4])
    seats: dict[str, list] = {}
    for c, f, b, under in on:
        if b is None:                                       # 压板压在平面上，下面还是 V 形块托着外圆
            seats.setdefault(under[0][0]["name"].split("-")[0], []).append((f, under[0][1], -_dot(under[0][0]["normal"], c["normal"])))
            continue
        pad = pcs.get(f"{c['name']} 压瓦")
        s0, s1 = along(pcs[c["name"]], b)
        if pad:
            p0, p1 = along(pad, b)
            s0, s1 = max(s0, p0), min(s1, p1)
        if s1 - s0 < 1.0:
            return [], f"{c['name']} 和外圆碰到的长度量不出来"
        out.append((f"{c['name']}{' 的压瓦' if pad else ''}", _press_on(f, s1 - s0, b[0], b[0] + gap if pad else None, 2 * b[0] * math.sin(math.radians(60)), e_mpa, nu)))
        if not under:
            return [], f"{c['name']} 正下方没有托着外圆的件，压力分到哪里算不出来"
        seats.setdefault(under[0][0]["name"].split("-")[0], []).append((f, b, -_dot(under[0][0]["normal"], c["normal"])))
    if lost := [n for n in seats if n not in pcs]:
        return [], f"记录里没有 {'、'.join(lost)} 的位置，接触多长量不出来"
    for name, fs in seats.items():
        b, (s0, s1) = fs[0][1], along(pcs[name], fs[0][1])
        half, f, L = ".hs-" in pcs[name]["id"], max(q[0] for q in fs), (s1 - s0) / len(fs)
        if L < 1.0:
            return [], f"{name} 和外圆碰到的长度量不出来"
        out.append((name, _press_on(f, L, b[0], b[0] + gap, 2 * b[0], e_mpa, nu) if half else _press_on(f / (2 * fs[0][2]), L, b[0], None, 0.0, e_mpa, nu)))
    return out, None


def _under(c: Mapping, b, contacts: Sequence[Mapping], geom: Mapping) -> list[tuple[Mapping, tuple]]:
    """压点 c 正下方托着外圆的接触点 [(接触点, 那段外圆)]。b：c 自己压在哪段外圆上，压在平面上的是 None"""
    out = []
    for r in contacts:
        if r["role"] != "locate" or _dot(r["normal"], c["normal"]) > -UP or (rb := _barrel(r, geom)) is None or b is not None and abs(rb[0] - b[0]) > 0.01:
            continue
        if abs(_dot([x - y for x, y in zip(r["point_mm"], c["point_mm"], strict=True)], rb[2])) <= _p("offset_max_mm"):
            out.append((r, rb))
    return out


def bored(straps: Mapping, e_mpa: float, nu: float) -> list[tuple[str, float]] | None:
    """软爪、软钳口按零件的圆柱面加工过：每一段的最大接触压强。没有这种件返回 None；压的都是平面返回空"""
    sets = [s for s in straps.values() if "bored" in s]
    if not sets:
        return None
    gap, out = _p("seat_gap_mm") / 2, []
    for s in sets:
        for b in s["bored"]:
            r = float(b["r"])
            small, big = (r - gap, r) if b["inner"] else (r, r + gap)
            out.append((b["where"], _press_on(press_max(s) * int(b["points"]), float(b["length"]), small, big, float(b["width"]), e_mpa, nu)))
    return out


def _press_on(f: float, length: float, r: float, groove: float | None, width: float, e: float, nu: float) -> float:
    p = hertz(f / length, r, groove, e, nu, *STEEL)
    return max(p, 4 / math.pi * f / (width * length)) if groove else p


def bearing(contacts: Sequence[Mapping]) -> list[Mapping]:
    """承压板力的接触点"""
    cl = [c["normal"] for c in contacts if c["role"] == "clamp"]
    return [c for c in contacts if c["role"] != "clamp" and any(-_dot(c["normal"], n) >= UP for n in cl)]


def column(c: Mapping, s: Mapping, force: float, chords: Callable[[Sequence[float], Sequence[float]], Sequence[tuple[float, float]]], around: Sequence[Sequence[float]] = ()) -> float:
    """压点 c 到支承 s 之间当受偏心压力的短柱：几个断面里最大的压应力（已乘系数）。断面上只算压点附近的实体，压力按 45° 摊开。
    chords(p, d)：过 p 沿 d 的直线落在零件里的各段 [(t0, t1)]。around：几个点一起压、共用一段实体时（平口钳），各点的位置，
    c 是它们的中心、force 是合力，断面按包住各点的矩形再摊开算"""
    n, a = c["normal"], c["point_mm"]
    h, st = math.dist(a, s["point_mm"]), _p("column_step_mm")
    k = min(range(3), key=lambda q: abs(n[q]))
    e = [float(q == k) for q in range(3)]
    u = _unit(_cross(n, e))
    w = _cross(n, u)
    hu, hw = (max((abs(_dot([x - y for x, y in zip(q, a, strict=True)], e_)) for q in around), default=0.0) for e_ in (u, w))
    ends, top = _p("exclude_mm"), 0.0
    for z in [h / 2] if h <= 2 * ends else [ends, h / 2, h - ends]:
        r = min(_p("contact_radius_mm") + min(z, h - z), _p("column_reach_mm"))
        m = max(round(2 * (r + hw) / st), 2)
        bars = []                                           # 一条条 st 宽的窄带落在实体里的各段：(x0, x1, y)，沿线精确积分
        for j in range(m):
            y = (r + hw) * ((j + 0.5) * 2 / m - 1)
            half = r + hu if around else math.sqrt(r * r - y * y)
            bars += [(max(t0, -half), min(t1, half), y) for t0, t1 in chords([a[q] + z * n[q] + y * w[q] for q in range(3)], u) if min(t1, half) > max(t0, -half)]
        wd = 2 * (r + hw) / m
        area = sum(x1 - x0 for x0, x1, _ in bars) * wd
        if area < wd * wd:
            return math.inf
        g = [sum((x1 * x1 - x0 * x0) / 2 for x0, x1, _ in bars) * wd / area, sum((x1 - x0) * y for x0, x1, y in bars) * wd / area]
        ixx = sum((x1**3 - x0**3) / 3 for x0, x1, _ in bars) * wd - area * g[0] ** 2
        iyy = sum((x1 - x0) * (y * y + wd * wd / 12) for x0, x1, y in bars) * wd - area * g[1] ** 2
        ixy = sum((x1 * x1 - x0 * x0) / 2 * y for x0, x1, y in bars) * wd - area * g[0] * g[1]
        det = ixx * iyy - ixy * ixy
        if det <= 0:
            return math.inf
        mx, my = -g[0] * force, -g[1] * force              # 力作用在压点，断面形心偏开 g
        bx, by = (iyy * mx - ixy * my) / det, (ixx * my - ixy * mx) / det
        top = max(top, max(force / area + bx * (x - g[0]) + by * (y + e_ - g[1]) for x0, x1, y in bars for x in (x0, x1) for e_ in (-wd / 2, wd / 2)))
    return top * _p("column_factor")


def _cross(a, b) -> list[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _unit(a) -> list[float]:
    m = math.hypot(*a)
    return [q / m for q in a]


def straight(contacts: Sequence[Mapping], press: Sequence[float], solid: Callable[[Sequence[float], Sequence[float]], bool], chords) -> float | None:
    """每块压板下面都有支承正对着、中间一路实体时，返回各短柱里最大的应力（平口钳是固定钳口正对着）；有一块不是就返回 None（要做有限元）。solid(a, b)：从 a 到 b 的线段全在零件里"""
    sup, top = [c for c in contacts if c["role"] in ("support", "locate")], 0.0
    cl = [c for c in contacts if c["role"] == "clamp"]
    for c, f in zip(cl, press, strict=True):
        for s in sup:
            if s["role"] == "locate" and s.get("element") != c.get("element"):      # 又定位又夹紧的只有平口钳
                continue
            v = [a - b for a, b in zip(s["point_mm"], c["point_mm"], strict=True)]
            t = _dot(v, c["normal"])
            if _dot(s["normal"], c["normal"]) < -0.999 and t > 0 and math.dist(v, [t * n for n in c["normal"]]) <= _p("offset_max_mm") and solid(c["point_mm"], s["point_mm"]):
                top = max(top, column(c, s, f, chords))
                break
        else:
            return None
    vise = [(c, f) for c, f in zip(cl, press, strict=True) if any(s["role"] == "locate" and s.get("element") == c.get("element") for s in contacts)]
    if vise:                                                # 几个点挤在一起时共用一段实体，合力也要算一遍
        back = [s for s in contacts if s["role"] == "locate" and s.get("element") == vise[0][0].get("element")]
        top = max(top, jaws([c["point_mm"] for c, _ in vise], [s["point_mm"] for s in back], vise[0][0]["normal"], sum(f for _, f in vise), chords))
    return top if cl else None


def jaws(front: Sequence[Sequence[float]], back: Sequence[Sequence[float]], n: Sequence[float], force: float, chords) -> float:
    """平口钳：两个钳口之间那一段实体按合力受偏心压力算的最大应力"""
    a, b = ([sum(p[k] for p in q) / len(q) for k in range(3)] for q in (front, back))
    return column({"normal": n, "point_mm": a}, {"point_mm": b}, force, chords, front)


def _ticks(a: float, b: float) -> list[float]:
    """a 到 b 之间 3 的倍数；不到两个的加上两头"""
    got = [3.0 * k for k in range(math.ceil(a / 3.0), math.floor(b / 3.0) + 1)]
    return got if len(got) > 1 else [a, *got, b]


class Firm:
    """模板挑摆法时用的“压不压得坏”（ADR-0260 S24）：只看压板正对支承、中间一路实体的短柱；别的情形留给最后那道检查。
    solid、chords 同 straight（零件坐标），allow：许用应力"""

    def __init__(self, solid, chords, allow: float):
        self.solid, self.chords, self.allow, self._got, self._box = solid, chords, allow, {}, {}
        self.exact = None                       # exact(放好的一套)：和真实零件逐件求交，返回碰着的；不给就不查（ADR-0260 S25）
        self.overlap = None                     # overlap(m, off, r0, r1, z0, z1)：一圈里有多少 mm³ 的零件；不给就只按间隔的线查（ADR-0260 S39）

    def _unit_stress(self, a, b, n) -> float:
        key = tuple(round(x, 3) for x in (*a, *b))
        if key not in self._got:
            self._got[key] = column({"normal": n, "point_mm": a}, {"point_mm": b}, 1.0, self.chords) if self.solid(a, b) else math.inf
        return self._got[key]

    @staticmethod
    def _back(v, p) -> list[float]:
        return [sum(v.m[r][k] * (p[r] - v.off[r]) for r in range(3)) for k in range(3)]

    def stress(self, v, q, z: float) -> float:
        """view v 里压点 q（x、y、压紧面高 …）压到高 z 的支承，单位力的短柱应力"""
        return self._unit_stress(self._back(v, q[:3]), self._back(v, (q[0], q[1], z)), [-v.m[2][k] for k in range(3)])

    def touch(self, v, p, n) -> bool:
        """点 p 是不是真的在零件表面上：顺着 n（朝零件里面）走，0.1 到 1 mm 深全是实体"""
        return self.solid(self._back(v, [a + 0.05 * b for a, b in zip(p, n, strict=True)]), self._back(v, [a + 1.05 * b for a, b in zip(p, n, strict=True)]))

    def column(self, v, p, e, edge: float) -> tuple[int, float] | None:
        """p 正上方能压的平面：(面号, 高)。从 e 那层底面到它一路是实体，上面是空的；周围 edge 以内压紧面都是平的、连着的。同 endcyl.column，但按真实实体查"""
        up = [v.m[2][c] for c in range(3)]
        z0 = v.ends[0].z - 1.0
        run = lambda x, y: [(z0 + a, z0 + b) for a, b in self.chords(self._back(v, (x, y, z0)), up) if b > 0]
        got = [t for t in run(*p) if t[1] - t[0] > 0.05]
        if not got or abs(got[-1][0] - e.z) > 0.02:
            return None
        top = got[-1][1]
        for k in range(8):
            g = math.radians(45 * k)
            r = run(p[0] + edge * math.cos(g), p[1] + edge * math.sin(g))
            if not r or abs(r[-1][1] - top) > 0.02:
                return None
        for i, f in enumerate(v.geom["faces"]):
            if f["surface"] == "plane" and v.up(i) > 1 - 1e-6 and abs(v.z(i) - top) < 0.02 and all(v.fb[i][0][k] <= p[k] <= v.fb[i][1][k] for k in (0, 1)):
                return i, v.z(i)
        return None

    def round_hits(self, v, c, r: float, h: float) -> bool:
        """立在底板上的圆柱（圆心 c，半径 r，高 h）里有没有零件的实体：圆周 24 条、半径中间 12 条、中心一条竖线"""
        up = [v.m[2][k] for k in range(3)]
        for q, n in ((r, 24), (r * 0.55, 12), (0.0, 1)):
            for k in range(n):
                g = 2 * math.pi * k / n
                if any(b > 0 and a < h for a, b in self.chords(self._back(v, (c[0] + q * math.cos(g), c[1] + q * math.sin(g), 0.0)), up)):
                    return True
        return False

    def hits(self, v, b) -> bool:
        """盒子（缩进 0.25 mm）里有没有零件的实体：沿零件的三个方向各有一片间隔 3 mm 的线（全零件共用，算过的记住），看落在盒子里的
        那些线上有没有实体。比外包准；比 3 mm 小、又躲在线之间的尖角会漏，放好以后另做一次精确复核"""
        if any(1e-6 < abs(x) < 1 - 1e-6 for r in v.m for x in r):
            return self._hits_slanted(v, b)
        p, q = self._back(v, [x + 0.25 for x in b.lo]), self._back(v, [x - 0.25 for x in b.hi])
        lo, hi = [min(x) for x in zip(p, q, strict=True)], [max(x) for x in zip(p, q, strict=True)]
        if min(h - a for a, h in zip(b.lo, b.hi, strict=True)) <= 0.5:
            return False
        for k in (0, 1, 2):
            i, j = (c for c in range(3) if c != k)
            for x in _ticks(lo[i], hi[i]):
                for y in _ticks(lo[j], hi[j]):
                    if any(t1 > lo[k] and t0 < hi[k] for t0, t1 in self._line(k, i, j, x, y)):
                        return True
        return False

    def _hits_slanted(self, v, b) -> bool:
        """零件斜着放（ADR-0260 S36）：线沿底板方向走，不能用沿零件方向的那一片；只走盒子最长的方向，漏掉的小尖角由放好以后的精确复核管"""
        lo, hi = [x + 0.25 for x in b.lo], [x - 0.25 for x in b.hi]
        key = (v.m, tuple(round(x - o, 2) for q in (lo, hi) for x, o in zip(q, v.off, strict=True)))
        if key not in self._box:
            k = max(range(3), key=lambda q: hi[q] - lo[q])
            i, j = (c for c in range(3) if c != k)
            self._box[key] = min(h - a for a, h in zip(lo, hi, strict=True)) > 0 and any(
                t1 > 0 and t0 < hi[k] - lo[k]
                for x in {lo[i], hi[i], *_ticks(lo[i], hi[i])} for y in {lo[j], hi[j], *_ticks(lo[j], hi[j])}
                for t0, t1 in self.chords(self._back(v, [lo[k] if q == k else x if q == i else y for q in range(3)]), [v.m[k][c] for c in range(3)]))
        return self._box[key]

    def _line(self, k: int, i: int, j: int, x: float, y: float) -> list:
        key = (k, round(x, 2), round(y, 2))
        if key not in self._box:
            p, d = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
            p[i], p[j], d[k] = x, y, 1.0
            self._box[key] = self.chords(p, d)
        return self._box[key]

    def ease(self, p) -> bool:
        """放好的一套，逐块压板算它压得多重：会压坏的，把这块的拧紧力矩降到刚好压不坏（改 straps 的 torque 和压力下限，写进说明）。
        降得太多容易松，或者压板不是系列件（没有压力上限），返回 False。不正对支承的不在这里判"""
        rows = p.system.rows
        sup = [r.point for r in rows if r.role == "support"]
        back = lambda q: [sum(p.rotation[r][k] * (q[r] - p.offset[r]) for r in range(3)) for k in range(3)]
        cl, cut = [r for r in rows if r.role == "clamp"], {}
        for r in cl:
            if (s := p.straps.get(r.element)) is None:
                return False
            if s.get("vise"):                                # 平口钳：对面是固定钳口的接触点
                under = next((q.point for q in rows if q.role == "locate" and q.element == r.element and math.dist(q.point, r.point) - abs(_dot(r.normal, [a - b for a, b in zip(q.point, r.point, strict=True)])) < 0.01), None)
            else:
                under = next((q for q in sup if math.dist(q[:2], r.point[:2]) <= _p("offset_max_mm") and q[2] < r.point[2]), None)
            if under is None or not s.get("vise") and r.normal[2] > -0.999:
                continue
            t = self._unit_stress(back(r.point), back(under), [sum(p.rotation[q][k] * r.normal[q] for q in range(3)) for k in range(3)]) * press_max(s)
            if s.get("vise"):                                # 四个点共用一段实体：合力也算一遍
                front, rear = ([back(q.point) for q in rows if q.role == w and q.element == r.element] for w in ("clamp", "locate"))
                t = max(t, jaws(front, rear, [sum(p.rotation[q][k] * r.normal[q] for q in range(3)) for k in range(3)], press_max(s) * len(front), self.chords))
            if t > self.allow:
                cut[r.element] = min(cut.get(r.element, 1.0), self.allow / t)
        if any(f < _p("torque_min_share") for f in cut.values()):
            return False
        for cid, f in cut.items():
            old = float(p.straps[cid]["torque"])
            low = {"torque": float(math.floor(vise_torque(f, old) if p.straps[cid].get("vise") else old * f)), "rated": old}      # rated：原来的额定力矩，单子上写明不许拧到那么多
            cut[cid] = press_max(p.straps[cid] | low) / press_max(p.straps[cid])          # 圆整到 1 N·m 以后实际降了多少
            p.straps[cid] = p.straps[cid] | low
        told = set()
        for k, r in enumerate(cl):
            if r.element in cut:
                new = p.straps[r.element]["torque"]
                f = cut[r.element]
                p.clamp_force_n[k] = None if p.clamp_force_n[k] is None else p.clamp_force_n[k] * f
                p.clamp_force[k] += f"；全力会压坏零件，{r.name}只拧到 {new:g} N·m（规定的 {f:.0%}），压力按比例降"
                if not p.straps[r.element].get("vise") or r.element not in told:      # 一把钳四个点只说一遍；同型号的几块压板各说各的
                    p.steps.append(f"平口钳的手柄只拧到 {new:g} N·m：再紧会夹坏零件" if p.straps[r.element].get("vise") else f"{r.name} 的螺母只拧到 {new:g} N·m：再紧会压坏零件")
                told.add(r.element)
        return True


def face_near(geom: Mapping, p: Sequence[float], n: Sequence[float]) -> int | None:
    """点 p 落在零件的哪个面上（平面、外圆），n 是接触反力的方向（指向零件里面）"""
    best = None
    for i, f in enumerate(geom["faces"]):
        if f["surface"] == "plane":
            if _dot(f["normal"], n) > -0.999:
                continue
            q = f["outline"]
            d = abs(_dot([a - b for a, b in zip(p, q[0], strict=True)], f["normal"]))
            lo, hi = ([g(r[k] for r in q) for k in range(3)] for g in (min, max))
        elif f["surface"] == "cylinder":
            w = [a - b for a, b in zip(p, f["axis_point"], strict=True)]
            t = _dot(w, f["axis_dir"])
            r = [a - t * b for a, b in zip(w, f["axis_dir"], strict=True)]
            if f.get("inner") and _dot(r, n) < 0.99 * f["radius_mm"]:      # 从孔里往外撑的（卡盘）才算压在孔壁上
                continue
            d = abs(math.hypot(*r) - f["radius_mm"])
            lo, hi = f.get("bbox_mm") or (None, None)
        else:
            continue
        if d > TOUCH_MM:                                    # 压点悬在面上方：没压到
            continue
        if lo is not None:
            d += max(0.0, *(a - b - 0.5 for a, b in zip(lo, p, strict=True)), *(b - a - 0.5 for a, b in zip(hi, p, strict=True)))
        if best is None or d < best[0]:
            best = (d, i)
    return best[1] if best is not None and best[0] <= _p("face_gap_mm") else None


def mesh_mm(dims: Sequence[float]) -> float:
    """粗网格的单元多大"""
    return round(min(max(math.hypot(*dims) / _p("mesh_div"), _p("mesh_min_mm")), _p("mesh_max_mm")), 2)


def study(rid: str, contacts: Sequence[Mapping], press: Sequence[float], geom: Mapping, step: str, material: str, size: float, radius: float | None = None, full: Mapping | None = None) -> tuple[dict | None, str | None]:
    """只夹紧的有限元算例（fea-study/1），或者搭不成的原因。radius：圆片的半径，不给按规则表。full：扇形爪 {"r", "arc_deg"}，每处接触点管多少度，再细分到每 20 mm 一处；三块爪都加力，自己平衡，台阶只拦住零件不漂走（加 2% 的力压向台阶，不然台阶时碰时不碰，算不收敛）"""
    r, k = min(radius or math.inf, _p("contact_radius_mm")), _p("stiffness_n_per_mm")
    todo = [*((c, None) for c in bearing(contacts)), *((c, f) for c, f in zip([c for c in contacts if c["role"] == "clamp"], press, strict=True))]
    if full:
        todo = [*((c, None) for c in contacts if c["role"] == "support"), *spread(contacts, press[0], full)]
    if len(todo) == len(press):
        return None, "没有承压板力的支承点"
    sup, load = [], []
    for i, (c, f) in enumerate(todo):
        n = c["normal"]
        j = c["face"] if c.get("face") is not None else face_near(geom, c["point_mm"], n)
        if j is None:
            return None, f"{c['name']} 那一点没碰到零件的平面或外圆（下面是空的，或者是别的曲面），算不了"
        b = {"body": "part", "name": f"p{i}", "faces": [geom["faces"][j]["index"] + 1], "point_mm": [float(q) for q in c["point_mm"]], "radius_mm": r}
        if f is None:
            m = math.hypot(*n)
            sup.append({**b, "type": "point_spring", "direction": [q / m for q in n], "normal_stiffness_n_per_mm": k, "tangential_stiffness_n_per_mm": k * _p("tangent_ratio")})
        else:
            up = next(c["normal"] for c in contacts if c["role"] == "support") if full else (0.0, 0.0, 0.0)
            load.append({**b, "type": "patch_force", "vector_n": [f * (q - 0.02 * u) for q, u in zip(n, up, strict=True)]})
    return {"format": "fea-study/1", "name": rid, "bodies": [{"id": "part", "step_path": step, "material": material}], "supports": sup, "loads": load,
            "steps": [{"id": "clamp", "type": "static"}], "mesh": {"size_mm": size}, "time_limit_s": int(_p("time_limit_s"))}, None


def spread(contacts: Sequence[Mapping], force: float, full: Mapping) -> list[tuple[dict, float]]:
    """扇形爪连续贴着外圆：每处接触点绕轴线细分成几处，力均分。over：各点的力是斜的，加起来的合力才是爪力，所以每点要大一点（弧长 ÷ 弦长）。inner：撑内孔，力朝外"""
    r, arc = float(full["r"]) * (-1.0 if full.get("inner") else 1.0), math.radians(float(full["arc_deg"]))
    up, m, out = next(c["normal"] for c in contacts if c["role"] == "support"), max(1, math.ceil(abs(r) * arc / float(M.chuck_table()["params"]["pie_pitch_mm"]["value"]))), []
    for c in contacts:
        if c["role"] == "support":
            continue
        n, p = c["normal"], c["point_mm"]
        side = [up[1] * n[2] - up[2] * n[1], up[2] * n[0] - up[0] * n[2], up[0] * n[1] - up[1] * n[0]]
        for k in range(m):
            a = arc * ((2 * k + 1) / m - 1) / 2
            q = [x * math.cos(a) + y * math.sin(a) for x, y in zip(n, side, strict=True)]
            out.append(({**c, "face": None, "normal": q, "point_mm": [x + r * (y - z) for x, y, z in zip(p, n, q, strict=True)]}, force * float(full.get("over", 1.0)) / m))
    return out


def slack(straps: Mapping) -> float:
    """降过力矩的几块里，降得最多的那块现在是额定的几成（平口钳按夹紧力）；没降过的是 1"""
    return min((press_max(s) / press_max(s | {"torque": s["rated"]}) if s.get("vise") or s.get("chuck") else float(s["torque"]) / float(s["rated"]) for s in straps.values() if s.get("rated")), default=1.0)


def window(stress: float, allow: float, s_star: float, required: float) -> tuple[float, float]:
    """拧紧力矩占额定的几成：(下限, 上限)。应力、夹得住的倍数都和压板力成正比"""
    return round(math.ceil(required / s_star * 1e4) / 1e4, 4), round(math.floor(min(1.0, allow / stress) * 1e4) / 1e4, 4)


__all__ = ["Firm", "bearing", "bored", "column", "face_near", "forces", "mesh_mm", "press_max", "press_min", "slack", "spread", "straight", "study", "table", "vise_force", "vise_torque", "window"]

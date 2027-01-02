"""扶正架（ADR-0260 S42）：高件只在底下锁紧，切顶面时先翻。在高处的外圆上套一块剖成两半的扶正板，两颗螺钉把两半拉拢、抱紧零件，几根立柱拧在锁紧座上把它撑住，顶面空着。又防翻又防转。

抱紧以后按四处接触算（每半块两处，正对着立柱的方向），正压力有上限，取最小的：抱紧的力（薄壁的少拧）、零件外圆的压强、立柱的弯曲和根部、板和立柱之间的摩擦、立柱的变形。
确定性，纯函数。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from engine.fixture import arbor as AR
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import scheme as S

Xy = tuple[float, float]


def _p(name: str):
    from engine.fixture import matrices as M
    return M.bolt_table()["params"][name]["value"]


@dataclass(frozen=True)
class Band:
    """扶在哪：外圆的圆心、半径，板的下面、上面，壁厚（实心的是半径）"""

    c: Xy
    r: float
    z0: float
    z1: float
    wall: float


@dataclass(frozen=True)
class Frame:
    band: Band
    D: int                                      # 立柱直径
    at: tuple[Xy, ...]                          # 立柱的位置
    R: float                                    # 扶正板外半径
    foot: float                                 # 立柱从哪里起（锁紧座的顶面）
    cap: float                                  # 一个方向的正压力最多多大（N）
    lim: str                                    # 是什么卡住的
    pinch: tuple[int, float, float]             # 抱紧的螺钉：粗细、力矩、至少的拉力
    slit: float                                 # 剖缝的方向（度），在两根立柱正中间
    side: float                                 # 两颗抱紧的螺钉离圆心多远（沿剖缝）


def post(D: int) -> dict:
    return next(x for x in _table() if x["d_mm"] == D)


def _table() -> list[dict]:
    from engine.fixture import matrices as M
    return M.bolt_table()["posts"]


def _rings(col: AR.Column, r: float, n: int = 24) -> list[list[tuple[float, float]]]:
    f, v = col.firm, col.v
    return [f.chords(f._back(v, (col.c[0] + r * math.cos(2 * math.pi * k / n), col.c[1] + r * math.sin(2 * math.pi * k / n), 0.0)), col.up) for k in range(n)]


def _arc(col: AR.Column, r: float, deg: float) -> list[list[tuple[float, float]]]:
    """半径 r 上，deg 方向左右各 10° 以内的几条竖线"""
    f, v = col.firm, col.v
    return [f.chords(f._back(v, (col.c[0] + r * math.cos(math.radians(deg + k)), col.c[1] + r * math.sin(math.radians(deg + k)), 0.0)), col.up) for k in (-10, 0, 10)]


def _meets(spans, z0: float, z1: float) -> bool:
    return any(b > z0 and a < z1 for a, b in spans)


def bands(v: EC.View, firm, base: float) -> list[Band]:
    """能扶的外圆，高的先。base：零件托在多高。板的上面比顶面低 cutter_gap，给刀让开"""
    top, by, out = max(b[1][2] for b in v.fb), {}, []
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "cylinder" and not f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            by.setdefault((round(a[0] + v.off[0], 2), round(a[1] + v.off[1], 2), round(f["radius_mm"], 2)), []).append((v.fb[i][0][2], v.fb[i][1][2]))
    for (x, y, r), zs in by.items():
        a, b = min(z[0] for z in zs), max(z[1] for z in zs)
        z1 = min(b, top - _p("cutter_gap_mm"))
        z0 = max(a, z1 - _p("band_mm"))
        if z1 - z0 < _p("band_min_mm") or (z0 + z1) / 2 - base < _p("band_high") * (top - base) or r < 8.0:
            continue
        col, ang, sh = AR.Column(v, firm, (x, y)), 24, _p("band_share")
        rim = _rings(col, r - 0.05)
        if sum(any(p <= z0 + 0.1 and q >= z1 - 0.1 for p, q in s) for s in rim) < sh * ang or any(_meets(s, z0, z1) for s in _rings(col, r + 0.2)):
            continue                                            # 外圆要差不多一整圈，外面没有东西挡着
        wall, k = r, 1
        while k * 0.5 < r:                                      # 往里每 0.5 mm 一圈：最后一圈还是实的，就是壁厚（偏小）
            if sum(any(p <= z0 + 0.1 and q >= z1 - 0.1 for p, q in s) for s in _rings(col, r - 0.5 * k)) < sh * ang:
                wall = 0.5 * (k - 1)
                break
            k += 1
        if wall < 0.5:
            continue
        out.append(Band((x, y), r, z0, z1, wall))
    return sorted(out, key=lambda b: (-b.z1, b.r))


def _fasteners() -> list[dict]:
    from engine.fixture import matrices as M
    return M.bolt_table()["fasteners"]


def _least(d: int, t: float) -> float:
    """M d 的螺钉拧 t N·m，至少拉多大的力"""
    f = next(x for x in _fasteners() if x["d_mm"] == d)
    return CR.press_min({"d": d, "bolts": 1, "torque": t, "points": 1, "lean": 0.0, "pitch": f["pitch_mm"], "arm": [d / 2, f["head_d_mm"] / 2]})


def foot_force(D: int, L: float) -> tuple[float, str]:
    """一根立柱在柱顶能顶多大的横向力：柱身弯曲、根部螺纹撑不撑得住、柱顶螺钉的摩擦、弯多少，取小的"""
    from engine.fixture import bolt as BT
    t, W, J = post(D), math.pi * D**3 / 32, math.pi * D**4 / 64
    least = lambda d: _least(d, BT.preload(d)[0])
    got = [(_p("allow_mpa") * W / L, "立柱弯曲"), (least(t["foot_d_mm"]) * D / 2 / L, "立柱根部的螺纹"), (_p("post_friction") * least(t["top_d_mm"]), "板和立柱之间的摩擦"),
           (_p("sway_mm") * _p("sway_over") * 3 * _p("steel_e_mpa") * J / L**3, "立柱的变形")]
    return min(got)


def pinch(b: Band, lim: float, allow: float) -> tuple[int, float, float]:
    """抱紧的螺钉：(粗细, 力矩 N·m, 至少有多大的拉力 N)。取板厚里放得下的最大一号。
    零件外圆的壁（厚 w）：抱紧的环向压应力 F大/(w·H)，加上横推 F小 分到两边的 F小/(2·w·H)，合起来不超过许用，超了少拧"""
    from engine.fixture import bolt as BT
    H = b.z1 - b.z0
    d = max(f["d_mm"] for f in _fasteners() if f["head_d_mm"] + 3.0 <= H)
    t, top = BT.preload(d)
    most = allow * H * b.wall / (1 + _least(d, t) / top / 2)
    t = math.floor(t * min(1.0, most / top, lim * b.r * H / top) * 10 + 1e-9) / 10
    return d, t, _least(d, t) if t > 0 else 0.0


def force(b: Band, D: int, n: int, foot: float, lim: float, allow: float) -> tuple[float, str]:
    """抱紧以后，四处接触的正压力最多多大（N），是什么定的。
    两颗螺钉各拉 F，每半块压 2F。最差是每半块只在正中一处碰，抗扭的摩擦合起来是 4μF；分成四处，每处就取 F（匀着抱是 2πμF，更大）。
    正压力、摩擦、扭矩一起落到立柱上，最多是它的 1 + 4μ 倍，不超过几根立柱一起顶得住的"""
    H, (one, why) = b.z1 - b.z0, foot_force(D, (b.z0 + b.z1) / 2 - foot)
    return min([(one * n / (1 + 4 * _p("friction")), why), (pinch(b, lim, allow)[2], "抱紧的力"), (lim * 2 * b.r * H, "零件外圆的压强")])


def frames(v: EC.View, firm, base: float, foot: float, keep, lim: float) -> list[Frame]:
    """扶正架的各种摆法，立柱细的先。foot：锁紧座的顶面，立柱从这里起；keep：座上已经占了的圆 [(x, y, 半径)]"""
    out = []
    for b in bands(v, firm, base):
        for t in _table():
            if (f := _stand(v, firm, b, t["d_mm"], foot, keep, lim)) is not None:
                out.append(f)
        if out:
            break                                               # 扶得住的最高处
    return out


def _stand(v: EC.View, firm, b: Band, D: int, foot: float, keep, lim: float) -> Frame | None:
    """立柱绕着外圆匀着站，能近就近：从座面到扶正板一路没有零件，也不碰座上的凸台、销；板那一层外面没有零件"""
    n, step, w, H = int(_p("posts")), 2.0, post(D), b.z1 - b.z0
    top, far = max(q[1][2] for q in v.fb), max(math.dist(b.c, (q[i][0], q[j][1])) for q in v.fb for i in (0, 1) for j in (0, 1))
    head = {f["d_mm"]: f for f in _fasteners()}
    if H < head[w["top_d_mm"]]["head_h_mm"] + _p("under_head_mm"):
        return None                                             # 柱顶螺钉的头沉不进板里
    pin = pinch(b, lim, firm.allow)
    if pin[1] <= 0:
        return None
    bore = head[pin[0]]["head_d_mm"] / 2 + 0.5                  # 抱紧螺钉从板边打的沉孔，半径
    gap = bore + w["top_d_mm"] / 2 + 0.5 + 2.0                  # 它和柱顶螺钉的过孔隔着 2 mm 料
    col, free = AR.Column(v, firm, b.c), {}
    R = b.r + D / 2 + _p("bore_land_mm")
    clear = b.r
    while R <= _p("post_far_mm"):
        post_x = R * math.cos(math.pi / n)                      # 立柱沿剖缝方向离圆心多远；抱紧螺钉要让开它
        side = b.r + bore + 2.0
        if abs(side - post_x) < gap:
            side = post_x + gap
        edge = max(R + D / 2, side + bore) + 3.0
        while clear < edge:                                     # 板那一层，一圈一圈往外查
            clear += 3.0
            if any(_meets(s, b.z0 - 0.5, b.z1 + 0.5) for s in _rings(col, clear, 36)):
                return None
        q = edge
        while q < far:                                          # 两半从两边推进来：板那一层，再往外也不能有零件
            q += 3.0
            if any(_meets(s, b.z0 - 0.5, b.z1 + 0.5) for s in _rings(col, q, 36)):
                return None
        for turn in range(0, 90, 10):
            if not all(any(a <= b.z0 + 0.1 and e >= b.z1 - 0.1 for a, e in s) for k in range(n) for s in _arc(col, b.r - 0.05, turn + 360 * k / n)):
                continue                                        # 接触的四处要有料
            at = [(round(b.c[0] + R * math.cos(math.radians(turn + 360 * k / n)), 2), round(b.c[1] + R * math.sin(math.radians(turn + 360 * k / n)), 2)) for k in range(n)]
            if any(max(abs(p[0] - q[0]), abs(p[1] - q[1])) < D / 2 + q[2] + 1.0 for p in at for q in keep):      # 复核按外切方块查，这里也按方块让
                continue
            for p in at:
                if p not in free:
                    free[p] = not AR.Column(v, firm, p).solid(D / 2 + 1.0, foot, top + 1.0)      # 连上面也要空着：立柱、螺钉、扳手从上面下
                if not free[p]:
                    break
            else:
                f, why = force(b, D, n, foot, lim, firm.allow)
                return Frame(b, D, tuple(at), round(edge, 1), foot, f, why, pin, turn + 180.0 / n, round(side, 1))
        R += step
    return None


__all__ = ["Band", "Frame", "bands", "foot_force", "force", "frames", "pinch", "post"]

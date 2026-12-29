"""端面加圆柱的方案族模板（ADR-0260 S18，规则表 scheme-endcyl）：管壳、连杆、短套。端面朝下、三点支承，压板正对支承、
只压在壁上（压紧点到支承点一路是实体），水平方向三种定法：

- endcyl-VS：一头外圆靠竖放 V 形块，另一头外圆靠可调挡块（连杆式）；
- endcyl-DS：带凸台的定位盘插孔、托端面，侧面靠可调挡块；
- endcyl-V ：外圆靠竖放 V 形块，回转件，绕轴转不限制。

夹具都装在按零件开孔的底板上，位置不受孔网限制。哪头朝下、V 放哪头、哪头两点支承逐个试，按 hold 给的夹得住倍数挑。
确定性，纯函数：不联网、不调用 AI、不读写文件（规则表除外）。
"""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from engine.fixture import assemble as A
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import matrices as M
from engine.fixture import scheme as S

FAMILIES = ("endcyl-VS", "endcyl-DS", "endcyl-V")
NEED = "几何文件里没有各面的三维范围（bbox_mm），查不了压板正下方是不是实体：重新读一遍 STEP"
DIRS = ((1, 0), (0, 1), (-1, 0), (0, -1))
STEP_DEG = 15                                   # 支承点沿环带每多少度试一个
REACH = tuple(range(35, 151, 5))                # 压紧螺栓到压紧点试的距离
STOP_SLACK_MM = 3.0                             # 挡块顶丝在最短伸出上再留多少余量
GAP_MM = 1.0                                    # 托着端面的件：查碰撞时顶面让开这么多
CONTACT_MM = 2.0                                # 接触点周围这么大一块都要是外圆面
BORE_MM = 1.0                                   # 孔壁起点离端面不超过这么多才算开在端面上
ON_MM = 1e-3
CHORD_MM = 0.1                                  # 轮廓是折线，弦比圆弧往里最多 0.05 mm：离边余量放宽这么多
V_SLICES = 16                                   # V 口两侧切几片查碰撞
DFS_MAX = 2000                                  # 三块压板的摆法最多试多少次


table = M.endcyl_table


def _p(name: str):
    return table()["params"][name]["value"]


# ---------------------------------------------------------------- 零件：端面朝下以后的样子
@dataclass
class End:
    c: tuple[float, float]                      # 外圆轴线
    R: float
    ri: float                                   # 里面空腔（或孔）的最大半径，实心 0
    z: float                                    # 端面高
    faces: tuple[int, ...]                      # 端面
    side: tuple[int, ...]                       # 外圆面
    zs: tuple[float, float]                     # 外圆面的高度范围
    bore: tuple[float, float] | None = None     # 开在端面上的孔 (半径, 孔壁长)

    @property
    def ring(self) -> float:
        return (self.R + self.ri) / 2 if self.ri > 0 else 0.75 * self.R


@dataclass
class View:
    geom: Mapping
    m: tuple
    off: tuple[float, float, float]
    ends: list[End]
    fb: list[tuple[tuple, tuple]]               # 各面的范围（底板方向的坐标）
    cover: list[A.Box]
    polys: dict = field(default_factory=dict)
    exact: Callable | None = None               # exact(v, 盒子)：外包说碰了，再按真实实体查一遍（ADR-0260 S24）；不给就信外包

    def poly(self, i: int):
        if i not in self.polys:
            self.polys[i] = S._face_poly(self.geom, i, self.m, self.off, 2)
        return self.polys[i]

    def z(self, i: int) -> float:
        return S._rot(self.m, self.geom["faces"][i]["point"])[2] + self.off[2]

    def up(self, i: int) -> float:
        return S._rot(self.m, self.geom["faces"][i]["normal"])[2]


def _face_box(f: Mapping, m) -> tuple[tuple, tuple] | None:
    pts = f.get("outline") if f["surface"] == "plane" else f.get("bbox_mm")
    if not pts:
        return None
    if f["surface"] != "plane":
        pts = list(itertools.product(*zip(*pts, strict=True)))
    q = [S._rot(m, p) for p in pts]
    return tuple(min(p[k] for p in q) for k in range(3)), tuple(max(p[k] for p in q) for k in range(3))


def _around(loop, c, tol: float = 0.02) -> float | None:
    """折线是不是绕 c 的一整圈圆：是就返回半径。c 要在圈里面——远处的小孔，各点离 c 也差不多远"""
    if not A._inside_poly(c, loop):
        return None
    rs = [math.dist(p, c) for p in loop]
    r = max(rs)
    return r if r - min(rs) <= max(tol * r, 0.05) and len(loop) >= 8 else None


def view(geom: Mapping, down) -> View | None:
    """零件方向 down 朝下放：认出轴线竖直、下端是平端面的圆柱"""
    m = S._frame(down, 2, -1.0)
    if m is None:
        return None
    fb = [_face_box(f, m) for f in geom["faces"]]
    if any(b is None for b in fb):
        return None
    v = View(geom, m, (0.0, 0.0, 0.0), [], fb, [A.Box(*(tuple(f(p[k] for p in q) for k in range(3)) for f in (min, max)))
                                              for b in geom["cover"]["boxes"] for q in [[S._rot(m, p) for p in b]]])
    cyl: dict[tuple, list] = {}
    for i, f in enumerate(geom["faces"]):
        if f["surface"] == "cylinder" and abs(abs(S._rot(m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(m, f["axis_point"])
            cyl.setdefault((round(a[0], 2), round(a[1], 2)), []).append(i)
    fs = geom["faces"]
    for idx in cyl.values():
        a = S._rot(m, fs[idx[0]]["axis_point"])
        c = (a[0], a[1])
        outs, ins = [i for i in idx if not fs[i].get("inner")], [i for i in idx if fs[i].get("inner")]
        if not outs or any("inner" not in fs[i] for i in idx):
            continue
        R = max(fs[i]["radius_mm"] for i in outs)
        downs = [(v.z(i), i, r) for i, f in enumerate(fs) if f["surface"] == "plane" and v.up(i) < -1 + 1e-6 and (r := _around(v.poly(i)[0], c)) is not None and r <= R + 0.05]
        if not downs:
            continue
        z = min(d[0] for d in downs)
        low = tuple(i for zz, i, _ in downs if zz - z < ON_MM)
        rf = max(r for zz, i, r in downs if i in low)          # 端面自己的外半径
        side = tuple(i for i in outs if abs(fs[i]["radius_mm"] - rf) < 0.06)
        if not side:
            continue
        holes = [r for i in low for h in v.poly(i)[1] if (r := _around(h, c)) is not None]
        inner = [fs[i]["radius_mm"] for i in ins if fs[i]["radius_mm"] < rf]
        bore = None
        if holes:
            b = [i for i in ins if abs(fs[i]["radius_mm"] - max(holes)) < 0.06 and fb[i][0][2] <= z + BORE_MM]
            if b:
                bore = (fs[b[0]]["radius_mm"], max(fb[i][1][2] for i in b) - z)
        v.ends.append(End(c, rf, max([*inner, *holes], default=0.0), z, low, side, (min(fb[i][0][2] for i in side), max(fb[i][1][2] for i in side)), bore))
    v.ends.sort(key=lambda e: (e.c, e.R))
    return v


def moved(v: View, d) -> View:
    add = lambda p: tuple(p[k] + d[k] for k in range(3))
    ends = [End((e.c[0] + d[0], e.c[1] + d[1]), e.R, e.ri, e.z + d[2], e.faces, e.side, (e.zs[0] + d[2], e.zs[1] + d[2]), e.bore) for e in v.ends]
    return View(v.geom, v.m, add(v.off), ends, [(add(a), add(b)) for a, b in v.fb], [A.Box(add(b.lo), add(b.hi)) for b in v.cover], exact=v.exact)


def column(v: View, p, e: End, margin: float, base_margin: float | None = None) -> tuple[int, float] | None:
    """p 正上方能压的面：(面号, 高)。从端面到那个面一路是实体、离边 ≥ margin 才算；上面盖着别的东西的也不算（压板伸不进）。
    别的面只要平面投影盖住 p（±margin）就查细：水平面看轮廓，竖直圆柱看离圆周多远，其余一律当有空腔。
    base_margin：在底面上离边至少多少（支承工作面比压板鼻端大时另给）"""
    fs = v.geom["faces"]
    base = [i for i in e.faces if S._inside(p, v.poly(i), margin if base_margin is None else base_margin)]
    if not base:
        return None
    hit = []
    for i, f in enumerate(fs):
        lo, hi = v.fb[i]
        if i in e.faces or not all(lo[k] - margin < p[k] < hi[k] + margin for k in (0, 1)):
            continue
        if f["surface"] == "plane" and abs(abs(v.up(i)) - 1) < 1e-6:
            if S._inside(p, v.poly(i), margin):
                hit.append((v.z(i), i))
                continue
            po, ho = v.poly(i)
            if not A._inside_poly(p, po) and A._edge_dist(p, po) >= margin or any(A._inside_poly(p, h) and A._edge_dist(p, h) >= margin for h in ho):
                continue
            return None
        if f["surface"] == "cylinder" and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            if abs(math.dist((a[0] + v.off[0], a[1] + v.off[1]), p) - f["radius_mm"]) >= margin - 1e-9:
                continue
        return None
    if len(hit) != 1 or v.up(hit[0][1]) < 0 or hit[0][0] <= e.z:
        return None
    return hit[0][1], hit[0][0]


# ---------------------------------------------------------------- 摆件
@dataclass
class Try:
    pieces: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    made: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)
    geo: list = field(default_factory=list)
    skip: dict = field(default_factory=dict)    # 件名 → 贴着哪个圆柱（轴线、半径）：它的格子不查


def _cell(pl: A.Plate, x: float, y: float) -> tuple[float, float]:
    return round((x - pl.x0) / pl.px, 6), round((y - pl.y0) / pl.py, 6)


def _hits(v: View, b: A.Box, near=None) -> bool:
    """盒子碰不碰零件：各面的范围、整体的外包格子都只会偏大，两样都碰到才算碰。near：(轴线, 半径)，绕这条轴、不比它大的圆柱面和圆形
    平面不算（接触按几何保证）"""
    if not any(A._overlap(b, q) for q in v.cover):
        return False
    return any(all(lo[k] < b.hi[k] - A.TOL and hi[k] > b.lo[k] + A.TOL for k in range(3)) and not (near and _on_axis(v, i, near))
               for i, (lo, hi) in enumerate(v.fb)) and (v.exact is None or v.exact(v, b))


def _on_axis(v: View, i: int, near) -> bool:
    f = v.geom["faces"][i]
    if f["surface"] == "cylinder":
        a = S._rot(v.m, f["axis_point"])
        return abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6 and math.dist((a[0] + v.off[0], a[1] + v.off[1]), near[0]) < 0.01 and f["radius_mm"] <= near[1] + ON_MM
    if f["surface"] == "plane" and abs(abs(v.up(i)) - 1) < 1e-6:
        r = _around(v.poly(i)[0], near[0])
        return r is not None and r <= near[1] + 0.05
    return False


def _touches(v: View, e: End, n, z: float) -> bool:
    """外圆 e 上朝 n 方向、高 z 的那一点真有外圆面：落在某个外圆面的范围里，附近没有别的面切进来（孔、槽、开口、耳朵），也不在小一号的槽底上。
    查不清的按没有算"""
    p = (e.c[0] + e.R * n[0], e.c[1] + e.R * n[1], z)
    near = lambda i, m: all(v.fb[i][0][k] - m <= p[k] <= v.fb[i][1][k] + m for k in range(3))
    if not any(near(i, 0.01) and v.fb[i][0][2] + CONTACT_MM <= z <= v.fb[i][1][2] - CONTACT_MM for i in e.side):
        return False
    for i, f in enumerate(v.geom["faces"]):
        if i in e.side or not near(i, CONTACT_MM):
            continue
        if _on_axis(v, i, (e.c, e.R)) and (f["surface"] == "cylinder" and f.get("inner") or f["surface"] == "plane"):
            continue                                        # 里面的孔壁、空腔，上下端面
        return False
    return True


def _loads(v: View, boxes) -> bool:
    """零件从上往下放得进去：平面投影和这些件重叠的地方，零件上不能有比件还低的面（会被件挡在上面）"""
    return not any(all(lo[k] < b.hi[k] - A.TOL and hi[k] > b.lo[k] + A.TOL for k in (0, 1)) and hi[2] <= b.lo[2] + GAP_MM for b in boxes for lo, hi in v.fb)


def _round_boxes(x: float, y: float, r: float, z0: float, z1: float, n: int = 8) -> tuple[A.Box, ...]:
    """圆柱的外包：切成 n 条，每条按最宽处算（只会偏大）"""
    out = []
    for k in range(n):
        a, b = -r + 2 * r * k / n, -r + 2 * r * (k + 1) / n
        w = r if a < 0 < b else math.sqrt(max(r * r - min(abs(a), abs(b)) ** 2, 0.0))
        out.append(A.Box((x + a, y - w, z0), (x + b, y + w, z1)))
    return tuple(out)


def _supports(t: Try, v: View, pts, pool, plate, pl, slim: bool = False) -> str | None:
    """pts：[(x, y, 高)]。目录支承钉有这个高度的用目录件，没有的做定高支承柱"""
    cat = {round(h, 3): (dp, cid) for h, dp, cid in reversed(EP.rest_choices(pool, plate))}
    for k, (x, y, z) in enumerate(pts):
        if round(z, 3) in cat:
            D, cid = cat[round(z, 3)]
            what = f"支承钉 {S.short(cid)}"
        else:
            mk = EP.rest_post(z, plate, slim)
            if mk.comp is None:
                return mk.why
            cid, D = mk.comp["id"], mk.comp["params"]["contact_diameter_mm"]["value"]
            t.made[cid] = mk.comp
            what = f"定高支承柱 {S.short(cid)}（要做）"
        name, box = f"支承{k + 1}", A.Box((x - D / 2, y - D / 2, 0.0), (x + D / 2, y + D / 2, z))
        D = max(D, float(pool[cid]["params"]["length_mm"]["value"])) if cid in pool else D       # 目录件是六角的，按对角算
        if _hits(v, A.Box(box.lo, (box.hi[0], box.hi[1], z - GAP_MM))):
            return f"{name}碰到零件别的地方"
        t.pieces.append(S.Piece(name, cid, "rest_pad", "support", (_cell(pl, x, y),), (x, y, 0.0), 0, _round_boxes(x, y, D / 2, 0.0, z), name, cid in t.made))
        t.rows.append(M.Row(name, "support", M.contact_of("rest_pad"), (x, y, z), (0.0, 0.0, 1.0), cid, "rest_pad", True, True))
        t.steps.append(f"{name}：{what}拧进底板，顶面离底板 {z:g} mm")
    return None


def _vee(t: Try, v: View, e: End, out, plate, pl) -> str | None:
    """竖放 V 形块：在外圆 e 的 out 方向（单位向量，沿 ±x、±y）"""
    span = min(_p("contact_span_max_mm"), e.zs[1] - e.z - 5.0)
    if span < 10:
        return f"外圆 Ø{2 * e.R:g} 只有 {e.zs[1] - e.z:.3g} mm 高，V 形块碰不够"
    mk, u = EP.v_upright(round(2 * e.R, 4), e.z, span, plate)
    if mk.comp is None:
        return mk.why
    span = min(u.H, e.zs[1]) - e.z - 5.0
    ap = e.R * math.sqrt(2)                                 # 尖点到外圆轴线
    rot = S._rot_of((-out[0], -out[1], 0.0))                # 元件 +x 指向零件
    cx, cy = e.c[0] + out[0] * (ap + u.apex()), e.c[1] + out[1] * (ap + u.apex())
    boxes = tuple(S._elem_box(lo, hi, (cx, cy, 0.0), rot) for lo, hi in u.solids(V_SLICES))
    if any(_hits(v, b, (e.c, e.R)) for b in boxes):
        return "V 形块碰到零件别的地方"
    if not _loads(v, boxes):
        return "零件从上面放不下去，被 V 形块挡住"
    for p in t.pieces:                                      # 支承都是圆的：按圆到 V 面的距离查，查过的和 V 形块算一组
        if p.role == "support":
            q = (p.origin[0] - e.c[0], p.origin[1] - e.c[1])
            s_, w_ = ap - (q[0] * out[0] + q[1] * out[1]), abs(-q[0] * out[1] + q[1] * out[0])
            r_ = max(b.hi[1] - b.lo[1] for b in p.boxes) / 2 + GAP_MM
            if not ((s_ - w_) / math.sqrt(2) >= r_ or s_ - r_ >= u.h or w_ - r_ >= u.W / 2):
                return "V 形块碰到支承"
            p.group = "V 形块"
    pos = [A._rot(-u.L / 2 + u.e / 2, y, rot) for y in (-u.ys, u.ys)]
    cid, zc = mk.comp["id"], e.z + 5.0 + span * _p("contact_height_frac")
    t.made[cid] = mk.comp
    t.pieces.append(S.Piece("V 形块", cid, "v_block", "locate", tuple(_cell(pl, cx + a, cy + b) for a, b in pos), (cx, cy, 0.0), rot, boxes, "V 形块", True, mk.why))
    s = math.sqrt(0.5)
    for k, sg in enumerate((1, -1)):
        n = (s * (out[0] - sg * out[1]), s * (out[1] + sg * out[0]))           # 轴线指向接触线
        if not all(_touches(v, e, n, z) for z in (e.z + 5.0, zc, e.z + 5.0 + span)):
            return "V 形块要碰的地方不是完整的外圆面"
        t.rows.append(M.Row(f"V 形块-{'ab'[k]}", "locate", "short_v", (e.c[0] + e.R * n[0], e.c[1] + e.R * n[1], zc), (-n[0], -n[1], 0.0), cid, "v_block", True, True))
    t.steps.append(f"V 形块 {S.short(cid)}（要做）：两颗螺钉装在底板上，V 口对着外圆 Ø{2 * e.R:g}")
    t.geo.append(f"V 形块与外圆 Ø{2 * e.R:g}：只在两条竖线上碰，按几何保证，不按包络查")
    return None


def _stop(t: Try, v: View, at, toward, near, z_rng, stops, pl, plate, z_base: float = 0.0, under=None,
          name: str = "止转挡块", group: str = "挡块", use: str = "顶住零件防转", load: str = "放零件以前先把顶丝退回去") -> str | None:
    """可调挡块：顶丝沿 toward 顶在 at（x, y）上；z_rng：接触点能取的高度。under：垫在下面的等高支承"""
    ax = 0 if abs(toward[0]) > 0.5 else 1
    sgn = toward[ax]
    why = "可调挡块的顶丝高度落不到这个面上"
    for cid, e in stops:
        d_, K, hs, Fw, mnut, _s = e.adj
        if e.mount_thread is not None and A._norm_t(e.mount_thread) != A._norm_t(F._plate_thread(plate)[1]):
            continue
        for h, more in itertools.product(hs, range(0, 80, 5)):       # 本体尽量靠近零件，挡着了再往外挪
            ext = mnut + STOP_SLACK_MM + more
            z = z_base + h
            if ext > K - d_ or not (z_rng[0] + d_ / 2 <= z <= z_rng[1] - d_ / 2):
                continue
            c = [at[0], at[1]]
            c[ax] -= sgn * (ext + Fw / 2)
            env = A._adj_envelope(A.Placed(e, (c[0] - e.mount[0], c[1] - e.mount[1], z_base), 0), c, ax, sgn, z, ext, 1.0)
            if any(_hits(v, b, near) for b in env):
                why = "可调挡块碰到零件别的地方"
                continue
            back = A._adj_envelope(A.Placed(e, (c[0] - e.mount[0], c[1] - e.mount[1], z_base), 0), c, ax, sgn, z, mnut)          # 顶丝退到底再放零件
            if not _loads(v, back):
                why = "顶丝退回去以后，零件还是从上面放不下去"
                continue
            hole = _cell(pl, *c)
            boxes, ps = tuple(env), []
            if under is not None:
                rot = S._rot_of((toward[0], toward[1], 0.0))
                L, W = (float(under["params"][k]["value"]) for k in ("length_mm", "width_mm"))
                gx = float(next(q for q in under["ports"] if q["id"] == "grid_top")["frame"]["origin_mm"][0])
                o = A._rot(-gx, 0.0, rot)
                o = (c[0] + o[0], c[1] + o[1], 0.0)
                rb = S._elem_box((-L / 2, -W / 2, 0.0), (L / 2, W / 2, z_base), o, rot)
                if _hits(v, rb):
                    why = "垫挡块的等高支承碰到零件"
                    continue
                if not _loads(v, [rb]):
                    why = "垫挡块的等高支承挡着，零件从上面放不下去"
                    continue
                mt = next(q for q in under["ports"] if q["id"] == "mount")
                m0 = mt["frame"]["origin_mm"]
                hs_ = tuple(_cell(pl, o[0] + a, o[1] + b) for q in mt["spec"]["positions_mm"] for a, b in [A._rot(m0[0] + q[0], m0[1] + q[1], rot)])
                t.made[under["id"]] = under
                ps.append(S.Piece("挡块下的等高支承", under["id"], "support_block", "riser", hs_, o, rot, (rb,), group, True))
                t.steps.append(f"等高支承 {S.short(under['id'])}（要做）装在底板上，挡块拧在它顶面的螺纹孔里")
            t.pieces += [*ps, S.Piece(name, cid, "stop", "locate", () if ps else (hole,), (c[0], c[1], z_base), 0, boxes, group, False)]
            t.rows.append(M.Row(name, "locate", M.contact_of("stop"), (at[0], at[1], z), (float(toward[0]), float(toward[1]), 0.0), cid, "stop", True, True))
            t.steps.append(f"可调挡块 {S.short(cid)}：顶丝离底板 {z:g} mm，从本体平面伸出 {ext:g} mm，{use}，锁紧。{load}")
            return None
    return why


def _land_share(p, u, land, poly, n: int = 12) -> float:
    """鼻端凸台有多少压在面上：壁靠着外边，凸台会伸出外圆一点"""
    k = 0
    for i, j in itertools.product(range(n), range(n)):
        a, b = ((i + 0.5) / n - 0.5) * land[0], ((j + 0.5) / n - 0.5) * land[1]
        k += S._inside((p[0] + a * u[0] - b * u[1], p[1] + a * u[1] + b * u[0]), poly, 0.0)
    return k / n / n


ROOM = "压板往外伸，底板最大一档也装不下"


def _foot_on(near, sm, stud, u, d: float) -> bool:
    """调高螺钉直接顶在底板上的，脚踩不踩板上现成的孔"""
    s = F.strap_setting(sm)
    return bool(s and s["landing"] == "plate") and near.under((stud[0] - s["b"] * u[0], stud[1] - s["b"] * u[1]), s["keep"] + d / 2)


def _straps(t: Try, v: View, press, pool, plate, pl, cache_: dict, room: tuple[float, float] | None = None) -> list | str:
    """room：整套夹具连孔边最多占多大（x, y），超了的摆法当场不要；不给就不管。
    press：[(x, y, 高, 面号, 朝外的方向)]，每个点一块压板；深度优先，互相躲开。面号 None：压在横放外圆的顶上，只碰一条线，不查压上多少"""
    d = F.thread_d(F._plate_thread(plate)[1])
    fixed, phase = [b for p in t.pieces for b in p.boxes], cache_.get("phase") or (press[0][:2] if press else (0.0, 0.0))
    near = cache_.get("near") if EP.GRID else None         # 板上现成的孔（ADR-0260 S31）
    drill = lambda ps: [pl.hole(*h) for p in ps for h in p.holes if p.role != "heel"]
    apart = lambda a, b: all(math.dist(p, q) >= 2.0 * d - 1e-6 for p in a for q in b)                # 开孔表：孔边相距不小于 1d
    fixed_h = drill(t.pieces)
    opts, why = [], "压板都碰零件"
    for k, (x, y, z, face, out) in enumerate(press):
        got = []
        for u in sorted(DIRS, key=lambda q: q[0] * out[0] + q[1] * out[1]):            # 从外往里伸的先
            n = 0
            for a in REACH if not EP.GRID else sorted(REACH, key=lambda a: (not (near and near.hit((x - u[0] * a, y - u[1] * a))), EP.off_grid((x - u[0] * a, y - u[1] * a), phase), a)):
                bc = _cell(pl, x - u[0] * a, y - u[1] * a)
                bx, by = x - u[0] * a, y - u[1] * a
                if _hits(v, A.Box((bx - d / 2, by - d / 2, 0.0), (bx + d / 2, by + d / 2, z))):
                    continue
                r, w = S._strap(f"压板{k + 1}", f"压板{k + 1}", plate, pl, pool, bc, (float(u[0]), float(u[1]), 0.0), z, float(a), cache_)
                if r is None:
                    why = w
                    continue
                ps, sm = r
                if abs(float(sm.comp["params"]["clamp_reach_mm"]["value"]) - a) > 1e-6:
                    continue
                land = tuple(float(sm.comp["params"][q]["value"]) for q in ("nose_land_length_mm", "nose_land_width_mm"))
                key = ("land", x, y, u, land, face, v.m, v.off)
                if face is not None and key not in cache_:
                    cache_[key] = _land_share((x, y), u, land, v.poly(face))
                if face is not None and cache_[key] < _p("land_min_share") - 1e-9:
                    why = "压板鼻端的凸台压在面上的不够多"
                    break
                bs = [b for p in ps for b in p.boxes]
                if any(_hits(v, b) for b in bs) or any(A._overlap(b, q) for b in bs for q in fixed) or not apart(drill(ps), fixed_h):
                    why = f"压板{k + 1}碰到零件或别的件"
                    continue
                if near and (any(near.bad(h) for h in drill(ps)) or _foot_on(near, sm, (bx, by), u, d)):
                    why = f"压板{k + 1}的孔离板上现成的孔太近，或调高螺钉踩到孔"
                    continue
                got.append((ps, sm, bs, (x, y, z), drill(ps)))
                n += 1
                if n == 3:                                   # 同一个方向最多留三种伸出量
                    break
        if not got:
            return why
        if EP.GRID:                                         # 孔落在格点上多的先（ADR-0260 S31）
            got.sort(key=lambda o: (near.fresh(o[4]) if near else 0, sum(EP.off_grid(h, phase) for h in o[4])))
        opts.append(got)
    left, tight = [DFS_MAX], [False]

    def span(b0, o):                                        # 占地：件的外包、零件、孔边各留 2d
        xs = [b0[0], b0[1], *(q for b in o[2] for q in (b.lo[0], b.hi[0])), *(q for h in o[4] for q in (h[0] - 2 * d, h[0] + 2 * d))]
        ys = [b0[2], b0[3], *(q for b in o[2] for q in (b.lo[1], b.hi[1])), *(q for h in o[4] for q in (h[1] - 2 * d, h[1] + 2 * d))]
        return min(xs), max(xs), min(ys), max(ys)
    base = None
    if room is not None:
        bs = [*fixed, *(A.Box(*b) for b in v.fb)]
        base = span((bs[0].lo[0], bs[0].hi[0], bs[0].lo[1], bs[0].hi[1]), (None, None, bs, None, fixed_h))

    def go(k: int, sel: list, at):
        if k == len(opts):
            return sel
        for o in opts[k]:
            left[0] -= 1
            if left[0] < 0:
                return None
            now = None if at is None else span(at, o)
            if now is not None and (now[1] - now[0] > room[0] or now[3] - now[2] > room[1]):
                tight[0] = True
                continue
            if all(apart(s[4], o[4]) and not any(A._overlap(a, b) for a in s[2] for b in o[2]) for s in sel) and (r := go(k + 1, [*sel, o], now)) is not None:
                return r
        return None
    return go(0, [], base) or (ROOM if tight[0] else f"{ {3: '三'}.get(len(opts), len(opts)) }块压板互相躲不开")


# ---------------------------------------------------------------- 三种定法
def _press(v: View, e: End, ang: float, margin: float):
    r = e.ring
    o = (math.cos(math.radians(ang)), math.sin(math.radians(ang)))
    p = (e.c[0] + r * o[0], e.c[1] + r * o[1])
    top = column(v, p, e, margin)
    return None if top is None else (p[0], p[1], top[1], top[0], o)


def _triples(good: Sequence[float]) -> list[tuple]:
    """三个支承角：三角形离中心最近的边越远越稳；同样稳的取角号小的"""
    def inr(t):
        g = [(t[(k + 1) % 3] - t[k]) % 360 for k in range(3)]
        return min(math.cos(math.radians(x / 2)) for x in g) if max(g) < 180 else -1.0
    ts = [t for t in itertools.combinations(sorted(good), 3) if inr(t) > 0.15]
    return sorted(ts, key=lambda t: (-round(inr(t), 6), t))


def _layouts(fid: str, v: View, margin: float, why: list[str]):
    """逐个给出 (端面离底板要抬到的说明, 支承/压紧点, 摆定位件的函数)"""
    if fid == "endcyl-VS":
        for a, b in itertools.permutations(v.ends, 2):       # a：放 V 的那头
            dx, dy = b.c[0] - a.c[0], b.c[1] - a.c[1]
            dist = math.hypot(dx, dy)
            if min(abs(dx), abs(dy)) > 0.01 or dist < a.R + b.R:
                why.append("两头外圆的轴线连线不沿零件坐标轴（这一版不放），或者离得太近")
                continue
            if abs(a.z - b.z) > _p("face_level_diff_max_mm"):
                why.append(f"两头端面差 {abs(a.z - b.z):.4g} mm，太多")
                continue
            e, f = (round(dx / dist), round(dy / dist)), (-round(dy / dist), round(dx / dist))
            ang = math.degrees(math.atan2(e[1], e[0]))
            for two, one, away in ((a, b, ang), (b, a, ang + 180)):     # 哪头两个支承；另一头的支承放在最外侧
                pts = [(two, _press(v, two, ang + 90, margin)), (two, _press(v, two, ang - 90, margin)), (one, _press(v, one, away, margin))]
                if any(q is None for _, q in pts):
                    why.append("壁上找不到上下一路是实体的压紧点")
                    continue
                for sg in (1, -1):
                    yield pts, ("VS", a, b, (-e[0], -e[1]), (f[0] * sg, f[1] * sg))
        return
    for e in v.ends:
        good = [q for q in range(0, 360, STEP_DEG) if _press(v, e, q, margin) is not None]
        ts = _triples(good)
        if not ts:
            why.append(f"外圆 Ø{2 * e.R:g} 的端面上，找不到三个围得住中心、上下一路是实体的支承点")
            continue
        if fid == "endcyl-V":
            if len(v.ends) != 1 or S._non_revolved_above(v.geom, v.m, {"axis_point": v.geom["faces"][e.side[0]]["axis_point"], "axis_dir": v.geom["faces"][e.side[0]]["axis_dir"]}, -math.inf):
                why.append("零件不是绕这个外圆的回转件，只靠一个 V 形块止不住转")
                continue
            for t in ts[:4]:
                for out in DIRS:
                    yield [(e, _press(v, e, q, margin)) for q in t], ("V", e, out)
        elif e.bore is None:
            why.append("端面上没有同轴的孔，定位盘插不进")
        else:
            for t in ts[:3]:
                yield [(e, _press(v, e, q, margin)) for q in t], ("DS", e, t)


def _side_points(v: View, e: End):
    """止转挡块能顶的竖直平面和别的竖直外圆：[(点 xy, 顶的方向, 贴着的圆柱, 高度范围, 离轴线的力臂)]，力臂大的先"""
    out, need = [], _p("turn_arm_min_frac") * e.R
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] != "plane":
            continue
        n = S._rot(v.m, f["normal"])
        for ax in (0, 1):
            if abs(abs(n[ax]) - 1) > 1e-6:
                continue
            o, lo, hi = 1 - ax, *v.fb[i]
            for s in (1, -1):
                for fr in (0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3):
                    w = e.c[o] + s * fr * max(hi[o] - e.c[o], e.c[o] - lo[o])
                    if abs(w - e.c[o]) < need:
                        continue
                    pp = S._face_poly(v.geom, i, v.m, v.off, ax)
                    zs = [lo[2] + (hi[2] - lo[2]) * k / 60 for k in range(61)]
                    ok = [z for z in zs if S._inside((w, z), pp, 6.0)]
                    if ok:
                        at = [0.0, 0.0]
                        at[ax], at[o] = lo[ax], w
                        tw = [0, 0]
                        tw[ax] = -round(n[ax])
                        out.append((tuple(at), tuple(tw), None, (ok[0], ok[-1]), abs(w - e.c[o])))
    return sorted(out, key=lambda q: (q[3][0], -q[4]))


def _build(kind, v: View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_) -> tuple[Try, list] | str:
    t = Try()
    if kind[0] == "DS":
        _, e, angs = kind
        mk, sd = EP.step_disc(2 * e.bore[0], e.bore[1], 2 * e.R, angs, (e.ring, e.R - e.ri), plate)
        if mk.comp is None:
            return mk.why
        if abs(e.z - sd.h1) > ON_MM:
            return "这个端面不是最低的，定位盘托不到"
        cid = mk.comp["id"]
        t.made[cid] = mk.comp
        body = A.Box((e.c[0] - sd.od / 2, e.c[1] - sd.od / 2, 0.0), (e.c[0] + sd.od / 2, e.c[1] + sd.od / 2, sd.h1 - GAP_MM))
        if _hits(v, body):
            return "定位盘碰到零件别的地方"
        t.pieces.append(S.Piece("定位盘", cid, "locating_disc", "locate", tuple(_cell(pl, e.c[0] + x, e.c[1] + y) for x, y in sd.screws), (*e.c, 0.0), 0,
                                (A.Box(body.lo, (body.hi[0], body.hi[1], sd.h1)),
                                 A.Box((e.c[0] - e.bore[0], e.c[1] - e.bore[0], sd.h1), (e.c[0] + e.bore[0], e.c[1] + e.bore[0], sd.h1 + sd.spigot))), "定位盘", True, mk.why))
        for k, (_e, q) in enumerate(pts):
            t.rows.append(M.Row(f"支承{k + 1}", "support", M.contact_of("rest_pad"), (q[0], q[1], e.z), (0.0, 0.0, 1.0), cid, "locating_disc", True, True))
        zc = e.z + sd.spigot / 2
        t.rows += [M.Row("止口-1", "locate", "short_pin", (*e.c, zc), (1.0, 0.0, 0.0), cid, "locating_disc", True, False),
                   M.Row("止口-2", "locate", "short_pin", (*e.c, zc), (0.0, 1.0, 0.0), cid, "locating_disc", True, False)]
        t.steps.append(f"定位盘 {S.short(cid)}（要做）：三颗螺钉装在底板上，孔套进止口，端面落在三个凸台上")
        t.geo.append(f"定位盘止口与孔 Ø{2 * e.bore[0]:g}：名义相等，配合出图定；伸进孔 {sd.spigot:.3g} mm，不按包络查")
        w, d = "零件上没有离轴线够远的竖直平面，止不住转", F.thread_d(F._plate_thread(plate)[1])
        best = None
        for at, tw, near, zr, arm in _side_points(v, e)[:12]:
            tops = [None, *range(int(F.riser_min_height(d)), int(F.RISER_H_MAX_MM) + 1, 5)]
            for hb in tops:
                if hb is not None and not any(zr[0] <= hb + h <= zr[1] for _c, s_ in stops for h in s_.adj[2]):
                    continue
                rm = None if hb is None else F.riser_block_rear(float(hb), plate).comp
                if hb is not None and rm is None:
                    continue
                t2 = Try(list(t.pieces), list(t.rows), dict(t.made), list(t.steps), list(t.geo))
                w2 = _stop(t2, v, at, tw, near, zr, stops, pl, plate, float(hb or 0.0), rm)
                if w2 is not None:
                    w = w2 if "落不到" not in w2 or w.startswith("零件上没有") else w
                    continue
                st = _straps(t2, v, [q for _, q in pts], pool, plate, pl, cache_)
                if isinstance(st, str):
                    w = st
                    continue
                best = (t2, st)
                break
            if best:
                return best
        return w
    if w := _supports(t, v, [(q[0], q[1], e.z) for e, q in pts], pool, plate, pl):
        return w
    if kind[0] == "VS":
        _, a, b, out, tw = kind
        if w := _vee(t, v, a, out, plate, pl):
            return w
        at = (b.c[0] - tw[0] * b.R, b.c[1] - tw[1] * b.R)
        if w := _stop(t, v, at, tw, (b.c, b.R), (b.zs[0], b.zs[1]), stops, pl, plate):
            return w
        if not _touches(v, b, (-tw[0], -tw[1]), t.rows[-1].point[2]):
            return "挡块要顶的地方不是完整的外圆面"
    elif w := _vee(t, v, kind[1], kind[2], plate, pl):
        return w
    st = _straps(t, v, [q for _, q in pts], pool, plate, pl, cache_)
    return st if isinstance(st, str) else (t, st)


WORDS = ("零件端面朝下放上，靠紧定位件", "压在壁的正上方")


def _fill(out: S.Placement, v: View, t: Try, st: list, plate, axis_c, words=WORDS) -> None:
    out.ok, out.plate, out.rotation, out.offset = True, plate["id"], v.m, v.off
    lo, hi = (tuple(f(b[j][k] for b in v.fb) for k in range(3)) for j, f in ((0, min), (1, max)))
    out.part_boxes = [A.Box(lo, hi)]
    out.pieces = [*t.pieces, *[p for s in st for p in s[0]]]
    out.designed = dict(t.made)
    out.axis = ((axis_c[0], axis_c[1], min(e.z for e in v.ends)), (0.0, 0.0, 1.0))
    out.by_geometry = list(t.geo)
    rows = list(t.rows)
    for k, (_ps, sm, _b, pt, _h) in enumerate(st):
        out.designed[sm.comp["id"]] = sm.comp
        if sm.setting:
            out.straps[sm.comp["id"]] = F.strap_setting(sm)
        if sm.riser is not None:
            out.designed[sm.riser["id"]] = sm.riser
        rows.append(M.Row(f"压板{k + 1}", "clamp", M.contact_of("clamp_strap"), pt, (0.0, 0.0, -1.0), sm.comp["id"], "clamp_strap", False, True))
        ck = next(c for c in sm.checks if c.id == "strap_clamp_force")
        out.clamp_force.append(f"压板{k + 1}：{ck.text}")
        out.clamp_force_n.append(ck.value)
    out.system = S._system(v.geom, plate["id"], out.pieces, rows)
    out.steps = [f"底板 {S.short(plate['id'])}", *t.steps, words[0],
                 *(f"{ps[0].name}（{S.short(ps[0].comp_id)}，要做）{words[1]}、高 {pt[2]:.4g} mm，正下方是{words[2] if len(words) > 2 else '支承'}。" for ps, _sm, _b, pt, _h in st)]


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None) -> S.Placement:
    """按模板放件。plates：按零件开孔的底板，每种螺纹一块（够大的一档）；hold：放好的一套 → 夹得住倍数（不给就取第一套放得下的）；
    need：倍数到了这个数，螺纹更大的底板就不试了"""
    out = S.Placement(fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(NEED)
        return out
    pool, margin = S._pool(comps, cands), float(_p("wall_margin_mm")) - CHORD_MM
    stops = S._stops(pool, stock)
    why: list[str] = []
    best = None
    tried = 0
    views = []
    for ax, sg in itertools.product(range(3), (-1.0, 1.0)):
        dn = [0.0, 0.0, 0.0]
        dn[ax] = sg
        v = view(geom, dn)
        if v is None or len(v.ends) < (2 if fid == "endcyl-VS" else 1):
            continue
        views.append(v)
    if not views:
        out.why.append("没有认出轴线竖直、下端是平端面的外圆" + ("两处" if fid == "endcyl-VS" else ""))
        return out
    for plate in sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2]):
        if best is not None and need is not None and best[0] is not None and best[0] >= need:
            break
        cache_: dict = {"force_need_n": strap_force_n, "series": series}
        for v0 in views:
            low = min(b[0][2] for b in v0.fb)
            for z0 in _heights(fid, v0, pool, plate):
                lo, hi = (tuple(f(b[j][k] for b in v0.fb) for k in (0, 1)) for j, f in ((0, min), (1, max)))
                e0 = min(e.z for e in v0.ends)
                if low - e0 + z0 < 2.0:                     # 零件别的地方离底板至少 2 mm
                    continue
                v = moved(v0, (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, z0 - e0))
                n_ok = 0
                for pts, kind in _layouts(fid, v, margin, why):
                    got = _finish(out.family, kind, v, pts, plate, pool, stops, margin, cache_)
                    tried += 1
                    if isinstance(got, str):
                        why.append(got)
                        continue
                    n_ok += 1
                    s = hold(got) if hold else None
                    if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                        best = (s, got)
                    if hold is None:
                        return got
                if n_ok:                                    # 这个高度放得下，不再抬高
                    break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["放不下"]
        return out
    best[1].notes.append(f"端面加圆柱的模板（{fid}）：试了 {tried} 种摆法，取示意载荷下夹得住倍数最大的一种")
    return best[1]


def _heights(fid: str, v: View, pool, plate) -> list[float]:
    """低的那头端面离底板多高：定位盘由盘定；别的取目录支承钉的高度"""
    if fid == "endcyl-DS":
        d = F._plate_thread(plate)[2]
        return [EP._ceil5(F.SHCS_HEAD_MM[d][1] + 0.5 + 0.5 * d)]
    hs = sorted({h for h, _, _ in EP.rest_choices(pool, plate)})
    return hs or [EP.POST_H_MIN_MM]


def _finish(family: str, kind, v: View, pts, plate, pool, stops, margin, cache_, build=None, words=WORDS, pl=None) -> S.Placement | str:
    """在大底板上摆好，再换成装得下的最小一档、摆到板中间，重放一遍。pl：试摆用的板面（不给就是这块底板）"""
    pl = pl or A.plate_info(plate)
    got = (build or _build)(kind, v, pts, plate, pl, pool, stops, 0.0, margin, cache_)
    if isinstance(got, str):
        return got
    t, st = got
    d = F._plate_thread(plate)[2]
    pcs = [*t.pieces, *[p for s in st for p in s[0]]]
    xs, ys = [], []
    for b in [b for p in pcs for b in p.boxes] + [A.Box(*b) for b in v.fb]:
        xs += [b.lo[0], b.hi[0]]
        ys += [b.lo[1], b.hi[1]]
    for p in pcs:
        for h in p.holes:
            x, y = pl.hole(*h)
            xs += [x - 2 * d, x + 2 * d]
            ys += [y - 2 * d, y + 2 * d]
    lx, wy = max(xs) - min(xs), max(ys) - min(ys)
    size = F.drill_size(lx, wy)
    if size is None:
        return f"夹具占 {lx:.0f} × {wy:.0f} mm，按零件开孔的底板最大一档也装不下"
    if lx < wy and (wy > size[1] + 1e-6 or lx > size[0] + 1e-6):       # 板的长边沿 x：长向不在 x 的要大一档
        size = next(((L, W) for L in F.DRILL_LENGTHS for W in F.DRILL_WIDTHS if L >= W and L >= lx and W >= wy), None)
        if size is None:
            return f"夹具占 {lx:.0f} × {wy:.0f} mm，按零件开孔的底板装不下"
    dx, dy = -(max(xs) + min(xs)) / 2, -(max(ys) + min(ys)) / 2
    small = F.drilled_plate(*size, plate).comp
    pl2, v2 = A.plate_info(small), moved(v, (dx, dy, 0.0))
    mb = lambda b: A.Box((b.lo[0] + dx, b.lo[1] + dy, b.lo[2]), (b.hi[0] + dx, b.hi[1] + dy, b.hi[2]))

    def mp(p: S.Piece) -> S.Piece:
        return replace(p, holes=tuple(_cell(pl2, pl.hole(*h)[0] + dx, pl.hole(*h)[1] + dy) for h in p.holes),
                       origin=(p.origin[0] + dx, p.origin[1] + dy, p.origin[2]), boxes=tuple(mb(b) for b in p.boxes))
    old, new = S.short(plate["id"]), S.short(small["id"])
    named = lambda c: json.loads(json.dumps(c, ensure_ascii=False).replace(plate["id"], small["id"]).replace(old, new))    # 出处里写的底板换成最后用的
    t.pieces, t.rows = [mp(p) for p in t.pieces], [replace(r, point=(r.point[0] + dx, r.point[1] + dy, r.point[2])) for r in t.rows]
    t.made = {k: named(c) for k, c in t.made.items()}
    st = [([mp(p) for p in ps], replace(sm, comp=named(sm.comp), riser=named(sm.riser) if sm.riser else None), None, (pt[0] + dx, pt[1] + dy, pt[2]), None) for ps, sm, _b, pt, _h in st]
    out = S.Placement(family)
    out.plate_comp = small
    c0 = pts[0][0].c
    _fill(out, v2, t, st, small, (c0[0] + dx, c0[1] + dy), words)
    out.clashes = clashes(v2, out.pieces, small) + floating(out)
    return out if not out.clashes else "复核没过：" + "；".join(out.clashes[:3])


def clashes(v: View, pieces, plate) -> list[str]:
    """放好以后再查一遍：件与件、伸出底板、开孔间距（件与零件在摆的时候逐件查过）"""
    pl = A.plate_info(plate)
    out = S._clash_pairs(pieces, [], pl)
    uses = [(h, False, p.name) for p in pieces for h in p.holes if p.role != "heel"]
    return out + F.drilled_holes(plate, uses)[1]


def floating(p: S.Placement) -> list[str]:
    """支承接触点要正好在一个件的顶面上：差了就是悬空"""
    tops = [(b, b.hi[2]) for q in p.pieces if q.role in ("support", "locate") for b in q.boxes]
    return [f"{r.name} 悬空：接触点高 {r.point[2]:.4g} mm，下面没有件托着" for r in p.system.rows if r.role == "support"
            and not any(abs(z - r.point[2]) < 0.01 and all(b.lo[k] - 0.01 <= r.point[k] <= b.hi[k] + 0.01 for k in (0, 1)) for b, z in tops)]


__all__ = ["FAMILIES", "End", "View", "column", "place", "table", "view"]

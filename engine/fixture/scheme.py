"""方案族模板直接放件（ADR-0260 S5）：轴类（shaft-V：两个 V 形块 + 端面挡块 + V 上压紧）、盘套类（disc-H：孔定心 + 端面三点支承 +
端面压紧）按模板把元件直接落在孔系底板的格点上，不走拼装搜索。

纯函数：只读本仓库的规则表（经 family、matrices），不联网、不调 AI、不读文件。输入是零件几何（fixture-part-geometry/1）、
T1 的识别结果、底板和元件（组件字典）。坐标：底板坐标，原点在底板顶面中心，z 从底板顶面往上量（同 assemble）。

- 零件按回转体查碰撞：同轴的整圈外圆面（有一条整圆棱）给出该轴段的真实半径；没有整圈外圆面的轴段（齿轮、非圆部分）
  按零件外包长方体的截面算（只多不少）。V 形块 V 脊与它托的那一段、定心销与它插的孔不按包络查（包络必然相交），
  按几何保证：90° V 托直径 D 只在两条接触线上碰（族 R2 的 Dmin ≥ v/2），销径不大于孔径。
- 每个设计值写出处：元件族的规则号（family 生成时写进元件），或本模块里写明的理由（下面各常量）。
- 缺数据判 unknown；夹得住要切削载荷，没有就判不了（不造载荷）。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from engine.fixture import assemble as A
from engine.fixture import autoplan as AP
from engine.fixture import family as F
from engine.fixture import matrices as M
from engine.fixture import topology as T
from engine.result import FAIL, PASS, UNKNOWN, WARN, CheckResult, Finding, worst

FAMILIES = ("shaft-V", "disc-H")
ITEMS = ("面向成组夹具的设计", "装得上", "夹得住", "刀够得着不碰", "变形可接受", "库里的件够不够拼")
SOURCES = ("库存现有", "补同型号", "要买（目录件）", "要做（自研设计件）", "底板（库存没登记件数）")
TOL = 1e-6
AXIS_TOL_MM = 1e-3          # 同轴：轴线距离容差（同 topology.POS_TOL_MM）
TG_STEPS = 12               # V 块槽底按族 R4 的 5 mm 一档往上试几档（12 档 = 抬高 55 mm 为止；再高的轴这一版不放）
BOLT_ROWS_TRY = 4           # 压板螺钉离零件最多试几个孔距（再远压板太长，交给族规则判之前先停）
PAD_ANGLES = (0.0, 120.0, 240.0)   # 端面三点支承：同一圆上均分 120°（教材做法：三点围住压紧力、离边一样远）
PAD_TURN_DEG = 15.0         # 三点落不进端面（端面不整圈）时，整组每次转 15° 再试，最多转一圈


# ---------------------------------------------------------------- 结果
@dataclass
class Piece:
    """放好的一件（或一组同装的件：压板连后端支承钉、等高支承记成几件，同一 group 不互相查碰撞）"""

    name: str
    comp_id: str
    kind: str
    role: str                                   # locate | support | clamp | heel | riser | board | pin
    holes: tuple[tuple[int, int], ...]
    origin: tuple[float, float, float]          # 元件原点（底面中心，底板坐标）
    rot: int
    boxes: tuple[A.Box, ...]
    group: str
    made: bool
    note: str = ""
    part_free: tuple[int, ...] = ()             # 不按包络和零件查的盒子序号（V 脊、定心销：按几何保证）

    def z_range(self) -> tuple[float, float]:
        return (min(b.lo[2] for b in self.boxes), max(b.hi[2] for b in self.boxes))

    def to_json(self) -> dict:
        lo, hi = self.z_range()
        return {"name": self.name, "id": self.comp_id, "kind": self.kind, "role": self.role, "holes": [list(h) for h in self.holes],
                "origin": [round(v, 4) for v in self.origin], "rot": self.rot, "z_range": [round(lo, 4), round(hi, 4)],
                "boxes": [[[round(v, 4) for v in b.lo], [round(v, 4) for v in b.hi]] for b in self.boxes],
                "made": self.made, "note": self.note}


@dataclass
class Placement:
    family: str
    ok: bool = False
    plate: str | None = None
    pieces: list[Piece] = field(default_factory=list)
    system: M.System | None = None
    axis: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None
    press_polys: tuple = ()                               # 压紧的平面（以孔轴线为原点）：鼻端凸台要整个在里面（ADR-0260 S14）；压回转面最高处的不给
    rotation: tuple | None = None               # 零件坐标 → 底板坐标的转动（带符号的置换阵）
    offset: tuple[float, float, float] | None = None
    part_boxes: list[A.Box] = field(default_factory=list)
    items: dict[str, CheckResult] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    clashes: list[str] = field(default_factory=list)
    by_geometry: list[str] = field(default_factory=list)   # 不按包络、按几何保证的接触对
    designed: dict[str, dict] = field(default_factory=dict)
    straps: dict[str, dict] = field(default_factory=dict)  # 系列压板各调到哪 {元件 id: strap_setting}（ADR-0260 S16）
    missing: list[str] = field(default_factory=list)       # 缺件（库里没有、按孔配做顶上的）
    bom: dict[str, int] = field(default_factory=dict)
    bom_lines: list[dict] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    why: list[str] = field(default_factory=list)            # 放不下的原因
    clamp_force: list[str] = field(default_factory=list)
    clamp_force_n: list[float | None] = field(default_factory=list)   # 各压板压在零件上的力下限（与 system 里压板行同序）
    part_segs: list = field(default_factory=list)          # [(底板坐标长方体, 剖面段)]：最终复核碰撞用
    shade: list = field(default_factory=list)              # [(起, 止)]：沿轴哪几段被抱紧座整圈盖住，示意载荷不能放（ADR-0260 S35）
    lid: tuple | None = None                               # (x, y, 半径)：垫圈盖住的一圈，示意载荷不放在它下面（ADR-0260 S35）
    lids: list = field(default_factory=list)               # [(x, y, 半径, 顶高)]：螺钉头，比加工面高的，四周不放示意载荷（ADR-0260 S41）
    skip_part: object = None                                # 按几何保证、不按包络查的 (件, 盒子序号, 段)
    plate_comp: dict | None = None                          # 模板自己定的底板（按零件开孔的，ADR-0260 S18）；给的底板里没有它
    f3: object = None                                       # 示意载荷下的 F3 结果（clamping.Clamping）
    score: float | None = None                              # 挑摆法用的分：夹得住的倍数；压不压得坏判不了的给 0.01（ADR-0260 S24）


# ---------------------------------------------------------------- 坐标
def _frame(src, dst_axis: int, dst_sign: float):
    """带符号的置换阵 m（m[i][j]：零件轴 j → 底板轴 i），把零件方向 src（要沿坐标轴）转到底板 dst_sign·e[dst_axis]；
    行列式 +1（不镜像）。src 不沿坐标轴返回 None"""
    k = max(range(3), key=lambda i: abs(src[i]))
    if abs(src[k]) < 1 - 1e-6:
        return None
    m = [[0, 0, 0] for _ in range(3)]
    m[dst_axis][k] = int(math.copysign(1, src[k]) * dst_sign)
    rest_src = [j for j in range(3) if j != k]
    rest_dst = [i for i in range(3) if i != dst_axis]
    for i, j in zip(rest_dst, rest_src, strict=True):
        m[i][j] = 1
    det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
           + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    if det < 0:
        m[rest_dst[1]][rest_src[1]] = -1
    return tuple(tuple(r) for r in m)


def _rot(m, v) -> tuple[float, float, float]:
    return tuple(float(sum(m[i][j] * v[j] for j in range(3))) + 0.0 for i in range(3))


def _box(c1, c2) -> A.Box:
    return A.Box(tuple(min(a, b) for a, b in zip(c1, c2, strict=True)), tuple(max(a, b) for a, b in zip(c1, c2, strict=True)))


def _elem_box(lo, hi, center, rot: int) -> A.Box:
    """元件坐标长方体（xy 相对元件原点，z 从底板顶面量）→ 底板坐标（转角 90° 的倍数）"""
    a = A._rot(lo[0], lo[1], rot)
    b = A._rot(hi[0], hi[1], rot)
    return _box((center[0] + a[0], center[1] + a[1], lo[2]), (center[0] + b[0], center[1] + b[1], hi[2]))


def _rot_of(u) -> int:
    """元件 +x 转到底板方向 u（±x、±y）的转角"""
    return {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}[(round(u[0]), round(u[1]))]


# ---------------------------------------------------------------- 零件：回转体剖面
def _full_faces(geom: Mapping) -> set[int]:
    """有一条整圆棱（长 = 2πr）的圆柱面：整圈（同 topology 认孔壁、外圆的条件）"""
    out = set()
    for e in geom.get("edges", []):
        for i in e["faces"]:
            f = geom["faces"][i]
            if f["surface"] == "cylinder" and abs(e["length_mm"] - 2 * math.pi * f["radius_mm"]) <= 1e-3 * f["radius_mm"]:
                out.add(i)
    return out


def slabs(geom: Mapping, axis_point, axis_dir) -> list[tuple[float, float, float | None]]:
    """沿轴线的剖面：[(t0, t1, 半径或 None)]，t 是零件坐标在 axis_dir 上的投影（轴向位置）。半径取覆盖这一段的整圈同轴外圆面里最大的；
    没有整圈外圆面覆盖的段为 None（按外包截面算）。范围是零件外包在轴上的投影"""
    full = _full_faces(geom)
    d = axis_dir
    groups: dict[tuple[float, float], list[int]] = {}
    for i, f in enumerate(geom["faces"]):
        if f["surface"] != "cylinder" or f.get("inner") or abs(abs(sum(a * b for a, b in zip(f["axis_dir"], d))) - 1) > 1e-6:
            continue
        r_ = [f["axis_point"][k] - axis_point[k] for k in range(3)]
        t = sum(r_[k] * d[k] for k in range(3))
        if math.dist([r_[k] - t * d[k] for k in range(3)], (0, 0, 0)) > AXIS_TOL_MM:
            continue
        tc = sum(f["center"][k] * d[k] for k in range(3))        # 轴向位置按零件坐标在轴线上的投影（绝对值）
        groups.setdefault((round(f["radius_mm"], 4), round(tc, 4)), []).append(i)
    cyl = []
    for (r, tc), fs in groups.items():
        if not set(fs) & full:                         # 没有整圆棱：可能是齿根那样的几段圆弧，不用它的半径（被接缝切开的整圈也按外包算，偏安全）
            continue
        ln = sum(geom["faces"][i]["area_mm2"] for i in fs) / (2 * math.pi * r)
        cyl.append((tc - ln / 2, tc + ln / 2, r))
    lo, hi = geom["bbox_mm"]
    ts = [sum(c[k] * d[k] for k in range(3)) for c in itertools.product(*zip(lo, hi, strict=True))]
    tmin, tmax = min(ts), max(ts)
    cuts = sorted({tmin, tmax, *(max(tmin, min(tmax, x)) for a, b, _ in cyl for x in (a, b))})
    out = []
    for a, b in itertools.pairwise(cuts):
        if b - a < 1e-6:
            continue
        rs = [r for a2, b2, r in cyl if a2 <= a + 1e-4 and b2 >= b - 1e-4]
        out.append((a, b, max(rs) if rs else None))
    return out


def _part_boxes(sl, m, off, axis_point, axis_dir, bbox_plate: A.Box) -> list[tuple[A.Box, tuple[float, float, float | None]]]:
    """剖面 → 底板坐标的长方体（每段一块，带原来的段）；None 段取外包截面"""
    pa = _rot(m, axis_point)
    pa = tuple(pa[k] + off[k] for k in range(3))
    da = _rot(m, axis_dir)
    ax = max(range(3), key=lambda k: abs(da[k]))
    s = da[ax]
    out = []
    for t0, t1, r in sl:
        tp = sum(axis_point[k] * axis_dir[k] for k in range(3))
        a, b = sorted((pa[ax] + s * (t0 - tp), pa[ax] + s * (t1 - tp)))
        lo, hi = list(bbox_plate.lo), list(bbox_plate.hi)
        lo[ax], hi[ax] = a, b
        if r is not None:
            for k in range(3):
                if k != ax:
                    lo[k], hi[k] = pa[k] - r, pa[k] + r
        out.append((A.Box(tuple(lo), tuple(hi)), (t0, t1, r)))
    return out


def _face_poly(geom: Mapping, i: int, m, off, drop: int):
    """平面 i 的外轮廓和内孔（底板坐标，去掉第 drop 轴后的二维点）"""
    f = geom["faces"][i]
    if "outline" not in f:
        return None

    def tr(q):
        p = _rot(m, q)
        return tuple(p[k] + off[k] for k in range(3) if k != drop)
    return [tr(q) for q in f["outline"]], [[tr(q) for q in h] for h in f.get("holes", [])]


def _inside(pt, poly, margin: float) -> bool:
    outer, holes = poly
    if margin <= 0:                                       # 不留边：在外圈里、不在孔里就行，离边多远不用算
        return A._inside_poly(pt, outer) and not any(A._inside_poly(pt, h) for h in holes)
    if not A._inside_poly(pt, outer) or A._edge_dist(pt, outer) < margin - 1e-9:
        return False
    return all(not A._inside_poly(pt, h) and A._edge_dist(pt, h) >= margin - 1e-9 for h in holes)


# ---------------------------------------------------------------- 元件
def short(cid: str) -> str:
    """元件 id 的短名：自研件取型号（型号里有小数点），库里件取最后一段"""
    if cid.startswith("fixture_element.fap-design."):
        return cid[len("fixture_element.fap-design."):]
    return cid.rsplit(".", 1)[-1] if cid.startswith("fixture_element.") else cid


def _pool(comps: Mapping, cands: Mapping) -> dict:
    return {**dict(cands or {}), **dict(comps)}


def _kind(c: Mapping) -> str | None:
    return c.get("params", {}).get("element_kind", {}).get("value")


def _num(c: Mapping, k: str):
    return A._num(c, k) if k in c.get("params", {}) else None


def _clash_pairs(pieces: Sequence[Piece], part: Sequence[tuple[A.Box, tuple]], plate: A.Plate, skip_part=None) -> list[str]:
    """元件之间（不同组）、元件与零件的包络求交；元件伸出底板；占同一个孔。skip_part(piece, k, seg) 为真的不和那段零件查"""
    out = []
    for p, q in itertools.combinations(pieces, 2):
        if p.group == q.group:
            continue
        if set(p.holes) & set(q.holes):
            out.append(f"{p.name} 和 {q.name} 占同一个底板孔 {sorted(set(p.holes) & set(q.holes))}")
        elif any(A._overlap(a, b) for a in p.boxes for b in q.boxes):
            out.append(f"{p.name} 和 {q.name} 包络相交")
    for p in pieces:
        for k, b in enumerate(p.boxes):
            if k in p.part_free:
                continue
            for pb, seg in part:
                if skip_part is not None and skip_part(p, k, seg):
                    continue
                if A._overlap(b, pb):
                    out.append(f"{p.name} 和零件（轴段 {seg[0]:.4g}–{seg[1]:.4g}"
                               + (f"，外圆 Ø{2 * seg[2]:g}" if seg[2] else "，按外包截面") + "）包络相交")
                    break
        body = p.boxes[:1] if p.kind == "stop" else p.boxes
        if any(not A._on_plate(plate, b) for b in body):
            out.append(f"{p.name} 伸出底板")
    return out


def _strap(name: str, group: str, plate_json: Mapping, pl: A.Plate, pool: Mapping, bolt_cell, u, z: float, reach: float,
           cache: dict):
    """自研压板（clamp_strap_heel）：螺钉在 bolt_cell，鼻端朝 u（±x、±y），压紧点高 z。返回 ([件…], StrapMade) 或 (None, 原因)"""
    force = cache.get("force_need_n")                     # 夹紧力下限（ADR-0260 S5 第十一步；放件时记进 cache，None 不比）
    series = cache.get("series") or False
    key = (round(z, 6), round(reach, 6), plate_json["id"], force, series)
    if key not in cache:
        cache[key] = F.strap_for(z, reach, plate_json, pool, force, series=series)
    sm = cache[key]
    if sm.comp is None:
        return None, sm.why
    c = sm.comp
    Ls, w, t = (float(c["params"][k]["value"]) for k in ("length_mm", "width_mm", "height_mm"))
    a = float(c["params"]["clamp_reach_mm"]["value"])
    pos = c["ports"][0]["spec"]["positions_mm"]
    e = float(c["params"]["nose_land_length_mm"]["value"])     # 鼻端凸台：压紧点在它中心，板体底面比压紧点高 1 mm（R9，ADR-0260 S14）
    xb = Ls / 2 - a - e / 2
    z += F.LAND_H_MM
    rot = _rot_of(u)
    hx, hy = pl.hole(*bolt_cell)
    center = (hx - xb * u[0], hy - xb * u[1], 0.0)
    step = [(round(dx / pl.px), round(dy / pl.py)) for dx, dy in (A._rot(px - 0.0, py, rot) for px, py in pos)]
    holes = tuple((bolt_cell[0] + di, bolt_cell[1] + dj) for di, dj in step)
    if any(not (0 <= i < pl.nx and 0 <= j < pl.ny) for i, j in holes):
        return None, "压板后端的孔落到底板孔网外"
    d = F.thread_d(c["params"]["thread"]["value"])
    dk, kh = F.SHCS_HEAD_MM[d]
    boxes = [_elem_box((-Ls / 2, -w / 2, z), (Ls / 2, w / 2, z + t), center, rot),                        # 板体
             _elem_box((xb - d / 2, -d / 2, 0.0), (xb + d / 2, d / 2, z), center, rot),                  # 螺钉杆（板下）
             _elem_box((xb - dk / 2, -dk / 2, z + t), (xb + dk / 2, dk / 2, z + t + kh), center, rot)]   # 螺钉头（螺母按头算）
    nw, nc = (float(c["params"][k]["value"]) if k in c["params"] else 0.0 for k in ("nose_width_mm", "nose_length_mm"))
    if nc > 0:                                            # 鼻端窄条（ADR-0260 S10）：模板放件压紧点在板宽中线上，窄条居中
        boxes[0] = _elem_box((-Ls / 2, -w / 2, z), (Ls / 2 - nc, w / 2, z + t), center, rot)
        boxes.append(_elem_box((Ls / 2 - nc, -nw / 2, z), (Ls / 2, nw / 2, z + t), center, rot))
    if sm.foot is not None:
        boxes.append(_elem_box(sm.foot[0], sm.foot[1], center, rot))
    boxes += [_elem_box(lo, hi, center, rot) for lo, hi in sm.tops]            # 露出的螺柱、调高螺钉（系列压板）
    pieces = [Piece(name, c["id"], "clamp_strap", "clamp", holes[:1], center, rot, tuple(boxes), group, True, sm.why)]
    hr = 0.0
    if sm.riser is not None:
        hr = float(sm.riser["params"]["height_mm"]["value"])
        rb = _elem_box(sm.riser_box[0], sm.riser_box[1], center, rot)
        pieces.append(Piece(f"{name} 后端{'平顶垫块' if sm.setting else '等高支承'}", sm.riser["id"], "support_block", "riser", holes[2:4],
                            ((rb.lo[0] + rb.hi[0]) / 2, (rb.lo[1] + rb.hi[1]) / 2, 0.0), (rot + 90) % 360, (rb,), group, True))
    if sm.pad is None:                                    # 系列压板：调高螺钉顶在垫块或底板上，没有支承钉
        return (pieces, sm), ""
    pad = pool[sm.pad]
    b = -float(pos[1][0])
    hs = float(_num(pad, "height_mm"))
    pw = float(_num(pad, "length_mm"))
    pc = A._rot(xb - b, 0.0, rot)
    pcen = (center[0] + pc[0], center[1] + pc[1], hr)
    pieces.append(Piece(f"{name} 后端支承钉", sm.pad, "rest_pad", "heel", holes[1:2], pcen, 0,
                        (A.Box((pcen[0] - pw / 2, pcen[1] - pw / 2, hr), (pcen[0] + pw / 2, pcen[1] + pw / 2, hr + hs)),),
                        group, False))
    return (pieces, sm), ""


# ---------------------------------------------------------------- 轴：两个 V 形块 + 端面挡块 + V 上压紧
def _v_pieces(name: str, vc: Mapping, dims: F.VFlange, center, pl: A.Plate, cell, group: str) -> Piece:
    """V 块的包络：V 脊（整段高到 H）+ 两侧凸缘（高 tf）。V 脊是第 0 块（托的那段零件不按包络查）"""
    L, W, H, tf, rh = dims.L, dims.W, dims.H, dims.tf, dims.ridge_half
    cx, cy = center[0], center[1]
    ridge = A.Box((cx - L / 2, cy - rh, 0.0), (cx + L / 2, cy + rh, H))
    f1 = A.Box((cx - L / 2, cy - W / 2, 0.0), (cx + L / 2, cy - rh, tf))
    f2 = A.Box((cx - L / 2, cy + rh, 0.0), (cx + L / 2, cy + W / 2, tf))
    half = dims.k // 2
    holes = ((cell[0], cell[1] - half), (cell[0], cell[1] + half))
    return Piece(name, vc["id"], "v_block", "locate", holes, (cx, cy, 0.0), 0, (ridge, f1, f2), group, True, part_free=())


def v_contacts(name: str, x: float, y: float, z_axis: float, d: float) -> list[M.Row]:
    """90° V 形块托直径 d 的外圆（轴线沿 x、过 (y, z_axis)）：两斜面各一个接触点（短 V，取 V 长中点 x），
    法向是斜面法向（指向零件）：(0, ±1/√2, 1/√2)；接触点离轴线 d/2、在轴线下方 45°（接触签名表 short_v）"""
    r = d / 2 / math.sqrt(2)
    s = math.sqrt(0.5)
    return [M.Row(f"{name}-a", "locate", "short_v", (x, y - r, z_axis - r), (0.0, s, s), name, "v_block", True, True),
            M.Row(f"{name}-b", "locate", "short_v", (x, y + r, z_axis - r), (0.0, -s, s), name, "v_block", True, True)]


def _stops(pool: Mapping, stock: Mapping) -> list[tuple[str, A.Elem]]:
    """库里的可调挡块（库存的先，再按 id）"""
    out = []
    for cid, c in pool.items():
        if _kind(c) != "stop":
            continue
        try:
            e = A.elem_info(c)
        except (KeyError, TypeError, ValueError):
            continue
        if e.adj is not None:
            out.append((cid, e))
    return sorted(out, key=lambda r: (stock.get(r[0], 0) <= 0, r[0]))


def place_shaft(geom: Mapping, rec: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping,
                cands: Mapping | None, margin: float, n_straps: int = 2, strap_force_n: float | None = None, series: bool | frozenset = False) -> Placement:
    """shaft-V：轴线平放、沿底板 x 孔排；两块 V 形块（族 v_block_side_flange）托同一段外圆；轴向一端可调挡块（库里件）顶端面；
    每块 V 正上方一件自研压板（clamp_strap_heel）压外圆顶。margin：接触点离面边的余量"""
    out = Placement("shaft-V")
    pool = _pool(comps, cands)
    feats = {f["id"]: f for f in rec["features"]}
    vb = next((c for c in rec["clamp_candidates"] if c["kind"] == "v-block"), None)
    if vb is None:
        out.why.append("识别结果里没有长外圆（V 形块候选），轴类模板放不了")
        return out
    boss = feats[vb["boss"]]
    P0, dax = tuple(boss["axis_point"]), tuple(boss["axis_dir"])
    m = _frame(dax, 0, 1.0)
    if m is None:
        out.why.append(f"轴线 {dax} 不沿零件坐标轴，这一版不放（底板上只按孔排方向摆）")
        return out
    sl = slabs(geom, P0, dax)
    segs = sorted([s for s in sl if s[2] is not None], key=lambda s: -(s[1] - s[0]))
    if not segs:
        out.why.append("零件上没有整圈的同轴外圆面，V 形块没处托")
        return out
    lo, hi = geom["bbox_mm"]
    corners = [_rot(m, c) for c in itertools.product(*zip(lo, hi, strict=True))]
    pb0 = A.Box(tuple(min(c[k] for c in corners) for k in range(3)), tuple(max(c[k] for c in corners) for k in range(3)))
    pa0 = _rot(m, P0)
    ends = [f for f in feats.values() if f["kind"] == "plane" and abs(abs(_rot(m, f["normal"])[0]) - 1) < 1e-6]
    stops = _stops(pool, stock)
    cache: dict = {"force_need_n": strap_force_n, "series": series}       # 自研压板的夹紧力下限也放这里，_strap 读
    why: list[str] = []
    if not stops:
        why.append("库里没有可调挡块（stop），端面挡不了")
    diff = [s for s in segs if abs(s[2] - segs[0][2]) > 1e-6]
    if diff:
        out.notes.append("两块 V 只托直径相同的一段：直径不同的两段要两块 V 轴线等高，族规则没有不同高度的说法（族 v_block_side_flange R4 "
                         "只按一个直径定槽底），这一版不用")
    for plate_json in sorted(plates, key=lambda p: (A.plate_info(p).L * A.plate_info(p).W, p["id"])):
        pl = A.plate_info(plate_json)
        for t0, t1, r in segs:
            D = 2 * r
            seg_len = t1 - t0
            made0, dims0 = F.v_block_side_flange(D, D, plate_json)
            if made0.comp is None:
                why.append(f"Ø{D:g}：{made0.why}")
                continue
            k = dims0.k + dims0.k % 2                    # V 轴线落在孔排上（端面挡块的顶丝只能沿孔排顶，ADR-0207）：k 取偶数
            n = math.floor((seg_len - dims0.L - 2 * margin) / pl.px + 1e-9)
            if n < 1:
                why.append(f"Ø{D:g} 段长 {seg_len:.4g} mm：放不下两块相距至少一个孔距、长 {dims0.L:g} 的 V 块（两端各留 {margin:g}）")
                continue
            for step in range(TG_STEPS):
                tg = dims0.tf + 5.0 * step
                vmade, dims = F.v_block_side_flange(D, D, plate_json, k, tg + D / math.sqrt(2) - 1e-9)
                if vmade.comp is None:
                    why.append(f"Ø{D:g}：{vmade.why}")
                    break
                za = dims.axis_height(D)
                res = _shaft_rows(out, geom, m, P0, dax, sl, pb0, pa0, (t0, t1, r), D, k, n, za, vmade.comp, dims, ends, stops,
                                  plate_json, pl, pool, margin, cache, why, n_straps)
                if res:
                    out.notes.append(f"V 块槽底按族 R4 试到 {tg:g} mm（轴线离底板 {za:.4g} mm）放下")
                    return out
    out.why += list(dict.fromkeys(why))[:12]
    return out


def _shaft_rows(out, geom, m, P0, dax, sl, pb0, pa0, seg, D, k, n, za, vcomp, dims, ends, stops, plate_json, pl, pool,
                margin, cache, why, n_straps: int = 2) -> bool:
    t0, t1, _r = seg
    rows = sorted(range(pl.ny), key=lambda j: (abs(pl.hole(0, j)[1]), j))
    for j in rows:
        if not (0 <= j - k // 2 and j + k // 2 < pl.ny):
            continue
        Y = pl.hole(0, j)[1]
        for i1 in range(pl.nx - n):
            c1, c2 = pl.hole(i1, j)[0], pl.hole(i1 + n, j)[0]
            tmid = (t0 + t1) / 2 - sum(P0[q] * dax[q] for q in range(3))     # 托的那段中点离轴线起点
            # 零件坐标 → 底板：先转（轴线到 +x），再平移：托的那段中点到两块 V 中间、轴线到 (Y, za)
            off = ((c1 + c2) / 2 - (pa0[0] + tmid), Y - pa0[1], za - pa0[2])
            half = (t1 - t0) / 2
            if (c1 - dims.L / 2) - (pa0[0] + tmid - half + off[0]) < margin - 1e-9 or (pa0[0] + tmid + half + off[0]) - (c2 + dims.L / 2) < margin - 1e-9:
                continue
            got = _shaft_try(out, geom, m, off, P0, dax, sl, pb0, seg, D, k, za, vcomp, dims, (i1, i1 + n), j, ends, stops,
                             plate_json, pl, pool, margin, cache, why, n_straps)
            if got:
                return True
    return False


def _shaft_try(out, geom, m, off, P0, dax, sl, pb0, seg, D, k, za, vcomp, dims, cols, j, ends, stops, plate_json, pl, pool,
               margin, cache, why, n_straps: int = 2) -> bool:
    Y = pl.hole(0, j)[1]
    pb = A.Box(tuple(pb0.lo[q] + off[q] for q in range(3)), tuple(pb0.hi[q] + off[q] for q in range(3)))
    if pb.lo[2] < -1e-9:
        why.append(f"轴线离底板 {za:.4g} mm：零件最低处低于底板顶面（{pb.lo[2]:.4g}），V 块要再垫高")
        return False
    part = _part_boxes(sl, m, off, P0, dax, pb)
    vs = []
    for q, i in enumerate(cols):
        c = pl.hole(i, j)
        vs.append(_v_pieces(f"V{q + 1}", vcomp, dims, (c[0], c[1]), pl, (i, j), f"V{q + 1}"))
    supported = (seg[0], seg[1])

    def skip(p, kbox, sg):                              # V 脊和它托的那段：按几何保证（族 R2），不按包络查
        return p.kind == "v_block" and kbox == 0 and abs(sg[0] - supported[0]) < 1e-9 and abs(sg[1] - supported[1]) < 1e-9
    if _clash_pairs(vs, part, pl, skip):
        return False
    # 端面挡块：顶丝沿孔排 y = Y、高度取挡块的顶丝孔，接触点要落在轴向端面上（离边 ≥ margin）
    stop_try = []
    xs_part = (pb.lo[0], pb.hi[0])

    def end_rank(f):                                    # 零件两头的端面先（教材的“端面挡块”），同一档里面积大的先
        x = _rot(m, geom["faces"][f["faces"][0]]["point"])[0] + off[0]
        return (round(min(abs(x - xs_part[0]), abs(x - xs_part[1])), 3), -f["area_mm2"])
    for f in sorted(ends, key=end_rank):
        nn = _rot(m, f["normal"])
        p_on = geom["faces"][f["faces"][0]]["point"]
        xf = _rot(m, p_on)[0] + off[0]
        polys = [pp for i in f["faces"] if (pp := _face_poly(geom, i, m, off, 0)) is not None]
        for cid, e in stops:
            d_, K, hs, Fw, mnut, _s = e.adj
            for h in hs:
                if not any(_inside((Y, h), pp, margin) for pp in polys):
                    continue
                sgn = -nn[0]                               # 顶的方向（指向零件）
                lo_p, hi_p = mnut, K - d_
                best = None
                for i in range(pl.nx):
                    xh = pl.hole(i, j)[0]
                    p = sgn * (xf - xh) - Fw / 2
                    if lo_p - 1e-9 <= p <= hi_p + 1e-9 and (best is None or p < best[1]):
                        best = (i, p)
                if best is None:
                    continue
                stop_try.append((cid, e, f, xf, h, sgn, best))
    if not stop_try:
        why.append("可调挡块的顶丝孔高度（沿孔排 y）落不到轴向端面上（离边余量内），或挡块本体落不到孔上")
        return False
    out_why = []
    for cid, e, f, xf, h, sgn, (i_s, p) in stop_try:
        xh = pl.hole(i_s, j)[0]
        top = A.Placed(e, (xh - e.mount[0], Y - e.mount[1], 0.0), 0)
        env = A._adj_envelope(top, (xh, Y), 0, sgn, h, p)
        stop = Piece("端面挡块", cid, "stop", "locate", ((i_s, j),), (xh, Y, 0.0), 0, tuple(env), "挡块", False,
                     f"可调挡块 {short(cid)}：本体压在底板孔 {(i_s, j)}，顶丝 M{e.adj[0]:g} 高 {h:g}、从本体平面伸出 {p:.4g} mm，"
                     f"顶在轴向端面（{'、'.join(f'F{i}' for i in f['faces'])}，底板坐标 x = {xf:.4g}）")
        if _clash_pairs([*vs, stop], part, pl, skip):
            out_why.append("挡块和 V 块或零件相碰")
            continue
        # 压板：每块 V 正上方压外圆顶（压紧点高 = 外圆顶）
        straps = []
        designed = {}
        sms = []
        ok = True
        # 两块 V 正上方各一块；多压板（ADR-0260 S5 第八步）时在两块 V 之间的孔列上均匀再加，压同一段外圆的顶
        scols = list(cols)
        if n_straps > len(cols) and cols[1] - cols[0] >= 3:              # 中间至少两列才加得下两块
            gap = cols[1] - cols[0]
            extra = n_straps - len(cols)
            mids = sorted({cols[0] + round(gap * (e + 1) / (extra + 1)) for e in range(extra)} - set(cols))
            scols += mids
        for q, i in enumerate(scols):
            x = pl.hole(i, j)[0]
            placed = None
            for side in (1, -1):
                for qq in range(1, BOLT_ROWS_TRY + 1):
                    jb = j + side * (k // 2 + qq)
                    if not 0 <= jb < pl.ny:
                        break
                    dist = abs(pl.hole(i, jb)[1] - Y)
                    got, w_ = _strap(f"压板{q + 1}", f"压板{q + 1}", plate_json, pl, pool, (i, jb), (0.0, -side, 0.0),
                                     za + D / 2, dist, cache)
                    if got is None:
                        out_why.append(f"压板{q + 1}：{w_}")
                        continue
                    ps, sm = got
                    pa_ = sm.comp["params"]
                    off_ = float(pa_["clamp_reach_mm"]["value"]) - dist                     # 伸出量按 5 mm 圆整、有下限：凸台要盖住外圆最高那条线
                    if abs(off_) > float(pa_["nose_land_length_mm"]["value"]) / 2 - 0.5:
                        out_why.append(f"压板{q + 1}（螺钉在孔 {(i, jb)}）鼻端凸台偏离外圆最高处 {off_:.3g} mm，碰不到")
                        continue
                    if _clash_pairs([*vs, stop, *[x_ for s_ in straps for x_ in s_], *ps], part, pl, skip):
                        out_why.append(f"压板{q + 1}（螺钉在孔 {(i, jb)}）和别的件或零件相碰")
                        continue
                    placed = (ps, sm)
                    break
                if placed:
                    break
            if placed is None:
                ok = False
                break
            straps.append(placed[0])
            sms.append((placed[1], (x, Y, za + D / 2)))
            designed[placed[1].comp["id"]] = placed[1].comp
            if placed[1].riser is not None:
                designed[placed[1].riser["id"]] = placed[1].riser
        if not ok:
            continue
        # 放下了
        out.ok, out.plate = True, plate_json["id"]
        out.rotation, out.offset = m, off
        out.part_boxes = [b for b, _ in part]
        out.part_segs, out.skip_part = part, skip
        out.pieces = [*vs, stop, *[x_ for s_ in straps for x_ in s_]]
        out.designed = {vcomp["id"]: vcomp, **designed}
        out.straps = {sm.comp["id"]: F.strap_setting(sm) for sm, _ in sms if sm.setting}
        out.axis = ((0.0, Y, za), (1.0, 0.0, 0.0))
        out.by_geometry = [f"V{q + 1} 的 V 脊与托的外圆 Ø{D:g}（轴段 {seg[0]:.4g}–{seg[1]:.4g}）：按族 v_block_side_flange R2 只在两条接触线上碰，不按包络查"
                           for q in range(2)]
        rows = []
        for q, i in enumerate(cols):
            rows += v_contacts(f"V{q + 1}", pl.hole(i, j)[0], Y, za, D)
        rows.append(M.Row("端面挡块", "locate", M.contact_of("stop"), (xf, Y, h), (sgn, 0.0, 0.0), cid, "stop", True, True))
        for q, (sm, pt) in enumerate(sms):
            rows.append(M.Row(f"压板{q + 1}", "clamp", M.contact_of("clamp_strap"), pt, (0.0, 0.0, -1.0), sm.comp["id"], "clamp_strap",
                              False, True))
            out.clamp_force.append(f"压板{q + 1}：{next(c.text for c in sm.checks if c.id == 'strap_clamp_force')}")
            out.clamp_force_n.append(next(c.value for c in sm.checks if c.id == 'strap_clamp_force'))
        out.system = _system(geom, plate_json["id"], out.pieces, rows)
        out.steps = [f"底板 {short(plate_json['id'])}",
                     *(f"{v.name}（{short(v.comp_id)}，要做）两颗 M{F.thread_d(vcomp['params']['thread']['value'])} 螺钉装在底板孔 "
                       f"{list(v.holes)}" for v in vs),
                     stop.note,
                     f"轴放进两块 V 里，推向挡块靠紧端面；轴线离底板 {za:.4g} mm",
                     *(f"{ps[0].name}（{short(ps[0].comp_id)}，要做）螺钉在底板孔 {list(ps[0].holes)}，鼻端压 Ø{D:g} 外圆顶（高 {za + D / 2:.4g}）"
                       for ps in straps)]
        return True
    why += out_why[:4]
    return False


# ---------------------------------------------------------------- 盘套：孔定心 + 端面三点支承 + 端面压紧
def _radial(poly2d, c) -> tuple[float, float]:
    """二维外轮廓、内孔 → (外轮廓离中心最近, 内孔离中心最远)"""
    outer, holes = poly2d
    ro = min(math.dist(p, c) for p in outer)
    ri = max((max(math.dist(p, c) for p in h) for h in holes), default=0.0)
    return ro, ri


def place_disc(geom: Mapping, rec: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping,
               cands: Mapping | None, margin: float, pin_plate: Mapping, n_straps: int = 2,
               strap_force_n: float | None = None, series: bool | frozenset = False) -> Placement:
    """disc-H：端面朝下、孔轴线竖直；中心孔插定心销（库里定位销按孔径选，配不上报缺件、按孔配做顶上）；端面三点支承
    （库里支承钉落不到端面上时做成自研定位板上的支承垫，同 realpins）；顶面两点自研压板（clamp_strap_heel）。
    pin_plate：{margin_mm, gap_mm, engage_ratio, engage_max_mm}（auto/settings.json 的 pin_plate，示意值、问渠设计值）"""
    out = Placement("disc-H")
    pool = _pool(comps, cands)
    feats = {f["id"]: f for f in rec["features"]}
    hf = [c for c in rec["clamp_candidates"] if c["kind"] == "hole+face"]
    if not hf:
        out.why.append("识别结果里没有“孔加端面”候选，盘套模板放不了")
        return out
    c0 = hf[0]
    hole, datum = feats[c0["hole"]], feats[c0["plane"]]
    m = _frame(datum["normal"], 2, -1.0)                 # 端面朝下
    if m is None:
        out.why.append(f"端面法向 {datum['normal']} 不沿零件坐标轴，这一版不放")
        return out
    if abs(abs(_rot(m, hole["axis_dir"])[2]) - 1) > 1e-6:
        out.why.append("孔轴线不垂直于端面，定心销插不进")
        return out
    lo, hi = geom["bbox_mm"]
    corners = [_rot(m, c) for c in itertools.product(*zip(lo, hi, strict=True))]
    pb0 = A.Box(tuple(min(c[k] for c in corners) for k in range(3)), tuple(max(c[k] for c in corners) for k in range(3)))
    pa = _rot(m, hole["axis_point"])
    zd = _rot(m, geom["faces"][datum["faces"][0]]["point"])[2]
    if zd - pb0.lo[2] > 1e-3:
        out.why.append(f"端面不是零件最低的面（还有 {zd - pb0.lo[2]:.3f} mm 在它下面），这一版不放")
        return out
    # 定心销插的那一段：开在端面上（与端面相邻）的那段孔壁圆柱；它的直径、长度定销径和伸进量（不取孔里最小直径）
    nb = T.neighbors(geom)
    dset = set(datum["faces"])
    bore = [i for i in hole["faces"] if geom["faces"][i]["surface"] == "cylinder" and any(j in dset for j, _ in nb[i])]
    if not bore:
        out.why.append(f"孔 {hole['id']} 没有开在端面上的孔壁圆柱：定心销插哪一段定不了，这一版不放")
        return out
    rb = geom["faces"][bore[0]]["radius_mm"]
    if any(abs(geom["faces"][i]["radius_mm"] - rb) > 1e-6 for i in bore):
        out.why.append(f"孔 {hole['id']} 开在端面上的孔壁有几种直径，定心销插哪一段定不了，这一版不放")
        return out
    seg_faces = AP._segment(geom, hole, bore[0])
    dh = round(2 * rb, 6)
    seg_len = sum(geom["faces"][i]["area_mm2"] for i in seg_faces) / (2 * math.pi * rb)
    gap, mg = float(pin_plate["gap_mm"]), float(pin_plate["margin_mm"])
    eng_set = min(float(pin_plate["engage_max_mm"]), float(pin_plate["engage_ratio"]) * seg_len)
    if eng_set <= 0:
        out.why.append(f"孔 {hole['id']} 端面一侧那段 Ø{dh:g} 长 {seg_len:.3g}，销伸不进去")
        return out
    # 端面：取平面组里最大的一块面，求它在孔轴线周围的环带
    big = max(datum["faces"], key=lambda i: geom["faces"][i]["area_mm2"])
    off0 = (-pa[0], -pa[1], -zd)                         # 先把孔轴线放到原点、端面放到 z = 0
    poly0 = _face_poly(geom, big, m, off0, 2)
    ro, ri = _radial(poly0, (0.0, 0.0))
    if ro - ri < 2 * margin:
        out.why.append(f"端面环带宽 {ro - ri:.4g} mm，放不下离两边都 ≥ {margin:g} 的支承点")
        return out
    rs = (ri + ro) / 2                                   # 支承圆：环带中间（离内外边一样远）
    pads = None
    for turn in range(int(360 / PAD_TURN_DEG)):
        pts = [(rs * math.cos(math.radians(a + turn * PAD_TURN_DEG)), rs * math.sin(math.radians(a + turn * PAD_TURN_DEG)))
               for a in PAD_ANGLES]
        if all(_inside(p, poly0, margin) for p in pts):
            pads = pts
            break
    if pads is None:
        out.why.append("端面上取不出离边 ≥ 余量、120° 均分的三个支承点")
        return out
    # 压紧：对面的平面组是零件最高的面就压它的环带中间；不是就压零件最高处（压板平底先碰最高处），取对面平面外侧比它高的环带中间
    opp = AP._opposite(feats, datum, geom)
    ztop = pb0.hi[2] - zd
    r_out = max((r for _, _, r in slabs(geom, hole["axis_point"], hole["axis_dir"]) if r is not None), default=None)
    R = r_out if r_out is not None else min(pb0.hi[0] - pa[0], pa[0] - pb0.lo[0], pb0.hi[1] - pa[1], pa[1] - pb0.lo[1])
    press_pts = ((-1.0, 0.0), (1.0, 0.0))                # 两个压紧点在孔轴线两侧、沿底板 x（压板从两边伸进来）
    if opp is not None:
        oi = max(opp["faces"], key=lambda i: geom["faces"][i]["area_mm2"])
        opoly = _face_poly(geom, oi, m, off0, 2)
        oro, ori = _radial(opoly, (0.0, 0.0))
        zo = _rot(m, geom["faces"][oi]["point"])[2] - zd
        if zo >= ztop - 1e-3:                            # 按模型外包顶判（autoplan._outermost 的外包容差太粗，差 1 mm 的边缘凸起认不出）
            rp, zp = (oro + ori) / 2, zo
            polys = [pp for i in opp["faces"] if (pp := _face_poly(geom, i, m, off0, 2)) is not None]
            out.press_polys = tuple(polys)
            bad = [(sx * rp, sy * rp) for sx, sy in press_pts if not any(_inside((sx * rp, sy * rp), pp, margin) for pp in polys)]
            if bad:
                out.why.append(f"压紧点 r = {rp:.4g}（沿孔轴线两侧）落不进对面平面组 {opp['id']}（离边 ≥ {margin:g}），这一版不放")
                return out
            press_txt = f"压对面平面组 {opp['id']}（零件最高面）环带中间 r = {rp:.4g}，两个压紧点都核过在面内、离边 ≥ {margin:g}"
        else:
            nonrev = _non_revolved_above(geom, m, hole, zo + zd)
            if nonrev:
                out.why.append(f"对面平面组 {opp['id']} 不是零件最高处，它上面还有不绕孔轴线回转的面（{'、'.join(nonrev[:6])}）："
                               "压板平底先碰哪里、多高定不准，这一版不放")
                return out
            if R - oro <= 1e-6:
                out.why.append(f"对面平面组 {opp['id']} 外侧没有更高的环带（外圆半径 {R:.4g} ≤ 平面外沿 {oro:.4g}），压紧点定不了")
                return out
            rp, zp = (oro + R) / 2, ztop
            press_txt = (f"对面平面组 {opp['id']}（高 {zo:.4g}）不是零件最高处，压板平底先碰最高处：压在它外侧 r {oro:.4g}–{R:.4g} 的环带中间 "
                         f"r = {rp:.4g}、高取零件外包顶 {ztop:.4g}。前提（已核）：对面平面以上的面全是绕孔轴线的回转面，最高处是一整圈、"
                         f"落在这一环带里；那一圈面在模型里没有参数，所以接触点半径误差不超过半个环带宽 {(R - oro) / 2:.3g} mm"
                         "（这个误差界只对回转盘成立）")
    else:
        nonrev = _non_revolved_above(geom, m, hole, zd)
        if nonrev:
            out.why.append(f"没有正对端面的平面，零件上又有不绕孔轴线回转的面（{'、'.join(nonrev[:6])}）：压紧点定不准，这一版不放")
            return out
        rp, zp = (ri + R) / 2, ztop
        press_txt = (f"没有正对端面的平面：压零件最高处，取端面环带外圈到外圆的中间 r = {rp:.4g}、高取外包顶 {ztop:.4g}"
                     "（前提已核：零件全是绕孔轴线的回转面）")
    # 压点和支承圆：压点在支承圆外时薄件会局部下弯（变形没核）
    t_rim = next((b - a for a, b, r in slabs(geom, hole["axis_point"], hole["axis_dir"]) if r is not None and abs(r - R) < 1e-6), None)
    overhang = (f"压点在支承圆外：压点 r = {rp:.4g}、支承圆 r = {rs:.4g}，悬臂约 {rp - rs:.3g} mm"
                + (f"、外缘厚 {t_rim:.3g} mm" if t_rim is not None else "") + "，薄件会局部下弯，变形未核"
                if rp > rs + 1e-6 else f"压点在支承圆内（压点 r = {rp:.4g}、支承圆 r = {rs:.4g}），变形未核")
    # 定心销：库里圆柱定位销按孔径选（头径名义值 = 孔径）；没有报缺件，按孔配做
    pins = sorted(((cid, c) for cid, c in pool.items() if _kind(c) == "locating_pin_round"
                   and (_num(c, "pin_diameter_mm") is not None and abs(_num(c, "pin_diameter_mm") - dh) < 1e-6)),
                  key=lambda r: (stock.get(r[0], 0) <= 0, r[0]))
    pin_lib = None
    for cid, c in pins:
        H = _num(c, "height_mm")
        if H is None or H <= gap + 1e-9:
            continue
        if not hole.get("through") and H - gap > seg_len + 1e-9:
            continue
        pin_lib = (cid, c, float(H))
        break
    if pin_lib is None:
        have = sorted({_num(c, "pin_diameter_mm") for c in pool.values() if _kind(c) == "locating_pin_round"
                       and _num(c, "pin_diameter_mm") is not None})
        miss = (f"定心销 Ø{dh:g}：库里圆柱定位销（03120、03108、02020 等）头径只有 {'、'.join(f'{v:g}' for v in have)}，"
                f"没有 Ø{dh:g}——缺件；这一副按 realpins 一面两销的做法，在自研定位板上压装按孔配做的定心销（要做，配合出图时定）")
        out.missing.append(miss)
        engage = eng_set
        pin_h = gap + engage
    else:
        engage = min(eng_set, pin_lib[2] - gap)
        pin_h = pin_lib[2]
    cache: dict = {"force_need_n": strap_force_n, "series": series}       # 自研压板的夹紧力下限也放这里，_strap 读
    why: list[str] = []
    for plate_json in sorted(plates, key=lambda p: (A.plate_info(p).L * A.plate_info(p).W, p["id"])):
        pl = A.plate_info(plate_json)
        # 高度：零件端面离底板 = 库里能拧进这块底板孔网的最矮平面支承钉高（同 realpins 挪着拼定高度）——压板后端搁的支承钉
        # 不能高于压紧点（clamp_strap_heel R3），端面取最低、压紧点也最低，后端最容易垫；定位板厚 = 端面高 − 支承垫高（gap）
        th = pl.port["spec"].get("thread", {}).get("value") if isinstance(pl.port["spec"].get("thread"), Mapping) else None
        hp = F.heel_pads(pool, th) if th else []
        if not hp:
            why.append(f"底板 {short(plate_json['id'])}：库里没有能拧进它孔网（{th}）、平面工作面的支承钉，端面高度定不了")
            continue
        zb = hp[-1][0]
        tb = zb - gap
        if tb <= 0:
            why.append(f"支承钉高 {zb:g} 减支承垫高 {gap:g} 放不下定位板")
            continue
        rows = sorted(range(pl.ny), key=lambda j: (abs(pl.hole(0, j)[1]), j))
        cols = sorted(range(pl.nx - 1), key=lambda i: (abs(pl.hole(i, 0)[0] + pl.px / 2), i))
        for j in rows:
            for i in cols:
                # 两块压板：圆心在两孔中间，两边压板螺钉离压紧点一样远；四块：圆心落在孔上，四个方向都沿孔网
                X, Y = pl.hole(i, j)[0] + (pl.px / 2 if n_straps == 2 else 0.0), pl.hole(i, j)[1]
                off = (X - pa[0], Y - pa[1], zb - zd)
                got = _disc_try(out, geom, m, off, hole, (X, Y), zb, tb, pads, rp, zp + zb, R, dh, pin_lib, pin_h, engage,
                                plate_json, pl, pool, pb0, mg, (i, j), cache, why, n_straps)
                if got:
                    out.notes.append(press_txt)
                    out.notes.append(f"支承：端面环带 r {ri:.4g}–{ro:.4g}，三点在 r = {rs:.4g} 上 120° 均分；端面离底板 {zb:g} mm"
                                     f"（库里最矮的平面支承钉 {short(hp[-1][2])} 的高，同 realpins 挪着拼定高度；压板后端搁的支承钉不能高于压紧点，"
                                     "端面取最低、后端最容易垫）")
                    out.notes.append(overhang)
                    out.steps.append(overhang)
                    return out
    out.why += list(dict.fromkeys(why))[:12]
    return out


def _non_revolved_above(geom: Mapping, m, hole: Mapping, z0: float) -> list[str]:
    """零件坐标转好（端面朝下）后，高于 z0 的面里不绕孔轴线回转的：同轴圆柱、圆锥，面心在轴线上的圆环面、球面，
    外轮廓和内孔都是同心圆的平面算回转面；其余（偏心圆柱、斜面、普通平面等）列出面号"""
    pa, da = hole["axis_point"], hole["axis_dir"]

    def on_axis(q) -> bool:
        r_ = [q[k] - pa[k] for k in range(3)]
        t = sum(r_[k] * da[k] for k in range(3))
        return math.dist([r_[k] - t * da[k] for k in range(3)], (0, 0, 0)) <= AXIS_TOL_MM

    def circle(loop) -> bool:
        rs = [math.dist([q[k] - pa[k] - sum((q[j] - pa[j]) * da[j] for j in range(3)) * da[k] for k in range(3)], (0, 0, 0))
              for q in loop]
        return max(rs) - min(rs) <= 1e-2 * max(max(rs), 1.0)
    out = []
    for i, f in enumerate(geom["faces"]):
        if _rot(m, f["center"])[2] <= z0 + 1e-3:
            continue
        srf = f["surface"]
        ok = False
        if srf in ("cylinder", "cone") and "axis_dir" in f:
            ok = abs(abs(sum(a * b for a, b in zip(f["axis_dir"], da))) - 1) <= 1e-6 and on_axis(f["axis_point"])
        elif f.get("surface_type") in ("Toroid", "Sphere"):
            ok = on_axis(f["center"])
        elif srf == "plane" and "outline" in f:
            ok = (abs(abs(sum(a * b for a, b in zip(f["normal"], da))) - 1) <= 1e-6 and circle(f["outline"])
                  and all(circle(h) for h in f.get("holes", [])))
        if not ok:
            out.append(f"F{i}")
    return out


def _disc_try(out, geom, m, off, hole, c, zb, tb, pads, rp, zp, R, dh, pin_lib, pin_h, engage, plate_json, pl, pool, pb0, mg,
              cell, cache, why, n_straps: int = 2) -> bool:
    X, Y = c
    pb = A.Box(tuple(pb0.lo[q] + off[q] for q in range(3)), tuple(pb0.hi[q] + off[q] for q in range(3)))
    part = _part_boxes(slabs(geom, hole["axis_point"], hole["axis_dir"]), m, off, hole["axis_point"], hole["axis_dir"], pb)
    # 定位板：罩住三个支承垫（各留 margin 的一半）和定心销（留 margin），至少罩住 2 个底板孔（同 realpins.pin_plate）
    pw = [(X + x, Y + y) for x, y in pads]
    lo = [min(min(p[0] for p in pw) - mg / 2, X - dh / 2 - mg), min(min(p[1] for p in pw) - mg / 2, Y - dh / 2 - mg)]
    hi = [max(max(p[0] for p in pw) + mg / 2, X + dh / 2 + mg), max(max(p[1] for p in pw) + mg / 2, Y + dh / 2 + mg)]

    def under(lo_, hi_):
        return [(a, b) for a in range(pl.nx) for b in range(pl.ny)
                if lo_[0] + TOL < pl.hole(a, b)[0] < hi_[0] - TOL and lo_[1] + TOL < pl.hole(a, b)[1] < hi_[1] - TOL]
    holes = under(lo, hi)
    if len(holes) < 2:
        near = sorted(((a, b) for a in range(pl.nx) for b in range(pl.ny)), key=lambda ab: math.dist(pl.hole(*ab), (X, Y)))
        for ab in near[:2]:
            x, y = pl.hole(*ab)
            lo, hi = [min(lo[0], x - mg / 2), min(lo[1], y - mg / 2)], [max(hi[0], x + mg / 2), max(hi[1], y + mg / 2)]
        holes = under(lo, hi)
    board_box = A.Box((lo[0], lo[1], 0.0), (hi[0], hi[1], tb))
    L_b, W_b = hi[0] - lo[0], hi[1] - lo[1]
    bid = f"MADE-DISC-PLATE-{L_b:.0f}x{W_b:.0f}x{tb:g}-D{dh:g}"
    board = Piece("定位板", bid, "locating_plate", "board", tuple(holes), ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, 0.0), 0,
                  (board_box,), "定位板", True,
                  f"盘套定位支承板 {L_b:.0f}×{W_b:.0f}×{tb:g}（自研设计件）：{len(holes)} 颗螺钉装在底板孔 {holes}；板上 3 个支承垫高 "
                  f"{zb - tb:g}（板面比端面低 {zb - tb:g}），中心压装定心销；板面间隙、板外沿离销和支承垫的余量取示意值（settings pin_plate）")
    pin_box = A.Box((X - dh / 2, Y - dh / 2, tb), (X + dh / 2, Y + dh / 2, tb + pin_h))
    pin = Piece("定心销", pin_lib[0] if pin_lib else f"MADE-CENTER-PIN-D{dh:g}", "locating_pin_round", "pin", (), (X, Y, tb), 0,
                (pin_box,), "定位板", pin_lib is None,
                (f"库里定位销 {short(pin_lib[0])}（头径 Ø{dh:g}，板面以上 {pin_h:g}）压装在定位板中心，伸进孔 {engage:.3g}"
                 "（伸进量上限取示意值 settings pin_plate）" if pin_lib else
                 f"按孔配做的定心销 Ø{dh:g}（要做），板面以上 {pin_h:g}，伸进孔 {engage:.3g}"
                 "（销高、伸进量按示意值 settings pin_plate 的板面间隙、伸进比例和上限算）"), part_free=(0,))
    pieces = [board, pin]
    if _clash_pairs(pieces, part, pl):
        why.append("定位板或定心销和零件相碰、伸出底板")
        return False
    straps, sms = [], []
    # 两块：左右（鼻端朝 ±x）；四块（ADR-0260 S5 第八步，圆心落在底板孔上）：再加前后（鼻端朝 ±y）
    dirs = [(0, -1), (0, 1)] + ([(1, -1), (1, 1)] if n_straps == 4 else [])
    for q, (k, sgn) in enumerate(dirs):
        pc = (X + sgn * rp, Y, zp) if k == 0 else (X, Y + sgn * rp, zp)
        placed = None
        for n in range(BOLT_ROWS_TRY):
            if k == 0:
                if n_straps == 4:                         # 圆心在孔上：两边对称各从下一个孔起
                    ib = cell[0] + sgn * (n + 1)
                else:
                    ib = cell[0] - n if sgn < 0 else cell[0] + 1 + n
                bc = (ib, cell[1])
            else:
                bc = (cell[0], cell[1] + sgn * (n + 1))
            if not (0 <= bc[0] < pl.nx and 0 <= bc[1] < pl.ny):
                break
            hp = pl.hole(*bc)
            if (hp[k] - (X, Y)[k]) * sgn <= rp:
                continue
            dist = abs(hp[k] - pc[k])
            u = (-sgn, 0.0, 0.0) if k == 0 else (0.0, -sgn, 0.0)
            got, w_ = _strap(f"压板{q + 1}", f"压板{q + 1}", plate_json, pl, pool, bc, u, zp, dist, cache)
            if got is None:
                why.append(f"压板{q + 1}：{w_}")
                continue
            ps, sm = got
            if _clash_pairs([*pieces, *[x for s in straps for x in s], *ps], part, pl):
                why.append(f"压板{q + 1}（螺钉在孔 {bc}）和别的件或零件相碰")
                continue
            a_ = float(sm.comp["params"]["clamp_reach_mm"]["value"])         # 伸出量按 5 mm 圆整过：压紧点取凸台真正的中心（ADR-0260 S14）
            at = tuple(h + v * a_ for h, v in zip(hp, u, strict=False))
            ld = tuple(float(sm.comp["params"][k_]["value"]) for k_ in ("nose_land_length_mm", "nose_land_width_mm"))
            if out.press_polys and not any(A.land_on_face((at[0] - X, at[1] - Y), u, ld, *pp) for pp in out.press_polys):
                why.append(f"压板{q + 1}（螺钉在孔 {bc}）鼻端凸台没有整个落在压紧面上")
                continue
            placed = (ps, sm, (at[0], at[1], zp))
            break
        if placed is None:
            return False
        straps.append(placed[0])
        sms.append((placed[1], placed[2]))
    out.ok, out.plate = True, plate_json["id"]
    out.rotation, out.offset = m, off
    out.part_boxes = [b for b, _ in part]
    out.part_segs = part
    out.pieces = [*pieces, *[x for s in straps for x in s]]
    out.designed = {}
    for sm, _ in sms:
        out.designed[sm.comp["id"]] = sm.comp
        if sm.setting:
            out.straps[sm.comp["id"]] = F.strap_setting(sm)
        if sm.riser is not None:
            out.designed[sm.riser["id"]] = sm.riser
    out.axis = ((X, Y, zb), (0.0, 0.0, 1.0))
    out.by_geometry = [f"定心销 Ø{dh:g} 与孔端面一侧那段 Ø{dh:g}：名义相等，配合出图定；伸进孔 {engage:.3g} mm"
                       + ("（通孔）" if hole.get("through") else f"（盲孔深 {hole['length_mm']:g}）") + "，不按包络查"]
    rows = [M.Row(f"支承{k + 1}", "support", M.contact_of("rest_pad"), (X + x, Y + y, zb), (0.0, 0.0, 1.0), bid, "rest_pad", True, True)
            for k, (x, y) in enumerate(pads)]
    zc = zb + engage / 2
    rows += [M.Row("定心销-1", "locate", "short_pin", (X, Y, zc), (1.0, 0.0, 0.0), pin.comp_id, "locating_pin_round", True, False),
             M.Row("定心销-2", "locate", "short_pin", (X, Y, zc), (0.0, 1.0, 0.0), pin.comp_id, "locating_pin_round", True, False)]
    for q, (sm, pt) in enumerate(sms):
        rows.append(M.Row(f"压板{q + 1}", "clamp", M.contact_of("clamp_strap"), pt, (0.0, 0.0, -1.0), sm.comp["id"], "clamp_strap",
                          False, True))
        out.clamp_force.append(f"压板{q + 1}：{next(c.text for c in sm.checks if c.id == 'strap_clamp_force')}")
        out.clamp_force_n.append(next(c.value for c in sm.checks if c.id == 'strap_clamp_force'))
    out.system = _system(geom, plate_json["id"], out.pieces, rows)
    out.steps = [f"底板 {short(plate_json['id'])}", board.note, pin.note,
                 f"零件端面朝下落在三个支承垫上（端面离底板 {zb:g} mm），中心孔套进定心销",
                 *(f"{ps[0].name}（{short(ps[0].comp_id)}，要做）螺钉在底板孔 {list(ps[0].holes)}，压在 r = {rp:.4g}、高 {zp:.4g}"
                   for ps in straps)]
    return True


# ---------------------------------------------------------------- 三矩阵、清单、五项
def _system(geom: Mapping, plate_id: str, pieces: Sequence[Piece], rows: Sequence[M.Row]) -> M.System:
    """C 由放件时的接触给；A_f：底板 → 每件（孔位螺栓、螺纹拧进），压板 → 后端支承钉（叠放），等高支承 → 支承钉（螺纹），
    定位板 → 定心销（压装）、支承垫（做在板上）"""
    s = M.System(M.part_matrix(geom) if "edges" in geom else None)
    s.nodes.append(plate_id)
    names = {}
    for p in pieces:
        node = f"{p.comp_id}@{p.name}"
        names[p.name] = node
        s.nodes.append(node)
    for p in pieces:
        node = names[p.name]
        if p.role == "pin":
            s.links.append(M.Link(names["定位板"], node, "press_fit", "定位板中心"))
        elif p.role == "heel":
            base = p.name.replace("后端支承钉", "后端等高支承")
            if base in names:
                s.links.append(M.Link(names[base], node, "stack", "等高支承顶面中间的螺纹孔"))
            else:
                s.links.append(M.Link(plate_id, node, "bolt", f"底板第 {p.holes[0]} 孔（外螺纹拧进）"))
            s.links.append(M.Link(names[p.name.replace(" 后端支承钉", "")], node, "stack", "压板后端阶梯脚搁在支承钉顶面"))
        else:
            s.links.append(M.Link(plate_id, node, "bolt", f"底板孔 {list(p.holes)}"))
    s.rows.extend(rows)
    if any(r.name.startswith("支承") for r in rows):
        s.notes.append("支承垫做在定位板上（要做），接触按点接触记")
    return s


def bom_of(p: Placement, plate_id: str) -> dict[str, int]:
    bom = {plate_id: 1}
    for x in p.pieces:
        if x.comp_id != plate_id:                        # 平口钳自己就是底座，不数两遍（ADR-0260 S26）
            bom[x.comp_id] = bom.get(x.comp_id, 0) + 1
    return bom


def bom_lines(bom: Mapping[str, int], stock: Mapping[str, int], made: set[str], plate_ids: set[str]) -> list[dict]:
    """同 realpart.bom_lines 的分法（要做 / 库存现有 / 补同型号 / 底板 / 要买）"""
    out = []
    for cid, n in bom.items():
        have = stock.get(cid, 0)
        if cid in made:
            out.append({"id": cid, "count": n, "source": SOURCES[3]})
        elif have > 0:
            out.append({"id": cid, "count": min(n, have), "source": SOURCES[0]})
            if n > have:
                out.append({"id": cid, "count": n - have, "source": SOURCES[1]})
        elif cid in plate_ids:
            out.append({"id": cid, "count": n, "source": SOURCES[4]})
        else:
            out.append({"id": cid, "count": n, "source": SOURCES[2]})
    return sorted(out, key=lambda r: (SOURCES.index(r["source"]), r["id"]))


OPEN_MM = 10.0                                              # 被盖住以后至少还露出多长，刀才有地方切


def open_span(lo: float, hi: float, shade: Sequence[tuple[float, float]]) -> tuple[float, float] | None:
    """[lo, hi] 里没被盖住的最长一段；不到 OPEN_MM 返回 None（本来就短的，要整段露着）"""
    cut = sorted({lo, hi, *(q for s in shade for q in s if lo < q < hi)})
    run: list[list[float]] = []
    for a, b in itertools.pairwise(cut):
        if any(s[0] <= (a + b) / 2 <= s[1] for s in shade):
            continue
        if run and run[-1][1] == a:
            run[-1][1] = b
        else:
            run.append([a, b])
    a, b = max(run, key=lambda q: q[1] - q[0], default=(0.0, 0.0))
    return (a, b) if b - a >= min(OPEN_MM, hi - lo) - 1e-9 else None


def top_spots(geom: Mapping, p: Placement, face: int | None = None) -> tuple[list[tuple[float, float, float]], str, float | None]:
    """face：送件人给的加工面，给了就只看这个面、它没朝上就算不了（ADR-0260 S17）。示意载荷放在哪（ADR-0260 S2a 补充）：零件放好（底板坐标）后比最高处：
    - 朝上平面：取外轮廓上沿 ±x±y 两条对角方向最远的四点（矩形是四角，圆形端面在圆周上）和面的形心（几何里的 center）；
    - 回转段（模板的整圈外圆剖面 part_segs，轴横放）：取最高那段的顶母线两端和中点（示意铣键槽、铣扁）。
    哪个更高取哪个。返回 (刀心点, 说明, 载荷面宽：平面外接矩形短边、外圆取直径)；都没有返回 ([], 说明, None)"""
    m, off = p.rotation, p.offset

    def tr(q):
        return tuple(a + b for a, b in zip(_rot(m, q), off, strict=True))
    best_p = None
    if face is not None and not (geom["faces"][face].get("surface") == "plane" and _rot(m, geom["faces"][face]["normal"])[2] > 1 - 1e-6):
        return [], f"要加工的面 F{face} 没朝上", None
    for i, f in enumerate(geom["faces"]):
        if (face is None or i == face) and f.get("surface") == "plane" and "outline" in f and _rot(m, f["normal"])[2] > 1 - 1e-6:
            pts = [tr(q) for q in f["outline"]]
            z = max(q[2] for q in pts)
            if best_p is None or z > best_p[0] + 1e-6:
                best_p = (z, i, pts, tr(f["center"]))
    best_c, shade = None, getattr(p, "shade", None) or []
    if face is None and p.axis is not None and abs(p.axis[1][2]) <= 1e-6:            # 回转轴水平（轴横放）
        ax = max(range(3), key=lambda k: abs(p.axis[1][k]))
        for box, seg in p.part_segs or []:
            if seg[2] is None:                                       # 不是整圈外圆的段不算
                continue
            if best_c is None or box.hi[2] > best_c[0] + 1e-6 or shade and abs(box.hi[2] - best_c[0]) <= 1e-6 and open_span(best_c[1].lo[ax], best_c[1].hi[ax], shade) is None:
                best_c = (box.hi[2], box, seg)
    if best_p is not None and (best_c is None or best_p[0] >= best_c[0] - 1e-6):
        z, i, pts, c = best_p
        spots = [max(pts, key=lambda q, a=a, b=b: a * q[0] + b * q[1]) for a, b in ((1, 1), (1, -1), (-1, 1), (-1, -1))]
        spots = [(q[0], q[1], z) for q in spots] + [(c[0], c[1], z)]
        if any(a <= q[0] <= b for q in spots[:4] for a, b in shade):
            return [], f"最高的朝上平面 F{i} 被抱紧座盖住，刀切不到", None
        if lid := getattr(p, "lid", None):
            spots = [q for q in spots if math.dist(q[:2], lid[:2]) > lid[2]]
            if not spots:
                return [], f"最高的朝上平面 F{i} 被垫圈盖住，刀切不到", None
        spots = [q for q in spots if not any(h > z and math.dist(q[:2], (x, y)) <= r for x, y, r, h in getattr(p, "lids", None) or [])]
        if not spots:
            return [], f"最高的朝上平面 F{i} 被螺钉头占住，刀切不到", None
        w = min(max(q[0] for q in pts) - min(q[0] for q in pts), max(q[1] for q in pts) - min(q[1] for q in pts))
        return spots, f"最高的朝上平面 F{i}（外轮廓四个对角方向最远点和形心）", w
    if best_c is not None:
        z, box, seg = best_c
        lo, hi = box.lo[ax], box.hi[ax]
        if shade:
            if (span := open_span(lo, hi, shade)) is None:
                return [], f"最高那段外圆（Ø{2 * seg[2]:g}）被抱紧座盖住，露出来的不到 {OPEN_MM:g} mm，刀切不到", None
            lo, hi = span
        mid = [(box.lo[k] + box.hi[k]) / 2 for k in range(3)]
        spots = []
        for t in (lo, (lo + hi) / 2, hi):
            q = list(mid)
            q[ax], q[2] = t, z
            spots.append(tuple(q))
        return spots, f"最高那段外圆（Ø{2 * seg[2]:g}，沿轴 {lo:.4g}–{hi:.4g}）的顶母线（两端和中点）", 2 * seg[2]
    return [], "找不到放示意载荷的面", None


def hold_f3(p: Placement, geom: Mapping, load: Mapping, stop_below: float | None = None, first: Sequence[str] = ()) -> list:
    """方案族模板放件的 F3（ADR-0260 S2a 补充）：接触点、法向用三矩阵的行（定位、支承；定位销无摩擦、正反两向），
    夹紧力用自研压板族算的下限，示意切削载荷放在 top_spots 上。load：{"cut": (Fc, 刀径, 径向比, 轴向比), "safety": 档或 None,
    "friction_by_rule": bool, "illustrative": [示意值说明]}。stop_below、first：挑摆法时先查 first 里的工况，不够倍数就停（见 check_clamping）"""
    from engine.workholding.clamp_factors import friction_for, safety_factor
    from engine.workholding.clamping import Clamp, Friction, Support, check_clamping_spans
    from engine.workholding.contacts import Contact
    from engine.workholding.cutting import milling_cases
    if not load.get("friction_by_rule"):
        return [Finding(UNKNOWN, "没给摩擦系数（或没开按手册选），夹得住没算")]
    spots, where, width = top_spots(geom, p, load.get("face"))
    if not spots:
        return [Finding(UNKNOWN, f"示意切削载荷：{where}，夹得住没算")]
    cut = load["cut"]
    ill = load.get("illustrative") or []
    if callable(cut):                                     # 切宽跟着载荷面宽走（ADR-0260 S2a 表第 3 版）
        cut, ill = cut(width)
    rows = p.system.rows if p.system else []
    clamp_rows = [r for r in rows if r.role == "clamp"]
    if not clamp_rows or len(clamp_rows) != len(p.clamp_force_n) or any(f is None for f in p.clamp_force_n):
        return [Finding(UNKNOWN, "压板压在零件上的力没算出来，夹得住没算")]
    fc, d, rr, ar = cut
    cases = []
    for k, pc in enumerate(spots):
        cs, _ = milling_cases(fc, pc, (0.0, 0.0, 1.0), d, rr, ar, name=f"示意粗铣 位置 {k + 1}")
        cases += cs
    if first:
        cases.sort(key=lambda c: c.name not in first)
    mu = friction_for()
    free = Friction(0.0, "定位销与孔、仿形座的壁与零件有间隙，按无摩擦算")
    sup = []
    for r in rows:
        if r.role == "clamp" or r.pushed:
            continue
        k = Contact.make(r.name, r.point, r.normal)
        if r.unilateral:
            sup.append(Support(k, free if r.slick else mu, r.cap_n))
        else:                                             # 定位销：正反两向都能推，无摩擦
            sup += [Support(k, free, r.cap_n), Support(Contact.make(f"{r.name}-反", r.point, tuple(-x for x in r.normal)), free, r.cap_n)]
    cl = [Clamp(Contact.make(r.name, r.point, r.normal), f, free if r.slick else mu, "自研压板族 R5 算的下限（偏安全）")
          for r, f in zip(clamp_rows, p.clamp_force_n, strict=True)]
    cl += [Clamp(Contact.make(r.name, r.point, r.normal), p.clamp_force_n[0], mu, "扇形爪：三块的力一样大") for r in rows if r.pushed]
    if not load.get("safety"):
        return [Finding(UNKNOWN, "没选安全系数档，夹得住没算")]
    sk = safety_factor(load["safety"])
    spans = [None] * len(cl)
    if abs(p.axis[1][2]) > 0.9:                           # 压在平的端面上：合力在凸台范围里从严取；压在外圆顶上的只碰最高那条线，位置确定
        by = {x.name: x for x in p.pieces if x.role == "clamp"}
        for k, r in enumerate(clamp_rows):
            x = by.get(r.name)
            if x is not None and x.comp_id in p.designed:
                u = A._rot(1.0, 0.0, x.rot)
                h = float(p.designed[x.comp_id]["params"]["nose_land_length_mm"]["value"]) / 2
                spans[k] = (h * u[0], h * u[1], 0.0)
    cr = check_clamping_spans(sup, cl, spans, cases, None, safety=sk, stop_below=stop_below)
    p.f3 = cr
    out = [Finding(PASS, f"示意切削载荷放在{where}，{len(cases)} 个工况"),
           *(replace(f, message=f"F3：{f.message}") for f in cr.result.findings)]
    if ill:
        out.append(Finding(WARN, "用了示意值（ADR-0260 S2a，实际按工艺改）：" + "；".join(ill)))
    return out


def run(family_id: str, geom: Mapping, rec: Mapping, plates: Sequence[Mapping], stock: Mapping, comps: Mapping,
        cands: Mapping | None, margin: float, pin_plate: Mapping, load: Mapping | None = None, n_straps: int = 2,
        strap_force_n: float | None = None, series: bool | frozenset = False, need: float | None = None, firm=None) -> tuple[Placement, M.Locating | None]:
    """按方案族模板放件、出三矩阵、定位判断和五项。返回 (Placement, 定位判断)。load：示意切削载荷（ADR-0260 S2a 补充，
    见 hold_f3），不给就“夹得住”照旧判不了。firm：crush.Firm，直接模板挑摆法时连压不压得坏一起看（ADR-0260 S24）"""

    if family_id == "shaft-V":
        p = place_shaft(geom, rec, plates, comps, stock, cands, margin, n_straps, strap_force_n, series)
    elif family_id == "disc-H":
        p = place_disc(geom, rec, plates, comps, stock, cands, margin, pin_plate, n_straps, strap_force_n, series)
    elif M.is_template(family_id):
        from importlib import import_module

        from engine.fixture import endparts as EP
        hard: list[str] = []                                # 前面的摆法栽在哪几个工况上：下一种先查它们

        def held(q: Placement) -> float | None:
            known = firm is None or firm.ease(q)           # 会压坏的压板先把力矩降下来，再算夹不夹得住
            hold_f3(q, geom, load, need * EP.QUICK if EP.QUICK and need else None, hard)
            if EP.QUICK and q.f3 is not None and q.f3.worst_case and q.f3.worst_case not in hard:
                hard.append(q.f3.worst_case)
            s = None if q.f3 is None else next((f.measured for f in q.f3.result.findings if f.measured is not None), None)
            q.score = s if s is None or known else min(s, 0.01)      # 压力上限不知道、力矩降过头的排最后
            return q.score
        p = import_module(f"engine.fixture.{family_id.split('-')[0]}").place(family_id, geom, plates, comps, stock, cands, held if load else None, strap_force_n, series, need, **({"firm": firm} if family_id.startswith(("site-", "vise-", "chuck-", "soft-", "clasp-", "arbor-", "pocket-", "bolt-")) else {}))
    else:
        raise ValueError(f"方案族 {family_id} 没有放件模板（只有 {FAMILIES} 和直接模板表 scheme-{'、scheme-'.join(M.TEMPLATES)} 里的）")
    if p.ok and p.plate_comp is None:                                              # 最终复核：放好的全部件再求一次交（放件时是逐件查的）
        p.clashes = _clash_pairs(p.pieces, p.part_segs, A.plate_info(next(x for x in plates if x["id"] == p.plate)),
                                 p.skip_part)
        p.notes.append("已知风险：零件按回转体剖面查碰撞，同一轴段里有整圈外圆面就按它的半径算，不核同段里伸出的非圆凸起"
                       "（凸耳、键等），这类零件要按真实形状另查")
    fam = M.scheme_family(family_id)
    items = {k: CheckResult(k) for k in ITEMS}
    items["面向成组夹具的设计"].findings.append(Finding(WARN, f"方案族 {family_id}（{fam['name']}）模板直接放件（ADR-0260 S5）："
                                                              "元件落在孔系格点上，没走拼装搜索；模板骨架未经有经验的人确认（verified: false）"))
    loc = None
    if not p.ok:
        items["装得上"].findings.append(Finding(UNKNOWN, "按模板放不下：" + "；".join(p.why or ["原因没记下"])))
        for k in ("夹得住", "刀够得着不碰", "变形可接受", "库里的件够不够拼"):
            items[k].findings.append(Finding(UNKNOWN, "夹具没放出来"))
        p.items = items
        return p, None
    made = {x.comp_id for x in p.pieces if x.made} | ({p.plate} if p.plate_comp is not None and F.is_drilled(p.plate_comp) else set())
    if p.clashes:
        items["装得上"].findings.append(Finding(FAIL, "最终复核相碰：" + "；".join(p.clashes)))
    else:
        items["装得上"].findings.append(Finding(PASS, "零件放在平口钳（卡盘）里，最终复核：不和钳口（爪）相交") if family_id.startswith(("vise-", "chuck-", "soft-")) else Finding(WARN if made else PASS,
                                                f"{len(p.pieces)} 件落在底板 {short(p.plate)} 的孔上，最终复核：元件之间、元件与零件的包络不相交、"
                                                "不伸出底板、不占同一个孔" + (f"；其中 {len(made)} 种是自研件（要做）" if made else "")))
    for t in p.by_geometry:
        items["装得上"].findings.append(Finding(PASS, t))
    if load is None:
        items["夹得住"].findings.append(Finding(UNKNOWN, "没有工序的切削载荷，力封闭判不了；" + "；".join(p.clamp_force)))
    else:
        items["夹得住"].findings += hold_f3(p, geom, load)
        items["夹得住"].findings.append(Finding(PASS, "；".join(p.clamp_force)))
        if p.plate_comp is not None and p.part_boxes and (sp := top_spots(geom, p, load.get("face"))[0]) and (zt := p.part_boxes[0].hi[2]) - sp[0][2] > 1.0:
            items["夹得住"].findings.append(Finding(WARN, f"切削载荷放的高度是离底板 {sp[0][2]:.4g} mm（最高的平面），零件最高到 {zt:.4g} mm：要在更高处加工，夹得住得重算"))
    items["刀够得着不碰"].findings.append(Finding(UNKNOWN, "没有工序数据，加工面不知道，刀具通道没查"))
    items["变形可接受"].findings.append(Finding(UNKNOWN, "零件有限元没算（自研压板的夹紧力是下限，细长、薄壁零件要另核变形）"
                                                       + "".join(f"；{t}" for t in p.notes if t.startswith("压点在支承圆") or "是空心的" in t)))
    lib_txt = []
    if made:
        lib_txt.append("要做：" + "、".join(sorted({x.name + '（' + short(x.comp_id) + '）' for x in p.pieces if x.made})))
    items["库里的件够不够拼"].findings.append(Finding(WARN if (made or p.missing) else PASS,
                                                      "；".join([*lib_txt, *p.missing]) or "全部用库里的件"))
    p.items = items
    pid = p.plate
    p.bom = bom_of(p, pid)
    p.bom_lines = bom_lines(p.bom, stock, made, {x["id"] for x in plates})
    axis = p.axis
    loc = M.locating(p.system, fam, axis[0], axis[1])
    return p, loc


def verdict(p: Placement) -> str:
    return worst([r.status for r in p.items.values()]) if p.items else UNKNOWN


def to_run(p: Placement, loc, lib_text: str) -> dict:
    """写进 auto 记录的 runs.<库>：字段尽量和 run_job.to_dict 对齐（items、assembly、bom_lines），另加 scheme（放好的件）"""
    d = {"library": lib_text, "verdict": verdict(p), "datums": [], "points": [], "clamp_faces": [], "machined": [],
         "rotation": p.rotation, "items": {k: {"status": r.status, "findings": [[f.status, f.message] for f in r.findings]}
                                         for k, r in p.items.items()},
         "notes": list(p.notes), "keepout": []}
    d["assembly"] = {"status": "ok" if p.ok else "stuck", "plate": p.plate, "pose": None, "bom": p.bom, "steps": p.steps,
                     "stuck": {} if p.ok else {"方案族模板": "；".join(p.why)}, "notes": [],
                     "contacts": [[r.name, list(r.point), list(r.normal)] for r in (p.system.rows if p.system else []) if r.role != "clamp"],
                     "columns": []}
    if p.bom_lines:
        d["bom_lines"] = p.bom_lines
    d["scheme"] = {"family": p.family, "ok": p.ok, "plate": p.plate,
                   "offset": None if p.offset is None else [round(v, 6) for v in p.offset],
                   "rotation": None if p.rotation is None else [list(r) for r in p.rotation],   # 零件坐标→底板坐标的转向（画图用，ADR-0260 S6a）
                   "axis": None if p.axis is None else [list(p.axis[0]), list(p.axis[1])],
                   "pieces": [x.to_json() for x in p.pieces],
                   "part_boxes": [[list(b.lo), list(b.hi)] for b in p.part_boxes],
                   "clashes": p.clashes, "by_geometry": p.by_geometry, "missing": p.missing, "why": p.why}
    if p.straps:
        d["straps"] = p.straps                              # 系列压板各调到哪（ADR-0260 S16）
    if p.system is not None:
        d["system"] = {**p.system.to_json(), "family": p.family, "family_mode_used": True,
                       "locating": None if loc is None else {
                           "status": loc.result.status, "rank": loc.rank, "count": loc.count,
                           "free": [mm.describe() for mm in loc.free], "error_gain": loc.error_gain,
                           "robustness": None if loc.robustness is None else loc.robustness.status,
                           "text": [f.message for f in loc.result.findings]}}
    return d


__all__ = ["FAMILIES", "ITEMS", "Piece", "Placement", "bom_lines", "place_disc", "place_shaft", "run", "slabs", "to_run",
           "v_contacts", "verdict"]

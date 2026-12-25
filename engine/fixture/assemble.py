"""拼装搜索（ADR-0164 第 4、4a 节）：给定零件、定位点、压紧要求和有货的元件，在孔系底板上找一组“元件柱”把每个点都够到，
互不干涉、孔不重用、库存够；目标依次是元件个数最少、压紧点间距最大。确定性，纯函数：不联网、不调用 AI、不读数据库。

坐标：底板顶面中心为原点，z 向上（底板顶面 z = 0）。转角都是从上往下看逆时针。几何按长方体包络（偏保守）；
精确距离和刀具扫掠区在第 6 步做。拼不出时逐点写明卡在哪里，不猜。
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property

from engine.fixture import chain, conditions, connect, cpsat
from engine.fixture import f8 as f8m
from engine.fixture import f9 as f9m
from engine.fixture.elements import (
    ACTUATION,
    ACTUATION_TEXT,
    KIND_TEXT,
    POWERED_CLAMPS,
    SHAPE_PARAMS,
    SWING,
    body_prims,
)
from engine.values import nominal
from engine.workholding import tables

TOL = 1e-3                 # 高度、平面重合的数值容差（mm）
OVERLAP = 1e-6             # 重叠体积判定容差（mm）
MAX_BASE = 3               # 一根柱子下面最多垫几件
NODE_LIMIT = 200_000       # 分支限界的结点上限（一个位姿）
OPEN_POSES = 30            # 挑盖住零件少的拼法时，每个转角最多看几个拼得出的零件位置（只是搜索的细度）
KEEP_BASES = 2             # 同一位置同一工作元件只留几种垫法（_Search._prune）
WORK_LIMIT = 1_000_000     # 一个位姿里前向检查的次数上限（候选多时结点不多、检查很多，也要有个头）
TOTAL_NODES = 20_000_000   # 一次搜索所有位姿合计的检查次数上限（结点 + 前向检查；拼不出时约两分钟内说清）
POSES_PER_TURN = 30        # 每个高度、每个转角最多试几个平移（离底板中心从近到远）
POSES_TOTAL = 300          # 一块底板上最多试几个零件位置（高度、转角合计）。按底板分开算（ADR-0260 S8）：所有底板合用一个数时，
#                            库里支承高度一多，小底板就把数用完，轮不到装得下的大底板——库越大越拼不出；总量另由 TOTAL_NODES 封顶
ROTS = (0, 90, 180, 270)
RIGID = ("support_block", "spacer")
SIDE = ("stop", "locating_plate")
CLAMPS = ("clamp_strap", "toggle_clamp", *POWERED_CLAMPS)
WORK = ("hydraulic_work_support",)
SIDE_CLAMPS = ("side_clamp",)  # 侧压器（ADR-0222 C2b）：推压面水平推零件，只夹紧、不定位
PAD = ("rest_pad",)       # 支承钉（ADR-0205）：固定高度，只能装在柱子最上面，顶面（端面）托零件
# ISO 4032 六角螺母：公称直径 → (螺母高 m 最大值, 对边宽 s)，mm。可调挡块（ADR-0207 第 3 条）顶丝伸出量的下限取 m，
# 锁紧螺母外形按 s 计入干涉
ISO4032 = {6: (5.2, 10.0), 8: (6.8, 13.0), 10: (8.4, 16.0), 12: (10.8, 18.0), 16: (14.8, 24.0), 20: (18.0, 30.0)}
ARM_STEP = 1.0             # 转角缸臂长的取样步长（mm）：每个位置取落进压紧区域的最短臂长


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
    within: tuple[tuple[float, float], ...] = ()        # 给了：压紧点还要落在这个凸多边形里、离边不小于余量（底面支承围成的范围，ADR-0260 S13）
    holes: tuple[tuple[tuple[float, float], ...], ...] = ()   # 压紧面上的孔（零件坐标）：鼻端凸台不许碰（ADR-0260 S14）
    near: tuple[tuple[float, float, float], ...] = ()   # 给了：压紧点要在其中一个圆 (x, y, 半径) 里（零件坐标；从相似零件的旧方案搬来的位置，ADR-0260 S15）


@dataclass(frozen=True)
class WorkZone:
    """液压支撑托的底面区域（零件坐标，z 为该面高度，法向朝下）、几个支撑、支撑中心离区域边的余量。
    液压支撑在零件放好、定位后才锁住，只加刚性、不当定位点（ADR-0164 第 9 节）"""

    name: str
    polygon: tuple[tuple[float, float], ...]
    z: float
    count: int
    margin_mm: float


@dataclass
class Part:
    name: str
    boxes: list[Box]
    cover_mm: float = 0.0       # 外包长方体最多比真实表面多出多少（单元边长 + 外扩）：夹紧件端头碰面时，这一段与外包的重叠不算（ADR-0215）


# ---------------------------------------------------------------- 元件信息
def _num(comp: Mapping, name: str):
    pv = comp["params"].get(name)
    return nominal(pv) if isinstance(pv, Mapping) else None


def _pair(comp: Mapping, name: str):
    pv = comp["params"].get(name)
    v = pv.get("value") if isinstance(pv, Mapping) else None
    return (float(v[0]), float(v[1])) if isinstance(v, (list, tuple)) and len(v) == 2 else None


def _table(comp: Mapping, name: str):
    pv = comp["params"].get(name)
    v = pv.get("value") if isinstance(pv, Mapping) else None
    return tuple(tuple(float(x) for x in r) for r in v) if isinstance(v, (list, tuple)) else None


def _text(comp: Mapping, name: str):
    pv = comp["params"].get(name)
    v = pv.get("value") if isinstance(pv, Mapping) else None
    return v if isinstance(v, str) else None


def _ok_pair(v):
    """[最小, 最大] 要 0 < 最小 ≤ 最大且有限，否则当缺"""
    return v if v is not None and all(math.isfinite(x) for x in v) and 0 < v[0] <= v[1] else None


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
    actuation: str = "manual"
    arms: tuple[float, float] | None = None           # 转角缸允许臂长
    stroke: float | None = None
    swing: tuple[float, str] | None = None            # 转角、转向
    force_table: tuple | None = None
    pressure: tuple[float, float] | None = None        # 工作压力范围
    load_table: tuple | None = None
    shape: tuple = ()                                  # 外形参数（SHAPE_PARAMS 的名、值），缺的不在里面
    adm_table: tuple | None = None                     # 允许压力表 [臂长, 最高压力]
    flange_mount: str | None = None
    bolt_range: tuple[float, float] | None = None      # 压紧螺钉伸出可调范围（给了就由搜索定伸出量）
    caps: tuple = ()                                   # 带条件的能力（engine.fixture.conditions.Cap），F8 用
    lock: tuple = ()                                   # 自锁校核用的参数（楔角、偏心距、工作圆直径、最大升角、螺纹），F8 自锁用
    stiff: f9m.Stiff = f9m.NO_STIFF                    # F9 刚度用的参数（材料编号、接触面、样本刚度）
    mount_thread: str | None = None                    # 外螺纹拧进螺纹孔装法（mount_kind = thread）的螺纹，ADR-0205
    top_thread: str | None = None                      # 顶面孔网的螺纹（上面拧支承钉要对得上）
    tighten: float | None = None                       # 最大拧紧力矩（N·m，厂商给的），写进拼装说明
    adj: tuple | None = None                           # 可调挡块（ADR-0207）：(顶丝公称直径 d, 顶丝长 K, 顶丝孔高度, 对边宽 F, 螺母高 m, 螺母对边 s)
    adj_lack: str | None = None                        # 可调挡块缺什么（缺了不用）
    push: tuple | None = None                          # 侧压器（ADR-0222 C2b）：(推压面高下, 高上, 推压面宽, 行程下, 行程上, 松开后)
    push_lack: str | None = None                       # 侧压器缺什么或参数不对（不用）
    nose: tuple[float, float] | None = None            # 压板鼻端窄条 (宽, 长)（ADR-0260 S10）；不收窄 None
    land: tuple[float, float] | None = None            # 压板鼻端底面凸台 (沿压臂长, 宽)，压紧点在它中心（ADR-0260 S14）；没有 None
    adapter: tuple | None = None                       # 侧压器合成件（ADR-0222 C3）：(板厚, 目录件长, 目录件宽)，包络按板 + 目录件两块

    def g(self, name: str) -> float | None:
        return dict(self.shape).get(name)

    def clamp_lack(self) -> list[str]:
        """压紧件拼装要用、却缺的参数"""
        if self.kind in SWING:
            need = (("允许臂长", self.arms), ("压紧高度范围", self.clamp_h), ("转角和转向", self.swing),
                    ("压紧行程", self.stroke), ("转角行程", self.g("swing_stroke_mm")))
        else:
            need = (("压紧距离", self.reach), ("压紧高度范围", self.clamp_h))
            if self.kind in POWERED_CLAMPS:
                need += (("压紧行程", self.stroke),)          # 松开时抬起的空间要查
        if self.kind in POWERED_CLAMPS:                        # 干涉按真实外形查：活塞杆、压臂缺了就查不了
            bolt = self.g("contact_bolt_length_mm") if self.bolt_range is None else (
                self.bolt_range if self.g("arm_bottom_height_mm") is not None else None)
            need += (("活塞杆直径", self.g("rod_diameter_mm")), ("压臂宽", self.g("arm_width_mm")),
                     ("压臂厚", self.g("arm_thickness_mm")), ("压紧螺钉伸出长（没有螺钉写 0）", bolt))
        return [t for t, v in need if v is None]

    def table_arms(self) -> tuple[float, float] | None:
        """夹紧力表在每个压力下都有的臂长范围（插值不外推，臂长在这里面夹紧力才查得到）"""
        if not self.force_table:
            return None
        by: dict[float, list[float]] = {}
        for r in self.force_table:
            by.setdefault(r[0], []).append(r[1])
        lo, hi = max(min(v) for v in by.values()), min(max(v) for v in by.values())
        return (lo, hi) if lo <= hi else None


def elem_info(comp: Mapping) -> Elem:
    m = _port(comp, "mount")
    m_spec = m["spec"]
    mo = m["frame"]["origin_mm"]
    raw = m["spec"]["positions_mm"]
    raw = raw.get("value") if isinstance(raw, Mapping) else raw
    pos = tuple((float(a), float(b)) for a, b in raw)
    g = _port(comp, "grid_top")
    top = top_thread = None
    if g is not None:
        top_thread = _spec_text(g["spec"], "thread")
        go = g["frame"]["origin_mm"]
        top = (float(go[0]), float(go[1]), int(nominal(g["spec"]["count_x"])), int(nominal(g["spec"]["count_y"])))
    shape = tuple((k, float(_num(comp, k))) for k in SHAPE_PARAMS if _num(comp, k) is not None and _num(comp, k) >= 0)
    bolts = _pair(comp, "contact_bolt_length_range_mm")
    clamp_h = _pair(comp, "clamp_height_range_mm")
    m, stroke = dict(shape).get("arm_bottom_height_mm"), _num(comp, "clamp_stroke_mm")
    if clamp_h is None and bolts and m is not None and stroke:
        # 压紧螺钉可调：压紧点高 z 要有伸出量 b 让压臂底 z + b 落在 (m, m + 行程]（压紧行程以内、不顶到底）
        clamp_h = (m - bolts[1] + TOL, m + stroke - bolts[0])
    return Elem(comp["id"], comp["params"]["element_kind"]["value"], float(_num(comp, "length_mm")),
                float(_num(comp, "width_mm")), float(_num(comp, "height_mm")), (float(mo[0]), float(mo[1])), pos, top,
                _pair(comp, "height_range_mm"), _num(comp, "clamp_reach_mm"), clamp_h,
                _num(comp, "clamping_force_n"), _text(comp, "actuation") or ACTUATION.get(comp["params"]["element_kind"]["value"], "manual"),
                _ok_pair(_pair(comp, "arm_length_range_mm")),
                _num(comp, "clamp_stroke_mm"),
                (_num(comp, "swing_angle_deg"), _text(comp, "swing_direction"))
                if _num(comp, "swing_angle_deg") is not None and 0 < _num(comp, "swing_angle_deg") <= 180
                and _text(comp, "swing_direction") in ("cw", "ccw") else None,
                _table(comp, "clamping_force_table"), _pair(comp, "operating_pressure_range_mpa"),
                _table(comp, "support_load_table"),
                shape, _table(comp, "admissible_pressure_table"), _text(comp, "flange_mount"), bolts,
                conditions.caps_of(comp), _lock_params(comp), f9m.stiff_of(comp),
                _spec_text(m_spec, "thread") if _spec_text(m_spec, "mount_kind") in ("thread", "screw") else None, top_thread,
                _num(comp, "max_tightening_torque_nm"), *_adj_stop(comp), *_push(comp), _nose(comp), _land(comp), _adapter(comp))


def _nose(comp: Mapping) -> tuple[float, float] | None:
    """压板鼻端窄条 (宽, 长)；没写或不比板窄 None（按直鼻算包络，偏大）"""
    w, c, b = (_num(comp, k) for k in ("nose_width_mm", "nose_length_mm", "width_mm"))
    return (float(w), float(c)) if w and c and b and 0 < w < b and c > 0 else None


def _land(comp: Mapping) -> tuple[float, float] | None:
    e, w = _num(comp, "nose_land_length_mm"), _num(comp, "nose_land_width_mm")
    return (float(e), float(w)) if e and w else None


LAND_TOP_MM = 1.0                                               # clamp_strap_heel R9：板体比压紧点高的凸台高


def _adapter(comp: Mapping) -> tuple | None:
    """侧压器合成件（族 connection_plate_side_clamp，ADR-0222 C3）：(板厚, 目录件长, 目录件宽)；不是或缺数时 None（退回整块方块）"""
    if comp["params"]["element_kind"]["value"] not in SIDE_CLAMPS:
        return None
    t, top = _num(comp, "adapter_thickness_mm"), comp["params"].get("adapter_top_size_mm", {}).get("value")
    L, W, H = _num(comp, "length_mm"), _num(comp, "width_mm"), _num(comp, "height_mm")
    if t is None or not isinstance(top, list) or len(top) != 2 or None in (L, W, H):
        return None
    lc, wc = (float(v) for v in top)
    if not (0 < t < H and 0 < lc <= L + TOL and 0 < wc <= W + TOL):
        return None
    return (float(t), lc, wc)


def _force_when(e: Elem) -> str | None:
    """标定夹紧力的工况原文（拼装说明照写拧紧条件）；没写返回 None"""
    fc = conditions.find(e.caps, "clamping_force_n")
    return fc.condition if fc is not None and (fc.condition or "").strip() else None


def _push(comp: Mapping) -> tuple:
    """侧压器的推压参数（ADR-0222 C2b）：(push, push_lack)。不是侧压器 → (None, None)"""
    if comp["params"]["element_kind"]["value"] not in SIDE_CLAMPS:
        return None, None
    hr, rr = _pair(comp, "push_face_height_range_mm"), _pair(comp, "push_reach_range_mm")
    w, op = _num(comp, "push_face_width_mm"), _num(comp, "push_open_reach_mm")
    if hr is None or rr is None or w is None or op is None:
        return None, "缺推压面高度范围、推压面宽、可用行程或松开后的位置"
    H, W = _num(comp, "height_mm"), _num(comp, "width_mm")
    if H is None or W is None:
        return None, "缺高或宽"
    if not (0 <= hr[0] <= hr[1] <= H and 0 < w <= W and 0 <= rr[0] <= rr[1]):
        return None, ("推压参数不对（推压面高度要在 0 到元件高之间、下不大于上；推压面宽要大于 0、不大于元件宽；"
                      "行程下限不小于 0、不大于上限）")
    if op >= rr[1]:                                     # ADR-0222 C3（Eddie 12-11 定）：按位置判，哪个位置都松不开才不用
        return None, f"松开后退到 {op:g} mm，不小于行程上限 {rr[1]:g} mm，夹着的零件哪个位置都松不开"
    return (float(hr[0]), float(hr[1]), float(w), float(rr[0]), float(rr[1]), float(op)), None


def _adj_stop(comp: Mapping) -> tuple:
    """可调挡块的顶丝参数（ADR-0207）：(adj, adj_lack)。没写顶丝参数 → (None, None)"""
    th = _text(comp, "stop_screw_thread")
    if th is None:
        return None, None
    m = re.match(r"^M(\d+)", str(th).strip())
    K, F = _num(comp, "stop_screw_length_mm"), _num(comp, "body_across_flats_mm")
    hv = comp["params"].get("stop_screw_heights_mm", {}).get("value")
    if m is None or int(m.group(1)) not in ISO4032:
        return None, f"顶丝 {th} 不在 ISO 4032 螺母表里，伸出量下限定不了"
    if K is None or F is None or not hv:
        return None, "缺顶丝长、本体对边宽或顶丝孔高度"
    d = float(m.group(1))
    if K - d < ISO4032[int(d)][0]:
        return None, f"顶丝长 {K:g} 减 {d:g} 小于螺母高，伸出量没有可用范围"
    return (d, float(K), tuple(sorted(float(h) for h in hv)), float(F), *ISO4032[int(d)]), None


def _spec_text(spec: Mapping, name: str) -> str | None:
    pv = spec.get(name)
    return pv["value"] if isinstance(pv, Mapping) and isinstance(pv.get("value"), str) else None


LOCK_PARAMS = ("wedge_angle_deg", "eccentricity_mm", "eccentric_diameter_mm", "rise_angle_deg", "thread")


def _lock_params(comp: Mapping) -> tuple:
    out = []
    for n in LOCK_PARAMS:
        v = _text(comp, n) if n == "thread" else _num(comp, n)
        if v is not None:
            out.append((n, v))
    return tuple(out)


def _rot(x: float, y: float, deg: int) -> tuple[float, float]:
    return connect._rot(x, y, deg)


@dataclass(frozen=True)
class Placed:
    elem: Elem
    origin: tuple[float, float, float]                 # 元件原点（底面中心）
    rot: int
    envelope: tuple[Box, ...] | None = None            # 给了就用它当包络（压紧件：立柱 + 伸到压紧点的压臂）
    sweep: Box | None = None                           # 动作扫掠区（转角缸压臂转开、抬起）：查干涉，不查伸出底板

    @cached_property
    def _box(self) -> Box:
        cx, cy = (_rot(sx * self.elem.L / 2, sy * self.elem.W / 2, self.rot) for sx, sy in ((-1, -1), (1, 1)))
        xs, ys = sorted((cx[0], cy[0])), sorted((cx[1], cy[1]))
        o = self.origin
        return Box((o[0] + xs[0], o[1] + ys[0], o[2]), (o[0] + xs[1], o[1] + ys[1], o[2] + self.elem.H))

    def box(self) -> Box:
        return self._box

    def solid(self) -> tuple[Box, ...]:
        return self.envelope if self.envelope is not None else (self._box,)

    def boxes(self) -> tuple[Box, ...]:
        return (*self.solid(), self.sweep) if self.sweep is not None else self.solid()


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
    reach: float | None = None                         # 可调挡块：顶丝从本体平面伸出的长（ADR-0207）
    press_dir: tuple[float, float, float] = (0.0, 0.0, -1.0)   # 夹紧力方向（指向零件）：压板往下压，侧压水平推（ADR-0215）
    tip: Box | None = None     # 侧压顶丝端头碰面的那一段：只和“不含夹紧点”的零件外包长方体查碰（含夹紧点的那几块是端头要顶的面本身）
    tip_more: tuple[Box, ...] = ()   # 合成件本体前面那一层按每块本体分别切出来的（ADR-0222 C4），和 tip 同样查
    off_center_mm: float = 0.0   # 自研压板压紧点离板宽中线的距离（ADR-0260 S5）：压板弯曲、夹紧力仍按中线算，偏心扭转没校核

    nose_shift_mm: float = 0.0   # 自研压板鼻端窄条中线偏板宽中线多少（元件 +y 为正：从后端往鼻端看是左边；ADR-0260 S10），照它加工

    def tips(self) -> tuple[Box, ...]:
        return (() if self.tip is None else (self.tip,)) + self.tip_more

    @property
    def count(self) -> int:
        return len(self.parts)

    def flat(self):
        """(实体长方体, 扫掠区及其元件)：长方体写成 6 个数，查碰撞时少一层调用（只为快）"""
        f = self.__dict__.get("_flat")
        if f is None:
            f = (tuple((*x.lo, *x.hi) for p in self.parts for x in p.solid()),
                 tuple(((*p.sweep.lo, *p.sweep.hi), p) for p in self.parts if p.sweep is not None))
            self.__dict__["_flat"] = f
        return f

    def bbox(self) -> Box:
        """整根柱子（含扫掠区）的外接长方体：两根柱子的外接长方体不重叠就一定不碰，先用它筛（只为快）"""
        b = self.__dict__.get("_bbox")
        if b is None:
            bs = [x for p in self.parts for x in p.boxes()]
            b = Box(tuple(min(x.lo[k] for x in bs) for k in range(3)), tuple(max(x.hi[k] for x in bs) for k in range(3)))
            self.__dict__["_bbox"] = b
        return b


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
    al, ah, bl, bh = a.lo, a.hi, b.lo, b.hi                # 展开写（拼装搜索里调几百万次）；与逐轴 all(...) 同一判断
    return (al[0] < bh[0] - OVERLAP and bl[0] < ah[0] - OVERLAP and al[1] < bh[1] - OVERLAP and bl[1] < ah[1] - OVERLAP
            and al[2] < bh[2] - OVERLAP and bl[2] < ah[2] - OVERLAP)


def _seg_in_box(a, b, box: Box, eps: float = 1e-6) -> bool:
    """线段 a–b 有没有穿进矩形内部（贴着边不算）：Liang–Barsky"""
    t0, t1 = 0.0, 1.0
    for k in (0, 1):
        lo, hi, d = box.lo[k] + eps, box.hi[k] - eps, b[k] - a[k]
        if abs(d) < 1e-12:
            if not lo < a[k] < hi:
                return False
            continue
        u, v = sorted(((lo - a[k]) / d, (hi - a[k]) / d))
        t0, t1 = max(t0, u), min(t1, v)
        if t0 >= t1:
            return False
    return True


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


def land_on_face(q, u, land, poly, holes=()) -> bool:
    """凸台（中心 q，沿 u 长 land[0]、横向宽 land[1]，u 沿 x 或 y）整个在轮廓里（贴边可以）、不碰孔：四角、穿边、孔在凸台里都查"""
    a, b = land[0] / 2, land[1] / 2
    ends = [(q[0] + s * a * u[0], q[1] + s * a * u[1]) for s in (1, -1)]
    v = (-u[1], u[0])
    rect = [(ends[0][0] + b * v[0], ends[0][1] + b * v[1]), (ends[1][0] + b * v[0], ends[1][1] + b * v[1]),
            (ends[1][0] - b * v[0], ends[1][1] - b * v[1]), (ends[0][0] - b * v[0], ends[0][1] - b * v[1])]
    if not all(_inside_poly(p, poly) or _edge_dist(p, poly) <= 1e-6 for p in rect):
        return False
    box = Box((min(p[0] for p in rect), min(p[1] for p in rect), 0.0), (max(p[0] for p in rect), max(p[1] for p in rect), 0.0))
    x0, y0, x1, y1 = box.lo[0], box.lo[1], box.hi[0], box.hi[1]
    for ring in (poly, *holes):                          # 轮廓凹进来、孔边穿过都不行
        px, py = ring[-1][0], ring[-1][1]
        for q_ in ring:                                  # 整段都在矩形一侧的不可能穿过，先跳过（只为快）
            sx, sy, px, py = px, py, q_[0], q_[1]
            if (sx <= x0 and px <= x0) or (sx >= x1 and px >= x1) or (sy <= y0 and py <= y0) or (sy >= y1 and py >= y1):
                continue
            if _seg_in_box((sx, sy), (px, py), box):
                return False
    return not any(_inside_poly(q, h) for h in holes)


def _zone_test(poly, margin: float):
    """点在轮廓里、离边不小于余量的判定（与 _inside_poly 且 _edge_dist ≥ 余量 逐位相同，只为快）：边先算好，外框先筛，碰到不够远的边就停"""
    es = [(a[0], a[1], b[0], b[1], b[0] - a[0], b[1] - a[1], (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2)
          for a, b in zip(poly, [*poly[1:], poly[0]], strict=True)]
    x0, x1 = min(p[0] for p in poly), max(p[0] for p in poly)
    y0, y1 = min(p[1] for p in poly), max(p[1] for p in poly)
    lim, hyp = margin - 1e-9, math.hypot

    def ok(x: float, y: float) -> bool:
        if x < x0 or x > x1 or y < y0 or y > y1:
            return False
        inside = False
        for ax, ay, bx, by, dx, dy, d2 in es:
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
            px, py = x - ax, y - ay
            s = 0.0 if d2 == 0 else (px * dx + py * dy) / d2
            s = 0.0 if s < 0.0 else min(s, 1.0)
            if hyp(px - s * dx, py - s * dy) < lim:
                return False
        return inside
    return ok


def _pose_point(p, rot: int, t) -> tuple[float, float, float]:
    x, y = _rot(p[0], p[1], rot)
    return (x + t[0], y + t[1], p[2] + t[2])


def _near_w(z: ClampZone, rot: int, t) -> list[tuple[float, float, float]]:
    return [(*_pose_point((x, y, 0.0), rot, t)[:2], r) for x, y, r in z.near]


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
    clamp_step_mm: float = 0.0                          # 按零件开孔的底板：压板沿垂直压臂的方向每多少 mm 可放一个（0 = 只落孔网，ADR-0260 S11）

    def clamp_range(self, axis: int, lo: float, hi: float):
        """压板安装孔的行（列）号：按零件开孔的底板不限整数，每 clamp_step_mm 一个"""
        x0, p, n = (self.x0, self.px, self.nx) if axis == 0 else (self.y0, self.py, self.ny)
        k = self.clamp_step_mm / p
        if k <= 0:
            return _range(lo, hi, x0, p, n)
        return [round(q * k, 6) for q in range(max(0, math.ceil((lo - x0) / p / k - 1e-9)), math.floor(min(n - 1, (hi - x0) / p) / k + 1e-9) + 1)]

    def hole(self, i: float, j: float) -> tuple[float, float]:
        return (self.x0 + i * self.px, self.y0 + j * self.py)

    def cell_of(self, x: float, y: float):
        i, j = (x - self.x0) / self.px, (y - self.y0) / self.py
        ri, rj = round(i), round(j)
        if abs(i - ri) > 1e-6 or abs(j - rj) > 1e-6 or not (0 <= ri < self.nx and 0 <= rj < self.ny):
            return None
        return (ri, rj)


def _drill_step(spec: Mapping) -> float:
    """drilled_base_plate R1：压板横向孔位的细度 = (压板宽 3d + 2 向上圆整到 5 + 间隙) / 3：并排的压板隔三格，正好留出间隙"""
    d = float(str(spec["thread"]["value"]).lstrip("M"))
    return (5.0 * math.ceil((3.0 * d + 2.0) / 5.0 - 1e-9) + DRILL_CLAMP_GAP_MM) / 3.0


def plate_info(comp: Mapping) -> Plate:
    g = _port(comp, "grid_top")
    o, s = g["frame"]["origin_mm"], g["spec"]
    return Plate(comp["id"], float(_num(comp, "length_mm")), float(_num(comp, "width_mm")),
                 float(_num(comp, "height_mm")), g, float(o[0]), float(o[1]), float(nominal(s["pitch_x_mm"])),
                 float(nominal(s["pitch_y_mm"])), int(nominal(s["count_x"])), int(nominal(s["count_y"])),
                 _drill_step(s) if comp["id"].startswith(DRILL_PREFIX) else 0.0)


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
    if upper.mount_thread is not None and (lower.top_thread is None or _norm_t(lower.top_thread) != _norm_t(upper.mount_thread)):
        return False                                     # 拧进去的螺纹要和下面那件顶面孔网的螺纹一样（没写算不行）
    _, _, nx, ny = lower.top
    return all(round(px_ / pitch[0]) < nx and round(py_ / pitch[1]) < ny for px_, py_ in upper.mount_pos)


def _norm_t(s: str) -> str:
    return " ".join(str(s).split()).casefold()


# ---------------------------------------------------------------- 搜索
@dataclass
class Problem:
    part: Part
    points: list[LocPoint]
    zones: list[ClampZone]
    stock: dict[str, int]                               # 元件 id → 件数
    comps: dict[str, Mapping]                           # 元件 id → 组件
    work: list[WorkZone] = field(default_factory=list)  # 液压支撑托的区域
    clamp_actuation: str | None = None                  # 只用这种驱动方式的压紧件（manual / pneumatic / hydraulic）
    pressures: dict[str, float] = field(default_factory=dict)   # 系统压力 MPa（pneumatic / hydraulic），写进拼装说明
    keepout: list[Box] = field(default_factory=list)    # 刀具扫掠区（零件坐标，engine.fixture.cam_link.keepout）：元件不许进
    align_holes: bool = False                           # 定位点按孔距模数取过（ADR-0210）：平移优先让底面点正对孔位
    side_clamps: list[LocPoint] = field(default_factory=list)   # 侧压点（ADR-0215）：法向是推力方向（指向零件、水平）
    solver: str = "bnb"                                 # 选柱：bnb 分支限界（原来的）；cpsat 约束求解（ADR-0218 S4，OR-Tools 没装时退回 bnb）
    strap_tip: bool = False                             # 自研压板（DESIGN_PREFIX）的压臂包络只到压紧点（鼻端端面，_clamp_envelope）
    clamp_block: list[Box] = field(default_factory=list)   # 压紧柱不许进的地方（零件坐标）：自研定位板占的地方（ADR-0260 S5）
    extra_solids: dict[str, tuple] = field(default_factory=dict)   # 元件 id → 包络以外还要查碰撞的长方体（元件坐标 ((lo), (hi))，
    #                                                     z 从元件底量起）：自研压板的阶梯脚、等高支承（ADR-0260 S5）
    top_points: tuple[tuple[float, float], ...] = ()    # 零件俯视形状上的取样点（零件坐标）：给了就在拼得出的里面挑压紧件盖住零件少的
    #                                                     （ADR-0260 S10），代替“压紧点间距最大”；每个转角多看几个位置
    heights: tuple[float, ...] | None = None            # 只试这几个零件高度（自研压紧件按只拼定位定下的高度拼，ADR-0260 S5）
    zone_fit: bool = False                              # 零件位置不受支承柱限制（支承做成定位板上的垫，ADR-0260 S5）：居中的位置压不上时，
    #                                                     再按压紧点对孔网挪零件（_zone_poses）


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
    """可作垫底的刚性叠法（自下而上，最多 MAX_BASE 件，含空）：库存够、上一件能装在下一件顶面。
    元件完全相同的叠法只留一种（脚印、孔位不同的都留，免得丢解）"""
    seen: dict = {}
    for k in range(chain.max_base() + 1):
        for seq in itertools.product(rigid, repeat=k):
            if any(Counter(e.comp_id for e in seq)[c] > stock[c] for c in {e.comp_id for e in seq}):
                continue
            if not all(_fits_top(a, b, pitch) for a, b in itertools.pairwise(seq)):
                continue
            seen.setdefault(tuple(e.comp_id for e in seq), seq)
    return list(seen.values())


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


def _on_plate(pl: Plate, b: Box) -> bool:
    return -pl.L / 2 - TOL <= b.lo[0] and b.hi[0] <= pl.L / 2 + TOL and -pl.W / 2 - TOL <= b.lo[1] and b.hi[1] <= pl.W / 2 + TOL


def _top_hole(top: Placed):
    """支承顶面上的螺钉沉孔口：安装孔偏心、螺钉从顶面穿下去的支承钉（诺瑞勒 02390）→ (孔心 xy, 半径)；没有 None。
    孔口直径目录没标，按配的内六角圆柱头螺钉头径 + 2 mm 估（族表 connection_plate_side_clamp 的沉孔同一取法）"""
    e = top.elem
    m = re.match(r"^M(\d+)", e.mount_thread or "")
    if e.kind not in PAD or e.mount == (0.0, 0.0) or m is None:
        return None
    from engine.fixture.family import SHCS_HEAD_MM
    d = int(m.group(1))
    if d not in SHCS_HEAD_MM:
        return None
    mx, my = _rot(e.mount[0], e.mount[1], top.rot)
    return (top.origin[0] + mx, top.origin[1] + my), (SHCS_HEAD_MM[d][0] + 2.0) / 2


def _top_contact(top: Placed, P) -> tuple[float, float, float]:
    """支承点的实际接触点：顶面内离 P 最近的点（不落在边上）；可调支承的顶面是圆（直径取长、宽中小的）；
    支承钉的工作面是直径 contact_diameter_mm 的圆，凸面或没给直径时只认中心一点（ADR-0205）"""
    b = top.box()
    if top.elem.kind in ("adjustable_support", *PAD):
        cx, cy = (b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2
        if top.elem.kind in PAD:
            st = top.elem.stiff
            r = 0.0 if st.shape == "spherical" or not st.diameter else max(st.diameter / 2 - TOL, 0.0)
        else:
            r = min(top.elem.L, top.elem.W) / 2 - TOL
        dx, dy = P[0] - cx, P[1] - cy
        d = math.hypot(dx, dy)
        k = 1.0 if d <= r else r / d
        q = (cx + dx * k, cy + dy * k, P[2])
        hole = _top_hole(top)
        if hole is not None and math.dist(q[:2], hole[0]) < hole[1]:
            return (math.inf, math.inf, P[2])            # 落在顶面的螺钉沉孔口里：那里没有料，不算支承上了（ADR-0260 S8）
        return q
    return (_clip(P[0], b.lo[0], b.hi[0]), _clip(P[1], b.lo[1], b.hi[1]), P[2])


def nose_shift(e: Elem, off: float) -> float:
    """压紧点离板宽中线 off 时，鼻端窄条中线偏多少：先跟着压紧点偏，最多偏到窄条侧边与板边齐平（clamp_strap_heel R8）"""
    if e.nose is None:
        return 0.0
    lim = (e.W - e.nose[0]) / 2
    return max(-lim, min(lim, off))


def _clamp_envelope(top: Placed, q, to_tip: bool = False, tip=None) -> tuple[Box, ...]:
    """压紧件包络：安装孔处的立柱（脚印取元件宽 × 宽，从元件底到压紧高度再加元件高）+ 压臂（安装孔到压紧点，
    宽取元件宽，高从压紧高度到再加元件高）。压臂坐在零件顶面上，与零件只接触不重叠。
    to_tip：压紧点就在鼻端端面（自研压板 clamp_strap_heel，“压紧点取鼻端端面”）——压臂沿伸出方向只到压紧点，
    不再往前多算半个宽（ADR-0260 S5）；横向照旧 ± 半宽"""
    e, o = top.elem, top.origin
    mx, my = _rot(e.mount[0], e.mount[1], top.rot)
    hx, hy = o[0] + mx, o[1] + my
    w = e.W / 2
    post = Box((hx - w, hy - w, o[2]), (hx + w, hy + w, q[2] + e.H))
    end = (q[0], q[1]) if tip is None else tip           # tip：压紧点离了板宽中线时，鼻端端面中点
    top_z = q[2] + e.H + (LAND_TOP_MM if e.land else 0.0)
    if to_tip and (abs(end[0] - hx) < 1e-9 or abs(end[1] - hy) < 1e-9):
        if e.land:                                       # 鼻端端面在压紧点前面半个凸台长（ADR-0260 S14）
            n_ = abs(end[0] - hx) + abs(end[1] - hy)
            end = tuple(v + (v - h) / n_ * e.land[0] / 2 for v, h in zip(end, (hx, hy), strict=True))
            post = replace(post, hi=(*post.hi[:2], top_z))
        wx, wy = (w, 0.0) if abs(end[0] - hx) < 1e-9 else (0.0, w)
        if getattr(e, "nose", None) is not None and abs(end[0] - hx) + abs(end[1] - hy) > e.nose[1] + 1e-9:       # 鼻端窄条（ADR-0260 S10）
            nw, nc = e.nose
            ax = 1 if wx else 0                          # 压臂沿哪个轴
            sg = 1.0 if end[ax] > (hx, hy)[ax] else -1.0
            root = [end[0], end[1]]
            root[ax] -= sg * nc                          # 收窄开始处
            tipc = [end[0], end[1]]
            tipc[1 - ax] += nose_shift(e, q[1 - ax] - end[1 - ax])
            side = (nw / 2, 0.0) if ax == 1 else (0.0, nw / 2)
            r2 = [tipc[0], tipc[1]]
            r2[ax] = root[ax]
            body = Box((min(hx, root[0]) - wx, min(hy, root[1]) - wy, q[2]), (max(hx, root[0]) + wx, max(hy, root[1]) + wy, top_z))
            nose = Box((min(r2[0], tipc[0]) - side[0], min(r2[1], tipc[1]) - side[1], q[2]),
                       (max(r2[0], tipc[0]) + side[0], max(r2[1], tipc[1]) + side[1], top_z))
            return (post, body, nose)
        arm = Box((min(hx, end[0]) - wx, min(hy, end[1]) - wy, q[2]), (max(hx, end[0]) + wx, max(hy, end[1]) + wy, top_z))
    else:
        arm = Box((min(hx, q[0]) - w, min(hy, q[1]) - w, q[2]), (max(hx, q[0]) + w, max(hy, q[1]) + w, q[2] + e.H))
    return (post, arm)


def _extra_boxes(top: Placed, boxes) -> list[Box]:
    """元件坐标的长方体（Problem.extra_solids）→ 底板坐标（转角 90° 的倍数）"""
    out = []
    o = top.origin
    for (x0, y0, z0), (x1, y1, z1) in boxes:
        pts = [_rot(x, y, top.rot) for x in (x0, x1) for y in (y0, y1)]
        out.append(Box((min(p[0] for p in pts) + o[0], min(p[1] for p in pts) + o[1], o[2] + z0),
                       (max(p[0] for p in pts) + o[0], max(p[1] for p in pts) + o[1], o[2] + z1)))
    return out


def _prim_box(top: Placed, q: Mapping) -> Box:
    """元件坐标的长方体或竖直圆柱（外接方）→ 底板坐标的长方体（转角只有 90° 的倍数）"""
    if q["shape"] == "box":
        lo, size = q["min_mm"], q["size_mm"]
        xy = [(lo[0], lo[1]), (lo[0] + size[0], lo[1] + size[1])]
        z = (lo[2], lo[2] + size[2])
    else:
        b, r = q["base_mm"], q["radius_mm"]
        xy = [(b[0] - r, b[1] - r), (b[0] + r, b[1] + r)]
        z = (b[2], b[2] + q["length_mm"])
    pts = [_rot(x, y, top.rot) for x in (xy[0][0], xy[1][0]) for y in (xy[0][1], xy[1][1])]
    o = top.origin
    return Box((min(p[0] for p in pts) + o[0], min(p[1] for p in pts) + o[1], o[2] + z[0]),
               (max(p[0] for p in pts) + o[0], max(p[1] for p in pts) + o[1], o[2] + z[1]))


def _body_boxes(top: Placed) -> list[Box]:
    """气动、液压元件不动的部分：转接板、法兰、缸体（engine.fixture.elements.body_prims，圆柱按外接方）"""
    e = top.elem
    return [_prim_box(top, q) for q in body_prims(e.L, e.W, e.H, dict(e.shape), e.flange_mount)]


def _powered_envelope(top: Placed, q) -> tuple[tuple[Box, ...], Box]:
    """气动、液压缸的包络，按厂商样本的外形尺寸（ADR-0164 第 9 节）：法兰、缸体、活塞杆（缸体顶到压臂中部）、
    压紧螺钉（压紧点到压臂底）、压臂（转轴后半个臂宽到压紧点前半个臂宽，宽 × 厚），压臂排在最后。
    扫掠区：压臂抬起压紧行程，转角缸再边转边抬一个转角行程，转过的扇形按外接长方体；高度从压紧点到压臂顶加两段行程"""
    e, o = top.elem, top.origin
    hx, hy = o[0], o[1]                               # 缸轴在元件中心（有转接板时安装孔不在中心）
    aw, at, rd = e.g("arm_width_mm"), e.g("arm_thickness_mm"), e.g("rod_diameter_mm")
    bolt_l, bolt_d = e.g("contact_bolt_length_mm") or 0.0, e.g("contact_bolt_diameter_mm")
    w = aw / 2
    body_top = o[2] + (e.g("body_height_mm") or e.H)
    z_arm = q[2] + bolt_l
    boxes = _body_boxes(top)
    if z_arm + at / 2 > body_top + TOL:
        boxes.append(Box((hx - rd / 2, hy - rd / 2, body_top), (hx + rd / 2, hy + rd / 2, z_arm + at / 2)))
    if bolt_l > 0:
        bd = (bolt_d or aw) / 2                           # 没给螺钉直径时按压臂宽（偏保守）
        boxes.append(Box((q[0] - bd, q[1] - bd, q[2]), (q[0] + bd, q[1] + bd, z_arm)))
    arm = Box((min(hx, q[0]) - w, min(hy, q[1]) - w, z_arm), (max(hx, q[0]) + w, max(hy, q[1]) + w, z_arm + at))
    boxes.append(arm)
    top_z = z_arm + at + (e.stroke or 0.0) + (e.g("swing_stroke_mm") or 0.0)
    if e.kind in SWING and e.swing is not None:
        ang, direction = e.swing
        r = math.hypot(q[0] - hx, q[1] - hy) + w
        a0 = math.degrees(math.atan2(q[1] - hy, q[0] - hx))
        a1 = a0 + ang if direction == "cw" else a0 - ang          # 压下时顺时针转 → 松开的位置在逆时针一侧
        lo_a, hi_a = min(a0, a1), max(a0, a1)
        angs = [lo_a, hi_a] + [k * 90.0 for k in range(math.ceil(lo_a / 90.0), math.floor(hi_a / 90.0) + 1)]
        xs = [hx] + [hx + r * math.cos(math.radians(a)) for a in angs]
        ys = [hy] + [hy + r * math.sin(math.radians(a)) for a in angs]
        sweep = Box((min(xs) - w, min(ys) - w, q[2]), (max(xs) + w, max(ys) + w, top_z))
    else:
        sweep = Box((arm.lo[0], arm.lo[1], q[2]), (arm.hi[0], arm.hi[1], top_z))
    return tuple(boxes), sweep


SWING_SAMPLES = 48         # 两个转角缸同时转动时的取样数（每份不到 4°；取样之间的移动量加进臂宽，偏保守）


def _arm_rect(top: Placed, angle_deg: float, pad: float):
    """转角缸压臂在水平面上的长方形（四个角）：从转轴往后 t/2 到压紧点再往前 t/2，宽 t，各边再放宽 pad"""
    e, o = top.elem, top.origin
    hx, hy = o[0], o[1]                               # 缸轴在元件中心
    w = e.g("arm_width_mm") / 2 + pad
    a = math.radians(angle_deg)
    u, v = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    return [(hx + s * u[0] + t * v[0], hy + s * u[1] + t * v[1]) for s, t in
            ((-w, -w), (e.reach + w, -w), (e.reach + w, w), (-w, w))]


def _rects_meet(r1, r2) -> bool:
    """两个凸四边形相交（分离轴）"""
    for poly in (r1, r2):
        for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1], strict=True):
            n = (y0 - y1, x1 - x0)
            p1 = [n[0] * x + n[1] * y for x, y in r1]
            p2 = [n[0] * x + n[1] * y for x, y in r2]
            if max(p1) <= min(p2) + OVERLAP or max(p2) <= min(p1) + OVERLAP:
                return False
    return True


def _swing_pair_clash(p: Placed, q: Placed) -> bool:
    """两个转角缸的扫掠区重叠时，按同一回路同时动作、同步转动细查：抬起后的转动阶段，压臂高度范围重叠时，
    每 1/SWING_SAMPLES 行程取一次两根压臂的位置，看长方形碰不碰。抬起、压下阶段压臂停在压紧角度，脚印就是压臂本身，
    已按实体查过。不是两个转角缸（直压缸的扫掠区就是压臂上方）时按长方体重叠算碰"""
    if p.elem.kind not in SWING or q.elem.kind not in SWING:
        return True
    phases = []
    for t in (p, q):
        e = t.elem
        a0 = float(t.rot)                                  # 压臂沿元件 +x（转过 rot）伸到压紧点
        a1 = a0 + e.swing[0] if e.swing[1] == "cw" else a0 - e.swing[0]
        arm = t.envelope[-1]
        lo = arm.lo[2] - (e.g("contact_bolt_length_mm") or 0.0) + e.stroke   # 抬起压紧行程后开始转（含压紧螺钉）
        hi = arm.hi[2] + e.stroke + e.g("swing_stroke_mm")                   # 边转边抬一个转角行程
        aw = e.g("arm_width_mm")
        phases.append((a0, a1, lo, hi, math.radians(e.swing[0]) / SWING_SAMPLES * (e.reach + aw / 2)))
    (pa0, pa1, pz0, pz1, pp), (qa0, qa1, qz0, qz1, qp) = phases
    if pz1 <= qz0 + OVERLAP or qz1 <= pz0 + OVERLAP:
        return False
    for k in range(SWING_SAMPLES + 1):
        f = k / SWING_SAMPLES
        if _rects_meet(_arm_rect(p, pa1 + (pa0 - pa1) * f, pp / 2), _arm_rect(q, qa1 + (qa0 - qa1) * f, qp / 2)):
            return True
    return False


def _hit(a, b) -> bool:
    return (a[0] < b[3] - OVERLAP and b[0] < a[3] - OVERLAP and a[1] < b[4] - OVERLAP and b[1] < a[4] - OVERLAP
            and a[2] < b[5] - OVERLAP and b[2] < a[5] - OVERLAP)


SAME_PRESS_FRAC = 0.5      # 压点水平距离不到压头宽的这个比例、高度差不到 SAME_PRESS_DZ_MM 算压同一处（ADR-0260 S6 审图后补）
SAME_PRESS_DZ_MM = 1.0


def _press_gap(c: Column) -> float:
    """往下压的压紧柱压头占的宽：压紧件俯视短边（压板的板宽；液压转角缸等动力压紧件按缸体短边近似，偏保守）"""
    e = c.parts[-1].elem
    return min(e.L, e.W)


def _same_press(a: Column, b: Column) -> bool:
    """两根往下压的压紧柱压点离得不到压头宽的一半：等于压同一处，算碰（压板鼻端包络只到压紧点，两块从两边伸到同一点时
    包络刚好相接、查不出来；挑线杆曾两块压板压同一点，ADR-0260 S6）。离得再远些的，压头真挤不挤由包络求交查"""
    if a.press is None or b.press is None or a.press_dir[2] > -0.9 or b.press_dir[2] > -0.9:
        return False
    if abs(a.press[2] - b.press[2]) >= SAME_PRESS_DZ_MM:  # 不同高度的两处（台阶上下），压头挤不挤由包络求交查
        return False
    return math.dist(a.press[:2], b.press[:2]) < SAME_PRESS_FRAC * max(_press_gap(a), _press_gap(b)) - TOL


def _columns_clash(a: Column, b: Column) -> bool:
    """两根柱子碰不碰（与逐件 _placed_clash 相同的判定），另加压点挤在一起（_same_press）"""
    if _same_press(a, b):
        return True
    sa, wa = a.flat()
    sb, wb = b.flat()
    if any(_hit(x, y) for x in sa for y in sb):
        return True
    if any(_hit(x, y) for x in sa for y, _ in wb) or any(_hit(x, y) for x, _ in wa for y in sb):
        return True
    return any(_hit(x, y) and _swing_pair_clash(p, q) for x, p in wa for y, q in wb)


def _placed_clash(p: Placed, q: Placed) -> bool:
    """两件元件碰不碰：实体与实体、实体与扫掠区按长方体；两个扫掠区都有时交给 _swing_pair_clash 细查"""
    if any(_overlap(x, y) for x in p.solid() for y in q.boxes()) or any(_overlap(x, y) for x in p.boxes() for y in q.solid()):
        return True
    return p.sweep is not None and q.sweep is not None and _overlap(p.sweep, q.sweep) and _swing_pair_clash(p, q)


def _adj_high(s: _Search, z: float, slide: float) -> str:
    """可调挡块的顶丝孔高度（含下面垫的）够不到点高 ± 挪动量时的说明（ADR-0207）；够得到或没有可调挡块时为空"""
    zs = sorted({round(sh.top.origin[2] + h, 6) for sh in s.shapes["adjstop"] for h in sh.top.elem.adj[2]})
    if not zs or any(abs(v - z) <= slide + 1e-9 for v in zs):
        return ""
    return f"；可调挡块的顶丝孔离底板 {'、'.join(f'{v:g}' for v in zs)} mm，够不到点高 {z:.4g} mm（点能上下挪 {slide:.3g} mm）"


def _adj_why(s: _Search, P, n, slide: float) -> str:
    """有可调挡块却够不到时说清原因（ADR-0207）：顶丝孔高度（含下面垫的）够不到点高 ± 挪动量；
    或顶丝只能沿孔排中心线顶，点离最近的孔排太远"""
    if not s.shapes["adjstop"]:
        return ""
    high = _adj_high(s, P[2], slide)
    if high:
        return high
    pl = s.plate
    other = 1 if abs(n[0]) > 0.5 else 0
    x0, p_ = (pl.x0, pl.px) if other == 0 else (pl.y0, pl.py)
    off = abs((P[other] - x0) / p_ - round((P[other] - x0) / p_)) * p_
    if off > slide + 1e-9:
        return (f"；可调挡块的顶丝穿过本体中心、本体压在孔上，只能沿孔排中心线顶，"
                f"这个点离最近的孔排 {off:.3g} mm（点能挪 {slide:.3g} mm）")
    return ""


def _push_body(top: Placed, bx: Box, axis: int, sgn: float, f: float) -> tuple[Box, ...]:
    """侧压器本体：合成件（ADR-0222 C3）按板（元件长 × 宽 × 板厚）+ 目录件（前沿齐推压面、横向在元件中线上）两块，
    其他按元件外形一块"""
    ad = top.elem.adapter
    if ad is None:
        return (bx,)
    t, lc, wc = ad
    other = 1 - axis
    z0 = top.origin[2]
    plate = Box(bx.lo, (*bx.hi[:2], z0 + t))
    c = (bx.lo[other] + bx.hi[other]) / 2
    lo, hi = [0.0, 0.0, z0 + t], [0.0, 0.0, bx.hi[2]]
    lo[axis], hi[axis] = sorted((f, f - sgn * lc))
    lo[other], hi[other] = c - wc / 2, c + wc / 2
    return (plate, Box(tuple(lo), tuple(hi)))


def _cut_front(b: Box, axis: int, sgn: float, f: float, slab: float) -> Box | None:
    """把盒子在推压面 f 后面 slab 厚的那一层切掉（那一层并进端头另查）；切完没了返回 None"""
    lo, hi = list(b.lo), list(b.hi)
    if sgn > 0:
        hi[axis] = min(hi[axis], f - slab)
    else:
        lo[axis] = max(lo[axis], f + slab)
    return Box(tuple(lo), tuple(hi)) if hi[axis] - lo[axis] > TOL else None


def _adj_envelope(top: Placed, c, axis: int, sgn: float, z: float, reach: float, tip_free: float = 0.0) -> tuple[Box, ...]:
    """可调挡块的外形（ADR-0207）：本体（顶丝从一个六角平面穿出，沿顶丝方向长 F、横向取对角宽 J，高 E）
    + 伸向零件的顶丝（截面按螺纹公称直径）+ 锁紧螺母（ISO 4032，紧贴本体，截面按对边宽 s 的外接圆）
    + 顶丝另一头伸出本体的部分（K − p − F 大于 0 时）"""
    d, K, _, F, m, s = top.elem.adj
    bx = top.box()
    other = 1 - axis
    J = max(top.elem.L, top.elem.W)
    lo, hi = list(bx.lo), list(bx.hi)
    lo[axis], hi[axis] = c[axis] - F / 2, c[axis] + F / 2
    lo[other], hi[other] = c[other] - J / 2, c[other] + J / 2
    b = Box(tuple(lo), tuple(hi))
    e_nut = s / math.cos(math.radians(30))

    def seg(a: float, b_: float, w: float) -> Box:
        lo, hi = [0.0, 0.0, z - w / 2], [0.0, 0.0, z + w / 2]
        lo[axis], hi[axis] = sorted((c[axis] + sgn * a, c[axis] + sgn * b_))
        lo[other], hi[other] = c[other] - w / 2, c[other] + w / 2
        return Box(tuple(lo), tuple(hi))
    # tip_free：顶丝端头碰零件那一段不算进包络（侧压时端头顶在面上，零件外包长方体比真实表面多出的那一层会和它重叠）
    out = [b, seg(F / 2, F / 2 + max(reach - tip_free, 0.0), d), seg(F / 2, F / 2 + m, e_nut)]
    back = K - reach - F
    if back > TOL:
        out.append(seg(-F / 2, -F / 2 - back, d))
    return tuple(out)


def _work_envelope(top: Placed) -> tuple[Box, ...]:
    """液压支撑：缸体 + 柱塞（给了缸体高和柱塞直径时分开算，否则整个长 × 宽 × 高）"""
    e, o = top.elem, top.origin
    pd, bh = e.g("plunger_diameter_mm"), e.g("body_height_mm")
    if not (pd and bh) or e.H <= bh:
        return (top.box(),)
    b = top.box()
    cx, cy = (b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2
    return (*_body_boxes(top), Box((cx - pd / 2, cy - pd / 2, o[2] + bh), (cx + pd / 2, cy + pd / 2, o[2] + e.H)))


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
        self.skipped: list[str] = []
        self.pruned = False
        ok = {}
        for cid, comp in prob.comps.items():
            if prob.stock.get(cid, 0) <= 0:
                continue
            m = _port(comp, "mount")
            if m is None or connect.check(plate.port, m).status != "pass":
                continue
            kind = comp["params"]["element_kind"]["value"]
            # 长、宽、高每件都要（外形包络）；其余缺了就不用的参数由种类功能表的 needs 给（ADR-0215）；
            # 压紧件、可调挡块其余参数缺时另有说明（clamp_lack、adj_lack）
            need = chain.needs(comp)
            lack = [t for k, t in (("length_mm", "长"), ("width_mm", "宽"), ("height_mm", "高")) if _num(comp, k) is None]
            if "height_range_mm" in need and _pair(comp, "height_range_mm") is None:
                lack.append("调节范围")
            if lack:
                self.skipped.append(f"{KIND_TEXT.get(kind, kind)} {cid} 缺{'、'.join(lack)}，没用")
                continue
            e = elem_info(comp)
            if e.adj_lack:
                self.skipped.append(f"可调挡块 {cid}：{e.adj_lack}，没用")
                continue
            if e.push_lack:
                self.skipped.append(f"侧压器 {cid}：{e.push_lack}，没用")
                continue
            ok[cid] = e
        self.elems = ok
        self.pitch = (plate.px, plate.py)
        rigid = [e for e in ok.values() if chain.stackable(prob.comps[e.comp_id])]
        self.bases = _bases(rigid, prob.stock, self.pitch)
        self.missing: list[str] = list(self.skipped)
        for e in ok.values():
            if e.kind in CLAMPS and e.clamp_lack():
                self.missing.append(f"{KIND_TEXT[e.kind]} {e.comp_id} 缺{'、'.join(e.clamp_lack())}，没用")
        self.shapes: dict[str, list[Shape]] = {"rigid": [], "adjust": [], "pad": [], "side": [], "adjstop": [], "clamp": [],
                                               "work": [], "sidepush": []}
        for base in self.bases:
            for rot in ROTS:
                if base:
                    sh = _shape(plate, base, None, rot)
                    if sh:
                        self.shapes["rigid"].append(replace(sh, height=sum(e.H for e in base[:-1])))
                for e in ok.values():
                    group = chain.group(prob.comps[e.comp_id])   # 分组由种类功能表定（ADR-0215）
                    if group is None or (group == "clamp" and (e.clamp_lack() or (
                            prob.clamp_actuation is not None and e.actuation != prob.clamp_actuation))):
                        continue
                    sh = _shape(plate, base, e, rot)
                    if sh:
                        self.shapes[group].append(sh)

    def _prune(self, cols: list[Column]) -> list[Column]:
        """同一个点、同一孔位、同一转角、同一工作元件且工作元件位置相同的柱子，只是垫法不同：只留件数最少、
        垫块占地最小的 KEEP_BASES 种（候选成百上千时组合搜索做不完）。删过就记下，拼不出时如实说“在保留的垫法里”"""
        groups: dict = {}
        for c in cols:
            top = c.parts[-1]
            key = (c.cell, c.rot, top.elem.comp_id, tuple(round(v, 3) for v in top.origin), c.press, c.contact)
            groups.setdefault(key, []).append(c)
        out = []
        for g in groups.values():
            g.sort(key=lambda c: (c.count, sum(p.elem.L * p.elem.W for p in c.parts[:-1])))
            if len(g) > KEEP_BASES:
                self.pruned = True
            out += g[:KEEP_BASES]
        return sorted(out, key=lambda c: c.count)

    def base_heights(self) -> list[float]:
        return sorted({round(sum(e.H for e in b), 6) for b in self.bases})

    def _cols(self, name, sh: Shape, cells, press=None, contact=None, P=None, slide=0.0, tip=None):
        """contact(工作元件) → 实际接触点；接触点要在给定点 P 的挪动范围内。压紧柱的压紧件包络换成
        “立柱（安装孔处，从底到压紧高度再加元件高）+ 压臂（安装孔到压紧点，压紧高度以上）”，与零件照样查干涉"""
        out = []
        pl = self.plate
        for cell in cells:
            got = sh.at(pl, cell)
            if got is None:
                continue
            parts, holes = got
            q = c = None
            if parts[-1].elem.kind in WORK:
                parts[-1] = replace(parts[-1], envelope=_work_envelope(parts[-1]))
            if press is not None:
                hx, hy = pl.hole(*cell)
                q = (press[0] + hx, press[1] + hy, press[2])
                if parts[-1].elem.kind in POWERED_CLAMPS:
                    env, sw = _powered_envelope(parts[-1], q)
                    parts[-1] = replace(parts[-1], envelope=env, sweep=sw)
                else:
                    top = parts[-1]
                    env = _clamp_envelope(top, q, self.prob.strap_tip and top.elem.comp_id.startswith(DESIGN_PREFIXES),
                                          None if tip is None else (tip[0] + hx, tip[1] + hy))
                    parts[-1] = replace(top, envelope=(*env, *_extra_boxes(top, self.prob.extra_solids.get(top.elem.comp_id, ()))))
            if contact is not None:
                c = contact(parts[-1])
                if P is not None and any(abs(u - v) > slide + 1e-9 for u, v in zip(c, P, strict=True)):
                    continue
            if any(not _on_plate(pl, b) for p in parts for b in p.solid()):
                continue                                         # 元件伸出底板边
            col = Column(name, cell, sh.rot, parts, holes, q, c)
            if press is not None and tip is not None:
                col.off_center_mm = math.hypot(press[0] - tip[0], press[1] - tip[1])
                vx, vy = _rot(0.0, 1.0, sh.rot)
                col.nose_shift_mm = round(nose_shift(sh.top.elem, (press[0] - tip[0]) * vx + (press[1] - tip[1]) * vy), 6)
            out.append(col)
        return out

    def columns_for_support(self, name, P, slide=0.0):
        pl, out = self.plate, []
        for sh in self.shapes["rigid"] + self.shapes["adjust"] + self.shapes["pad"]:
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
            out += self._cols(name, sh, cells, contact=lambda top: _top_contact(top, P), P=P, slide=slide)
        return self._prune(out)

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

            def contact(top, axis=axis, other=other):
                bx = top.box()
                q = [0.0, 0.0, _clip(P[2], bx.lo[2], bx.hi[2])]
                q[axis] = P[axis]
                q[other] = _clip(P[other], bx.lo[other], bx.hi[other])
                return tuple(q)
            out += self._cols(name, sh, cells, contact=contact, P=P, slide=slide)
        out += self._adj_side(name, P, n, slide)
        return self._prune(out)

    def columns_for_side_clamp(self, name, P, n, slide=0.0) -> list[Column]:
        """侧压点（ADR-0215）：种类功能表里能侧推夹紧的元件从对面推向零件——侧压器的推压面（ADR-0222 C2b），
        可调挡块的顶丝端头；力的方向 n（水平、指向零件），不算定位点"""
        cols = self._adj_side(name, P, n, slide, role="clamp")
        out = self._push_side(name, P, n, slide)
        cv = self.prob.part.cover_mm
        for c in cols:
            tip = None
            if cv > 0:                                   # 端头最后 cover_mm 一段（包络里去掉了），另查
                lo, hi = list(c.contact), list(c.contact)
                d = c.parts[-1].elem.adj[0] / 2
                for k in range(3):
                    if n[k] != 0:
                        lo[k], hi[k] = sorted((c.contact[k], c.contact[k] - n[k] * cv))
                    else:
                        lo[k], hi[k] = c.contact[k] - d, c.contact[k] + d
                tip = Box(tuple(lo), tuple(hi))
            out.append(replace(c, press=c.contact, contact=None, press_dir=tuple(float(v) for v in n), tip=tip))
        return self._prune(out)

    def _push_side(self, name, P, n, slide=0.0) -> list[Column]:
        """侧压器（ADR-0222 C2b）推这个侧面点：元件推的方向（元件坐标 +x 转过来）要等于 n；装在接触点外侧，
        推压面（外形朝 n 的那一面）到接触点的距离落在可用行程里，接触点高度落在推压面高度范围里、横向落在推压面宽里
        （都允许点在面内挪 slide）。夹紧点 = 接触点（高度、横向收进推压面里）；包络 = 本体 + 推压件伸出的那一段
        （截面按推压面宽 × 推压面高度范围；碰零件的最后 cover_mm 一段另查，同可调挡块）"""
        pl, out = self.plate, []
        axis = 0 if abs(n[0]) > 0.5 else 1
        other = 1 - axis
        sgn = 1.0 if n[axis] > 0 else -1.0
        x0, p, cnt = (pl.x0, pl.px, pl.nx) if axis == 0 else (pl.y0, pl.py, pl.ny)
        o0, op, on = (pl.x0, pl.px, pl.nx) if other == 0 else (pl.y0, pl.py, pl.ny)
        cv = self.prob.part.cover_mm
        for sh in self.shapes["sidepush"]:
            if not chain.can(self.prob.comps[sh.top.elem.comp_id], "clamp"):
                continue
            d = _rot(1.0, 0.0, sh.rot)
            if abs(d[0] - n[0]) > 1e-9 or abs(d[1] - n[1]) > 1e-9:
                continue
            hlo, hhi, w, rlo, rhi, rel = sh.top.elem.push
            z0 = sh.top.origin[2]
            if not (z0 + hlo - slide - 1e-9 <= P[2] <= z0 + hhi + slide + 1e-9):
                continue
            b = sh.top.box()
            face = b.hi[axis] if sgn > 0 else b.lo[axis]
            mid = (b.lo[other] + b.hi[other]) / 2
            a1, a2 = sorted((P[axis] - face - sgn * rhi, P[axis] - face - sgn * rlo))
            for i in _range(a1, a2, x0, p, cnt):
                for j in _range(P[other] - slide - w / 2 - mid, P[other] + slide + w / 2 - mid, o0, op, on):
                    cell = (i, j) if axis == 0 else (j, i)
                    got = sh.at(pl, cell)
                    if got is None:
                        continue
                    parts, holes = got
                    top = parts[-1]
                    bx = top.box()
                    f = bx.hi[axis] if sgn > 0 else bx.lo[axis]
                    reach = sgn * (P[axis] - f)
                    if not (rlo - 1e-9 <= reach <= rhi + 1e-9) or reach <= rel + TOL:
                        continue                         # 取的推压距离要大于松开位置，零件才取放得出（ADR-0222 C3）
                    c = (bx.lo[other] + bx.hi[other]) / 2
                    q = [0.0, 0.0, min(max(P[2], top.origin[2] + hlo), top.origin[2] + hhi)]
                    q[axis], q[other] = P[axis], min(max(P[other], c - w / 2), c + w / 2)
                    if any(abs(u - v) > slide + 1e-9 for u, v in zip(q, P, strict=True)):
                        continue
                    lo, hi = [0.0, 0.0, top.origin[2] + hlo], [0.0, 0.0, top.origin[2] + hhi]
                    lo[axis], hi[axis] = sorted((f, f + sgn * max(reach - cv, 0.0)))
                    lo[other], hi[other] = c - w / 2, c + w / 2
                    body = _push_body(top, bx, axis, sgn, f)
                    if not _on_plate(pl, body[0]) or any(not _on_plate(pl, bb) for pp in parts[:-1] for bb in pp.solid()[:1]):
                        continue                         # 本体伸出底板边（推压件伸出去不算）
                    whole = body
                    slab = max(cv - reach, 0.0)          # 本体前面离接触平面不到 cover_mm 的那一层（ADR-0222 C3）：并进端头另查
                    if slab > TOL:
                        body = tuple(_cut_front(b, axis, sgn, f, slab) for b in body)
                        body = tuple(b for b in body if b is not None)
                        if not body:                     # 本体沿推的方向比那一层还薄：不用（包络不能为空）
                            continue
                    env = (*body, Box(tuple(lo), tuple(hi))) if reach - cv > TOL else body
                    parts[-1] = replace(top, envelope=env)
                    tip, more = None, ()
                    if cv > 0:
                        tl, th = list(q), list(q)
                        tl[axis], th[axis] = sorted((q[axis], q[axis] - sgn * min(cv, reach)))
                        tl[other], th[other] = c - w / 2, c + w / 2
                        tl[2], th[2] = top.origin[2] + hlo, top.origin[2] + hhi
                        if slab > TOL:
                            # 端头连本体前面那一层：横向、高度按每块本体分别取（合成件的板和目录件各一块，ADR-0222 C4；
                            # 合在一个盒子里会把板宽、目录件高拼成一大块，碰到其实碰不到的凸台）；单块本体的与原来一样
                            ends = []
                            for b in whole:
                                el, eh = list(b.lo), list(b.hi)
                                el[axis], eh[axis] = sorted((q[axis], f - sgn * slab))
                                ends.append(Box(tuple(el), tuple(eh)))
                            tip, more = ends[-1], tuple(ends[:-1])
                        else:
                            tip = Box(tuple(tl), tuple(th))
                    out.append(Column(name, cell, sh.rot, parts, holes, tuple(q), None, reach,
                                      tuple(float(v) for v in n), tip, more))
        return out

    def _adj_side(self, name, P, n, slide=0.0, role="locate") -> list[Column]:
        """可调挡块（ADR-0207）够这个侧面点：本体中心离点沿 −n 方向 F/2 + p，p 在 [m, K − d] 里（m 是 ISO 4032 螺母高，
        K − d 保证顶丝在本体里至少旋合一倍公称直径）；顶丝轴线过本体中心，高度取某个顶丝孔；接触点按顶丝端头中心一点算。
        本体可绕压紧螺钉任意转（三个顶丝孔在不同的面上），外形按六角外接圆的外接方块算"""
        pl, out = self.plate, []
        axis = 0 if abs(n[0]) > 0.5 else 1
        other = 1 - axis
        sgn = 1.0 if n[axis] > 0 else -1.0
        x0, p, cnt = (pl.x0, pl.px, pl.nx) if axis == 0 else (pl.y0, pl.py, pl.ny)
        o0, op, on = (pl.x0, pl.px, pl.nx) if other == 0 else (pl.y0, pl.py, pl.ny)
        for sh in self.shapes["adjstop"]:
            if not chain.can(self.prob.comps[sh.top.elem.comp_id], role):
                continue
            d, K, hs, F, m, _ = sh.top.elem.adj
            zs = [sh.top.origin[2] + h for h in hs if abs(sh.top.origin[2] + h - P[2]) <= slide + 1e-9]
            if not zs:
                continue
            b = sh.top.box()
            c0 = ((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2)     # 本体中心（相对柱子所在孔）
            a1, a2 = sorted((P[axis] - sgn * (F / 2 + K - d), P[axis] - sgn * (F / 2 + m)))
            for i in _range(a1 - c0[axis], a2 - c0[axis], x0, p, cnt):
                for j in _range(P[other] - slide - c0[other], P[other] + slide - c0[other], o0, op, on):
                    cell = (i, j) if axis == 0 else (j, i)
                    got = sh.at(pl, cell)
                    if got is None:
                        continue
                    parts, holes = got
                    top = parts[-1]
                    bx = top.box()
                    cx = ((bx.lo[0] + bx.hi[0]) / 2, (bx.lo[1] + bx.hi[1]) / 2)
                    reach = sgn * (P[axis] - cx[axis]) - F / 2
                    if not (m - 1e-9 <= reach <= K - d + 1e-9):
                        continue
                    z = min(zs, key=lambda v: abs(v - P[2]))
                    q = [0.0, 0.0, z]
                    q[axis], q[other] = P[axis], cx[other]
                    free = self.prob.part.cover_mm if role == "clamp" else 0.0
                    parts[-1] = replace(top, envelope=_adj_envelope(top, cx, axis, sgn, z, reach, free))
                    if any(not _on_plate(pl, bb) for pp in parts[:-1] for bb in pp.solid()) or not _on_plate(
                            pl, parts[-1].envelope[0]):
                        continue                         # 本体伸出底板边（顶丝、螺母伸出去不算）
                    out.append(Column(name, cell, sh.rot, parts, holes, None, tuple(q), reach))
        return out

    def side_coords(self, n, z, slide=0.0) -> list[float]:
        pl = self.plate
        axis = 0 if abs(n[0]) > 0.5 else 1
        x0, p, cnt = (pl.x0, pl.px, pl.nx) if axis == 0 else (pl.y0, pl.py, pl.ny)
        return sorted({round(x0 + i * p + c, 6) for c, _ in self.side_consts(n, z, slide) for i in range(cnt)})

    def _in_zone(self, q, poly_w, margin) -> bool:
        return _inside_poly(q, poly_w) and _edge_dist(q, poly_w) >= margin - 1e-9

    def _land_ok(self, q, u, land, poly_w, within_w, holes_w) -> bool:
        """凸台整个在压紧面里、不碰孔；前后沿都在支承范围里、离边 ≥ 1 mm（ADR-0260 S14）"""
        a = land[0] / 2
        return land_on_face(q, u, land, poly_w, holes_w) and (
            not within_w or all(self._in_zone((q[0] + s * a * u[0], q[1] + s * a * u[1]), within_w, 1.0) for s in (1, -1)))

    def columns_for_clamp(self, zone: ClampZone, poly_w, z_w, within_w=(), holes_w=(), near_w=()):
        """转角缸的臂长是设计变量：每个位置取落进压紧区域（离边不小于余量）的最短臂长（按 ARM_STEP 取样）"""
        out = []
        pl = self.plate
        xs, ys = [q[0] for q in poly_w], [q[1] for q in poly_w]
        # 只为快（ADR-0260 S5，结果与逐个算相同）：柱子按 _prune 的排序（件数、垫块占地）先算，同一 _prune 组已留够 KEEP_BASES 根、
        # 已经删过（self.pruned）、且组里已有原顺序更靠前的柱子时，后面的垫法不再生成；落点查找按 (安装孔位置, 方向, 臂长, 横移, 孔位) 记下来复用。
        # 生成完按原来的顺序（柱子种类、孔位）排回去再 _prune，保留的柱子和顺序都不变
        shapes = self.shapes["clamp"]
        order = sorted(range(len(shapes)), key=lambda i: (len(shapes[i].parts), sum(p.elem.L * p.elem.W for p in shapes[i].parts[:-1])))
        kept: Counter = Counter()
        first: dict = {}                                  # 每组已生成的柱子里原顺序最靠前的 (柱子种类, 孔位)：_prune 的组按它排先后
        fit_memo: dict = {}
        tagged: list = []
        on_face = _zone_test(poly_w, zone.margin_mm)
        in_sup = _zone_test(within_w, zone.margin_mm) if within_w else None

        def fits(x, y, u, land):                          # 支承范围只有三条边，先查它；几个条件都要满足，先后不影响结果
            return ((not near_w or any(math.hypot(x - a, y - b) <= r_ for a, b, r_ in near_w))
                    and (in_sup is None or in_sup(x, y)) and on_face(x, y)
                    and (land is None or self._land_ok((x, y), u, land, poly_w, within_w, holes_w)))
        for si in order:
            sh = shapes[si]
            e = sh.top.elem
            if not (e.clamp_h[0] - TOL <= z_w - sh.height <= e.clamp_h[1] + TOL):
                continue
            if e.bolt_range is not None:                 # 伸出量：让压紧发生在压紧行程中段，够不到中段时取能取的最近值
                m, z_rel = e.g("arm_bottom_height_mm"), z_w - sh.height
                b = min(max(m + e.stroke / 2 - z_rel, e.bolt_range[0]), e.bolt_range[1])
                if not (m + TOL < z_rel + b <= m + e.stroke + TOL):
                    continue
                e = replace(e, shape=(*e.shape, ("contact_bolt_length_mm", round(b, 6))))
                sh = replace(sh, parts=(*sh.parts[:-1], replace(sh.top, elem=e)))
            if e.kind in POWERED_CLAMPS:                 # 缸轴在元件中心（有转接板时安装孔不在中心）
                hx0, hy0 = sh.top.origin[0], sh.top.origin[1]
            else:
                mx, my = _rot(e.mount[0], e.mount[1], sh.rot)
                hx0, hy0 = sh.top.origin[0] + mx, sh.top.origin[1] + my
            ux, uy = _rot(1.0, 0.0, sh.rot)
            if e.kind in SWING:
                lo, hi = e.arms
                arms = [lo + k * ARM_STEP for k in range(math.floor((hi - lo) / ARM_STEP + 1e-9) + 1)]
                if hi - arms[-1] > 1e-9:
                    arms.append(hi)
                # 夹紧力表、允许压力表都查得到的臂长先试，其次只有夹紧力表查得到的，最后其余的
                ta = e.table_arms()
                adm = (min(r[0] for r in e.adm_table), max(r[0] for r in e.adm_table)) if e.adm_table else None

                def rank(r, ta=ta, adm=adm):
                    in_f = ta is None or ta[0] - 1e-9 <= r <= ta[1] + 1e-9
                    in_a = adm is None or adm[0] - 1e-9 <= r <= adm[1] + 1e-9
                    return 0 if in_f and in_a else (1 if in_f else 2)
                arms = sorted(arms, key=rank)                # sorted 是稳定的：同一档里仍从短到长
                p_sys = self.prob.pressures.get(e.actuation)
                if e.adm_table and p_sys is not None:        # 系统压力已定：超过允许压力的臂长不用（表外的留着，校核判 unknown）
                    arms = [r for r in arms if (lim := tables.admissible(e.adm_table, r)) is None or lim >= p_sys - 1e-9]
                    if not arms:
                        continue
            else:
                arms = [e.reach]
            ends = [(hx0 + r * ux, hy0 + r * uy) for r in (min(arms), max(arms))]
            box_cells = itertools.product(
                _range(min(xs) - max(c[0] for c in ends), max(xs) - min(c[0] for c in ends), pl.x0, pl.px, pl.nx),
                _range(min(ys) - max(c[1] for c in ends), max(ys) - min(c[1] for c in ends), pl.y0, pl.py, pl.ny))
            # 自研压板（strap_tip）：压紧点取鼻端端面上的一点，可以离板宽中线 s，|s| ≤ 半宽 − 余量（压紧点离压板侧边也留压紧区的余量）；
            # 先试中线（s = 0），再按 |s| 从小到大，每 ZONE_FIT_STEP_MM 一档（只是搜索的细度，ADR-0260 S5）
            band = (self.prob.strap_tip and e.comp_id.startswith(DESIGN_PREFIXES) and e.kind not in SWING)
            land = e.land if band else None
            smax = 0.0 if not band else (e.W - (e.nose[0] if e.nose else e.W)) / 2 if land else max(0.0, e.W / 2 - zone.margin_mm)   # 有凸台的压紧点总在窄条中线上（R8）
            offs = [0.0] + [k * ZONE_FIT_STEP_MM * sg for k in range(1, math.floor(smax / ZONE_FIT_STEP_MM + 1e-9) + 1) for sg in (1, -1)]
            vx, vy = -uy, ux
            if band:                                     # 横向挪了，搜孔的范围也放宽
                gx = (min(xs) - max(c[0] for c in ends) - smax, max(xs) - min(c[0] for c in ends) + smax)
                gy = (min(ys) - max(c[1] for c in ends) - smax, max(ys) - min(c[1] for c in ends) + smax)
                along = 0 if abs(ux) > 0.5 else 1            # 压臂方向仍落孔网（长短由伸出量调），横向按零件开孔时可以更细
                box_cells = itertools.product(
                    _range(*gx, pl.x0, pl.px, pl.nx) if along == 0 else pl.clamp_range(0, *gx),
                    _range(*gy, pl.y0, pl.py, pl.ny) if along == 1 else pl.clamp_range(1, *gy))
            fkey = (round(hx0, 6), round(hy0, 6), round(ux, 9), round(uy, 9), tuple(arms), tuple(offs))
            for ci, cell in enumerate(box_cells):
                mk = (fkey, cell)
                if mk in fit_memo:
                    rs_ = fit_memo[mk]
                else:
                    hx, hy = pl.hole(*cell)
                    bx, by = hx + hx0, hy + hy0
                    rs_ = fit_memo[mk] = next(((r, so) for so in offs for r in arms
                                               if fits(bx + r * ux + so * vx, by + r * uy + so * vy, (ux, uy), land)), None)
                if rs_ is None:
                    continue
                r, so = rs_
                hx, hy = pl.hole(*cell)
                press = (hx0 + r * ux + so * vx, hy0 + r * uy + so * vy, z_w)
                top_o = sh.top.origin
                gkey = (cell, sh.rot, e.comp_id, (round(top_o[0] + hx, 3), round(top_o[1] + hy, 3), round(top_o[2], 3)),
                        (press[0] + hx, press[1] + hy, press[2]))
                if self.pruned and kept[gkey] >= KEEP_BASES and first[gkey] < (si, ci):
                    continue                             # 这一组已留够、垫法更多的反正会被 _prune 删掉；组里已有原顺序更靠前的，不影响组的先后
                sh2 = sh if r == e.reach else replace(sh, parts=(*sh.parts[:-1], replace(sh.top, elem=replace(e, reach=r))))
                got = self._cols(zone.name, sh2, [cell], press, tip=(hx0 + r * ux, hy0 + r * uy) if so else None)
                if got:
                    kept[gkey] += 1
                    first[gkey] = min(first.get(gkey, (si, ci)), (si, ci))
                    if kept[gkey] > KEEP_BASES:
                        self.pruned = True
                    tagged += [((si, ci), c) for c in got]
        tagged.sort(key=lambda t: t[0])
        out = [c for _, c in tagged]
        return self._prune(out)

    def columns_for_work(self, zone: WorkZone, poly_w, z_w):
        """液压支撑柱：柱塞中心落在区域里（离边不小于余量），柱塞能托到该面的高度"""
        out = []
        pl = self.plate
        xs, ys = [q[0] for q in poly_w], [q[1] for q in poly_w]
        for sh in self.shapes["work"]:
            top = sh.top
            need = z_w - sh.height
            if not (top.elem.adjust[0] - TOL <= need <= top.elem.adjust[1] + TOL):
                continue
            sh2 = replace(sh, parts=(*sh.parts[:-1], Placed(replace(top.elem, H=need), top.origin, top.rot)))
            b = sh2.top.box()
            cx, cy = (b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2
            cells = [c for c in itertools.product(_range(min(xs) - cx, max(xs) - cx, pl.x0, pl.px, pl.nx),
                                                  _range(min(ys) - cy, max(ys) - cy, pl.y0, pl.py, pl.ny))
                     if self._in_zone((cx + pl.hole(*c)[0], cy + pl.hole(*c)[1]), poly_w, zone.margin_mm)]
            out += self._cols(zone.name, sh2, cells, contact=lambda top: (
                (top.box().lo[0] + top.box().hi[0]) / 2, (top.box().lo[1] + top.box().hi[1]) / 2, z_w))
        return self._prune(out)


class _Index(list):
    """零件外包长方体按 xy 网格分桶：查一个长方体可能碰哪些（只是加速，结果与逐个查相同）"""
    CELL = 50.0

    def __init__(self, boxes):
        super().__init__(boxes)
        self.grid: dict = {}
        for k, b in enumerate(self):
            for i in range(math.floor(b.lo[0] / self.CELL), math.floor(b.hi[0] / self.CELL) + 1):
                for j in range(math.floor(b.lo[1] / self.CELL), math.floor(b.hi[1] / self.CELL) + 1):
                    self.grid.setdefault((i, j), []).append(k)

    def near(self, x: Box) -> list[Box]:
        ks: set[int] = set()
        for i in range(math.floor(x.lo[0] / self.CELL), math.floor(x.hi[0] / self.CELL) + 1):
            for j in range(math.floor(x.lo[1] / self.CELL), math.floor(x.hi[1] / self.CELL) + 1):
                ks.update(self.grid.get((i, j), ()))
        return [self[k] for k in sorted(ks)]


def _conflict(col: Column, chosen: Sequence[Column], part_boxes: Sequence[Box], stock, used: Counter,
              keep: Sequence[Box] = ()) -> bool:
    for c in chosen:
        if col.holes & c.holes:
            return True
        if _same_press(col, c) or (_overlap(col.bbox(), c.bbox()) and _columns_clash(col, c)):
            return True
    for a in col.parts:
        for x in a.boxes():
            for pb in (part_boxes.near(x) if isinstance(part_boxes, _Index) else part_boxes):
                if _overlap(x, pb):
                    return True
        if any(_overlap(x, kb) for x in a.solid() for kb in keep):     # 刀具扫掠区（加工时压臂在压紧位置，不算装卸扫掠区）
            return True
    if col.tip is not None and col.press is not None:
        # 侧压顶丝端头那一段（ADR-0215）：外包长方体越过顶的那个面不超过“外包多出的一层”的，是这个面本身的外包，不算碰；
        # 越过更多的（旁边的凸台、台阶）照样算碰。也不许进刀具扫掠区
        q, d = col.press, col.press_dir
        ax = max(range(3), key=lambda k: abs(d[k]))
        cover = col.tip.hi[ax] - col.tip.lo[ax]

        def beyond(pb):                                 # 外包长方体越过接触平面（往零件外、推力反方向）多少
            return (q[ax] - pb.lo[ax]) if d[ax] > 0 else (pb.hi[ax] - q[ax])
        for tb in col.tips():
            if any(_overlap(tb, pb) and beyond(pb) > cover + 1e-6 for pb in part_boxes):
                return True
            if any(_overlap(tb, kb) for kb in keep):
                return True
            if col.parts and col.parts[-1].elem.kind in SIDE_CLAMPS and any(_overlap(tb, x) for c in chosen for p in c.parts for x in p.solid()):
                return True                             # 侧压器端头（连本体前面那一层，ADR-0222 C3）不许和别的柱子重叠
    for c in chosen:
        if c.tip is not None and c.press is not None and c.parts and c.parts[-1].elem.kind in SIDE_CLAMPS and any(
                _overlap(tb, x) for tb in c.tips() for p in col.parts for x in p.solid()):
            return True
    add = Counter(p.elem.comp_id for p in col.parts)
    return any(used[c] + n > stock.get(c, 0) for c, n in add.items())


def _search_pose(s: _Search, prob: Problem, rot: int, t, notes: list[str], early: bool = True, budget=None):
    """一个位姿下的分支限界：先求元件最少，再在同样件数下让压紧点间距最大。
    返回 (柱子列表, 卡住的原因, 走到第几个点)。early 为真时遇到第一个够不到的点就停（搜索用），为假时把每个点都查完（报原因用）"""
    def posed(boxes):
        out = []
        for b in boxes:
            c1, c2 = _pose_point(b.lo, rot, t), _pose_point(b.hi, rot, t)
            out.append(Box(tuple(min(a, b_) for a, b_ in zip(c1, c2, strict=True)),
                           tuple(max(a, b_) for a, b_ in zip(c1, c2, strict=True))))
        return out
    part_boxes = _Index(posed(prob.part.boxes))
    keep = posed(prob.keepout)
    block = posed(prob.clamp_block)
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
            why = "没有挡块、定位板的侧面能落在这个点上" + _adj_why(s, P, n, p.slide_mm)
        else:
            raise ValueError(f"定位点 {p.name} 的法向只能是 +z 或 ±x、±y（第 4 步的范围）")
        ok = [c for c in cands if not _conflict(c, [], part_boxes, prob.stock, free, keep)]
        if not ok:
            stuck[p.name] = why if not cands else (
                "能够到的元件柱都和零件干涉，或进了刀具扫掠区" if keep else "能够到的元件柱都和零件干涉")
            if early:
                return None, stuck, len(slots)
        slots.append((p.name, ok, 1))
    for p in prob.side_clamps:
        P, n = _pose_point(p.point, rot, t), _pose_dir(p.normal, rot)
        if not (n[2] == 0 and (abs(n[0]) == 1 or abs(n[1]) == 1)):
            raise ValueError(f"侧压点 {p.name} 的推力方向只能是 ±x、±y")
        cands = [c for c in s.columns_for_side_clamp(p.name, P, n, p.slide_mm)
                 if not _conflict(c, [], part_boxes, prob.stock, free, keep)]
        if not cands:
            stuck[p.name] = ("侧压：没有能从这一侧推到该点的元件（种类功能表里能夹紧的侧推件：侧压器、可调挡块的顶丝；"
                             "顶丝够得着的位置伸出底板边、和零件干涉或进了刀具扫掠区的不算）"
                             + _adj_why(s, P, n, p.slide_mm))
            if early:
                return None, stuck, len(slots)
        slots.append((p.name, cands, 1))
    for z in prob.zones:
        poly, win = ([_pose_point((x, y, 0.0), rot, t)[:2] for x, y in q] for q in (z.polygon, z.within))
        hw = [[_pose_point((x, y, 0.0), rot, t)[:2] for x, y in h] for h in z.holes]
        cands = [c for c in s.columns_for_clamp(z, poly, z.z + t[2], win, hw, _near_w(z, rot, t)) if not _conflict(c, [], part_boxes, prob.stock, free, keep)
                 and not any(_overlap(x, bb) for p_ in c.parts for x in p_.solid() for bb in block)]
        if len(cands) < z.count:
            stuck[z.name] = ((f"压紧点落不到区域里（够到的 {len(cands)} 个，要 {z.count} 个；进了刀具扫掠区的不算）" if keep
                              else f"压紧点落不到区域里（够到的 {len(cands)} 个，要 {z.count} 个）")
                             + ("；" + "；".join(s.missing) if s.missing else ""))
        slots.append((z.name, cands, z.count))
    for z in prob.work:
        poly = [_pose_point((x, y, 0.0), rot, t)[:2] for x, y in z.polygon]
        cands = [c for c in s.columns_for_work(z, poly, z.z + t[2]) if not _conflict(c, [], part_boxes, prob.stock, free, keep)]
        if len(cands) < z.count:
            stuck[z.name] = f"液压支撑落不到区域里，或托不到该面的高度（够到的 {len(cands)} 个，要 {z.count} 个）"
        slots.append((z.name, cands, z.count))
    if stuck:
        return None, stuck, len(slots) - len(stuck)
    zones = {z.name for z in prob.zones}
    # 压紧槽要几个点互不冲突，组合最紧，放最前；其余按候选从少到多
    slots.sort(key=lambda sl: (sl[0] not in zones, len(sl[1])))
    lb: list[int] = []

    def bounds():                                       # 下界：剩下各槽最少要几件
        lb[:] = [0] * (len(slots) + 1)
        for k in range(len(slots) - 1, -1, -1):
            lb[k] = lb[k + 1] + slots[k][2] * min(c.count for c in slots[k][1])
    bounds()
    best: dict = {"n": math.inf, "cols": None, "spread": -math.inf}
    pts = [_pose_point((x, y, 0.0), rot, t)[:2] for x, y in prob.top_points]
    masks: dict = {}

    def mask(c: Column) -> int:
        """压紧柱盖住哪些俯视取样点（按位）"""
        if id(c) not in masks:
            rs = [(x.lo[0], x.lo[1], x.hi[0], x.hi[1]) for p in c.parts for x in p.solid()]
            masks[id(c)] = sum(1 << i for i, (x, y) in enumerate(pts) if any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rs))
        return masks[id(c)]

    def score(cols) -> float:
        return _open_score(cols, mask) if pts else _spread(cols)
    nodes = [0]
    cache: dict = {}
    cnt: dict = {}

    def counts(c: Column) -> Counter:
        if id(c) not in cnt:
            cnt[id(c)] = Counter(p.elem.comp_id for p in c.parts)
        return cnt[id(c)]

    def clash(a: Column, b: Column) -> bool:
        key = (id(a), id(b)) if id(a) < id(b) else (id(b), id(a))
        if key not in cache:
            cache[key] = bool(a.holes & b.holes) or _same_press(a, b) or (_overlap(a.bbox(), b.bbox()) and _columns_clash(a, b))
        return cache[key]

    work = [0]
    if prob.solver == "cpsat":                              # 约束求解（ADR-0218 S4）
        def spread(a: Column, b: Column):                   # 往下压的压紧柱之间的间距（与 _spread 同口径）
            down = (0.0, 0.0, -1.0)
            if a.press and b.press and tuple(a.press_dir) == down == tuple(b.press_dir) and a.target in zones and b.target in zones:
                return math.dist(a.press, b.press)
            return None
        r = cpsat.select(slots, clash, counts, prob.stock, spread=spread if sum(z.count for z in prob.zones) > 1 else None)
        if r is None:
            notes.append("约束求解没用上（没装 OR-Tools，或候选太多），这个位姿用分支限界")
        else:
            if budget is not None:
                budget[0] -= r.pairs                        # 冲突表两两预算的量折进总预算
            if r.status in ("optimal", "feasible"):
                if r.status == "feasible":
                    notes.append(r.note)
                return r.cols, {}, len(slots)
            return None, {"组合": r.note}, (len(slots) if r.status == "infeasible" else -2)

    def dfs(k, chosen, used, count, doms, need=None, spread_mode=False):
        """doms[j]：第 k + j 个槽里与已选的都不冲突的候选（前向检查：有槽候选不够就剪掉）"""
        nodes[0] += 1
        if nodes[0] > NODE_LIMIT:
            return
        if k == len(slots):
            sp = score(chosen)
            if count < best["n"] or (count == best["n"] and sp > best["spread"]):
                best.update(n=count, cols=list(chosen), spread=sp)
            return
        many = slots[k][2]
        need = many if need is None else need
        cands = doms[0]
        rest = lb[k + 1] + (need - 1) * min((c.count for c in cands), default=0)
        for idx, c in enumerate(cands):
            total = count + c.count + rest
            if (total >= best["n"] and not spread_mode) or total > best["n"]:
                continue
            add = counts(c)
            if any(used[x] + n > prob.stock.get(x, 0) for x, n in add.items()):
                continue
            used2 = used + add
            work[0] += len(cands) - idx + sum(len(d) for d in doms[1:])
            if work[0] > WORK_LIMIT:                        # 检查次数到上限：当作截断，如实报
                nodes[0] = NODE_LIMIT + 1
                return

            def fits(d, used2=used2, c=c):                  # 与刚选的不冲突，单独装上去库存也够
                return not clash(c, d) and all(used2[x] + n <= prob.stock.get(x, 0) for x, n in counts(d).items())
            if need > 1:
                here = [d for d in cands[idx + 1:] if fits(d)]
                if len(here) < need - 1:
                    continue
                later = [[d for d in dom if fits(d)] for dom in doms[1:]]
                if any(len(dom) < slots[k + 1 + j][2] for j, dom in enumerate(later)):
                    continue
                dfs(k, [*chosen, c], used2, count + c.count, [here, *later], need - 1, spread_mode)
            else:
                later = [[d for d in dom if fits(d)] for dom in doms[1:]]
                if any(len(dom) < slots[k + 1 + j][2] for j, dom in enumerate(later)):
                    continue
                dfs(k + 1, [*chosen, c], used2, count + c.count, later, None, spread_mode)

    dfs(0, [], Counter(), 0, [sl[1] for sl in slots])
    truncated = nodes[0] > NODE_LIMIT
    if budget is not None:
        budget[0] -= nodes[0] + work[0]
    if best["cols"] is None:
        if truncated:
            return None, {"组合": f"搜索在上限处停止（结点 {NODE_LIMIT} 或前向检查 {WORK_LIMIT} 次），没找到能拼的组合（不等于拼不出）"}, -2
        why = "每个点单独都有元件柱，但互相干涉、孔位冲突或库存不够，组合不出来"
        if s.pruned:
            why += f"（同一位置的垫法只留了件数最少的 {KEEP_BASES} 种，是在这些里组合不出来）"
        return None, {"组合": why}, len(slots)
    if truncated:
        notes.append(f"搜索结点超过 {NODE_LIMIT}，在上限处停止：结果拼得出，但不一定是件数最少的")
    if sum(z.count for z in prob.zones) > 1:
        # 同样件数下，保留非压紧柱，重选压紧柱让压紧点间距最大（结点用完就停在当前最好的）
        fixed = [c for c in best["cols"] if c.target not in zones]     # 侧压柱也留着（ADR-0215），只重选往下压的
        slots[:] = [sl for sl in slots if sl[0] not in zones] + [sl for sl in slots if sl[0] in zones]
        bounds()
        k0 = next(i for i, sl in enumerate(slots) if sl[0] in zones)
        used = Counter(p.elem.comp_id for c in fixed for p in c.parts)
        nodes[0] = work[0] = 0
        doms = [[d for d in sl[1] if not any(clash(f, d) for f in fixed)] for sl in slots[k0:]]
        dfs(k0, fixed, used, sum(c.count for c in fixed), doms, spread_mode=True)
        if nodes[0] > NODE_LIMIT and not pts:
            notes.append(f"压紧点间距的搜索在结点上限 {NODE_LIMIT} 处停止：间距不一定是最大的")
    return best["cols"], {}, len(slots)


def _heights(s: _Search) -> str:
    pads = {round(sh.top.origin[2] + sh.top.elem.H, 6) for sh in s.shapes["pad"]}
    hs = sorted({h for h in s.base_heights() if h > 0} | pads)[:12]
    return "、".join(f"{h:g}" for h in hs) or "没有"


def search(plates: Sequence[Mapping], prob: Problem) -> Assembly:
    """底板从小到大试；同一块底板上，零件离底板的高度从低到高试；每个转角取离底板中心最近的可行平移；
    第一个拼得出的高度里，各转角之间取元件最少（再取压紧点间距最大）的。拼不出时，把走得最远的那次尝试
    逐点查完，写明每个点卡在哪里"""
    for z in prob.zones:
        if z.count < 1 or len(z.polygon) < 3 or not math.isfinite(z.margin_mm) or z.margin_mm < 0:
            raise ValueError(f"压紧要求 {z.name}：至少一个压紧点、区域至少三个点、余量要为不小于 0 的有限数")
    for z in prob.work:
        if z.count < 1 or len(z.polygon) < 3 or not math.isfinite(z.margin_mm) or z.margin_mm < 0:
            raise ValueError(f"液压支撑要求 {z.name}：至少一个、区域至少三个点、余量要为不小于 0 的有限数")
    names = [p.name for p in prob.points] + [z.name for z in prob.zones] + [z.name for z in prob.work]
    if len(set(names)) != len(names):
        raise ValueError("定位点、压紧要求、液压支撑要求的名称要各不相同")
    if prob.clamp_actuation not in (None, "manual", "pneumatic", "hydraulic"):
        raise ValueError("压紧件的驱动方式只能是 manual、pneumatic、hydraulic")
    notes: list[str] = []
    skipped: list[str] = []
    limited = False
    tried = 0
    budget = [TOTAL_NODES]
    stop = False
    cut = None                                            # 有位置搜到上限时的说明（最后拼不出时如实报，不说成拼不出）
    far: tuple = (-1, {}, None)                           # (走到第几个点, 原因, 重查用的 (搜索, 转角, 位姿))
    usable = []
    for pc in plates:
        lack = [t for k, t in (("length_mm", "长"), ("width_mm", "宽"), ("height_mm", "高")) if _num(pc, k) is None]
        if _port(pc, "grid_top") is None:
            lack.append("顶面孔网")
        if lack:
            skipped.append(f"底板 {pc['id']} 缺{'、'.join(lack)}，没用")
        else:
            usable.append(pc)
    spans = _required_spans(prob)
    pruned: list[str] = []
    for pc in sorted(usable, key=lambda c: _num(c, "length_mm") * _num(c, "width_mm")):
        plate = plate_info(pc)
        gx, gy = (plate.nx - 1) * plate.px, (plate.ny - 1) * plate.py        # 底板孔网跨度
        if spans and not any(sx <= plate.L + TOL and sy <= plate.W + TOL and hx <= gx + TOL and hy <= gy + TOL
                             for sx, sy, _, hx, hy in spans):
            # 必要条件放不下（ADR-0218 S4b）：两侧元件最少要占的长、宽超过底板，或两侧安装孔跨度超过孔网，不在这块底板上试位置
            sx, sy, why, hx, hy = min(spans, key=lambda t: max(t[0] - plate.L, t[1] - plate.W, t[3] - gx, t[4] - gy))
            pruned.append(f"底板 {pc['id'].rsplit('.', 1)[-1]}（{plate.L:g}×{plate.W:g}，孔网跨 {gx:g}×{gy:g}）放不下：两侧元件最少要占 "
                          f"{sx:.4g}×{sy:.4g} mm、两侧安装孔最少跨 {hx:.4g}×{hy:.4g} mm（{why}），没在这块底板上试")
            notes.append(pruned[-1])
            continue
        s = _Search(plate, prob)
        tried = 0
        for z0 in _heights_to_try(s, prob):
            quick = _height_check(s, prob, z0)                 # 与平移、转角无关的高度条件，先查
            if quick:
                if far[0] <= 0 and (far[0] < 0 or len(quick) < len(far[1])):
                    far = (0, quick, None)                     # 高度条件：报卡住的点最少的那个高度
                continue
            best = None
            for rot in ROTS:
                pairs, why = _translations(s, prob, rot, z0)
                seen = 0
                if why and far[0] < 0:
                    far = (0, why, None)
                if len(pairs) > POSES_PER_TURN:
                    limited = True
                for tx, ty in _lazy(pairs[:POSES_PER_TURN], lambda s=s, rot=rot, z0=z0, pairs=pairs: _zone_shift(s, prob, rot, z0, pairs)):
                    tried += 1
                    if tried > POSES_TOTAL:
                        break
                    if budget[0] <= 0 and best is not None and prob.top_points:
                        stop = True                             # 已有拼得出的，只是没看完所有位置
                        break
                    if budget[0] <= 0:
                        notes.append(f"所有零件位置合计的搜索检查次数到了上限 {TOTAL_NODES}，在这里停止：拼不出是在已试的位置里拼不出")
                        stop = True
                        break
                    cols, stuck, got = _search_pose(s, prob, rot, (tx, ty, z0), notes, budget=budget)
                    if got == -2:                               # 这个位置的搜索截断：记下，接着试别的位置（总量另有上限）
                        cut = stuck
                        continue
                    if cols is None:
                        if got > far[0]:
                            far = (got, stuck, (s, rot, (tx, ty, z0)))
                        continue
                    key = (sum(c.count for c in cols), *((_covered(cols, prob, rot, (tx, ty, z0)),) if prob.top_points else ()), -_spread(cols))
                    if best is None or key < best[0]:
                        best = (key, rot, (tx, ty, z0), cols)
                    seen += 1
                    if prob.top_points and seen < OPEN_POSES:
                        continue
                    break                                       # 这个转角取离中心最近的可行平移
                if tried > POSES_TOTAL or stop:
                    break
            if best is not None:
                return _finish(plate, prob, best[1], best[2], best[3], [*notes, *skipped, *s.missing])
            if tried > POSES_TOTAL or stop:
                break
        skipped += [m for m in s.missing if m not in skipped]
        if tried > POSES_TOTAL:
            notes.append(f"底板 {pc['id'].rsplit('.', 1)[-1]} 上试了 {POSES_TOTAL} 个零件位置后停止：拼不出是在这些位置里拼不出")
        if stop:
            break
    if cut is not None:                                         # 有位置没搜完：不能说拼不出
        return Assembly("stuck", stuck=cut, notes=list(dict.fromkeys([*notes, *skipped])))
    stuck = far[1]
    if far[2] is not None:                                      # 把走得最远的那次逐点查完
        s, rot, t = far[2]
        _, stuck, _ = _search_pose(s, prob, rot, t, [], early=False)
    if not stuck:
        stuck = {"底板": "没有可用的底板" + ("：" + "；".join([*skipped, *pruned]) if skipped or pruned else "")}
    if limited:
        notes.append(f"每个高度、每个转角只试了离底板中心最近的 {POSES_PER_TURN} 个零件位置：拼不出是在这些位置里拼不出")
    return Assembly("stuck", stuck=stuck, notes=list(dict.fromkeys([*notes, *skipped])))


def _side_footprint(prob: Problem, role: str) -> tuple[float, float, str] | None:
    """侧面元件从接触面往外最少要占多深（各种能做这件事的元件里最小的）：(到本体最外边, 到安装孔, 哪种元件)。
    挡块、定位板：接触面是本体侧面，本体往外至少 min(长, 宽)，安装孔在本体里，到安装孔至少 0；
    可调挡块：本体中心（安装孔）离接触点至少 F/2 + 螺母高，本体再往外 F/2，共 F + 螺母高（ADR-0207）。
    侧压器：推压面离接触点至少行程下限，本体沿推的方向再往外长 L；安装孔按 mount 端口里最靠推压端的那个算（ADR-0222 C2b）。
    库里没有能做的件返回 None（不剪，卡住的原因由搜索报）"""
    best = None
    for cid, comp in prob.comps.items():
        if prob.stock.get(cid, 0) <= 0 or chain.row(comp) is None or not chain.can(comp, role):
            continue
        g = chain.group(comp)
        L, W = _num(comp, "length_mm"), _num(comp, "width_mm")
        if g == "side" and L is not None and W is not None:
            fp = (min(L, W), 0.0)
        elif g == "adjstop":
            adj, _ = _adj_stop(comp)
            if adj is None:
                continue
            fp = (adj[3] + adj[4], adj[3] / 2 + adj[4])
        elif g == "sidepush" and L is not None:
            push, _ = _push(comp)
            m = _port(comp, "mount")
            if push is None or m is None:
                continue
            raw = m["spec"]["positions_mm"]
            raw = raw.get("value") if isinstance(raw, Mapping) else raw
            front = max(float(m["frame"]["origin_mm"][0]) + float(x) for x, _ in raw)   # 最靠推压端的安装孔（元件坐标 x）
            fp = (push[3] + L, max(push[3] + L / 2 - front, 0.0))   # 行程下限 + 本体长；到最靠前的安装孔
        else:
            continue
        if best is None or fp[0] < best[0]:
            best = (fp[0], best[1] if best is not None and best[1] < fp[1] else fp[1], cid.rsplit(".", 1)[-1])
        elif fp[1] < best[1]:
            best = (best[0], fp[1], best[2])
    return best


def _required_spans(prob: Problem) -> list[tuple[float, float, str, float, float]]:
    """每个转角下两侧元件最少要占的长、宽，以及两侧元件安装孔之间最少要跨的长、宽（必要条件，ADR-0218 S4b）：
    [(x 向, y 向, 说明, 孔跨 x, 孔跨 y)]。元件只能放在底板上、安装孔必须落在孔网上，这两个范围放不进，这块底板上什么位置都拼不出。
    - 占的范围：每个侧面点（定位或侧压）的接触点，和沿法向往外元件最少要到的外缘，都在元件本体上，都得在底板上。
      零件本身可以悬出底板，所以不算零件外形；接触点不一定在零件最外面，按接触点算。
    - 孔跨：法向 +（元件在接触点低侧）的元件，安装孔只有上界 P − d；法向 − 的只有下界 P + d。
      只有两种方向都有时才有下界 max(P + d) − min(P − d)；只有一侧、或元件在内腔里两两相对，下界取 0。
    - 安装孔按本体中心正对底板孔算（元件直接装在底板上，ADR-0207）；叠在垫底件上时孔位会偏，见 ADR-0218 S4b。
    斜法向（不是 ±x、±y）不剪，交给搜索按原来的办法报错"""
    side = [(p, "locate") for p in prob.points if p.normal[2] == 0] + [(p, "clamp") for p in prob.side_clamps]
    if not side:
        return []
    fps = {role: _side_footprint(prob, role) for role in ("locate", "clamp")}
    out = []
    for rot in ROTS:
        lo = [math.inf, math.inf]
        hi = [-math.inf, -math.inf]
        up = [math.inf, math.inf]                       # 法向 + 的元件：安装孔坐标的上界里最小的
        dn = [-math.inf, -math.inf]                     # 法向 − 的元件：安装孔坐标的下界里最大的
        why = []
        for p, role in side:
            fp = fps[role]
            if fp is None:
                return []
            n = _pose_dir(p.normal, rot)                    # 指向零件（定位点的法向、侧压的推力方向）：元件在 −n 一侧
            if abs(abs(n[0]) - 1) > 1e-9 and abs(abs(n[1]) - 1) > 1e-9:
                return []
            P = _rot(p.point[0], p.point[1], rot)
            ax = 0 if abs(n[0]) > 0.5 else 1
            sg = 1.0 if n[ax] > 0 else -1.0
            edge = P[ax] - sg * max(0.0, fp[0] - p.slide_mm)   # 点能挪 slide，元件最少少占这么多（只会更保守）
            hole = P[ax] - sg * max(0.0, fp[1] - p.slide_mm)
            for k, v in ((0, P[0]), (1, P[1])):
                lo[k], hi[k] = min(lo[k], v), max(hi[k], v)
            lo[ax], hi[ax] = min(lo[ax], edge), max(hi[ax], edge)
            if sg > 0:
                up[ax] = min(up[ax], hole)
            else:
                dn[ax] = max(dn[ax], hole)
            why.append(p.name)
        hs = [max(0.0, dn[k] - up[k]) if dn[k] > -math.inf and up[k] < math.inf else 0.0 for k in range(2)]
        out.append((hi[0] - lo[0], hi[1] - lo[1], f"转 {rot}°，侧面点 {'、'.join(dict.fromkeys(why))} 的元件按最小的算", *hs))
    return out


def _height_check(s: _Search, prob: Problem, z0: float) -> dict[str, str]:
    """零件离底板 z0 时，每个支承点的高度叠不叠得出、每个压紧区域的高度压不压得到（与平移、转角无关）"""
    stuck: dict[str, str] = {}
    for p in prob.points:
        if tuple(p.normal) != (0, 0, 1):
            continue
        need = p.point[2] + z0
        ok = any(abs(sh.top.origin[2] + sh.top.elem.H - need) <= TOL for sh in s.shapes["rigid"] + s.shapes["pad"]) or any(
            sh.top.elem.adjust[0] - TOL <= need - sh.height <= sh.top.elem.adjust[1] + TOL for sh in s.shapes["adjust"])
        if not ok:
            stuck[p.name] = f"叠不到 {need:.4g} mm（能叠的刚性高度，含支承钉：{_heights(s)}" + (
                "；库里没有可调支承）" if not s.shapes["adjust"] else "；可调支承也调不到）")
    for z in prob.zones:
        zw = z.z + z0
        if not any(sh.top.elem.clamp_h[0] - TOL <= zw - sh.height <= sh.top.elem.clamp_h[1] + TOL
                   for sh in s.shapes["clamp"]):
            stuck[z.name] = f"压紧面高 {zw:.4g} mm，没有压紧件的压紧高度够得着" + (
                "；" + "；".join(s.missing) if s.missing else "")
    for z in prob.work:
        zw = z.z + z0
        if not any(sh.top.elem.adjust[0] - TOL <= zw - sh.height <= sh.top.elem.adjust[1] + TOL for sh in s.shapes["work"]):
            stuck[z.name] = f"要托的面高 {zw:.4g} mm，没有液压支撑托得到" + ("" if s.shapes["work"] else "（库里没有液压支撑）")
    return stuck


def _spread(cols) -> float:
    ps = [c.press for c in cols if c.press and tuple(c.press_dir) == (0.0, 0.0, -1.0)]   # 往下压的压紧点之间
    return min((math.dist(a, b) for a, b in itertools.combinations(ps, 2)), default=0.0)


def _open_score(cols, mask) -> float:
    """盖住的取样点越少越好；一样多时压紧点间距大的好"""
    m = 0
    for c in cols:
        if c.press is not None:
            m |= mask(c)
    return -float(m.bit_count()) + 1e-6 * min(_spread(cols), 1e5)


def _covered(cols, prob: Problem, rot, t) -> int:
    rs = [(x.lo[0], x.lo[1], x.hi[0], x.hi[1]) for c in cols if c.press is not None for p in c.parts for x in p.solid()]
    pts = (_pose_point((x, y, 0.0), rot, t)[:2] for x, y in prob.top_points)
    return sum(1 for x, y in pts if any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rs))


def _heights_to_try(s: _Search, prob: Problem) -> list[float]:
    """零件底面离底板顶面的高度 z0 的候选：对每个支承点，z0 = 能叠出的刚性高度（含柱顶的支承钉）− 该点高度，
    或 = 垫底高度 + 可调支承调节范围的两端 − 该点高度；只留正的"""
    if prob.heights is not None:
        return sorted(prob.heights)
    tops = {round(sh.top.origin[2] + sh.top.elem.H, 6) for sh in s.shapes["rigid"] + s.shapes["pad"]}
    ends = {round(sh.height + a, 6) for sh in s.shapes["adjust"] for a in sh.top.elem.adjust}
    zs = [p.point[2] for p in prob.points if tuple(p.normal) == (0, 0, 1)] or [0.0]
    return sorted({round(h - z, 6) for h in tops | ends for z in zs if h - z > TOL})


def _translations(s: _Search, prob: Problem, rot: int, z0: float):
    """x、y 平移由挡块决定：该方向的每个挡块点都要有侧面落在它的平面上；没有这个方向的挡块时零件居中。
    返回 (按离“零件居中”从近到远排好的平移, 没有平移时卡在哪些点)"""
    pts = [(p, _pose_dir(p.normal, rot)) for p in prob.points]
    corners = [_rot(x, y, rot) for b in prob.part.boxes for x in (b.lo[0], b.hi[0]) for y in (b.lo[1], b.hi[1])]
    center = [(min(c[k] for c in corners) + max(c[k] for c in corners)) / 2 for k in (0, 1)]
    per_axis, why, lats, firsts = [], {}, [], []
    sup = next((p for p in prob.points if tuple(p.normal) == (0, 0, 1)), None) if prob.align_holes else None
    for axis in (0, 1):
        side = [(p, n) for p, n in pts if abs(n[axis]) == 1 and n[2] == 0]
        lat: set[float] = set()
        if sup is not None:                                # ADR-0210：底面第一点正对某个孔的平移（点都在同一张孔距网格上）
            x0, p_, cnt = (s.plate.x0, s.plate.px, s.plate.nx) if axis == 0 else (s.plate.y0, s.plate.py, s.plate.ny)
            P = _rot(sup.point[0], sup.point[1], rot)[axis]
            lat = {round(x0 + k * p_ - P, 6) for k in range(cnt)}
        lats.append(lat)
        if not side:
            firsts.append(set())
            per_axis.append(sorted(lat, key=lambda v: abs(v + center[axis])) + [-center[axis]])
            continue
        cand = None
        for p, n in side:
            P = _rot(p.point[0], p.point[1], rot)[axis]
            ts = {round(c - P, 6) for c in s.side_coords(n, p.point[2] + z0, p.slide_mm)}
            if not ts:
                why[p.name] = (f"没有挡块、定位板的侧面够得着这个点（零件离底板 {z0:g} mm 时点高 {p.point[2] + z0:g} mm）"
                               + _adj_high(s, p.point[2] + z0, p.slide_mm))
            cand = ts if cand is None else cand & ts
        if not cand and not why:
            for p, _ in side:
                why[p.name] = "同方向的挡块点对不齐：没有一个零件位置能让它们都靠上挡块、定位板的侧面"
        first: set[float] = set()
        if s.shapes["adjstop"]:                              # 可调挡块（ADR-0207）：位置由支承点对孔定，挡块再调过去够
            first, adj = _pad_aligned(s, prob, rot, axis)
            if adj:
                zs = {sh.top.origin[2] + h for sh in s.shapes["adjstop"] for h in sh.top.elem.adj[2]}
                for p, _ in side:                            # 只清可调挡块在高度上够得着的点的原因，别的点照旧说
                    if any(abs(z - p.point[2] - z0) <= p.slide_mm + 1e-9 for z in zs):
                        why.pop(p.name, None)
            cand = (cand or set()) | adj
        firsts.append(first)
        # 支承点对孔、侧面点也对上孔排线的候选排最前（不被每个转角的平移上限截掉），其余按离“零件居中”从近到远
        per_axis.append(sorted(cand or (), key=lambda v: (v not in lat, v not in first, abs(v + center[axis]))))
    pairs = [(tx, ty) for tx in per_axis[0] for ty in per_axis[1]]
    pairs.sort(key=lambda t: ((t[0] not in lats[0]) + (t[1] not in lats[1]),
                              (t[0] not in firsts[0]) + (t[1] not in firsts[1]), math.hypot(t[0] + center[0], t[1] + center[1])))
    return pairs, why


def _lazy(first, more):
    """先给 first 里的；都给完了（调用方没 break）再算 more() 接着给"""
    yield from first
    yield from more()


def _zone_shift(s: _Search, prob: Problem, rot: int, z0: float, tried) -> list[tuple[float, float]]:
    """没有侧面定位点（一面两销）时零件只放居中：压紧件的压紧点落在孔网上（孔位 + 伸出量），压紧区小于孔距时居中的位置
    常常一个点都落不进。零件位置不受支承柱限制时（zone_fit），居中的位置拼不上再试按压紧点对孔网挪过的位置（ADR-0260 S5）"""
    pl = s.plate
    # 压紧区两个方向都比“一个孔距 + 两倍余量”宽：居中的位置孔网上一定有点落得进，拼不上不是因为落不进，挪零件没用（只是剪枝）
    small = [z for z in prob.zones if min(max(q[k] for q in z.polygon) - min(q[k] for q in z.polygon) - (pl.px, pl.py)[k] - 2 * z.margin_mm
                                          for k in (0, 1)) < 0]
    if not (prob.zone_fit and small) or any(abs(_pose_dir(p.normal, rot)[k]) == 1 and _pose_dir(p.normal, rot)[2] == 0
                                                for p in prob.points for k in (0, 1)):
        return []
    corners = [_rot(x, y, rot) for b in prob.part.boxes for x in (b.lo[0], b.hi[0]) for y in (b.lo[1], b.hi[1])]
    center = [(min(c[k] for c in corners) + max(c[k] for c in corners)) / 2 for k in (0, 1)]
    return [t for t in _zone_poses(s, prob, rot, z0, (-center[0], -center[1])) if t not in tried]


def _greedy_fit(cols: Sequence[Column], k: int) -> bool:
    """从每一根起贪心地挑互相不碰、各占不同孔的柱子，有一次挑够 k 根就算够（只作筛位置用，逐位姿搜索另判）"""
    for i in range(len(cols)):
        pick = [cols[i]]
        for c in cols[i + 1:] + cols[:i]:
            if len(pick) >= k:
                break
            if all(not (c.holes & d.holes) and not _same_press(c, d) and not (_overlap(c.bbox(), d.bbox()) and _columns_clash(c, d))
                   for d in pick):
                pick.append(c)
        if len(pick) >= k:
            return True
    return False


DESIGN_PREFIX = "fixture_element.fap-design.csh-"   # 自研阶梯脚压板（family.clamp_strap）的 id 前缀
DESIGN_PREFIXES = (DESIGN_PREFIX, "fixture_element.fap-design.css-")   # 加上系列压板（clamp_strap_series，ADR-0260 S16）
DRILL_PREFIX = "fixture_element.fap-design.dbp-"          # 按零件开孔的底板（族 drilled_base_plate，ADR-0260 S11）
DRILL_CLAMP_GAP_MM = 2.0                                    # drilled_base_plate R1：并排压板之间留的间隙
ZONE_FIT_STEP_MM = 1.0      # 自研压板压紧点离板宽中线的挪动按多少一档试（只是搜索的细度，不是工程数值）
ZONE_POSE_STEP_MM = 2.5     # 按压紧点对孔网挪零件时，一个孔距里每隔多少试一个位置（只是搜索的细度；压紧点能横挪 ±(半宽 − 余量)，不用更细）


def _zone_poses(s: _Search, prob: Problem, rot: int, z0: float, t0) -> list[tuple[float, float]]:
    """居中位置 t0 附近（各方向不超过半个孔距）的零件平移里，每个压紧区都有不少于要的个数、不碰零件、互相不碰、各占不同孔的
    压紧柱的那些（碰不碰定位件交给逐位姿搜索）；按离居中位置从近到远，最多 POSES_PER_TURN 个"""
    key = (rot, round(z0, 6), round(t0[0], 6), round(t0[1], 6))
    memo = s.__dict__.setdefault("_zone_poses", {})
    if key in memo:
        return memo[key]
    pl = s.plate
    st_ = ZONE_POSE_STEP_MM
    nx_, ny_ = round(pl.px / st_), round(pl.py / st_)
    offs = sorted(((i * st_, j * st_) for i in range(-(nx_ // 2) + 1, nx_ // 2 + 1)
                   for j in range(-(ny_ // 2) + 1, ny_ // 2 + 1) if (i, j) != (0, 0)), key=lambda d: (math.hypot(*d), d))
    # 零件外包只转不平移建一次索引；查某个平移下的压紧柱碰不碰零件时，把柱子反平移回来查（不必每个平移都把外包重摆一遍）
    rb = []
    for b in prob.part.boxes:
        c1, c2 = _pose_point(b.lo, rot, (0.0, 0.0, 0.0)), _pose_point(b.hi, rot, (0.0, 0.0, 0.0))
        rb.append(Box(tuple(min(a, b_) for a, b_ in zip(c1, c2, strict=True)), tuple(max(a, b_) for a, b_ in zip(c1, c2, strict=True))))
    idx = _Index(rb)

    def hits_part(c: Column, t) -> bool:
        for p_ in c.parts:
            for x in p_.boxes():
                y = Box((x.lo[0] - t[0], x.lo[1] - t[1], x.lo[2] - t[2]), (x.hi[0] - t[0], x.hi[1] - t[1], x.hi[2] - t[2]))
                if any(_overlap(y, pb) for pb in idx.near(y)):
                    return True
        return False
    out = []
    for dx, dy in offs:
        t = (round(t0[0] + dx, 6), round(t0[1] + dy, 6), z0)
        ok = True
        for z in prob.zones:
            poly, win = ([_pose_point((x, y, 0.0), rot, t)[:2] for x, y in q] for q in (z.polygon, z.within))
            hw = [[_pose_point((x, y, 0.0), rot, t)[:2] for x, y in h] for h in z.holes]
            cols = [c for c in s.columns_for_clamp(z, poly, z.z + z0, win, hw, _near_w(z, rot, t)) if not hits_part(c, t)]
            if not _greedy_fit(cols, z.count):
                ok = False
                break
        if ok:
            out.append(t[:2])
            if len(out) >= POSES_PER_TURN:
                break
    memo[key] = out
    return out


def _pad_aligned(s: _Search, prob: Problem, rot: int, axis: int) -> tuple[set[float], set[float]]:
    """有可调挡块时，沿 axis 的平移候选（ADR-0207）：让每个底面支承点都落进某根支承柱的顶面（每个点能挪 slide）。
    支承柱：支承钉（工作面圆，可叠在别的元件上）、支承块垫块、可调支承（顶面取长宽中小的一半）。每个点给出一组允许的
    平移区间（各孔 + 柱顶中心偏移 ± (slide + 半径)），各点求交，取每段的中点。这里按方块近似，落不落得进由逐柱检查判。
    返回 (侧面点也对上孔排线的候选, 全部候选)"""
    pl = s.plate
    rs = {}
    for sh in s.shapes["pad"] + s.shapes["rigid"] + s.shapes["adjust"]:
        if sh.top.elem.kind in PAD:
            st = sh.top.elem.stiff
            r = 0.0 if st.shape == "spherical" or not st.diameter else st.diameter / 2
        else:
            r = min(sh.top.elem.L, sh.top.elem.W) / 2
        b = sh.top.box()
        off = ((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2)[axis]
        rs[round(off, 6)] = max(rs.get(round(off, 6), 0.0), r)
    sup = [p for p in prob.points if tuple(p.normal) == (0, 0, 1)]
    if not rs or not sup:
        return set(), set()
    x0, p_, cnt = (pl.x0, pl.px, pl.nx) if axis == 0 else (pl.y0, pl.py, pl.ny)

    def meet(ivs, mine):
        return [(max(a0, b0), min(a1, b1)) for a0, a1 in ivs for b0, b1 in mine if max(a0, b0) <= min(a1, b1)]
    ivs = None
    for p in sup:
        P = _rot(p.point[0], p.point[1], rot)[axis]
        mine = sorted((x0 + k * p_ + off - P - r - p.slide_mm, x0 + k * p_ + off - P + r + p.slide_mm)
                      for k in range(cnt) for off, r in rs.items())
        ivs = mine if ivs is None else meet(ivs, mine)
        if not ivs:
            return set(), set()
    out = {round((a + b) / 2, 6) for a, b in ivs}
    first: set[float] = set()
    # 顶丝只能沿孔排的中心线顶：法向垂直于 axis 的侧面点，它在 axis 上的坐标要对上某一排孔（± 点的挪动量）。
    # 先全部对上，不行再一个一个对（另一些点可能用别的挡块），都加进候选
    side = [p for p in prob.points if abs(_pose_dir(p.normal, rot)[1 - axis]) == 1 and _pose_dir(p.normal, rot)[2] == 0]
    lines = []
    for p in side:
        P = _rot(p.point[0], p.point[1], rot)[axis]
        lines.append(sorted((x0 + k * p_ - P - p.slide_mm, x0 + k * p_ - P + p.slide_mm) for k in range(cnt)))
    for k, group in enumerate(([lines] if len(lines) > 1 else []) + [[ln] for ln in lines]):
        got = ivs
        for ln in group:
            got = meet(got, ln)
            if not got:
                break
        mids = {round((a + b) / 2, 6) for a, b in got}
        out |= mids
        if k == 0:
            first = mids                                  # 全部侧面点都对上（只有一个点时就是它）
    return first, out


def _finish(plate: Plate, prob: Problem, rot, t, cols: list[Column], notes) -> Assembly:
    a = Assembly("ok", plate.comp_id, (rot, t[0], t[1], t[2]), cols, notes=list(dict.fromkeys(notes)))
    a.bom = dict(Counter([plate.comp_id] + [p.elem.comp_id for c in cols for p in c.parts]))
    at = {c.target: c.contact for c in cols if c.contact is not None}
    a.contacts = [(p.name, at.get(p.name) or _pose_point(p.point, rot, t), _pose_dir(p.normal, rot)) for p in prob.points]
    order = {"support": 0, "side": 1, "work": 2, "clamp": 3}

    def kind(c: Column):
        k = c.parts[-1].elem.kind
        return "clamp" if c.press else ("side" if k in SIDE else ("work" if k in WORK else "support"))
    a.steps.append(f"底板 {plate.comp_id} 放平。")
    for c in sorted(cols, key=lambda c: (order[kind(c)], c.target, c.cell)):
        stack = "，其上 ".join(f"{KIND_TEXT[p.elem.kind]} {p.elem.comp_id}" for p in c.parts)
        extra = ""
        if c.parts[-1].elem.kind == "adjustable_support":
            top = c.parts[-1]
            extra = f"，可调支承调到顶面离底板 {top.origin[2] + top.elem.H:.4g} mm"
        elif c.parts[-1].elem.kind in PAD and c.parts[-1].elem.tighten is not None:
            extra = f"，拧紧力矩不超过 {c.parts[-1].elem.tighten:g} N·m（厂商给的最大值）"
        elif c.parts[-1].elem.kind in SIDE_CLAMPS:
            e = c.parts[-1].elem
            how = ((f"，按夹紧力标定工况拧紧（{cond}）" if (cond := _force_when(e)) else "，按厂商说明拧紧")
                   + (f"，拧紧力矩不超过 {e.tighten:g} N·m（厂商给的最大值）" if e.tighten is not None else ""))
            extra = (f"；零件靠好挡块后，侧压器推压面推向零件（推压面伸出本体约 {c.reach:.4g} mm 顶住零件，推压点离底板 {c.press[2]:.4g} mm）"
                     + how + "；侧压器只夹紧、不作定位用"
                     + (f"；松开后装卸间隙约 {c.reach - e.push[5]:.4g} mm（间隙要多大没有出处，人核对）" if e.push else ""))
        elif c.reach is not None and c.press is not None:
            e = c.parts[-1].elem
            extra = (f"，用一颗 DIN 912 内六角螺钉（{e.mount_thread}，不随挡块供货、另配）压紧；"
                     f"顶丝装在离底板 {c.press[2]:.4g} mm 的孔里，零件靠好挡块后拧顶丝把零件推向对面挡块"
                     f"（侧压，顶丝伸出约 {c.reach:.4g} mm），再用螺母锁紧")
        elif c.reach is not None:
            e = c.parts[-1].elem
            extra = (f"，用一颗 DIN 912 内六角螺钉（{e.mount_thread}，不随挡块供货、另配）压紧；"
                     f"顶丝装在离底板 {c.contact[2]:.4g} mm 的孔里，朝零件伸出 {c.reach:.4g} mm（从本体平面量起）后用螺母锁紧")
        elif kind(c) == "work":
            top = c.parts[-1]
            extra = f"，液压支撑柱塞要托到离底板 {top.origin[2] + top.elem.H:.4g} mm"
        elif c.parts[-1].elem.kind in SWING:
            e = c.parts[-1].elem
            turn = "顺时针" if e.swing[1] == "cw" else "逆时针"
            extra = f"，压臂长 {e.reach:.4g} mm（压下时{turn}转 {e.swing[0]:g}°）"
            if e.bolt_range is not None:
                extra += f"，压紧螺钉伸出 {e.g('contact_bolt_length_mm'):.4g} mm"
        if c.press is not None and c.parts[-1].elem.nose is not None:
            s_ = c.nose_shift_mm
            extra += ("，鼻端窄条在板宽正中" if abs(s_) < 1e-9 else
                      f"，这一块的鼻端窄条往左偏 {s_:.4g} mm（从压板后端往鼻端看），照此加工" if s_ > 0 else
                      f"，这一块的鼻端窄条往右偏 {-s_:.4g} mm（从压板后端往鼻端看），照此加工")
        a.steps.append(f"{c.target}：在底板第 ({c.cell[0]}, {c.cell[1]}) 孔装 {stack}，逆时针转 {c.rot}°{extra}。")
    works = any(kind(c) == "work" for c in cols)
    acts = sorted({c.parts[-1].elem.actuation for c in cols if c.parts[-1].elem.actuation != "manual"})
    for act in acts:
        p = prob.pressures.get(act)
        a.steps.append(f"{ACTUATION_TEXT[act]}系统压力调到 {p:g} MPa。" if p is not None
                       else f"{ACTUATION_TEXT[act]}系统压力没给：给出后按它校核夹紧力，再调。")
    if works:
        a.steps.append(f"零件转 {rot}° 放上，底面离底板顶面 {t[2]:.4g} mm，靠紧挡块；先给液压支撑通压锁住，再压紧。")
    else:
        a.steps.append(f"零件转 {rot}° 放上，底面离底板顶面 {t[2]:.4g} mm，靠紧挡块后压紧。")
    return a


# ---------------------------------------------------------------- 校核
def off_center_findings(a: Assembly) -> list:
    """自研压板压紧点离了板宽中线的压紧柱各记一条 WARN：压板弯曲和夹紧力仍按中线算，偏心扭转没校核（ADR-0260 S5 审查意见）"""
    from engine.result import WARN, Finding
    return [Finding(WARN, f"{c.target}：自研压板压紧点离板宽中线 {c.off_center_mm:.4g} mm，压板弯曲和夹紧力仍按中线算，"
                          "偏心带来的扭转没校核（ADR-0260 S5）") for c in a.columns if c.off_center_mm > 1e-9]


def checks(a: Assembly, friction=None, cases=(), required_safety: float | None = None,
           pressures: Mapping[str, float] | None = None, torque: Mapping[str, float] | None = None,
           self_lock: Mapping[str, Mapping] | None = None, materials: Mapping[str, Mapping] | None = None,
           part_material: str | None = None, stiffness_spread: Mapping | None = None,
           rigid_workpiece: Mapping | None = None, *, safety: Mapping | None = None,
           friction_by_rule: bool = False, extra_supports: Sequence = (), extra_clamps: Sequence = (),
           pins: Sequence = ()) -> dict:
    """拼好的夹具交给 F1、F4、F5（以及给了摩擦系数和载荷时的 F3）；用了气动、液压元件时再加“气液压”一项：
    系统压力在不在元件的工作压力范围里、夹紧力和液压支撑承载按数表插值（表外 unknown，不外推）。
    元件带了能力参数（允许载荷、侧向力、保持力、拧紧力矩……）时再加“F8 条件”（ADR-0181）：手动拧紧件的夹紧力按
    “拧紧力矩 → 夹紧力”表查出交 F3；接触力上下界对限值。torque：人给的拧紧力矩 {元件种类或 *: N·m}。
    压紧件带楔角、偏心距、螺纹等参数时再加“F8 自锁”；self_lock：自锁校核用的摩擦系数与出处。
    有允许载荷、承载力要核时再加“F9 受力”（弹性接触分力，ADR-0184）：materials 材料表 {编号: {elastic_modulus_mpa, poisson_ratio}}，
    part_material 零件材料编号，stiffness_spread、rigid_workpiece 见夹具记录设置。
    safety：安全系数按吴拓手册表 3-1、3-2 的选档；friction_by_rule：摩擦系数按第 78 页的表选、与 friction 二选一（ADR-0222）。
    extra_supports、extra_clamps（ADR-0218 S9）：不是元件柱、只进 F3 的接触——定位销的反向接触、辅助支承 (名, 点, 法向[, 承载上限 N])；
    拉紧点 (名, 点, 力方向, 夹紧力, 出处)。pins：定位销在孔里的接触 (名, 点, 法向)——进 F1；F3 里正反两个方向各一个、
    按无摩擦算（销与孔间隙配合，同一时刻只有一边贴着；带摩擦的一对反向接触能凭空夹出任意大的摩擦力）。都在底板坐标。
    返回 {名: CheckResult}"""
    from engine.result import FAIL, PASS, UNKNOWN, CheckResult, Finding
    from engine.workholding.clamp_factors import friction_for, safety_factor
    from engine.workholding.clamping import CHECK as CHECK_F3
    from engine.workholding.clamping import Clamp, Friction, Support, check_clamping_spans
    from engine.workholding.contacts import Contact
    from engine.workholding.locating import check_locating

    if friction_by_rule:
        if friction is not None:
            raise ValueError("摩擦系数要么人给、要么按手册选，不能两样都给")
        friction = friction_for()                    # 元件接触面、零件面加工过没有都没记：取适用各行里最小的
    sk = safety_factor(safety) if safety is not None else None

    pressures = dict(pressures or {})
    out: dict = {}
    f5 = CheckResult("F5 拼得出来")
    if a.status != "ok":
        for k, why in a.stuck.items():
            f5.findings.append(Finding(FAIL, f"{k}：{why}"))
        out["F5"] = f5
        return out
    f5.findings.append(Finding(PASS, f"拼得出来：{sum(a.bom.values())} 件（含底板）"))
    f5.findings += off_center_findings(a)
    out["F5"] = f5
    f4 = CheckResult("F4 可达与不碰")
    f4.findings.append(Finding(PASS, "元件之间、元件与零件按长方体包络查过，不干涉"))
    if any(c.parts[-1].elem.kind in SWING for c in a.columns):
        f4.findings.append(Finding(PASS, "转角缸压臂转开、抬起扫过的区域（按外接长方体）不碰零件、不碰其他元件"))
    f4.findings.append(Finding(UNKNOWN, "刀具扫掠区没查：要接问渠CAM 的刀路（第 6 步）"))
    out["F4"] = f4
    contacts = [Contact.make(n, p, d) for n, p, d in a.contacts]
    out["F1"] = check_locating(contacts + [Contact.make(n, p, d) for n, p, d in pins]).result

    pw = CheckResult("气液压")
    f8 = CheckResult(f8m.CHECK)
    force: dict[int, tuple[float | None, str | None]] = {}       # 压紧柱 → (夹紧力, 出处)
    cap: dict[int, float | None] = {}                            # 液压支撑柱 → 承载力
    for c in a.columns:
        e = c.parts[-1].elem
        if e.actuation == "manual":
            if c.press is not None:
                force[id(c)] = (e.force, "元件参数 clamping_force_n" if e.force is not None else None)
                who = f"{c.target}@{c.cell} 的{KIND_TEXT[e.kind]} {e.comp_id}"
                t = f8m.torque_for(e.kind, torque, e.tighten)
                ft, src, found = f8m.torque_clamp(who, e.caps, t)
                f8.findings += found
                if ft is not None:                                # 表与单值并存以表为准（ADR-0181 第 2 条）
                    force[id(c)] = (ft, src)
                elif conditions.find(e.caps, "clamping_force_torque_table"):
                    force[id(c)] = (None, None)                   # 有力矩表却查不出：不拿单值顶替
                elif e.force is not None:                         # 只有单值：核它的工况（ADR-0177 第 4 条）
                    fc = conditions.find(e.caps, "clamping_force_n")
                    st_, why = conditions.applies(fc, conditions.Actual(torque_nm=t)) if fc is not None else (PASS, "")
                    if st_ != PASS and fc is not None and fc.when is not None:
                        f8.findings.append(Finding(UNKNOWN, f"{who}：{why}"))
                        force[id(c)] = (None, None)               # 工况对不上：不拿这个数进 F3
                    elif st_ != PASS:                             # 旧数据没写 when：照用（兼容），F8 照实说
                        f8.findings.append(Finding(UNKNOWN, f"{who}：{why}；F3 仍按这个数算"))
            continue
        who = f"{c.target} 的{KIND_TEXT[e.kind]} {e.comp_id}"
        p = pressures.get(e.actuation)
        val = None
        if p is None:
            pw.findings.append(Finding(UNKNOWN, f"{who}：没给{ACTUATION_TEXT[e.actuation]}系统压力"))
        elif not (isinstance(p, (int, float)) and math.isfinite(p) and p > 0):
            raise ValueError(f"{ACTUATION_TEXT[e.actuation]}系统压力要为正的有限数")
        elif e.pressure is not None and not e.pressure[0] - 1e-9 <= p <= e.pressure[1] + 1e-9:
            pw.findings.append(Finding(FAIL, f"{who}：系统压力 {p:g} MPa 不在元件的工作压力范围 "
                                             f"{e.pressure[0]:g}–{e.pressure[1]:g} MPa 里"))
        else:
            if e.pressure is None:
                pw.findings.append(Finding(UNKNOWN, f"{who}：缺工作压力范围，压力 {p:g} MPa 合不合适判不了"))
            if e.kind in SWING and e.adm_table:
                lim = tables.admissible(e.adm_table, e.reach)
                if lim is None:
                    pw.findings.append(Finding(UNKNOWN, f"{who}：臂长 {e.reach:.4g} mm 落在允许压力表外，不外推"))
                elif p > lim + 1e-9:
                    pw.findings.append(Finding(FAIL, f"{who}：臂长 {e.reach:.4g} mm 时最高只许 {lim:.3g} MPa，"
                                                     f"系统压力 {p:g} MPa 超了", measured=p, limit=round(lim, 6)))
                else:
                    pw.findings.append(Finding(PASS, f"{who}：臂长 {e.reach:.4g} mm 时最高许 {lim:.3g} MPa，"
                                                     f"系统压力 {p:g} MPa 没超", measured=p, limit=round(lim, 6)))
            if e.kind in WORK:
                val = tables.support_load(e.load_table, p) if e.load_table else None
                what, table = "承载力", e.load_table
            else:
                arm = e.reach if e.kind in SWING else 0.0
                val = tables.clamping_force(e.force_table, p, arm) if e.force_table else None
                what, table = "夹紧力", e.force_table
            at = f"{p:g} MPa" + (f"、臂长 {e.reach:.4g} mm" if e.kind in SWING else "")
            if table is None:
                pw.findings.append(Finding(UNKNOWN, f"{who}：缺{what}表"))
            elif val is None:
                pw.findings.append(Finding(UNKNOWN, f"{who}：{at} 落在{what}表外，不外推"))
            else:
                pw.findings.append(Finding(PASS, f"{who}：{at} 时{what} {val:.4g} N（表内插值）", measured=round(val, 3)))
        if e.kind in WORK:
            cap[id(c)] = val
        elif c.press is not None:
            arm = f"、臂长 {e.reach:.4g} mm" if e.kind in SWING else ""
            force[id(c)] = (val, f"夹紧力表插值（{p:g} MPa{arm}）" if val is not None else None)
    if pw.findings:
        out["气液压"] = pw
    if sk is not None and (friction is None or not cases):     # 选了档却没跑 F3：照实说，别让人以为 K 生效了
        out["F3"] = CheckResult(CHECK_F3, [Finding(UNKNOWN, "选了安全系数档，但没给摩擦系数（或没开按手册选）或载荷工况，夹得住没算")])
    if friction is not None and cases:
        sup = [Support(k, friction) for k in contacts]
        skipped = []
        for c in a.columns:
            if c.parts[-1].elem.kind not in WORK:
                continue
            k = Contact.make(f"{c.target}@{c.cell}", c.contact, (0.0, 0.0, 1.0))
            if cap.get(id(c)) is None:
                skipped.append(k.name)                           # 承载力不知道：不计这个支撑（只会更保守）
            else:
                sup.append(Support(k, friction, cap[id(c)]))
        cl, spans = [], []
        for c in a.columns:
            if c.press is None:
                continue
            f, src = force.get(id(c), (None, None))
            cl.append(Clamp(Contact.make(f"{c.target}@{c.cell}", c.press, c.press_dir), f, friction, src))
            land = c.parts[-1].elem.land
            ux, uy = _rot(1.0, 0.0, c.parts[-1].rot)
            spans.append((land[0] / 2 * ux, land[0] / 2 * uy, 0.0) if land and c.press_dir[2] < -0.9 else None)
        sup += [Support(Contact.make(n, p, d), friction, *cap_) for n, p, d, *cap_ in extra_supports]   # 第 4 项（有的话）是承载上限
        free = Friction(0.0, "定位销与孔间隙配合，按无摩擦算")
        sup += [Support(Contact.make(f"{n}{t}", p, tuple(s_ * x for x in d)), free) for n, p, d in pins
                for t, s_ in (("", 1.0), ("-反", -1.0))]
        rod = Friction(0.0, "螺纹拉杆拧在零件螺孔里，不在零件面上，不另加摩擦（摩擦在下面的支承上已算）")
        cl += [Clamp(Contact.make(n, p, d), f, rod, src) for n, p, d, f, src in extra_clamps]
        cr = check_clamping_spans(sup, cl, spans + [None] * (len(cl) - len(spans)), cases, required_safety, safety=sk)   # 凸台范围从严（ADR-0260 S14）
        out["F3"] = cr.result
        # 给后面的变形计算用（ADR-0218 S8）：F3 实际用的夹紧力（压紧柱 → (力, 出处)）和最不利工况名，与 F3 同一套
        out["F3"].clamp_forces = {(c.target, tuple(c.cell)): force.get(id(c), (None, None)) for c in a.columns if c.press is not None}
        out["F3"].clamp_forces.update({(n, ()): (f, src) for n, _, _, f, src in extra_clamps})
        out["F3"].worst_case = cr.worst_case
        out["F3"].per_case = dict(cr.per_case)                   # 各工况的 s*（ADR-0218 S11：变形取某一工步里最不利的那个工况）
        if skipped:                                              # 没算进去偏保守：通过仍算通过，不通过就判不了
            st = PASS if out["F3"].status == PASS else UNKNOWN
            out["F3"].findings.append(Finding(st, f"这些液压支撑的承载力不知道，没算进去（结果偏保守）：{'、'.join(skipped)}"))
        allsup = [Support(x.contact, x.friction) for x in sup]  # F8 求界：液压支撑不论承载知不知道都放进去、不加上限
        allsup += [Support(Contact.make(n, next(c.contact for c in a.columns if f"{c.target}@{c.cell}" == n), (0.0, 0.0, 1.0)),
                           friction) for n in skipped]
        _f8_limits(a, f8, allsup, cl, cases, cap, pressures, torque)
        f9r = _f9(a, allsup, cl, cases, cap, pressures, materials or {}, part_material, stiffness_spread, rigid_workpiece)
        if f9r.findings:
            out[f9r.check] = f9r
    elif any(conditions.find(p.elem.caps, n) for c in a.columns for p in c.parts
             for n in ("max_load_n", "max_lateral_force_n", "holding_force_n")):
        f8.findings.append(Finding(UNKNOWN, "没给摩擦系数或载荷工况，接触力对允许载荷、侧向力、保持力没核"))
    if f8.findings:
        out[f8m.CHECK] = f8
    lk = _self_lock(a, self_lock or {})
    if lk.findings:
        out[lk.check] = lk
    return out


def _f9(a: Assembly, sup, cl, cases, cap, pressures, materials, part_material, spread, rigid):
    """F9 受力：F3 的接触点换成弹簧（engine/fixture/f9.py），对柱里各件的允许载荷、液压支撑承载力"""
    from engine.result import CheckResult

    if any(x.force_n is None for x in cl) or any(x.friction.mu is None for x in [*sup, *cl]):
        return CheckResult(f9m.CHECK)                       # 夹紧力或摩擦系数不知道：F3、F8 已照实说，F9 不另算
    cols = {}
    for c in a.columns:
        top = c.parts[-1].elem
        cols[f"{c.target}@{c.cell}" if (c.press is not None or top.kind in WORK) else c.target] = c
    pm = f9m._mat(materials, part_material)
    springs, missing = [], []
    limits: dict[str, list] = {}
    unknown_limits: list[str] = []
    for x in sup:
        c = cols.get(x.contact.name)
        if c is None:
            missing.append(f"接触点 {x.contact.name} 找不到元件柱")
            springs.append(None)
            continue
        mem = [f9m.Member(f"{x.contact.name} 的{KIND_TEXT[p.elem.kind]} {p.elem.comp_id}", p.elem.kind,
                          (p.elem.L, p.elem.W, p.elem.H), p.elem.stiff) for p in c.parts]
        sp, miss = f9m.support_spring(x.contact.name, x.contact.point, x.contact.normal, x.friction.mu, mem, materials, pm)
        springs.append(sp)
        missing += miss
        for p in c.parts:
            cap_ = conditions.find(p.elem.caps, "max_load_n")
            v, why = conditions.scalar(cap_, conditions.Actual(pressure_mpa=pressures.get(p.elem.actuation)))
            who = f"{x.contact.name} 的{KIND_TEXT[p.elem.kind]} {p.elem.comp_id} 允许载荷"
            if v is not None:
                limits.setdefault(x.contact.name, []).append((who, v))
            elif cap_ is not None:
                unknown_limits.append(f"{who}：{why}，F9 没核")
        if c.parts[-1].elem.kind in WORK and cap.get(id(c)) is not None:
            limits.setdefault(x.contact.name, []).append((f"{x.contact.name} 的液压支撑 {c.parts[-1].elem.comp_id} 承载力", cap[id(c)]))
    for x in cl:
        c = cols.get(x.contact.name)
        mem = ([f9m.Member(f"{x.contact.name} 的{KIND_TEXT[p.elem.kind]} {p.elem.comp_id}", p.elem.kind,
                           (p.elem.L, p.elem.W, p.elem.H), p.elem.stiff) for p in c.parts] if c is not None
               else [f9m.Member(x.contact.name, "", (0, 0, 0), f9m.NO_STIFF)])
        sp, miss = f9m.clamp_spring(x.contact.name, x.contact.point, x.contact.normal, x.friction.mu, x.force_n, mem, pm)
        springs.append(sp)
        missing += miss
    loads = [("只夹紧、不切削", [])] + [(cs.name, [(ld.force, ld.point) for ld in cs.loads]) for cs in cases]
    from engine.workholding.clamping import LoadCase
    from engine.workholding.loadbounds import contact_bounds

    rb = {}
    for cs in [LoadCase("只夹紧、不切削", ()), *cases]:
        b = contact_bounds(sup, cl, cs)
        if b is not None:
            rb[cs.name] = {n: (x.lo, x.hi) for n, x in b.items()}
    return f9m.judge(springs, loads, limits, missing, spread, rigid, rb, unknown_limits)


def _self_lock(a: Assembly, fr: Mapping[str, Mapping]):
    """F8 自锁（ADR-0164 第 12 节十之 2）：按压紧件带的参数挑公式——楔角 → 斜楔，偏心距 → 圆偏心，螺纹 → 螺旋"""
    from engine.result import CheckResult
    from engine.workholding import selflock

    res = CheckResult("F8 自锁")
    for c in a.columns:
        if c.press is None:
            continue
        e = c.parts[-1].elem
        g = dict(e.lock)
        who = f"{c.target}@{c.cell} 的{KIND_TEXT[e.kind]} {e.comp_id}"
        if "wedge_angle_deg" in g:
            res.findings += selflock.wedge(who, g["wedge_angle_deg"], fr.get("wedge"))
        elif "eccentricity_mm" in g or "rise_angle_deg" in g:
            res.findings += selflock.eccentric(who, g.get("eccentricity_mm"), g.get("eccentric_diameter_mm"),
                                               g.get("rise_angle_deg"), fr.get("eccentric"))
        elif "thread" in g and e.actuation == "manual":
            res.findings += selflock.screw(who, g["thread"], fr.get("thread"))
    return res


def _f8_limits(a: Assembly, f8, sup, cl, cases, cap, pressures, torque) -> None:
    """F8：接触力上下界对各元件的允许载荷、液压支撑承载、压紧件允许侧向力和保持力（ADR-0164 第 12 节十之 1）。
    sup：F3 的接触点加上所有液压支撑，都不加承载上限（上限正是要核的量；少一个只推不拉的支承会让界变窄，不可靠）。
    压紧柱下面的垫块、支承块承受的就是给定的夹紧力，直接比。快速夹钳压点离转轴的距离拼装里还不知道，带距离的保持力判 unknown"""
    from engine.result import FAIL, PASS, UNKNOWN, Finding

    if any(x.force_n is None for x in cl):
        if any(e.caps for c in a.columns for e in (p.elem for p in c.parts)):
            f8.findings.append(Finding(UNKNOWN, "有压紧件的夹紧力不知道，接触力的界算不了"))
        return
    s_lim: dict[str, list] = {}
    c_lim: dict[str, list] = {}
    for c in a.columns:
        top = c.parts[-1].elem
        name = f"{c.target}@{c.cell}" if (c.press is not None or top.kind in WORK) else c.target
        if c.press is not None:
            act = conditions.Actual(pressure_mpa=pressures.get(top.actuation),
                                    torque_nm=f8m.torque_for(top.kind, torque, top.tighten) if top.actuation == "manual" else None,
                                    state="locked" if top.actuation == "manual" else "pressurized")
            for n in ("max_lateral_force_n", "holding_force_n"):
                lim = f8m.limit_of(f"{name} 的{KIND_TEXT[top.kind]} {top.comp_id}", top.caps, n, act)
                if lim is not None:
                    c_lim.setdefault(name, []).append(lim)
            fc = next((x.force_n for x in cl if x.contact.name == name), None)
            if tuple(c.press_dir) != (0.0, 0.0, -1.0):             # 侧压：下面垫的件受的是水平推力，不是竖直载荷（ADR-0215）
                if any(f8m.limit_of("", p.elem.caps, "max_load_n", conditions.Actual()) for p in c.parts[:-1]):
                    f8.findings.append(Finding(UNKNOWN, f"{name} 是侧压，下面垫的件受水平推力，允许载荷（竖直）没法比"))
                continue
            for p in c.parts[:-1]:                                 # 压紧件下面垫的件：受的就是夹紧力
                lim = f8m.limit_of(f"{name} 的{KIND_TEXT[p.elem.kind]} {p.elem.comp_id}", p.elem.caps, "max_load_n",
                                   conditions.Actual())
                if lim is None:
                    continue
                if lim.value is None:
                    f8.findings.append(Finding(UNKNOWN, f"{lim.who}：{lim.why}"))
                elif fc is not None and fc <= lim.value + 1e-9:
                    f8.findings.append(Finding(PASS, f"{lim.who}：承受夹紧力 {fc:.4g} N，不超过允许载荷 {lim.value:.4g} N",
                                               measured=round(fc, 3), limit=lim.value))
                elif fc is not None:
                    f8.findings.append(Finding(FAIL, f"{lim.who}：承受夹紧力 {fc:.4g} N，超过允许载荷 {lim.value:.4g} N",
                                               measured=round(fc, 3), limit=lim.value))
            continue
        if top.kind in WORK and cap.get(id(c)) is not None:
            s_lim.setdefault(name, []).append(f8m.Limit(f"{name} 的液压支撑 {top.comp_id}", "support_load", cap[id(c)]))
        for p in c.parts:                                          # 柱里每一件都承受这一点的法向力
            lim = f8m.limit_of(f"{c.target} 的{KIND_TEXT[p.elem.kind]} {p.elem.comp_id}", p.elem.caps, "max_load_n",
                               conditions.Actual(pressure_mpa=pressures.get(p.elem.actuation)))
            if lim is not None:
                s_lim.setdefault(name, []).append(lim)
    if not s_lim and not c_lim:
        return
    f8.findings += f8m.contact_limits(sup, cl, cases, s_lim, c_lim)

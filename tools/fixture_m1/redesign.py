"""照组合夹具改零件（ADR-0260 S32）：在副本上加工艺耳、工艺方头，或把孔改到标准直径，再用同一套程序重新夹一遍。原来的零件和成绩不动。

    python -m tools.fixture_m1.redesign lugs 零件=STEP…     # 没过的零件：加工艺耳（轴加工艺方头）
    python -m tools.fixture_m1.redesign holes 零件=STEP…    # 要专门做销的零件：定位孔改标准直径
    python -m tools.fixture_m1.redesign                     # 汇总，写 examples/fixtures/design/summary.json

改过的 STEP 不进仓库（来源许可没有核到可以再分发），放在 data/raw/design/；几何摘要和结果在 examples/fixtures/design/。
"""

from __future__ import annotations

import contextlib
import itertools
import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from engine.fixture import design as D
from engine.fixture import endparts as EP
from engine.fixture import shelf as SH
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import kit as TK

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / "examples/fixtures/design"
STEPS = ROOT / "data/raw/design"
RULES = ROOT / "schema/rules/design-for-fixture.json"
KINDS = ((3, False), (3, True), (4, False), (4, True))      # 标准底板上的几种布局：几只耳，对边两只拉不拉开一格
TRY = 2                       # 每种螺纹最多试几个朝向


def rules() -> dict:
    return D.params(json.loads(RULES.read_text(encoding="utf-8")))


class Part:
    """零件实体和量它要用的几样东西"""

    def __init__(self, step: str):
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps

        from tools.fixture_m1 import extract_part_occ as X
        from tools.fixture_m1.rays import Rays
        self.shape, g, b = X.load_step(step), GProp_GProps(), Bnd_Box()
        BRepGProp.VolumeProperties_s(self.shape, g)
        c = g.CentreOfMass()
        self.volume, self.cog = float(g.Mass()), (c.X(), c.Y(), c.Z())
        b.SetGap(0.0)
        BRepBndLib.AddOptimal_s(self.shape, b, False, False)
        v = b.Get()
        self.lo, self.hi = v[:3], v[3:]
        self.rays, self.lines = Rays(self.shape), {}

    def hits(self, p: Sequence[float], d: Sequence[float], length: float) -> list[float]:
        """从 p 沿 d 走，碰到零件表面的几处离 p 多远。d 顺着坐标轴；同一条线只求一次交，换起点、换长度直接换算（ADR-0260 S40）"""
        a = max(range(3), key=lambda k: abs(d[k]))
        o, sd = [k for k in range(3) if k != a], 1.0 if d[a] > 0 else -1.0
        if any(abs(d[k]) > 1e-9 for k in o):
            raise ValueError("只查顺着坐标轴的线")
        key = (a, sd, round(p[o[0]], 9), round(p[o[1]], 9))
        if key not in self.lines:
            at, way = list(p), [0.0, 0.0, 0.0]
            at[a], way[a] = (self.lo if sd > 0 else self.hi)[a] - sd * 1.0, sd          # 从零件外 1 mm 处起，穿过整个零件
            self.lines[key] = self.rays.line(at, way, 0.0, self.hi[a] - self.lo[a] + 2.0)
        start = (self.lo if sd > 0 else self.hi)[a] - sd * 1.0
        off = sd * (p[a] - start)
        return [w - off for w in self.lines[key] if 0.0 <= w - off <= length]


def _point(up: int, a: int, za: float, xa: float, xo: float) -> tuple[float, float, float]:
    """a 方向 xa、另一个水平方向 xo、竖直 za"""
    p = [0.0, 0.0, 0.0]
    p[up], p[a], p[3 - up - a] = za, xa, xo
    return tuple(p)


def lugs_at(q: Part, th: str, p: dict) -> list[dict]:
    """每个朝向三只耳怎么放，好的先：[{up, sign, height_mm, boxes, score}]。
    两个相邻侧面的外侧靠定位柱，柱的孔定下孔位格；所有耳上的支承点都落在这张格上"""
    z, out, g = p["lug_mm"][th], [], p["step_mm"]
    w, t = z["width"], z["thick"]
    post = EP._ceil5(2.0 * float(th[1:])) / 2                         # 侧定位柱半径（side_post R1）
    for up in range(3):
        a0, a1 = (k for k in range(3) if k != up)
        for sg in (1, -1):
            base = (q.lo if sg > 0 else q.hi)[up] - sg * p["gap_mm"]
            for n in p["heights"]:
                h, best = n * t + p["gap_mm"], None
                if n > 1 and h > 0.6 * (q.hi[up] - q.lo[up]) + t:
                    break
                known: dict = {}
                for s0 in (1, -1):
                    for s1 in (1, -1):
                        side = {a0: s0, a1: s1}                       # 哪两面靠定位柱
                        face = {a: (q.hi if s > 0 else q.lo)[a] + s * z["out"] for a, s in side.items()}
                        phase = {a: face[a] + s * post for a, s in side.items()}
                        cands = []
                        for a in (a0, a1):
                            o = a0 + a1 - a
                            spots = [phase[o] + k * g for k in range(-80, 81) if q.lo[o] - w / 2 <= phase[o] + k * g <= q.hi[o] + w / 2]
                            for sd in (1, -1):
                                start = face[a] if sd == side[a] else _out(q, a, sd, z, phase[a], g)
                                for at in spots:
                                    key = (a, sd, round(start, 4), round(at, 4))
                                    if key not in known:
                                        known[key] = _reach(q, up, a, sd, start, at, base, sg, h, w, t, abs(start - (q.hi if sd > 0 else q.lo)[a]) + p["reach_max_mm"], z["wall"], p["embed_mm"], p["fill_max_mm"])
                                    if known[key] is None:
                                        continue
                                    x = sorted((start, start - sd * (known[key] + p["embed_mm"])))
                                    zz = sorted((base, base + sg * h))
                                    c = _point(up, a, 0.0, start - sd * z["seat"], at)
                                    cands.append(D.Lug(tuple(v for k, v in enumerate(c) if k != up), _point(up, a, zz[0], x[0], at - w / 2), _point(up, a, zz[1], x[1], at + w / 2)))
                        got = D.stance(cands, [v for k, v in enumerate(q.cog) if k != up], w, q.volume, p["cog_margin_mm"])
                        if got and (best is None or got[0] > best[0]):
                            best = got
                if best:
                    out.append({"up": up, "sign": sg, "height_mm": h, "score": round(best[0], 3), "boxes": [[list(b.lo), list(b.hi)] for b in best[1]]})
                    break
    return sorted(out, key=lambda r: -r["score"])


def plate_lugs_at(q: Part, th: str, p: dict, t: float, skip: Sequence = ()) -> list[dict]:
    """配标准孔系底板的三只耳（ADR-0260 S33）：两只在零件相对的两边、同一高度，侧边对齐靠两根柱；第三只在另外两边之一，侧边靠第三根柱。
    支承、柱、压板螺柱两两差整数格，所以孔天生全在格上。t：多厚；skip：不用再找的 (up, sign, (几只, 拉不拉开))。
    每个朝向给几种：三只、四只（另外两边各一只），两只对边耳离得最近的、再拉开一格的"""
    z, g, out = p["plate_lug_mm"][th], float(p["plate_pitch_mm"]), []
    near, far = z["near"], g - z["post"]                        # far：支承到靠柱那一边
    w = near + far
    for up in range(3):
        for sg in (1, -1):
            base = (q.lo if sg > 0 else q.hi)[up] - sg * p["gap_mm"]
            for n in () if all((up, sg, k) in skip for k in KINDS) else p["heights"]:
                h, best, known = n * t + p["gap_mm"], {}, {}
                if n > 1 and h > 0.6 * (q.hi[up] - q.lo[up]) + t:
                    break

                def lug(a: int, sd: int, c: float, o: float, side: int, h=h, base=base, up=up, sg=sg, known=known) -> D.Lug | None:
                    """a 向 sd 那边的一只耳：支承在 (c, o)，靠柱的侧边朝 side"""
                    mid, start = o + side * (far - near) / 2, c + sd * near
                    key = (a, sd, round(start, 4), round(mid, 4))
                    if key not in known:
                        known[key] = _reach(q, up, a, sd, start, mid, base, sg, h, w, t, abs(start - (q.hi if sd > 0 else q.lo)[a]) + p["reach_max_mm"], z["wall"], p["embed_mm"], p["fill_max_mm"])
                    if known[key] is None:
                        return None
                    x, zz = sorted((start, start - sd * (known[key] + p["embed_mm"]))), sorted((base, base + sg * h))
                    at = _point(up, a, 0.0, c, o)
                    return D.Lug(tuple(v for k, v in enumerate(at) if k != up), _point(up, a, zz[0], x[0], mid - w / 2), _point(up, a, zz[1], x[1], mid + w / 2))
                for a in (k for k in range(3) if k != up):
                    o = 3 - a - up
                    dy = max(5.0, (q.hi[o] - q.lo[o]) / 30)
                    lo, hi, bo, to = q.lo[a] - z["inner"], q.hi[a] + z["inner"], q.lo[o] - z["inner"], q.hi[o] + z["inner"]
                    small = math.ceil((hi - lo) / g - 1e-9) * g
                    for span, frac in itertools.product((small, small + g), (0.5, 0.0, 1.0)):
                        c0 = lo - frac * (span - (hi - lo))
                        for k in range(int((to - bo) / dy) + 1):
                            y = bo + dy * k
                            for side in (1, -1):                        # 两只对边耳的柱朝哪边
                                two = [lug(a, -1, c0, y, side), lug(a, 1, c0 + span, y, side)]
                                if None in two:
                                    continue
                                cog, both = [v for i, v in enumerate(q.cog) if i != up], {1: [], -1: []}
                                for s3 in (1, -1):                      # 第三只在哪边
                                    y3 = y + s3 * math.ceil(((to - y) if s3 > 0 else (y - bo)) / g - 1e-9) * g
                                    if abs(y3 - y) < 1.5 * g:
                                        continue
                                    for j in range(1, round(span / g)):
                                        for e in (1, -1):
                                            c = lug(o, s3, y3, c0 + j * g, e)
                                            if c:
                                                both[s3].append(c)
                                            got, kind = c and D.stance([*two, c], cog, w / 1.5, q.volume, p["cog_margin_mm"]), (3, span > small)
                                            if got and (kind not in best or got[0] > best[kind][0] + 1e-9):
                                                best[kind] = (*got, a)
                                for c, e in itertools.product(both[-1], both[1]):
                                    got, kind = D.around([two[0], c, two[1], e], cog, q.volume, p["cog_margin_mm"]), (4, span > small)
                                    if got is not None and (kind not in best or got > best[kind][0] + 1e-9):
                                        best[kind] = (got, (two[0], two[1], c, e), a)
                for kind, (score, ls, a) in best.items():
                    if (up, sg, kind) in skip:
                        continue
                    legs = [_leg(b, k, up, sg, t, w, p["embed_mm"], q) for b, k in zip(ls, (a, a, *[3 - a - up] * (len(ls) - 2)), strict=True)]
                    out.append({"up": up, "sign": sg, "height_mm": h, "thick_mm": t, "kind": list(kind), "score": round(score, 3), "boxes": [[list(b.lo), list(b.hi)] for b in ls], "roots": [r for r, _ in legs], "tips": [[k, s] for k, (_, s) in enumerate(legs)]})
                if best:
                    break
    return sorted(out, key=lambda r: -r["score"])


def _leg(b: D.Lug, a: int, up: int, sg: int, t: float, w: float, embed: float, q: Part) -> tuple[list, list]:
    """一只耳的 (根部断面 [中心, 朝里, 断面], 支承点)，零件坐标。断面只算压板压着的那一层厚"""
    o, mid = 3 - a - up, (q.lo[a] + q.hi[a]) / 2
    sd = 1.0 if (b.lo[a] + b.hi[a]) / 2 > mid else -1.0
    low, top = (b.lo[up], b.hi[up])[::sg]
    at = dict(zip([k for k in range(3) if k != up], b.at, strict=True))
    root = (b.lo[a] if sd > 0 else b.hi[a]) + sd * embed
    return [list(_point(up, a, top - sg * t / 2, root, (b.lo[o] + b.hi[o]) / 2)), list(_point(up, a, 0.0, -sd, 0.0)), [w, t]], list(_point(up, a, low, at[a], at[o]))


def plate_heads_at(q: Part, th: str, p: dict) -> list[dict]:
    """配标准孔系底板的两个方头：宽头两个支承、窄头一个，两两差整数格；同一侧靠两根柱，宽头端面靠一根"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    from tools.fixture_m1 import extract_part_occ as X
    z, g, e, out = p["plate_lug_mm"][th], float(p["plate_pitch_mm"]), p["embed_mm"], []
    near, far = z["near"], g - z["post"]
    ax = max(range(3), key=lambda k: q.hi[k] - q.lo[k])
    up = next(k for k in range(3) if k != ax)
    o, mid = 3 - ax - up, [(a + b) / 2 for a, b in zip(q.lo, q.hi, strict=True)]
    base, top = q.lo[up] - p["gap_mm"], mid[up] + z["over"]
    dist = math.ceil((q.hi[ax] - q.lo[ax] + 2 * z["inner"]) / g - 1e-9) * g
    more = dist - (q.hi[ax] - q.lo[ax] + 2 * z["inner"])
    for first, s in itertools.product((1, -1), (1, -1)):                 # 宽头放哪一头，两根柱在哪一侧
        end, other = (q.hi if first > 0 else q.lo)[ax], (q.lo if first > 0 else q.hi)[ax]
        c1, c2 = end + first * z["inner"], other - first * (z["inner"] + more)
        y1 = mid[o] - s * g / 4
        boxes, rs = [], []
        for x0, x1, y9 in ((end - first * e, c1 + first * far, y1 + s * (g + near)), (other + first * e, c2 - first * near, y1 + s * g / 2)):
            a, b, c = sorted((x0, x1)), sorted((y1 - s * far, y9)), sorted((base, top))
            lo, hi = _point(up, ax, c[0], a[0], b[0]), _point(up, ax, c[1], a[1], b[1])
            boxes.append([list(lo), list(hi)])
            into = -1.0 if x1 > x0 else 1.0
            v = X._volume(BRepAlgoAPI_Common(q.shape, BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()).Shape()) / e
            rs.append([list(_point(up, ax, mid[up], x0 - into * e, mid[o])), list(_point(up, ax, 0.0, into, 0.0)), [max(math.sqrt(4 * v / math.pi), 0.1)]])
        out.append({"up": up, "sign": 1, "height_mm": top - base, "score": 0.0, "boxes": boxes, "roots": rs, "tips": [[k, list(_point(up, ax, base, x, y))] for k, x, y in ((0, c1, y1), (0, c1, y1 + s * g), (1, c2, y1))]})
    return out


def _out(q: Part, a: int, sd: int, z: dict, phase: float, g: float) -> float:
    """不靠定位柱的那一面，耳的外侧面在哪：支承点落在格上，伸出不少于 out"""
    want = (q.hi if sd > 0 else q.lo)[a] + sd * (z["out"] - z["seat"])
    k = math.ceil(sd * (want - phase) / g - 1e-9)
    return phase + sd * k * g + sd * z["seat"]


def _reach(q: Part, up: int, a: int, sd: int, start: float, at: float, base: float, sg: int, h: float, w: float, t: float, far: float, wall: float, embed: float, fill: float) -> float | None:
    """耳从外面往里伸多远才整个断面都接上零件；有一处接不上、接的地方太薄、穿过料又伸进孔或内腔里，都不行"""
    deep, d = 0.0, _point(up, a, 0.0, -float(sd), 0.0)
    for u in (-0.45, 0.0, 0.45):
        for v in (h - 0.9 * t, h - 0.1 * t):
            hit = q.hits(_point(up, a, base + sg * v, start, at + u * w), d, far + wall)
            if not hit or hit[0] > far or (len(hit) > 1 and hit[1] - hit[0] < wall):      # 只碰到一处：料比 wall 厚，光线还没穿出去
                return None
            deep = max(deep, hit[0])
    for u in (-0.45, -0.225, 0.0, 0.225, 0.45):
        for v in (0.15 * h, 0.5 * h, 0.85 * h):
            if D.filled(q.hits(_point(up, a, base + sg * v, start, at + u * w), d, deep + embed), deep + embed) > fill:
                return None
    return deep


def heads_at(q: Part, th: str, p: dict) -> list[dict]:
    """轴两头各接一个方头：一头宽、一头窄，底面同高。轴线取最长的方向"""
    z = p["head_mm"][th]
    ax = max(range(3), key=lambda k: q.hi[k] - q.lo[k])
    up = next(k for k in range(3) if k != ax)
    o, mid = 3 - ax - up, [(a + b) / 2 for a, b in zip(q.lo, q.hi, strict=True)]
    base, top, out = q.lo[up] - p["gap_mm"], mid[up] + z["over"], []
    for first in (1, -1):                                              # 宽头放哪一头
        boxes = []
        for sd in (1, -1):
            w = z["wide"] if sd == first else z["width"]
            end = (q.hi if sd > 0 else q.lo)[ax]
            x = sorted((end + sd * z["length"], end - sd * p["embed_mm"]))      # 端面有中心孔、是空心的也接得上：连不成一体的后面会查出来
            boxes.append([list(_point(up, ax, base, x[0], mid[o] - w / 2)), list(_point(up, ax, top, x[1], mid[o] + w / 2))])
        out.append({"up": up, "sign": 1, "height_mm": top - base, "score": 0.0, "boxes": boxes})
    return out


def fused(q: Part, boxes: Sequence) -> object | None:
    """加上去还是一个完好的实体才算"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID

    from tools.fixture_m1 import extract_part_occ as X
    s = q.shape
    for lo, hi in boxes:
        s = BRepAlgoAPI_Fuse(s, BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()).Shape()
    if s.IsNull() or not X._items(s, TopAbs_FACE):                          # 布尔运算没做成，给了个空的
        return None
    s = X.whole(s)
    return s if len(X._items(s, TopAbs_SOLID)) == 1 and BRepCheck_Analyzer(s).IsValid() else None


def resized(q: Part, was: float, to: float) -> tuple[object | None, int]:
    """直径 was 的整圈圆孔都改成 to：先填实，再重新打。返回 (实体, 几个孔)"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    from tools.fixture_m1 import extract_part_occ as X
    s, n = q.shape, 0
    for i, x in enumerate(X._items(q.shape, TopAbs_FACE)):
        f = X.face_summary(i, TopoDS.Face_s(x))
        if f["surface"] != "cylinder" or not f.get("inner") or abs(2 * f["radius_mm"] - was) > 0.02:
            continue
        a, c = f["axis_dir"], f["axis_point"]
        ends = [sum((v[k] - c[k]) * a[k] for k in range(3)) for v in _corners(_face_box(x))]
        k = max(range(3), key=lambda j: abs(a[j]))
        if abs(abs(a[k]) - 1) > 1e-6:                                 # 斜孔不改
            continue
        lo, hi = min(ends), max(ends)
        ax = gp_Ax2(gp_Pnt(*(c[j] + lo * a[j] for j in range(3))), gp_Dir(*a))
        if to < was:
            s = BRepAlgoAPI_Fuse(s, BRepPrimAPI_MakeCylinder(ax, was / 2 + 0.01, hi - lo).Shape()).Shape()
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(ax, to / 2, hi - lo).Shape()).Shape()
        n += 1
    s = X.whole(s) if n else s
    return (s if n and len(X._items(s, TopAbs_SOLID)) == 1 and BRepCheck_Analyzer(s).IsValid() else None), n


def _face_box(face) -> tuple:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    b.SetGap(0.0)
    BRepBndLib.AddOptimal_s(face, b, False, False)
    return b.Get()


def _corners(b) -> list[tuple[float, float, float]]:
    lo, hi = b[:3], b[3:]
    return [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]


def saved(shape, name: str) -> tuple[str, Path, dict]:
    """写成 STEP 再读回来量：(STEP, 几何摘要的路径, 几何摘要)"""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Message import Message, Message_PrinterOStream
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from tools.fixture_m1 import extract_part_occ as X
    Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())
    STEPS.mkdir(parents=True, exist_ok=True)
    step, w = STEPS / f"{name}.step", STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    if w.Write(str(step)) != IFSelect_RetDone:
        raise ValueError(f"{name} 写不出 STEP")
    g = X.extract(str(step), "照组合夹具改过的副本（ADR-0260 S32）")
    gp = HOME / "geometry" / f"{name}.json"
    I._write(gp, g)
    return str(step), gp, g


def on_grid(m: dict) -> int:
    """整套里最多几个孔落在同一张 25 mm 格上"""
    h = [q[:2] for q in m["plate"]["holes"]]
    with EP.on_grid():
        return max(sum(not EP.off_grid(b, a) for b in h) for a in h)


def on_added(run: dict, boxes: Sequence) -> dict:
    """支承、侧定位柱、压板各有几处落在加的料上，其余的还是碰着零件自己：{support: [落在加料上的, 共几处], locate: …, clamp: …}"""
    m, t = run["scheme"]["rotation"], run["scheme"]["offset"]
    out: dict = {}
    for r in run["system"]["rows"]:
        k, d = out.setdefault(r["role"], [0, 0]), [r["point"][i] - t[i] for i in range(3)]
        x = [sum(m[i][j] * d[i] for i in range(3)) for j in range(3)]
        k[0] += any(all(lo[j] - 0.5 <= x[j] <= hi[j] + 0.5 for j in range(3)) for lo, hi in boxes)
        k[1] += 1
    return out


def clamp(name: str, step: str, gp: Path, g: dict, families: Sequence[str], pins: bool = True, note=None) -> dict:
    """同一套程序、同样的载荷和许用值再夹一遍：先试孔全落格点的，不行再试平时的"""
    rel = str(gp.relative_to(ROOT))
    last: dict = {}
    with I.solid(step, None), EP.kit_only(), EP.quick():
        for f in families:
            for grid in (True, False) if f == "site" else (False,):
                with EP.on_grid() if grid else contextlib.nullcontext(), contextlib.nullcontext() if pins else I.AU.no_pins():
                    m = TK.row(rel, step, f, g, note)
                if m["outcome"] == "passed":
                    return m | ({"on_grid": on_grid(m)} if m.get("plate") else {})
                last = last or m
    return last


def loaded(g: dict, boxes: Sequence, up: int, sg: int) -> bool:
    """切削载荷落不落在零件自己身上：程序把它放在最高的朝上平面，那个平面要是耳、方头的顶面，就等于没验"""
    top = max((f for f in g["faces"] if f["surface"] == "plane" and "outline" in f and sg * f["normal"][up] > 1 - 1e-6), key=lambda f: sg * f["center"][up], default=None)
    return top is not None and not any(all(lo[k] - 0.1 <= top["center"][k] <= hi[k] + 0.1 for k in range(3)) for lo, hi in boxes)


def _turn(up: int, sg: int) -> list[list[float]]:
    """把零件的 up 轴（朝 sg 那头）转到朝上"""
    u, a = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    u[up], a[(up + 1) % 3] = float(sg), 1.0
    return [a, [u[1] * a[2] - u[2] * a[1], u[2] * a[0] - u[0] * a[2], u[0] * a[1] - u[1] * a[0]], u]


def recheck(steps: Path) -> dict:
    """S32 加耳的几件，用 S33 的两把尺回头核：载荷落没落在零件上，耳根够不够（支承按布局的位置算）"""
    p, out = rules(), []
    for f in sorted((HOME / "parts").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d["change"] not in ("lugs", "heads") or d["verdict"] != "passed":
            continue
        c = d["chosen"]
        up, sg, g = c["up"], c["sign"], json.loads((HOME / "geometry" / f"{c['name']}.json").read_text(encoding="utf-8"))
        row = {"id": d["id"], "change": d["change"], "load_on_part": loaded(g, c["boxes"], up, sg)}
        if d["change"] == "lugs" and d["method"]["on_added"]["support"][0] == 0:
            row["root"] = {"status": "unknown", "why": "支承、压板都在零件自己身上，耳只挨侧定位柱，这把尺不适用"}
        elif d["change"] == "lugs":
            q, z = Part(str(steps / f"{d['id']}.step")), p["lug_mm"][c["thread"]]
            rs, tips = [], []
            for k, (lo, hi) in enumerate(c["boxes"]):
                a, sd = max(((a, s) for a in range(3) if a != up for s in (1, -1)), key=lambda x: x[1] * ((hi if x[1] > 0 else lo)[x[0]] - (q.hi if x[1] > 0 else q.lo)[x[0]]))
                o, low, top = 3 - a - up, (lo[up], hi[up])[sg < 0], (lo[up], hi[up])[sg > 0]
                mid, w = (lo[o] + hi[o]) / 2, hi[o] - lo[o]
                rs.append([list(_point(up, a, top - sg * z["thick"] / 2, (lo if sd > 0 else hi)[a] + sd * p["embed_mm"], mid)), list(_point(up, a, 0.0, -float(sd), 0.0)), [w, z["thick"]]])
                tips.append([k, list(_point(up, a, low, (hi if sd > 0 else lo)[a] - sd * z["seat"], mid))])
            rs = joined(q, {"up": up, "roots": rs}, p["embed_mm"])
            row["root"] = root_check({"roots": rs, "tips": tips}, d["id"], g, _turn(up, sg), (0.0, 0.0, 0.0))
        out.append(row)
    return {"format": "fixture-design-recheck/1", "parts": len(out), "load_on_part": sum(r["load_on_part"] for r in out), **{f"root_{k}": sum(r["load_on_part"] and r.get("root", {}).get("status") == k for r in out) for k in ("pass", "fail", "unknown")}, "rows": out}


def cuts(pid: str, g: dict, turn: Sequence, off: Sequence) -> list:
    """这个摆法下的切削载荷工况（没乘倍数），和“夹得住”用的同一套：[[(力, 作用点)]]，底板坐标"""
    from types import SimpleNamespace

    from engine.fixture import scheme as S
    from engine.workholding.cutting import milling_cases
    from tools.fixture_m1 import small_bricks as SB
    ld = I.AU.scheme_load(pid, SB.is_small(g, I.AU.load_table()))
    spots, _, width = S.top_spots(g, SimpleNamespace(rotation=turn, offset=off, axis=None, part_segs=None))
    fc, d, rr, ar = ld["cut"](width)[0]
    return [[(x.force, x.point) for x in c.loads] for at in spots for c in milling_cases(fc, at, (0.0, 0.0, 1.0), d, rr, ar)[0]]


def _put(turn: Sequence, off: Sequence, v: Sequence) -> list[float]:
    return [sum(turn[i][j] * v[j] for j in range(3)) + off[i] for i in range(3)]


def joined(q: Part, r: dict, embed: float) -> list:
    """每只耳的根部断面实际接上几成（齿轮的耳有一截对着齿槽）：在插进零件一半深的地方打格子，看哪几格是料"""
    solid, up, out = q.rays.inside, r["up"], []
    for c, into, (w, h), *_ in r["roots"]:
        o = next(k for k in range(3) if k != up and not into[k])
        on = np.zeros((24, 10), dtype=bool)
        for i, j in itertools.product(range(24), range(10)):
            p = [c[k] + into[k] * embed / 2 for k in range(3)]
            p[o] += ((i + 0.5) / 24 - 0.5) * w
            p[up] += ((j + 0.5) / 10 - 0.5) * h
            on[i, j] = solid(p)
        out.append([c, into, [w, h], [round(x, 4) for x in D.worn(on)]])
    return out


def root_check(r: dict, pid: str, g: dict, turn: Sequence, off: Sequence, tips: Sequence | None = None) -> dict:
    """耳根、方头根够不够：应力乘上夹紧要求的倍数，不超过许用（屈服除以安全系数，同压坏核算）"""
    from analysis.common import materials
    from engine.fixture import crush as CR
    from engine.workholding.clamp_factors import safety_factor
    t = CR.table()
    allow = materials.get(t["default_material"]["id"])["yield_strength_mpa"] / float(t["params"]["yield_safety"]["value"])
    rs = [D.Root(tuple(_put(turn, off, c)), tuple(_put(turn, (0, 0, 0), i)), tuple(s), *(tuple(k) for k in more)) for c, i, s, *more in r["roots"]]
    cs, need = cuts(pid, g, turn, off), math.prod(x.value for x in safety_factor(I.AU.scheme_load(pid)["safety"]).tiers)
    if not cs:
        return {"status": "unknown", "why": "找不到放切削载荷的朝上平面"}
    s = [need * x for x in D.roots(rs, [(k, _put(turn, off, x)) for k, x in tips or r["tips"]], cs, (0.0, 0.0, 1.0))]
    return {"status": "pass" if max(s) <= allow else "fail", "stress_mpa": [round(x, 1) for x in s], "allow_mpa": round(allow, 1)}


def reach_check(q: Part, r: dict, run: dict, p: dict, g: dict) -> dict:
    """挡刀：夹具有没有多挡顶面，用多粗的刀时一点不多挡（零件自己挡住的不算夹具的，top_open 是这把刀本来铣得到几成）；别的朝上的平面夹好以后还下得去几成"""
    from tools.fixture_m1 import access as AC
    m, t = run["scheme"]["rotation"], run["scheme"]["offset"]
    back = lambda v: [sum(m[i][j] * v[i] for i in range(3)) for j in range(3)]      # 转回零件坐标
    ps = [_put(m, t, [(q.lo, q.hi)[(k >> j) & 1][j] for j in range(3)]) for k in range(8)]
    lo, hi = [min(x[k] for x in ps) for k in range(3)], [max(x[k] for x in ps) for k in range(3)]
    step = max(1.0, (hi[0] - lo[0]) / 120, (hi[1] - lo[1]) / 120)
    down = back((0.0, 0.0, -1.0))

    def ray(x: float, y: float) -> float | None:
        h = q.hits(back([x - t[0], y - t[1], hi[2] + 1.0 - t[2]]), down, hi[2] - lo[2] + 2.0)
        return hi[2] + 1.0 - h[0] if h else None
    room = p["top_tools_mm"][0] + 2 * step
    z, at = AC.height_map(ray, lo, hi, step, room)
    boxes = []
    for b in r["boxes"]:
        c = [_put(m, t, x) for x in b]
        boxes.append([[min(c[0][k], c[1][k]) for k in range(3)], [max(c[0][k], c[1][k]) for k in range(3)]])
    boxes += [b for pc in run["scheme"]["pieces"] for b in pc["boxes"]]
    full = AC.with_boxes(z, at, step, boxes)
    up, size = back((0.0, 0.0, 1.0)), lambda v: float((abs(z - v) <= AC.EPS).sum()) * step * step
    flat = {round(_put(m, t, f["center"])[2], 2) for f in g["faces"] if f["surface"] == "plane" and "center" in f and sum(a * b for a, b in zip(f["normal"], up, strict=True)) > 1 - 1e-6}
    levels = [v for v in sorted(flat, reverse=True) if size(v) >= 25.0]                  # 耳自己的顶面在原来零件的高度图里没有
    if not levels:
        return {"status": "unknown", "why": "没有朝上的平面"}
    left = {d: AC.share(z, full, step, levels[0], d) for d in p["top_tools_mm"]}
    top = next((d for d, s in left.items() if s and s[0] > 0 and s[1] >= 0.995), None)
    rest = [(round(v - lo[2], 1), *(round(x, 3) for x in AC.share(z, full, step, v, p["small_tool_mm"]))) for v in levels[1:]]
    return {"status": "pass" if top else "fail", "top_open": round(left[top][0], 3) if top else None, "top_tool_mm": top, "top_left": {f"{d:g}": [round(x, 3) for x in s] for d, s in left.items() if s}, "others": [{"height_mm": a, "open": b, "left": c} for a, b, c in rest if b > 0]}


def too_weak(r: dict, pid: str, q: Part, g: dict, embed: float) -> bool:
    """不用把耳合到零件上就知道耳根不够（ADR-0260 S40）：合一次十几秒，几百种摆法里多数死在这一步。切削载荷只看最高的朝上平面，
    耳没碰到它，合不合都是同一个面；并列最高的几块，一块一块都不够才算。小件合上耳可能变成大件、载荷会变，不在这里判"""
    from tools.fixture_m1 import small_bricks as SB
    up, sg, turn = r["up"], r["sign"], _turn(r["up"], r["sign"])
    flat = [f for f in g["faces"] if f["surface"] == "plane" and "outline" in f and sg * f["normal"][up] > 1 - 1e-6]
    high = lambda f: max(sg * x[up] for x in f["outline"])
    top = max(map(high, flat), default=None)
    if top is None or SB.is_small(g, I.AU.load_table()) or max(sg * x[up] for b in r["boxes"] for x in b) > top - 0.1:
        return False
    only = [{**g, "faces": [f]} for f in flat if high(f) > top - 1e-5]
    fails = lambda r: all(root_check(r, pid, x, turn, (0.0, 0.0, 0.0))["status"] == "fail" for x in only)
    if fails(r):
        return True
    r = {**r, "roots": joined(q, r, embed)}                            # 整个断面都够了，再按实际接上的算
    return any(min(x[3]) <= 0 for x in r["roots"]) or fails(r)


def plated(pid: str, step: str, shaft: bool) -> dict:
    """标准孔系底板上夹：耳根够、孔全在格上、夹得住、顶面下得去刀才算（ADR-0260 S33）"""
    from tools.fixture_m1 import extract_part_occ as X
    p, t0, q, tried = rules(), time.perf_counter(), Part(step), []
    plain = None if shaft else X.extract(step)
    for th, z in p["plate_lug_mm"].items():
        if th == "M12" and max(b - a for a, b in zip(q.lo, q.hi, strict=True)) > p["m12_max_mm"]:
            continue
        done: set = set()
        for t in [None] if shaft else z["thick"]:
            todo = []
            for r in plate_heads_at(q, th, p) if shaft else plate_lugs_at(q, th, p, t, done):
                if plain and too_weak(r, pid, q, plain, p["embed_mm"]):
                    tried.append({"thread": th, **_short(r), "outcome": "耳根不够"})
                    continue
                s = fused(q, r["boxes"])
                if s is None:
                    tried.append({"thread": th, **_short(r), "outcome": "加不上"})
                    continue
                name = f"{pid}-plate-{th.lower()}-{len(tried) + len(todo) + 1}"
                st, gp, g = saved(s, name)
                row = {"thread": th, **_short(r), "name": name, "added": round(D.share(q.volume, g["volume_mm3"]), 4)}
                if not loaded(g, r["boxes"], r["up"], r["sign"]):
                    gp.unlink()
                    tried.append(row | {"outcome": "载荷会落在加的料上，验不了"})
                    continue
                k = root_check(r, pid, g, _turn(r["up"], r["sign"]), (0.0, 0.0, 0.0))
                if k["status"] == "pass" and not shaft:                 # 整个断面都够了，再按实际接上的算
                    r["roots"] = row["roots"] = joined(q, r, p["embed_mm"])
                    k = {"status": "fail", "why": "有一只耳没接上"} if any(min(x[3]) <= 0 for x in r["roots"]) else root_check(r, pid, g, _turn(r["up"], r["sign"]), (0.0, 0.0, 0.0))
                if k["status"] != "pass":
                    gp.unlink()
                    tried.append(row | {"outcome": "耳根不够" if k["status"] == "fail" else k["why"], "root": k})
                    continue
                todo.append((r, row, st, gp, g))
            todo.sort(key=lambda x: x[1]["added"])
            while todo:
                r, row, st, gp, g = todo.pop(0)
                done.add((r["up"], r["sign"], tuple(r.get("kind", ()))))
                keep: dict = {}
                note = lambda run, r=r, g=g, keep=keep: keep.update(run=run) or {"on_added": on_added(run, r["boxes"])}
                rel = str(gp.relative_to(ROOT))
                with I.solid(st, None), EP.kit_only(), EP.quick(), I.AU.no_pins(), EP.grid_plate(p["plate_pitch_mm"], float(th[1:]), r["boxes"]):
                    m = TK.row(rel, st, "site", g, note)
                row |= {a: m[a] for a in ("outcome", "s_star", "torque", "why", "seconds") if a in m}
                if m["outcome"] == "passed":
                    run = keep["run"]
                    row["root"] = root_check(r, pid, g, run["scheme"]["rotation"], run["scheme"]["offset"], _tips(r, run))
                    row["access"] = reach_check(q, r, run, p, g)
                    row["off_grid"] = _off(m, p["plate_pitch_mm"])
                    bad = [w for k, w in (("root", "耳根不够"), ("access", "顶面下不去刀")) if row[k]["status"] != "pass"] + (["孔不在格上"] if row["off_grid"] else [])
                    if not bad:
                        return {"format": "fixture-design/1", "id": pid, "change": "plate", "places": 2 if shaft else 1, "verdict": "passed", "chosen": row, "method": m, "need": count(pid, m), "tried": tried, "seconds": round(time.perf_counter() - t0, 1)}
                    row["outcome"] = "；".join(bad)
                    if row["root"]["status"] != "pass":               # 加厚再试
                        done.discard((r["up"], r["sign"], tuple(r.get("kind", ()))))
                gp.unlink()
                tried.append(row)
    return {"format": "fixture-design/1", "id": pid, "change": "plate", "verdict": "failed", "tried": tried, "seconds": round(time.perf_counter() - t0, 1)}


def _short(r: dict) -> dict:
    return {k: v for k, v in r.items() if k not in ("tips",)}


def _off(m: dict, pitch: float) -> int:
    h = [x[:2] for x in m["plate"]["holes"]]
    return min(sum(any(abs((b[k] - a[k]) / pitch - round((b[k] - a[k]) / pitch)) * pitch > 1e-3 for k in (0, 1)) for b in h) for a in h)


def _tips(r: dict, run: dict) -> list:
    """实际的支承点（零件坐标）各在哪只耳上；有一个不在耳上就照布局算"""
    m, t = run["scheme"]["rotation"], run["scheme"]["offset"]
    out = []
    for x in run["system"]["rows"]:
        if x["role"] == "support":
            d = [x["point"][i] - t[i] for i in range(3)]
            v = [sum(m[i][j] * d[i] for i in range(3)) for j in range(3)]
            k = next((k for k, (lo, hi) in enumerate(r["boxes"]) if all(lo[j] - 0.5 <= v[j] <= hi[j] + 0.5 for j in range(3))), None)
            if k is None:
                return r["tips"]
            out.append([k, v])
    return out


def count(pid: str, m: dict) -> dict:
    """从现在的架子上拿什么、要新做什么"""
    p, shelf = TK.params(), I.shelf_now(I.SHELF_NOW)
    return SH.need(pid, m["bom"], m.get("plate"), shelf, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"])


def lugs(pid: str, step: str, shaft: bool) -> dict:
    """没过的零件加工艺耳（轴加方头）。小号的先，加料少"""
    p, t0, q, tried = rules(), time.perf_counter(), Part(step), []
    for th in ("M8", "M12"):
        for k, r in enumerate((heads_at if shaft else lugs_at)(q, th, p)[:TRY]):
            s = fused(q, r["boxes"])
            row = {"thread": th, **r}
            if s is None:
                tried.append(row | {"outcome": "加不上"})
                continue
            name = f"{pid}-{'head' if shaft else 'lug'}-{th.lower()}-{k + 1}"
            st, gp, g = saved(s, name)
            m = clamp(name, st, gp, g, ("site",), pins=False, note=lambda run, b=r["boxes"]: {"on_added": on_added(run, b)})
            row |= {"name": name, "added": round(D.share(q.volume, g["volume_mm3"]), 4), **{a: m[a] for a in ("outcome", "s_star", "torque", "why", "seconds") if a in m}}
            if m["outcome"] != "passed":
                gp.unlink()
            tried.append(row)
            if m["outcome"] == "passed":
                return {"format": "fixture-design/1", "id": pid, "change": "heads" if shaft else "lugs", "places": 2 if shaft else 1, "verdict": "passed", "chosen": row, "method": m, "need": count(pid, m), "tried": tried[:-1], "seconds": round(time.perf_counter() - t0, 1)}
    return {"format": "fixture-design/1", "id": pid, "change": "heads" if shaft else "lugs", "verdict": "failed", "tried": tried, "seconds": round(time.perf_counter() - t0, 1)}


def holes(pid: str, step: str) -> dict:
    """定位孔改标准直径：原来那套要专门做的销是多粗，就改多粗的孔。要设计的人定"""
    from tools.fixture_m1 import grow as G
    t0, std = time.perf_counter(), TK.params()["pin_std_mm"]
    old = next(r for r in json.loads((TK.HOME / "grow.json").read_text(encoding="utf-8"))["buy"]["rows"] if r["id"] == pid)
    ds = sorted({float(m["what"].split("-")[1][1:]) for m in old["make"] if m["what"].startswith("pin-") and m["why"] == "专用件"})
    was = min((count(pid, m) for m in G.ways(pid) if m["family"] == old["family"]), key=lambda x: (x["n"], x["holes"]))
    q, plan = Part(step), []
    for d in ds:
        to = D.near_standard(d, std)
        s, n = resized(q, d, to)
        plan.append({"from_mm": d, "to_mm": to, "holes": n})
        if s is None:
            return {"format": "fixture-design/1", "id": pid, "change": "holes", "verdict": "failed", "plan": plan, "was": was, "why": "这个直径的孔没有一个能按整圈直孔改", "seconds": round(time.perf_counter() - t0, 1)}
        q.shape = s
    name = f"{pid}-hole"
    st, gp, g = saved(q.shape, name)
    m = clamp(name, st, gp, g, (old["family"],))
    out = {"format": "fixture-design/1", "id": pid, "change": "holes", "places": len(plan), "verdict": "passed" if m["outcome"] == "passed" else "failed", "plan": plan, "method": m, "was": was, "seconds": round(time.perf_counter() - t0, 1)}
    return out | ({"need": count(pid, m)} if m["outcome"] == "passed" else {})


def advice(r: dict) -> str:
    """给设计的一句话：改哪、改多大、换来什么"""
    if r["verdict"] != "passed":
        return {"holes": "孔改不成标准直径，照原来的专用销夹", "plate": "标准孔系底板上做不成"}.get(r["change"], "找不到加得上又夹得住的地方")
    n, got = r["need"], f"夹得住 {r['method']['s_star']:g} 倍（要 3.93）"
    get = "元件都现成" if not n["n"] else f"元件新做 {n['n']} 样"
    if r["change"] == "holes":
        return "；".join(f"直径 {x['from_mm']:g} 的 {x['holes']} 个孔改成 {x['to_mm']:g} mm" for x in r["plan"]) + f"；{got}，定位销用标准直径"
    c = r["chosen"]
    size = [sorted((hi[k] - lo[k] for k in range(3) if k != c["up"]), reverse=True) for lo, hi in c["boxes"]]
    if r["change"] == "plate":
        box = "、".join(f"{a:.0f}×{b:.0f}" for a, b in size)
        return f"同一底面上加{'三四'[len(size) - 3] if len(size) > 2 else '两'}只工艺耳（长×宽 {box}，厚 {c['thick_mm']:g} mm），料多 {c['added']:.0%}；放在 50 mm 孔距的标准底板上，不用打孔，夹得住 {r['method']['s_star']:g} 倍（要 3.93），耳根应力 {max(c['root']['stress_mpa']):.0f} MPa（许用 {c['root']['allow_mpa']:.0f}）" + ("；加的料比零件自己还多，不建议" if c["added"] > 1 else "")
    what = "两头各加一个工艺方头" if r["change"] == "heads" else "同一底面上加三只工艺耳"
    return f"{what}（长×宽 {'、'.join(f'{a:.0f}×{b:.0f}' for a, b in size)} mm），料多 {c['added']:.0%}；从夹不住变成{got}，{get}，底板打 {n['holes']} 个孔" + ("；加的料比零件自己还多，不建议" if c["added"] > 1 else "")


def why_not(r: dict) -> str:
    """标准底板上没做成，卡在哪一步：走得最远的那一步"""
    seen = [t["outcome"] for t in r["tried"]]
    if any("顶面" in x for x in seen):
        return "夹得住，但顶面被挡住"
    if best := max((t.get("s_star") or 0.0 for t in r["tried"] if t["outcome"] == "failed"), default=0.0):
        return f"最好只夹得住 {best:g} 倍"
    return "耳根不够" if "耳根不够" in seen else "载荷会落在加的料上，验不了" if any("载荷" in x for x in seen) else "摆不下" if seen else "找不到三处接得住耳又不堵孔的地方"


def summary() -> dict:
    rs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((HOME / "parts").glob("*.json"))]
    a, b, c = [r for r in rs if r["change"] in ("lugs", "heads")], [r for r in rs if r["change"] == "holes"], [r for r in rs if r["change"] == "plate"]
    ok = [r for r in a if r["verdict"] == "passed"]
    lim = rules()["volume_share_max"]
    pins = lambda x: sum(m["what"].startswith("pin-") and m["why"] == "专用件" for m in x["make"])
    good = [r for r in b if r["verdict"] == "passed"]
    return {"format": "fixture-design-summary/1", "failed_before": len(a), "passed_now": len(ok), "within_volume": sum(r["chosen"]["added"] <= lim for r in ok),
            "heavier_than_part": sum(r["chosen"]["added"] > 1 for r in ok), "all_on_lugs": sum(all(n == k for n, k in r["method"]["on_added"].values()) for r in ok if "on_added" in r["method"]),
            "nothing_new": sum(r["need"]["n"] == 0 for r in ok), "all_on_grid": sum(r["method"].get("on_grid") == len(r["method"]["plate"]["holes"]) for r in ok if r["method"].get("plate")),
            "s_star_min": min((r["method"]["s_star"] for r in ok), default=None),
            "holes": {"parts": len(b), "passed": len(good), "special_pins_before": sum(pins(r["was"]) for r in b if "was" in r), "special_pins_after": sum(pins(r["need"]) if r in good else pins(r["was"]) for r in b if "was" in r)},
            "plate": {"parts": len(c), "passed": sum(r["verdict"] == "passed" for r in c), "lighter_than_part": sum(r["verdict"] == "passed" and r["chosen"]["added"] <= 1 for r in c), "within_volume": sum(r["verdict"] == "passed" and r["chosen"]["added"] <= lim for r in c), "rows": [{"id": r["id"], "verdict": r["verdict"], "advice": advice(r), "seconds": r["seconds"], **({"added": r["chosen"]["added"], "lugs": len(r["chosen"]["boxes"]), "thick_mm": r["chosen"].get("thick_mm"), "s_star": r["method"]["s_star"], "root_mpa": max(r["chosen"]["root"]["stress_mpa"]), "top_tool_mm": r["chosen"]["access"]["top_tool_mm"], "top_open": r["chosen"]["access"]["top_open"], "plate_mm": r["method"]["plate"]["size_mm"], "new": r["need"]["n"]} if r["verdict"] == "passed" else {"why": why_not(r)})} for r in c]},
            "rows": [{"id": r["id"], "change": r["change"], "verdict": r["verdict"], **({"s_star": r["method"]["s_star"]} if r["verdict"] == "passed" else {}), **({"added": r["chosen"]["added"], "thread": r["chosen"]["thread"]} if "chosen" in r else {}),
                      **({"new": r["need"]["n"], "holes": r["need"]["holes"]} if "need" in r else {}), "advice": advice(r), "seconds": r["seconds"]} for r in [*a, *b]]}


def main() -> int:
    if sys.argv[1:2] and sys.argv[1] in ("lugs", "heads", "holes", "plate", "plate-heads"):
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            out = HOME / "parts" / f"{pid}-{sys.argv[1].partition('-')[0]}.json"
            if out.exists():
                continue
            try:
                r = holes(pid, step) if sys.argv[1] == "holes" else plated(pid, step, sys.argv[1] == "plate-heads") if sys.argv[1].startswith("plate") else lugs(pid, step, sys.argv[1] == "heads")
            except Exception as e:                                     # noqa: BLE001  一件出错不停下别的，照实记
                r = {"format": "fixture-design/1", "id": pid, "change": sys.argv[1], "verdict": "failed", "tried": [], "error": f"{type(e).__name__}：{e}", "seconds": 0.0}
            I._write(out, r)
            print(pid, sys.argv[1], r["verdict"], r.get("chosen", {}).get("thread"), "加料", r.get("chosen", {}).get("added"), "s*", r.get("method", {}).get("s_star"), "新做", r.get("need", {}).get("n"), "打孔", r.get("need", {}).get("holes"),
                  "格上", r.get("method", {}).get("on_grid"), r.get("plan"), r.get("error") or [(t["thread"], t["outcome"], (t.get("why") or [""])[0][:60]) for t in r.get("tried", [])], round(r["seconds"]), flush=True)
        return 0
    if sys.argv[1:2] == ["recheck"]:
        I._write(HOME / "recheck-s32.json", d := recheck(Path(sys.argv[2])))
        print({k: v for k, v in d.items() if k != "rows"})
        return 0
    d = summary()
    I._write(HOME / "summary.json", d)
    print({k: v for k, v in d.items() if k != "rows"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

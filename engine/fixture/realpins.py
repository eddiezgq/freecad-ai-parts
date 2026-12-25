"""一面两销的工序装夹（ADR-0218 S9）：主基准平面 + 圆柱销 + 菱形销，拉紧或压紧，主轴竖直或水平，辅助支承。纯函数。

由 `realpart.run` 在定位方式是一面两销时调用，共用它的取面、拼装搜索、校核和可行性六项。做法（规则通用，不针对某个零件）：
1. 主基准：定位特征的面都要是同一平面上的平面（可以几块）；支承点取在拉紧孔的位置（拉紧时），否则在最大的那块上按 3 点取；
2. 两销：照工艺孔的轴线（要与主基准面垂直），孔中心取在主基准平面上；
3. 转向：主基准面朝下，绕竖直轴取让两销连线最接近 x 轴的转角；
4. 拉紧：夹紧部位是主基准面上的螺孔——拉杆从下往上穿过支承，沿主基准面法向把零件拉向支承（作用点在孔中心）；
5. 禁区：主轴竖直照旧（做出的面朝上、往上整段）；主轴水平时面外法向一侧、孔轴线两侧整段（ADR-0218 S9 第 4 条）；
6. 拼装搜索只摆支承；两销装在自研“一面两销定位板”上（标“要做”），板的位置由销定，与元件、零件查干涉，
   板面下装在底板孔上（板下至少罩住 2 个底板孔）；
7. 辅助支承照工序数据给的点，法向取所在面的内法向，只进 F3（只推不拉）；
8. 切削工况按工步类型（面铣、镗、只给轴向力），都放进同一个装夹一起核。
"""

from __future__ import annotations

import functools
import hashlib
import itertools
import math
from collections.abc import Callable, Mapping, Sequence

from engine.fixture import assemble as A
from engine.fixture import gap as G
from engine.fixture import plan as P
from engine.fixture import realpart as R
from engine.fixture import zone2d as Z
from engine.result import FAIL, PASS, UNKNOWN, WARN, CheckResult, Finding
from engine.workholding.contacts import Contact, _perp, diamond_pin, round_pin
from engine.workholding.faces import Face, _inside, check_placement
from engine.workholding.linalg import cross, dot, norm, sub

EPS = 1e-6
PLANE_TOL_MM = 1e-3          # 几块面算同一平面：面心到平面的距离
KEEP_MM = R.KEEP_UP_MM       # 禁区沿刀具来向伸出的长度（几何约定，同立式）
AXES = ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0))
BORE_ANGLES = 8              # 镗刀转角：孔壁上取几个位置
PIN_PLATE = "MADE-PIN-PLATE"


def _r(v) -> tuple[float, float, float]:
    return tuple(round(float(x), 9) + 0.0 for x in v)


def _unit(v) -> tuple[float, float, float]:
    n = norm(v)
    return tuple(x / n for x in v)


def _on_plane(p, p0, n) -> tuple[float, float, float]:
    """点沿 n 投到过 p0、法向 n 的平面上"""
    d = dot(sub(p, p0), n)
    return tuple(p[k] - d * n[k] for k in range(3))


FEED_DIRS = 8                                      # 走刀方向“auto”时面内试的方向数（每 45° 一个）
CHAMFER_MM = 1.5                                   # 孔口倒角最多让出这么多（mm）


def _hole_center(fd: Mapping, p0, n) -> tuple[float, float, float] | None:
    """孔（内圆柱面、轴线与 n 平行）的轴线与平面的交点；不是这样的孔返回 None"""
    if fd.get("surface") != "cylinder" or fd.get("inner") is not True:
        return None
    a = _unit(fd["axis_dir"])
    if abs(abs(dot(a, n)) - 1.0) > 1e-6:
        return None
    r = float(fd.get("radius_mm") or 0.0)            # 孔要开口在这个平面上：孔面中心离平面不超过孔长的一半（孔长 = 面积 / 周长）
    half = float(fd["area_mm2"]) / (2 * math.pi * r) / 2 if r > 0 else 0.0
    # 孔口常有倒角（锥面），圆柱面从倒角下沿才开始：让出倒角的量级 min(r, 1.5 mm)（机壳上件 M10 螺孔孔口倒角 1 mm，ADR-0218 S11）；
    # 从背面钻、底厚超过它的盲孔仍不收
    if abs(dot(sub(fd["center"], p0), n)) > half + max(PLANE_TOL_MM, min(r, CHAMFER_MM)):
        return None
    return _on_plane(fd["axis_point"], p0, n)


def _merge_cyl(fds: Sequence[Mapping]) -> dict | None:
    """同一段孔被切成几块圆柱面（很多 CAD 导出的孔是两个半圆柱）：同轴同半径的合成一个面摘要（面积相加、面心取轴上的面积加权），
    不是同一段孔返回 None（ADR-0256 T3）"""
    if not fds or any(f.get("surface") != "cylinder" or f.get("inner") is not True for f in fds):
        return None
    a0, p0_, r0 = _unit(fds[0]["axis_dir"]), tuple(map(float, fds[0]["axis_point"])), float(fds[0]["radius_mm"])
    for f in fds[1:]:
        if abs(abs(dot(_unit(f["axis_dir"]), a0)) - 1.0) > 1e-6 or abs(float(f["radius_mm"]) - r0) > 1e-6 or \
                norm(cross(sub(tuple(map(float, f["axis_point"])), p0_), a0)) > 1e-3:
            return None
    area = sum(float(f["area_mm2"]) for f in fds)
    c = tuple(sum(_on_axis(f)[k] * float(f["area_mm2"]) for f in fds) / area for k in range(3))
    return {"surface": "cylinder", "inner": True, "axis_dir": list(a0), "axis_point": list(p0_), "radius_mm": r0,
            "area_mm2": area, "center": list(c)}


def _on_axis(fd: Mapping) -> tuple[float, float, float]:
    """圆柱面的面心投到轴线上（不是整圈的孔面，面心不在轴线上）"""
    a = _unit(fd["axis_dir"])
    ap = tuple(map(float, fd["axis_point"]))
    t = dot(sub(fd["center"], ap), a)
    return tuple(ap[k] + t * a[k] for k in range(3))


def _in_face(q, f: Face) -> bool:
    """平面上的点落在面的外轮廓里（含内孔里：拉紧孔正是面上的内孔）"""
    from engine.workholding.faces import _flat
    return _inside(_flat(f, q), [_flat(f, p) for p in f.outline])


AUX_CHANNEL_MM = 20.0      # 自动加的辅助支承从底板顶面上来要让出的竖直通道直径（ADR-0260 S5 第十三步）


def aux_under_clamps(a, by: dict, prim_ids: set, boxes, margin: float, place, forces: dict | None = None) -> tuple[list, list]:
    """压点在支承范围外时正下方自动加辅助支承（ADR-0260 S5 第十三步）。a 拼好的夹具（底板坐标）；by 零件平面（零件坐标，
    主基准在 z = 0、朝下）；boxes 零件的长方体（零件坐标）；place 零件坐标 → 底板坐标。
    逐个从上往下压的压点：xy 在支承点凸包向里缩 margin 的范围里的不管；否则在它正下方找朝下的平面（主基准面本身或比它高的朝下面、
    外轮廓盖住、不落在内孔里、在压点下面，取最高的；支承头中心离它外轮廓和内孔边至少 AUX_CHANNEL_MM / 2），从主基准平面到
    那块面的 Ø AUX_CHANNEL_MM 竖直通道不碰零件才加，往上推。承载上限取正上方那个压点的夹紧力（forces：元件 id → 压在零件上的
    力下限，自研压板有）；不知道就不加（缺数据不按承载无限算）。
    返回 ([(名, 点, 法向, 承载上限)]（底板坐标）, [Finding])"""
    from engine.workholding.faces import _flat
    rot, tx, ty, tz = a.pose
    sxy = [(p[0], p[1]) for _, p, d in a.contacts if d[2] > 0.9]   # 只要底面支承（3-2-1 的侧面挡块不算）
    out, notes = [], []
    r = AUX_CHANNEL_MM / 2
    for c in a.columns:
        if c.press is None or c.press_dir[2] > -0.9:
            continue
        name = f"{c.target}@{c.cell}"
        if Z.inside_supports(c.press[:2], sxy, margin):
            continue
        x, y = A._rot(c.press[0] - tx, c.press[1] - ty, -rot)
        z = c.press[2] - tz
        cap = next((forces[p.elem.comp_id] for p in c.parts if p.elem.comp_id in (forces or {})), None)
        if cap is None:
            notes.append(Finding(WARN, f"压点 {name} 在支承点围成的范围外，但它的夹紧力不知道（不是自研压板），"
                                       "辅助支承的承载上限定不了：没加"))
            continue
        got, why = None, None
        for u, v in [(x, y)] + [(x + d * math.cos(k * math.pi / 4), y + d * math.sin(k * math.pi / 4))
                                for d in (r / 2, r) for k in range(8)]:
            got, why_ = _aux_at(u, v, z, by, prim_ids, boxes, r, _flat)
            if got is not None:
                break
            why = why or why_                            # 报正下方那一点不行的原因
        if got is None:
            notes.append(Finding(WARN, f"压点 {name} 在支承点围成的范围外，{why}：没加辅助支承"))
            continue
        (u, v), f, how = got
        zf = f.origin[2]
        off = math.hypot(u - x, v - y)
        out.append((f"辅助支承 A{len(out) + 1}（{f.id}，压点 {name} 正下方）", place((u, v, zf)), (0.0, 0.0, 1.0), cap))
        where = f"主基准面 {f.id} 上（和定位支承同高，要可调、浮动，不当定位用）" if f.id in prim_ids else f"{f.id}（高 {zf:.4g} mm）"
        notes.append(Finding(WARN, f"压点 {name} 在支承点围成的范围外：正下方 {where}自动加辅助支承往上顶"
                                   + (f"（离压点 {off:.3g} mm，正下方那点离边不够）" if off > EPS else "")
                                   + f"，承载上限按这个压点的夹紧力 {cap:.4g} N 算（目录件型号待选；这是压板压力的下限，选型要按压板可能的最大压力，比它大）；立柱、支架没拼，"
                                   f"与别的元件碰不碰没查{how}"))
    return out, notes


def _aux_at(x, y, z, by, prim_ids, boxes, r, _flat):
    """第十三步在 (x, y) 竖着往上顶行不行：正下方朝下的面（主基准面本身，或比主基准高的朝下面；在压点 z 下面、盖住这点、
    不在内孔里，取最高的；主基准面上就是和定位支承同高的一个辅助支承，第十四步），支承头中心离它边和孔边至少 r，竖直通道不碰零件。行返回 (((x, y), 面, 说明), None)，不行 (None, 原因)"""
    below = [f for f in by.values() if f.normal[2] < -0.99 and (f.id in prim_ids or EPS < f.origin[2]) and f.origin[2] < z - EPS
             and _in_face((x, y, f.origin[2]), f)
             and not any(_inside(_flat(f, (x, y, f.origin[2])), [_flat(f, q) for q in h]) for h in f.holes)]
    if not below:
        return None, "正下方没有零件朝下的平面"
    f = max(below, key=lambda g: g.origin[2])
    zf = f.origin[2]
    if R._room(f, (x, y, zf)) < r - EPS:
        return None, f"正下方 {f.id} 在那里离边或孔边不到 {r:g} mm，Ø{2 * r:g} mm 的支承头顶不实"
    how = ""
    if any(b.lo[0] < x + r and x - r < b.hi[0] and b.lo[1] < y + r and y - r < b.hi[1] and b.lo[2] < zf - EPS and EPS < b.hi[2]
           for b in boxes):
        # 外包长方体只多不少、挡着不等于真挡着：按零件的水平面再查——通道中心和四周 5 个点的竖线上，主基准平面到这块面之间
        # 没有别的水平面（朝上、朝下都算，零件的筋、凸台都有上下端面）才算通
        pts = [(x, y), (x + r, y), (x - r, y), (x, y + r), (x, y - r)]
        if any(g.id != f.id and abs(g.normal[2]) > 0.99 and -EPS <= g.origin[2] < zf - EPS and _in_face((u, v, g.origin[2]), g)
               for g in by.values() for u, v in pts):
            return None, f"正下方 {f.id}（高 {zf:.4g} mm）下面有零件挡着，Ø{2 * r:g} mm 的立柱上不去"
        how = ("；立柱通道按零件的平面查过（中心和四周 5 条竖线上没有别的水平面；外包长方体挡着，它只多不少），"
               "曲面、斜面和落在竖线之间的窄筋、小凸台没查，装不装得上要人看")
    return ((x, y), f, how), None


def _home(q, prim) -> str:
    """支承点所在的那块主基准面（ADR-0260 S5 第九步）：落在哪块面里算哪块；取整、余量为 0 的边界点哪块都没判进时，
    取离它最近的那块（点到外轮廓、内孔的距离最小），不一律算到最大那块"""
    inside = [f for f in prim if _in_face(q, f)]
    return (inside[0] if inside else min(prim, key=lambda f: R._room(f, q))).id


def _rotation(n1, d) -> tuple | None:
    """主基准外法向 n1 转到 −z；两销连线 d 转到最接近 ±x"""
    best = None
    for a in AXES:
        if abs(dot(a, n1)) > EPS:
            continue
        n2 = _r(cross(n1, a))
        for s in (1.0, -1.0):
            m = P._orientation(n1, tuple(s * x + 0.0 for x in n2))
            if m is None:
                continue
            k = abs(P._apply(m, d)[0]) / max(norm(d), EPS)
            if best is None or k > best[0] + EPS:
                best = (k, m)
    return best[1] if best else None


def keepouts(made: Mapping[int, str], geom: R.Geometry, m, T: Callable, job: R.Job, by: Mapping[str, Face]):
    """做出的面、孔 → 元件不许进的禁区（转完的零件坐标）与说明。主轴竖直（或没写）：只有朝上的才够得着，禁区往上整段
    （同 realpart）；主轴水平（B 轴转台）：面外法向任一方向都够得着——朝下、朝上的要用直角铣头，写进说明；
    平面的禁区在面外法向一侧，孔的禁区在轴线两侧，截面外扩刀具半径"""
    keep: list[A.Box] = []
    notes: list[str] = []
    horiz = job.spindle == "horizontal"
    for i, ref in sorted(made.items()):
        f = by.get(f"F{i}")
        fd = geom.faces[i]
        r = job.tool_radius_mm.get(ref)
        if r is None:
            notes.append(f"做出的面 F{i}（{ref}）的刀具半径没给：禁区没往外扩")
            r = 0.0
        if f is not None:
            n = f.normal
            ax = max(range(3), key=lambda k: abs(n[k]))
            if abs(abs(n[ax]) - 1.0) > 1e-6:
                notes.append(f"做出的面 F{i}（{ref}）转完不朝坐标轴方向：禁区没设（这一版只按坐标轴方向设）")
                continue
            if not horiz and n[2] < 1.0 - EPS:
                notes.append(f"做出的面 F{i}（{ref}）转完朝 {R._dir(n)}：立式加工中心主轴竖直，够不着")
                continue
            if horiz and ax == 2:
                notes.append(f"做出的面 F{i}（{ref}）转完朝 {R._dir(n)}：卧式加工中心要用直角铣头")
            lo = [min(q[k] for q in f.outline) - r for k in range(3)]
            hi = [max(q[k] for q in f.outline) + r for k in range(3)]
            at = f.origin[ax]
            lo[ax], hi[ax] = (at, at + KEEP_MM) if n[ax] > 0 else (at - KEEP_MM, at)
            keep.append(A.Box(tuple(lo), tuple(hi)))
        elif fd.get("axis_dir"):
            a = P._apply(m, fd["axis_dir"])
            ax = max(range(3), key=lambda k: abs(a[k]))
            if abs(abs(a[ax]) - 1.0) > 1e-6:
                notes.append(f"做出的孔 F{i}（{ref}）轴线转完不沿坐标轴：禁区没设")
                continue
            if not horiz and ax != 2:
                notes.append(f"做出的孔 F{i}（{ref}）轴线转完是水平的：立式加工中心主轴竖直，够不着")
                continue
            if horiz and ax == 2:
                notes.append(f"做出的孔 F{i}（{ref}）轴线竖直：卧式加工中心要用直角铣头")
            c = T(fd["axis_point"])
            w = float(fd.get("radius_mm") or 0.0) + r
            lo = [c[k] - w for k in range(3)]
            hi = [c[k] + w for k in range(3)]
            lo[ax], hi[ax] = c[ax] - KEEP_MM, c[ax] + KEEP_MM
            if not horiz:                                   # 立式：刀从上面来，孔下方不设（从孔面中心往上）
                lo[ax] = T(fd["center"])[2]
            keep.append(A.Box(tuple(lo), tuple(hi)))
    return keep, notes


def below(made: Mapping[int, str], geom: R.Geometry, m, T: Callable, job: R.Job, a: A.Assembly, boxes) -> list[str]:
    """主轴水平、孔轴线竖直（直角铣头从下方加工）时，孔下方到底板顶面还有多少空间：零件在孔轴线上最低的外包长方体底面
    离底板顶面的高度。直角铣头和刀具要多大空间没有数据，只报数，由人核（ADR-0218 S9）"""
    if job.spindle != "horizontal" or a.pose is None:
        return []
    tz = a.pose[3]
    out = []
    for i, ref in sorted(made.items()):
        fd = geom.faces[i]
        if fd.get("surface") != "cylinder":
            continue
        ax = P._apply(m, fd["axis_dir"])
        if abs(abs(ax[2]) - 1.0) > 1e-6:
            continue
        c = T(fd["axis_point"])
        r = float(fd.get("radius_mm") or 0.0)
        low = [b.lo[2] for b in boxes if b.lo[0] <= c[0] + r and c[0] - r <= b.hi[0] and b.lo[1] <= c[1] + r and c[1] - r <= b.hi[1]]
        if low:
            out.append(f"从下方加工 F{i}（{ref}，直角铣头）：孔下方到底板顶面 {min(low) + tz:.4g} mm，直角铣头和刀具装不装得下要人核"
                       "（这一版没有直角铣头的尺寸数据）")
    return out


def _edge_dir(fd: Mapping, n) -> tuple:
    """加工面最长的一条直边的方向（投到面内）；面没有轮廓时退到与法向垂直的任意方向"""
    pts = fd.get("outline") or []
    best, d = 0.0, None
    for a, b in zip(pts, pts[1:] + pts[:1]):
        e = sub(tuple(b), tuple(a))
        e = tuple(e[k] - dot(e, n) * n[k] for k in range(3))
        L = math.sqrt(dot(e, e))
        if L > best:
            best, d = L, e
    return _unit(d) if d is not None and best > 1e-6 else _perp(n)


def cut_cases(cuts: Sequence[R.Cut], a: A.Assembly, faces_of: Callable, geom: R.Geometry, m, T: Callable,
              by: Mapping[str, Face], auto: dict | None = None) -> tuple[list, list[str]]:
    """按工步类型生成 F3 载荷工况（底板坐标）。返回 (工况, 说明)；auto 给了 dict 就填走刀方向待选
    {工步名: {“走刀k”: (零件坐标方向, [工况名])}}（ADR-0218 S12）"""
    from engine.workholding.clamping import Load, LoadCase
    from engine.workholding.cutting import milling_cases
    rot, tx, ty, tz = a.pose
    place = lambda p: A._pose_point(p, rot, (tx, ty, tz))
    turn = lambda d: A._pose_dir(d, rot)
    out, notes = [], []
    auto = {} if auto is None else auto
    for c in cuts:
        idx = [i for ref in c.features for i in faces_of(ref)]
        if not idx:
            notes.append(f"{c.name}：特征 {'、'.join(c.features)} 在模型上没找到面，没加工况")
            continue
        if c.kind == "mill":
            for i in idx:
                f = by.get(f"F{i}")
                if f is None:
                    continue
                spots = [*f.outline[:: max(1, len(f.outline) // 4)][:4]]
                spots.append(tuple(sum(q[k] for q in f.outline) / len(f.outline) for k in range(3)))
                feeds = [(None, "", None)]
                if isinstance(c.feed, str) and c.feed != "auto":
                    raise ValueError(f"{c.name}：走刀方向只能是向量或 \"auto\"：{c.feed!r}")
                if c.feed == "auto":                                # 面内 8 个走刀方向都算，F3 后挑最小 s* 最大的（ADR-0218 S12）
                    n0 = tuple(geom.faces[idx[0]]["normal"])
                    if any(dot(tuple(geom.faces[j]["normal"]), n0) < 1 - 1e-9 for j in idx):
                        raise ValueError(f"{c.name}：走刀方向“auto”要求这一工步的加工面法向相同（各面共用一套走刀方向）")
                    npart = n0
                    u0 = _edge_dir(geom.faces[idx[0]], npart)       # 第一个方向沿加工面最长的一条直边，其余每 45° 一个
                    v0 = cross(npart, u0)
                    feeds = []
                    for j in range(FEED_DIRS):
                        th = 2 * math.pi * j / FEED_DIRS
                        dp = tuple(math.cos(th) * u0[k] + math.sin(th) * v0[k] for k in range(3))
                        feeds.append((turn(P._apply(m, dp)), f" 走刀{j + 1}", dp))
                elif c.feed is not None:
                    feeds = [(turn(P._apply(m, _unit(c.feed))), "", None)]
                for fdir, tag, dp in feeds:
                    for k, q in enumerate(spots):
                        cs, miss = milling_cases(c.fc_n, place(q), turn(f.normal), c.d_mm, c.radial_ratio, c.axial_ratio,
                                                 name=f"{c.name}{tag} F{i} 位置 {k + 1}", spindle=c.spindle, feed=fdir,
                                                 axial_sign=c.axial_sign)
                        out += cs
                        notes += [f"{c.name}：缺{x}" for x in miss]
                        if dp is not None:
                            auto.setdefault(c.name, {}).setdefault(tag.strip(), (dp, []))[1].extend(x.name for x in cs)
        elif c.kind == "bore":
            bores = [(i, geom.faces[i]) for i in idx if geom.faces[i].get("surface") == "cylinder"]
            if not bores:
                notes.append(f"{c.name}：没有圆柱孔面")
                continue
            ff = (c.axial_ratio or 0.0) * c.fc_n * c.edges      # 每个孔一把刀，每把刀的进给力都取满
            ref = _unit(turn(P._apply(m, bores[0][1]["axis_dir"])))   # 同一根镗杆：各孔轴向统一到同一朝向
            for sgn, rot_ in ((1.0, 1.0), (-1.0, 1.0), (1.0, -1.0), (-1.0, -1.0)):   # 进给正反 × 转向正反（模型轴向的符号是任意的）
                if not ff and sgn < 0:
                    continue
                for j in range(BORE_ANGLES):
                    th = 2 * math.pi * j / BORE_ANGLES
                    loads = []
                    for i, fd in bores:
                        ax = _unit(turn(P._apply(m, fd["axis_dir"])))
                        if dot(ax, ref) < 0:
                            ax = tuple(-x for x in ax)
                        cen = place(T(_on_axis(fd)))
                        u = _perp(ax)
                        v = cross(ax, u)
                        rr = float(fd["radius_mm"])
                        for e in range(c.edges):                    # 各刃均布：径向力抵消，主切削力成力偶
                            ph = th + 2 * math.pi * e / c.edges
                            rad = tuple(math.cos(ph) * u[k] + math.sin(ph) * v[k] for k in range(3))
                            tan = tuple(rot_ * x for x in cross(ax, rad))
                            p = tuple(cen[k] + rr * rad[k] for k in range(3))
                            fr = c.radial_ratio or 0.0          # 径向力指向孔心外的刀（推零件向外）：多刃均布时合起来抵消
                            loads.append(Load(f"F{i} 刃 {e + 1}", tuple(c.fc_n * (tan[k] + fr * rad[k]) for k in range(3)), p))
                        if ff:
                            loads.append(Load(f"F{i} 进给力", tuple(sgn * ff * x for x in ax), cen))
                    out.append(LoadCase(f"{c.name} 转角 {j * 360 // BORE_ANGLES}° 进给{'正' if sgn > 0 else '反'}向"
                                        f" 转向{'正' if rot_ > 0 else '反'}", tuple(loads)))
        elif c.kind == "axial":
            if c.direction is None:
                notes.append(f"{c.name}：没给轴向力方向，没加工况")
                continue
            d = _unit(turn(P._apply(m, c.direction)))
            for i in idx:
                fd = geom.faces[i]
                p = place(T(_on_axis(fd) if fd.get("surface") == "cylinder" else fd["center"]))
                out.append(LoadCase(f"{c.name} F{i}", (Load(f"F{i} 轴向力", tuple(c.fc_n * x for x in d), p),)))
        else:
            raise ValueError(f"切削工况类型只能是 mill、bore、axial：{c.kind!r}")
    return out, notes


def _plate_holes(plate: A.Plate, pose_box: A.Box) -> list[tuple[int, int]]:
    out = []
    for i in range(plate.nx):
        for j in range(plate.ny):
            x, y = plate.hole(i, j)
            if pose_box.lo[0] + EPS < x < pose_box.hi[0] - EPS and pose_box.lo[1] + EPS < y < pose_box.hi[1] - EPS:
                out.append((i, j))
    return out


def _minus(lo, hi, cuts) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """长方形 (lo, hi) 减去几个长方形缺口 → 剩下的分成几块长方形（按缺口边线切格子，同一行相邻的格子合并）"""
    xs = sorted({lo[0], hi[0], *(min(max(v, lo[0]), hi[0]) for c in cuts for v in (c[0][0], c[1][0]))})
    ys = sorted({lo[1], hi[1], *(min(max(v, lo[1]), hi[1]) for c in cuts for v in (c[0][1], c[1][1]))})
    out = []
    for y0, y1 in itertools.pairwise(ys):
        if y1 - y0 < EPS:
            continue
        run = None
        for x0, x1 in itertools.pairwise(xs):
            if x1 - x0 < EPS:
                continue
            m = ((x0 + x1) / 2, (y0 + y1) / 2)
            cut = any(c[0][0] < m[0] < c[1][0] and c[0][1] < m[1] < c[1][1] for c in cuts)
            if cut:
                if run:
                    out.append(run)
                run = None
            else:
                run = ((run[0][0], y0), (x1, y1)) if run else ((x0, y0), (x1, y1))
        if run:
            out.append(run)
    return out


def _connected(rects) -> bool:
    """几块长方形连成一片（边贴边，重叠长度大于 0）"""
    if not rects:
        return False
    seen, todo = {0}, [0]
    while todo:
        i = todo.pop()
        a = rects[i]
        for j, b in enumerate(rects):
            if j in seen:
                continue
            ox = min(a[1][0], b[1][0]) - max(a[0][0], b[0][0])
            oy = min(a[1][1], b[1][1]) - max(a[0][1], b[0][1])
            if (ox > EPS and oy > -EPS) or (oy > EPS and ox > -EPS):
                seen.add(j)
                todo.append(j)
    return len(seen) == len(rects)


def pin_plate(a: A.Assembly, plates: Sequence[Mapping], pins_xy, z_bottom: float, d_pin: float,
              pp: Mapping, pads: Sequence = (), notches: Sequence = ()) -> tuple[dict | None, list[A.Box], str]:
    """一面两销定位板（自研设计件）：按两销位置开孔，板面比零件底面低 gap_mm，板外沿离销心 margin_mm；
    板下至少罩住 2 个底板孔（不够就往最近的孔扩）。notches：板上开的通透让位缺口 [((x0, y0), (x1, y1))]（底板坐标，ADR-0260 S5：
    压紧件柱落在板里时给它让位）——缺口里不许有销、支承垫，剩下的板要连成一片，缺口里的底板孔不算罩住。pads：并进板里的支承 [(点名, 原来那根元件柱占的长方形 (lo, hi), 支承点 xy)]——
    板扩到罩住它们，支承点上做高 gap_mm 的支承垫（ADR-0218 S9：定位板碰支承时合成一块定位支承板）。
    返回 (元件字典, 包络 [板（有缺口时几块）…, 两个销], 说明)；放不下时元件为 None"""
    pc = next(p for p in plates if p["id"] == a.plate)
    plate = A.plate_info(pc)
    mg, gap, eng = float(pp["margin_mm"]), float(pp["gap_mm"]), float(pp["engage_mm"])
    top = z_bottom - gap
    if top <= 0:
        return None, [], f"零件底面离底板只有 {z_bottom:.4g} mm，减去板面间隙 {gap:g} mm 放不下定位板"
    xs, ys = [p[0] for p in pins_xy], [p[1] for p in pins_xy]
    lo, hi = [min(xs) - mg, min(ys) - mg], [max(xs) + mg, max(ys) + mg]
    for _, (rl, rh), q in pads:                         # 罩住原来的元件柱和支承点（垫子四周留 margin 的一半）
        lo = [min(lo[0], rl[0], q[0] - mg / 2), min(lo[1], rl[1], q[1] - mg / 2)]
        hi = [max(hi[0], rh[0], q[0] + mg / 2), max(hi[1], rh[1], q[1] + mg / 2)]
    holes = _plate_holes(plate, A.Box((lo[0], lo[1], 0), (hi[0], hi[1], top)))
    if len(holes) < 2:                                          # 往最近的底板孔扩，直到罩住 2 个（孔边再留 margin 的一半）
        c = ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2)
        cells = sorted(((i, j) for i in range(plate.nx) for j in range(plate.ny)), key=lambda ij: math.dist(plate.hole(*ij), c))
        for ij in cells[:2]:
            x, y = plate.hole(*ij)
            lo = [min(lo[0], x - mg / 2), min(lo[1], y - mg / 2)]
            hi = [max(hi[0], x + mg / 2), max(hi[1], y + mg / 2)]
        holes = _plate_holes(plate, A.Box((lo[0], lo[1], 0), (hi[0], hi[1], top)))
    if not A._on_plate(plate, A.Box((lo[0], lo[1], 0.0), (hi[0], hi[1], top))):
        return None, [], f"定位板（{lo[0]:.4g}…{hi[0]:.4g} × {lo[1]:.4g}…{hi[1]:.4g}，底板坐标）伸出底板外"
    if not all(lo[0] < q[0] < hi[0] and lo[1] < q[1] < hi[1] for _, _, q in pads):
        return None, [], "支承点落到板外"
    cuts = [((max(c[0][0], lo[0]), max(c[0][1], lo[1])), (min(c[1][0], hi[0]), min(c[1][1], hi[1]))) for c in notches]
    cuts = [c for c in cuts if c[1][0] - c[0][0] > EPS and c[1][1] - c[0][1] > EPS]
    rects = _minus(lo, hi, cuts) if cuts else [(tuple(lo), tuple(hi))]
    if cuts:
        keep_out = [((x - d_pin / 2 - mg / 2, y - d_pin / 2 - mg / 2), (x + d_pin / 2 + mg / 2, y + d_pin / 2 + mg / 2)) for x, y in pins_xy]
        keep_out += [((q[0] - mg / 2, q[1] - mg / 2), (q[0] + mg / 2, q[1] + mg / 2)) for _, _, q in pads]
        if any(min(k[1][0], c[1][0]) > max(k[0][0], c[0][0]) and min(k[1][1], c[1][1]) > max(k[0][1], c[0][1]) for k in keep_out for c in cuts):
            return None, [], "让位缺口要切到销或支承垫（四周各留板外沿余量的一半），开不了"
        if not _connected(rects):
            return None, [], "开了让位缺口以后定位板断成几块，开不了"
        holes = [h for h in holes if not any(c[0][0] - EPS <= plate.hole(*h)[0] <= c[1][0] + EPS
                                              and c[0][1] - EPS <= plate.hole(*h)[1] <= c[1][1] + EPS for c in cuts)]
    bodies = [A.Box((r[0][0], r[0][1], 0.0), (r[1][0], r[1][1], top)) for r in rects]
    pins = [A.Box((x - d_pin / 2, y - d_pin / 2, top), (x + d_pin / 2, y + d_pin / 2, z_bottom + eng)) for x, y in pins_xy]
    L, W = hi[0] - lo[0], hi[1] - lo[1]
    key = hashlib.sha256(f"{L:.3f}|{W:.3f}|{top:.3f}|{pins_xy}".encode()).hexdigest()[:8]
    comp = {"id": f"{PIN_PLATE}-{key}", "name": f"一面两销定位板 {L:.0f}×{W:.0f}×{top:.0f}（自研设计件）",
            "params": {"element_kind": {"value": "locating_plate"},
                       "length_mm": {"value": round(L, 3)}, "width_mm": {"value": round(W, 3)}, "height_mm": {"value": round(top, 3)},
                       "pin_diameter_mm": {"value": d_pin},
                       "pins_xy_mm": {"value": [[round(x - lo[0], 3), round(y - lo[1], 3)] for x, y in pins_xy]},
                       "mount_holes": {"value": [list(h) for h in holes]}}}
    if pads:
        comp["name"] = f"一面两销定位支承板 {L:.0f}×{W:.0f}×{top:.0f}（自研设计件，带 {len(pads)} 个支承垫）"
        comp["params"]["pads_xy_mm"] = {"value": [[round(q[0] - lo[0], 3), round(q[1] - lo[1], 3)] for _, _, q in pads]}
        comp["params"]["pad_height_mm"] = {"value": gap}
    if cuts:
        comp["name"] = comp["name"].replace("）", f"，开 {len(cuts)} 个让位缺口）", 1)
        comp["params"]["notches_xy_mm"] = {"value": [[round(c[0][0] - lo[0], 3), round(c[0][1] - lo[1], 3),
                                                       round(c[1][0] - lo[0], 3), round(c[1][1] - lo[1], 3)] for c in cuts]}
    what = "一面两销定位支承板" if pads else "一面两销定位板"
    why = (f"{what} {L:.0f}×{W:.0f}×{top:.0f} mm：两销 Ø{d_pin:g}（圆柱销、菱形销按孔配做）相距 {math.dist(*pins_xy):.4g} mm，"
           f"板面比零件底面低 {gap:g} mm，销伸进孔 {eng:g} mm；板下罩住底板孔 {len(holes)} 个"
           + (f"；支承 {'、'.join(n for n, _, _ in pads)} 改成板上的支承垫（高 {gap:g} mm，原来的元件柱去掉）" if pads else "")
           + (f"；给压紧件柱开通透让位缺口 {len(cuts)} 个（柱的占地四周各让出板外沿余量的一半，缺口里的底板孔不算）" if cuts else "")
           + ("" if len(holes) >= 2 else "（不够 2 个，固定不住）"))
    if len(holes) < 2:
        return None, [], why
    return comp, [*bodies, *pins], why


def _clash(boxes: Sequence[A.Box], cols: Sequence[A.Column], part: Sequence[A.Box], extra=None) -> tuple[list[A.Column], bool]:
    """(碰到的元件柱, 板体碰不碰零件)；boxes 是 pin_plate 的包络：板（一块或几块）在前，最后两个是销；
    extra(柱) 给柱子包络以外还要查的长方体（自研压板的后端）"""
    hit = [c for c in cols if any(A._overlap(b, x) for b in boxes
                                  for x in [*(y for p in c.parts for y in p.solid()), *(extra(c) if extra else ())])]
    return hit, any(A._overlap(b, x) for b in boxes[:-2] for x in part)


def _posed(p, rot, t):
    return A._pose_point(p, rot, t)


def _heels(designed) -> dict[str, tuple]:
    """自研压板后端的阶梯脚、等高支承（元件坐标）→ Problem.extra_solids，拼装时一起查碰撞（ADR-0260 S5）"""
    return {cid: tuple(b for b in (sm.foot, sm.riser_box, *sm.tops) if b is not None) for cid, sm in designed}


def _heel_solids(c: A.Column, designed) -> list[A.Box]:
    """自研压板柱的后端（阶梯脚、等高支承，StrapMade.foot、riser_box，元件坐标）→ 底板坐标的长方体。
    拼装器的压紧件包络只有螺钉处立柱 + 压臂，后端不在里面；定位板和它查碰撞时补上（ADR-0260 S5）"""
    sm = dict(designed).get(c.parts[-1].elem.comp_id) if c.parts else None
    if sm is None:
        return []
    top = c.parts[-1]
    out = []
    for bx in (sm.foot, sm.riser_box, *sm.tops):
        if bx is None:
            continue
        (x0, y0, z0), (x1, y1, z1) = bx
        pts = [A._rot(x, y, top.rot) for x in (x0, x1) for y in (y0, y1)]
        o = top.origin
        out.append(A.Box((min(p[0] for p in pts) + o[0], min(p[1] for p in pts) + o[1], o[2] + z0),
                         (max(p[0] for p in pts) + o[0], max(p[1] for p in pts) + o[1], o[2] + z1)))
    return out


def _footprint(c: A.Column) -> tuple[tuple[float, float], tuple[float, float]]:
    bs = [x for p in c.parts for x in p.solid()]
    return (min(b.lo[0] for b in bs), min(b.lo[1] for b in bs)), (max(b.hi[0] for b in bs), max(b.hi[1] for b in bs))



STRAP_REACH_TRY_MM = 60   # 自研压板伸出量最多加长多少再试（设计选择：再长压板弯曲就要加厚、紧固件变长，交给族规则去判）


def design_straps(needs, zones, plate_json: Mapping, pool: Mapping, res: R.Result, st: CheckResult,
                  extra_reach_mm: float = 0.0, k_min: int = 1, force_need_n: float | None = None,
                  series: bool | str | frozenset = False) -> dict[str, dict]:
    """库存压板够不着时，按自研压板族（clamp_strap_heel，ADR-0260 S4）给每个压紧区生成一件（ADR-0260 S5）。
    两个区要的高度、伸出一样时生成同一件（id 相同），只记一次；件数由调用方按所有区点数备。返回 {id: 元件}，生成的记进 res.designed"""
    from engine.fixture import family as F
    zmap = {z.name: z for z in zones}
    made: dict[str, dict] = {}
    for nd in needs:
        z = zmap[nd.zone]
        sm = F.strap_for(nd.height_mm, nd.reach_mm + extra_reach_mm, plate_json, pool, force_need_n, k_min=k_min, series=series)
        if sm.comp is None:
            st.findings.append(Finding(UNKNOWN, f"{nd.zone}：库存压板够不着，自研压板族也生成不了：{sm.why}"))
            continue
        if sm.comp["id"] in made:
            continue
        made[sm.comp["id"]] = sm.comp
        res.designed.append((sm.comp["id"], sm))
        back = " + ".join([*([f"{'平顶垫块' if sm.setting else '等高支承'} {sm.riser['id'].rsplit('.', 1)[-1]}（要做）"] if sm.riser else []),
                           *([f"支承钉 {sm.pad}"] if sm.pad else [])]) or "调高螺钉直接顶底板"
        fast = f"；{sm.fastener.text}" if sm.fastener is not None and getattr(sm.fastener, "text", None) else ""
        st.findings.append(Finding(WARN, f"{nd.zone}：库存压板够不着，按自研压板族生成 {sm.comp['id'].rsplit('.', 1)[-1]}"
                                         f"（要做，{z.count} 件；后端 {back}{fast}）：{sm.why}"))
    return made

def strap_design(plates, prob: A.Problem, loc: A.Assembly, needs, zones, stock, comps, candidates, res: R.Result,
                 st: CheckResult, force_need_n: float | None = None, series: bool | frozenset = False) -> A.Problem | None:
    """自研压板。series：先只用系列压板拼（clamp_strap_series，ADR-0260 S16），拼得出就用；拼不出再把按需求定做的放进来一起挑。
    series 是一组外形编号时只许用这几种，拼不出就算了（改旧方案的头一遍）"""
    from dataclasses import replace
    if series is True:
        r1, s1 = replace(res, designed=[]), CheckResult(st.check)
        p = _strap_design(plates, prob, loc, needs, zones, stock, comps, candidates, r1, s1, force_need_n, "only")
        if p is not None and A.search(plates, p).status == "ok":
            res.designed.extend(r1.designed)
            st.findings.extend(s1.findings)
            return p
    return _strap_design(plates, prob, loc, needs, zones, stock, comps, candidates, res, st, force_need_n, series)


def _strap_design(plates, prob: A.Problem, loc: A.Assembly, needs, zones, stock, comps, candidates, res: R.Result,
                  st: CheckResult, force_need_n: float | None = None, series: bool | str | frozenset = False) -> A.Problem | None:
    """按自研压板族生成压板、加进库存（ADR-0260 S5）；一面两销和 3-2-1（realpart）共用。返回加了压板的拼装问题，生成不了 None。
    缺口反推的伸出量是斜向直线距离、没扣定位板盖住的孔，偏短；压紧区小时压紧点要落在“孔位 + 伸出量”上，一种伸出量常常
    只落得进一个点。先按反推的伸出量生成拼一次；拼不上再把伸出量每 5 mm 一档加长（本族 R1 按 5 mm 圆整）到 STRAP_REACH_TRY_MM、
    后端支承从第 1、2、3 个孔起（R4）的各档一起生成、一起放进库存拼一次，搜索自己挑用哪几档（各压紧点可以用不同的档）"""
    from dataclasses import replace

    from engine.fixture import family as F
    plate_json = next(p for p in plates if p["id"] == loc.plate)
    pool_all = {**dict(candidates or {}), **dict(comps)}
    n = sum(z.count for z in zones)
    trial_res, trial_st = replace(res, designed=[]), CheckResult(st.check)
    made = design_straps(needs, zones, plate_json, pool_all, trial_res, trial_st, 0.0, force_need_n=force_need_n, series=series)
    p2 = None
    if made:
        p2 = replace(prob, stock={**dict(stock), **dict.fromkeys(made, n)}, comps={**dict(comps), **made},
                     extra_solids=_heels(trial_res.designed))
        if A.search(plates, p2).status != "ok":
            more_res, more_st = replace(res, designed=[]), CheckResult(st.check)
            more: dict[str, dict] = {}
            for k_min in range(1, F.STRAP_K_MAX + 1):  # 后端从第 1–3 个孔起（R4）：两件压板的后端等高支承可以前后错开
                for extra in range(0, STRAP_REACH_TRY_MM + 1, 5):
                    more.update(design_straps(needs, zones, plate_json, pool_all, more_res, more_st, float(extra), k_min, force_need_n, series))
            if len(more) > len(made):
                p3 = replace(prob, stock={**dict(stock), **dict.fromkeys(more, n)}, comps={**dict(comps), **more},
                             extra_solids=_heels(more_res.designed))
                a3 = A.search(plates, p3)
                if a3.status == "ok":
                    used = {c for c in more if a3.bom.get(c)}
                    made = {c: v for c, v in more.items() if c in used}
                    trial_res.designed = [(c, sm) for c, sm in dict(more_res.designed).items() if c in used]     # 各档会重复生成同一件，只记一次
                    keep_f = ([f for f in trial_st.findings if f.status != WARN]      # 加长、往后数的各档生成不了的不列，只列用上的
                              + [f for f in more_st.findings if f.status == WARN and any(c.rsplit(".", 1)[-1] in f.message for c in used)])
                    trial_st = CheckResult(st.check, list({f.message: f for f in keep_f}.values()))
                    trial_st.findings.append(Finding(WARN, f"按缺口反推的伸出量拼不上（压紧点落不到孔位上），伸出量加长 0–{STRAP_REACH_TRY_MM} mm"
                                                           f"（每 5 mm 一档）、后端从第 1–{F.STRAP_K_MAX} 个孔起各生成一件一起拼，用了 {len(used)} 种"))
                    p2 = replace(prob, stock={**dict(stock), **dict.fromkeys(made, n)}, comps={**dict(comps), **made},
                                 extra_solids=_heels(trial_res.designed))
    st.findings.extend(trial_st.findings)
    if not made:
        return None
    res.designed.extend(trial_res.designed)
    return p2


def run(geom: R.Geometry, setup: Mapping, feats: Mapping, job: R.Job, plates, stock, comps, settings: P.Settings,
        cond: R.Conditions, res: R.Result, faces_of: Callable, solver: str, candidates: Mapping | None = None,
        design: bool = False) -> R.Result:
    from dataclasses import replace

    st = res.checks["结构"]
    locs = setup.get("locating", [])
    planes = [x for x in locs if x["method"] in R.PLANE_LOCATING]
    rp = [x for x in locs if x["method"] in ("round_pin", "expanding_pin")]
    dp = [x for x in locs if x["method"] in ("diamond_pin", "diamond_expanding_pin")]
    if len(planes) != 1 or planes[0].get("dof") != 3 or len(rp) != 1 or len(dp) != 1:
        st.findings.append(Finding(UNKNOWN, "一面两销要正好一个主基准平面（自由度 3）、一个圆柱销、一个菱形销"))
        return R._report(res, settings)
    pl = planes[0]
    idx = [i for ref in pl["features"] for i in faces_of(ref)]
    if not idx or any(geom.faces[i]["surface"] != "plane" or "outline" not in geom.faces[i] for i in idx):
        st.findings.append(Finding(UNKNOWN, f"主基准 {pl['id']}（{'、'.join(pl['features'])}）要是平面，模型上对上的面不全是平面"))
        return R._report(res, settings)
    prim = [R.to_face(geom.faces[i]) for i in idx]
    n, p0 = prim[0].normal, prim[0].origin
    if any(dot(f.normal, n) < 1 - 1e-6 or abs(dot(sub(f.origin, p0), n)) > PLANE_TOL_MM for f in prim):
        st.findings.append(Finding(FAIL, f"主基准 {pl['id']} 的 {len(prim)} 块面不在同一平面上"))
        return R._report(res, settings)
    res.datums.append((pl["id"], idx[0]))
    pins = []
    for x in (rp[0], dp[0]):
        hi = [i for ref in x["features"] for i in faces_of(ref)]
        fd = geom.faces[hi[0]] if len(hi) == 1 else _merge_cyl([geom.faces[i] for i in hi]) if hi else None
        c = _hole_center(fd, p0, n) if fd is not None else None
        if c is None:
            st.findings.append(Finding(FAIL, f"定位销 {x['id']}（{'、'.join(x['features'])}）要对上一个与主基准面垂直的孔"))
            return R._report(res, settings)
        pins.append((x["id"], hi[0], c, 2 * float(geom.faces[hi[0]]["radius_mm"])))
        res.datums.append((x["id"], hi[0]))
    d = sub(pins[1][2], pins[0][2])
    if norm(d) < EPS:
        st.findings.append(Finding(FAIL, "两个销孔是同一个孔"))
        return R._report(res, settings)

    # 夹紧：主基准面上的孔 → 拉紧（支承点取在孔的位置）；别的部位这一版不拼
    pulls, other = [], []
    unverified = any(c.get("thread_unverified") for c in setup.get("clamping", []))
    for c in setup.get("clamping", []):
        for ref in c.get("at", []):
            for i in faces_of(ref):
                q = _hole_center(geom.faces[i], p0, n)
                if q is not None and any(_in_face(q, f) for f in prim):
                    pulls.append((f"拉紧 F{i}", i, q))
                else:
                    other.append(f"F{i}")
    res.clamp_faces = [i for _, i, _ in pulls]
    press = [int(x[1:]) for x in other]                # 不是螺孔的夹紧部位：转好以后朝上的，压板从上往下压（ADR-0256 T3）
    margin = job.edge_margin_mm
    extra = 0
    if pulls:
        pts3 = [q for _, _, q in pulls]
        if len(pts3) < 3 and margin is not None:
            # 拉紧孔不到 3 个：在主基准面上补支承点（离边 ≥ 余量），补的点让支承三角形面积最大（ADR-0260 S5 第六步）
            cand = [R.to_3d(f, q) for f in prim for q in R.candidate_points(f, margin)]
            while len(pts3) < 3 and cand:
                def score(q):
                    if len(pts3) == 1:
                        return math.dist(q, pts3[0])
                    return norm(cross(sub(pts3[1], pts3[0]), sub(q, pts3[0])))
                best = max(cand, key=lambda q: (round(score(q), 6), -q[0], -q[1]))
                if score(best) < EPS:
                    break
                pts3.append(best)
                extra += 1
        spts = [(f"{pl['id']}.{k + 1}", q) for k, q in enumerate(pts3)]
        st.findings.append(Finding(WARN if unverified else PASS,
                                   f"拉紧：{len(pulls)} 个{'孔（按螺孔用；STEP 不带螺纹，是不是螺孔、什么规格要按图纸核）' if unverified else '螺孔'}"
                                   "在主基准面上，支承点取在孔的位置（拉杆从支承中间穿上来）"
                                         + (f"；拉紧孔不到 3 个，在主基准面上另补 {extra} 个支承点（离边 ≥ {margin:g} mm，"
                                            "支承三角形面积最大）" if extra else "")))
    else:
        if margin is None:
            st.findings.append(Finding(UNKNOWN, "定位点离面边的余量没给，取不了点"))
            return R._report(res, settings)
        big = max(prim, key=R._poly_area)
        cov = R.flat_cover(big, [g.outline for g in R._press_faces(geom, press, big.normal)])   # 支承要盖住压紧面（ADR-0260 S5 第七步）
        if len(prim) > 1:                                  # 主基准是几块共面的面（两条底脚）：三点在这些面上一起取（第九步）
            got = R.pick3_coplanar([big, *[f for f in prim if f is not big]], margin, cov, job.clamp_margin_mm or 0.0)
        else:
            got = R.pick(big, 3, margin, None, cov, job.clamp_margin_mm or 0.0)
        if got is None:
            st.findings.append(Finding(FAIL, f"主基准面 {big.id} 上放不下 3 个离边 ≥ {margin:g} mm 的点"))
            return R._report(res, settings)
        spts = [(f"{pl['id']}.{k + 1}", q) for k, q in enumerate(got)]

    # 转向、平移
    m = _rotation(_r(n), d)
    if m is None:
        st.findings.append(Finding(FAIL, "主基准面要垂直于坐标轴（拼装搜索只会底面支承）"))
        return R._report(res, settings)
    res.rotation = m
    lo, hi = geom.bbox
    corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    off = tuple(-min(P._apply(m, c)[k] for c in corners) for k in range(3))

    def T(v):
        r = P._apply(m, v)
        return tuple(round(r[k] + off[k], 9) + 0.0 for k in range(3))

    made: dict[int, str] = {}
    for stp in setup.get("steps", []):
        for p in stp.get("produces", []):
            for i in faces_of(p["feature"]):
                made[i] = p["feature"]
    res.machined = sorted(made)
    tfaces = []
    for i, f in enumerate(geom.faces):
        if f["surface"] == "plane" and "outline" in f:
            g = R.to_face(f, i in made)
            tfaces.append(Face(g.id, T(g.origin), P._apply(m, g.normal), tuple(T(q) for q in g.outline),
                               tuple(tuple(T(q) for q in h) for h in g.holes), g.machined))
    by = {f.id: f for f in tfaces}
    boxes = []
    for b in geom.boxes:
        a_, c_ = T(b.lo), T(b.hi)
        boxes.append(A.Box(tuple(min(a_[k], c_[k]) for k in range(3)), tuple(max(a_[k], c_[k]) for k in range(3))))
    zb = T(p0)[2]
    if abs(zb) > 1e-3:                                  # 零件有东西比主基准面还低：支承、销的高度要另算，这一版不拼
        st.findings.append(Finding(UNKNOWN, f"主基准面不是零件最低的面（零件还有 {zb:.3f} mm 在它下面），一面两销这一版不拼"))
        return R._report(res, settings)
    boxes = R._clip(boxes, 2, 0.0, False)
    res.points = [(nm, T(q)) for nm, q in spts]
    st.findings.append(Finding(PASS, f"一面两销：主基准 {pl['id']} = {'、'.join(f.id for f in prim)}；圆柱销 {pins[0][0]} = F{pins[0][1]}、"
                                     f"菱形销 {pins[1][0]} = F{pins[1][1]}（孔 Ø{pins[0][3]:g}、相距 {norm(d):.4g} mm）；支承点 {len(spts)} 个"))

    keep, kn = keepouts(made, geom, m, T, job, by)
    res.notes += kn
    kinds = {R._kind(c) for c in comps.values() if stock.get(c["id"], 0) > 0}
    if not kinds & {*A.RIGID, "adjustable_support", *A.PAD}:
        st.findings.append(Finding(FAIL, "元件库里没有底面支承（支承块、垫块、可调支承、支承钉）：拼不出（M3 扩充元件库）"))
        res.part_boxes, res.keepout = boxes, keep
        return R._report(res, settings)
    slide = 0.0 if pulls else job.slide_mm
    if pulls:
        lps = [A.LocPoint(nm, T(q), (0.0, 0.0, 1.0), slide) for nm, q in spts]
    else:
        # 不靠拉紧取点时支承点可以挪去对孔网，但不许挪出面：每个点最多挪到离边还剩余量（同 realpart 的 3-2-1）
        # 几块共面的面时按各点所在的那块算（第九步）
        home = {nm: _home(q, prim) for nm, q in spts}
        lps = [A.LocPoint(nm, T(q), (0.0, 0.0, 1.0), min(slide, max(0.0, (R._room(by[home[nm]], T(q)) - margin) / math.sqrt(2))))
               for nm, q in spts]
    zones = []
    if press:
        ok = []
        for i in press:
            f = by.get(f"F{i}")
            if f is None:
                st.findings.append(Finding(UNKNOWN, f"夹紧部位 F{i} 不是平面，压板压不了"))
            elif f.machined:
                st.findings.append(Finding(FAIL, f"夹紧部位 F{i} 是这次要加工的面"))
            elif abs(f.normal[2] - 1.0) > 1e-6:
                st.findings.append(Finding(FAIL, f"夹紧部位 F{i} 转完朝 {R._dir(f.normal)}，不朝上：压板从上往下压不到它"))
            else:
                ztop = max(b.hi[2] for b in boxes)
                if f.origin[2] >= ztop - geom.cover_mm - 1e-3:
                    # 压紧面是零件最高的面：外包长方体在它那里截平（同 realpart 在基准面截平），压板压上去不算碰外包多出的那层
                    boxes = R._clip(boxes, 2, f.origin[2], True)
                    ok.append(f)
                elif design:
                    # 不是最高的面（ADR-0260 S5）：按零件真实形状（各面的范围）把压紧面高度以上没有零件的地方让出来，
                    # 压板能不能从侧面伸进去交给拼装搜索查碰撞（压臂、立柱照样和截过的外包查）
                    approx: list[str] = []
                    cut, why_cut = R.open_above(geom, T, boxes, f.origin[2], approx)
                    if why_cut is None:
                        boxes = cut
                        ok.append(f)
                        st.findings += [Finding(WARN, f"夹紧部位 {f.id}：{t}") for t in approx]
                        st.findings.append(Finding(WARN, f"夹紧部位 {f.id} 不是零件最高的面（零件还有 {ztop - f.origin[2]:.4g} mm 在它上面）："
                                                         "按零件真实形状（平面外轮廓、圆柱面轴线范围）把压紧面高度以上没有零件的地方让出来，"
                                                         "压板能不能从侧面伸进去由拼装搜索查碰撞"))
                    else:
                        st.findings.append(Finding(FAIL, f"夹紧部位 {f.id} 不是零件最高的面，{why_cut}：压板伸进去会不会碰零件查不了"))
                else:
                    # 不是最高的面：外包长方体（只多不少）比真实表面高出一层，压板伸进去一定碰它，拼装搜索白搜（ADR-0256 T3 第四轮）
                    st.findings.append(Finding(FAIL, f"夹紧部位 {f.id} 不是零件最高的面（零件还有 {ztop - f.origin[2]:.4g} mm 在它上面）："
                                                     "压板伸进去会碰零件，这一版只压最高的面；要压它得按零件真实形状查干涉"))
        if ok and not kinds & set(A.CLAMPS):
            st.findings.append(Finding(FAIL, "元件库里没有压紧件（压板、快速夹钳、液压 / 气动压紧）：压紧拼不了，定位照样拼"))
        elif ok and (job.clamp_count is None or job.clamp_margin_mm is None):
            st.findings.append(Finding(UNKNOWN, "压紧点数或压紧点离边余量没给，拼不了压紧"))
        elif ok:
            counts, near = R.near_split(job, ok, T)
            for f, k in zip(ok, counts, strict=True):
                if k:
                    zones.append(A.ClampZone(f"压紧 {f.id}", tuple((q[0], q[1]) for q in f.outline), f.origin[2], k, job.clamp_margin_mm, near=near.get(f.id, ()),
                                             holes=tuple(tuple((q[0], q[1]) for q in h) for h in f.holes)))
            st.findings.append(Finding(PASS, f"压紧：压板从上往下压在 {'、'.join(f.id for f in ok)}（主基准的对面），共 {job.clamp_count} 点"))
    part = A.Part(geom.name, boxes, geom.cover_mm)
    # design：居中的位置压不上时再按压紧点对孔网挪零件（一面两销没有侧面挡块，零件位置只受支承限制，ADR-0260 S5）
    prob = A.Problem(part, lps, zones, dict(stock), dict(comps), keepout=keep, solver=solver, zone_fit=design, strap_tip=design)
    pads_on_board = False
    if zones:
        # 压紧（ADR-0256 T3 第四轮）：先只拼定位（快），在它的位姿上算每个压紧区要多高、伸多远的压板；
        # 库存里没有一种够得着就不进压紧搜索（压不上时搜索要把位置都试完才认输，慢），直接报缺口和目录里够得着的
        loc = A.search(plates, replace(prob, zones=[]))
        if loc.status != "ok" and design and job.slide_mm > 0:
            # 库里的支承落不到支承点上（孔网对不上、顶面盖不住）：支承在面内挪着拼，只为定底板、位姿和高度，拼上后支承全部做成
            # 定位板上的支承垫（要做）——一面两销本来就有一块要做的定位板（同 ADR-0218 S9 的做法，ADR-0260 S5 扩到不拉紧的一面两销）
            slid = [replace(p, slide_mm=job.slide_mm) for p in lps]
            loc2 = A.search(plates, replace(prob, points=slid, zones=[]))
            if loc2.status == "ok":
                stuck = "；".join(f"{k}：{v}" for k, v in loc.stuck.items())
                st.findings.append(Finding(WARN, f"库里的支承落不到支承点上（{stuck}）：支承全部改成定位板上的支承垫（要做）"))
                prob, loc, pads_on_board = replace(prob, points=slid), loc2, True
        if loc.status != "ok" and design:
            st.findings.append(Finding(FAIL, "只拼定位也拼不上：" + "；".join(f"{k}：{v}" for k, v in loc.stuck.items())))
        if loc.status == "ok":
            pinfo = A.plate_info(next(p for p in plates if p["id"] == loc.plate))
            needs = G.press_needs(loc, pinfo, zones, part)
            if design:
                # 压紧按只拼定位定下的零件高度拼（ADR-0260 S5）：不再换高度把位置都试一遍（压不上时白搜很慢）；
                # 底板照旧从小到大试（大零件的压紧件要底板在零件外面留出孔）
                prob = replace(prob, heights=(loc.pose[3],))
            fit = G.straps_that_fit(needs, pinfo, prob)
            for nd in needs:
                st.findings.append(Finding(PASS if any(nd.zone in z for z in fit.values()) else UNKNOWN,
                                           f"{nd.zone}：压紧点离底板面 {nd.height_mm:.4g} mm，压板螺栓离压紧点至少 "
                                           + (f"{nd.reach_mm:.4g} mm" if nd.reach_mm is not None else "——底板上零件外面没有空孔")))
            if not fit and design:
                # 库存里没有够得着的压板：按自研压板族（clamp_strap_heel，ADR-0260 S4）给每个压紧区生成一件再拼（ADR-0260 S5）
                p2 = strap_design(plates, prob, loc, needs, zones, stock, comps, candidates, res, st, job.strap_force_n, job.strap_series)
                if p2 is not None:
                    prob, fit = p2, G.straps_that_fit(needs, pinfo, p2)
            if not fit:
                pool = {c: v for c, v in (candidates or {}).items() if c not in stock}
                cat = G.straps_that_fit(needs, pinfo, replace(prob, stock={**dict(stock), **{c: 4 for c in pool}},
                                                              comps={**dict(comps), **pool})) if pool else {}
                cat = {c: z for c, z in cat.items() if c in pool}
                st.findings.append(Finding(FAIL, "库存里的压板（连同能垫在下面的支承）没有一种够得着（压紧高度、伸出量），压紧没拼、定位照样拼出来了"
                                           + (f"；目录里够得着的：{'、'.join(c.rsplit('.', 1)[-1] for c in cat)}" if cat else
                                              "；公开库目录里也没有，要补件（按需要的高度、伸出量设计压板，见上）")))
                res.press_needs, res.press_catalog = needs, cat
                res.assembly = a = loc
                zones = []
    if zones:
        if job.prefer_open:
            prob = replace(prob, top_points=R.top_points(by.values()))
        res.assembly = a = A.search(plates, prob)
        if (design and not res.designed and a.status != "ok" and set(a.stuck) <= {z.name for z in zones} and loc.status == "ok"):
            # 库存里有够得着的压板，但摆不下（压紧点落不到孔位上、碰零件）：再按自研压板族生成试一次（ADR-0260 S5）
            sub_res, sub_st = replace(res, designed=[]), CheckResult(st.check)
            p2 = strap_design(plates, prob, loc, needs, zones, stock, comps, candidates, sub_res, sub_st, job.strap_force_n, job.strap_series)
            a2 = A.search(plates, p2) if p2 is not None else None
            if a2 is not None and a2.status == "ok":
                sub_st.findings.append(Finding(WARN, "库存压板够得着但摆不下（" + "；".join(f"{k}：{v}" for k, v in a.stuck.items())[:200]
                                                     + "），改用按自研压板族生成的压板"))
                st.findings.extend(sub_st.findings)
                res.designed.extend(sub_res.designed)
                prob, res.assembly, a = p2, a2, a2
        if a.status != "ok" and set(a.stuck) <= {z.name for z in zones} and loc.status == "ok":
            # 库存里有够得着的压板，但拼的时候摆不下（碰零件、碰定位件）：定位照样拼，照实报压紧卡在哪
            for nm, why in a.stuck.items():
                st.findings.append(Finding(FAIL, f"{nm}：{why}——压紧没拼上，定位照样拼出来了"))
            res.assembly = a = loc
            zones = []
    else:
        res.assembly = a = res.assembly if res.assembly is not None and res.assembly.status == "ok" else A.search(plates, prob)
    res.part_boxes, res.keepout, res.clamp_zones = boxes, keep, len(pulls) + len(zones)
    dfm = CheckResult("面向成组夹具的设计")
    dfm.findings.append(Finding(WARN, "一面两销：支承点由拉紧孔（或主基准面）定、销位置由工艺孔定，不按底板孔距模数取点；"
                                      "两销装在按孔位做的定位板上（ADR-0218 S9）"))
    res.checks["面向成组夹具的设计"] = dfm
    res.deform_why = ("零件有限元没算（tools/fixture_m1/f9_job.py 已接一面两销、拉紧，ADR-0218 S11）：要跑 f9_job.py，"
                      "记录接回来才判得了")
    merge_all = pads_on_board and a.status == "ok"
    if a.status != "ok" and pulls and job.slide_mm > 0:
        # 库里的支承放不到拉紧孔正下方（支承点不能挪）：让支承在面内挪着拼，只为定底板、位姿和高度；
        # 拼上了就把支承全部做成定位支承板上的支承垫（要做），垫在拉紧孔正下方（ADR-0218 S9）
        b = A.search(plates, replace(prob, points=[replace(p, slide_mm=job.slide_mm) for p in lps]))
        if b.status == "ok":
            stuck = "；".join(f"{k}：{v}" for k, v in a.stuck.items())
            st.findings.append(Finding(WARN, f"库里的支承放不到螺孔正下方（{stuck}）：支承全部改成定位支承板上的支承垫（要做）"))
            res.assembly = a = b
            merge_all = True
    if a.status != "ok":
        res.checks.update(A.checks(a))                  # F5 写明卡在哪
        return R._report(res, settings)
    shifted = False
    if pulls and merge_all and job.pin_plate is not None and all(c.press is None and c.target in {nm for nm, _ in spts} for c in a.columns):
        # 拉紧、支承全部并进定位支承板：底板上没有元件柱定死零件位置，搜索给的位姿只用来定转角和高度。
        # 把定位支承板（两销 + 各支承点）挪到底板中间，免得板伸出底板；原来的支承柱都去掉，板只按支承点罩（ADR-0260 S5 第六步）
        rot, tx, ty, tz = a.pose
        place = functools.partial(_posed, rot=rot, t=(tx, ty, tz))
        xy = [place(T(c))[:2] for _, _, c, _ in pins] + [place(T(q))[:2] for _, q in spts]
        cx = (min(x for x, _ in xy) + max(x for x, _ in xy)) / 2
        cy = (min(y for _, y in xy) + max(y for _, y in xy)) / 2
        a.pose = (rot, round(tx - cx, 6), round(ty - cy, 6), tz)
        shifted = True

    res.notes += below(made, geom, m, T, job, a, boxes)

    # 两销：定位板（要做）、接触
    for attempt in range(2):
        rot, tx, ty, tz = a.pose
        place = functools.partial(_posed, rot=rot, t=(tx, ty, tz))
        pxy = [place(T(c))[:2] for _, _, c, _ in pins]
        if job.pin_plate is None:
            st.findings.append(Finding(UNKNOWN, "一面两销定位板的设计数（板外沿余量、板面间隙、销伸进孔的长）没给：定位板没设计"))
            return R._report(res, settings)
        pbox = []
        for b in boxes:
            x0, x1 = place(b.lo), place(b.hi)
            pbox.append(A.Box(tuple(min(x0[k], x1[k]) for k in range(3)), tuple(max(x0[k], x1[k]) for k in range(3))))
        pads: list = []
        merged: list[A.Column] = []
        if merge_all:                                       # 支承点回到拉紧孔正下方（挪着拼只为定位姿）
            true = {nm: place(T(q)) for nm, q in spts}
            a.contacts = [(nm, (*true[nm][:2], q[2]) if nm in true else q, d_) for nm, q, d_ in a.contacts]
        contact_of = {n: q for n, q, _ in a.contacts}
        if merge_all:
            merged = [c for c in a.columns if c.press is None and c.target in contact_of]
            pads = [(c.target, (contact_of[c.target][:2],) * 2 if shifted else _footprint(c), contact_of[c.target][:2]) for c in merged]
        heel = (lambda c: _heel_solids(c, res.designed)) if design else None
        while True:                                         # 碰到支承柱：把它并进板里做支承垫，再查（最多并完所有支承）
            rest = [c for c in a.columns if c not in merged]
            comp, env, why = pin_plate(a, plates, pxy, tz, pins[0][3], job.pin_plate, pads)
            if comp is None:
                break
            hit, on_part = _clash(env, rest, pbox, heel)
            sup = [c for c in hit if c.press is None and c.target in contact_of]
            if not sup or len(sup) < len(hit) or on_part:
                break
            merged += sup
            pads += [(c.target, _footprint(c), contact_of[c.target][:2]) for c in sup]
        env_plain = env
        if design and comp is not None and hit and not on_part and all(c.press is not None for c in hit):
            # 碰的是压紧件柱（压紧位置由压紧点定，挪不得）：定位板是自研件，给它们开通透让位缺口（ADR-0260 S5）——
            # 缺口取柱的占地四周各让出板外沿余量的一半（同支承垫四周留的量）；切到销、支承垫或把板切断就不开，照旧报碰
            h_ = float(job.pin_plate["margin_mm"]) / 2
            cuts = [((b.lo[0] - h_, b.lo[1] - h_), (b.hi[0] + h_, b.hi[1] + h_))
                    for c in hit for b in [*(x for p in c.parts for x in p.solid()), *_heel_solids(c, res.designed)]
                    if b.lo[2] < tz - float(job.pin_plate["gap_mm"]) - EPS]          # 只给伸到板面以下的部分开缺口（压臂在零件上面）
            comp2, env2, why2 = pin_plate(a, plates, pxy, tz, pins[0][3], job.pin_plate, pads, cuts)
            if comp2 is not None:
                hit2, on2 = _clash(env2, rest, pbox, heel)
                if not hit2 and not on2:
                    comp, env, why, hit, on_part = comp2, env2, why2, hit2, on2
            else:
                why += f"（试过开让位缺口：{why2}）"
        if not (design and attempt == 0 and comp is not None and hit and not on_part and all(c.press is not None for c in hit)):
            break
        # 开缺口也让不开（缺口要切到销、支承垫或把板切断）：压紧件挪位——把定位板占的地方（零件坐标）设成压紧柱不许进的地方，
        # 再拼一次；拼上了按新的拼装重新设计定位板（ADR-0260 S5）
        blk = []
        for b in env_plain[:-2]:
            c1, c2 = (A._rot(v[0] - tx, v[1] - ty, -rot) for v in (b.lo, b.hi))
            blk.append(A.Box((min(c1[0], c2[0]), min(c1[1], c2[1]), b.lo[2] - tz), (max(c1[0], c2[0]), max(c1[1], c2[1]), b.hi[2] - tz)))
        moved = A.search(plates, replace(prob, clamp_block=blk))
        if moved.status != "ok":
            why += "（压紧件避开定位板再拼也拼不上：" + "；".join(f"{k}：{v}" for k, v in moved.stuck.items())[:200] + "）"
            break
        st.findings.append(Finding(WARN, "定位板与压紧件柱相碰、开让位缺口也让不开：压紧件避开定位板占的地方重新拼（压紧件挪位）"))
        res.assembly = a = moved

    made_now: set[str] = set()
    if comp is None:
        st.findings.append(Finding(FAIL, f"一面两销定位板放不下：{why}"))
    else:
        if hit or on_part:
            st.findings.append(Finding(FAIL, f"{why}；碰{'、'.join([*(c.target + ' 的元件柱' for c in hit), *(['零件'] if on_part else [])])}"
                                             "（定位板要改形状或支承挪位，人定）"))
        else:
            st.findings.append(Finding(PASS, why + "；与元件柱、零件不干涉"))
        drop = {c.target for c in merged}
        a.steps = [t for t in a.steps if t.split("：", 1)[0] not in drop]
        for c in merged:                                # 并进板里的支承柱去掉
            a.columns.remove(c)
            for p in c.parts:
                a.bom[p.elem.comp_id] -= 1
                if a.bom[p.elem.comp_id] <= 0:
                    del a.bom[p.elem.comp_id]
        a.bom[comp["id"]] = a.bom.get(comp["id"], 0) + 1
        res.shown = [*(("定位板", b) for b in env[:-2]), *(("定位销", b) for b in env[-2:])]
        at = next((k + 1 for k, t in enumerate(a.steps) if t.startswith("底板")), 0)
        a.steps.insert(at, f"{comp['name']}装在底板上（底板孔 {comp['params']['mount_holes']['value']}），"
                           f"两销 Ø{pins[0][3]:g}（圆柱销、菱形销）压装在板上")
        made_now.add(comp["id"])
        comps = {**comps, comp["id"]: comp}
    zc = tz + float(job.pin_plate["engage_mm"]) / 2
    pin_c = [(x, y, zc) for x, y in pxy]
    line = sub(pin_c[0], pin_c[1])
    pc = round_pin(pins[0][0], pin_c[0], (0, 0, 1)) + diamond_pin(pins[1][0], pin_c[1], (0, 0, 1), line)
    pin_contacts = [(c.name, c.point, c.normal) for c in pc]
    holes_of = {**{c.name: pins[0][1] for c in pc[:len(pc) - 1]}, pc[-1].name: pins[1][1]}       # 菱形销只有最后一个接触
    extra_sup = []

    # 拉紧点、辅助支承
    extra_cl = []
    if pulls:
        f_ = cond.pull_force
        for nm, i, q in pulls:
            extra_cl.append((nm, place(T(q)), (0.0, 0.0, -1.0), f_[0] if f_ else None, f_[1] if f_ else None))
        if f_ is None:
            st.findings.append(Finding(UNKNOWN, "拉紧件的夹紧力没给（工况数据 pull_force）"))
    aux = []
    qs = [q for sp in setup.get("aux_supports", []) for q in sp.get("points_mm", [])]
    push = job.aux_push if job.aux_push is not None and len(job.aux_push) == len(qs) else None
    if job.aux_push is not None and push is None:
        st.findings.append(Finding(UNKNOWN, f"辅助支承推的方向给了 {len(job.aux_push)} 个，点有 {len(qs)} 个：对不上，按所在面的法向找"))
    for k, q in enumerate(qs):
        if not any(all(b.lo[i] - EPS <= q[i] <= b.hi[i] + EPS for i in range(3)) for b in geom.boxes):
            st.findings.append(Finding(UNKNOWN, f"辅助支承点 {list(q)} 不在零件表面上（不在“只多不少”外包长方体里；"
                                                "模型和工序数据可能不是同一版），没算进 F3"))
            continue
        f = _face_at(q, geom)
        if push is not None:                            # 工序数据写明的推向（零件坐标）
            nrm = A._pose_dir(P._apply(m, _unit(push[k])), rot)
            aux.append((f"辅助支承 {k + 1}" + (f"（F{f.id[1:]}）" if f is not None else ""), place(T(q)), nrm))
            continue
        if f is None:
            st.findings.append(Finding(UNKNOWN, f"辅助支承点 {q} 不在零件的平面上（那里是曲面，或点不在面上），法向定不了，没算进 F3"))
            continue
        nrm = A._pose_dir(P._apply(m, tuple(-x for x in f.normal)), rot)
        aux.append((f"辅助支承 {k + 1}（F{f.id[1:]}）", place(T(q)), nrm))
    if job.aux_under_clamps and a is not None and a.status == "ok":
        forces = {cid: c.value for cid, sm in res.designed for c in sm.checks
                  if c.id == "strap_clamp_force" and c.value is not None}
        auto_aux, notes_aux = aux_under_clamps(a, by, {f.id for f in prim}, boxes, job.clamp_margin_mm or 0.0, place, forces)
        st.findings += notes_aux
        extra_sup += auto_aux                            # 带承载上限进 F3
        aux_auto = [t[:3] for t in auto_aux]
    else:
        aux_auto = []
    if aux:
        st.findings.append(Finding(WARN, f"辅助支承 {len(aux)} 个照工序数据的位置算进 F3（只推不拉、承载力没设上限）；"
                                         "它们的立柱这一版没拼（标“要做：专用支架”），装不装得上要人查"))
    extra_sup += aux
    aux += aux_auto                                      # 自动加的（第十三步，已带承载上限进了 extra_sup）也进清单、装配步骤、有限元

    # 侧推（ADR-0218 S15）：作业给点和方向（零件坐标）、工况给推力；当夹紧力进 F3，并核对三个销接触方向都靠实
    pushes = []
    for k, (q, dq, *fc) in enumerate(job.side_push or ()):
        chk = push_on_part(q, fc[0] if fc else None, geom)
        if chk is not None:
            st.findings.append(chk)
            if chk.status == UNKNOWN:
                continue
        if abs(_unit(dq)[2]) > 1e-6:
            st.findings.append(Finding(WARN, f"侧推 {k + 1} 的方向有竖直分量：销的反力只按水平面内的力和力矩算，竖直分量和翻转力矩由支承担"))
        nm = f"侧推 {k + 1}"
        f_ = cond.side_push_force
        pushes.append((nm, place(T(q)), A._pose_dir(P._apply(m, _unit(dq)), rot), f_[0] if f_ else None, f_[1] if f_ else None))
        if f_ is None:
            st.findings.append(Finding(UNKNOWN, "侧推缸的推力没给（工况数据 side_push_force_n）"))
    if pushes:
        extra_cl += pushes
        known = [(c[1], tuple(c[3] * x for x in c[2])) for c in pushes if c[3] is not None]
        rs = pin_reactions([(c[1], c[2]) for c in pin_contacts], known) if known else None
        tot = math.hypot(sum(f[0] for _, f in known), sum(f[1] for _, f in known)) if known else 0.0
        if not known:
            pass                                        # 推力没给：上面已报
        elif rs is None or tot <= 0:
            st.findings.append(Finding(UNKNOWN, "侧推下三个销的反力算不出（销接触方向不是三个、方向平行，或推力水平分量为零）"))
        else:
            weak = [c[0] for c, r in zip(pin_contacts, rs) if abs(r) < PUSH_MIN * tot]
            txt = "、".join(f"{c[0]} {r:+.0f} N" for c, r in zip(pin_contacts, rs))
            st.findings.append(Finding(WARN if weak else PASS, (
                f"侧推 {len(pushes)} 个、共 {tot:.0f} N 只由三个销平衡时（不计支承摩擦）各接触方向的反力：{txt}"
                + (f"；{'、'.join(weak)} 几乎不受力（不到推力的 {PUSH_MIN:.0%}），零件在那个方向靠不实，改侧推的位置或方向"
                   if weak else "：三个方向都靠实") + "（ADR-0218 S15）")))

    # 装件顺序：一面两销 → 拉紧 → 辅助支承（照工序数据的装夹顺序）
    for k, t in enumerate(a.steps):
        if t.startswith("零件转") and "靠紧挡块后压紧" in t:
            a.steps[k] = (t.replace("靠紧挡块后压紧。", "")
                          + f"两销插进工艺孔、零件落在支承上；{len(pulls)} 个拉缸拉紧" * bool(pulls)
                          + f"（拉紧前 {len(pushes)} 个侧推缸先把零件推向两销）" * bool(pushes)
                          + ("；辅助支承伸出、锁紧（只撑不定位）" if aux else "") + "。")
    # 工况、校核
    auto = {}
    if cond.cuts:
        cases, cn = cut_cases(cond.cuts, a, faces_of, geom, m, T, by, auto)
        res.notes += cn
        settings = replace(settings, cases=tuple(cases))
        res.cases = settings.cases

    def run_checks(st_):
        return A.checks(a, st_.friction, st_.cases, st_.required_safety, st_.pressure_mpa,
                        st_.tightening_torque_nm, st_.self_lock_friction, st_.materials, None,
                        st_.stiffness_spread, st_.rigid_workpiece, safety=st_.safety_factor,
                        friction_by_rule=st_.friction_by_rule, extra_supports=extra_sup, extra_clamps=extra_cl,
                        pins=pin_contacts)
    rest = run_checks(settings)
    if auto and getattr(rest.get("F3"), "per_case", None):
        # 走刀方向“auto”：每个方向取它各工况里最小的 s*，选这个值最大的方向；只留这个方向的工况再判一次（ADR-0218 S12）
        per = rest["F3"].per_case
        drop = set()
        for cut, dirs in auto.items():
            score = {}
            for tag, (dp, names) in dirs.items():
                vals = [per.get(n) for n in names]
                score[tag] = None if any(v is None for v in vals) or not vals else min(vals)
            ok = {t: v for t, v in score.items() if v is not None}
            if not ok:
                res.notes.append(f"{cut}：走刀方向“auto”的工况有算不出 s* 的，没有选方向，8 个方向照包络判")
                continue
            best = max(ok, key=lambda t: (ok[t], -int(t[2:])))
            nb = int(best[2:])
            side = [score.get(f"走刀{(nb - 1 + d) % FEED_DIRS + 1}") for d in (-1, 1)]     # 相邻 ±45° 的两个方向
            dp = dirs[best][0]
            drop |= {n for t, (_, names) in dirs.items() if t != best for n in names}
            res.feed_choice.append((cut, [round(x, 6) for x in dp], ok[best], min(ok.values()), side, len(score) - len(ok)))
        if drop:
            settings = replace(settings, cases=tuple(c for c in settings.cases if c.name not in drop))
            res.cases = settings.cases
            rest = run_checks(settings)
            for cut, dp, best_s, worst_s, side, n_bad in res.feed_choice:
                sd = "、".join("平衡不了" if v is None else f"{v:.3g}" for v in side)
                rest["F3"].findings.append(Finding(WARN, (
                    f"{cut}：走刀方向由系统选（工艺要求走刀方向使合力压向支承）——零件坐标 ({', '.join(f'{x:.3g}' for x in dp)})，"
                    f"这个方向最小 s* {best_s:.3g}，相邻 ±45° 的方向 {sd}，8 个方向里最差的 {worst_s:.3g}"
                    + (f"（另有 {n_bad} 个方向夹紧力平衡不了）" if n_bad else "")
                    + "；夹得住按这个方向判，是有条件的：整个工步要单向、照这个方向走刀，不能往复（ADR-0218 S12）")))
    res.checks.update(rest)
    res.fea_pins = {"pins": [(n, q, d, holes_of[n]) for n, q, d in pin_contacts],
                    "pulls": [(nm, i, c[1], c[2], c[3], c[4]) for (nm, i, _), c in zip(pulls, extra_cl)],
                    "aux": list(aux),
                    "pushes": [(c[0], c[1], c[2], c[3], c[4]) for c in pushes]}
    res.hints += R._force_hint(rest.get("F3"), settings, cond, False, False)
    res.force_gap = R.force_gap(rest.get("F3"), settings)
    if settings.cases:
        res.illustrative = [(k, w) for k, w, *t in cond.illustrative if not t]
    pts = []
    for nm, q, dd in a.contacts:
        x, y = A._rot(q[0] - tx, q[1] - ty, -rot)
        dx, dy = A._rot(dd[0], dd[1], -rot)
        pts.append(Contact.make(nm, (x, y, q[2] - tz), (dx, dy, dd[2]), None))
    on = [p for p in pts if p.name.startswith(pl["id"] + ".")]
    if pulls:
        res.checks["F2"] = CheckResult("F2 落点", [Finding(PASS, f"支承点 {len(on) - extra} 个取在主基准面的拉紧孔上（支承件带穿杆孔，"
                                                               "接触面是孔外一圈，孔边到面边的距离照模型）"
                                                               + (f"；另 {extra} 个是补的，取点时已离边 ≥ {margin:g} mm" if extra else ""))])
    else:
        # 支承点取在主基准平面组的面上（几块共面的面时可能分在不同的面上，第九步）：按各点所在的那块查落点
        home = {nm: _home(q, prim) for nm, q in spts}
        res.checks["F2"] = check_placement([replace(p, face=home.get(p.name, big.id)) for p in on], tfaces, margin)
    for nm in ("要做：辅助支承专用支架",) * bool(aux) + ("要做：侧推缸支架",) * bool(pushes):
        res.notes.append(nm)
    bom = dict(a.bom)
    for cid, sm in res.designed:                        # 自研压板后端的支承钉、等高支承：拼装时记在压板的安装孔上，清单里单列
        if cid in bom:
            for pid, n in sm.extra_parts().items():
                bom[pid] = bom.get(pid, 0) + n * bom[cid]
    made_ids = set(made_now) | {cid for cid, _ in res.designed} | {sm.riser["id"] for _, sm in res.designed if sm.riser}
    res.bom_lines = R.bom_lines(bom, prob.stock, made_ids, {p["id"] for p in plates})
    if pulls:
        res.bom_lines.append({"id": "液压拉缸（目录件，型号待选）", "count": len(pulls), "source": R.SOURCES[2],
                              "note": "拉杆拧进零件螺孔、从支承中间穿过；夹紧力见工况数据"})
    if aux:
        res.bom_lines.append({"id": "液压浮动辅助支承（目录件，型号待选）", "count": len(aux), "source": R.SOURCES[2],
                              "note": "拉紧后伸出锁紧，只撑不定位；立柱、支架要做（这一版没拼）"})
    if pushes:
        res.bom_lines.append({"id": "液压侧推缸（目录件，型号待选）", "count": len(pushes), "source": R.SOURCES[2],
                              "note": "拉紧前把零件推向两销、消掉销孔间隙；推力见工况数据；支架要做（这一版没拼）"})
    return R._report(res, settings)


PUSH_MIN = 0.05            # 侧推下每个销接触方向的反力至少是推力的这个比例才算“靠实”（ADR-0218 S15）


def pin_reactions(pins, pushes) -> list[float] | None:
    """侧推只由三个销接触平衡时各接触方向的反力（纯静力学，平面内：x、y 力和绕 z 的力矩；不计支承摩擦，ADR-0218 S15）。
    pins：[(点, 单位法向)] 正好 3 个（圆柱销两个方向 + 菱形销一个）；pushes：[(作用点, 力向量)]。
    返回 [R₁, R₂, R₃]（沿各自法向，有正负）；三个方向线性相关（解不出）返回 None"""
    if len(pins) != 3:
        return None
    rows = [[n[0] for _, n in pins], [n[1] for _, n in pins], [p[0] * n[1] - p[1] * n[0] for p, n in pins]]
    fx = -sum(f[0] for _, f in pushes)
    fy = -sum(f[1] for _, f in pushes)
    mz = -sum(q[0] * f[1] - q[1] * f[0] for q, f in pushes)
    b = [fx, fy, mz]

    def det(m):
        return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    d = det(rows)
    # d 与坐标原点无关、量纲是长度（前两行无量纲、第三行是长度）：用销点之间的最大距离作尺度
    span = max(math.dist(a[:2], b[:2]) for (a, _), (b, _) in itertools.combinations(pins, 2))
    if abs(d) < 1e-9 * max(span, 1.0):
        return None
    out = []
    for j in range(3):
        m = [[b[i] if k == j else rows[i][k] for k in range(3)] for i in range(3)]
        out.append(det(m) / d)
    return out


def push_on_part(q, fid, geom: R.Geometry) -> Finding | None:
    """侧推点在不在零件上（ADR-0218 S15）：要落在“只多不少”外包里；在某块平面上即可（返回 None）；不在平面上时，作业要给它所在
    曲面的面号——零件几何里曲面只有面心，点在不在那个曲面上核不了，提醒人核；都不满足判不了（不进 F3）"""
    if not any(all(b.lo[i] - EPS <= q[i] <= b.hi[i] + EPS for i in range(3)) for b in geom.boxes):
        return Finding(UNKNOWN, f"侧推点 {list(q)} 不在零件上（不在“只多不少”外包长方体里），没算进 F3")
    if _face_at(q, geom) is not None:
        return None
    if fid is None or not 0 <= fid < len(geom.faces) or geom.faces[fid].get("surface") == "plane":
        return Finding(UNKNOWN, f"侧推点 {list(q)} 不在零件的平面上，作业也没给它所在曲面的面号，没算进 F3")
    return Finding(WARN, f"侧推点 {list(q)} 在曲面 F{fid} 上（作业给的面号）：零件几何里曲面只有面心，"
                         "只核对了点落在零件外包里，点在不在那个曲面上要人核（ADR-0218 S15）")


def _face_at(q, geom: R.Geometry) -> Face | None:
    """点所在的平面（点在面的平面上、落在外轮廓里），取面积最大的那块"""
    best = None
    for f in geom.faces:
        if f.get("surface") != "plane" or "outline" not in f:
            continue
        g = R.to_face(f)
        if abs(dot(sub(q, g.origin), g.normal)) > 0.5 or not _in_face(q, g):
            continue
        if best is None or f["area_mm2"] > best[0]:
            best = (f["area_mm2"], g)
    return best[1] if best else None

"""大平面四点等高支承、压板正对支承的方案模板（ADR-0260 S19，规则表 scheme-flat4）：块、板类零件，底面放平，四个等高的固定支承
尽量靠四角，每块压板的压紧点正对一个支承，中间一路是实体，力直接传到底板；两个侧面靠三个可调挡块。不用辅助支承。

前提（模型里看不出来，单子上写明由人确认）：底面已经加工平，四个支承装好后一起磨平。
摆件、压板、查碰撞用 endcyl 的同一套。确定性，纯函数。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from engine.fixture import assemble as A
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import matrices as M
from engine.fixture import scheme as S

FAMILIES = ("flat4-321",)
NO_COG = "几何文件里没有零件重心（centroid_mm），查不了放上去会不会翻：重新读一遍 STEP"
CORNERS = ((-1, -1), (1, -1), (1, 1), (-1, 1))
WORDS = ("零件底面朝下放在四个支承上，离挡块留一点空，再推过去靠紧三个挡块", "压在支承的正上方")
SIDE_FRACS = (0.8, 0.7, 0.6, 0.5, 0.4)          # 同一侧面两个挡块的间距占侧面长的多少，从远到近试
ONE_FRACS = (0.0, 0.2, -0.2, 0.35, -0.35)       # 另一侧面那个挡块离中点多远

table = M.flat4_table


def _p(name: str):
    return table()["params"][name]["value"]


def views(geom: Mapping, least: float | None = None) -> list[EC.View]:
    """每个够大的平面都当一次底面：它朝下、是零件最低的面。同一高度上断开的几块（中间有槽）合起来算一个底面。least：面积不小于最大平面的多少倍（不给用本表的）"""
    fs = geom["faces"]
    planes = [i for i, f in enumerate(fs) if f["surface"] == "plane" and max(abs(c) for c in f["normal"]) > 1 - 1e-6]
    same: dict[tuple, list[int]] = {}
    for i in planes:
        n = fs[i]["normal"]
        k = max(range(3), key=lambda q: abs(n[q]))
        same.setdefault((k, round(n[k]), round(fs[i]["point"][k], 2)), []).append(i)
    area = {k: sum(fs[i]["area_mm2"] for i in v) for k, v in same.items()}
    top = max(area.values(), default=0.0)
    out = []
    for key, idx in same.items():
        if area[key] < (_p("base_area_min_frac") if least is None else least) * top - 1e-6:
            continue
        m = S._frame(fs[idx[0]]["normal"], 2, -1.0)
        if m is None or any(EC._face_box(f, m) is None for f in fs):
            continue
        fb = [EC._face_box(f, m) for f in fs]
        z = fb[idx[0]][0][2]
        if z > min(b[0][2] for b in fb) + EC.ON_MM:
            continue
        cover = [A.Box(*(tuple(g(p[k] for p in q) for k in range(3)) for g in (min, max))) for b in geom["cover"]["boxes"] for q in [[S._rot(m, p) for p in b]]]
        lo, hi = _span(fb, idx)
        out.append(EC.View(geom, m, (0.0, 0.0, 0.0), [EC.End(((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2), 0.0, 0.0, z, tuple(idx), (), (z, z))], fb, cover))
    return out


def turned(v: EC.View) -> EC.View:
    """整套转 90°：底板系列宽向短、长向长，夹具宽了就横过来"""
    r = lambda p: (-p[1], p[0], p[2])
    b = lambda lo, hi: ((-hi[1], lo[0], lo[2]), (-lo[1], hi[0], hi[2]))
    m = (tuple(-x for x in v.m[1]), tuple(v.m[0]), tuple(v.m[2]))
    ends = [EC.End(r((*e.c, 0.0))[:2], e.R, e.ri, e.z, e.faces, e.side, e.zs, e.bore) for e in v.ends]
    return EC.View(v.geom, m, r(v.off), ends, [b(*q) for q in v.fb], [A.Box(*b(q.lo, q.hi)) for q in v.cover], exact=v.exact)


def _span(fb, idx) -> tuple[tuple, tuple]:
    return tuple(min(fb[i][0][k] for i in idx) for k in range(3)), tuple(max(fb[i][1][k] for i in idx) for k in range(3))


def steady(v: EC.View, pts) -> bool:
    """零件放上去还没夹紧时坐得稳：重心落在支承围成的范围里，离边够远"""
    c = S._rot(v.m, v.geom["centroid_mm"])
    return S._inside((c[0] + v.off[0], c[1] + v.off[1]), ([(p[0], p[1]) for p in pts], []), float(_p("cog_margin_mm")))


def press_points(v: EC.View, inset: float, edge: float) -> list[tuple] | None:
    """四角各一个：离底面的边、孔至少 edge，离这个角（往里收 inset）最近、上下一路是实体的格点。[(x, y, 压紧面高, 压紧面号, 朝外的方向)]"""
    e = v.ends[0]
    lo, hi = _span(v.fb, e.faces)
    g = float(_p("grid_mm"))
    half = [(hi[k] - lo[k]) / 2 - edge for k in (0, 1)]
    if min(half) <= 0:
        return None
    out = []
    for sx, sy in CORNERS:
        best = None
        nx, ny = (int(h // g) for h in half)
        for i, j in itertools.product(range(nx + 1), range(ny + 1)):       # 从角上往中间数
            if (sx < 0 and half[0] - i * g < g) or half[0] - i * g < g / 2 or half[1] - j * g < g / 2:
                continue                                    # 过了中线就是别的角的
            r = math.hypot(i * g - inset, j * g - inset)
            if best is not None and r >= best[0] - 1e-9:
                continue
            p = (e.c[0] + sx * (half[0] - i * g), e.c[1] + sy * (half[1] - j * g))
            if (top := EC.column(v, p, e, edge)) is not None:
                best = (r, (*p, top[1], top[0], (sx * math.sqrt(0.5), sy * math.sqrt(0.5))))
        if best is None:
            return None
        out.append(best[1])
    return out


def _pad_d(z: float, pool, plate, slim: bool) -> float | None:
    """这个高度的支承，工作面多大（和 endcyl._supports 选的是同一件）；没有小一档的返回 None"""
    for h, D, _ in EP.rest_choices(pool, plate):
        if abs(h - z) < 1e-3:
            return None if slim else D
    mk = EP.rest_post(z, plate, slim)
    return None if mk.comp is None else mk.comp["params"]["contact_diameter_mm"]["value"]


def _heights(v: EC.View, pool, plate, stops) -> list[float]:
    """底面离底板多高：先用目录支承钉的高度；压板和挡块错不开的，再垫高到压板能从挡块上面过去（支承用定高柱）"""
    hs = EC._heights("", v, pool, plate)
    th, tops = A._norm_t(F._plate_thread(plate)[1]), []
    for _cid, e in stops:
        if e.mount_thread is None or A._norm_t(e.mount_thread) == th:
            env = A._adj_envelope(A.Placed(e, (-e.mount[0], -e.mount[1], 0.0), 0), [0.0, 0.0], 0, 1, e.adj[2][0], e.adj[4] + EC.STOP_SLACK_MM)
            tops.append(max(b.hi[2] for b in env))
    thick = max(b[1][2] for b in v.fb) - v.ends[0].z
    return hs + ([z] if tops and (z := float(EP.raised(min(tops) + EC.GAP_MM - thick))) > max(hs) else [])


def _sides(v: EC.View) -> list[dict]:
    """能靠挡块的竖直外侧面：法向沿坐标轴，在零件最外边"""
    out = []
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] != "plane":
            continue
        n = S._rot(v.m, f["normal"])
        for ax in (0, 1):
            if abs(abs(n[ax]) - 1) < 1e-6:
                s = round(n[ax])
                at = v.fb[i][0][ax]
                if abs(at - (max if s > 0 else min)(b[s > 0][ax] for b in v.fb)) < EC.ON_MM:
                    out.append({"face": i, "ax": ax, "s": s, "at": at, "lo": v.fb[i][0], "hi": v.fb[i][1], "len": v.fb[i][1][1 - ax] - v.fb[i][0][1 - ax]})
    return sorted(out, key=lambda q: (-round(q["len"], 3), q["ax"], q["s"]))


def _z_range(v: EC.View, side: Mapping, w: float) -> tuple[float, float] | None:
    """侧面上横向位置 w 处，顶丝中心能取的连续一段高度（四周离边够远）"""
    poly, m = S._face_poly(v.geom, side["face"], v.m, v.off, side["ax"]), float(_p("side_height_margin_mm"))
    zs = [side["lo"][2] + (side["hi"][2] - side["lo"][2]) * k / 60 for k in range(61)]
    ok = [S._inside((w, z), poly, m) for z in zs]
    if not any(ok):
        return None
    a = ok.index(True)
    b = next((k for k in range(a, 61) if not ok[k]), 61) - 1
    return zs[a], zs[b]


def _side_stops(t: EC.Try, v: EC.View, two: Mapping, one: Mapping, stops, pl, plate) -> str | None:
    """一个侧面两个挡块、另一个侧面一个；挡块矮了就垫等高支承"""
    d = F.thread_d(F._plate_thread(plate)[1])

    def put(t_, side, off, name) -> str | None:
        ax, o = side["ax"], 1 - side["ax"]
        w = (side["lo"][o] + side["hi"][o]) / 2 + off
        if (zr := _z_range(v, side, w)) is None:
            return "侧面上找不到能靠挡块的地方"
        at, tw = [0.0, 0.0], [0, 0]
        at[ax], at[o], tw[ax] = side["at"], w, -side["s"]
        why = "侧面太高，挡块够不着"
        for hb in (None, *range(int(F.riser_min_height(d)), int(F.RISER_H_MAX_MM) + 1, 5)):
            if not any(zr[0] <= (hb or 0) + h <= zr[1] for _c, s_ in stops for h in s_.adj[2]):
                continue
            rm = None if hb is None else F.riser_block_rear(float(hb), plate).comp
            if hb is not None and rm is None:
                continue
            why = EC._stop(t_, v, tuple(at), tuple(tw), None, (zr[0] - EC.ON_MM, zr[1] + EC.ON_MM), stops, pl, plate, float(hb or 0.0), rm, name, name, "当零件侧面的定位点", "位置定好就不再动")
            if why is None:
                return None
        return why

    def trial(moves) -> tuple[EC.Try, str | None]:
        t2 = EC.Try(list(t.pieces), list(t.rows), dict(t.made), list(t.steps), list(t.geo))
        for m in moves:
            if w := put(t2, *m):
                return t2, w
        n = len(t.pieces)
        for a, b in itertools.combinations(range(len(t2.pieces)), 2):
            p, q = t2.pieces[a], t2.pieces[b]
            if b >= n and p.group != q.group and any(A._overlap(x, y) for x in p.boxes for y in q.boxes):
                return t2, "挡块和别的件相碰"
        return t2, None
    why = None
    for fr in SIDE_FRACS:
        if fr < _p("side_spread_min_frac") - 1e-9:
            continue
        for f1 in ONE_FRACS:
            t2, why = trial([(two, -fr * two["len"] / 2, "侧挡块1"), (two, fr * two["len"] / 2, "侧挡块2"), (one, f1 * one["len"], "侧挡块3")])
            if why is None:
                t.pieces, t.rows, t.made, t.steps, t.geo = t2.pieces, t2.rows, t2.made, t2.steps, t2.geo
                return None
    return why


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    _, two, one, slim = kind
    t = EC.Try()
    e = v.ends[0]
    if w := EC._supports(t, v, [(q[0], q[1], e.z) for _, q in pts], pool, plate, pl, slim):
        return w
    for p in t.pieces:
        c = pool.get(p.comp_id) or t.made[p.comp_id]
        if not any(S._inside(p.origin[:2], v.poly(i), c["params"]["contact_diameter_mm"]["value"] / 2 - EC.CHORD_MM) for i in e.faces):
            return "支承钉的工作面不能整个压在零件底面上"
    t.steps.append("四个支承装好以后，顶面一起磨到等高（零件底面必须已经加工平）")
    if w := _side_stops(t, v, two, one, stops, pl, plate):
        return w
    st = EC._straps(t, v, [q for _, q in pts], pool, plate, pl, cache_)
    return st if isinstance(st, str) else (t, st)


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None) -> S.Placement:
    """按模板放件，参数同 endcyl.place。先试 M12 的底板再试 M16；倍数到了 need 就停，都不到取最大的"""
    out = S.Placement(fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm"):
        out.why.append(NO_COG)
        return out
    pool = S._pool(comps, cands)
    stops, why, best, tried = S._stops(pool, stock), [], None, 0
    vs = views(geom)
    if not vs:
        out.why.append("没有够大、放平后在最下面的平面")
        return out

    def note(p: S.Placement) -> S.Placement:
        p.notes += [f"四点等高支承的模板（{fid}）：试了 {tried} 种摆法", table()["entries"][0]["condition"]]
        return p
    for first in sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2]):
        plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
        i = A.plate_info(plate)                            # 试摆的板面两个方向都按系列最长一档，摆好再换成装得下的最小一档，都装不下就不要
        pl = replace(i, W=i.L, y0=i.x0, ny=i.nx, py=i.px)
        cache_: dict = {"force_need_n": strap_force_n, "series": series}
        queue = [(v, False) for v in vs]
        for v0, was_turned in queue:
            wide = False                                   # 摆得开，只是底板装不下
            lo, hi = (tuple(f(b[j][k] for b in v0.fb) for k in (0, 1)) for j, f in ((0, min), (1, max)))
            e0 = v0.ends[0]
            sides = _sides(v0)
            pairs = [(a["face"], b["face"]) for a in sides for b in sides if a["ax"] != b["ax"]]
            if not pairs:
                why.append("没有两个互相垂直、在最外边的侧面能靠挡块")
                continue
            for z0 in _heights(v0, pool, plate, stops):
                v = EC.moved(v0, (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, z0 - e0.z))
                by, n_ok, seen = {s["face"]: s for s in _sides(v)}, 0, []
                for slim, inset in itertools.product((False, True), (float(x) for x in _p("inset_steps_mm").split(","))):
                    D = _pad_d(z0, pool, plate, slim)
                    if D is None:
                        continue
                    pts = press_points(v, inset, max(float(_p("edge_min_mm")), D / 2))      # 支承钉的工作面要整个压在零件上
                    if pts is None:
                        why.append("底面四角找不到上下一路是实体的压紧点")
                        continue
                    if min(math.dist(p[:2], q[:2]) for p, q in itertools.combinations(pts, 2)) < D + _p("support_gap_min_mm") - 1e-6:
                        why.append("底面太窄，四个支承之间留不出扳手的地方")
                        continue
                    if not steady(v, pts):
                        why.append("零件重心不在四个支承围成的范围里，放上去会翻")
                        continue
                    if (slim, pts) in seen:
                        continue
                    seen.append((slim, pts))
                    for a, b in pairs:
                        got = EC._finish(fid, ("F4", by[a], by[b], slim), v, [(v.ends[0], q) for q in pts], plate, pool, stops, 0.0, cache_, _build, WORDS, pl)
                        tried += 1
                        if isinstance(got, str):
                            why.append(got)
                            wide |= "装不下" in got
                            continue
                        n_ok += 1
                        s = hold(got) if hold else None
                        if hold is None or need is not None and s is not None and s >= need:
                            return note(got)
                        if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                            best = (s, got)
                    if n_ok:                                # 四角靠外的放得下，不再往里挪
                        break
                if n_ok:
                    break
            else:
                if wide and not was_turned:
                    queue.append((turned(v0), True))
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["放不下"]
        return out
    return note(best[1])


__all__ = ["FAMILIES", "place", "press_points", "table", "views"]

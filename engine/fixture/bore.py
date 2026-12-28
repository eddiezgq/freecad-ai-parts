"""一孔一面的直接模板（ADR-0260 S22，规则表 scheme-bore）：齿轮、盘这类零件，中心孔插圆柱销定心，端面三点支承，压板正对支承。

外面是齿、认不出外圆也行；孔里有键槽也行。端面分两层（轮毂低、轮缘高）时，托在压得住的那一层，低的那层悬空，不同时碰。
绕孔转动不定位，靠压紧的摩擦防转。前提（模型里看不出来，单子上写明由人确认）：中心孔是加工过的精孔。
摆件、压板、查碰撞用 endcyl 的同一套，查孔用 pins 的。确定性，纯函数。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from engine.fixture import assemble as A
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import matrices as M
from engine.fixture import pins as PN
from engine.fixture import scheme as S

WORDS = ("零件端面朝下，中心孔套上圆柱销，落到支承上", "压在支承的正上方")

table = M.bore_table
BIG_STEP_DEG, BIG_ROOM_MM = 6, 22.0                  # 孔大于 50 mm 时，支承中心离孔壁至少多远：支承柱半径加间隙


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


def views(geom: Mapping) -> list[EC.View]:
    """六个朝下的方向，每个方向上朝下的平面按高度分层，每一层当一次托的面：ends[0] 是这一层"""
    out = []
    for k in range(3):
        for sg in (-1.0, 1.0):
            m = S._frame([sg * (q == k) for q in range(3)], 2, -1.0)
            fb = [EC._face_box(f, m) for f in geom["faces"]]
            if any(b is None for b in fb):
                return []
            cover = [A.Box(*(tuple(g(p[j] for p in q) for j in range(3)) for g in (min, max))) for b in geom["cover"]["boxes"] for q in [[S._rot(m, p) for p in b]]]
            v, low = EC.View(geom, m, (0.0, 0.0, 0.0), [], fb, cover), min(b[0][2] for b in fb)
            lv: dict[float, list[int]] = {}
            for i, f in enumerate(geom["faces"]):
                if f["surface"] == "plane" and v.up(i) < -1 + 1e-6:
                    lv.setdefault(round(fb[i][0][2], 2), []).append(i)
            top = max((sum(geom["faces"][i]["area_mm2"] for i in w) for w in lv.values()), default=0.0)
            c = S._rot(m, geom["centroid_mm"])
            for z, idx in sorted(lv.items()):
                if z - low <= _p("base_drop_max_mm") and sum(geom["faces"][i]["area_mm2"] for i in idx) >= _p("base_area_min_frac") * top:
                    out.append(replace(v, ends=[EC.End((c[0], c[1]), 0.0, 0.0, fb[idx[0]][0][2], tuple(idx), (), (z, z))], polys={}))
    return out


def _clear(v: EC.View, x: float, y: float, r: float, z0: float, z1: float, own: Sequence[int]) -> bool:
    """销占的那一段（半径 r 以内、z0 到 z1）里没有别的面。同 pins._clear，另认键槽：槽底、槽壁离轴线都不近于 r"""
    near = r - 0.05
    for i, f in enumerate(v.geom["faces"]):
        lo, hi = v.fb[i]
        if i in own or hi[2] < z0 - 0.01 or lo[2] > z1 - 0.01 or not (lo[0] < x + near and hi[0] > x - near and lo[1] < y + near and hi[1] > y - near):
            continue
        if f["surface"] == "plane" and abs(abs(v.up(i)) - 1) < 1e-6:
            po, hs = v.poly(i)
            if not A._inside_poly((x, y), po) and A._edge_dist((x, y), po) >= near or any(A._inside_poly((x, y), q) and A._edge_dist((x, y), q) >= near for q in hs):
                continue
            return False
        if f["surface"] == "plane":                         # 竖的、斜的平面：轮廓投到水平面，离轴线的最近距离
            po = [(q[0] + v.off[0], q[1] + v.off[1]) for p in f["outline"] for q in [S._rot(v.m, p)]]
            if A._edge_dist((x, y), po) >= near and not A._inside_poly((x, y), po):
                continue
            return False
        if f["surface"] in ("cylinder", "cone") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            c = math.dist((a[0] + v.off[0], a[1] + v.off[1]), (x, y))
            if f["surface"] == "cone":
                if c < 0.02 and min(abs(z - a[2] - v.off[2]) for z in (lo[2], hi[2])) * math.tan(math.radians(f["half_angle_deg"])) >= near:
                    continue                                # 孔口倒角
            elif c < 0.02 and f["radius_mm"] >= near or c - f["radius_mm"] >= near:
                continue
            return False
        if not (f["surface"] == "cylinder" and f.get("inner")) and (lo[0] > x - near and hi[0] < x + near or lo[1] > y - near and hi[1] < y + near):
            return False                                    # 曲面缩在孔里、或者从孔里横穿过去；横着的油孔只去材料，不挡；别处的大曲面只有外包，看不出的不算
    return True


def bore(v: EC.View) -> PN.Hole | None:
    """零件中间、从下面插得进销的孔：最低那段孔壁够完整（有键槽也算）。h.depth 记孔壁下端的高度"""
    e, by = v.ends[0], {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "cylinder" and f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            x, y = a[0] + v.off[0], a[1] + v.off[1]
            if math.dist((x, y), e.c) <= _p("hole_center_max_mm") and _p("hole_d_min_mm") <= 2 * f["radius_mm"] <= _p("hole_d_max_mm"):
                by.setdefault((round(x, 2), round(y, 2), round(f["radius_mm"], 3)), []).append(i)
    got = []
    for (x, y, r), idx in by.items():
        lo, hi = min(v.fb[i][0][2] for i in idx), max(v.fb[i][1][2] for i in idx)
        own = [i for i in idx if v.fb[i][0][2] < lo + 0.05]
        hi = max(v.fb[i][1][2] for i in own)
        if sum(v.geom["faces"][i]["area_mm2"] for i in own) < PN.WALL_FRAC * 2 * math.pi * r * (hi - lo):
            continue
        into = min(_p("pin_in_max_mm"), _p("pin_in_frac") * (hi - lo))
        low = min(b[0][2] for b in v.fb)
        if into < _p("pin_in_min_mm") or not _clear(v, x, y, r, low, lo + into, own):       # 从最低处到销头，孔里、孔下都不能有东西
            continue
        got.append((lo, PN.Hole(x, y, 2 * r, lo, into)))
    return min(got, key=lambda q: (q[1].d > EP.SPIGOT_OVER_MM, round(q[0], 2), -q[1].d), default=(0, None))[1]      # 50 mm 以内的先用


def ring(v: EC.View, h: PN.Hole) -> list[tuple[float, float, float, int, tuple]]:
    """沿圆周每个角度一个点：托的那一层上，正上方能压、离环的内外边最远的。[(x, y, 压紧面高, 压紧面号, 朝外的方向)]"""
    e, m = v.ends[0], _p("ring_margin_mm") - EC.CHORD_MM
    far = max(math.dist(q, (h.x, h.y)) for i in e.faces for q in v.poly(i)[0])
    out = []
    big = h.d > EP.SPIGOT_OVER_MM                           # 大孔的轴头粗：角度找细一点（落在齿上），支承往外让
    for q in range(0, 360, BIG_STEP_DEG if big else int(_p("ring_step_deg"))):
        o = (math.cos(math.radians(q)), math.sin(math.radians(q)))
        run: list[list[tuple]] = [[]]
        r = h.d / 2 + m
        while r <= far - m:
            p = (h.x + r * o[0], h.y + r * o[1])
            top = EC.column(v, p, e, m)
            if top is None:
                if run[-1]:
                    run.append([])
            else:
                run[-1].append((*p, top[1], top[0], o))
            r += 1.0
        best = max(run, key=lambda w: (len(w), math.dist(w[0][:2], (h.x, h.y)) if w else 0.0))
        if best:
            room = [q for q in best if math.dist(q[:2], (h.x, h.y)) >= h.d / 2 + BIG_ROOM_MM]
            if not big:
                out.append(best[len(best) // 2])
            elif room:
                out.append(room[len(room) // 4])
    return out


def triples(pts: Sequence[tuple], c) -> list[tuple]:
    """三个支承：离中心最近的边越远越稳；围不住的不要"""
    out = []
    n = len(pts)
    for i in range(n):
        for j in range(i + 1, n):
            for k in range(j + 1, n):
                t = (pts[i], pts[j], pts[k])
                if (g := PN._margin(t, c)) >= _p("cog_margin_mm"):
                    out.append((-round(g, 2), i, j, k, t))
    out.sort(key=lambda q: q[:4])
    keep: list[tuple] = []
    for *_, t in out:
        if all(len(set(t) & set(o)) < 2 for o in keep):
            keep.append(t)
        if len(keep) >= _p("layout_try"):
            break
    return keep


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    _, dx = kind
    t, e, h = EC.Try(), v.ends[0], dx
    if w := EC._supports(t, v, [(q[0], q[1], e.z) for _, q in pts], pool, plate, pl):
        return w
    low = min(b[0][2] for b in v.fb)                        # 销座从最低处下面托着销，低的那层零件悬空
    mk, D = EP.pin_seat("round", h.d, h.depth - low + h.into, low, plate)
    if mk.comp is None:
        return mk.why
    cid, top, tip = mk.comp["id"], low - 1.0, h.depth + h.into
    body = EC._round_boxes(h.x, h.y, D / 2, 0.0, top)
    if any(EC._hits(v, q) for q in body):
        return "圆柱销座碰到零件别的地方"
    if any(A._overlap(q, b) for q in body for p in t.pieces for b in p.boxes):
        return "圆柱销座碰到支承"
    t.made[cid] = mk.comp
    pin = A.Box((h.x - h.d / 2, h.y - h.d / 2, top), (h.x + h.d / 2, h.y + h.d / 2, tip))
    t.pieces.append(S.Piece("圆柱销座", cid, "locating_pin_round", "locate", (EC._cell(pl, h.x, h.y),), (h.x, h.y, 0.0), 0, (*body, pin), "圆柱销座", True, mk.why))
    for i, n in enumerate(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))):
        t.rows.append(M.Row(f"圆柱销-{i + 1}", "locate", M.contact_of("locating_pin_round"), (h.x, h.y, h.depth + h.into / 2), n, cid, "locating_pin_round", True, False))
    t.steps.append(f"圆柱销座 {S.short(cid)}（要做）：定位段插进底板的定位孔，拧紧，圆柱销插在顶面孔里，锁顶丝")
    t.geo.append(f"圆柱销座与零件的中心孔 Ø{h.d:g}：名义相等，配合出图定；伸进孔 {h.into:.3g} mm，不按包络查")
    if e.z - low > EC.GAP_MM:
        t.steps.append(f"支承托在比最低处高 {e.z - low:.4g} mm 的那一层端面上，低的那层悬空，不要垫")
    st = EC._straps(t, v, [q for _, q in pts], pool, plate, pl, cache_, (float(F.DRILL_LENGTHS[-1]), float(F.DRILL_WIDTHS[-1])))
    return st if isinstance(st, str) else (t, st)


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None) -> S.Placement:
    """按模板放件，参数同 endcyl.place。先试 M12 的底板再试 M16；倍数到了 need 就停，都不到取最大的"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm"):
        out.why.append(F4.NO_COG)
        return out
    pool, why, best, tried = S._pool(comps, cands), [], None, 0
    lays = []
    for v in views(geom):
        if (h := bore(v)) is None:
            continue
        if ts := triples(ring(v, h), v.ends[0].c):
            lays.append((v, h, ts))
        else:
            why.append("端面上找不到三个围得住中心、上下一路是实体的支承点")
    if not lays:
        out.why += list(dict.fromkeys(why)) or ["没有在零件中间、孔壁完整、从端面插得进销的孔"]
        return out
    # 压紧点离中心远的先：同样的力，止转、止翻的本事大
    lays.sort(key=lambda q: -round(max(math.dist(p[:2], (q[1].x, q[1].y)) for p in q[2][0]), 0))
    done = False
    for first in sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2]):
        plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
        i = A.plate_info(plate)
        pl = replace(i, W=i.L, y0=i.x0, ny=i.nx, py=i.px)
        cache_: dict = {"force_need_n": strap_force_n, "series": series}
        for v0, h0, ts in lays:
            low, bad = min(b[0][2] for b in v0.fb), 0
            hang = v0.ends[0].z - low                       # 低的那层垂下多少：下面要放得下销座
            hs = {*EC._heights("", v0, pool, plate), *EP.raises(PN.RAISE_MM), *(float(EP.raised(hang + EP.POST_H_MIN_MM + q)) for q in (0.0, 10.0))}
            for zs in sorted(q for q in hs if q - hang >= EP.POST_H_MIN_MM - 1e-9):
                d = (-h0.x, -h0.y, zs - v0.ends[0].z)
                v, n_ok = EC.moved(v0, d), 0
                h = replace(h0, x=0.0, y=0.0, depth=h0.depth + d[2])
                for t3 in ts:
                    if bad >= _p("fail_max") and not n_ok:
                        break
                    pts = [(replace(v.ends[0], c=(0.0, 0.0)), (p[0] + d[0], p[1] + d[1], p[2] + d[2], p[3], p[4])) for p in t3]
                    got = EC._finish(fid, ("BP", h), v, pts, plate, pool, None, 0.0, cache_, _build, WORDS, pl)
                    tried += 1
                    if isinstance(got, str):
                        why.append(got)
                        bad += 1
                        continue
                    n_ok += 1
                    s = hold(got) if hold else None
                    if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                        best = (s, got)
                    done = hold is None or need is not None and s is not None and s >= need
                    if done:
                        break
                if n_ok or bad >= _p("fail_max"):
                    break
            if done:
                break
        if done:
            break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["放不下"]
        return out
    best[1].notes += [f"一孔一面的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
    return best[1]


__all__ = ["bore", "place", "ring", "table", "triples", "views"]

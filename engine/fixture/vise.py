"""平口钳夹一对平行侧面的直接模板（ADR-0260 S26，规则表 scheme-vise）：零件小、摆不开压板时用。

底面放在两条平行垫铁上（够高的直接放在导轨面上），一个侧面靠固定钳口，活动钳口从对面夹紧。钳口和零件碰到的那一块按四个角上的点算：
活动钳口四点各分四分之一的夹紧力，正对着的固定钳口四点是反力。沿钳口方向不定位（规则表写明豁免）。
坐标：x 沿钳口，y 是夹紧方向，z = 0 是钳身底面。平口钳装在机床工作台上，没有底板。确定性，纯函数。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from engine.fixture import assemble as A
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import flat4 as F4
from engine.fixture import matrices as M
from engine.fixture import scheme as S

table = M.vise_table
SIDE_MM = 50.0                      # 查碰撞、画图时钳口往外算多厚：说明书没给，只要比零件伸出来的部分大
GRID = 24                           # 找接触点：每个方向分多少格


def _p(name: str):
    return table()["params"][name]["value"]


def vises(comps: Mapping) -> list[Mapping]:
    return sorted((c for c in comps.values() if c["params"]["element_kind"]["value"] == "vise" and len(c["params"].get("push_face_height_range_mm", {}).get("value") or ()) == 2), key=lambda c: c["id"])


def pairs(v: EC.View) -> list[tuple[dict, dict]]:
    """能夹的一对侧面：法向 +y 的一组共面平面和法向 −y 的一组，两组都在外侧相背；面积大的先"""
    by: dict[tuple, list[int]] = {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "plane" and abs(abs(n := S._rot(v.m, f["normal"])[1]) - 1) < 1e-6:
            by.setdefault((round(n), round(v.fb[i][0][1], 2)), []).append(i)
    fs = v.geom["faces"]
    side = [{"s": s, "at": v.fb[idx[0]][0][1], "faces": idx, "area": sum(fs[i]["area_mm2"] for i in idx)} for (s, _), idx in by.items()]
    out = [(a, b) for a in side for b in side if a["s"] > 0 > b["s"] and a["at"] > b["at"] + 1.0]
    return sorted(out, key=lambda q: (-round(min(q[0]["area"], q[1]["area"]), 1), -q[0]["at"], q[1]["at"]))


def corners(v: EC.View, a: Mapping, b: Mapping, zs: tuple[float, float], half: float, solid) -> list[tuple[float, float]] | None:
    """两侧正对着、都是平面、中间一路实体的那一块的四个角 [(x, z)]：下面两点、上面两点。找不到返回 None"""
    e = float(_p("edge_mm"))
    pa, pb = ([S._face_poly(v.geom, i, v.m, v.off, 1) for i in q["faces"]] for q in (a, b))
    lo, hi = max(min(v.fb[i][0][0] for i in q["faces"]) for q in (a, b)), min(max(v.fb[i][1][0] for i in q["faces"]) for q in (a, b))
    x0, x1, z0, z1 = max(lo, -half) + e, min(hi, half) - e, zs[0] + e, zs[1] - e
    if x1 - x0 < _p("patch_min_mm") - 1e-9 or z1 < z0 - 1e-9:
        return None
    xs, zz = [x0 + (x1 - x0) * k / GRID for k in range(GRID + 1)], [z0 + (z1 - z0) * k / 8 for k in range(9)] if z1 - z0 > 0.5 else [(z0 + z1) / 2]
    on = lambda polys, p: any(S._inside(p, q, e - 0.01) for q in polys)

    def ok(x: float, z: float) -> bool:
        return on(pa, (x, z)) and on(pb, (x, z)) and (solid is None or solid(v, (x, a["at"], z), (x, b["at"], z)))
    good = [(x, z) for z in zz for x in xs if ok(x, z)]
    if not good:
        return None
    mid_x = (min(q[0] for q in good) + max(q[0] for q in good)) / 2
    k = (x1 - x0) / max(z1 - z0, 1.0)                       # 横竖拉到一样重要，再找四个角
    pick = [max(good, key=lambda q: (round(sx * (q[0] - mid_x) + sz * q[1] * k, 6), sx * q[0])) for sz, sx in ((-1, -1), (-1, 1), (1, -1), (1, 1))]
    if pick[1][0] - pick[0][0] < _p("patch_min_mm") - 1e-9:
        return None
    return pick


def rests(v: EC.View, strips: Sequence[tuple[float, float]]) -> list[tuple[float, float]] | None:
    """底面落在垫铁（或导轨面）上的点：每条上取沿钳口方向最远的两点；重心要在里面"""
    e = v.ends[0]
    polys, m = [v.poly(i) for i in e.faces], 1.0
    lo, hi = min(v.fb[i][0][0] for i in e.faces), max(v.fb[i][1][0] for i in e.faces)
    L = float(_p("parallel_len_mm")) / 2
    pts = []
    for y0, y1 in strips:
        got = [(x, y) for k in range(GRID * 2 + 1) for x in [max(lo, -L) + 1 + (min(hi, L) - max(lo, -L) - 2) * k / (GRID * 2)] for y in [(y0 + y1) / 2] if any(S._inside((x, y), q, m) for q in polys)]
        if not got:
            return None
        pts += [min(got), max(got)] if max(got)[0] - min(got)[0] > 1.0 else [min(got)]
    c = S._rot(v.m, v.geom["centroid_mm"])
    if len(pts) < 3 or not S._inside((c[0] + v.off[0], c[1] + v.off[1]), ([pts[0], pts[1], *reversed(pts[2:])], []), float(_p("cog_margin_mm"))):
        return None
    return pts


def _boxes(vise: Mapping, y_fix: float, y_mov: float) -> tuple[A.Box, ...]:
    """平口钳：钳身、固定钳口、活动钳口。固定钳口在 +y 边。钳身在 y 方向放在哪，说明书没给，按固定钳口靠一头画，只影响画图"""
    q = {k: vise["params"][k]["value"] for k in ("jaw_width_mm", "length_mm", "width_mm", "push_face_height_range_mm")}
    w, L, W, (bed, top) = q["jaw_width_mm"] / 2, q["length_mm"], q["width_mm"] / 2, q["push_face_height_range_mm"]
    return (A.Box((-W, y_fix + SIDE_MM - L, 0.0), (W, y_fix + SIDE_MM, bed)), A.Box((-w, y_fix, bed), (w, y_fix + SIDE_MM, top)), A.Box((-w, y_mov - SIDE_MM, bed), (w, y_mov, top)))


def _put(fid: str, v: EC.View, a: Mapping, b: Mapping, h: float, vise: Mapping, solid) -> S.Placement | str:
    bed, top = vise["params"]["push_face_height_range_mm"]["value"]
    w, half = a["at"] - b["at"], vise["params"]["jaw_width_mm"]["value"] / 2
    z0 = bed + h
    body = _boxes(vise, a["at"], b["at"])
    if any(EC._hits(v, q) for q in body[1:]):
        return "零件有凸出来的地方顶着钳口，侧面贴不上"
    th = float(_p("parallel_mm"))
    if h > 0:
        if w < 2 * th + 2:
            return f"夹持宽度 {w:.4g} mm，下面放不下两条 {th:g} mm 厚的平行垫铁"
        strips = [(b["at"] + 0.5, b["at"] + 0.5 + th), (a["at"] - 0.5 - th, a["at"] - 0.5)]
    else:
        strips = [(b["at"] + 0.5, b["at"] + min(2.0, w / 4)), (a["at"] - min(2.0, w / 4), a["at"] - 0.5)]
    lo = v.ends[0].z
    pts = rests(v, strips)
    if pts is None:
        return "底面搁不到两条垫铁上，或者重心不在垫铁之间"
    pk = corners(v, a, b, (lo, top), half, solid)
    if pk is None:
        return "钳口高度里，两个侧面没有正对着、一路实心的地方"
    out, vid = S.Placement(fid), vise["id"]
    out.ok, out.plate, out.plate_comp, out.rotation, out.offset = True, vid, dict(vise), v.m, v.off
    fb = [tuple(f(q[j][k] for q in v.fb) for k in range(3)) for j, f in ((0, min), (1, max))]
    out.part_boxes = [A.Box(*fb)]
    out.pieces = [S.Piece("平口钳", vid, "vise", "clamp", (), (0.0, 0.0, 0.0), 0, body, "平口钳", False, "装在机床工作台上")]
    if h > 0:
        mk = EP.parallel_pair(h, float(_p("parallel_len_mm")), th)
        out.designed[mk.comp["id"]] = mk.comp
        L = float(_p("parallel_len_mm")) / 2
        for k, (y0, y1) in enumerate(strips):
            out.pieces.append(S.Piece(f"平行垫铁{k + 1}", mk.comp["id"], "spacer", "support", (), (0.0, (y0 + y1) / 2, bed), 0, (A.Box((-L, y0, bed), (L, y1, z0)),), f"平行垫铁{k + 1}", True, mk.why))
    sup = out.pieces[1].comp_id if h > 0 else vid
    rows = [M.Row(f"垫铁{k + 1}" if h > 0 else f"导轨面{k + 1}", "support", "point", (x, y, z0), (0.0, 0.0, 1.0), sup, "spacer" if h > 0 else "vise", k < 3) for k, (x, y) in enumerate(pts)]
    ya, yb = a["at"], b["at"]
    rows += [M.Row(f"固定钳口{k + 1}", "locate", "point", (x, ya, z), (0.0, -1.0, 0.0), vid, "vise", k < 2) for k, (x, z) in enumerate(pk)]
    rows += [M.Row(f"活动钳口{k + 1}", "clamp", "clamp_point", (x, yb, z), (0.0, 1.0, 0.0), vid, "vise", False) for k, (x, z) in enumerate(pk)]
    t = float(vise["params"]["max_tightening_torque_nm"]["value"])
    f = CR.vise_force(t) * float(_p("force_low")) / len(pk)
    out.straps[vid] = {"vise": vid, "torque": t, "points": len(pk)}
    out.clamp_force_n = [f] * len(pk)
    out.clamp_force = [f"活动钳口{k + 1}：手柄拧 {t:g} N·m 时说明书给的夹紧力 {CR.vise_force(t):.0f} N，按 {_p('force_low'):.0%} 算，四点平分，每点 {f:.0f} N" for k in range(len(pk))]
    out.system = _system(v.geom, vid, out.pieces, rows)
    out.axis = (((pk[0][0] + pk[1][0]) / 2, (ya + yb) / 2, z0), (0.0, 0.0, 1.0))
    out.by_geometry = [f"两个侧面和钳口面贴合：开口 {w:.4g} mm，夹持高度 {top - z0:.4g} mm，零件顶面高出钳口 {fb[1][2] - top:.4g} mm"]
    out.steps = [f"平口钳 {vise['model']} 装在机床工作台上，用键或百分表找正固定钳口，安装孔位置照说明书图 5",
                 *([f"导轨面擦干净，靠两边钳口各放一条高 {h:g} mm 的平行垫铁"] if h > 0 else ["导轨面擦干净"]),
                 f"零件转成图上的方向，底面落在{'垫铁' if h > 0 else '导轨面'}上，侧面贴紧固定钳口，沿钳口方向按图放在中间",
                 f"转手柄夹紧，力矩照单子上的表，边夹边用铜棒轻敲零件顶面，{'两条垫铁都抽不动' if h > 0 else '底面贴实'}为止"]
    return out


def _system(geom: Mapping, vid: str, pieces, rows) -> M.System:
    s = M.System(M.part_matrix(geom) if "edges" in geom else None)
    s.nodes.append(vid)
    for p in pieces[1:]:
        n = f"{p.comp_id}@{p.name}"
        s.nodes.append(n)
        s.links.append(M.Link(vid, n, "stack", "放在钳身导轨面上"))
    s.rows = list(rows)
    return s


def heights(v: EC.View, bed: float, top: float) -> list[float]:
    """垫多高：0 或 5 mm 一档，夹得深的先；顶面要高出钳口，夹持面不能太浅"""
    H = max(b[1][2] for b in v.fb) - v.ends[0].z
    st, lo = float(_p("parallel_step_mm")), float(_p("parallel_min_mm"))
    hs = [0.0, *(lo + st * k for k in range(math.ceil((top - bed - lo) / st)))]
    return [h for h in hs if bed + h + H >= top + _p("expose_mm") - 1e-9 and top - bed - h >= _p("grip_min_mm") - 1e-9]


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None, firm=None) -> S.Placement:
    """按模板放件，参数同 site.place（底板、压板的几样用不着）。倍数到了 need 就停，都不到取最大的"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm"):
        out.why.append(F4.NO_COG)
        return out
    why, best, tried = [], None, 0
    solid = None if firm is None else lambda v, p, q: firm.solid(firm._back(v, p), firm._back(v, q))
    lays = [(z, replace(q, exact=None if firm is None else firm.hits)) for z in vises({**(cands or {}), **comps}) for u in F4.views(geom) for q in (u, F4.turned(u))]
    done = lambda s: hold is None or need is not None and s is not None and s >= need
    for vise, v0, (a, b) in ((z, u, q) for z, u in lays for q in pairs(u)):
        if best is not None and done(best[0]):
            break
        (bed, top), wide = vise["params"]["push_face_height_range_mm"]["value"], vise["params"]["jaw_opening_range_mm"]["value"][1]
        if a["at"] - b["at"] > wide:
            why.append(f"夹持宽度 {a['at'] - b['at']:.4g} mm，钳口最大只能开到 {wide:.4g} mm")
            continue
        x0, x1 = max(min(v0.fb[i][0][0] for i in q["faces"]) for q in (a, b)), min(max(v0.fb[i][1][0] for i in q["faces"]) for q in (a, b))
        hs = heights(v0, bed, top)
        if not hs:
            why.append("零件太矮，夹稳了顶面就不高出钳口")
        for h in hs:
            d = (-(x0 + x1) / 2, -(a["at"] + b["at"]) / 2, bed + h - v0.ends[0].z)
            got = _put(fid, EC.moved(v0, d), a | {"at": a["at"] + d[1]}, b | {"at": b["at"] + d[1]}, h, vise, solid)
            tried += 1
            if not isinstance(got, str) and firm is not None and firm.exact is not None and (hit := firm.exact(got)):
                got = "精确复核没过：" + "；".join(hit[:2])
            if isinstance(got, str):
                why.append(got)
                continue
            s = hold(got) if hold else None
            if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                best = (s, got)
            if done(s) or (s or 0.0) < 0.5 * (best[0] or 0.0):      # 越垫越浅，差得多了就不再往上试
                break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["没有一对平行、够大、正对着的侧面，平口钳夹不住"]
        return out
    best[1].notes += [f"平口钳的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
    return best[1]


__all__ = ["corners", "heights", "pairs", "place", "rests", "table", "vises"]

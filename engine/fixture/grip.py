"""卡盘、软钳口两族模板共用的（ADR-0260 S27）：六个朝下的方向、连接矩阵、挑摆法和选力矩。确定性，纯函数。"""

from __future__ import annotations

import copy
import itertools
from collections.abc import Callable, Iterable, Mapping

from engine.fixture import assemble as A
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import matrices as M
from engine.fixture import scheme as S


def views(geom: Mapping) -> list[EC.View]:
    """六个朝下的方向，不要求有底面"""
    out = []
    for k, sg in itertools.product(range(3), (-1.0, 1.0)):
        m = S._frame([sg * (q == k) for q in range(3)], 2, -1.0)
        fb = [EC._face_box(f, m) for f in geom["faces"]]
        if any(b is None for b in fb):
            return []
        cover = [A.Box(*(tuple(g(p[j] for p in q) for j in range(3)) for g in (min, max))) for b in geom["cover"]["boxes"] for q in [[S._rot(m, p) for p in b]]]
        out.append(EC.View(geom, m, (0.0, 0.0, 0.0), [EC.End((0.0, 0.0), 0.0, 0.0, min(b[0][2] for b in fb), (), (), (0.0, 0.0))], fb, cover))
    return out


def system(geom: Mapping, base: str, pieces, rows, how: str) -> M.System:
    s = M.System(M.part_matrix(geom) if "edges" in geom else None)
    s.nodes.append(base)
    for p in pieces[1:]:
        n = f"{p.comp_id}@{p.name}"
        s.nodes.append(n)
        s.links.append(M.Link(base, n, "bolt", how))
    s.rows = list(rows)
    return s


def set_torque(p: S.Placement, share: float) -> None:
    """手柄（扳手）拧到最大力矩的几成，夹紧力的下限跟着变"""
    cid, s = next(iter(p.straps.items()))
    p.straps[cid] = {k: v for k, v in s.items() if k != "rated"} | {"torque": round(share * s["max"], 1)}
    f, n = CR.press_min(p.straps[cid]), sum(r.role == "clamp" for r in p.system.rows)
    p.clamp_force_n = [f] * n
    p.clamp_force = [f"手柄拧 {p.straps[cid]['torque']:g} N·m（最大 {s['max']:g}），每个接触点至少 {f:.0f} N"] * n


def tune(p: S.Placement, hold, shares, enough: float) -> float | None:
    """从小到大试力矩：夹得住的倍数到 enough 就停，都不到用倍数最大的一档"""
    steps, best = list(p.steps), None
    keep = ("steps", "straps", "clamp_force_n", "clamp_force", "f3")
    for q in shares:
        p.steps = list(steps)
        set_torque(p, q)
        s = hold(p)
        if s is None or best is None or s > best[0] + 1e-6:
            best = (s, {k: copy.copy(getattr(p, k, None)) for k in keep})
        if s is None or s >= enough:
            break
    for k, x in best[1].items():
        setattr(p, k, x)
    return best[0]


def search(fid: str, geom: Mapping, table: Mapping, lays: Callable[[EC.View, list[str]], Iterable[S.Placement]], hold, need: float | None, firm, none: str) -> S.Placement:
    """每个方向的每种摆法：选一档力矩，倍数到 need 就停；都不到取最大的"""
    out, ent = S.Placement(fid), next(e for e in table["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm") or firm is None:
        out.why.append(none if firm else "没给零件实体，爪碰不碰得到零件查不了")
        return out
    why, best, tried = [], None, 0
    p = lambda k: table["params"][k]["value"]
    enough = None if need is None else need / p("stop_margin") * p("enough")
    for v in views(geom):
        for q in lays(v, why):
            tried += 1
            s = tune(q, hold, p("torque_shares"), enough if enough is not None else float("inf")) if hold else None
            if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                best = (s, q)
            if hold is None or need is not None and s is not None and s >= need:
                break
        if best is not None and (hold is None or need is not None and best[0] is not None and best[0] >= need):
            break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or [none]
        return out
    best[1].notes += [f"模板 {fid}：试了 {tried} 种摆法", ent["condition"]]
    return best[1]


__all__ = ["search", "set_torque", "system", "tune", "views"]

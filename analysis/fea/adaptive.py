"""按误差自动加密（细则-F14 决定 4，ADR-0308）：线性静力、四面体、没有接触。

每一轮：算 → 估计各单元误差（errest）→ 按“误差均摊”定每处的单元尺寸 → 整体重划 → 再算；直到总误差达到目标、轮数用完、
或者下一轮会超过单元上限 / 人说不算。误差降不下去的奇异点到了最小尺寸就不再加密，单独列出来。
"""

from __future__ import annotations

import copy
import math

import numpy as np

from analysis.fea import errest, geometry, trust


def _regions(parts: list[dict], skip: list[np.ndarray], h: float) -> list[dict]:
    """到了最小尺寸、误差仍大的单元聚成几处（相距 h 以内算一处），按误差从大到小最多 8 处"""
    out: list[dict] = []
    c = np.concatenate([p["center"][s] for p, s in zip(parts, skip)])
    e = np.concatenate([p["e2"][s] for p, s in zip(parts, skip)])
    for i in np.argsort(-e):
        hit = next((r for r in out if math.dist(r["at_mm"], c[i]) <= h), None)
        if hit:
            hit["elements"] += 1
        elif len(out) < 8:
            out.append({"at_mm": [round(float(x), 3) for x in c[i]], "elements": 1})
    return out


def run(inner: dict, ccx: str, spec: dict, tol: float) -> tuple[list[dict], dict, dict, list[dict], list[str]]:
    """返回 (各轮的结果, 最后一轮结果, 表面结果, 核查项, 说明)"""
    from analysis.fea import scale, solve

    target, rounds = float(spec.get("target_error_ratio", 0.05)), int(spec.get("max_rounds", 4))
    limit = min(int(inner.get("max_elements") or solve.ERROR_MAX_ELEMENTS), solve.ERROR_MAX_ELEMENTS)
    cur, runs, hist, h0, stop, surface = inner, [], [], None, None, None
    goal = target
    parts, skip = [], []
    for k in range(rounds + 1):
        solve.stage("静力：初始网格" if k == 0 else f"按误差加密：第 {k} 轮")
        try:
            stats, surface_k, aux = solve.solve_bodies(cur["bodies"], cur, ccx)
        except (solve.TooBig, RuntimeError) as e:
            if not runs:
                raise
            stop = f"第 {k} 轮没算成（{e}）"
            break
        parts = aux.pop("error_parts") or []
        if not parts or not (stats.get("error_estimate") or {}).get("error_ratio"):
            if runs:
                stop = "读不到误差估计"
                break
            return [stats], stats, surface_k, [trust.item("按误差加密", trust.UNKNOWN, "没有得到误差估计，没有做自动加密",
                                                          "改用三层网格收敛核查（去掉自动加密）")], []
        stats["_aux"] = aux
        surface = surface_k
        runs.append(stats)
        h0 = h0 or aux["body_h_mm"]
        skip = errest.at_floor(parts, target, h0)
        est = errest.summary(parts, skip)
        stats["error_estimate"] = est
        hist.append({"round": k, "nodes": stats["nodes"], "elements": stats["elements"], **est,
                     "vm_max_mpa": stats["vm_max_mpa"], "u_max_mm": stats["u_max_mm"]})
        done = est["error_ratio_elsewhere"] <= target
        if done and len(runs) >= 2 and _change(runs, "vm_max_mpa") <= tol and _change(runs, "u_max_mm") <= tol:
            break
        if k == rounds:
            stop = None if done else f"做满 {rounds} 轮"
            break
        if done:                                          # 误差够小了，但最大应力还没有前后两轮可比：目标减半再做一轮
            goal = min(goal, est["error_ratio_elsewhere"]) / 2
        elif k and est["error_ratio_elsewhere"] < 1.5 * target:    # 差一点：均摊值按差的比例再收紧，否则会停在目标上方不动
            goal = min(goal, target) * min(0.9, target / est["error_ratio_elsewhere"])
        fields, n_next = errest.next_sizes(parts, goal, h0)
        if n_next > limit:
            stop = f"下一轮约要 {n_next} 个单元，超过上限 {limit}"
            break
        avail = solve.available_mb()
        n_nodes = int(n_next * stats["nodes"] / max(stats["elements"], 1))
        if avail is not None and solve.estimate_mb("SPOOLES", n_nodes) > solve.MEM_DIRECT_SHARE * avail:
            stop = f"下一轮约 {n_nodes} 个节点，内存不够"
            break
        sec = (stats.get("solve_seconds") or 0.0) * max(n_next / max(stats["elements"], 1), 1.0) ** 1.6
        try:
            scale.confirm({"seconds": round(sec, 1), "nodes": n_nodes, "mb": None, "nonlinear": False},
                          f"按误差加密第 {k + 1} 轮", scale.LEVELS_ASK_SECONDS)
        except scale.Declined as e:
            stop = str(e)
            break
        cur = copy.copy(inner)
        cur["bodies"] = [dict(b, size_field=f) for b, f in zip(inner["bodies"], fields)]
        cur["exclude_h_mm"] = max(h0)                     # 各轮在同一个范围里取最大应力
    last = runs[-1]
    items, notes = _judge(runs, hist, parts, skip, target, tol, stop, inner, h0)
    last["adaptive"] = {"target_error_ratio": target, "rounds": hist, "reached": hist[-1]["error_ratio_elsewhere"] <= target,
                        "stopped_by": stop, "hard_spots": _regions(parts, skip, max(h0)) if any(s.any() for s in skip) else []}
    return runs, last, surface, items, notes


def _change(runs: list[dict], key: str) -> float:
    a, b = runs[-2][key], runs[-1][key]
    return abs(b - a) / max(abs(b), 1e-12)


def _judge(runs, hist, parts, skip, target, tol, stop, inner, h0) -> tuple[list[dict], list[str]]:
    from analysis.fea.study import _concave_edges

    eta = hist[-1]["error_ratio_elsewhere"]
    first = hist[0]["error_ratio"]
    items, notes = [], []
    if eta <= target:
        items.append(trust.item("网格误差", trust.PASS, f"总误差估计 {eta:.2%}，达到目标 {target:.0%}（开始时 {first:.2%}）",
                                error_ratio=eta, target_ratio=target))
    else:
        items.append(trust.item("网格误差", trust.UNKNOWN, f"总误差估计 {eta:.2%}，没有达到目标 {target:.0%}：{stop}",
                                "放宽单元上限或加密轮数，或把初始网格调细", error_ratio=eta, target_ratio=target))
    at = runs[-1]["vm_max_at"]
    d = geometry.distance_to_edges(at, _concave_edges(inner))
    spots = [np.linalg.norm(p["center"][s] - np.asarray(at, float), axis=1).min() for p, s in zip(parts, skip) if s.any()]
    near = bool(spots) and min(spots) <= max(h0) / 2
    dv = _change(runs, "vm_max_mpa") if len(runs) > 1 else None
    if near and d <= max(h0) / 2:
        items.append(trust.item("网格收敛（最大应力）", trust.FAIL,
                                f"最大应力在凹棱（没倒圆的内角）旁边（{d:.3g} mm），加密到最小尺寸误差仍降不下去：是应力奇异点，这一点的应力不能当设计依据",
                                "倒圆后再算，或只看离开它的应力", values=[r["vm_max_mpa"] for r in runs], concave_edge_distance_mm=d))
    elif near:
        items.append(trust.item("网格收敛（最大应力）", trust.UNKNOWN, "最大应力处单元已到最小尺寸，误差仍然偏大：是点、线载荷或支承边造成的奇异，或初始网格太粗",
                                "把初始网格调细一倍再算；仍然这样，就检查那里的载荷和支承", values=[r["vm_max_mpa"] for r in runs]))
    elif dv is None:
        items.append(trust.item("网格收敛（最大应力）", trust.UNKNOWN, "只算了一轮，没有前后两轮可比", "加大轮数或单元上限后重算"))
    else:
        ok = dv <= tol
        items.append(trust.item("网格收敛（最大应力）", trust.PASS if ok else trust.UNKNOWN,
                                f"最后两轮的最大应力相差 {dv:.2%}（{'≤' if ok else '大于'} {tol:.0%}）",
                                "" if ok else "增加加密轮数，或把初始网格调细", values=[r["vm_max_mpa"] for r in runs], change_ratio=dv))
    if len(runs) > 1:
        du = _change(runs, "u_max_mm")
        items.append(trust.item("网格收敛（最大位移）", trust.PASS if du <= tol else trust.UNKNOWN,
                                f"最后两轮的最大位移相差 {du:.2%}（{'≤' if du <= tol else '大于'} {tol:.0%}）",
                                "" if du <= tol else "增加加密轮数，或把初始网格调细", values=[r["u_max_mm"] for r in runs], change_ratio=du))
    if any(s.any() for s in skip) and not near:
        notes.append("有几处加密到最小尺寸误差仍降不下去（奇异点，位置见 hard_spots）：总误差没有把它们算进去，不要读那里的应力")
    return items, notes

"""程序输出圆弧（ADR-0180）：铣削工序里同一 Z、同一进给、XY 平面内的切削折线拟合成圆弧；FreeCAD 刀路里标了 `arc` 的真圆弧照写。

输出的圆弧动作：{"t": "arc", "x", "y", "z", "cx", "cy", "cw", "f"}——终点、绝对圆心、顺时针（G02）与否、进给。
拟合是确定性的纯函数：仿真用的程序（post.post）与正式程序（postproc.render）用同一个 `apply`，两边的圆弧一样。
判据：原折线每个顶点、每段中点到圆弧的距离都不超过允差；转向一致；单段圆心角不超过 180°；半径 0.5–5000 mm；至少 3 段才拟合。
螺旋（ADR-0307）：标了 `arc`（带 helix）且 Z 在变的一串切削段，核对终点在圆上、Z 随累加圆心角线性后写成带 Z 的圆弧（每段 ≤ 180°）；
只对 `helix_ok` 的家族（FANUC 写法家族、西门子）。
G18 / G19（ADR-0361）：同一 Y（或同一 X）、同一进给、Z 在变的一串切削段（平行精加工沿 X / Y 走的行）在 ZX（或 YZ）平面里拟合，
圆弧动作带 "plane": "xz" / "yz"，圆心 cx cz / cy cz；转向按 ISO：G18 在 (Z, X) 里、G19 在 (Y, Z) 里看顺时针为 G02。
只对 `planes_ok` 的家族（同螺旋）。
"""

from __future__ import annotations

import math

import numpy as np

FIT_TOL_MM = 0.002          # 缺省拟合允差（ADR-0180）
MIN_SEGS = 3                # 至少几段折线才拟合成一段圆弧
R_MIN, R_MAX = 0.5, 5000.0
MAX_SWEEP = math.pi         # 单段圆弧最大圆心角（180°）
_ZTOL = 1e-9


def ij(mv, start_xy, fmt) -> tuple[str, str]:
    """圆心相对**写出来的**起点（已按 fmt 舍入）的 I、J（书 28.5.3）。圆心只能落在舍入网格上：在离真圆心最近的网格点
    及其周围 8 个里，取写出来的起点、终点到它的半径差最小的（同样小取离真圆心近的）——半径差一般远小于 √2·舍入单位"""
    nd = len(fmt(0.1234567891).split(".")[1]) if "." in fmt(0.1234567891) else 0
    q = 10.0 ** -nd
    x0, y0 = float(fmt(start_xy[0])), float(fmt(start_xy[1]))
    x1, y1 = float(fmt(mv["x"])), float(fmt(mv["y"]))
    gx, gy = float(fmt(mv["cx"])), float(fmt(mv["cy"]))
    best = None
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            cx, cy = gx + dx * q, gy + dy * q
            k = (round(abs(math.hypot(x0 - cx, y0 - cy) - math.hypot(x1 - cx, y1 - cy)), 12), math.hypot(cx - mv["cx"], cy - mv["cy"]))
            if best is None or k < best[0]:
                best = (k, cx, cy)
    _, cx, cy = best
    return fmt(cx - x0), fmt(cy - y0)


HELIX_FAMILIES = ("fanuc", "gsk", "hnc", "siemens")     # 螺旋插补 G02 / G03 带 Z（ADR-0307）；海德汉要 CP IPA IZ、大隈是选配：照写直线


def helix_ok(cfg: dict | None) -> bool:
    """这家写不写螺旋插补（ADR-0307）：仿真用的程序与正式程序用同一个判断"""
    return (cfg or {}).get("family") in HELIX_FAMILIES


def planes_ok(cfg: dict | None) -> bool:
    """这家写不写 G18 / G19 平面圆弧（ADR-0361）：FANUC 写法家族、西门子；海德汉（CC 换轴）、大隈等照写直线"""
    return (cfg or {}).get("family") in HELIX_FAMILIES


PLANE_AXES = {"xy": ("x", "y"), "xz": ("z", "x"), "yz": ("y", "z")}      # 圆弧平面的 (第一轴, 第二轴)：ISO 转向在这个坐标系里看
PLANE_G = {"xy": "G17", "xz": "G18", "yz": "G19"}
PLANE_IJK = {"x": "I", "y": "J", "z": "K"}


def ijk(mv, pos, fmt) -> list[tuple[str, str]]:
    """圆弧的圆心增量字（ADR-0361）：XY → I J，ZX → I K，YZ → J K；舍入同 ij（圆心落在舍入网格上）"""
    pl = mv.get("plane", "xy")
    if pl == "xy":
        i, j = ij(mv, (pos["x"], pos["y"]), fmt)
        return [("I", i), ("J", j)]
    a, b = PLANE_AXES[pl]
    tmp = {"x": mv[a], "y": mv[b], "cx": mv["c" + a], "cy": mv["c" + b]}
    va, vb = ij(tmp, (pos[a], pos[b]), fmt)
    return sorted([(PLANE_IJK[a], va), (PLANE_IJK[b], vb)])


def enabled(cfg: dict | None) -> tuple[bool, float]:
    """后处理配置（resolved）里的 arcs：(开没开, 允差)"""
    a = (cfg or {}).get("arcs") or {}
    return bool(a.get("enabled")), float(a.get("fit_tol_mm") or FIT_TOL_MM)


def apply(prog: dict, tol: float = FIT_TOL_MM, helix: bool = False, planes: bool = False) -> dict:
    """返回一份新的程序：铣削工序（不含五轴联动）的折线拟合成圆弧，剩下的共线折点合并；原程序不动。
    helix：标注的螺旋段写成带 Z 的圆弧（ADR-0307）；planes：同 Y / 同 X 的竖直折线拟合成 G18 / G19 圆弧（ADR-0361）"""
    out = {**prog, "ops": []}
    for op in prog.get("ops") or []:
        if op.get("simul5") or not op.get("moves"):
            out["ops"].append(op)
            continue
        pl = planes and not op.get("frame")            # 倾斜面里先不写 G18 / G19（ADR-0361 第 5 条）
        out["ops"].append({**op, "moves": merge_lines(fit(op["moves"], tol, helix, pl), tol)})
    return out


LATHE_RTOL_MM = 0.005        # 车削圆弧沿半径方向离折线的上限（ADR-0373）：车削比对（sim.simulate_turn）按半径、允差 0.01，留一半
LATHE_FAMILIES = ("fanuc", "gsk", "hnc", "siemens", "okuma")     # 车削圆弧 G02 / G03 X Z I K（ADR-0373）；发格、NUM 圆弧写法没做（同铣削，ADR-0180）


def lathe_ok(cfg: dict | None) -> bool:
    """这家车床写不写圆弧（ADR-0373）：仿真用的程序与正式程序用同一个判断"""
    return (cfg or {}).get("family") in LATHE_FAMILIES


def apply_lathe(prog: dict, tol: float = FIT_TOL_MM) -> dict:
    """车削程序：切削折线在 (Z, 半径) 平面拟合成圆弧（ADR-0373）；固定循环展开的那几段不动（循环自己出轮廓），循环下标跟着改。
    车铣的铣削段、双主轴交接、走心机送料段不动。原程序不动"""
    out = {**prog, "ops": []}
    for op in prog.get("ops") or []:
        if op.get("interp") or op.get("twin") or op.get("swiss") or not op.get("moves"):
            out["ops"].append(op)
            continue
        cyc = op.get("cycles") or []
        locked = {i for c in cyc for i in range(c["i0"], c["i1"])}
        moves, idx = _fit_lathe(op["moves"], tol, locked)
        op2 = {**op, "moves": moves}
        if cyc:
            op2["cycles"] = [{**c, "i0": idx[c["i0"]], "i1": idx[c["i1"]]} for c in cyc]
        out["ops"].append(op2)
    return out


def _lathe_feed(mv, k, locked):
    return mv.get("t") == "feed" and "x" in mv and "z" in mv and not mv.get("comp") and k not in locked


def _fit_lathe(moves, tol, locked):
    """→ (新动作表, 旧下标 → 新下标)。圆弧动作：t = arc、x（直径）z 终点、cz cr 圆心（Z、半径）、cw（在 Z 向右、半径向上的平面里看）"""
    out: list[dict] = []
    idx: dict[int, int] = {}
    pos = None                                     # (z, 半径)
    k, n = 0, len(moves)
    while k < n:
        mv = moves[k]
        idx[k] = len(out)
        if pos is None or not _lathe_feed(mv, k, locked):
            out.append(mv)
            if mv.get("t") in ("rapid", "feed", "thread") and "x" in mv and "z" in mv:
                pos = (mv["z"], mv["x"] / 2)
            elif mv.get("t") != "comment":
                pos = None
            k += 1
            continue
        f0, e = mv.get("f"), k
        while e < n and _lathe_feed(moves[e], e, locked) and moves[e].get("f") == f0:
            idx[e] = len(out)
            e += 1
        run = moves[k:e]
        if len(run) < MIN_SEGS:
            out += run
        else:
            P = np.array([pos] + [(m["z"], m["x"] / 2) for m in run], float)
            last = 0
            for i, j, cz, cr, cw in _arc_runs(P, tol, LATHE_RTOL_MM):
                out += run[last:i]
                m = run[j - 1]
                out.append({"t": "arc", "x": m["x"], "z": m["z"], "cz": float(cz), "cr": float(cr), "cw": bool(cw), "f": m.get("f")})
                last = j
            out += run[last:]
        pos = (run[-1]["z"], run[-1]["x"] / 2)
        k = e
    idx[n] = len(out)
    return out, idx


def lathe_ik(mv, start, fmt) -> tuple[str, str]:
    """车削圆弧的 I（半径值）、K：圆心相对**写出来的**起点（X 直径、Z 按 fmt 舍入），与 ij 同样在舍入网格的 9 个点里取
    写出来的起点、终点到圆心半径差最小的；I、K 本身落在网格上，回读的圆心就是这里选的（ADR-0373）"""
    nd = len(fmt(0.1234567891).split(".")[1]) if "." in fmt(0.1234567891) else 0
    q = 10.0 ** -nd
    z0, r0 = float(fmt(start[1])), float(fmt(start[0])) / 2
    z1, r1 = float(fmt(mv["z"])), float(fmt(mv["x"])) / 2
    bi, bk = round((mv["cr"] - r0) / q), round((mv["cz"] - z0) / q)
    best = None
    for di in (-1, 0, 1):
        for dk in (-1, 0, 1):
            i, kk = (bi + di) * q, (bk + dk) * q
            cr, cz = r0 + i, z0 + kk
            key = (round(abs(math.hypot(z0 - cz, r0 - cr) - math.hypot(z1 - cz, r1 - cr)), 12), math.hypot(cz - mv["cz"], cr - mv["cr"]))
            if best is None or key < best[0]:
                best = (key, i, kk)
    return fmt(best[1]), fmt(best[2])


def _line_ok(P, i, j, tol):
    """P[i+1..j-1] 都在线段 P[i]→P[j] 上（距离 ≤ tol）且顺着走（投影单调、不回头）"""
    a, b = P[i], P[j]
    d = b - a
    L2 = float(d @ d)
    if L2 < 1e-18:
        return False
    mid = P[i + 1:j]
    t = (mid - a) @ d / L2
    if np.any(np.diff(np.concatenate([[0.0], t, [1.0]])) <= 0):
        return False
    off = mid - a - np.outer(t, d)
    return bool(np.sqrt((off * off).sum(1)).max() <= tol)


def merge_lines(moves: list[dict], tol: float = FIT_TOL_MM) -> list[dict]:
    """连续的切削直线段（同进给、带 x y z）里，中间折点到首尾连线的距离都 ≤ tol 且顺着走的，合并成一段（ADR-0180）。
    三维精加工的平底、陡壁上大量这种共线点（同一行上按固定间距取的点）"""
    out: list[dict] = []
    pos = None
    k, n = 0, len(moves)
    while k < n:
        mv = moves[k]
        if mv.get("t") != "feed" or pos is None or not all(a in mv for a in ("x", "y", "z")) or mv.get("comp"):
            out.append(mv)                         # 开、关刀补的段（ADR-0223）照写
            t = mv.get("t")
            if t in ("rapid", "feed", "arc") and all(a in mv for a in ("x", "y", "z")):
                pos = (mv["x"], mv["y"], mv["z"])
            elif t != "comment":
                pos = None
            k += 1
            continue
        f0 = mv.get("f")
        e = k
        while e < n and moves[e].get("t") == "feed" and all(a in moves[e] for a in ("x", "y", "z")) and moves[e].get("f") == f0 \
                and moves[e].get("arc") is None and not moves[e].get("comp"):
            e += 1
        run = moves[k:e] if e > k else [mv]
        e = max(e, k + 1)
        P = np.array([pos] + [(m["x"], m["y"], m["z"]) for m in run], float)
        i, last = 0, len(P) - 1
        while i < last:
            good, step, bad = i + 1, 1, None
            while True:
                j = min(good + step, last)
                if j == good:
                    break
                if _line_ok(P, i, j, tol):
                    good, step = j, step * 2
                else:
                    bad = j
                    break
            if bad is not None:
                lo, hi = good, bad
                while hi - lo > 1:
                    m = (lo + hi) // 2
                    if _line_ok(P, i, m, tol):
                        lo = m
                    else:
                        hi = m
                good = lo
            out.append(run[good - 1])
            i = good
        pos = (run[-1]["x"], run[-1]["y"], run[-1]["z"])
        k = e
    return out


def _circle(p, q, r):
    """过三点的圆（XY）：(cx, cy, R)；三点共线 → None"""
    ax, ay = p
    bx, by = q
    cx, cy = r
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    return ux, uy, math.hypot(ax - ux, ay - uy)


def _check(P, i, j, tol, rtol=None):
    """P[i..j] 拟合成一段圆弧行不行：行 → (cx, cy, cw)，不行 → None。
    rtol（车削，ADR-0373）：P 是 (Z, 半径)，圆弧与折线沿半径方向的差也不超过它——车削比对按每个 Z 的半径比，
    陡的地方法向差 Δn 在半径方向是 Δn / cos φ（φ 是弦与 Z 轴的夹角），近乎竖直的一段照写直线"""
    if j - i < MIN_SEGS:
        return None
    c = _circle(P[i], P[(i + j) // 2], P[j])
    if c is None:
        return None
    cx, cy, R = c
    if not (R_MIN <= R <= R_MAX):
        return None
    pts = P[i:j + 1]
    d = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy)
    if np.abs(d - R).max() > tol:
        return None
    mid = (pts[1:] + pts[:-1]) / 2
    if np.abs(np.hypot(mid[:, 0] - cx, mid[:, 1] - cy) - R).max() > tol:
        return None
    ang = np.unwrap(np.arctan2(pts[:, 1] - cy, pts[:, 0] - cx))
    da = np.diff(ang)
    if not (np.all(da > 1e-12) or np.all(da < -1e-12)):          # 转向一致、不回头
        return None
    if abs(ang[-1] - ang[0]) > MAX_SWEEP + 1e-9:
        return None
    # 每段弦对应的圆心角不能大到弦与圆弧差过允差（单段太长时中点判据已经管住；这里防止只有 3 点却跨过大角）
    if np.any(R * (1 - np.cos(np.abs(da) / 2)) > tol + 1e-12):
        return None
    if rtol is not None:
        dv = np.abs(d - R)
        dn = R * (1 - np.cos(np.abs(da) / 2)) + np.maximum(dv[1:], dv[:-1])
        ch = np.diff(pts, axis=0)
        cphi = np.abs(ch[:, 0]) / np.maximum(np.hypot(ch[:, 0], ch[:, 1]), 1e-12)
        if np.any(dn > rtol * cphi + 1e-12):
            return None
    return cx, cy, bool(da[0] < 0)


def _arc_runs(P, tol, rtol=None):
    """P（n×2 点，P[0] 是起点）里能拟合的段：[(i, j, cx, cy, cw)]，i < j 是点的下标；贪心从前往后，倍增再二分找最长"""
    n = len(P) - 1
    out = []
    i = 0
    while i <= n - MIN_SEGS:
        if _check(P, i, i + MIN_SEGS, tol, rtol) is None:
            i += 1
            continue
        good, step = i + MIN_SEGS, MIN_SEGS
        bad = None
        while True:
            j = min(good + step, n)
            if j == good:
                break
            if _check(P, i, j, tol, rtol) is not None:
                good = j
                step *= 2
            else:
                bad = j
                break
        if bad is not None:
            lo, hi = good, bad
            while hi - lo > 1:
                m = (lo + hi) // 2
                if _check(P, i, m, tol, rtol) is not None:
                    lo = m
                else:
                    hi = m
            good = lo
        cx, cy, cw = _check(P, i, good, tol, rtol)
        out.append((i, good, cx, cy, cw))
        i = good
    return out


def _exact_arcs(seg, start):
    """一串带同样 `arc` 标注的切削段（平面）→ 圆弧动作。超过 180° 的按角度等分成几段，中间的分点取在真圆上
    （折线的折点在割线上、离圆有半个弦高，不当圆弧端点）"""
    a = seg[0]["arc"]
    cx, cy, cw = float(a["cx"]), float(a["cy"]), bool(a["cw"])
    end = seg[-1]
    r = math.hypot(start[0] - cx, start[1] - cy)
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    a1 = math.atan2(end["y"] - cy, end["x"] - cx)
    sweep = a1 - a0
    if cw and sweep >= -1e-12:
        sweep -= 2 * math.pi
    if not cw and sweep <= 1e-12:
        sweep += 2 * math.pi
    k = max(1, math.ceil(abs(sweep) / MAX_SWEEP - 1e-9))
    out = []
    for i in range(1, k):
        t = a0 + sweep * i / k
        out.append({"t": "arc", "x": cx + r * math.cos(t), "y": cy + r * math.sin(t), "z": end["z"], "cx": cx, "cy": cy, "cw": cw,
                    "f": end.get("f")})
    out.append({"t": "arc", "x": end["x"], "y": end["y"], "z": end["z"], "cx": cx, "cy": cy, "cw": cw, "f": end.get("f")})
    return out


def _cut(m):
    return m.get("t") == "feed" and all(a in m for a in ("x", "y", "z")) and not m.get("comp")


def _helix_arcs(run, start, tol):
    """一串同一螺旋标注的切削段（ADR-0307）→ 带 Z 的圆弧动作（每段 ≤ 180°，分点在真螺旋上）；核对不过 → None（照原折线写）。
    核对：终点到圆心距离与起点差 ≤ tol、半径 ≥ R_MIN；各点圆心角按走向累加、不回头；每点 Z 与按累加角线性插值的差 ≤ tol；Z 真的在变"""
    a = run[0]["arc"]
    cx, cy, cw = float(a["cx"]), float(a["cy"]), bool(a["cw"])
    r0 = math.hypot(start[0] - cx, start[1] - cy)
    end = run[-1]
    if r0 < R_MIN or r0 > R_MAX or abs(math.hypot(end["x"] - cx, end["y"] - cy) - r0) > tol or abs(end["z"] - start[2]) <= _ZTOL:
        return None
    sgn = -1.0 if cw else 1.0
    th, acc, prev = [], 0.0, math.atan2(start[1] - cy, start[0] - cx)
    for m in run:
        cur = math.atan2(m["y"] - cy, m["x"] - cx)
        d = (cur - prev) * sgn % (2 * math.pi)        # 按走向的转角（0, 2π）
        if d <= 1e-12 or d >= math.pi:              # 不转或一段转过半圈以上（回头 / 采样太稀）：不当螺旋
            return None
        acc += d
        th.append(acc)
        prev = cur
    z0, dz = start[2], end["z"] - start[2]
    if any(abs(m["z"] - (z0 + dz * t / acc)) > tol for m, t in zip(run, th, strict=True)):
        return None
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    k = max(1, math.ceil(acc / MAX_SWEEP - 1e-9))
    out = []
    for i in range(1, k):
        t = a0 + sgn * acc * i / k
        out.append({"t": "arc", "x": cx + r0 * math.cos(t), "y": cy + r0 * math.sin(t), "z": z0 + dz * i / k, "cx": cx, "cy": cy, "cw": cw,
                    "f": end.get("f")})
    out.append({"t": "arc", "x": end["x"], "y": end["y"], "z": end["z"], "cx": cx, "cy": cy, "cw": cw, "f": end.get("f")})
    return out


def _plane_run(moves, k, pos, tol):
    """从 k 起同 Y（ZX 平面）或同 X（YZ 平面）、同进给、Z 在变的一串切削段（ADR-0361）→ (止, 平面) 或 None；两种都行取长的"""
    n, f0 = len(moves), moves[k].get("f")
    best = None
    for pl, keep in (("xz", "y"), ("yz", "x")):
        e = k
        while e < n and _cut(moves[e]) and moves[e].get("arc") is None and moves[e].get("f") == f0 \
                and abs(moves[e][keep] - pos["xyz".index(keep)]) <= 1e-6:
            e += 1
        if e - k >= MIN_SEGS and max(abs(m["z"] - pos[2]) for m in moves[k:e]) > tol and (best is None or e > best[0]):
            best = (e, pl)
    return best


def _fit_plane(seg, pos, pl, tol):
    """同一竖直平面的一串切削段拟合（ADR-0361）：点按 PLANE_AXES 的 (第一轴, 第二轴) 取，转向就是 ISO 的 G02 / G03"""
    a, b = PLANE_AXES[pl]
    ia, ib = "xyz".index(a), "xyz".index(b)
    P = np.array([(pos[ia], pos[ib])] + [(m[a], m[b]) for m in seg], float)
    res: list[dict] = []
    last = 0
    for i, j, ca, cb, cw in _arc_runs(P, tol):
        res += seg[last:i]
        m = seg[j - 1]
        res.append({"t": "arc", "plane": pl, "x": m["x"], "y": m["y"], "z": m["z"], "c" + a: float(ca), "c" + b: float(cb),
                    "cw": bool(cw), "f": m.get("f")})
        last = j
    res += seg[last:]
    return res


def fit(moves: list[dict], tol: float = FIT_TOL_MM, helix: bool = False, planes: bool = False) -> list[dict]:
    """一道工序的动作表 → 同样的动作表，其中可拟合的切削折线换成圆弧动作；helix：标注的螺旋段写成带 Z 的圆弧（ADR-0307）；
    planes：同 Y / 同 X、Z 在变的切削折线拟合成 G18 / G19 圆弧（ADR-0361）"""
    out: list[dict] = []
    pos: list | None = None
    k = 0
    n = len(moves)
    while k < n:
        mv = moves[k]
        if helix and pos is not None and _cut(mv) and (mv.get("arc") or {}).get("helix"):
            e = k
            while e < n and _cut(moves[e]) and moves[e].get("arc") == mv["arc"] and moves[e].get("f") == mv.get("f"):
                e += 1
            arcs = _helix_arcs(moves[k:e], pos, tol)
            if arcs:
                out += arcs
                pos = [moves[e - 1]["x"], moves[e - 1]["y"], moves[e - 1]["z"]]
                k = e
                continue
        if mv.get("t") != "feed" or pos is None or not all(a in mv for a in ("x", "y", "z")) or mv.get("comp"):
            out.append(mv)                         # 开、关刀补的段（ADR-0223）照写，不并进圆弧
            t = mv.get("t")
            if t in ("rapid", "feed"):
                base = pos or [None, None, None]
                pos = [mv.get("x", base[0]), mv.get("y", base[1]), mv.get("z", base[2])]
                if None in pos:
                    pos = None
            elif t != "comment":                   # 钻孔、攻丝等：循环完刀在哪不按这里算，下一串不从这里拟合
                pos = None
            k += 1
            continue
        # 一串同 Z（= 起点 Z）、同进给、带 x y z 的切削段
        z0, f0 = pos[2], mv.get("f")
        e = k
        while e < n and moves[e].get("t") == "feed" and all(a in moves[e] for a in ("x", "y", "z")) \
                and abs(moves[e]["z"] - z0) <= _ZTOL and moves[e].get("f") == f0 and not moves[e].get("comp"):
            e += 1
        run = moves[k:e]
        if planes and len(run) < MIN_SEGS:         # 同 Z 的不够长：试竖直平面（ADR-0361）
            pr = _plane_run(moves, k, pos, tol)
            if pr is not None:
                e2, pl = pr
                out += _fit_plane(moves[k:e2], pos, pl, tol)
                pos = [moves[e2 - 1]["x"], moves[e2 - 1]["y"], moves[e2 - 1]["z"]]
                k = e2
                continue
        if not run:                                # 第一段就换了 Z（下刀）或进给：单独照写
            out.append(mv)
            pos = [mv["x"], mv["y"], mv["z"]]
            k += 1
            continue
        if len(run) < MIN_SEGS:
            out += run
            pos = [run[-1]["x"], run[-1]["y"], run[-1]["z"]]
            k = e
            continue
        out += _fit_run(run, (pos[0], pos[1]), tol)
        pos = [run[-1]["x"], run[-1]["y"], run[-1]["z"]]
        k = e
    return out


def _fit_run(run, start, tol):
    """同一平面的一串切削段：带 arc 标注的照写，其余拟合"""
    res: list[dict] = []
    i = 0
    cur = start
    while i < len(run):
        a = run[i].get("arc")
        if a is not None:                          # 真圆弧：同一个标注的连续段
            j = i
            while j < len(run) and run[j].get("arc") == a:
                j += 1
            res += _exact_arcs(run[i:j], cur)
        else:
            j = i
            while j < len(run) and run[j].get("arc") is None:
                j += 1
            res += _fit_plain(run[i:j], cur, tol)
        cur = (run[j - 1]["x"], run[j - 1]["y"])
        i = j
    return res


def _fit_plain(seg, start, tol):
    if len(seg) < MIN_SEGS:
        return list(seg)
    P = np.array([start] + [(m["x"], m["y"]) for m in seg], float)
    runs = _arc_runs(P, tol)
    res: list[dict] = []
    last = 0                                       # 已写到第几个点
    for i, j, cx, cy, cw in runs:
        res += seg[last:i]                         # 点 last+1..i 照直线写（seg 下标 = 点下标 − 1）
        m = seg[j - 1]
        res.append({"t": "arc", "x": m["x"], "y": m["y"], "z": m["z"], "cx": float(cx), "cy": float(cy), "cw": bool(cw), "f": m.get("f")})
        last = j
    res += seg[last:]
    return res


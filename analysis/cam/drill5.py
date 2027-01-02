"""五轴逐孔钻（ADR-0379，对标清单 C2）：任意方向的孔在一道工序里逐孔转刀轴钻，不按方向拆装夹。

孔：{"p": 孔口中心（工件坐标 mm）, "axis": 孔轴（从孔底指向孔口、刀具从这边进）, "depth": 孔深 mm（从孔口沿 −axis 量）,
"peck": 啄钻每次进给 mm（可无）}。

每个孔：快移到孔口外 r_clear（R 平面）→ 进给钻到底（有 peck 时按 G83 的走法展开：每次进 peck、快退到 R、快下到上次深度
上方 PECK_BACK、再进给）→ 快退到 R。孔与孔之间经“安全球”连接（NX、hyperMILL 的做法）：沿孔轴退到球外，
沿球面大圆走到下一个孔的轴线出口（刀轴在两孔轴之间球面插值），再沿孔轴进到 R 平面。球心、半径按毛坯包围盒取（外接球 + 余量），
所以连接走刀不进材料——整机仿真照样查。纯 numpy。
"""

from __future__ import annotations

import math

import numpy as np

PECK_BACK = 0.5          # 啄钻快下到上次深度上方的距离 mm（G83 的 d，各家缺省量级）
LINK_STEP_DEG = 10.0     # 安全球上连接每段转过的角度（刀轴插值步长）


class Drill5Error(ValueError):
    pass


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        raise Drill5Error("孔轴是零向量")
    return v / n


def _slerp(a, b, t) -> np.ndarray:
    a, b = _unit(a), _unit(b)
    c = float(np.clip(np.dot(a, b), -1.0, 1.0))
    om = math.acos(c)
    if om < 1e-9:
        return a
    if abs(math.pi - om) < 1e-6:                 # 正好相反：绕一根垂直轴转
        perp = np.cross(a, [1.0, 0.0, 0.0])
        if np.linalg.norm(perp) < 1e-6:
            perp = np.cross(a, [0.0, 1.0, 0.0])
        perp = _unit(perp)
        return _unit(math.cos(math.pi * t) * a + math.sin(math.pi * t) * perp)
    return _unit((math.sin((1 - t) * om) * a + math.sin(t * om) * b) / math.sin(om))


def sphere_exit(p, w, c, R) -> np.ndarray:
    """从孔口 p 沿孔轴 w 往外走到安全球（球心 c、半径 R）上的点"""
    d = np.asarray(p, float) - np.asarray(c, float)
    b = float(np.dot(d, w))
    disc = b * b - (float(np.dot(d, d)) - R * R)
    if disc < 0:
        raise Drill5Error("孔口在安全球外很远、孔轴碰不到安全球")
    s = -b + math.sqrt(disc)
    if s < 0:
        raise Drill5Error("孔口在安全球外：安全球要包住毛坯")
    return np.asarray(p, float) + s * w


def safe_sphere(box, top: float, height: float, margin: float = 10.0) -> tuple[np.ndarray, float]:
    """毛坯包围盒的外接球 + 余量 → (球心, 半径)"""
    x0, y0, x1, y1 = (float(v) for v in box)
    lo, hi = np.array([x0, y0, top - height]), np.array([x1, y1, top])
    return (lo + hi) / 2, float(np.linalg.norm(hi - lo) / 2 + margin)


def link_cost(a: dict, b: dict, c, R: float, v_lin: float, v_rot: float) -> float:
    """两个孔之间的连接用时（分钟）的估计：安全球上大圆弧长 / 直线快移 与 刀轴转角 / 回转轴快移 取大的（各轴同时走，
    时间看较慢的那个）。出口点按孔轴与安全球的交点"""
    ea, eb = sphere_exit(a["p"], _unit(a["axis"]), c, R), sphere_exit(b["p"], _unit(b["axis"]), c, R)
    cc = np.asarray(c, float)
    u0, u1 = _unit(ea - cc), _unit(eb - cc)
    arc = R * math.acos(float(np.clip(np.dot(u0, u1), -1.0, 1.0)))
    rot = math.degrees(math.acos(float(np.clip(np.dot(_unit(a["axis"]), _unit(b["axis"])), -1.0, 1.0))))
    return max(arc / v_lin, rot / v_rot)


def order(holes: list[dict], c, R: float, v_lin: float = 20000.0, v_rot: float = 9000.0, start_axis=(0.0, 0.0, 1.0)) -> list[dict]:
    """孔序（ADR-0383）：按连接用时（link_cost）最近邻起步、再 2-opt（开路径）。起点是刀轴 start_axis（缺省竖直）、孔口在安全球顶上的
    虚拟孔——先钻刀轴不用转或转得少的。同方向的孔自然排在一起（刀轴不转、只走球面）。孔数 ≤ 2 照原样"""
    hs = list(holes)
    if len(hs) <= 2:
        return hs
    cc = np.asarray(c, float)
    s0 = {"p": (cc + _unit(start_axis) * (R * 0.5)).tolist(), "axis": list(start_axis)}

    def d(a, b):
        return link_cost(a, b, cc, R, v_lin, v_rot)

    rest, cur, path = list(range(len(hs))), s0, []
    while rest:                                    # 最近邻；用时相等按输入顺序
        k = min(rest, key=lambda i: (d(cur, hs[i]), i))
        rest.remove(k)
        path.append(k)
        cur = hs[k]
    pts = [s0] + [hs[i] for i in path]
    better = True
    while better:                                  # 2-opt（起点固定）
        better = False
        for i in range(1, len(pts) - 1):
            for j in range(i + 1, len(pts)):
                a, b, cj = pts[i - 1], pts[i], pts[j]
                e = pts[j + 1] if j + 1 < len(pts) else None
                old = d(a, b) + (d(cj, e) if e else 0.0)
                new = d(a, cj) + (d(b, e) if e else 0.0)
                if new < old - 1e-12:
                    pts[i:j + 1] = pts[i:j + 1][::-1]
                    better = True
    return pts[1:]


def moves(holes: list[dict], f: float, r_clear: float, center, radius: float, f_rapid_link: bool = False) -> list[dict]:
    """孔表 → 中间格式走刀（simul5：每点刀尖 + 刀轴）。第一个孔从安全球外进、最后一个孔退到安全球外。
    孔带 "retract": "feed"（铰孔，ADR-0392）时孔底进给退回 R。
    f_rapid_link：连接走刀用快移（缺省快移）"""
    if not holes:
        raise Drill5Error("没有孔")
    c = np.asarray(center, float)
    out: list[dict] = []

    def mv(t, p, a, **kw):
        return {"t": t, "x": float(p[0]), "y": float(p[1]), "z": float(p[2]), "axis": [float(v) for v in a], **kw}

    prev_exit, prev_w = None, None
    for k, h in enumerate(holes, 1):
        w = _unit(h["axis"])
        p = np.asarray(h["p"], float)
        dep = float(h["depth"])
        if dep <= 0:
            raise Drill5Error(f"第 {k} 个孔深度要大于 0")
        ex = sphere_exit(p, w, c, radius)
        if prev_exit is not None:                 # 安全球上连过去：方向球面插值，半径不变；刀轴同样插值
            u0, u1 = _unit(prev_exit - c), _unit(ex - c)
            ang = math.degrees(math.acos(float(np.clip(np.dot(u0, u1), -1, 1))))
            ang = max(ang, math.degrees(math.acos(float(np.clip(np.dot(prev_w, w), -1, 1)))))
            n = max(1, math.ceil(ang / LINK_STEP_DEG))
            for i in range(1, n):
                t = i / n
                out.append(mv("rapid", c + radius * _slerp(u0, u1, t), _slerp(prev_w, w, t), link=True))
        out.append(mv("rapid", ex, w))
        rp = p + r_clear * w
        out.append(mv("rapid", rp, w))
        q = float(h.get("peck") or 0.0)
        bottom = p - dep * w
        if q > 0:                                 # G83 展开：每次进 q，快退 R，快下到上次深度上方 PECK_BACK
            done = 0.0
            while done < dep - 1e-9:
                nxt = min(dep, done + q)
                if done > 0:
                    out.append(mv("rapid", p - max(done - PECK_BACK, -r_clear) * w, w))
                out.append(mv("feed", p - nxt * w, w, f=float(f), **({"entry": True} if done == 0 else {})))
                out.append(mv("rapid", rp, w))
                done = nxt
        else:
            out.append(mv("feed", bottom, w, f=float(f), entry=True))
            if h.get("retract") == "feed":        # 铰孔（ADR-0392）：进给退到 R（同 G85），快退会拉伤孔壁
                out.append(mv("feed", rp, w, f=float(f)))
            else:
                out.append(mv("rapid", rp, w))
        out.append(mv("rapid", ex, w))
        prev_exit, prev_w = ex, w
    return out

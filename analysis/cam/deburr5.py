"""五轴空间锐边去毛刺（ADR-0386，对标清单 A9）：任意方向的凸锐边（两个面相交，面可以是曲面）用倒角刀倒对称倒角。

一条边上每个采样点给：p（边上的点，程序坐标 mm）、t（边的切向）、n1、n2（两个面朝外的法向）。
- 倒角面：法向 b = (n1 + n2) 的单位向量（两个面各倒 w，倒角面与两面等角）。
- 两个面上倒角边：P_i = p + w·f_i，f_i 在面 i 内、垂直于边、背离边（f_i = n_i × t，朝向使 f_i·n_j < 0）。
- 刀轴 a 在垂直于边的平面里，与倒角面法向成 90° − α（α 倒角刀半锥角）：锥面母线正好躺在倒角面上，
  a = cos α · g + sin α · b，g 是倒角面里垂直于边的方向（两个取向里取刀轴更朝上的；同一条链上取与前一点刀轴接近的）。
- 刀尖：锥面虚拟尖点 V 在倒角面上、倒角带外 δ = r0 / sin α + EXTRA 处（r0 刀尖半径：锥面从半径 r0 起才是真刀刃），
  刀尖中心 C = V + a · r0 / tan α。倒角带另一头要在刀刃上：δ + |P2 − P1| ≤ (D/2) / sin α，不够报错。

水平边、上面朝上的平面 + 竖直壁、90° 倒角刀时，刀轴正好竖直，与三轴去毛刺（ADR-0382）同一个刀位关系（只是倒角对称）。

链与链之间经安全球连接（与五轴逐孔钻 ADR-0379 同一套：沿刀轴退到球外、球面大圆、刀轴球面插值）。纯 numpy。
"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import drill5 as D5

EXTRA = 0.5              # 倒角带外多让的距离 mm（刀刃超出倒角带，同 CHAMFER_EXTRA）
R_CLEAR = 2.0            # 下刀前离刀尖位置沿刀轴的距离 mm
TANGENT_DEG = 10.0       # 两面夹角（法向夹角）小于它算相切边，不是锐边
JOINT_DEG = 5.0          # 链上接头处刀轴变化超过它就断开（退到安全球、再从下一条边进），不在拐角上原地转刀轴


class Deburr5Error(ValueError):
    pass


def _u(v) -> np.ndarray:
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        raise Deburr5Error("零向量")
    return v / n


def pose(p, t, n1, n2, w: float, half_deg: float, r0: float, d_tool: float, prev_axis=None):
    """一个采样点的刀尖中心与刀轴 → (C, a, 倒角带宽)。见模块说明"""
    return poses(p, t, n1, n2, w, half_deg, r0, d_tool, prev_axis)[0]


def poses(p, t, n1, n2, w: float, half_deg: float, r0: float, d_tool: float, prev_axis=None) -> list[tuple]:
    """一个采样点的两种摆法（刀从倒角带的哪一头伸过来），排在前面的优先：没有前一点时刀轴更朝上的，有的话与前一点接近的"""
    p, t, n1, n2 = np.asarray(p, float), _u(t), _u(n1), _u(n2)
    if math.degrees(math.acos(float(np.clip(np.dot(n1, n2), -1, 1)))) < TANGENT_DEG:
        raise Deburr5Error("两个面几乎相切，不是锐边")
    al = math.radians(half_deg)
    b = _u(n1 + n2)
    f1, f2 = _u(np.cross(n1, t)), _u(np.cross(n2, t))
    if np.dot(f1, n2) > 0:
        f1 = -f1
    if np.dot(f2, n1) > 0:
        f2 = -f2
    P1, P2 = p + w * f1, p + w * f2
    band = float(np.linalg.norm(P2 - P1))
    g = _u(P2 - P1)
    opts = []
    for gd, start in ((g, P1), (-g, P2)):
        a = _u(math.cos(al) * gd + math.sin(al) * b)
        opts.append((a, gd, start))
    opts.sort(key=lambda o: -float(o[0][2] if prev_axis is None else np.dot(o[0], prev_axis)))
    delta = r0 / math.sin(al) + EXTRA
    if delta + band > (d_tool / 2) / math.sin(al) + 1e-9:
        raise Deburr5Error(f"倒角刀 Ø{d_tool:g} 不够大：锥面盖不住 {w:g} 宽的倒角（倒角带 {band:.2f} mm）")
    return [(start - gd * delta + a * (r0 / math.tan(al)), a, band) for a, gd, start in opts]


def chain_poses(samples: list[dict], w: float, half_deg: float, r0: float, d_tool: float, min_axis_z: float = 0.0,
                reach=None, clear=None, skipped: list | None = None):
    """一条链的采样点 → [(C, a)]；刀轴朝下超过 min_axis_z（a.z < min_axis_z）时报错。
    给了 skipped（列表）就逐点挑（ADR-0392）：两种摆法里依次取第一个不朝下、reach(刀轴) 为真、clear(刀尖, 刀轴) 为真的；
    都不行的点记进 skipped（(点, "reach" 或 "hit")），那个位置给 None，不报错"""
    out, prev = [], None
    for k, s in enumerate(samples):
        # 接头（换了一条边）重新按“刀轴最朝上”挑：接头处刀轴变化大时链会断开（moves），不必迁就前一条边
        cand = poses(s["p"], s["t"], s["n1"], s["n2"], w, half_deg, r0, d_tool, None if s.get("joint") else prev)
        if skipped is None:
            C, a, _band = cand[0]
            if a[2] < min_axis_z - 1e-9:
                raise Deburr5Error(f"第 {k + 1} 个点刀轴朝下（{a[2]:.2f}），够不着")
        else:
            cand = [(C, a) for C, a, _b in cand if a[2] >= min_axis_z - 1e-9 and (reach is None or reach(a))]
            good = next((x for x in cand if clear is None or clear(*x)), None)
            if good is None:
                skipped.append((s["p"], "hit" if cand else "reach"))
                out.append(None)
                prev = None
                continue
            C, a = good
        out.append((C, a))
        prev = a
    return out


def lowest_z(C, a, half_deg: float, r0: float, d_tool: float) -> float:
    """倒角刀刀刃部分（刀尖到直径 D 处）最低点的 Z"""
    al = math.radians(half_deg)
    h = max(0.0, (d_tool / 2 - r0) / math.tan(al))
    s = math.sqrt(max(0.0, 1.0 - float(a[2]) ** 2))
    return min(float(C[2]) - r0 * s, float(C[2]) + h * float(a[2]) - (d_tool / 2) * s)


def moves(chains: list[list[dict]], w: float, half_deg: float, r0: float, d_tool: float, f: float, f_plunge: float,
          center, radius: float, min_axis_z: float = 0.0, floor_z: float | None = None,
          reach=None, clear=None, skipped: list | None = None) -> list[dict]:
    """链 → 中间格式走刀（simul5：每点刀尖 + 刀轴）。每条链：安全球外 → 沿首点刀轴快到 R_CLEAR → 进给到首点 → 沿链进给
    （刀尖、刀轴逐点）→ 沿末点刀轴退 R_CLEAR → 退到安全球外；链与链之间在安全球上连。
    floor_z：零件底面（程序坐标）。刀刃最低点低于它的点不倒（刀会碰夹具 / 工作台），链在那里断开。
    reach、clear、skipped：同 chain_poses——够不着、刀身会切进零件的点不倒，链在那里断开；换了摆法（刀轴一步转得多）也断开"""
    if w <= 0:
        raise Deburr5Error("倒角宽要大于 0")
    if not chains:
        raise Deburr5Error("没有边")
    c = np.asarray(center, float)
    out: list[dict] = []                          # 五轴联动工序只收 rapid / feed（不放注释）

    def mv(t, p, a, **kw):
        return {"t": t, "x": float(p[0]), "y": float(p[1]), "z": float(p[2]), "axis": [float(v) for v in a], **kw}

    runs = []                                     # 接头处刀轴变化大的链断开成几段
    for ch in chains:
        ps = chain_poses(ch, w, half_deg, r0, d_tool, min_axis_z, reach, clear, skipped)
        cur = []
        for s_, p_ in zip(ch, ps, strict=True):
            if p_ is None:
                if cur:
                    runs.append(cur)
                cur = []
                continue
            if cur and (s_.get("joint") or skipped is not None) and math.degrees(math.acos(float(np.clip(np.dot(cur[-1][1], p_[1]), -1, 1)))) > JOINT_DEG:
                runs.append(cur)
                cur = []
            if cur and s_.get("joint") and np.linalg.norm(cur[-1][0] - p_[0]) < 1e-9:
                continue                              # 接头同一个刀位：不重复
            cur.append(p_)
        if cur:
            runs.append(cur)
    if not runs:
        raise Deburr5Error("所有点的刀轴都够不着，或者刀身会切进零件，没有能倒的")
    if floor_z is not None:                       # 刀刃伸到零件底面以下的点去掉，链在那里断开
        cut_runs = []
        for r in runs:
            cur = []
            for C, a in r:
                if lowest_z(C, a, half_deg, r0, d_tool) < floor_z - 1e-9:
                    if cur:
                        cut_runs.append(cur)
                    cur = []
                else:
                    cur.append((C, a))
            if cur:
                cut_runs.append(cur)
        runs = cut_runs
    runs = [r for r in runs if len(r) >= 2]       # 只剩一个点的段不走
    if not runs:
        raise Deburr5Error("所有点的刀刃都伸到零件底面以下（会碰夹具），没有能倒的")
    prev_exit, prev_a = None, None
    for ps in runs:
        C0, a0 = ps[0]
        ex = D5.sphere_exit(C0, a0, c, radius)
        if prev_exit is not None:
            u0, u1 = D5._unit(prev_exit - c), D5._unit(ex - c)
            ang = max(math.degrees(math.acos(float(np.clip(np.dot(u0, u1), -1, 1)))),
                      math.degrees(math.acos(float(np.clip(np.dot(prev_a, a0), -1, 1)))))
            n = max(1, math.ceil(ang / D5.LINK_STEP_DEG))
            for i in range(1, n):
                out.append(mv("rapid", c + radius * D5._slerp(u0, u1, i / n), D5._slerp(prev_a, a0, i / n), link=True))
        out.append(mv("rapid", ex, a0))
        out.append(mv("rapid", C0 + R_CLEAR * a0, a0))
        out.append(mv("feed", C0, a0, f=float(f_plunge), entry=True))
        out += [mv("feed", C, a, f=float(f)) for C, a in ps[1:]]
        C1, a1 = ps[-1]
        out.append(mv("rapid", C1 + R_CLEAR * a1, a1))
        ex1 = D5.sphere_exit(C1, a1, c, radius)
        out.append(mv("rapid", ex1, a1))
        prev_exit, prev_a = ex1, a1
    return out

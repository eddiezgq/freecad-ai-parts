"""五轴联动（ADR-0104 C3、ADR-0106 C3a）：刀位计算、沿刀路逐点逆解与检查、线性化。

刀位 = 刀尖点（工件坐标，mm）+ 刀轴（单位向量，从刀尖指向主轴）。纯 numpy，不调用 FreeCAD。

- `swarf`：直纹面侧刃铣。直纹面由底边、顶边两条等点数折线给出（第 i 点连成一条直纹线），
  刀轴沿直纹线（底 → 顶），刀尖在底边沿曲面法向往外偏一个刀具半径（平底刀侧刃贴住曲面），可再沿刀轴往下伸 `below`。
- `swarf_check` / `swarf_clear`（ADR-0106 C3e）：扭曲直纹面（不可展）上圆柱侧刃只能沿一条直纹线贴住，两端会啃进曲面；
  `swarf_check` 按全部刀位量曲面上各点的过切、剩料，`swarf_clear` 把啃进去的刀位沿法向推出来（不过切，剩料换过切）。
- `densify`：相邻两刀位刀轴夹角大于 `max_angle` 时插点（刀尖直线插值、刀轴球面插值）。
- `solve`：逐点逆解，回转轴取离上一点最近的解；查超程（错误）、回转轴突变（错误）、奇异点附近（提示）。
"""

from __future__ import annotations

import itertools
import math

import numpy as np

from analysis.cam import kinematics as K


class FiveAxisError(ValueError):
    pass


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        raise FiveAxisError("方向向量长度为 0")
    return v / n


def angle_deg(a, b) -> float:
    """两单位向量的夹角（度）"""
    return math.degrees(math.atan2(float(np.linalg.norm(np.cross(a, b))), float(np.dot(a, b))))


def slerp(a, b, t: float) -> np.ndarray:
    a, b = _unit(a), _unit(b)
    om = math.atan2(float(np.linalg.norm(np.cross(a, b))), float(np.dot(a, b)))
    if om < 1e-12:
        return a.copy()
    return (math.sin((1 - t) * om) * a + math.sin(t * om) * b) / math.sin(om)


# ---------------------------------------------------------------- 刀位
def swarf(bottom, top, radius: float, side: int = 1, below: float = 0.0, closed: bool = False,
          normals=None, at: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """直纹面侧刃铣的刀位：返回 (刀尖点 N×3, 刀轴 N×3)。
    side = 1：刀具在 (底边走向 × 直纹线方向) 那一侧（逆时针绕一圈的外侧）；−1 反过来。closed：底边首尾相连（求切向用）。
    at：按直纹线上哪个高度（0 底、1 顶）的曲面法向定刀具偏哪边，默认 0.5 中间（ADR-0106 C3e：扭曲直纹面上法向沿直纹线转，
    取中间那点两端各啃一半，比取底边少啃约四分之三；可展面法向沿直纹线不变，取哪儿都一样）
    normals：底边各点的曲面法向（指向刀具一侧，如 FreeCAD 面的外法向）；给了就按它定刀具在哪一侧，side 不用"""
    b = np.asarray(bottom, float)
    t_ = np.asarray(top, float)
    if b.shape != t_.shape or b.ndim != 2 or b.shape[1] != 3 or len(b) < 2:
        raise FiveAxisError("直纹面的底边、顶边要是点数相同的三维折线（至少 2 点）")
    n = len(b)
    tips, axes = [], []
    for i in range(n):
        u = _unit(t_[i] - b[i])
        m = b + at * (t_ - b)
        if closed:                                               # 首末点重合（FreeCAD 封闭面的导轨）时按 n − 1 个点成环（书 21 章④）
            ring = n - 1 if np.allclose(m[0], m[-1], atol=1e-9) else n
            ii = i % ring
            tg = m[(ii + 1) % ring] - m[(ii - 1) % ring]
        else:
            tg = m[min(i + 1, n - 1)] - m[max(i - 1, 0)]
        nrm, sgn = np.cross(tg, u), side
        if normals is not None:                                  # 给了面法向：只用它定刀具在哪一侧，方向仍取 at 那个高度的
            g = np.asarray(normals[i], float)
            g = g - u * float(np.dot(g, u))
            if float(np.linalg.norm(nrm)) < 1e-12:
                nrm = g
            sgn = 1 if float(np.dot(nrm, g)) >= 0 else -1
        nn = float(np.linalg.norm(nrm))
        if nn < 1e-12:
            raise FiveAxisError(f"第 {i + 1} 点：底边走向与直纹线平行，定不了曲面法向")
        nrm = sgn * nrm / nn
        tips.append(b[i] + radius * nrm - below * u)
        axes.append(u)
    return np.array(tips), np.array(axes)


def _ruled_frames(b, t_, side, closed, normals, at):
    """各直纹线 i 在高度 at 处的 (直纹线方向 u, 指向刀具一侧的曲面法向 n ⟂ u)"""
    n = len(b)
    out = []
    for i in range(n):
        u = _unit(t_[i] - b[i])
        m = b + at * (t_ - b)
        if closed:
            ring = n - 1 if np.allclose(m[0], m[-1], atol=1e-9) else n
            ii = i % ring
            tg = m[(ii + 1) % ring] - m[(ii - 1) % ring]
        else:
            tg = m[min(i + 1, n - 1)] - m[max(i - 1, 0)]
        nrm, sgn = np.cross(tg, u), side
        if normals is not None:
            g = np.asarray(normals[i], float)
            g = g - u * float(np.dot(g, u))
            if float(np.linalg.norm(nrm)) < 1e-12:
                nrm = g
            sgn = 1 if float(np.dot(nrm, g)) >= 0 else -1
        nn = float(np.linalg.norm(nrm))
        if nn < 1e-12:
            raise FiveAxisError(f"第 {i + 1} 点：底边走向与直纹线平行，定不了曲面法向")
        out.append((u, sgn * nrm / nn))
    return out


def swarf_taper(bottom, top, tip_radius: float, half_angle_deg: float, side: int = 1, below: float = 0.0, closed: bool = False,
                normals=None, at: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """锥度立铣刀侧刃铣（ADR-0188，书 21 章⑤）：锥面的母线贴直纹线，刀轴 = 直纹线方向朝刀具一侧转半锥角 α
    （A = u·cos α + n·sin α），刀尖圆心 = 底点（沿直纹线往下延 below）+ r₀·m，m = n·cos α − u·sin α（刀尖平面里指向刀轴）。
    tip_radius r₀：锥面延到刀尖平面的半径（刀尖圆角不算，侧刃只用锥面）。α = 0 时与 swarf 相同。
    拔模角 = α 的斜壁：刀轴竖直"""
    b, t_ = np.asarray(bottom, float), np.asarray(top, float)
    if b.shape != t_.shape or b.ndim != 2 or b.shape[1] != 3 or len(b) < 2:
        raise FiveAxisError("直纹面的底边、顶边要是点数相同的三维折线（至少 2 点）")
    a = math.radians(float(half_angle_deg))
    if not 0.0 <= a < math.radians(45.0):
        raise FiveAxisError("锥度刀半锥角要在 0 ~ 45° 之间")
    tips, axes = [], []
    for i, (u, nn) in enumerate(_ruled_frames(b, t_, side, closed, normals, at)):
        A = _unit(u * math.cos(a) + nn * math.sin(a))
        m = _unit(nn * math.cos(a) - u * math.sin(a))
        p0 = b[i] - below * u
        tips.append(p0 + tip_radius * m)
        axes.append(A)
    return np.array(tips), np.array(axes)


def swarf_two_point(bottom, top, radius: float, side: int = 1, below: float = 0.0, closed: bool = False,
                    normals=None, s=(0.2, 0.8)) -> tuple[np.ndarray, np.ndarray]:
    """侧刃铣二阶刀位（两点贴合，Bedi 等 1997 的两点偏置）：直纹线上 s₁、s₂ 两处各按当地曲面法向偏一个刀具半径，
    两点连线作刀轴（扭曲直纹面上法向沿直纹线转，单点偏置只在一个高度贴着，两点偏置两头各贴一处）；
    刀尖 = 第一点沿刀轴往下到底边高度再往下 below"""
    b, t_ = np.asarray(bottom, float), np.asarray(top, float)
    if b.shape != t_.shape or b.ndim != 2 or b.shape[1] != 3 or len(b) < 2:
        raise FiveAxisError("直纹面的底边、顶边要是点数相同的三维折线（至少 2 点）")
    s1, s2 = (float(v) for v in s)
    f1 = _ruled_frames(b, t_, side, closed, normals, s1)
    f2 = _ruled_frames(b, t_, side, closed, normals, s2)
    tips, axes = [], []
    for i in range(len(b)):
        q1 = b[i] + s1 * (t_[i] - b[i]) + radius * f1[i][1]
        q2 = b[i] + s2 * (t_[i] - b[i]) + radius * f2[i][1]
        A = _unit(q2 - q1)
        L1 = s1 * float(np.linalg.norm(t_[i] - b[i]))
        tips.append(q1 - (L1 + below) * A)
        axes.append(A)
    return np.array(tips), np.array(axes)


def ruling_errors(bottom, top, tips, axes, radius: float, half_angle_deg: float = 0.0, samples: int = 21, sub: int = 4) -> np.ndarray:
    """每个刀位附近的偏差（> 0 啃进、< 0 没碰到；取绝对值最大的点，带符号）：直纹线与刀位同样每两条之间插 sub − 1 条
    （刀尖直线、刀轴球面插值，机床联动就是这么走的）；每个曲面点取前后两个间距里各刀位啃得最深（没啃就离得最近）的那个，
    偏差算到那个刀位最近的原刀位上。
    点 p 离刀尖的轴向高度 h、到刀轴的距离 d，刀面半径 r(h) = r₀ + h·tan α，偏差 = (r(h) − d)·cos α。
    扭曲直纹面上单点偏置的刀轴与本条直纹线平行、本条上偏差为 0，偏差在两条直纹线之间——所以要插值后量"""
    b, t_ = np.asarray(bottom, float), np.asarray(top, float)
    ta = math.tan(math.radians(half_angle_deg))
    ca = math.cos(math.radians(half_angle_deg))
    f = np.linspace(0.0, 1.0, samples)[:, None]
    rb, rtop = _refine(b, sub), _refine(t_, sub)
    rt, ra = _refine(np.asarray(tips, float), sub), _refine_axes(np.asarray(axes, float), sub)
    out = np.zeros(len(b))
    m = len(rb)
    for j in range(m):
        P = rb[j] + f * (rtop[j] - rb[j])
        ks = range(max(0, j - 2 * sub), min(m, j + 2 * sub + 1))
        E = []
        for k in ks:                                          # 每点取附近各刀位里啃得最深（或离得最近）的——刀具扫过的包络
            A = _unit(ra[k])
            rel = P - rt[k]
            h = rel @ A
            d = np.linalg.norm(rel - h[:, None] * A, axis=1)
            E.append((radius + h * ta - d) * ca)
        E = np.array(E)
        kk = np.argmax(E, axis=0)
        e = E[kk, np.arange(len(P))]
        for q in range(len(P)):
            i = min((ks[kk[q]] + sub // 2) // max(sub, 1), len(b) - 1)
            if abs(e[q]) > abs(out[i]):
                out[i] = float(e[q])
    return out


def swarf_best(bottom, top, radius: float, side: int = 1, below: float = 0.0, closed: bool = False, normals=None,
               samples: int = 21) -> dict:
    """单点偏置（swarf，at = 0.5）与两点贴合（swarf_two_point）逐个刀位取偏差小的（ADR-0188，书 21 章②）。
    返回 {"tips", "axes", "two_point": 每个刀位是否取两点, "err_single", "err_two"}（偏差按 ruling_errors）"""
    t1, a1 = swarf(bottom, top, radius, side=side, below=below, closed=closed, normals=normals)
    t2, a2 = swarf_two_point(bottom, top, radius, side=side, below=below, closed=closed, normals=normals)
    e1 = ruling_errors(bottom, top, t1, a1, radius, samples=samples)
    e2 = ruling_errors(bottom, top, t2, a2, radius, samples=samples)
    pick = np.abs(e2) < np.abs(e1) - 1e-6                 # 一样好（可展面上两种是同一个刀位）取单点
    return {"tips": np.where(pick[:, None], t2, t1), "axes": np.where(pick[:, None], a2, a1), "two_point": pick,
            "err_single": e1, "err_two": e2}


def _refine(pts, sub: int):
    p = np.asarray(pts, float)
    if sub <= 1 or len(p) < 2:
        return p
    f = np.arange(sub)[None, :, None] / sub
    out = (p[:-1, None, :] + f * (p[1:] - p[:-1])[:, None, :]).reshape(-1, p.shape[1])
    return np.vstack([out, p[-1:]])


def _refine_axes(axes, sub: int):
    a = np.asarray(axes, float)
    if sub <= 1 or len(a) < 2:
        return a
    out = [slerp(a[i], a[i + 1], j / sub) for i in range(len(a) - 1) for j in range(sub)]
    return np.vstack([np.array(out), a[-1:]])


def _ruled_samples(bottom, top, samples: int):
    b, t_ = np.asarray(bottom, float), np.asarray(top, float)
    f = np.linspace(0.0, 1.0, samples)
    return (b[:, None, :] + f[None, :, None] * (t_ - b)[:, None, :]).reshape(-1, 3)


def _line_dist(pts, tips, axes, length: float, radius: float | None = None):
    """各点到各刀位刀具的“等效距离”和是哪一个刀位：返回 (距离, 刀位号)。过切 = radius − 距离。
    刀尖以上 0…length 段量点到刀轴的距离（圆柱侧面）；给了 radius 时刀尖以下按平底端面量（M49 P1 包 E，书 21 章③：
    原来按两头半球量，刀尖在底边时多报约 10%）——点在端面正下方，等效距离 = radius + 离端面的高；在外面，= radius + 离刀尖边缘的距离"""
    tips, axes = np.asarray(tips, float), np.asarray(axes, float)
    dist, idx = np.empty(len(pts)), np.empty(len(pts), int)
    for k in range(0, len(pts), 256):
        w = pts[k:k + 256, None, :] - tips[None, :, :]
        s0 = np.einsum("pij,ij->pi", w, axes)
        s = np.clip(s0, 0.0, length)
        d = np.linalg.norm(w - s[..., None] * axes[None, :, :], axis=2)
        if radius is not None:
            below = s0 < 0.0
            rad = np.linalg.norm(w - s0[..., None] * axes[None, :, :], axis=2)
            flat = np.where(rad <= radius, radius - s0, radius + np.hypot(rad - radius, s0))
            d = np.where(below, flat, d)
        j = np.argmin(d, axis=1)
        dist[k:k + 256], idx[k:k + 256] = d[np.arange(len(j)), j], j
    return dist, idx


def swarf_check(bottom, top, tips, axes, radius: float, samples: int = 11, skip: int = 0, sub: int = 4) -> dict:
    """侧刃铣刀位对直纹面的偏差（ADR-0106 C3e）：直纹面每条直纹线上取 samples 点（相邻两条之间再插 sub − 1 条），
    量到刀轴线段的最近距离 d（刀位之间也按刀尖直线、刀轴球面插 sub − 1 个，机床联动就是这么走的）；
    过切 = 半径 − d（> 0 啃进曲面），剩料 = d − 半径（> 0 没碰到）。skip：两头各跳过几条直纹线（切入、切出那一截不算）。
    返回 {"overcut_mm", "leftover_mm", "per_tip": 每个刀位（附近）造成的最大过切}"""
    b, t_ = np.asarray(bottom, float), np.asarray(top, float)
    if skip:
        b, t_ = b[skip:len(b) - skip], t_[skip:len(t_) - skip]
    pts = _ruled_samples(_refine(b, sub), _refine(t_, sub), samples)
    length = float(np.linalg.norm(t_ - b, axis=1).max()) + 50.0
    rt, ra = _refine(tips, sub), _refine_axes(axes, sub)
    d, j = _line_dist(pts, rt, ra, length, radius)
    g = radius - d
    per = np.zeros(len(tips))
    np.maximum.at(per, np.minimum((j + sub // 2) // max(sub, 1), len(tips) - 1), g)
    return {"overcut_mm": float(max(0.0, g.max())), "leftover_mm": float(max(0.0, (-g).max())), "per_tip": per}


def swarf_clear(bottom, top, tips, axes, radius: float, samples: int = 11, tol: float = 0.001, rounds: int = 8):
    """把啃进直纹面的侧刃刀位沿法向（刀尖离开直纹线那个方向，垂直刀轴）推出来，直到全部曲面点过切 ≤ tol（ADR-0106 C3e）。
    刀轴不变；返回 (新刀尖, 刀轴, swarf_check 结果)。推出来的量就是那一段的剩料，没有过切"""
    b = np.asarray(bottom, float)
    tips, axes = np.array(tips, float), np.asarray(axes, float)
    if len(tips) != len(b):
        raise FiveAxisError("swarf_clear 要用 swarf 算出的刀位（一条直纹线一个，插点前）")
    nv = []
    for p, q, a in zip(tips, b, axes):
        v = p - q
        v = v - a * float(np.dot(v, a))
        nv.append(_unit(v))
    nv = np.array(nv)
    chk = swarf_check(bottom, top, tips, axes, radius, samples)
    for _ in range(rounds):
        if chk["overcut_mm"] <= tol:
            break
        push = np.where(chk["per_tip"] > 0, chk["per_tip"] + 0.25 * tol, 0.0)
        tips = tips + push[:, None] * nv
        chk = swarf_check(bottom, top, tips, axes, radius, samples)
    return tips, axes, chk


def densify(tips, axes, max_angle: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """相邻两刀位刀轴夹角大于 max_angle（度）时等分插点"""
    tips, axes = np.asarray(tips, float), np.asarray(axes, float)
    out_t, out_a = [tips[0]], [_unit(axes[0])]
    for i in range(1, len(tips)):
        a0, a1 = _unit(axes[i - 1]), _unit(axes[i])
        k = max(1, math.ceil(angle_deg(a0, a1) / max_angle - 1e-9))
        for j in range(1, k + 1):
            s = j / k
            out_t.append(tips[i - 1] + s * (tips[i] - tips[i - 1]))
            out_a.append(slerp(a0, a1, s))
    return np.array(out_t), np.array(out_a)


# ---------------------------------------------------------------- 逐点逆解
def _rotaries(machine: dict) -> list[dict]:
    return [a for a in machine["axes"] if a["type"] == "rotary"]


def _columns(machine: dict, q: dict):
    """刀轴对各回转轴的偏导（每度差分换成每弧度）：[(轴号, ∂v/∂θ)]，以及刀轴 v"""
    _, v0 = K.forward(machine, q)
    cols = []
    for ax in _rotaries(machine):
        q1 = dict(q)
        q1[ax["id"]] = float(q.get(ax["id"], 0.0)) + 1.0
        _, v1 = K.forward(machine, q1)
        cols.append((ax["id"], (v1 - v0) / math.radians(1.0)))
    return cols, v0


def singular_margin(machine: dict, q: dict) -> tuple[float, str | None]:
    """离奇异点多远（M49 P1 包 D，书 F.18.3 第 1 条、19 章④）：刀轴雅可比 [∂v/∂θ1, ∂v/∂θ2] 的最小奇异值 σmin 换成角度 arcsin σmin。
    正交机床上就是“刀轴离回转轴的角度”（某一列为零：刀轴贴着这根轴，返回这根轴）；斜摆头在可达边界上两列平行、每列都不为零，
    σmin 也为零（返回 None：刀轴到了可达边界）。只有一根回转轴时看那一列。没有回转轴返回 (180, None)"""
    cols, _v = _columns(machine, q)
    if not cols:
        return 180.0, None
    norms = [(float(np.linalg.norm(c)), k) for k, c in cols]
    nmin, kmin = min(norms)
    if len(cols) == 1:
        return math.degrees(math.asin(min(1.0, nmin))), kmin
    J = np.column_stack([c for _k, c in cols[:2]])
    smin = float(np.linalg.svd(J, compute_uv=False)[-1])
    ang = math.degrees(math.asin(min(1.0, smin)))
    return ang, (kmin if nmin <= smin * 1.05 + 1e-12 else None)


def pole_dir(machine: dict, q: dict, axis_id: str) -> np.ndarray:
    """回转轴 axis_id 在工件坐标里的方向（“极点”：刀轴贴着它时这根轴转多少刀轴都不动）：
    这根轴转一个小角，刀具相对工件的转动 ΔR = R1·R0ᵀ 的转轴"""
    q1 = dict(q)
    q1[axis_id] = float(q.get(axis_id, 0.0)) + 1.0
    R0, R1 = K.relative(machine, q)[:3, :3], K.relative(machine, q1)[:3, :3]
    W = R1 @ R0.T
    w = np.array([W[2, 1] - W[1, 2], W[0, 2] - W[2, 0], W[1, 0] - W[0, 1]])
    return w / max(float(np.linalg.norm(w)), 1e-30)


def crosses_pole(machine: dict, qa: dict, qb: dict, axis_id: str, tol_deg: float) -> bool:
    """两个刀位之间刀轴沿大圆走，是否经过（离不到 tol_deg）回转轴 axis_id 的极点：经过时那根轴一步转很多是“穿过极点”，
    不是换了一组解（书 19 章⑥）；速度另由回转轴速度检查管"""
    _, va = K.forward(machine, qa)
    _, vb = K.forward(machine, qb)
    p = pole_dir(machine, qa, axis_id)
    return min(math.degrees(math.acos(min(1.0, abs(float(slerp(va, vb, t) @ p))))) for t in np.linspace(0.0, 1.0, 41)) < tol_deg


def singular_text(n: int, m: float, which: str | None, line: bool = False) -> str:
    """奇异点附近的提示：n 是刀位序号（从 1 起）或程序行号（line=True）"""
    if which is None and line:
        return (f"第 {n} 行刀轴到了可达边界附近（离奇异 {m:.2f}°）：两根回转轴的作用差不多重合，机床可能在这里猛转或换一组解；"
                "刀轴别贴着可达边界")
    if which is None:
        return (f"第 {n} 个刀位刀轴到了可达边界附近（离奇异 {m:.2f}°）：两根回转轴的作用差不多重合，机床可能在这里猛转或换一组解；"
                "刀轴别贴着可达边界")
    if line:
        return f"第 {n} 行刀轴离回转轴 {which} 只有 {m:.2f}°（奇异点附近）：{which} 转多少刀轴都差不多，机床可能在这里猛转；刀轴别贴着回转轴"
    return f"第 {n} 个刀位刀轴离回转轴 {which} 只有 {m:.2f}°（奇异点附近）：{which} 转多少刀轴都差不多，机床可能在这里猛转；刀轴别贴着回转轴"


def solve(machine: dict, tips, axes, tool_length: float = 0.0, offset=(0.0, 0.0, 0.0), prefer: dict | None = None,
          flip_deg: float = 30.0, singular_deg: float = 1.0, lines=None) -> dict:
    """沿刀路逐点逆解 → {"q": [各点轴位置], "issues": [{"i", "line", "level", "text"}]}。
    offset：工件零点在机床坐标里的位置（G54），刀尖加上它再逆解。lines：每点的程序行号（报问题用，可不给）。
    回转轴取离上一点最近的解；超程、达不到 → 错误，从这点起不再往下解；回转轴一步转过 flip_deg 以上 → 错误；
    刀轴离某根回转轴不到 singular_deg → 提示（同一段只报一次）"""
    off = np.asarray(offset, float)
    pref = dict(prefer or {})
    qs, issues = [], []
    near_sing = False
    for i, (p, w) in enumerate(zip(np.asarray(tips, float), np.asarray(axes, float))):
        ln = None if lines is None else lines[i]
        try:
            q = K.inverse(machine, p + off, _unit(w), tool_length, prefer=pref)
        except K.KinematicsError as exc:
            issues.append({"i": i, "line": ln, "level": "error", "text": f"第 {i + 1} 个刀位机床走不到：{exc}"})
            break
        if qs:
            jumps = [(a["id"], q[a["id"]] - qs[-1][a["id"]]) for a in _rotaries(machine) if a["id"] in q and a["id"] in qs[-1]]
            big = [(k, d) for k, d in jumps if abs(d) > flip_deg and not crosses_pole(machine, qs[-1], q, k, max(singular_deg, 1.0))]
            if big:
                k, d = max(big, key=lambda x: abs(x[1]))
                issues.append({"i": i, "line": ln, "level": "error",
                               "text": f"第 {i + 1} 个刀位回转轴 {k} 一步转了 {d:+.1f}°（超过 {flip_deg:g}°）：多半是过了奇异点或换了一组解，"
                                       "刀尖会在工件上乱走；改刀轴避开奇异点"})
        m, which = singular_margin(machine, q)
        calm = which is not None and qs and abs(q.get(which, 0.0) - qs[-1].get(which, 0.0)) <= 1.0    # 穿过极点、那根轴基本不动：不提示（19 章④）
        if m < singular_deg and not calm:
            if not near_sing:
                issues.append({"i": i, "line": ln, "level": "warn", "text": singular_text(i + 1, m, which)})
            near_sing = True
        else:
            near_sing = False
        qs.append(q)
        pref = q
    return {"q": qs, "issues": issues}


def rotary_words(machine: dict, q: dict, nd: int = 3) -> list[tuple[str, float]]:
    """程序里写的回转轴（按机床文件顺序）与角度"""
    return [(a["id"], round(float(q[a["id"]]), nd)) for a in _rotaries(machine) if a["id"] in q]


def axis_from_rotary(machine: dict, rot: dict) -> np.ndarray:
    """回转轴角度 → 工件坐标里的刀轴（只看回转轴，直线轴取 0）"""
    q = {a["id"]: float(rot.get(a["id"], 0.0)) for a in _rotaries(machine)}
    return K.forward(machine, q)[1]


def rotary_path(machine: dict, axes, prefer: dict | None = None, flip_deg: float = 30.0, breaks=()) -> list[dict]:
    """只按刀轴逐点解回转轴（刀尖跟随时程序只要回转轴角度，直线轴由数控系统算）。
    刀路按 breaks（快移的点的序号）分段；每段第一点的几组解都试：往下逐点取行程内、离上一点最近的解；
    整条刀路一起挑一步转超过 flip_deg 的次数最少、再全程总转角（含快移里的）最小的那一路（只看第一点挑“离 0 最近”的解，
    走到半路回转轴撞行程头就得换一组解，一步甩 180°；换组放在快移里做）。
    给了 prefer 就从离它最近的那组起步。达不到或回转轴超程 → FiveAxisError（带第几个刀位）"""
    rots = _rotaries(machine)
    W = [_unit(w) for w in np.asarray(axes, float)]

    def cands(i, pref):
        try:
            cs = K._rotary_solutions(machine, W[i], pref)
        except K.KinematicsError as exc:
            raise FiveAxisError(f"第 {i + 1} 个刀位的刀轴机床达不到：{exc}") from exc
        ok = [c for c in cs if not K.in_limits({"axes": rots}, c)]
        if not ok:
            raise FiveAxisError(f"第 {i + 1} 个刀位回转轴超程：" + "；".join(K.in_limits({"axes": rots}, cs[0])) if cs
                                else f"第 {i + 1} 个刀位的刀轴机床达不到")
        return ok

    def dist(a, b):
        return sum(abs(a[k] - b.get(k, 0.0)) for k in a)

    def track(s0, s1, st):
        """从 st 起逐点取离上一点最近的解 → (这一段的解, 突变次数, 总转角)"""
        seg, flips, total = [st], 0, 0.0
        for i in range(s0 + 1, s1):
            q = min(cands(i, seg[-1]), key=lambda c: dist(c, seg[-1]))
            flips += max(abs(q[k] - seg[-1][k]) for k in q) > flip_deg
            total += dist(q, seg[-1])
            seg.append(q)
        return seg, flips, total

    # 整条刀路一起挑（M49 P1 包 D，书 20 章①）：每段起点的各组解是一层节点，段内逐点跟踪，段与段之间（快移）的转角也算进代价；
    # 按（突变次数，总转角）取全程最小的一路——不再每段各挑离上一段最近的，那样快移里会甩 180°、后面再翻回来。
    # 每层留代价最小的 BEAM 个（连续轴的整圈按上一段末尾取，节点随前驱变）。
    # 比较时取到 1e-6：两组解转角一样时不让 1e-12 的舍入误差挑，照解的先后（固定）取，换机器、换数值库结果都一样
    BEAM = 16
    cuts = sorted({0, *[int(b) for b in breaks if 0 < int(b) < len(W)]}) + [len(W)]
    layer = [((0, 0.0), [], dict(prefer or {}))]           # (代价, 已选的解, 上一段末尾)
    memo: dict = {}
    for li, (s0, s1) in enumerate(itertools.pairwise(cuts)):
        nxt = {}
        for (fl, tot), path, prev in layer:
            starts = cands(s0, prev)
            if li == 0 and prefer:
                starts = [min(starts, key=lambda c: dist(c, prefer))]
            for st in starts:
                tk = (s0, tuple(sorted((k, round(v, 9)) for k, v in st.items())))
                if tk not in memo:
                    memo[tk] = track(s0, s1, st)
                seg, f1, t1 = memo[tk]
                jump = dist(st, prev) if prev else 0.0
                key = (fl + f1, round(tot + jump + t1, 6))
                end = tuple(sorted((k, round(v, 6)) for k, v in seg[-1].items()))
                if end not in nxt or key < nxt[end][0]:
                    nxt[end] = (key, path + seg, seg[-1])
        layer = sorted(nxt.values(), key=lambda x: x[0])[:BEAM]
    return layer[0][1]


def rewind_splits(machine: dict, segments, flip_deg: float = 30.0, rounds: int = 20):
    """行程不够时自动退刀（书 19 章⑤、20 章①）：几段刀位 [(tips, axes), …] 按刀轴逐点解回转轴（与后处理同一个 rotary_path），
    段内哪一步回转轴要甩超过 flip_deg（回转轴撞行程头、要转回一圈，或换一组解）就在那里把段切开——
    切开处由 link_moves 沿刀轴退刀、快移里转回、再下刀。→ ([(tips, axes, 前面要退刀)], 切开的处数)。
    切开后仍达不到（某个刀位根本没有行程内的解）照样 FiveAxisError"""
    segs = [(np.asarray(t, float), np.asarray(a, float), False) for t, a in segments]
    for cuts in range(rounds + 1):
        axes = [a for _t, A, _f in segs for a in A]
        starts, k = [], 0
        for _t, A, _f in segs:
            starts.append(k)
            k += len(A)
        sols = rotary_path(machine, axes, flip_deg=flip_deg, breaks=starts[1:])
        bad = None
        for si, (_t, A, _f) in enumerate(segs):
            s0 = starts[si]
            for i in range(1, len(A)):
                p_, q_ = sols[s0 + i - 1], sols[s0 + i]
                if max(abs(q_[w] - p_.get(w, 0.0)) for w in q_) > flip_deg:
                    bad = (si, i)
                    break
            if bad:
                break
        if bad is None:
            return segs, cuts
        si, i = bad
        t, A, fl = segs[si]
        segs[si:si + 1] = [(t[:i], A[:i], fl), (t[i:], A[i:], True)]
    raise FiveAxisError(f"回转轴要转回的地方太多（超过 {rounds} 处），自动退刀放弃——查刀轴是否一直绕着一个方向转")


# ---------------------------------------------------------------- 曲面多轴精加工、沿曲线（ADR-0106 C3b）
def _frame(n, f):
    """接触点的局部标架：法向 n、走刀方向 t（f 投到切平面）、侧向 s = n × t"""
    n = _unit(n)
    t = np.asarray(f, float) - n * float(np.dot(f, n))
    if np.linalg.norm(t) < 1e-12:
        raise FiveAxisError("走刀方向与曲面法向平行，定不了前倾、侧倾")
    t = _unit(t)
    return n, t, np.cross(n, t)


def tilt_axis(n, f, lead: float = 0.0, tilt: float = 0.0) -> np.ndarray:
    """刀轴 = 曲面法向按前倾角、侧倾角（度）倒过去：前倾角为正时刀轴往走刀方向倒（刀柄在前、刀尖落后），
    侧倾角为正时往走刀方向的左侧（n × t 一侧）倒。先前倾再侧倾"""
    n, t, s = _frame(n, f)
    a, b = math.radians(lead), math.radians(tilt)
    return _unit(math.cos(b) * (math.cos(a) * n + math.sin(a) * t) + math.sin(b) * s)


def _feed_dirs(pts):
    p = np.asarray(pts, float)
    if len(p) < 2:
        raise FiveAxisError("刀路至少要 2 个点")
    d = np.empty_like(p)
    d[0], d[-1] = p[1] - p[0], p[-1] - p[-2]
    d[1:-1] = p[2:] - p[:-2]
    return d


def ball_surface(contacts, normals, radius: float, lead: float = 0.0, tilt: float = 0.0, lead_dir=None) -> tuple[np.ndarray, np.ndarray]:
    """球头刀曲面多轴精加工：接触点（曲面上）+ 曲面法向（指向刀具一侧）→ 刀位。
    球心 = 接触点 + R·n（球面与曲面在接触点相切，跟刀轴怎么倒无关）；刀轴按前倾、侧倾倒；刀尖 = 球心 − R·刀轴。
    lead_dir：给了就往这个固定方向前倾（不跟走刀方向，之字形来回走刀轴不变向，ADR-0106 C3c）"""
    c, nn = np.asarray(contacts, float), np.asarray(normals, float)
    if c.shape != nn.shape:
        raise FiveAxisError("接触点和法向的个数要一样")
    tips, axes = [], []
    for p, n, f in zip(c, nn, _feed_dirs(c)):
        n = _unit(n)
        w = tilt_axis(n, f if lead_dir is None else lead_dir, lead, tilt)
        ctr = p + radius * n
        tips.append(ctr - radius * w)
        axes.append(w)
    return np.array(tips), np.array(axes)


STRATEGIES = ("toward_point", "away_point", "toward_line", "away_line", "fixed", "interp")


def strategy_axes(centers, mode: str, point=None, line=None, direction=None, keys=None) -> np.ndarray:
    """刀轴策略（ADR-0188、ADR-0244，书 22 章⑥）：不按前倾、侧倾，按点、线、方向或关键刀位定刀轴。centers：各刀位上刀轴必须经过的点（球头刀是球心）。
    mode："toward_point"（刀轴指向 point：刀柄朝着它，如型腔里朝开口上方一点）、"away_point"（背离 point：如凸台朝外）、
    "toward_line" / "away_line"（指向 / 背离直线 line = (点, 方向) 上最近的点）、"fixed"（固定方向 direction）、
    "interp"（插值：keys = [(点, 刀轴), …] 至少 2 个，按到各关键点距离的平方反比加权平均再单位化，与关键点重合取它的刀轴）"""
    C = np.asarray(centers, float)
    if mode == "fixed":
        if direction is None or float(np.linalg.norm(np.asarray(direction, float))) < 1e-12:
            raise FiveAxisError("固定刀轴方向要给一个非零方向")
        return np.broadcast_to(_unit(direction), C.shape).copy()
    if mode == "interp":
        if not keys or len(keys) < 2:
            raise FiveAxisError("刀轴插值至少要 2 个关键刀位（点、刀轴）")
        KP = np.array([np.asarray(k[0], float) for k in keys])
        KA = np.array([_unit(k[1]) for k in keys])
        out = np.empty_like(C)
        for i, c in enumerate(C):
            d2 = ((KP - c) ** 2).sum(axis=1)
            j = int(np.argmin(d2))
            if d2[j] < 1e-18:
                out[i] = KA[j]
                continue
            v = (KA / d2[:, None]).sum(axis=0)
            nv = float(np.linalg.norm(v))
            if nv < 1e-9 * float((1.0 / d2).sum()):
                raise FiveAxisError(f"第 {i + 1} 个刀位处几个关键刀轴互相抵消（方向相反），插值定不了刀轴")
            out[i] = v / nv
        return out
    if mode in ("toward_point", "away_point"):
        if point is None:
            raise FiveAxisError("刀轴指向点 / 背离点要给点")
        Q = np.broadcast_to(np.asarray(point, float), C.shape)
    elif mode in ("toward_line", "away_line"):
        if line is None:
            raise FiveAxisError("刀轴指向线 / 背离线要给线（点、方向）")
        p0, dd = np.asarray(line[0], float), _unit(line[1])
        Q = p0 + ((C - p0) @ dd)[:, None] * dd
    else:
        raise FiveAxisError(f"不认识的刀轴策略：{mode}")
    V = Q - C if mode.startswith("toward") else C - Q
    nv = np.linalg.norm(V, axis=1)
    if (nv < 1e-9).any():
        raise FiveAxisError(f"第 {int(np.argmax(nv < 1e-9)) + 1} 个刀位就在指向的点 / 线上，刀轴定不了")
    return V / nv[:, None]


def _turn_to(a, b, deg: float) -> np.ndarray:
    """从 b 出发沿 b→a 的大圆转 deg 度（a 与 b 不共线时）"""
    h = a - float(np.dot(a, b)) * b
    nh = float(np.linalg.norm(h))
    if nh < 1e-12:
        return b.copy()
    r = math.radians(deg)
    return _unit(math.cos(r) * b + math.sin(r) * h / nh)


def limit_axes(axes, normals=None, tilt_min: float = 0.0, tilt_max: float = 0.0, normal_max: float = 0.0,
               up=(0.0, 0.0, 1.0)) -> tuple[np.ndarray, dict]:
    """刀轴倾角范围限定（ADR-0244，对标 PowerMill Tool Axis Limits）：先把与法向夹角超过 normal_max 的刀轴沿大圆转回法向一侧，
    再把与 up（工件 +Z）的夹角限在 [tilt_min, tilt_max]（超上限往 up 转回、低于下限往外倒；刀轴正好竖直时往法向水平分量方向倒，
    法向也竖直时往 +X）。0 = 不限。两个限制冲突时以 Z 向范围为准（机床走得到），记冲突数。
    返回 (刀轴, {"normal": 按法向改了几个, "max": 按上限, "min": 按下限, "conflict": 冲突几个})"""
    A = np.array([_unit(a) for a in np.asarray(axes, float)])
    N = None if normals is None else np.array([_unit(n) for n in np.asarray(normals, float)])
    if tilt_max and tilt_min > tilt_max:
        raise FiveAxisError(f"倾角下限 {tilt_min:g}° 大于上限 {tilt_max:g}°")
    if tilt_min < 0 or tilt_max < 0 or normal_max < 0 or tilt_max > 180:
        raise FiveAxisError("倾角限定要在 0 到 180° 之间")
    z = _unit(up)
    st = {"normal": 0, "max": 0, "min": 0, "conflict": 0}
    tol = 1e-6
    for i in range(len(A)):
        w = A[i]
        if normal_max and N is not None and angle_deg(w, N[i]) > normal_max + tol:
            w = _turn_to(w, N[i], normal_max)
            st["normal"] += 1
        th = angle_deg(w, z)
        if tilt_max and th > tilt_max + tol:
            w = _turn_to(w, z, tilt_max)
            st["max"] += 1
        elif tilt_min and th < tilt_min - tol:
            h = w - float(np.dot(w, z)) * z
            if float(np.linalg.norm(h)) < 1e-9:
                h = (N[i] - float(np.dot(N[i], z)) * z) if N is not None else np.zeros(3)
                if float(np.linalg.norm(h)) < 1e-9:
                    h = np.array([1.0, 0.0, 0.0]) - z[0] * z
            r = math.radians(tilt_min)
            w = _unit(math.cos(r) * z + math.sin(r) * _unit(h))
            st["min"] += 1
        if normal_max and N is not None and angle_deg(w, N[i]) > normal_max + 1e-3:
            st["conflict"] += 1
        A[i] = w
    return A, st


def limit_text(st: dict) -> str:
    """limit_axes 的统计 → 工序理由里的一句话（没改返回空）"""
    bits = []
    if st.get("normal"):
        bits.append(f"{st['normal']} 个刀位按与法向最大夹角转回")
    if st.get("max"):
        bits.append(f"{st['max']} 个按倾角上限转回")
    if st.get("min"):
        bits.append(f"{st['min']} 个按倾角下限倒开")
    if st.get("conflict"):
        bits.append(f"{st['conflict']} 个倾角范围与法向夹角限制冲突，按倾角范围走")
    return "；刀轴限定：" + "，".join(bits) if bits else ""


def torus_surface(contacts, normals, radius: float, corner_r: float, lead: float = 0.0, tilt: float = 0.0, lead_dir=None,
                  axes=None) -> tuple[np.ndarray, np.ndarray]:
    """平底 / 圆鼻刀曲面多轴精加工（ADR-0188，书 22 章⑥）：刀轴按前倾、侧倾倒（或直接给 axes），接触点落在刀底圆角上：
    e = n 在刀底平面里的方向（n − (n·w)w 单位化；刀面最低的地方在 −e 那边），圆角圆心 = 接触点 + rc·n，刀尖（刀轴与刀底平面的交点）= 圆角圆心 + (R − rc)·e − rc·w。
    刀轴与法向重合（前倾、侧倾都是 0）时刀底整面贴着，接触点取刀尖。平底刀 rc = 0：刀底边缘接触，要有前倾，否则刀底平贴、
    曲面上会被边缘啃（报错）"""
    c, nn = np.asarray(contacts, float), np.asarray(normals, float)
    if c.shape != nn.shape:
        raise FiveAxisError("接触点和法向的个数要一样")
    R, rc = float(radius), float(corner_r)
    if not 0.0 <= rc <= R:
        raise FiveAxisError(f"刀尖圆角 {rc} 要在 0 和半径 {R} 之间")
    tips, out = [], []
    dirs = _feed_dirs(c)
    for i, (p, n) in enumerate(zip(c, nn)):
        n = _unit(n)
        w = _unit(axes[i]) if axes is not None else tilt_axis(n, dirs[i] if lead_dir is None else lead_dir, lead, tilt)
        if float(np.dot(w, n)) <= 1e-9:
            raise FiveAxisError(f"第 {i + 1} 个刀位刀轴倒到了曲面下面")
        e = n - float(np.dot(n, w)) * w
        ne = float(np.linalg.norm(e))
        if ne < 1e-9:
            tips.append(p.copy())
        else:
            e = e / ne
            tips.append(p + rc * n + (R - rc) * e - rc * w)
        out.append(w)
    return np.array(tips), np.array(out)


def torus_eff_radius(radius: float, corner_r: float, lead: float) -> float:
    """圆鼻刀前倾 λ 时垂直走刀方向的有效切削半径（平面上）：rc + (R − rc) / sin λ（刀底圆倾斜后投影成椭圆，底部曲率半径 (R − rc)/sin λ）"""
    s = math.sin(math.radians(lead))
    if s <= 0:
        return math.inf
    return float(corner_r) + (float(radius) - float(corner_r)) / s


def curve_follow(points, normals, depth: float = 0.0, lead: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """沿曲线加工（刻线、去毛刺、沿边倒角）：刀轴取曲面法向（可再前倾），刀尖在曲线上往曲面里进 depth"""
    p, nn = np.asarray(points, float), np.asarray(normals, float)
    if p.shape != nn.shape:
        raise FiveAxisError("曲线点和法向的个数要一样")
    tips, axes = [], []
    for q, n, f in zip(p, nn, _feed_dirs(p)):
        n = _unit(n)
        tips.append(q - depth * n)
        axes.append(tilt_axis(n, f, lead, 0.0) if lead else n)
    return np.array(tips), np.array(axes)


def zigzag(rows: list) -> list:
    """一行一行的点（每行一串点，或 (点, 法向) 这样几组等长数组）→ 之字形：奇数行（从 0 数）反过来走"""
    def rev(r):
        return tuple(np.asarray(x)[::-1] for x in r) if isinstance(r, tuple) else np.asarray(r)[::-1]
    return [r if i % 2 == 0 else rev(r) for i, r in enumerate(rows)]


def link_moves(segments, f: float, safe_dist: float = 5.0, link: str = "lift", clear_z: float | None = None) -> list[dict]:
    """几段刀位（[(tips, axes), …]）→ 中间格式走刀（simul5）。每段开头沿刀轴退 safe_dist 快移到位、进给切入，结尾沿刀轴退出；
    link = "direct" 时相邻两段之间直接进给连过去（行距小、曲面连续的之字形精加工）；段带第三项 True 时这一段前后照样退刀。
    clear_z：给了就沿刀轴退到高于这个 Z（毛坯顶面以上）再快移，切入、退出都用进给（中间可能有材料）"""
    def up(p, a):
        a = np.asarray(a, float)
        d = safe_dist
        if clear_z is not None and a[2] > 0.05:
            d = max(d, (clear_z - p[2]) / a[2])
        return p + d * a

    def mv_(t, p, a, **kw):
        return {"t": t, "x": float(p[0]), "y": float(p[1]), "z": float(p[2]), "axis": [float(v) for v in a], **kw}

    out = []
    for k, seg in enumerate(segments):
        tips, axes = np.asarray(seg[0], float), np.asarray(seg[1], float)
        lift = link != "direct" or (len(seg) > 2 and seg[2])          # 第三项为真：这一段前后都退刀（自动退刀转回，书 19 章⑤）
        nxt_lift = k + 1 < len(segments) and len(segments[k + 1]) > 2 and segments[k + 1][2]
        entering = k == 0 or lift
        if entering:
            u0 = up(tips[0], axes[0])
            out.append(mv_("rapid", u0, axes[0]))
        for i, (p, a) in enumerate(zip(tips, axes)):
            out.append(mv_("feed", p, a, f=float(f), **({"entry": True} if entering and i == 0 else {})))   # 沿刀轴切入：显示算下刀（ADR-0372）
        if k == len(segments) - 1 or lift or nxt_lift:
            u1 = up(tips[-1], axes[-1])
            out.append(mv_("feed", u1, axes[-1], f=float(f), exit=True) if clear_z is not None else mv_("rapid", u1, axes[-1]))
    return out


# ---------------------------------------------------------------- 刀轴控制（ADR-0106 C3c）
def pole(machine: dict) -> np.ndarray | None:
    """机床的极轴（刀轴贴着它就是奇异点）：工件一侧最外的回转轴，没有就刀具一侧最里的回转轴；方向在工件坐标里不随轴动。没有回转轴返回 None"""
    work = [a for a in machine["axes"] if a["type"] == "rotary" and a["carrier"] == "workpiece"]
    tool = [a for a in machine["axes"] if a["type"] == "rotary" and a["carrier"] == "tool"]
    if work:
        return _unit(work[-1]["direction"])
    if tool:
        return _unit(tool[0]["direction"])
    return None


def _horiz(a, pz):
    return a - pz * float(np.dot(a, pz))


def pole_eps_deg(tips, axes, feed: float, rate_max: float) -> float:
    """书式 (19.6.1)：刀轴转向速度 ω = k·F（k：刀轴每走 1 mm 转多少度，取这条刀路的最大值），离极点 ε 时极点那根回转轴要转 ω/sin ε，
    不超过它的最高速度 rate_max（°/min）要 ε ≥ arcsin(k·F / rate_max)"""
    T, A = np.asarray(tips, float), np.array([_unit(a) for a in axes])
    k = 0.0
    for i in range(1, len(A)):
        L = float(np.linalg.norm(T[i] - T[i - 1]))
        if L > 1e-9:
            k = max(k, angle_deg(A[i - 1], A[i]) / L)
    return math.degrees(math.asin(min(1.0, k * feed / rate_max)))


def avoid_pole(axes, pz, min_deg: float = 3.0, eps_deg: float | None = None) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """近极点刀路的处理（M49 P1 包 D，书 19 章②）。ε* = max(eps_deg, min_deg)（eps_deg 由 pole_eps_deg 按进给与回转轴最高速度算；
    没给就只用 min_deg）。刀轴离极轴 pz 不到 2ε* 的连续一段：先在日晷投影（以极轴为法向的切平面，大圆投成直线）里量这段离极点最近的距离 ε0：
    ε0 < ε*/2 → 整段平移到正好穿过极点（极点那根轴不用转，另一根过零）；否则推到离极点 ε*。
    平移量按平顶余弦窗沿走向加：离最近点不到 tan(ε*) 的全量，到 tan(2ε*) 处减到 0。刀轴这一段基本不变的（一直竖着）不动。
    返回 (新刀轴, 改过的段 [(起, 止)])"""
    eps = max(float(eps_deg or 0.0), float(min_deg))
    A = np.array([_unit(a) for a in axes])
    pz = _unit(pz)
    e1 = _unit(np.cross(pz, [1.0, 0.0, 0.0] if abs(pz[0]) < 0.9 else [0.0, 1.0, 0.0]))
    e2 = np.cross(pz, e1)
    up = A @ pz
    ang = np.array([angle_deg(a, pz) for a in A])
    near = (ang < 2 * eps) & (up > 0.2)
    runs, i = [], 0
    while i < len(A):
        if near[i]:
            j = i
            while j + 1 < len(A) and near[j + 1]:
                j += 1
            runs.append((i, j))
            i = j + 1
        else:
            i += 1
    out = A.copy()
    kept = []
    t1, t2 = math.tan(math.radians(eps)), math.tan(math.radians(2 * eps))
    for i, j in runs:
        lo, hi = max(i - 1, 0), min(j + 1, len(A) - 1)
        if max(angle_deg(A[lo], A[k]) for k in range(lo, hi + 1)) < 0.1:      # 刀轴这一段基本不变：回转轴不用动，不推
            continue
        g = np.array([[float(A[k] @ e1) / up[k], float(A[k] @ e2) / up[k]] for k in range(lo, hi + 1)])   # 日晷投影
        kmin = int(np.argmin(np.linalg.norm(g, axis=1)))
        d = g[min(kmin + 1, len(g) - 1)] - g[max(kmin - 1, 0)]          # 最近点处的走向（行不一定是大圆，不用首尾连线）
        if np.linalg.norm(d) < 1e-9:
            d = g[-1] - g[0] if np.linalg.norm(g[-1] - g[0]) > 1e-9 else np.array([1.0, 0.0])
        d = d / np.linalg.norm(d)
        perp = g[kmin]                                    # 最近的那个刀位离极点的向量（投影平面里）
        r0 = float(np.linalg.norm(perp))
        if r0 < 0.5 * t1:
            delta = -perp                                      # 平移到正好穿过极点
        elif r0 < t1:
            delta = perp / r0 * (t1 - r0)                      # 推到离极点 ε*
        else:
            continue
        kept.append((i, j))
        s0 = float(g[kmin] @ d)

        def gn(k):
            return np.array([float(A[k] @ e1) / up[k], float(A[k] @ e2) / up[k]])

        def wt(gk, d=d, s0=s0):
            u = abs(float(gk @ d) - s0)
            return 1.0 if u <= t1 else (0.0 if u >= t2 else 0.5 * (1 + math.cos(math.pi * (u - t1) / (t2 - t1))))

        while lo > 0 and up[lo - 1] > 0.2 and wt(gn(lo - 1)) > 0:     # 窗还没减到 0：往两头接着加，不留台阶
            lo -= 1
        while hi < len(A) - 1 and up[hi + 1] > 0.2 and wt(gn(hi + 1)) > 0:
            hi += 1
        for k in range(lo, hi + 1):
            gk = gn(k)
            gg = gk + wt(gk) * delta
            out[k] = _unit(pz + gg[0] * e1 + gg[1] * e2)
    return out, kept


def ball_reaxis(tips, axes, new_axes, radius: float) -> np.ndarray:
    """球头刀换刀轴：球心不动（与曲面仍相切），刀尖 = 球心 − R·新刀轴"""
    t, a, b = np.asarray(tips, float), np.asarray(axes, float), np.asarray(new_axes, float)
    return t + radius * a - radius * b


def _rotate_toward(a, u, deg):
    a = _unit(a)
    u = np.asarray(u, float) - a * float(np.dot(u, a))
    if np.linalg.norm(u) < 1e-12:
        return a
    u = _unit(u)
    t = math.radians(deg)
    return _unit(math.cos(t) * a + math.sin(t) * u)


def shank_clear(center, axis, parts, dist_fn, clearance: float) -> float:
    """刃部、刀杆、刀柄（parts：[(离球心的起高, 止高, 半径[, 这一段自己的间隙])]）离零件最近还剩多少（mm，负数是碰了）。
    dist_fn 带符号（零件里面为负，书 22 章③）时整段钻进零件也查得出。
    按轴线连续地找最近处（ADR-0188，书 22 章⑥）：先在轴线上每 Δ 取一点，再在最近那点前后各一个间距里按黄金分割找轴线上离零件最近的点，
    间隙 = 那点的距离 − r（圆柱侧面到零件的距离；原来只看取样点，两点之间离零件更近的地方漏掉，最多多报 Δ/2）"""
    worst = math.inf
    g = (math.sqrt(5.0) - 1.0) / 2.0
    for pt in parts:
        z0, z1, r = pt[:3]
        clr = pt[3] if len(pt) > 3 else clearance
        n = max(2, math.ceil((z1 - z0) / max(r / 2, 0.5)) + 1)
        zs = np.linspace(z0, z1, n)
        dv = np.asarray(dist_fn(np.array([center + z * axis for z in zs])), float)
        k = int(np.argmin(dv))
        best = float(dv[k])
        a, b = zs[max(k - 1, 0)], zs[min(k + 1, n - 1)]
        f = lambda z: float(np.asarray(dist_fn(np.array([center + z * axis])), float)[0])
        x1, x2 = b - g * (b - a), a + g * (b - a)
        f1, f2 = f(x1), f(x2)
        for _ in range(30):
            if f1 < f2:
                b, x2, f2 = x2, x1, f1
                x1 = b - g * (b - a)
                f1 = f(x1)
            else:
                a, x1, f1 = x1, x2, f2
                x2 = a + g * (b - a)
                f2 = f(x2)
        best = min(best, f1, f2)
        worst = min(worst, best - r - clr)
    return worst


def winding_inside(P, tris) -> np.ndarray:
    """点在不在封闭三角网格里面：广义绕数（各三角形对点张的立体角之和 / 4π）大于 0.5（书 22 章③：距离带符号）"""
    P = np.atleast_2d(np.asarray(P, float))
    T = np.asarray(tris, float)
    a = T[None, :, 0, :] - P[:, None, :]
    b = T[None, :, 1, :] - P[:, None, :]
    c = T[None, :, 2, :] - P[:, None, :]
    la, lb, lc = (np.linalg.norm(v, axis=2) for v in (a, b, c))
    num = np.einsum("pti,pti->pt", a, np.cross(b, c))
    den = la * lb * lc + np.einsum("pti,pti->pt", a, b) * lc + np.einsum("pti,pti->pt", b, c) * la + np.einsum("pti,pti->pt", c, a) * lb
    w = np.arctan2(num, den).sum(axis=1) * 2.0 / (4.0 * math.pi)
    return np.abs(w) > 0.5


def avoid_collision(tips, axes, radius: float, parts, dist_fn, clearance: float = 1.0, max_tilt: float = 45.0,
                    step: float = 2.0, dirs: int = 8, slope_deg_mm: float | None = None) -> dict:
    """球头刀：刀杆、刀柄碰零件的点，绕球心把刀轴往某个侧向加大倾角（每次 step 度，到 max_tilt 为止），刀轴连续。
    dist_fn(点 k×3) → 到零件表面的距离（不带符号也行，刀杆不会在零件里面）。
    同一段连着碰的点用同一个侧向（dirs 个方向里，让这段最大倾角最小的那个）；每点要倒多少先按 step 找到不碰，再二分到 0.05° 以内（不多倒）。
    倾角沿刀路平滑：给了 slope_deg_mm（每走 1 mm 最多变几度，由回转轴速度 ÷ 进给定）按弧长减，没给按每点 step（M49 P1 包 D，书 22 章④）。
    相邻刀位刀轴一步转超过平滑斜率允许的 1.5 倍（两段侧向不同、在中间相遇）报提示。
    返回 {"tips", "axes", "tilt": 每点加的倾角, "issues": [到 max_tilt 还碰的点、刀轴跳的点]}"""
    T, A = np.asarray(tips, float), np.array([_unit(a) for a in axes])
    C = T + radius * A
    n = len(A)
    hit = np.array([shank_clear(C[k], A[k], parts, dist_fn, clearance) < 0 for k in range(n)])
    tilt = np.zeros(n)
    side = [None] * n
    issues = []
    k = 0
    while k < n:
        if not hit[k]:
            k += 1
            continue
        j = k
        while j + 1 < n and hit[j + 1]:
            j += 1
        best = None
        for m in range(dirs):
            th = 2 * math.pi * m / dirs
            need = []
            for i in range(k, j + 1):
                a = A[i]
                e1 = _unit(np.cross(a, [0.0, 0.0, 1.0])) if abs(a[2]) < 0.99 else _unit(np.cross(a, [1.0, 0.0, 0.0]))
                e2 = np.cross(a, e1)
                u = math.cos(th) * e1 + math.sin(th) * e2
                g = step
                while g <= max_tilt + 1e-9 and shank_clear(C[i], _rotate_toward(a, u, g), parts, dist_fn, clearance) < 0:
                    g += step
                if g <= max_tilt + 1e-9:                     # 二分到 0.05° 以内：不按 step 的台阶多倒（书 22 章④③）
                    lo_g = g - step if g - step > 0 and shank_clear(C[i], _rotate_toward(a, u, g - step), parts, dist_fn, clearance) < 0 else 0.0
                    while g - lo_g > 0.05:
                        mid = 0.5 * (lo_g + g)
                        if shank_clear(C[i], _rotate_toward(a, u, mid), parts, dist_fn, clearance) < 0:
                            lo_g = mid
                        else:
                            g = mid
                need.append((g, u))
            worst = max(g for g, _ in need)
            if best is None or worst < best[0]:
                best = (worst, need)
        for i, (g, u) in zip(range(k, j + 1), best[1]):
            tilt[i], side[i] = g, u
            if g > max_tilt + 1e-9:
                issues.append({"i": i, "level": "error",
                               "text": f"第 {i + 1} 个刀位刀轴倒到 {max_tilt:g}° 刀杆、刀柄还碰零件：换更长、更细的刀，或改刀路"})
        k = j + 1
    # 平滑：倾角从碰撞段往两边每点减 step 延伸；没碰的点取前、后两个方向延伸过来的大的那个（连侧向一起），
    # 两个碰撞段的延伸在中间相遇时倾角已经减到 0 或很小，刀轴不跳
    gap = [step if slope_deg_mm is None else slope_deg_mm * float(np.linalg.norm(C[i + 1] - C[i])) for i in range(n - 1)]
    fw_t, fw_s = tilt.copy(), list(side)
    for i in range(1, n):
        if fw_t[i - 1] - gap[i - 1] > fw_t[i]:
            fw_t[i], fw_s[i] = fw_t[i - 1] - gap[i - 1], (fw_s[i] if hit[i] else fw_s[i - 1])
    bw_t, bw_s = tilt.copy(), list(side)
    for i in range(n - 2, -1, -1):
        if bw_t[i + 1] - gap[i] > bw_t[i]:
            bw_t[i], bw_s[i] = bw_t[i + 1] - gap[i], (bw_s[i] if hit[i] else bw_s[i + 1])
    for i in range(n):
        if hit[i]:                                   # 碰撞段里也限住相邻点的差（侧向是这段自己的）
            tilt[i] = max(fw_t[i], bw_t[i])
        else:
            tilt[i], side[i] = (fw_t[i], fw_s[i]) if fw_t[i] >= bw_t[i] else (bw_t[i], bw_s[i])
    newA = np.array([_rotate_toward(A[i], side[i], min(tilt[i], max_tilt)) if side[i] is not None and tilt[i] > 0 else A[i]
                     for i in range(n)])
    for i in range(n - 1):                               # 相邻刀位刀轴跳（书 22 章④②）：标准题只看倾角差看不出
        lim = 1.5 * gap[i] + angle_deg(A[i], A[i + 1])
        jump = angle_deg(newA[i], newA[i + 1])
        if jump > lim + 1e-6:
            issues.append({"i": i + 1, "level": "warn",
                           "text": f"第 {i + 2} 个刀位避碰后刀轴一步转了 {jump:.1f}°（两段往不同侧倒，在中间相遇）：回转轴会猛转，加刀位或改刀路"})
    return {"tips": C - radius * newA, "axes": newA, "tilt": tilt, "issues": issues}


# ---------------------------------------------------------------- 非 RTCP 输出（ADR-0106 C3c-2）
def machine_points(machine: dict, tips, axes, rots, tool_length: float, offset, chord: float = 0.01,
                   max_depth: int = 8) -> list[tuple[dict, np.ndarray, np.ndarray, int]]:
    """刀位 → 机床轴位置（逐点逆解，回转轴取 rots 那一组）。机床各轴直线插补时刀尖在两点间走弯：
    中点处刀尖离两点连线超过 chord 就在中间插一个刀位（刀尖直线插值、刀轴球面插值），一直分到不超过为止。
    返回 [(各轴位置, 刀尖, 刀轴, 原来第几个刀位)]"""
    off = np.asarray(offset, float)
    T, A = np.asarray(tips, float), np.array([_unit(a) for a in axes])

    def q_of(p, w, pref):
        try:
            return K.inverse(machine, p + off, w, tool_length, prefer=pref)
        except K.KinematicsError as exc:
            raise FiveAxisError(f"机床走不到：{exc}") from exc

    def mid_dev(qa, qb, pa, pb):
        qm = {k: 0.5 * (qa[k] + qb[k]) for k in qa}
        tm, _ = K.forward(machine, qm, tool_length)
        return float(np.linalg.norm(tm - off - 0.5 * (pa + pb)))

    out = []
    q_prev = None
    for i in range(len(T)):
        q = q_of(T[i], A[i], {**(q_prev or {}), **rots[i]})
        if q_prev is not None:
            stack = [(0.0, 1.0, q_prev, q, 0)]
            ins = []
            while stack:
                s0, s1, qa, qb, d = stack.pop()
                pa = T[i - 1] + s0 * (T[i] - T[i - 1])
                pb = T[i - 1] + s1 * (T[i] - T[i - 1])
                dev = mid_dev(qa, qb, pa, pb)
                if dev > chord and d >= max_depth:                # 拆到底还超（书 20 章②）：多半是这里换了一组解或过奇异点，不放行
                    raise FiveAxisError(f"第 {i} 到第 {i + 1} 个刀位之间机床各轴直线插补时刀尖偏离 {dev:.3f} mm，拆成 {2 ** max_depth} 段仍超过 "
                                        f"{chord:g} mm：回转轴在这里多半换了一组解或过奇异点，改刀轴或加刀位")
                if dev > chord:
                    sm = 0.5 * (s0 + s1)
                    pm, wm = T[i - 1] + sm * (T[i] - T[i - 1]), slerp(A[i - 1], A[i], sm)
                    qm = q_of(pm, wm, {k: 0.5 * (qa[k] + qb[k]) for k in qa})
                    stack.append((sm, s1, qm, qb, d + 1))
                    stack.append((s0, sm, qa, qm, d + 1))
                    continue
                if s1 < 1.0:
                    ins.append((qb, T[i - 1] + s1 * (T[i] - T[i - 1]), slerp(A[i - 1], A[i], s1), i))
            out += ins
        out.append((q, T[i], A[i], i))
        q_prev = q
    return out

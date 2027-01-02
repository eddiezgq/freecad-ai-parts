"""刀路（ADR-0059，M11 第二步）：数控车（端面、分层粗车、精车轮廓、切槽）与 2.5 轴铣（键槽 / 直槽、矩形型腔、矩形外轮廓、钻孔）。
搬自问渠数字工厂第 13 轮 cae/cam.py；铣削的偏置改为直接按矩形、长圆计算，不依赖 shapely。

刀路先表示成“动作表”，再由 post.py 写成 G 代码。
车削坐标（FANUC 习惯）：X 是直径（mm），Z 沿轴线，Z0 在本次装夹的右端面，向左（卡盘方向）为负。
  轮廓 profile：[(z, d), …]，z 从 0 递减，d 为该处直径；轴肩是同一 z 上的两个点。
铣削坐标：工件坐标系 G54，XY 在工件上表面，Z0 为上表面，向下为负。
动作 move：{"t": "rapid" | "feed" | "thread" | "drill" | "comment", …}
  thread：车螺纹 x、z、pitch（G32，每转走一个螺距）
  rapid / feed：x, y（铣）, z；feed 带 f（车削 mm/r，铣削 mm/min）
  drill：x, y, z（孔底）, r（R 平面）, q（啄钻每次深度，0 = 一次钻到底）, f
"""

from __future__ import annotations

import itertools
import math
import numbers

import numpy as np

CLEAR = 2.0  # 车削：离开工件端面 / 外圆的安全距离（mm）


class CamError(ValueError):
    pass


MAX_PASSES = 10000  # 一个刀路生成器最多走的层数 / 环数：超过就是步距错了（0、NaN 或小得离谱），报错而不是一直算下去


def _step(name, v) -> float:
    """步距类参数（切深、行距、每层下刀）入口检查：必须是有限的正数，否则分层 / 加环的循环不收敛"""
    if not isinstance(v, numbers.Real) or isinstance(v, bool) or not math.isfinite(v) or v <= 0:
        raise CamError(f"{name} 要是大于 0 的有限数：{v!r}")
    return float(v)


def _passes(name, n) -> int:
    if n > MAX_PASSES:
        raise CamError(f"{name}要走 {n} 层（圈），超过上限 {MAX_PASSES}：步距太小，检查切深 / 行距")
    return n


def _layers(depth, step_down) -> int:
    """分层铣：层数 = ⌈深度 / 每层下刀⌉，至少 1 层"""
    step_down = _step("每层下刀 ap", step_down)
    return _passes("分层铣", max(1, math.ceil(depth / step_down - 1e-9)))


# ---------------------------------------------------------------- 车削轮廓
def simplify(pts, tol=1e-6):
    """去掉重复点和共线的中间点。"""
    out = [tuple(pts[0])]
    for p in pts[1:]:
        p = tuple(p)
        if abs(p[0] - out[-1][0]) < 1e-12 and abs(p[1] - out[-1][1]) < 1e-12:
            continue
        if len(out) >= 2:
            (z0, d0), (z1, d1) = out[-2], out[-1]
            if abs((z1 - z0) * (p[1] - d0) - (d1 - d0) * (p[0] - z0)) < tol:
                out[-1] = p
                continue
        out.append(p)
    return out


def design_profile(segments, chamfer=0.0):
    """阶梯轴 [(直径, 长度), …]（从左到右）→ 设计轮廓 [(t, d), …]，t 从左端 0 起向右；两端倒角 chamfer。"""
    if not segments:
        raise CamError("阶梯轴至少一段")
    if any(d <= 0 or seg_len <= 0 for d, seg_len in segments):
        raise CamError("每段直径、长度都要大于 0")
    if chamfer and chamfer * 2 >= min(segments[0][0], segments[-1][0]):
        raise CamError("倒角太大")
    pts, t = [], 0.0
    n = len(segments)
    for k, (d, seg_len) in enumerate(segments):
        if k == 0 and chamfer > 0:
            pts += [(0.0, d - 2 * chamfer), (chamfer, d)]
        else:
            pts.append((t, d))
        t += seg_len
        if k == n - 1 and chamfer > 0:
            pts += [(t - chamfer, d), (t, d - 2 * chamfer)]
        else:
            pts.append((t, d))
    return simplify(pts)


def plateau(prof):
    """最大直径那一段的 (t 起, t 止, 直径)。"""
    dmax = max(d for _, d in prof)
    ts = [t for t, d in prof if abs(d - dmax) < 1e-9]
    return min(ts), max(ts), dmax


def setup_profile(prof, side="right", split=None):
    """设计轮廓 → 一次装夹要车的轮廓 [(z, d), …]（Z0 在本次装夹的右端面，向左为负）。外圆车刀只能从右往左车到最大直径段：
    side="right" 车右端到最大直径段（含）；"left" 是调头后车原来的左边，车到最大直径的轴肩为止。返回 (轮廓, 本次车到的长度)。
    split（从左端量的 t）给定且在最大直径段起点右边时，两次装夹在 split 处分开（最大直径段太靠左、第一次装夹会车进卡爪时用）。"""
    length = prof[-1][0]
    ta, _, dmax = plateau(prof)
    if split is not None and split > ta + 1e-9:
        ds = d_at(prof, split)
        if side == "right":
            pts = [(t - length, d) for t, d in reversed(prof) if t > split + 1e-9] + [(split - length, ds)]
            return simplify(pts), length - split
        pts = [(-t + 0.0, d) for t, d in prof if t < split - 1e-9] + [(-split, ds)]
        return simplify(pts), split
    if side == "right":
        pts = [(t - length, d) for t, d in reversed(prof) if t > ta + 1e-9 or (t >= ta - 1e-9 and abs(d - dmax) < 1e-9)]
        return simplify(pts), length - ta
    pts = [(-t + 0.0, d) for t, d in prof if t < ta - 1e-9 or (t <= ta + 1e-9 and d < dmax - 1e-9)]
    if not pts or ta < 1e-9:
        return [], 0.0
    if abs(pts[-1][1] - dmax) > 1e-9:
        pts.append((-ta, dmax))
    return simplify(pts), ta


def d_at(profile, z):
    """轮廓在 z 处的直径（轴肩处取较大的一边，偏安全）。"""
    best = None
    for (z0, d0), (z1, d1) in itertools.pairwise(profile):
        if min(z0, z1) - 1e-9 <= z <= max(z0, z1) + 1e-9:
            d = max(d0, d1) if abs(z1 - z0) < 1e-12 else d0 + (d1 - d0) * (z - z0) / (z1 - z0)
            best = d if best is None else max(best, d)
    if best is None:
        lo = min(profile, key=lambda p: p[0])
        hi = max(profile, key=lambda p: p[0])
        return lo[1] if z < lo[0] else hi[1]
    return best


def with_allowance(profile, radial=0.0, axial=0.0):
    """留余量的轮廓（书 6 章③、7 章①，M49 P1 包 B）：与 G71 的 U、W 同一语义——整条轮廓平移（轴向 +axial、直径 +2·radial），
    右端裁到 Z0。原来逐点移（只把朝右的轴肩右移），陡锥上几乎不留余量，轴肩根部带圆角时轮廓往回走，粗车最后一刀扎进零件。"""
    pts = [(z + axial, d + 2 * radial) for z, d in profile]
    i = next((k for k, (z, _) in enumerate(pts) if z <= 1e-12), None)
    if i is None:
        raise CamError(f"轴向余量 {axial:g} 比这次要车的长度还长")
    if i > 0:
        (za, da), (zb, db) = pts[i - 1], pts[i]
        pts = [(0.0, da + (db - da) * (0.0 - za) / (zb - za)), *pts[i:]]
    return simplify(pts)


def profile_type(prof, inner=False) -> int:
    """车削轮廓的类型（书 6 章①）：外圆从右往左直径不减（内孔不增）是一型；有凹槽（往左先变小）是二型。
    一型 G71 与“每层车到碰到轮廓为止”的分层只对一型成立"""
    sg = -1.0 if inner else 1.0
    hi = -math.inf
    for _, d in prof:
        if sg * d < hi - 1e-6:
            return 2
        hi = max(hi, sg * d)
    return 1


def pocket_z(prof, inner=False):
    """二型轮廓第一个凹槽开始往下的位置 z（报给用户看）；一型返回 None"""
    sg = -1.0 if inner else 1.0
    hi = -math.inf
    for (z0, d0), (_z1, d1) in itertools.pairwise(prof):
        hi = max(hi, sg * d0)
        if sg * d1 < hi - 1e-6:
            return z0
    return None


def z_monotone_check(prof):
    """外圆车刀从右往左车：轮廓的 z 只能不增（7 章①）。往回走的轮廓车不出来，报错而不是照算"""
    for (z0, _), (z1, _) in itertools.pairwise(prof):
        if z1 > z0 + 1e-9:
            raise CamError(f"轮廓在 Z{z0:.3f} 处往右回走（倒扣）：从右往左的车刀车不出来")


def z_reach(prof, d):
    """从右往左沿轮廓走，第一次碰到直径 ≥ d 的位置（粗车每层车到这里为止）。"""
    if prof[0][1] >= d - 1e-9:
        return prof[0][0]
    for (z0, d0), (z1, d1) in itertools.pairwise(prof):
        if d1 >= d - 1e-9:
            if abs(d1 - d0) < 1e-12:
                return z1
            return z0 + (z1 - z0) * (d - d0) / (d1 - d0)
    return prof[-1][0]


# ---------------------------------------------------------------- 车削刀路
def turn_face(stock_d, face_allow, ap, f, nose_r=0.0, clear=CLEAR):
    """车端面：毛坯右端比成品多 face_allow，分层车到 Z0。车过中心：假想刀尖到 X −max(1, 2rε + 0.2)，
    刀尖圆弧才能把中心车平（否则中心留一个半径约 rε 的小凸台）。"""
    x_end = -max(1.0, 2 * nose_r + 0.2)
    mv = [{"t": "comment", "text": f"车端面（余量 {face_allow:g}）"}]
    n = max(1, math.ceil(face_allow / ap - 1e-9)) if face_allow > 0 else 1
    xo = stock_d + 2 * clear
    for k in range(n):
        z = max(0.0, face_allow - (k + 1) * ap)
        mv += [{"t": "rapid", "x": xo, "z": z + clear}, {"t": "rapid", "x": xo, "z": z},
               {"t": "feed", "x": x_end, "z": z, "f": f}, {"t": "rapid", "x": x_end, "z": z + clear},
               {"t": "rapid", "x": xo, "z": z + clear}]
    return mv


def _seg_dist(p, a, b):
    """点 p 到线段 ab 的距离（numpy 向量化：p 为 (n, 2)，a、b 为 (m, 2)）→ (n, m)"""
    ab = b - a
    L2 = np.maximum((ab * ab).sum(1), 1e-30)
    t = np.clip(((p[:, None, :] - a[None]) * ab[None]).sum(2) / L2[None], 0.0, 1.0)
    q = a[None] + t[..., None] * ab[None]
    return np.hypot(*(p[:, None, :] - q).transpose(2, 0, 1))


def _poly_gap(c, pts):
    """圆心折线 c 到轮廓折线 pts 的最小距离与位置 z（两边的顶点到对边线段，外加线段相交判 0）"""
    c, pts = np.asarray(c, float), np.asarray(pts, float)
    d1 = _seg_dist(c, pts[:-1], pts[1:])
    d2 = _seg_dist(pts, c[:-1], c[1:])
    i1 = np.unravel_index(np.argmin(d1), d1.shape)
    best, at = float(d1[i1]), float(c[i1[0], 0])
    i2 = np.unravel_index(np.argmin(d2), d2.shape)
    if d2[i2] < best:
        best, at = float(d2[i2]), float(pts[i2[0], 0])

    def orient(u, v, w):
        return (v[..., 0] - u[..., 0]) * (w[..., 1] - u[..., 1]) - (v[..., 1] - u[..., 1]) * (w[..., 0] - u[..., 0])

    A, B, Pp, Q = c[:-1][:, None], c[1:][:, None], pts[:-1][None], pts[1:][None]
    hit = (orient(A, B, Pp) * orient(A, B, Q) < -1e-18) & (orient(Pp, Q, A) * orient(Pp, Q, B) < -1e-18)
    if hit.any():
        k = np.argwhere(hit)[0]
        return 0.0, float(c[k[0], 0])
    return best, at


def _envelope_centers(pts, r_eps, z_hi, z_lo):
    """刀尖圆弧圆心能到的最低位置（书 7.4.4 节 c(z)，外圆）：轮廓折线 pts [(z, r)] 上每条线段与半径 rε 的圆盘的上包络，
    z 从 z_hi 到 z_lo 每 h 取一点。两点之间：包络陡（变化大于 h）时走台阶（先平后竖或先竖后平，取两点中高的那个），
    其余直连，整体抬 δ = h²/(2rε)（圆弧在两点间鼓出的量），保证折线处处不低于包络——圆心到零件 ≥ rε"""
    h = min(0.01, r_eps / 20)
    n = max(2, math.ceil(abs(z_hi - z_lo) / h) + 1)
    zs = np.linspace(z_hi, z_lo, n)
    best = np.full(n, -np.inf)
    for (za, ra), (zb, rb) in itertools.pairwise(pts):
        for zc, rc in ((za, ra), (zb, rb)):                       # 两端点的圆
            dz = zs - zc
            m = np.abs(dz) <= r_eps
            best[m] = np.maximum(best[m], rc + np.sqrt(r_eps * r_eps - dz[m] ** 2))
        tz, tr = zb - za, rb - ra
        L = math.hypot(tz, tr)
        if abs(tz) < 1e-12 or L < 1e-12:
            continue
        nz, nr = -tr / L, tz / L
        if nr < 0:
            nz, nr = -nz, -nr
        z0, z1 = za + r_eps * nz, zb + r_eps * nz                  # 往上偏 rε 的那条线
        m = (zs >= min(z0, z1) - 1e-12) & (zs <= max(z0, z1) + 1e-12)
        best[m] = np.maximum(best[m], ra + r_eps * nr + (rb - ra) * (zs[m] - z0) / (z1 - z0))
    dl = h * h / (2 * r_eps)
    out = [(float(zs[0]), float(best[0]) + dl)]
    for k in range(1, n):
        cz, cr = float(zs[k]), float(best[k]) + dl
        pz, pr = out[-1]
        if abs(cr - pr) > h:
            out.append((pz, cr) if cr > pr else (cz, pr))
        out.append((cz, cr))
    return out


def _nose_centers(profile, r_eps, inner=False, seg_deg=10.0):
    """刀尖圆弧圆心路径（外圆、内孔统一按外圆算：内孔先把半径取负）。
    返回 (圆心折线 [(z, ±r)], 轮廓折线 [(z, ±r)], 凹处容不下刀尖圆弧的位置 z | None)。
    外凸拐角绕顶点走外切折线（书 7 章③：内接弦会切进顶点 rε(1 − cos(Δ/2))）；内凹拐角取两条偏置线的交点；
    求交后圆心离零件不到 rε（凹圆角小于 rε、槽宽小于 2rε，偏置线倒走，7 章②）时，改按包络 c(z) 走"""
    pts = [(z, (-1.0 if inner else 1.0) * d / 2) for z, d in simplify(profile)]

    def tn(a, b):
        tz, tr = b[0] - a[0], b[1] - a[1]
        L = math.hypot(tz, tr)
        tz, tr = tz / L, tr / L
        return (tz, tr), (tr, -tz)

    segs = [tn(a, b) for a, b in itertools.pairwise(pts)]
    out = []
    for i, (a, b) in enumerate(itertools.pairwise(pts)):
        (tz, tr), (nz, nr) = segs[i]
        s0 = (a[0] + r_eps * nz, a[1] + r_eps * nr)
        s1 = (b[0] + r_eps * nz, b[1] + r_eps * nr)
        if i == 0:
            out.append(s0)
        else:
            (pz, pr), (pnz, pnr) = segs[i - 1]
            cross = pz * tr - pr * tz
            if cross > 1e-12:                          # 外凸拐角：外切折线
                a0, a1 = math.atan2(pnr, pnz), math.atan2(nr, nz)
                da = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
                n = max(1, math.ceil(abs(math.degrees(da)) / seg_deg - 1e-9))
                d = da / n
                rr = r_eps / math.cos(d / 2)
                out += [(a[0] + rr * math.cos(a0 + d * (k - 0.5)), a[1] + rr * math.sin(a0 + d * (k - 0.5))) for k in range(1, n + 1)]
                out.append(s0)
            elif cross < -1e-12:                       # 内凹拐角：两条偏置线的交点
                q0 = out[-1]
                t = ((s0[0] - q0[0]) * tr - (s0[1] - q0[1]) * tz) / cross
                out[-1] = (q0[0] + t * pz, q0[1] + t * pr)
            else:
                out.append(s0)
        out.append(s1)
    gap, at = _poly_gap(out, pts)
    if gap >= r_eps - 1e-6:
        return out, pts, None
    return _envelope_centers(pts, r_eps, out[0][0], out[-1][0]), pts, at


def nose_fit_notes(profile, r_eps, inner=False):
    """凹处容不下刀尖圆弧（凹圆角小于 rε、槽宽小于 2rε，书 7 章②）→ 给用户的提示（空表 = 没有）"""
    if r_eps <= 0 or len(profile) < 2:
        return []
    _c, _p, at = _nose_centers(profile, r_eps, inner)
    if at is None:
        return []
    text = f"Z{at:.2f} 附近凹处容不下刀尖圆弧 R{r_eps:g}（凹圆角小于 R{r_eps:g} 或槽宽小于 {2 * r_eps:g} mm）：刀路按刀尖圆弧能到的位置走，那里车出来是 R{r_eps:g} 的圆弧，不是图纸的形状"
    return [text]


def nose_comp(profile, r_eps, inner=False, seg_deg=10.0):
    """刀尖圆弧补偿（ADR-0106 Q2 第 4 步）：轮廓 [(z, d), …] → 假想刀尖要走的点 [(z, d), …]。
    外圆刀（刀尖方位 3）：刀尖圆弧中心沿轮廓外法向偏 rε 走，假想刀尖 = 圆心 − (rε, rε)（z、半径）；
    内孔刀（方位 2）：圆心往孔中心一侧偏，假想刀尖 = 圆心 + (−rε, +rε)。
    外圆、端面上假想刀尖就是接触点，路径不变；倒角、锥面上路径平移，外凸的拐角绕一段外切折线（每 seg_deg 一段，顶点不被切进）。
    凹处容不下刀尖圆弧时圆心改按包络走（M49 P1 包 B，书 7 章②），给用户的提示见 nose_fit_notes"""
    if r_eps <= 0 or len(profile) < 2:
        return list(simplify(profile))
    out, _pts, _at = _nose_centers(profile, r_eps, inner, seg_deg)
    sgn = -1.0 if inner else 1.0
    shift = (-r_eps, -r_eps) if not inner else (-r_eps, r_eps)
    return simplify([(z + shift[0], 2 * (sgn * r + shift[1])) for z, r in out])


def _follow(prof, f, stock_d, clear=CLEAR, comp=None):
    """comp="wear"（ADR-0227）：快移到起点那一段开 G42、最后快移回安全距离那一段 G40，轨迹不变"""
    z0, d0 = prof[0]
    xo = max(stock_d, max(d for _, d in prof)) + 2 * clear
    mv = [{"t": "rapid", "x": d0, "z": clear}, {"t": "feed", "x": d0, "z": z0, "f": f, "lead": True}]
    mv += [{"t": "feed", "x": d, "z": z, "f": f} for z, d in prof[1:]]
    zl = prof[-1][0]
    mv += [{"t": "feed", "x": xo, "z": zl, "f": f, "exit": True}, {"t": "rapid", "x": xo, "z": clear}]
    if comp == "wear":
        mv[0]["comp"], mv[-1]["comp"] = "right", "off"
    return mv


def ap_vary_check(v) -> float:
    """变切深比例（ADR-0255 第 4 条）：0 ≤ v ≤ 0.5"""
    if not isinstance(v, numbers.Real) or isinstance(v, bool) or not math.isfinite(v) or not 0.0 <= v <= 0.5:
        raise CamError(f"变切深比例 ap_vary 要在 0 ~ 0.5 之间：{v!r}")
    return float(v)


def _layer_aps(ap, vary):
    """各层切深（ADR-0255 第 4 条）：轮流取 ap、ap × (1 − vary)；vary = 0 每层都是 ap"""
    k = 0
    while True:
        yield ap * (1.0 - vary) if k % 2 else ap
        k += 1


def _vary_note(vary, ap):
    return f"，变切深 ap / {ap * (1 - vary):g} 轮流（分散沟槽磨损）" if vary > 0 else ""


def turn_rough(profile, stock_d, ap, f, allow_r=0.3, allow_z=0.1, profile_pass=True, nose_r=0.0, clear=CLEAR, retract=0.5, ap_vary=0.0):
    """分层粗车（相当于 FANUC G71，展开成直线段）：每层直径减 2×ap，车到碰到留余量的轮廓为止；
    最后（profile_pass）沿留余量的轮廓走一刀，去掉分层留下的台阶（刀尖圆弧 nose_r 补偿）。
    ap_vary > 0：各层切深轮流取 ap、ap × (1 − ap_vary)（ADR-0255）"""
    ap = _step("粗车切深 ap", ap)
    vary = ap_vary_check(ap_vary)
    z_monotone_check(profile)
    tgt = with_allowance(profile, allow_r, allow_z)
    dmin = min(d for _, d in tgt)
    _passes("分层粗车", math.ceil(max(0.0, stock_d - dmin) / (2 * ap * (1 - vary / 2))))
    if profile_type(tgt) == 2:
        return _rough_type2(tgt, stock_d, ap, f, allow_r, allow_z, nose_r, clear, retract, vary)
    mv = [{"t": "comment", "text": f"分层粗车（每层 ap={ap:g}{_vary_note(vary, ap)}，留余量 径向 {allow_r:g} 轴向 {allow_z:g}）"}]
    d = stock_d
    aps = _layer_aps(ap, vary)
    while d > dmin + 1e-6:
        d_new = max(d - 2 * next(aps), dmin)
        zstop = z_reach(tgt, d_new + 1e-6)
        if zstop < -1e-6:
            mv += [{"t": "rapid", "x": d_new, "z": clear}, {"t": "feed", "x": d_new, "z": zstop, "f": f},
                   {"t": "feed", "x": d_new + 2 * retract, "z": zstop + retract, "f": f, "exit": True},
                   {"t": "rapid", "x": d_new + 2 * retract, "z": clear}]
        d = d_new
    if not profile_pass:
        return mv
    mv.append({"t": "comment", "text": "沿留余量的轮廓走一刀"})
    return mv + _follow(nose_comp(tgt, nose_r), f, stock_d, clear=clear)


def prime_feed(kappa_deg, f=None, hex_mm=None):
    """全向反向纵车的进给（ADR-0255 第 3 条）：写了 hex（最大切屑厚度）→ f = hex ÷ sin κ；没写用 f。返回 (f, 说明)"""
    if not isinstance(kappa_deg, numbers.Real) or isinstance(kappa_deg, bool) or not 0.0 < kappa_deg < 90.0:
        raise CamError(f"全向反向纵车要写朝 +Z 走刀那条刃的主偏角 kappa_deg（0 ~ 90°，照刀具样本，不设缺省）：{kappa_deg!r}")
    s = math.sin(math.radians(kappa_deg))
    if hex_mm is not None:
        h = _step("最大切屑厚度 hex", hex_mm)
        return h / s, f"进给 f = hex ÷ sin κ = {h:g} ÷ sin {kappa_deg:g}° = {h / s:.4g} mm/r"
    return _step("进给 f", f), f"进给 f = {f:g} mm/r（切屑厚度 hex = f × sin κ = {f * s:.4g} mm）"


def turn_prime(profile, stock_d, ap, f, kappa_deg, f_plunge=None, allow_r=0.3, allow_z=0.1, nose_r=0.0, clear=CLEAR, retract=0.5,
               ap_vary=0.0, note=""):
    """全向反向纵车（山特维克 PrimeTurning 式，ADR-0255 第 2 条）：一型轮廓、棒料毛坯。每层直径减 2×ap，
    在这层要车到的左端（留余量轮廓碰到这层直径处）上方 retract 进给切入，沿 +Z 车出端面以外 clear，抬到下一层上方再来；
    最后沿留余量的轮廓走一刀（同常规分层，往 −Z 用另一条刃，进给取切入进给）。切入进给 f_plunge 没写取 f × sin κ（切屑厚度不超过 hex）"""
    ap = _step("粗车切深 ap", ap)
    vary = ap_vary_check(ap_vary)
    z_monotone_check(profile)
    tgt = with_allowance(profile, allow_r, allow_z)
    if profile_type(tgt) == 2:
        raise CamError(f"全向反向纵车只做一型轮廓：这次装夹的外圆轮廓有凹槽（Z{pocket_z(tgt):.2f} 处往左变小），改用常规分层粗车")
    fp = f * math.sin(math.radians(kappa_deg)) if f_plunge is None else _step("切入进给 f_plunge", f_plunge)
    dmin = min(d for _, d in tgt)
    _passes("全向反向纵车", math.ceil(max(0.0, stock_d - dmin) / (2 * ap * (1 - vary / 2))))
    mv = [{"t": "comment", "text": f"全向反向纵车（从轴肩切入、往 +Z 车出；κ {kappa_deg:g}°，{note or f'f {f:g}'}，切入 f {fp:.4g}；"
                                    f"每层 ap={ap:g}{_vary_note(vary, ap)}，留余量 径向 {allow_r:g} 轴向 {allow_z:g}）"}]
    d = stock_d
    aps = _layer_aps(ap, vary)
    up = None                                         # 上一层车完抬到的高度（直径）
    while d > dmin + 1e-6:
        d_new = max(d - 2 * next(aps), dmin)
        zstop = z_reach(tgt, d_new + 1e-6)
        if zstop < -1e-6:
            x_in = d + 2 * retract
            if up is None or abs(up - x_in) > 1e-9:
                mv.append({"t": "rapid", "x": x_in, "z": clear})
            mv += [{"t": "rapid", "x": x_in, "z": zstop}, {"t": "feed", "x": d_new, "z": zstop, "f": fp, "entry": True},
                   {"t": "feed", "x": d_new, "z": clear, "f": f}]
            up = d_new + 2 * retract
            mv.append({"t": "rapid", "x": up, "z": clear})
        d = d_new
    mv.append({"t": "comment", "text": f"沿留余量的轮廓走一刀（往 −Z，进给取切入进给 {fp:.4g}：任何主偏角下切屑厚度都不超过 hex）"})
    return mv + _follow(nose_comp(tgt, nose_r), fp, stock_d, clear=clear)


def offset_profile(profile, delta, step=0.05):
    """回转体轮廓 [(z, d), …] 向外均匀偏置 delta（mm，按半径）→ 新轮廓：零件截面（轮廓与轴线之间）做闵可夫斯基和，
    轴肩、端面也都留 delta（铸锻件毛坯的均匀余量，ADR-0239）；两端各往外伸 delta。轮廓按 step 加密后逐点求包络"""
    if delta <= 0:
        raise CamError(f"毛坯余量要大于 0（现在 {delta:g}）")
    pts = []
    for (z0, d0), (z1, d1) in itertools.pairwise(profile):
        n = max(1, math.ceil(math.hypot(z1 - z0, (d1 - d0) / 2) / step))
        pts += [(z0 + (z1 - z0) * k / n, (d0 + (d1 - d0) * k / n) / 2) for k in range(n)]
    pts.append((profile[-1][0], profile[-1][1] / 2))
    P = np.array(pts)
    zs = np.arange(P[:, 0].min() - delta, P[:, 0].max() + delta + step / 2, step)
    r = np.zeros_like(zs)
    for zp, rp in P:
        m = np.abs(zs - zp) <= delta
        r[m] = np.maximum(r[m], rp + np.sqrt(np.maximum(delta * delta - (zs[m] - zp) ** 2, 0.0)))
    out = [(float(z), float(2 * rr)) for z, rr in zip(zs, r, strict=True)]
    if profile[0][0] > profile[-1][0]:                 # 保持原来的走向
        out.reverse()
    return simplify(out, tol=1e-3)


def _pt_seg_dist(p, a, b):
    """点 p 到线段 ab 的距离（标量）"""
    ax, ay = b[0] - a[0], b[1] - a[1]
    t = 0.0 if ax == ay == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * ax + (p[1] - a[1]) * ay) / (ax * ax + ay * ay)))
    return math.hypot(p[0] - a[0] - t * ax, p[1] - a[1] - t * ay)


def turn_pattern(profile, stock_profile, ap, f, allow_r=0.3, allow_z=0.1, nose_r=0.0, clear=CLEAR, retract=0.5):
    """仿形粗车（铸锻件毛坯，相当于 FANUC G73 的仿形，ADR-0239）：留余量、按刀尖圆弧补偿后的轮廓向外等距偏置出 n 层
    （层距 = 毛坯离它最远处 ÷ n ≤ ap；等距偏置而不是 G73 的整体平移——轴肩内角、端面也是每层不超过 ap），从外往里一层层车；
    每层只从它第一次进到毛坯里的地方车到最后一次离开毛坯的地方（两头的空走不车），中间偶有出毛坯的短段照常进给过去；
    各层都只车到本次装夹轮廓的左端为止。profile、stock_profile：本次装夹坐标 [(z, d), …]（Z0 在右端面，向左为负）。"""
    ap = _step("仿形粗车切深 ap", ap)
    T = nose_comp(with_allowance(profile, allow_r, allow_z), nose_r)
    zs = [z for z, _ in T]
    zmin_t, zmax_t = min(zs), max(zs)
    Tr = [(z, d / 2) for z, d in T]
    far = 0.0                                         # 毛坯边界离留余量轮廓最远多少（半径平面里的距离；毛坯在轮廓里面的点不算）
    for z in np.arange(zmin_t, zmax_t + 1e-9, 0.1).tolist() + [z for z, _ in stock_profile if zmin_t <= z <= zmax_t]:
        rs = d_at(stock_profile, z) / 2
        if rs <= d_at(T, z) / 2 + 1e-9:
            continue
        far = max(far, min(_pt_seg_dist((z, rs), a, b) for a, b in itertools.pairwise(Tr)))
    if far <= 1e-6:
        return [{"t": "comment", "text": "仿形粗车：毛坯已经在留余量的轮廓以内，不用粗车"}]
    n = _passes("仿形粗车", math.ceil(far / ap - 1e-9))
    xo = max(d for _, d in stock_profile) + 2 * clear
    mv = [{"t": "comment", "text": f"仿形粗车（铸锻件毛坯：离轮廓最远 {far:.3f} mm，{n} 层、层距 {far / n:.3f} mm，留余量 径向 {allow_r:g} 轴向 {allow_z:g}）"}]
    for i in range(n - 1, -1, -1):
        path = T if i == 0 else offset_profile(T, far * i / n)
        path = [(z, d) for z, d in path if z >= zmin_t - 1e-9]
        if path[-1][0] > zmin_t + 1e-9:               # 只车到本次装夹轮廓的左端
            path.append((zmin_t, d_at(offset_profile(T, far * i / n), zmin_t) if i else T[-1][1]))
        inside = [d < d_at(stock_profile, z) - 1e-9 for z, d in path]
        segs_in = [k for k in range(len(path) - 1) if inside[k] or inside[k + 1]
                   or (path[k][1] + path[k + 1][1]) / 2 < d_at(stock_profile, (path[k][0] + path[k + 1][0]) / 2) - 1e-9]
        if not segs_in:
            continue
        a, b = segs_in[0], segs_in[-1] + 1
        run = path[a:b + 1]
        z0, d0 = run[0]
        if a == 0 and z0 >= -1e-9:                    # 从右端（端面已车平，右边是空的）沿 Z 进刀
            mv += [{"t": "rapid", "x": d0, "z": max(clear, z0 + clear)}, {"t": "feed", "x": d0, "z": z0, "f": f}]
        else:                                         # 起点在毛坯外面：在毛坯最大直径以外快移过去，沿 X 快移到离它 retract、进给到点
            mv += [{"t": "rapid", "x": xo, "z": max(clear, z0)}, {"t": "rapid", "x": xo, "z": z0},
                   {"t": "rapid", "x": d0 + 2 * retract, "z": z0}, {"t": "feed", "x": d0, "z": z0, "f": f, "entry": True}]
        mv += [{"t": "feed", "x": d, "z": z, "f": f} for z, d in run[1:]]
        ze, de = run[-1]
        mv += [{"t": "feed", "x": de + 2 * retract, "z": ze, "f": f, "exit": True} if ze > zmin_t + 1e-9
               else {"t": "feed", "x": xo, "z": ze, "f": f, "exit": True},
               {"t": "rapid", "x": xo, "z": ze}, {"t": "rapid", "x": xo, "z": max(clear, ze)}]     # 终点在毛坯外（或轮廓左端）：沿 X 退出
    return mv


def _cut_levels(poly, levels):
    """折线 [(z, d)] 上插入与各水平线 d = L 的交点"""
    out = [poly[0]]
    for (z0, d0), (z1, d1) in itertools.pairwise(poly):
        xs = []
        for L in levels:
            if (d0 - L) * (d1 - L) < 0:
                t = (L - d0) / (d1 - d0)
                xs.append((t, (z0 + t * (z1 - z0), L)))
        out += [p for _, p in sorted(xs)]
        out.append((z1, d1))
    return out


def _rough_type2(tgt, stock_d, ap, f, allow_r, allow_z, nose_r, clear, retract, vary=0.0):
    """二型轮廓（有凹槽）的分层粗车（书命题 6.5.2，M49 P1 包 B）：每层只车“上一层高度以下还有料”的那几段，
    刀尖沿 max(这一层高度, 补偿后的留余量轮廓) 走——凹槽里也一层一层下，每刀切深不超过 ap；
    在槽右边上方快移过去、进给下刀；一段车完先斜退（不超过这一段宽度的一半），再往右上快移到右边走过的最高处 + 退刀量，
    快移回安全距离。每层都贴着轮廓走过，不再另走“沿轮廓一刀”"""
    T = nose_comp(tgt, nose_r)
    dmin = min(d for _, d in T)
    mv = [{"t": "comment", "text": f"分层粗车（二型轮廓：凹槽也分层，每层 ap={ap:g}{_vary_note(vary, ap)}，留余量 径向 {allow_r:g} 轴向 {allow_z:g}）"}]
    xo = max(stock_d, max(d for _, d in T)) + 2 * clear
    d = stock_d
    aps = _layer_aps(ap, vary)
    while d > dmin + 1e-6:
        d_new = max(d - 2 * next(aps), dmin)
        Q = _cut_levels(T, [d, d_new])
        runs, cur = [], None
        for k in range(len(Q) - 1):
            if (Q[k][1] + Q[k + 1][1]) / 2 < d - 1e-9:
                cur = [k, k + 1] if cur is None else [cur[0], k + 1]
            elif cur is not None:
                runs.append(cur)
                cur = None
        if cur is not None:
            runs.append(cur)
        for k0, k1 in runs:
            run = Q[k0:k1 + 1]
            path = simplify([(z, max(dd, d_new)) for z, dd in run])
            zr, zl = run[0][0], run[-1][0]
            if k0 == 0:                                              # 从轮廓右端进刀
                mv += [{"t": "rapid", "x": path[0][1], "z": clear}, {"t": "feed", "x": path[0][1], "z": path[0][0], "f": f}]
            else:                                                    # 凹槽右边：在上面快移过去，进给下刀
                h_in = min(stock_d, max([d, *(dd for z, dd in Q if z >= zr - 1e-12)])) + 2 * retract
                mv += [{"t": "rapid", "x": h_in, "z": clear}, {"t": "rapid", "x": h_in, "z": zr},
                       {"t": "feed", "x": path[0][1], "z": path[0][0], "f": f, "entry": True}]
            mv += [{"t": "feed", "x": dd, "z": z, "f": f} for z, dd in path[1:]]
            if k1 == len(Q) - 1:                                     # 车到轮廓左端：沿 X 退出
                mv += [{"t": "feed", "x": xo, "z": zl, "f": f, "exit": True}, {"t": "rapid", "x": xo, "z": clear}]
                continue
            r1 = min(retract, (zr - zl) / 2)
            h_out = min(stock_d, max([d, *(dd for z, dd in Q if z >= zl - 1e-12)])) + 2 * retract
            mv += [{"t": "feed", "x": path[-1][1] + 2 * r1, "z": zl + r1, "f": f, "exit": True},      # 斜退后往右上快移出槽
                   {"t": "rapid", "x": h_out, "z": zl + 2 * r1}, {"t": "rapid", "x": h_out, "z": clear}]
        d = d_new
    return mv


def turn_finish(profile, stock_d, f, nose_r=0.0, clear=CLEAR, comp=None):
    if comp == "wear":
        text = f"精车轮廓（刀尖圆弧 R{nose_r:g} 已补偿，磨损模式刀补 G42 / G40）" if nose_r > 0 else "精车轮廓（磨损模式刀补 G42 / G40）"
    else:
        text = "精车轮廓" + (f"（刀尖圆弧 R{nose_r:g} 已补偿）" if nose_r > 0 else "")
    return [{"t": "comment", "text": text}, *_follow(nose_comp(profile, nose_r), f, stock_d, clear=clear, comp=comp)]


def turn_groove(z, d_bottom, width, d_from, f, tool_width, clear=CLEAR, corner_r=0.0):
    """切槽：z 是槽右侧位置，刀位点在刀的右刀尖；槽宽于刀时多刀并排。刀片两角有圆角 rε 时只有中间 w − 2rε 是平的：
    每刀错开不超过平直段的 80 %，槽底不留脊（书 9 章①；原来按刃宽的 80 % 排，rε 大的刀片两刀之间留脊）。槽底两角是 R rε"""
    if width < tool_width - 1e-9:
        raise CamError(f"槽宽 {width:g} 小于刀宽 {tool_width:g}")
    if corner_r < 0 or 2 * corner_r >= tool_width - 1e-9:
        raise CamError(f"切槽刀片圆角 R{corner_r:g} 不对：要小于刀宽 {tool_width:g} 的一半")
    mv = [{"t": "comment", "text": f"切槽：Z{z:g} 槽宽 {width:g} 槽底 Ø{d_bottom:g}，刀宽 {tool_width:g}"}]
    span = width - tool_width
    flat = tool_width - 2 * corner_r
    n = 1 if span < 1e-9 else math.ceil(span / (0.8 * flat) - 1e-9) + 1
    for k in range(n):
        zk = z - (span * k / (n - 1) if n > 1 else 0.0)
        mv += [{"t": "rapid", "x": d_from + 2 * clear, "z": zk}, {"t": "feed", "x": d_bottom, "z": zk, "f": f},
               {"t": "rapid", "x": d_from + 2 * clear, "z": zk}]
    return mv


ISO_D3 = 1.22687  # ISO 965-1：普通外螺纹小径 d3 = d − 1.22687·P（车外螺纹的牙底直径）


def thread_infeeds(depth, first_max=0.25, spring=1, min_step=None):
    """螺纹各刀的累计径向切深：等切削面积递减 a_i = depth·√(i/n)，第一刀不超过 first_max；最后 spring 刀光刀（不进刀）。
    min_step（最小切深，刀片样本给；书 8 章⑧）：√ 律的增量小于它时改为每刀 min_step，最后一刀到底——大螺距不再几百刀"""
    if depth <= 0:
        raise CamError("螺纹牙深要大于 0")
    n = max(3, math.ceil((depth / first_max) ** 2 - 1e-9))
    out = [depth * math.sqrt(i / n) for i in range(1, n + 1)]
    if min_step:
        if min_step <= 0:
            raise CamError("螺纹最小切深要大于 0")
        cut = [out[0]]
        while cut[-1] < depth - 1e-9:
            nxt = depth * math.sqrt(len(cut) + 1) / math.sqrt(n) if len(cut) < n else depth
            cut.append(min(depth, max(nxt, cut[-1] + min_step)))
        out = cut
    return out + [depth] * spring


# ---------------------------------------------------------------- 固定循环的展开规则（ADR-0106 Q3a）
# 程序里写 G71 / G70 / G76 时，仿真、回读比对都按下面的规则展开；出刀路时（选了固定循环）也用同一套规则，
# 所以仿真的就是程序里写的。数控系统自己的展开细节可能略有不同（各家、各版本），程序头写“未经实机验证”。
def g71_expand(blocks, x0, z0, d, e, u, w, f):
    """G71 外圆粗车循环（FANUC 一型）：blocks 是精车轮廓 [(x, z), …]（第一个点只动 X：(x_ns, z0)）。
    从起点 (x0, z0) 起每层直径减 2d，车到碰到轮廓（偏移 U 直径、W 轴向）为止，45° 退 e，快移回 z0；最后沿偏移后的轮廓走一刀，回起点"""
    prof = [(z + w, x + u) for x, z in blocks]                 # (z, d)
    dmin = min(dd for _, dd in prof)
    mv = []
    x = x0
    while x > dmin + 1e-6:
        xn = max(x - 2 * d, dmin)
        zstop = z_reach(prof, xn + 1e-6)
        through = all(dd < xn + 1e-6 for _, dd in prof)       # 这一层一直没碰到轮廓：车到轮廓左端
        if through or zstop < prof[1][0] - 1e-6:              # 车进轮廓起点以左才走（书 6 章⑤：原判 z0，多一层空刀）
            mv += [{"t": "rapid", "x": xn, "z": z0}, {"t": "feed", "x": xn, "z": zstop, "f": f},
                   {"t": "feed", "x": xn + 2 * e, "z": zstop + e, "f": f, "exit": True}, {"t": "rapid", "x": xn + 2 * e, "z": z0}]
        x = xn
    mv += [{"t": "rapid", "x": prof[0][1], "z": z0}]
    mv += [{"t": "feed", "x": dd, "z": z, "f": f} for z, dd in prof[1:]]
    mv += [{"t": "feed", "x": x0, "z": prof[-1][0], "f": f, "exit": True}, {"t": "rapid", "x": x0, "z": z0}]
    return mv


def g70_expand(blocks, x0, z0, f):
    """G70 精车循环：从起点沿 blocks 走一遍（第一个点快移），回起点"""
    mv = [{"t": "rapid", "x": blocks[0][0], "z": z0}]
    mv += [{"t": "feed", "x": x, "z": z, "f": f} for x, z in blocks[1:]]
    mv += [{"t": "feed", "x": x0, "z": blocks[-1][1], "f": f, "exit": True}, {"t": "rapid", "x": x0, "z": z0}]
    return mv


def cycle95_profile(contour, nose_r, fal):
    """CYCLE95 的刀路轮廓（ADR-0190）：程序里写的零件轮廓 [(z, d), …] 按刀尖半径 rε 补偿，再沿轮廓等距偏 FAL。
    等距偏移与补偿一起做：按半径 rε + FAL 求假想刀尖，再把假想刀尖挪回 FAL（z + FAL、直径 + 2·FAL）"""
    if fal <= 0:
        return nose_comp(contour, nose_r)
    return [(z + fal, d + 2 * fal) for z, d in nose_comp(contour, nose_r + fal)]


def cycle95_depths(x0, dmin, mid):
    """CYCLE95 粗车各刀直径：总深 (x0 − dmin)/2 按每刀不超过 MID（半径）平均分（Cycles 手册 11/2006 §4.5：39 / 5 → 8 刀 × 4.875）"""
    total = (x0 - dmin) / 2
    if total <= 1e-9:
        return []
    n = max(1, math.ceil(total / mid - 1e-9))
    return [x0 - 2 * total * k / n for k in range(1, n + 1)]


def cycle95_rough(contour, nose_r, fal, x0, z0, mid, vrt, f):
    """CYCLE95 粗车（VARI 1：纵向、外圆，一型轮廓）按手册 §4.5 Sequence 展开：每刀 G0 进到这一层直径，G1 车到碰到轮廓，
    沿轮廓走到上一层直径，两轴各抬 VRT，G0 回起点 Z；最后先 X 后 Z 回循环起点"""
    prof = cycle95_profile(contour, nose_r, fal)
    dmin, dmax = min(d for _, d in prof), max(d for _, d in prof)
    mv = []
    prev = x0
    for xk in cycle95_depths(x0, dmin, mid):
        through = all(d < xk + 1e-6 for _, d in prof)
        zs = prof[-1][0] if through else z_reach(prof, xk + 1e-6)
        mv += [{"t": "rapid", "x": xk, "z": z0}, {"t": "feed", "x": xk, "z": zs, "f": f}]
        xe, ze = xk, zs
        if not through:                                 # 沿轮廓走到上一层直径（上一刀与轮廓的交点）
            def ahead(z, d, zs=zs, xk=xk):               # 交点以左的轮廓点；同一 Z 的竖直台阶上、比这一层直径大的点也算
                return z < zs - 1e-9 or (abs(z - zs) <= 1e-9 and d > xk + 1e-9)

            if prev <= dmax + 1e-9:
                ztop = z_reach(prof, prev - 1e-9)
                path = [(z, d) for z, d in prof if ahead(z, d) and z > ztop - 1e-9 and d < prev - 1e-9] + [(ztop, prev)]
            else:                                       # 上一层比轮廓最大直径还大：沿轮廓走到左端
                path = [(z, d) for z, d in prof if ahead(z, d)]
            for z, d in path:
                mv.append({"t": "feed", "x": d, "z": z, "f": f})
                xe, ze = d, z
        mv += [{"t": "feed", "x": xe + 2 * vrt, "z": ze + vrt, "f": f, "exit": True}, {"t": "rapid", "x": xe + 2 * vrt, "z": z0}]
        prev = xk
    mv += [{"t": "rapid", "x": x0, "z": z0}]
    return mv


def cycle95_finish(contour, nose_r, fal, x0, z0, f):
    """CYCLE95 精车（VARI 5）按手册 §4.5 Sequence 展开：G0 到轮廓起点前方（Z 加余量 + rε + 1 mm），G1 到起点，
    沿轮廓车完（精车不留余量），两轴同时 G0 回起点"""
    prof = nose_comp(contour, nose_r)
    z_s, d_s = prof[0]
    mv = [{"t": "rapid", "x": d_s, "z": min(z0, z_s + fal + nose_r + 1.0)}, {"t": "feed", "x": d_s, "z": z_s, "f": f, "lead": True}]
    mv += [{"t": "feed", "x": d, "z": z, "f": f} for z, d in prof[1:]]
    mv += [{"t": "rapid", "x": x0, "z": z0}]
    return mv


def g76_depths(k, dd, spring=1, dmin=0.0):
    """G76 各刀累计切深：dd·√i（i = 1, 2, …），每刀增量不小于 dmin（G76 的 Q 最小切深），到 k 为止，再光 spring 刀。
    k、dd、dmin 按程序里的微米取整后的值"""
    out, i = [], 1
    while True:
        a = min(max(dd * math.sqrt(i), (out[-1] if out else 0.0) + dmin), k)
        out.append(a)
        if a >= k - 1e-9:
            break
        i += 1
    return out + [k] * spring


def turn_part(z, d_from, f, tool_width, clear=CLEAR, x_end=-1.0, chamfer=0.0, d_part=None, slow_d=None):
    """切断：z 是零件左端面（刀位点在切断刀右刀尖，刀宽往左），从 d_from 外面直进到中心以下（x_end）。
    - chamfer > 0：切断前用右刀尖倒零件左端的 45° 角（d_part 是倒角处的外径）：先在 z 处预切到倒角根部以下 0.4 mm
      给刀让位，再从 z + chamfer 处切到 d_part，斜着走到 (d_part − 2·chamfer, z)，接着切断；倒角不能大于刀宽。
    - slow_d：直径小于它以后进给减半（缺省 max(0.2·d_from, 4)）——快到中心时转速被 G50 限住、线速度下降，零件要掉，减小冲击。
    零件掉下来。"""
    if tool_width <= 0:
        raise CamError("切断刀宽要大于 0")
    if chamfer > 0 and (d_part is None or chamfer > tool_width + 1e-9 or d_part - 2 * chamfer <= 0):
        raise CamError(f"切断前倒角 C{chamfer:g} 要给外径，且不能大于切断刀宽 {tool_width:g}")
    xo = d_from + 2 * clear
    slow = min(max(0.2 * d_from, 4.0), d_from) if slow_d is None else slow_d
    mv = [{"t": "comment", "text": f"切断：Z{z:g}，刀宽 {tool_width:g}" + (f"，切断前倒角 C{chamfer:g}" if chamfer > 0 else "")
           + f"，Ø{slow:g} 以下进给减半"}, {"t": "rapid", "x": xo, "z": z}]
    if chamfer > 0:
        mv += [{"t": "feed", "x": d_part - 2 * chamfer - 0.4, "z": z, "f": f}, {"t": "rapid", "x": xo, "z": z},
               {"t": "rapid", "x": xo, "z": z + chamfer}, {"t": "feed", "x": d_part, "z": z + chamfer, "f": f},
               {"t": "feed", "x": d_part - 2 * chamfer, "z": z, "f": f}]
    mv += [{"t": "feed", "x": slow, "z": z, "f": f}, {"t": "feed", "x": x_end, "z": z, "f": f / 2},
           {"t": "rapid", "x": xo, "z": z}]
    return mv


def turn_face_groove(d_in, d_out, depth, f, tool_width, clear=CLEAR, peck=0.0, first_d=None):
    """端面槽（沿 Z 切）：槽在端面上，内径 d_in、外径 d_out、深 depth。刀位点在端面切槽刀的外侧刀尖（半径大的一边），
    刀宽沿半径往里；槽宽于刀时从外往里多刀并排，每刀重叠 20%。peck > 0 时分段啄进排屑。"""
    w = (d_out - d_in) / 2
    if w < tool_width - 1e-9:
        raise CamError(f"端面槽宽 {w:g} 小于刀宽 {tool_width:g}")
    if depth <= 0:
        raise CamError("端面槽深要大于 0")
    mv = [{"t": "comment", "text": f"端面槽：Ø{d_in:g} ~ Ø{d_out:g}，深 {depth:g}，刀宽 {tool_width:g}"}]
    span = w - tool_width
    n = 1 if span < 1e-9 else math.ceil(span / (0.8 * tool_width) - 1e-9) + 1
    xs = [d_out - 2 * (span * k / (n - 1) if n > 1 else 0.0) for k in range(n)]
    if first_d is not None and n > 1:
        # 第一刀放在刀具的第一刀直径范围与槽的交集里（ADR-0162 T5、书推论 9.3.2）：第一刀之后往外扩到外壁，再往里扩到内壁，
        # 每一刀都与已切部分重叠，刀板就不碰壁
        x0 = min(max(float(first_d), d_in + 2 * tool_width), d_out)
        step = 2 * span / (n - 1)
        outer = [x0 + step * k for k in range(1, math.ceil((d_out - x0) / step - 1e-9) + 1)]
        outer = [min(x, d_out) for x in outer]
        inner = [x0 - step * k for k in range(1, math.ceil((x0 - (d_in + 2 * tool_width)) / step - 1e-9) + 1)]
        inner = [max(x, d_in + 2 * tool_width) for x in inner]
        xs = [x0, *outer, *inner]
    for xk in xs:
        mv.append({"t": "rapid", "x": xk, "z": clear})
        stops = [-depth] if peck <= 0 else [max(-depth, -peck * (i + 1)) for i in range(math.ceil(depth / peck))]
        for zt in stops:
            mv += [{"t": "feed", "x": xk, "z": zt, "f": f}]
            if peck > 0 and zt > -depth + 1e-9:
                mv += [{"t": "rapid", "x": xk, "z": clear}, {"t": "rapid", "x": xk, "z": zt + 0.5}]
        mv.append({"t": "rapid", "x": xk, "z": clear})
    return mv


ISO_D1 = 1.08253   # 内螺纹小径 D1 = D − 1.08253·P（ISO 68-1：D1 = D − 2·(5/8)·H，H = 0.866025·P）
THREAD_H = {"r": 0.640327, "npt": 0.8}   # 锥管螺纹牙高 h / P：R 系列 ISO 7-1（55°），NPT ASME B1.20.1（60°）；内外相同
THREAD_FORMS = {"iso": "ISO 68-1 60°", "r": "ISO 7-1 55°", "npt": "ASME B1.20.1 NPT 60°"}


def thread_depth(pitch, internal=False, form="iso"):
    """单边牙深：ISO 68-1 外螺纹按 d3（0.6134P）、内螺纹按 D1 到 D（0.5413P）；R、NPT 锥管螺纹按各自标准的牙高"""
    if form in THREAD_H:
        return THREAD_H[form] * pitch
    return (ISO_D1 if internal else ISO_D3) * pitch / 2


def g76_params(depth, first_max=0.25, min_step=None):
    """G76 程序里写的牙高 k、第一刀 Δd、最小切深 Δdmin（μm）：Δd 往上取整，保证 n 刀到底（四舍五入会多一刀空刀，书 8 章⑧）"""
    n = max(3, math.ceil((depth / first_max) ** 2 - 1e-9))
    k_um = round(depth * 1000)
    return {"k_um": k_um, "dd_um": math.ceil(k_um / math.sqrt(n) - 1e-6),
            "dmin_um": max(1, round(min_step * 1000)) if min_step else 1}


def turn_thread(z_start, z_end, d_major, pitch, first_max=0.25, spring=1, run_in=None, internal=False, taper=0.0, starts=1,
                clear=CLEAR, g76=False, form="iso", depth=None, min_step=None):
    """车螺纹（G32 逐刀，各系统都认）：从 z_start 右边 run_in（缺省 2 个螺距、至少 clear）起刀车到 z_end。
    - 外螺纹牙底按 ISO 965-1 的 d3（牙深 0.6134P），从大径往里进刀；
    - internal=True 内螺纹：底孔是小径 D1 = D − 1.0825P，从小径往外进刀到大径 D（牙深 0.5413P），退刀往中心让；
    - taper 锥螺纹：直径每毫米长度的变化（1:16 写 0.0625），d_major 是 z_start 处的大径，往左变大；
    - starts 多头螺纹：导程 = 头数 × 螺距，每一刀按头数分度，起刀点依次往右挪一个螺距；
    - form 牙型：iso（缺省）、r（ISO 7-1 锥管螺纹，55°）、npt（ASME B1.20.1），牙深见 thread_depth；
    - depth 最后一刀的切深（从起切面量：外螺纹大径、内螺纹小径 / 牙顶；按刀尖圆弧与公差带算的见 threads.cut_depth），不给按标准牙深；
    - min_step 最小切深（刀片样本给），不给不限。
    动作 thread：x（本刀直径）、z、pitch（导程，G32 的 F）"""
    if z_end >= z_start:
        raise CamError("螺纹从右往左车：z_end 要小于 z_start")
    if pitch <= 0 or d_major <= 0 or starts < 1:
        raise CamError("螺纹直径、螺距要大于 0，头数至少 1")
    if form not in THREAD_FORMS:
        raise CamError(f"螺纹牙型 {form} 不认识：可用 iso、r、npt")
    h0 = thread_depth(pitch, internal, form)        # 内螺纹的起切面：小径（牙顶）= 大径 − 2·标准牙高
    depth = h0 if depth is None else float(depth)
    if depth <= 0:
        raise CamError("螺纹牙深要大于 0")
    lead = starts * pitch
    run = run_in if run_in is not None else max(2 * lead, clear)
    zs0 = z_start + run

    def dia(z):                                     # 该 z 处的大径
        return d_major + taper * (z_start - z)

    kind = "内" if internal else ""
    extra = (f"，{THREAD_FORMS[form]}" if form != "iso" else "") + (f"，锥度 1:{1 / taper:g}" if taper else "") + (f"，{starts} 头（导程 {lead:g}）" if starts > 1 else "")
    root = f"牙底 Ø{(d_major - 2 * h0 + 2 * depth) if internal else (d_major - 2 * depth):.3f}"
    mv = [{"t": "comment", "text": f"车{kind}螺纹 M{d_major:g}x{pitch:g}{extra}：Z{z_start:g} ~ Z{z_end:g}，{root}"}]
    if g76:                                         # 出 G76：切深按程序里的微米值和 G76 的展开规则
        gp = g76_params(depth, first_max, min_step)
        infeeds = g76_depths(gp["k_um"] / 1000, gp["dd_um"] / 1000, spring, gp["dmin_um"] / 1000)
    else:
        infeeds = thread_infeeds(depth, first_max, spring, min_step)
    for k in range(starts):                        # 多头：一个头车完再车下一个（与 G76 每个头一段循环一致）
        for a in infeeds:
            zs = zs0 + k * pitch
            if internal:
                xs, xe = dia(zs) - 2 * h0 + 2 * a, dia(z_end) - 2 * h0 + 2 * a
                xo = max(min(xs, xe) - 2 * a - 2 * clear, 0.2 * (d_major - 2 * h0))
            else:
                xs, xe = dia(zs) - 2 * a, dia(z_end) - 2 * a
                xo = max(dia(zs), dia(z_end)) + 2 * clear
            if g76 and taper:                       # G76 的锥度 R 只写到 0.001：起点按舍入后的 R 定，回读展开与刀路一致（书稿 8 章③）
                xs = xe + 2 * round((xs - xe) / 2, 3)
            mv += [{"t": "rapid", "x": xo, "z": zs}, {"t": "rapid", "x": xs, "z": zs},
                   {"t": "thread", "x": xe, "z": z_end, "pitch": lead}, {"t": "rapid", "x": xo, "z": z_end},
                   {"t": "rapid", "x": xo, "z": zs}]
    return mv


def lathe_drill(depth, d, f, peck=0.0, tip_angle=118.0):
    """车床尾座方向钻中心孔（X0，沿 -Z）：depth 是全直径段深度，钻尖再往里 d/2/tan(顶角/2)；peck > 0 时每钻 peck 退到孔口排屑"""
    if depth <= 0 or d <= 0:
        raise CamError("钻孔直径、深度要大于 0")
    z_tip = -(depth + d / 2 / math.tan(math.radians(tip_angle / 2)))
    mv = [{"t": "comment", "text": f"钻孔 Ø{d:g} 深 {depth:g}（钻尖到 Z{z_tip:.3f}）"}, {"t": "rapid", "x": 0.0, "z": CLEAR}]
    z = 0.0
    while z > z_tip + 1e-9:
        nz = max(z - peck, z_tip) if peck > 0 else z_tip
        if z < 0:
            mv.append({"t": "rapid", "x": 0.0, "z": z + 0.5})
        mv += [{"t": "feed", "x": 0.0, "z": nz, "f": f}, {"t": "rapid", "x": 0.0, "z": CLEAR}]
        z = nz
    return mv


def inner_profile(segments):
    """内孔 [(直径, 深度), …]（从孔口往里）→ 内轮廓 [(z, d), …]，z 从 0 递减"""
    pts, z = [], 0.0
    for d, depth in segments:
        if d <= 0 or depth <= 0:
            raise CamError("内孔每段直径、深度要大于 0")
        pts += [(z, d), (z - depth, d)]
        z -= depth
    return simplify(pts)


def z_reach_inner(prof, d):
    """从孔口往里沿内轮廓走，内径一直 ≥ d 的最深位置（镗孔每层镗到这里为止）"""
    last = prof[0][0]
    if prof[0][1] < d - 1e-9:
        return 0.0
    for (z0, d0), (z1, d1) in itertools.pairwise(prof):
        if d1 < d - 1e-9:
            if abs(z1 - z0) < 1e-12:
                return z0
            return z0 + (z1 - z0) * (d0 - d) / (d0 - d1)
        last = z1
    return last


def turn_bore(inner, hole_d, ap, f, allow_r=0.3, f_finish=None, nose_r=0.0, clear=CLEAR, retract=0.5, comp=None):
    """镗内孔：从已钻的孔 hole_d 起分层扩到留余量的内轮廓，再沿内轮廓精镗一刀。刀位点在镗刀刀尖，退刀往孔中心让 1 mm。
    comp="wear"（ADR-0227）：精镗那一刀快移到起点开 G41、最后快移退出 G40，轨迹不变"""
    dmax = max(d for _, d in inner)
    if hole_d >= min(d for _, d in inner) - 1e-9:
        raise CamError(f"预钻孔 Ø{hole_d:g} 不小于内孔最小直径")
    ap = _step("镗孔切深 ap", ap)
    tgt = [(z, d - 2 * allow_r) for z, d in inner]
    _passes("粗镗", math.ceil(max(0.0, dmax - 2 * allow_r - hole_d) / (2 * ap)))
    mv = [{"t": "comment", "text": f"粗镗（每层 ap={ap:g}，留余量 {allow_r:g}）"}]
    d = hole_d
    levels = sorted({dd for _z, dd in tgt if dd > hole_d + 1e-6})   # 各段留余量后的直径：每层不跨过它们（书 1 章⑤：原来一步跨过 Ø12 段，精镗一刀切 1.0）
    while d < dmax - 2 * allow_r - 1e-6:
        d_new = min(d + 2 * ap, dmax - 2 * allow_r, *[lv for lv in levels if lv > d + 1e-6])
        zstop = z_reach_inner(tgt, d_new - 1e-6)
        if zstop + allow_r < -1e-6:              # 台阶端面也留余量 allow_r（书 1 章⑤：原来粗镗镗到端面本身）
            zstop += allow_r
        if zstop < -1e-6:
            mv += [{"t": "rapid", "x": d_new, "z": clear}, {"t": "feed", "x": d_new, "z": zstop, "f": f},
                   {"t": "feed", "x": d_new - 2 * retract, "z": zstop + retract, "f": f, "exit": True},
                   {"t": "rapid", "x": d_new - 2 * retract, "z": clear}]
        d = d_new
    mv.append({"t": "comment", "text": "精镗内轮廓（磨损模式刀补 G41 / G40）" if comp == "wear" else "精镗内轮廓"})
    ff = f_finish or f
    prof = nose_comp(inner, nose_r, inner=True)
    mv += [{"t": "rapid", "x": prof[0][1], "z": clear, **({"comp": "left"} if comp == "wear" else {})}]
    mv += [{"t": "feed", "x": dd, "z": z, "f": ff, **({"lead": True} if i == 0 else {})} for i, (z, dd) in enumerate(prof)]
    zl = prof[-1][0]
    mv += [{"t": "feed", "x": hole_d, "z": zl, "f": ff, "exit": True}, {"t": "rapid", "x": hole_d, "z": clear, **({"comp": "off"} if comp == "wear" else {})}]
    return mv


# ---------------------------------------------------------------- 2.5 轴铣削（矩形、长圆）
def rounded_rect(x0, y0, x1, y1, r, ccw=True, seg_deg=10.0, outside=False):
    """圆角矩形的顶点（r = 0 为尖角矩形），逆时针或顺时针；首尾不重复。
    圆角用折线近似：缺省内接（折线在圆弧内侧）；outside=True 时外切（折线在圆弧外侧）——外轮廓刀心路径要用外切，
    否则刀具在圆角处切进零件（弦高 r·(1 − cos(Δθ/2))）。"""
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        raise CamError("矩形尺寸要大于 0")
    r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    if r < 1e-9:
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    else:
        pts = []
        n = max(1, math.ceil(90 / seg_deg))
        for cx, cy, a0 in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
            if outside:
                step = 90 / n
                ro = r / math.cos(math.radians(step / 2))
                arc = [(r, a0)] + [(ro, a0 + step * (k + 0.5)) for k in range(n)] + [(r, a0 + 90)]
            else:
                arc = [(r, a0 + 90 * k / n) for k in range(n + 1)]
            pts += [(cx + rr * math.cos(math.radians(t)), cy + rr * math.sin(math.radians(t))) for rr, t in arc]
    return pts if ccw else pts[::-1]


def stadium(a, b, r, seg_deg=10.0):
    """长圆（两端半圆、中线 a→b、半径 r）的顶点，逆时针。"""
    ax, ay = a
    bx, by = b
    ang = math.atan2(by - ay, bx - ax)
    n = max(2, math.ceil(180 / seg_deg))
    pts = [(bx + r * math.cos(ang - math.pi / 2 + math.pi * k / n), by + r * math.sin(ang - math.pi / 2 + math.pi * k / n))
           for k in range(n + 1)]
    pts += [(ax + r * math.cos(ang + math.pi / 2 + math.pi * k / n), ay + r * math.sin(ang + math.pi / 2 + math.pi * k / n))
            for k in range(n + 1)]
    return pts


def mill_slot(a, b, width, depth, tool_d, step_down, f, f_plunge, safe=5.0):
    """直槽 / 键槽（a、b 为两端圆心）：每层从 a 斜线下刀到 b，再回 a；槽宽大于刀径时再沿槽边（刀心偏置）绕一圈。"""
    if width < tool_d - 1e-9:
        raise CamError(f"槽宽 {width:g} 小于刀具直径 {tool_d:g}")
    off = (width - tool_d) / 2
    ring = stadium(a, b, off) if off > 1e-6 else None
    layers = _layers(depth, step_down)
    mv = [{"t": "comment", "text": f"铣槽：宽 {width:g} 深 {depth:g}，刀具 Ø{tool_d:g}，分 {layers} 层"},
          {"t": "rapid", "x": a[0], "y": a[1], "z": safe}, {"t": "rapid", "x": a[0], "y": a[1], "z": 0.5}]
    for k in range(layers):
        z1 = -depth * (k + 1) / layers
        mv.append({"t": "feed", "x": b[0], "y": b[1], "z": z1, "f": f_plunge})
        mv.append({"t": "feed", "x": a[0], "y": a[1], "z": z1, "f": f})
        if ring:
            mv += [{"t": "feed", "x": x, "y": y, "z": z1, "f": f} for x, y in [*ring, ring[0]]]
            mv.append({"t": "feed", "x": a[0], "y": a[1], "z": z1, "f": f})
    mv.append({"t": "rapid", "x": a[0], "y": a[1], "z": safe})
    return mv


TROCH_PITCH_D = 0.10      # 摆线铣槽缺省步距（每圈前进量）= 0.1 × 刀径：最大径向切宽 ae 就是步距；算法选择，可在特征里写 pitch 改
TROCH_TOOL_MAX = 0.70     # 摆线铣槽缺省选刀：刀径不大于槽宽的 0.7 倍（刀心圆才有余量摆）；算法选择，可写 tool_d 指定
TROCH_SEG_DEG = 5.0       # 刀心圆每段圆心角（点都在圆上，后处理圆弧拟合 ADR-0180 合成 G02 / G03）


def mill_slot_troch(a, b, width, depth, tool_d, step_down, f, pitch=None, safe=5.0):
    """摆线铣槽（ADR-0229，对标清单 A6）：刀比槽窄，刀心绕槽中线上一串圆心走整圈（逆时针 = 顺铣），
    每圈圆心沿 a→b 前进一个步距，圈与圈之间沿右侧壁直线接上；最大径向切宽 = 步距，可以吃大切深。
    每层：在 a 端的刀心圆上螺旋下刀 → 一圈圈摆到 b → 沿槽壁（刀心偏置）绕一圈清掉圈间残留，正好回到起点。"""
    tool_d = _step("刀具直径", tool_d)
    width = _step("槽宽", width)
    p = _step("摆线步距", pitch if pitch is not None else TROCH_PITCH_D * tool_d)
    rc = (width - tool_d) / 2
    if p >= tool_d:
        raise CamError(f"摆线步距 {p:g} 要小于刀径 {tool_d:g}")
    if rc <= p + 1e-9:
        raise CamError(f"摆线铣槽：槽宽 {width:g}、刀 Ø{tool_d:g}，刀心圆半径 {rc:g} 不大于步距 {p:g}，摆不开；换小刀或用普通铣槽")
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    L = math.hypot(bx - ax, by - ay)
    ux, uy = ((bx - ax) / L, (by - ay) / L) if L > 1e-9 else (1.0, 0.0)
    th0 = math.atan2(-ux, uy)                      # 右侧（走向的右手边）方向角
    n = math.ceil(L / p - 1e-9) if L > 1e-9 else 0
    pe = L / n if n else 0.0
    cen = [(ax + ux * pe * k, ay + uy * pe * k) for k in range(n + 1)]
    nseg = math.ceil(360 / TROCH_SEG_DEG - 1e-9)

    def on(c, i):
        t = th0 + 2 * math.pi * i / nseg
        return c[0] + rc * math.cos(t), c[1] + rc * math.sin(t)

    def _arc(c, back=False):
        return {"cx": c[0], "cy": c[1], "cw": False, **({"half": 1} if back else {})}

    sx, sy = on(cen[0], 0)
    layers = _layers(depth, step_down)
    mv = [{"t": "comment", "text": f"摆线铣槽：宽 {width:g} 深 {depth:g}，刀具 Ø{tool_d:g}，步距 {p:g}，分 {layers} 层"},
          {"t": "rapid", "x": sx, "y": sy, "z": safe}, {"t": "rapid", "x": sx, "y": sy, "z": 0.5}]
    ring = stadium((ax, ay), (bx, by), rc)
    z0 = 0.5
    for k in range(layers):
        z1 = -depth * (k + 1) / layers
        drop = z0 - z1
        turns = max(1, math.ceil(drop / (2 * math.pi * rc * math.tan(math.radians(HELIX_ANGLE_DEG))) - 1e-9))
        m = turns * nseg
        mv += [{"t": "feed", "x": x, "y": y, "z": z0 - drop * i / m, "f": f}
               for i in range(1, m + 1) for x, y in [on(cen[0], i)]]
        for j, c in enumerate(cen):                # 每圈分前后两个半圆标真圆弧（arc 标注，ADR-0180 照写成 G03，不靠拟合）
            mv += [{"t": "feed", "x": x, "y": y, "z": z1, "f": f, "arc": _arc(c, 2 * i > nseg)}
                   for i in range(1, nseg + 1) for x, y in [on(c, i)]]
            if j < n:
                x, y = on(cen[j + 1], 0)
                mv.append({"t": "feed", "x": x, "y": y, "z": z1, "f": f})
        h = (len(ring) - 2) // 2                   # 长圆：b 端半圆 ring[0..h]、直线到 a 端半圆起点 ring[h+1]、a 端半圆到 ring[-1]（= 起点）
        mv += [{"t": "feed", "x": x, "y": y, "z": z1, "f": f, **({"arc": _arc((bx, by))} if i <= h else {"arc": _arc((ax, ay))} if i > h + 1 else {})}
               for i, (x, y) in enumerate(ring) if i > 0]
        z0 = z1
    mv.append({"t": "rapid", "x": sx, "y": sy, "z": safe})
    return mv


HELIX_R_FACTOR = 0.6      # 螺旋下刀：刀心圆半径 = 0.6 × 刀径（刀心圆直径 1.2 D，中间只留 0.2 D 的小芯）；算法选择，不是样本数据
HELIX_ANGLE_DEG = 3.0      # 螺旋下刀的斜升角（教学示意值）
HELIX_SEGS = 36            # 每圈段数


def helix_entry(cx, cy, rh, z_top, z_bot, f, f_flat):
    """螺旋下刀（ADR-0162 T4，刀不能过中心或没写时用）：刀心绕 (cx, cy) 半径 rh 的圆，从 z_top 螺旋下到 z_bot，再走一整圈平的。
    刀心始终在已切过的圈上，刀底中心不扎进整料。"""
    drop = z_top - z_bot
    turns = max(1, math.ceil(drop / (2 * math.pi * rh * math.tan(math.radians(HELIX_ANGLE_DEG))) - 1e-9))
    n = turns * HELIX_SEGS
    hx = {"arc": {"cx": cx, "cy": cy, "cw": False, "helix": 1}}     # 真螺旋标注（ADR-0307）；平走的一圈不标
    mv = [{"t": "feed", "x": cx + rh * math.cos(2 * math.pi * i / HELIX_SEGS), "y": cy + rh * math.sin(2 * math.pi * i / HELIX_SEGS),
           "z": z_top - drop * i / n, "f": f, **hx} for i in range(1, n + 1)]
    mv += [{"t": "feed", "x": cx + rh * math.cos(2 * math.pi * i / HELIX_SEGS), "y": cy + rh * math.sin(2 * math.pi * i / HELIX_SEGS),
            "z": z_bot, "f": f_flat} for i in range(1, HELIX_SEGS + 1)]
    return mv


POCKET_STEP_MAX = 0.70   # 环切行距上限（倍刀径）：相邻两环直角顶点间对角线中点离两边刀心 s·√2/2，要不大于 R → s ≤ 0.707D


def _pocket_layer(rings, z1, f, comp):
    """一层的环（由里往外）；comp="wear"（ADR-0228）：从里一圈（或下刀点）直线走到贴壁一圈起点那一段开 G41（型腔里逆时针 = 顺铣，
    刀在走向左侧），贴壁一圈走完再直线回到开补偿前那一点、这一段 G40。只多这一段回程，别的点不变"""
    mv = []
    for i, ring in enumerate(rings):
        pts = [*ring, ring[0]] if len(ring) > 2 else ring
        seg = [{"t": "feed", "x": x, "y": y, "z": z1, "f": f} for x, y in pts]
        if comp == "wear" and i == len(rings) - 1:
            seg[0]["comp"] = "left"
        mv += seg
    return mv


def mill_pocket(rect, corner_r, depth, tool_d, stepover, step_down, f, f_plunge, safe=5.0, entry="ramp", comp=None):
    """矩形型腔（圆角 corner_r）：刀心可走的区域是向内偏一个刀具半径的矩形；每层从中心斜线下刀，由里往外一圈圈铣，
    最外一圈贴着型腔壁。刀具半径大于转角圆角时转角会留料（检查里报残留）。
    comp="wear"（磨损模式，ADR-0228）：贴壁一圈 G41 开、走完回到里面 G40 关，刀心路径不变"""
    x0, y0, x1, y1 = rect
    tool_d = _step("刀具直径", tool_d)
    stepover = _step("行距（刀径的倍数）stepover", stepover)
    layers = _layers(depth, step_down)
    rt = tool_d / 2
    ix0, iy0, ix1, iy1 = x0 + rt, y0 + rt, x1 - rt, y1 - rt
    if ix1 < ix0 - 1e-9 or iy1 < iy0 - 1e-9:
        raise CamError(f"型腔太窄，Ø{tool_d:g} 的刀放不进去")
    step = min(stepover, POCKET_STEP_MAX) * tool_d   # 环与环相距大于 √2·R 时直角处留残岛（书 11 章③），按 0.70 倍刀径封顶
    _passes("型腔环切", math.ceil(max(0.0, min(ix1 - ix0, iy1 - iy0)) / 2 / step))
    rings = []
    k = 0
    while True:
        _passes("型腔环切", k)
        off = k * step
        rx0, ry0, rx1, ry1 = ix0 + off, iy0 + off, ix1 - off, iy1 - off
        if rx1 - rx0 < 1e-6 or ry1 - ry0 < 1e-6:
            cx, cy = (ix0 + ix1) / 2, (iy0 + iy1) / 2
            if rx1 - rx0 > -2 * step or ry1 - ry0 > -2 * step:  # 剩一条中线
                hx = max(0.0, (ix1 - ix0) / 2 - off)
                hy = max(0.0, (iy1 - iy0) / 2 - off)
                rings.append([(cx - hx, cy - hy), (cx + hx, cy + hy)])
            break
        r_off = max(0.0, corner_r - rt - off)
        rings.append(rounded_rect(rx0, ry0, rx1, ry1, r_off))
        k += 1
    rings = rings[::-1]  # 由里往外
    if comp == "wear" and len(rings[-1]) <= 2:
        raise CamError(f"型腔太窄：Ø{tool_d:g} 的刀只走一条中线、没有贴壁一圈，磨损模式刀补用不上（ADR-0228）")
    mv = [{"t": "comment", "text": f"铣型腔：深 {depth:g}，刀具 Ø{tool_d:g}，行距 {min(stepover, POCKET_STEP_MAX):g} 倍刀径，分 {layers} 层"}]
    cx, cy = (ix0 + ix1) / 2, (iy0 + iy1) / 2
    rh = min(HELIX_R_FACTOR * tool_d, (ix1 - ix0) / 2, (iy1 - iy0) / 2) if entry == "helix" else 0.0
    helix = entry == "helix" and rh >= tool_d / 2 - 1e-9        # 型腔太窄放不下螺旋（刀心圆小于刀半径，中心会扎料）：退回斜线下刀
    for k in range(layers):
        z0, z1 = -depth * k / layers, -depth * (k + 1) / layers
        if helix:
            mv += [{"t": "rapid", "x": cx + rh, "y": cy, "z": safe}, {"t": "rapid", "x": cx + rh, "y": cy, "z": z0 + 0.5}]
            mv += helix_entry(cx, cy, rh, z0 + 0.5, z1, f_plunge, f)
            back = (mv[-1]["x"], mv[-1]["y"])
            lay = _pocket_layer(rings, z1, f, comp)
            back = next(((lay[i - 1]["x"], lay[i - 1]["y"]) for i, m in enumerate(lay) if m.get("comp") and i), back)
            mv += lay
            if comp == "wear":
                mv.append({"t": "feed", "x": back[0], "y": back[1], "z": z1, "f": f, "comp": "off"})
            mv.append({"t": "rapid", "x": mv[-1]["x"], "y": mv[-1]["y"], "z": safe})
            continue
        mv += [{"t": "rapid", "x": cx, "y": cy, "z": safe}, {"t": "rapid", "x": cx, "y": cy, "z": z0 + 0.5}]
        # 中心一小段来回斜线下刀
        ramp = min(3 * tool_d, max(ix1 - ix0, iy1 - iy0) / 2)
        if ix1 - ix0 >= iy1 - iy0:
            mv += [{"t": "feed", "x": cx + ramp / 2, "y": cy, "z": (z0 + z1) / 2, "f": f_plunge},
                   {"t": "feed", "x": cx, "y": cy, "z": z1, "f": f_plunge}]
        else:
            mv += [{"t": "feed", "x": cx, "y": cy + ramp / 2, "z": (z0 + z1) / 2, "f": f_plunge},
                   {"t": "feed", "x": cx, "y": cy, "z": z1, "f": f_plunge}]
        back = (cx, cy)
        lay = _pocket_layer(rings, z1, f, comp)   # 环都是同心的、在刀心可走区域内，直线连过去不会碰壁
        back = next(((lay[i - 1]["x"], lay[i - 1]["y"]) for i, m in enumerate(lay) if m.get("comp") and i), back)
        mv += lay
        if comp == "wear":                         # 回到开补偿前那一点（已铣过的里面）关补偿
            mv.append({"t": "feed", "x": back[0], "y": back[1], "z": z1, "f": f, "comp": "off"})
        mv.append({"t": "rapid", "x": mv[-1]["x"], "y": mv[-1]["y"], "z": safe})
    return mv


def mill_contour(rect, corner_r, depth, tool_d, step_down, f, safe=5.0, comp=None):
    """矩形外轮廓（圆角 corner_r）：刀心在轮廓外偏一个刀具半径，顺铣（沿顺时针绕工件），分层；从下边中点外侧切入、切出。
    comp="wear"（磨损模式，ADR-0223）：刀心路径不变，切入段记 comp left（顺铣刀在走向左侧，G41）、切出段记 comp off（G40）"""
    x0, y0, x1, y1 = rect
    rt = tool_d / 2
    ring = rounded_rect(x0 - rt, y0 - rt, x1 + rt, y1 + rt, corner_r + rt, ccw=False, outside=True)
    start = ((x0 + x1) / 2, y0 - rt)
    k = min(range(len(ring)), key=lambda i: math.dist(ring[i], start))
    seq = [start, *ring[k:], *ring[:k], start]
    lead = (start[0], start[1] - tool_d)
    layers = _layers(depth, step_down)
    mv = [{"t": "comment", "text": f"铣外轮廓：深 {depth:g}，刀具 Ø{tool_d:g}，顺铣，分 {layers} 层"}]
    for k in range(layers):
        z1 = -depth * (k + 1) / layers
        mv += [{"t": "rapid", "x": lead[0], "y": lead[1], "z": safe}, {"t": "rapid", "x": lead[0], "y": lead[1], "z": 0.5},
               {"t": "feed", "x": lead[0], "y": lead[1], "z": z1, "f": f / 2}]
        ring_mv = [{"t": "feed", "x": x, "y": y, "z": z1, "f": f} for x, y in seq]
        out_mv = {"t": "feed", "x": lead[0], "y": lead[1], "z": z1, "f": f}
        if comp == "wear":
            ring_mv[0]["comp"] = "left"
            out_mv["comp"] = "off"
        mv += ring_mv
        mv += [out_mv, {"t": "rapid", "x": lead[0], "y": lead[1], "z": safe}]
    return mv


def order_holes(holes, start=(0.0, 0.0)):
    """孔序（书 12 章⑦）：最近邻起步、再 2-opt，距离按切比雪夫（X、Y 快移同时走，时间看较长的一轴）。
    holes 是 (x, y, ...) 元组，只按前两位排；起点缺省为工件原点。孔数 ≤ 2 照原样。"""
    hs = list(holes)
    if len(hs) <= 2:
        return hs

    def d(a, b):
        return max(abs(a[0] - b[0]), abs(a[1] - b[1]))

    rest, cur, path = hs[:], tuple(start), []
    while rest:                                    # 最近邻；距离相等按输入顺序
        k = min(range(len(rest)), key=lambda i: (d(cur, rest[i]), i))
        cur = rest.pop(k)
        path.append(cur)
    pts = [tuple(start)] + path
    better = True
    while better:                                  # 2-opt（开路径，起点固定）
        better = False
        for i in range(1, len(pts) - 1):
            for j in range(i + 1, len(pts)):
                a, b = pts[i - 1], pts[i]
                c = pts[j]
                e = pts[j + 1] if j + 1 < len(pts) else None
                old = d(a, b) + (d(c, e) if e else 0.0)
                new = d(a, c) + (d(b, e) if e else 0.0)
                if new < old - 1e-9:
                    pts[i:j + 1] = pts[i:j + 1][::-1]
                    better = True
    return pts[1:]


def drill(points, depth, peck, f, r_plane=2.0, safe=5.0, z=None, ref=None, height=None, bt=None, order=True):
    """钻孔（G81 / G83）：钻尖到 Z = z；不给 z 时到 −depth。ref（ADR-0174，只影响注释）：None（老写法）、"full" 全径深、"tip" 钻尖深、
    "unset" 口径没写、"through" 通孔（height 毛坯高、bt 破出量）"""
    zb = -depth if z is None else z
    points = order_holes(points) if order else list(points)
    n = len(points)
    if ref == "full":
        head = f"钻孔：{n} 个孔，全径深 {depth:g}（钻尖到 Z{zb:.3f}）"
    elif ref == "tip":
        head = f"钻孔：{n} 个孔，钻尖深 {depth:g}"
    elif ref == "unset":
        head = f"钻孔：{n} 个孔，深 {depth:g}（口径没写，按钻尖深）"
    elif ref == "through":
        head = f"钻孔：{n} 个孔，通孔（毛坯高 {height:g}、破出 {bt:g}，钻尖到 Z{zb:.3f}）"
    else:
        head = f"钻孔：{n} 个孔，深 {depth:g}"
    mv = [{"t": "comment", "text": head + (f"，啄钻每次 {peck:g}" if peck else "")}]
    for x, y in points:
        mv.append({"t": "drill", "x": x, "y": y, "z": zb, "r": r_plane, "q": peck, "f": f, "safe": safe})
    return mv


def drill_tip_len(d, tip_angle_deg):
    """钻尖长度 L = d/2 / tan(σ/2)（ADR-0174）"""
    return d / 2 / math.tan(math.radians(tip_angle_deg / 2))


# ---------------------------------------------------------------- 切削参数
def spindle_rpm(vc_m_min, d_mm, max_rpm):
    """n = 1000·v_c / (π·D)，不超过机床最高转速。"""
    return min(1000 * vc_m_min / (math.pi * max(d_mm, 1e-6)), max_rpm)


BALL_AP_DEFAULT = 0.2      # 球头精加工没给切深时按 0.2 mm 定有效直径（书 22 章⑤的算例值；教学示意）


def ball_eff_d(d, ap, beta_deg=0.0):
    """球头刀有效直径（书第 5 章命题 5.5.2）：刀轴与表面法向夹 β、切深 ap 时参与切削的最大直径
    D·sin(β + arccos(1 − 2ap/D))，β + 那个角 ≥ 90° 时取 D"""
    ap = min(max(float(ap), 1e-6), d / 2)
    a = math.acos(1 - 2 * ap / d) + math.radians(abs(beta_deg))
    return d if a >= math.pi / 2 else d * math.sin(a)


def mill_csink(holes, d_cs, angle, f, tip_d=0.0, safe=5.0):
    """锪孔口（倒角刀直进，同 G81）：holes [(x, y, z 孔口)]；锪到孔口直径 d_cs 的深度 = (d_cs − 刀尖直径) / 2 / tan(锥角/2)。"""
    holes = order_holes(holes)                     # 孔序：最近邻 + 2-opt（书 12 章⑦）
    if not 0 < angle < 180 or d_cs <= tip_d:
        raise CamError(f"锪孔口：孔口直径 Ø{d_cs:g} 要大于刀尖直径 Ø{tip_d:g}，锥角在 0 ~ 180°")
    dz = (d_cs - tip_d) / 2 / math.tan(math.radians(angle / 2))
    mv = [{"t": "comment", "text": f"锪孔口 Ø{d_cs:g}×{angle:g}°（锪深 {dz:.3f}）"}]
    return mv + [{"t": "drill", "x": x, "y": y, "z": ze - dz, "r": ze + 2.0, "f": f, "safe": safe} for x, y, ze in holes]


def mill_drill(holes, f, safe=5.0, clear=2.0):
    """钻孔（G81，同 FreeCAD 钻孔工序缺省的不排屑）：holes [(x, y, 孔口最高处 z, 钻到 z)]；R 平面在孔口最高处之上 clear。
    给 FreeCAD 判为不能钻的孔用（孔口在斜面上，ADR-0209）"""
    holes = order_holes(holes)                     # 孔序：最近邻 + 2-opt（书 12 章⑦）
    mv = [{"t": "comment", "text": "钻孔"}]
    return mv + [{"t": "drill", "x": x, "y": y, "z": zb, "r": ze + clear, "q": 0.0, "f": f, "safe": safe} for x, y, ze, zb in holes]


def mill_spot(holes, d_spot, angle, f, tip_d=0.0, safe=5.0):
    """点钻（ADR-0288）：holes [(x, y, z 孔口)]；点到锥口直径 d_spot（同锪孔口的算法），一孔一次 G81"""
    mv = mill_csink(holes, d_spot, angle, f, tip_d=tip_d, safe=safe)
    mv[0] = {"t": "comment", "text": f"点钻 锥口 Ø{d_spot:g}×{angle:g}°"}
    return mv


# 铰削余量（直径上，Alvord-Polk 推荐的“滑动标尺”，Cutting Tool Engineering《Getting reaming right》）：孔径上限 mm → (下限, 上限) mm
REAM_STOCK = ((2.38, 0.076, 0.152), (6.35, 0.203, 0.254), (12.7, 0.305, 0.381), (25.4, 0.432, 0.508), (50.8, 0.508, 0.635),
              (math.inf, 0.762, 0.889))
REAM_WINDOW = (0.5, 1.5)       # 铰前钻头可用的余量窗口：推荐下限 × 0.5 ~ 上限 × 1.5（米制钻头 0.1 一档，推荐范围太窄会一把都挑不到）


def ream_stock(d):
    """孔径 d 的推荐铰削余量（直径上）(下限, 上限)"""
    return next((lo, hi) for top, lo, hi in REAM_STOCK if d <= top + 1e-9)


def ream_predrill(d, drills):
    """铰 Ø d 的孔用哪个钻头先钻（ADR-0288）：余量 d − 钻径 在窗口里、离推荐中值最近的；没有返回 None。drills：钻头直径表"""
    lo, hi = ream_stock(d)
    a0, a1 = lo * REAM_WINDOW[0], hi * REAM_WINDOW[1]
    mid = (lo + hi) / 2
    ok = [x for x in drills if a0 - 1e-9 <= d - x <= a1 + 1e-9]
    return min(ok, key=lambda x: (abs(d - x - mid), -x)) if ok else None


REAM_RETRACT = {"ream": "G85", "feed": "G85", "stop": "G86", "orient": "G76"}


def mill_ream(holes, f, safe=5.0, clear=2.0):
    """铰孔（G85：进给铰到底、进给退回 R 平面，ADR-0288）：holes [(x, y, 孔口 z, 铰到 z)]"""
    holes = order_holes(holes)
    mv = [{"t": "comment", "text": "铰孔"}]
    return mv + [{"t": "drill", "x": x, "y": y, "z": zb, "r": ze + clear, "q": 0.0, "f": f, "safe": safe, "cycle": "ream"}
                 for x, y, ze, zb in holes]


def mill_fine_bore(holes, f, retract="orient", shift=0.1, safe=5.0, clear=2.0, dwell=0.0):
    """精镗孔（ADR-0288）：holes [(x, y, 孔口 z, 镗到 z)]。退刀 retract：feed 进给退出（G85）、stop 主轴停后快退（G86）、
    orient 主轴定向、刀尖偏移 shift 后快退（G76，不划伤孔壁）。dwell 孔底暂停秒数，只配进给退出（G89，ADR-0289）"""
    if retract not in ("feed", "stop", "orient"):
        raise CamError(f"精镗退刀方式 {retract} 不认识（feed / stop / orient）")
    if retract == "orient" and not shift > 0:
        raise CamError("精镗主轴定向退刀（G76）要写刀尖偏移量（大于 0）")
    dwell = float(dwell or 0.0)
    if dwell < 0:
        raise CamError(f"精镗孔底暂停 {dwell:g} s 不能是负数")
    if dwell > 0 and retract != "feed":
        raise CamError("精镗孔底暂停只配进给退出（G89）：主轴停 / 定向退刀不暂停（ADR-0289）")
    holes = order_holes(holes)
    cyc = {"feed": "ream", "stop": "bore_stop", "orient": "bore_orient"}[retract]
    mv = [{"t": "comment", "text": f"精镗孔（{'G89' if dwell > 0 else REAM_RETRACT[retract]}）"}]
    out = []
    for x, y, ze, zb in holes:
        m = {"t": "drill", "x": x, "y": y, "z": zb, "r": ze + clear, "q": 0.0, "f": f, "safe": safe, "cycle": cyc}
        if retract == "orient":
            m["shift"] = float(shift)
        if dwell > 0:
            m["dwell_s"] = dwell
        out.append(m)
    return mv + out


BACK_BORE_CLEAR = 0.2        # 背镗穿孔：偏移后刀刃、刀杆离通孔壁至少留的间隙 mm（ADR-0293）


def mill_back_bore(holes, d, thru_d, depth, offset, edge, f, safe=5.0, clear=2.0, dwell=0.0):
    """背镗（ADR-0293，FANUC G87 / 海德汉 204）：holes [(x, y, 上表面 z, 底面 z)]；d 沉孔直径（= 镗刀调好的直径），thru_d 通孔直径，
    depth 沉孔深（从底面往上量），offset 镗杆偏心距（偏移量 Q / Q251），edge 刀刃高度（刀杆底到主切削刃 Q252），dwell 沉孔顶暂停 s。
    刀尖最低 r = 底面 − edge − clear，刀尖最高 z = 底面 + depth − edge"""
    d, thru_d, depth, dwell = float(d), float(thru_d), float(depth), float(dwell or 0.0)
    if offset is None or edge is None:
        raise CamError("背镗要在工序里填镗杆偏心距和刀刃高度（刀具样本上有），没填不算（ADR-0293）")
    e, edge = float(offset), float(edge)
    if not (e > 0 and edge > 0):
        raise CamError(f"背镗的镗杆偏心距（{e:g}）、刀刃高度（{edge:g}）都要大于 0")
    if dwell < 0:
        raise CamError(f"背镗沉孔顶暂停 {dwell:g} s 不能是负数")
    if not d > thru_d > 0:
        raise CamError(f"背镗的沉孔直径（{d:g}）要比通孔（{thru_d:g}）大")
    if not depth > 0:
        raise CamError(f"背镗沉孔深（{depth:g}）要大于 0")
    rh = thru_d / 2
    reach = d / 2 - e
    if reach > rh - BACK_BORE_CLEAR or e > rh - BACK_BORE_CLEAR:
        raise CamError(f"背镗穿孔过不去：偏移 {e:g} 后刀刃离孔轴 {reach:g} mm、刀杆偏 {e:g} mm，通孔半径 {rh:g} mm，"
                       f"两样都要比通孔半径小 {BACK_BORE_CLEAR:g} mm 以上（换偏心距合适的镗杆，ADR-0293）")
    holes = order_holes(holes)
    out = [{"t": "comment", "text": f"背镗 Ø{d:g} 深 {depth:g}（G87）"}]
    for x, y, zt, zb in holes:
        if depth >= zt - zb - 1e-9:
            raise CamError(f"背镗沉孔深（{depth:g}）要比材料厚度（{zt - zb:g}）小")
        m = {"t": "drill", "x": x, "y": y, "z": zb + depth - edge, "r": zb - edge - clear, "q": 0.0, "f": f, "safe": safe,
             "cycle": "back_bore", "shift": e, "top": zt, "bottom": zb, "depth": depth, "edge": edge}
        if dwell > 0:
            m["dwell_s"] = dwell
        out.append(m)
    return out


def mill_tap(holes, pitch, safe=5.0, hand="R", peck=0.0, peck_retract=0.0):
    """刚性攻丝：holes [(x, y, z 孔口, z 攻到)]；R 平面在孔口上 3 个螺距（至少 2 mm）。
    hand="L" 左旋（ADR-0294）：刀位带 hand: "L"，后处理出 G74 / 西门子负螺距 / 海德汉 Q239 负。
    peck > 0 啄式攻丝（ADR-0295）：刀位带 q（每次攻进深度，从 R 平面量起，每次退回 R）；q 不小于孔深的孔不写 q。
    peck_retract > 0 断屑式（ADR-0306）：写 q 的孔另带 retract（每刀只反转退这么多，最后一刀退回 R）"""
    if hand not in ("R", "L"):
        raise CamError(f"攻丝旋向 {hand} 不认识（R 右旋 / L 左旋）")
    if peck < 0:
        raise CamError(f"啄式攻丝每次攻进深度 {peck:g} 不能是负数（0 = 一次攻到底）")
    if peck_retract < 0:
        raise CamError(f"断屑退刀距离 {peck_retract:g} 不能是负数（0 = 每次退回 R 平面排屑）")
    if peck_retract > 0 and peck_retract >= peck - 1e-9:
        raise CamError(f"断屑退刀距离 {peck_retract:g} 要小于啄式每次攻进深度 {peck:g}（ADR-0306）")
    holes = order_holes(holes)                     # 孔序：最近邻 + 2-opt（书 12 章⑦）
    r = max(3 * pitch, 2.0)
    if peck > 0:
        brk = f" 断屑退 {peck_retract:g}" if peck_retract > 0 else ""
        mv = [{"t": "comment", "text": (f"攻丝 P{pitch:g}（左旋）啄式每次 {peck:g}" if hand == "L" else f"攻丝 P{pitch:g} 啄式每次 {peck:g}") + brk}]
    else:
        mv = [{"t": "comment", "text": f"攻丝 P{pitch:g}（左旋）" if hand == "L" else f"攻丝 P{pitch:g}"}]
    extra = {"hand": "L"} if hand == "L" else {}
    out = []
    for x, y, ze, zb in holes:
        m = {"t": "tap", "x": x, "y": y, "z": zb, "r": ze + r, "pitch": pitch, "safe": safe, **extra}
        if peck > 0 and peck < ze + r - zb - 1e-9:
            m["q"] = peck
            if peck_retract > 0:
                m["retract"] = peck_retract
        out.append(m)
    return mv + out


def tap_pecks(r: float, z: float, q: float) -> list:
    """啄式攻丝每刀攻到的 Z（ADR-0295）：从 R 平面往下 q、2q……，最后一刀到孔底 z；q 不大于 0 或不小于孔深时只有一刀"""
    if q <= 0 or q >= r - z - 1e-9:
        return [z]
    out, d = [], r - q
    while d > z + 1e-9:
        out.append(d)
        d -= q
    return out + [z]


def mill_cbore(x, y, d_cb, depth, z_entry, tool_d, step_down, f, safe=5.0, seg_deg=5.0):
    """铣沉孔（螺旋下刀 + 到底整圈）：刀心走半径 (D − d)/2 的圆，每圈降一层切深；刀径要不小于 D/2，中间才不留料。
    圆弧拆成每段不超过 seg_deg 的直线（与 FreeCAD 刀路换过来时一样）。"""
    rc = (d_cb - tool_d) / 2
    if rc < -1e-9:
        raise CamError(f"沉孔 Ø{d_cb:g} 比刀 Ø{tool_d:g} 还小")
    if tool_d < d_cb / 2 - 1e-9:
        raise CamError(f"铣沉孔 Ø{d_cb:g}：刀径 Ø{tool_d:g} 小于沉孔直径一半，中间会留料")
    n_turn = _layers(depth, step_down)
    n_seg = math.ceil(360 / seg_deg)
    mv = [{"t": "comment", "text": f"铣沉孔 Ø{d_cb:g} 深 {depth:g}：螺旋下刀 {n_turn} 圈"},
          {"t": "rapid", "x": x + rc, "y": y, "z": safe}, {"t": "rapid", "x": x + rc, "y": y, "z": z_entry + 0.5},
          {"t": "feed", "x": x + rc, "y": y, "z": z_entry, "f": f}]
    total = n_turn * n_seg
    hx = {"arc": {"cx": x, "cy": y, "cw": False, "helix": 1}} if rc > 0 else {}     # 螺旋段标真螺旋、底面整圈标平面圆弧（ADR-0307）
    flat = {"arc": {"cx": x, "cy": y, "cw": False}} if rc > 0 else {}
    for i in range(1, total + n_seg + 1):                         # 螺旋 n_turn 圈，再在底面走一整圈
        a = 2 * math.pi * i / n_seg
        z = z_entry - depth * min(i, total) / total
        mv.append({"t": "feed", "x": x + rc * math.cos(a), "y": y + rc * math.sin(a), "z": z, "f": f, **(hx if i <= total else flat)})
    mv += [{"t": "feed", "x": x, "y": y, "z": z_entry - depth, "f": f}, {"t": "rapid", "x": x, "y": y, "z": safe}]
    return mv


def mill_thread(holes, d_major, pitch, tool_d, f, teeth_len=0.0, safe=5.0, seg_deg=5.0, hand="R", external=False, starts=1,
                form="iso", taper=0.0):
    """铣螺纹（顺铣，主轴 M3）：holes [(x, y, z 螺纹顶, z 螺纹底)]。
    内螺纹刀心逆时针、外螺纹（external，ADR-0294）刀心顺时针；右旋内 / 左旋外从下往上，左旋内 / 右旋外从上往下，每圈一个导程。
    内螺纹刀心半径 rc = (D − 刀径)/2 收 δr，从孔中心走半圆切入到 rc；外螺纹 rc = (d + 刀径)/2 − 3H/4 放 δr，从螺柱外面半圆切入。
    多齿螺纹铣刀（teeth_len：有齿的长度 ≥ 螺纹长）只走一圈；单齿（teeth_len = 0）走 螺纹长/L 圈。
    多头（starts = n，ADR-0310）：导程 L = n × 螺距；单齿每头一遍、第 k 遍整遍绕轴转 k·360°/n；多齿一圈升 L 切完所有头。
    牙型与锥度（ADR-0311）：form iso / npt / r（55°），taper 直径每毫米长度的变化（1:16 写 0.0625）；d_major 是螺纹顶处大径，
    内锥往下变小、外锥往下变大；锥螺纹只用单齿刀，刀心半径按顶、底两处算好后随 Z 线性变，主螺旋不是圆弧、写直线。
    f 是刀心进给（刀刃处的进给 × rc / (D/2) 由调用方换算）。
    刀心半径修正（书 12 章⑤）：环形齿沿螺旋线扫过牙槽会变宽，不修中径偏（内大外小；M8×1.25 配 Ø6 内螺纹大 0.087）；按理想齿形算，未计刀具变形。"""
    if hand not in ("R", "L"):
        raise CamError(f"螺纹旋向 {hand} 不认识（R 右旋 / L 左旋）")
    if isinstance(starts, bool) or not isinstance(starts, (int, float)) or starts != int(starts) or starts < 1:
        raise CamError(f"螺纹头数 {starts} 要是正整数（ADR-0310）")
    starts = int(starts)
    if form not in THREAD_FORMS:
        raise CamError(f"螺纹牙型 {form} 不认识：可用 iso、npt、r（ADR-0311）")
    taper = float(taper or 0.0)
    if taper < 0:
        raise CamError(f"螺纹锥度 {taper:g} 不能是负数（直径每毫米长度的变化，1:16 写 0.0625；内外方向按内外定，ADR-0311）")
    holes = order_holes(holes)                     # 孔序：最近邻 + 2-opt（书 12 章⑦）
    from analysis.cam.threads import ANGLE, mill_center_radius, mill_center_radius_ext

    lead = starts * pitch
    ckw = {"lead": None if starts == 1 else lead, **({"form": form} if form != "iso" else {})}
    crf = mill_center_radius_ext if external else mill_center_radius
    cr = crf(d_major, pitch, tool_d, **ckw)
    rc = cr["rc"]
    n_seg = math.ceil(360 / seg_deg)
    h = n_seg // 2
    rot = -1.0 if external else 1.0                # 刀心转向：内逆时针、外顺时针（都是顺铣）
    up = (hand == "R") != external                 # 往上走：右旋内、左旋外
    D, Pt, T = d_major, pitch, tool_d
    ms = f" {starts} 头（导程 {lead:g}）" if starts > 1 else ""
    nm = f"M{D:g}×{Pt:g}" if form == "iso" else f"Ø{D:g}×P{Pt:g}"        # 管螺纹不写 M（大径是螺纹顶处的）
    if form != "iso" or taper:
        ms += f"，{THREAD_FORMS[form]}" + (f"，锥度 1:{1 / taper:g}" if taper else "")
    if external:
        t1 = (f"铣外螺纹 {nm}{ms} 左旋（刀 Ø{T:g}，顺时针往上，顺铣）" if hand == "L" else
              f"铣外螺纹 {nm}{ms}（刀 Ø{T:g}，顺时针往下，顺铣）")
        t2 = f"刀心半径 {rc:.4f}（理想 {cr['rc0']:.4f} 放 {-cr['dr']:.4f}：螺旋扫过牙槽变宽，不放中径小 {cr['dD2']:.3f}；按理想齿形算，未计刀具变形）"
    else:
        t1 = (f"铣内螺纹 {nm}{ms} 左旋（刀 Ø{T:g}，逆时针往下，顺铣）" if hand == "L" else
              f"铣内螺纹 {nm}{ms}（刀 Ø{T:g}，逆时针往上，顺铣）")
        t2 = f"刀心半径 {rc:.4f}（理想 {cr['rc0']:.4f} 收 {cr['dr']:.4f}：螺旋扫过牙槽变宽，不收中径大 {cr['dD2']:.3f}；按理想齿形算，未计刀具变形）"
    mv = [{"t": "comment", "text": t1}, {"t": "comment", "text": t2}]
    # 外螺纹进退刀半圆：圆心在刀心圆外 e 处，下刀点离大径 + 刀半径 1 mm
    e = max(0.5 * (d_major / 2 + tool_d / 2 + 1.0 - rc), 0.5) if external else rc / 2
    for x, y, ze, zb in holes:
        length = ze - zb
        multi = teeth_len >= length - 1e-9
        rcz = None                                 # 锥螺纹：刀心半径随 Z（ADR-0311 第 4 条）
        if taper:
            if multi:
                raise CamError(f"直齿多齿螺纹铣刀铣不了锥螺纹（各齿在同一圆柱上，切不出锥度 1:{1 / taper:g}）：换单齿刀或锥度螺纹铣刀（锥度多齿刀不在 ADR-0311）")
            sg = 1.0 if external else -1.0         # 内锥往下变小、外锥往下变大
            r_top = crf(d_major, pitch, tool_d, **ckw)["rc"]
            r_bot = crf(d_major + sg * taper * length, pitch, tool_d, **ckw)["rc"]

            def rcz(z, r_top=r_top, r_bot=r_bot, ze=ze, length=length):
                return r_top + (r_bot - r_top) * (ze - z) / length

            if external:                           # 下刀点离最粗处（螺纹底）大径 + 刀半径 1 mm
                e = max(0.5 * ((d_major + taper * length) / 2 + tool_d / 2 + 1.0 - min(r_top, r_bot)), 0.5)
            mv.append({"t": "comment", "text": f"锥螺纹刀心半径从顶 {r_top:.4f} 到底 {r_bot:.4f}（随 Z 线性变）；刀齿要按 {ANGLE[form]:g}° 牙型磨"})
        elif form != "iso":
            mv.append({"t": "comment", "text": f"刀齿要按 {ANGLE[form]:g}° 牙型磨"})
        turns = 1 if multi else math.ceil((length + lead / 2) / lead - 1e-9)
        passes = 1 if multi else starts           # 多齿：齿距 = 螺距，一圈升 L 切完所有头（ADR-0310 第 3 条）
        if multi and starts > 1:
            mv.append({"t": "comment", "text": f"多齿刀一圈升一个导程 {lead:g}，切完 {starts} 头；底部约 {1.25 * lead:.2f} mm 牙不完整"})
        span = lead / 2 + turns * lead             # 切入 L/4 + 螺旋 + 切出 L/4
        z_a = zb if up else zb + span              # 起点高度

        def zz(s, z_a=z_a):                        # s：从起点量起已经升（降）了多少
            return z_a + s if up else z_a - s

        for k in range(passes):
            phi = 2 * math.pi * k / passes         # 第 k 头：整遍绕螺纹轴转 φ（ADR-0310 第 2 条）
            cph, sph = math.cos(phi), math.sin(phi)

            def R(px, py, cph=cph, sph=sph, x=x, y=y, k=k):
                if k == 0:                         # 第一头不转（单头刀路逐点不变）
                    return (px, py)
                dx, dy = px - x, py - y
                return (x + dx * cph - dy * sph, y + dx * sph + dy * cph)

            if passes > 1:
                mv.append({"t": "comment", "text": f"第 {k + 1} / {passes} 头（绕轴转 {math.degrees(phi):g}°）"})
            # 半圆切入：圆心 (x + c, y)，半径 e，转到 (x + rc, y)，与螺旋相切；同时走 1/4 导程
            if rcz is not None:                    # 锥螺纹：切入半圆按切入终点处的刀心半径，切出按切出起点处
                rc = rcz(zz(lead / 4))
                if not external:
                    e = rc / 2
            c = rc + e if external else rc / 2
            # 内螺纹圆心角 −π → 0（从孔中心出发，到刀心圆时朝 +y、接逆时针）；外螺纹 0 → π（从外面进来，到刀心圆时朝 −y、接顺时针）
            a_in = [(math.pi * q / h) if external else (-math.pi + math.pi * q / h) for q in range(h + 1)]
            pts = [R(x + c + e * math.cos(a), y + e * math.sin(a)) for a in a_in]
            if external:
                mv += [{"t": "rapid", "x": pts[0][0], "y": pts[0][1], "z": safe}, {"t": "rapid", "x": pts[0][0], "y": pts[0][1], "z": ze + 1.0},
                       {"t": "feed", "x": pts[0][0], "y": pts[0][1], "z": zz(0.0), "f": f}]
            else:
                mv += [{"t": "rapid", "x": x, "y": y, "z": safe}, {"t": "rapid", "x": x, "y": y, "z": ze + 1.0},
                       {"t": "feed", "x": x, "y": y, "z": zz(0.0), "f": f}]
            # 真螺旋标注（ADR-0307）：切入 / 切出半圆（逆时针，圆心 (x + c, y) 转 φ）、主螺旋（圆心孔中心，外螺纹顺时针），后处理可写 G02 / G03 带 Z
            ccx, ccy = R(x + c, y)
            hin = {"arc": {"cx": ccx, "cy": ccy, "cw": False, "helix": 1}}
            hmain = {"arc": {"cx": x, "cy": y, "cw": external, "helix": 1}} if rcz is None else {}     # 锥面螺旋不是圆弧：直线
            for q in range(1, h + 1):
                mv.append({"t": "feed", "x": pts[q][0], "y": pts[q][1], "z": zz(lead / 4 * q / h), "f": f, **hin})
            for q in range(1, turns * n_seg + 1):
                a = rot * 2 * math.pi * q / n_seg + phi
                zq = zz(lead / 4 + lead * q / n_seg)
                rq = rc if rcz is None else rcz(zq)
                mv.append({"t": "feed", "x": x + rq * math.cos(a), "y": y + rq * math.sin(a), "z": zq, "f": f, **hmain})
            s1 = lead / 4 + turns * lead
            if rcz is not None:
                rc = rcz(zz(s1))
                c = rc + e if external else rc / 2
                if not external:
                    e = rc / 2
                ccx, ccy = R(x + c, y)
            hout = {"arc": {"cx": ccx, "cy": ccy, "cw": False, "helix": 1, "out": 1}}     # 与切入同圆心：另标，不并成一串
            for q in range(1, h + 1):              # 半圆切出：内螺纹回中心，外螺纹退到螺柱外面
                b = math.pi + math.pi * q / h if external else math.pi * q / h
                px, py = R(x + c + e * math.cos(b), y + e * math.sin(b))
                mv.append({"t": "feed", "x": px, "y": py, "z": zz(s1 + lead / 4 * q / h), "f": f, **hout})
            mv.append({"t": "rapid", "x": mv[-1]["x"], "y": mv[-1]["y"], "z": max(safe, ze + 1.0)})
    return mv


def _vlead_in(E0, d0, z, rv, z_up, safe, f_plunge, f, k):
    """竖直切入圆弧（ADR-0391）：在竖直面里、圆心 E0 上方 rv，从 E0 后方 rv、高 z + rv 处转四分之一圆落到 E0（到 E0 时水平、朝 d0）。
    前面：快速到圆弧起点上方的安全高度、快速下到 min(z_up, z + rv)，不够低再进给下到 z + rv"""
    S = (E0[0] - rv * d0[0], E0[1] - rv * d0[1])
    top = z + rv
    out = [{"t": "rapid", "x": S[0], "y": S[1], "z": safe}, {"t": "rapid", "x": S[0], "y": S[1], "z": max(min(z_up, safe), top)}]
    if top < out[-1]["z"] - 1e-9:
        out.append({"t": "feed", "x": S[0], "y": S[1], "z": top, "f": f_plunge})
    for q in range(1, k + 1):
        a = (math.pi / 2) * q / k                       # 圆心 (E0, z + rv)：从正后方（−d0）转到正下方
        out.append({"t": "feed", "x": E0[0] - rv * d0[0] * math.cos(a), "y": E0[1] - rv * d0[1] * math.cos(a),
                    "z": top - rv * math.sin(a), "f": f, "lead": True})
    out[-1].update(x=E0[0], y=E0[1], z=z)
    return out


def _vlead_out(X, dx, z, rv, f, k):
    """竖直切出圆弧（ADR-0391）：从 X（水平、朝 dx）在竖直面里转四分之一圆抬到 X 前方 rv、高 z + rv"""
    out = []
    for q in range(1, k + 1):
        a = (math.pi / 2) * q / k
        out.append({"t": "feed", "x": X[0] + rv * dx[0] * math.sin(a), "y": X[1] + rv * dx[1] * math.sin(a),
                    "z": z + rv * (1 - math.cos(a)), "f": f, "lead": True})
    return out


def lead_arcs(moves, r, safe=5.0, seg_deg=5.0, comp=None, vr=0.0):
    """外轮廓加圆弧切入、切出（ADR-0106 Q3b）：每一层“在 P 直下刀 → 沿封闭轮廓走一圈回到 P”改成
    安全高度移到 S → 下到上一层深度上方 0.5 → 进给下刀到本层 → 四分之一圆弧（半径 r、与轮廓相切）切到 P → 走一圈 →
    四分之一圆弧切出到 Q → 抬到安全高度。圆弧在轮廓外侧（外轮廓：轮廓走向的另一侧是零件）。不是“下刀 + 封闭一圈”的段原样保留。
    comp="wear"（磨损模式，ADR-0225）：圆弧前后各加一段长 r 的直线（顺着圆弧端点的切线、往外），刀补在进来的直线上开
    （刀在走向哪一侧按轮廓转向定：顺时针绕 → 左 G41，逆时针 → 右 G42），在出去的直线上关；圆弧上不开关补偿。
    圆弧和磨损模式进出的直线带 "lead": True（只给刀路显示用，ADR-0343）。
    vr > 0（竖直切入圆弧，ADR-0391，同 Fusion 的 Vertical lead-in radius）：进给下刀换成竖直面里半径 vr 的四分之一圆弧，
    落到水平切入的起点时正好水平、与水平切入同向；切出后同样沿切出方向竖直圆弧抬起 vr，再快速抬到安全高度"""
    def xy(m):
        return (m["x"], m["y"])

    def unit(a, b):
        d = math.dist(a, b)
        return ((b[0] - a[0]) / d, (b[1] - a[1]) / d)

    k = max(2, math.ceil(90 / seg_deg))
    out, i, n = [], 0, len(moves)
    while i < n:
        m, pv = moves[i], (moves[i - 1] if i > 0 else None)
        plunge = (m["t"] == "feed" and pv is not None and "x" in pv and math.dist(xy(pv), xy(m)) < 1e-6 and m["z"] < pv["z"] - 1e-6)
        j = i + 1
        while plunge and j < n and moves[j]["t"] == "feed" and abs(moves[j]["z"] - m["z"]) < 1e-6:
            j += 1
        loop = [xy(m)] + [xy(x) for x in moves[i + 1:j]] if plunge else []
        if len(loop) < 4 or math.dist(loop[0], loop[-1]) > 1e-3:
            out.append(m)
            i += 1
            continue
        area = sum(a[0] * b[1] - b[0] * a[1] for a, b in itertools.pairwise(loop)) / 2
        P, z, f = loop[0], m["z"], moves[i + 1]["f"]
        t0 = unit(P, next(q for q in loop[1:] if math.dist(q, P) > 1e-6))
        t1 = unit(next(q for q in reversed(loop[:-1]) if math.dist(q, loop[-1]) > 1e-6), loop[-1])
        side = 1.0 if area > 0 else -1.0                # 逆时针走（面积为正）：零件在左，外侧在右
        u0, u1 = (side * t0[1], -side * t0[0]), (side * t1[1], -side * t1[0])
        c0 = (P[0] + r * u0[0], P[1] + r * u0[1])
        S = (c0[0] - r * t0[0], c0[1] - r * t0[1])
        z_up = min(pv["z"] + 0.5, safe)
        if out and "x" in out[-1] and out[-1]["z"] < safe - 1e-9:
            out.append({"t": "rapid", "x": out[-1]["x"], "y": out[-1]["y"], "z": safe})
        if comp == "wear":                              # 直线 S'→S：切线方向（−u0）进来，长 r
            S2 = (S[0] + r * u0[0], S[1] + r * u0[1])
            if vr > 0:
                out += _vlead_in(S2, (-u0[0], -u0[1]), z, vr, z_up, safe, m["f"], f, k)
            else:
                out += [{"t": "rapid", "x": S2[0], "y": S2[1], "z": safe}, {"t": "rapid", "x": S2[0], "y": S2[1], "z": z_up},
                        {"t": "feed", "x": S2[0], "y": S2[1], "z": z, "f": m["f"]}]
            out.append({"t": "feed", "x": S[0], "y": S[1], "z": z, "f": f, "comp": "right" if area > 0 else "left", "lead": True})
        elif vr > 0:
            out += _vlead_in(S, (-u0[0], -u0[1]), z, vr, z_up, safe, m["f"], f, k)
        else:
            out += [{"t": "rapid", "x": S[0], "y": S[1], "z": safe}, {"t": "rapid", "x": S[0], "y": S[1], "z": z_up},
                    {"t": "feed", "x": S[0], "y": S[1], "z": z, "f": m["f"]}]
        for q in range(1, k + 1):                       # 切入：圆心 c0，从 −t0 方向（S）转到 −u0 方向（P）
            a = (math.pi / 2) * q / k
            out.append({"t": "feed", "x": c0[0] - r * (t0[0] * math.cos(a) + u0[0] * math.sin(a)),
                        "y": c0[1] - r * (t0[1] * math.cos(a) + u0[1] * math.sin(a)), "z": z, "f": f, "lead": True})
        out += [dict(x) for x in moves[i + 1:j]]
        E = loop[-1]
        c1 = (E[0] + r * u1[0], E[1] + r * u1[1])
        for q in range(1, k + 1):                       # 切出：圆心 c1，从 −u1 方向（E）转到 +t1 方向（Q）
            a = (math.pi / 2) * q / k
            out.append({"t": "feed", "x": c1[0] + r * (-u1[0] * math.cos(a) + t1[0] * math.sin(a)),
                        "y": c1[1] + r * (-u1[1] * math.cos(a) + t1[1] * math.sin(a)), "z": z, "f": f, "lead": True})
        if comp == "wear":                              # 直线 Q→Q'：切线方向（+u1）出去，长 r，关补偿
            Q = (out[-1]["x"], out[-1]["y"])
            out.append({"t": "feed", "x": Q[0] + r * u1[0], "y": Q[1] + r * u1[1], "z": z, "f": f, "comp": "off", "lead": True})
        if vr > 0:                                      # 竖直切出圆弧（ADR-0391）
            out += _vlead_out((out[-1]["x"], out[-1]["y"]), u1, z, vr, f, k)
        out.append({"t": "rapid", "x": out[-1]["x"], "y": out[-1]["y"], "z": safe})
        i = j
    return out


def mill_feed(fz, z_teeth, rpm):
    """铣削进给速度 F = f_z·z·n（mm/min）。"""
    return fz * z_teeth * rpm


def basic_time_min(length, passes, vc, d, f):
    """车削基本时间 t_b = L·i / (n·f)，n = 1000·v_c / (π·d)（分钟）。"""
    return length * passes / (1000.0 * vc / (math.pi * d) * f)


# ---------------------------------------------------------------- 刻线、刻字、V 刻（ADR-0241，对标清单 A11）
def _closed(poly, tol=1e-6) -> bool:
    return len(poly) > 2 and math.dist(poly[0][:2], poly[-1][:2]) < tol and abs(poly[0][2] - poly[-1][2]) < tol


def order_curves(polys, start=(0.0, 0.0)):
    """曲线按最近端点排顺序：开口曲线可以倒着走，封闭曲线从离上一条终点最近的点开始（起点挪过去）。返回新的曲线表"""
    left = [list(p) for p in polys if len(p) >= 2]
    out, cur = [], tuple(start[:2])
    while left:
        best = None
        for i, p in enumerate(left):
            if _closed(p):
                j = min(range(len(p) - 1), key=lambda k: math.dist(cur, p[k][:2]))
                d, cand = math.dist(cur, p[j][:2]), p[j:-1] + p[:j] + [p[j]]
            else:
                d0, d1 = math.dist(cur, p[0][:2]), math.dist(cur, p[-1][:2])
                d, cand = (d0, p) if d0 <= d1 else (d1, p[::-1])
            if best is None or d < best[0] - 1e-12:
                best = (d, i, cand)
        _d, i, cand = best
        left.pop(i)
        out.append(cand)
        cur = tuple(cand[-1][:2])
    return out


def engrave(polys, step_down, f, f_plunge, clear=5.0, retract=2.0, note=""):
    """刻线 / V 刻的刀路：polys 每条是 [(x, y, 表面 z, 刻到 z), …]（程序坐标）。
    每条按最深处分 n = ⌈最深 / step_down⌉ 层，层距 = 最深 / n，第 k 层刀尖 z = max(刻到 z, 表面 z − 层距·k)；
    封闭曲线每层整圈走、在起点直接下到下一层；开口曲线来回走（下一层反向）；层间不抬刀，曲线之间抬到 clear。
    曲线按最近端点排顺序（order_curves）。"""
    if step_down <= 0:
        raise CamError("刻线：每层切深要大于 0")
    mv = [{"t": "comment", "text": note or "刻线"}]
    for p in order_curves(polys):
        deep = max(zs - zf for _x, _y, zs, zf in p)
        if deep <= 1e-9:
            continue
        n = _layers(deep, step_down)
        h = deep / n
        x0, y0, zs0, _ = p[0]
        mv += [{"t": "rapid", "x": x0, "y": y0, "z": clear}, {"t": "rapid", "x": x0, "y": y0, "z": zs0 + retract}]
        closed = _closed(p)
        seq = p
        for k in range(1, n + 1):
            if k > 1 and not closed:
                seq = seq[::-1]
            first = True
            for x, y, zs, zf in seq:
                z = max(zf, zs - h * k)
                mv.append({"t": "feed", "x": x, "y": y, "z": z, "f": f_plunge if first else f})
                first = False
        mv.append({"t": "rapid", "x": seq[-1][0], "y": seq[-1][1], "z": clear})
    return mv


def _unit2(a, b):
    d = math.dist(a, b)
    return ((b[0] - a[0]) / d, (b[1] - a[1]) / d)


def chain_leads(pts, r, seg_deg=5.0, side=1):
    """按链铣轮廓的切入、切出圆弧（ADR-0301）：pts 是刀心路径（顺铣，空的一边在走刀方向左边）。
    → (切入点表：从 S 到 P 前一点（不含 P）, 切出点表：E 之后到 Q（不含 E）)；四分之一圆弧、半径 r、在左边与路径相切，
    按 seg_deg 一段离散。r ≤ 0 或路径退化 → ([], [])。
    side = −1：空的一边在走刀方向右边（逆铣，ADR-0339），圆弧放右边"""
    pts = [tuple(p[:2]) for p in pts]
    if r <= 0 or len(pts) < 2:
        return [], []
    P = pts[0]
    q0 = next((q for q in pts[1:] if math.dist(q, P) > 1e-9), None)
    E = pts[-1]
    q1 = next((q for q in reversed(pts[:-1]) if math.dist(q, E) > 1e-9), None)
    if q0 is None or q1 is None:
        return [], []
    t0, t1 = _unit2(P, q0), _unit2(q1, E)
    sg = -1.0 if side < 0 else 1.0
    n0, n1 = (-sg * t0[1], sg * t0[0]), (-sg * t1[1], sg * t1[0])
    k = max(2, math.ceil(90 / seg_deg))
    c0 = (P[0] + r * n0[0], P[1] + r * n0[1])
    c1 = (E[0] + r * n1[0], E[1] + r * n1[1])
    lin, lout = [], []
    for q in range(k):                              # 切入：圆心 c0，从 −t0 方向（S）转到 −n0 方向（P）
        a = (math.pi / 2) * q / k
        lin.append((c0[0] - r * (t0[0] * math.cos(a) + n0[0] * math.sin(a)), c0[1] - r * (t0[1] * math.cos(a) + n0[1] * math.sin(a))))
    for q in range(1, k + 1):                       # 切出：圆心 c1，从 −n1 方向（E）转到 +t1 方向（Q）
        a = (math.pi / 2) * q / k
        lout.append((c1[0] + r * (-n1[0] * math.cos(a) + t1[0] * math.sin(a)), c1[1] + r * (-n1[1] * math.cos(a) + t1[1] * math.sin(a))))
    return lin, lout


def _ramp_spiral(pts, z_from, z_to, tan_a, f):
    """封闭链沿轮廓螺旋斜下（ADR-0302）：pts 首尾相同；从 pts[0]、z_from 起，整圈数 m = ⌈Δz /(周长·tan)⌉，z 随长度线性降到 z_to，回到 pts[0]"""
    seg = [math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    per = sum(seg)
    dz = z_from - z_to
    if per <= 1e-9 or dz <= 1e-9:
        return []
    m = max(1, math.ceil(dz / (per * tan_a) - 1e-9))
    tot, s, mv = m * per, 0.0, []
    for _ in range(m):
        for i in range(len(seg)):
            s += seg[i]
            mv.append({"t": "feed", "x": pts[i + 1][0], "y": pts[i + 1][1], "z": z_from - dz * s / tot, "f": f, "entry": True})
    mv[-1]["z"] = z_to
    return mv


def _ramp_zigzag(pts, z_from, z_to, tan_a, f):
    """开放链来回之字斜下（ADR-0302）：在链开头长 s 的一段来回 m 次，从 pts[0]、z_from 起，回到 pts[0] 正好到 z_to"""
    dz = z_from - z_to
    L = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
    if L <= 1e-9 or dz <= 1e-9:
        return []
    s = min(L, dz / (2 * tan_a))
    m = max(1, math.ceil(dz / (2 * s * tan_a) - 1e-9))
    fwd, acc = [(0.0, pts[0])], 0.0                 # 开头长 s 的一段（末点插值）
    for i in range(len(pts) - 1):
        d = math.dist(pts[i], pts[i + 1])
        if d <= 1e-12:
            continue
        if acc + d >= s - 1e-12:
            u = (s - acc) / d
            fwd.append((s, (pts[i][0] + u * (pts[i + 1][0] - pts[i][0]), pts[i][1] + u * (pts[i + 1][1] - pts[i][1]))))
            break
        acc += d
        fwd.append((acc, pts[i + 1]))
    back = [(s - a, q) for a, q in reversed(fwd[:-1])]
    step, mv = dz / (2 * m), []
    for j in range(m):
        z0 = z_from - 2 * j * step
        mv += [{"t": "feed", "x": q[0], "y": q[1], "z": z0 - step * a / s, "f": f, "entry": True} for a, q in fwd[1:]]
        mv += [{"t": "feed", "x": q[0], "y": q[1], "z": z0 - step - step * a / s, "f": f, "entry": True} for a, q in back]
    mv[-1]["z"] = z_to
    return mv


def chain_trace3d(curves, z_top, f, f_plunge, clear=5.0, retract=2.0, note=""):
    """三维链（ADR-0347）：curves 每条 {"pts": [(x, y, z), …] 刀尖路径（程序坐标）, "closed": bool}，可带 "layers"（各层点列，ADR-0352）。
    起点上方快移到 z_top + clear → 快移到 max(z_top, 起点 z) + retract → 下刀速度切到起点 → 沿链切削 → 抬到 z_top + clear。
    分层：封闭链在起点直接下到下一层；开放链层间抬到 max(z_top, 上一层与这一层最高处) + retract、快移回起点再下刀"""
    mv = [{"t": "comment", "text": note or "按链铣轮廓（三维链）"}]
    for c in curves:
        layers = c.get("layers") or [c["pts"]]
        prev, prev_hi = None, z_top
        for lp in layers:
            pts = [tuple(float(v) for v in p[:3]) for p in lp]
            if len(pts) < 2:
                continue
            if c.get("closed") and math.dist(pts[0], pts[-1]) > 1e-6:
                pts.append(pts[0])
            x0, y0, z0 = pts[0]
            if prev is not None and c.get("closed") and math.dist(prev[:2], (x0, y0)) < 1e-6:
                mv.append({"t": "feed", "x": x0, "y": y0, "z": z0, "f": f_plunge})    # 封闭链：在起点直接下到下一层（ADR-0352）
            else:
                hi = max(z_top, prev_hi, *(p[2] for p in pts)) + retract if prev is not None else None
                if prev is not None:                                                   # 开放链：层间抬到链最高处以上 retract、回起点
                    mv += [{"t": "rapid", "x": prev[0], "y": prev[1], "z": hi}, {"t": "rapid", "x": x0, "y": y0, "z": hi}]
                else:
                    mv += [{"t": "rapid", "x": x0, "y": y0, "z": z_top + clear}]
                mv += [{"t": "rapid", "x": x0, "y": y0, "z": max(z_top, z0) + retract},
                       {"t": "feed", "x": x0, "y": y0, "z": z0, "f": f_plunge}]
            mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": f} for x, y, z in pts[1:]]
            prev, prev_hi = pts[-1], max(p[2] for p in pts)
        if prev is not None:
            mv.append({"t": "rapid", "x": prev[0], "y": prev[1], "z": z_top + clear})
    return mv


def chain_contour(curves, z_top, step_down, f, f_plunge, clear=5.0, retract=2.0, note=""):
    """按链铣轮廓（ADR-0300）：curves 每条 {"pts": [(x, y), …] 刀心路径（已是顺铣方向）, "closed": bool, "z": 切到 z}（程序坐标）。
    从 z_top（毛坯顶面）到 z 分 n = ⌈总深 / step_down⌉ 层等分（总深为 0 只走一层）；封闭链每层整圈、在起点直接下到下一层；
    开放链每层从同一端起走，层间抬到 z_top + retract、快移回起点。链之间抬到 z_top + clear。
    链带 "lead_r" > 0（ADR-0301）：每层在切入圆弧起点 S 下刀 → 圆弧切到起点 → 走链 → 圆弧切出 → 抬到 z_top + retract。
    链带 "ramp_deg" > 0（ADR-0302）：封闭链从顶面沿轮廓螺旋一路斜下、最深处再平走一整圈；开放链每层在开头来回之字斜下。"""
    if step_down <= 0:
        raise CamError("按链铣轮廓：每层切深要大于 0")
    mv = [{"t": "comment", "text": note or "按链铣轮廓"}]
    hi = z_top + retract
    for c in curves:
        pts = [tuple(p[:2]) for p in c["pts"]]
        if len(pts) < 2:
            continue
        closed = bool(c["closed"])
        if closed and math.dist(pts[0], pts[-1]) > 1e-6:
            pts.append(pts[0])
        deep = z_top - float(c["z"])
        n = _layers(deep, step_down) if deep > 1e-9 else 1
        zs = [z_top - deep * k / n for k in range(1, n + 1)] if deep > 1e-9 else [float(c["z"])]
        lin, lout = chain_leads(pts, float(c.get("lead_r") or 0.0), side=c.get("lead_side", 1))
        rd = float(c.get("ramp_deg") or 0.0)
        if rd and not 0 < rd <= 30:
            raise CamError("按链铣轮廓：斜线下刀角要在 0–30° 之间")
        if rd and deep > 1e-9:                      # 斜线下刀（ADR-0302）
            ta = math.tan(math.radians(rd))
            S = lin[0] if lin else pts[0]
            mv += [{"t": "rapid", "x": S[0], "y": S[1], "z": z_top + clear}, {"t": "rapid", "x": S[0], "y": S[1], "z": hi}]
            if closed:
                mv.append({"t": "feed", "x": S[0], "y": S[1], "z": z_top, "f": f_plunge})
                mv += [{"t": "feed", "x": x, "y": y, "z": z_top, "f": f, "lead": True} for x, y in (lin[1:] + [pts[0]] if lin else [])]
                zp = z_top
                for z in zs:
                    mv += _ramp_spiral(pts, zp, z, ta, f)
                    zp = z
                mv += [{"t": "feed", "x": x, "y": y, "z": zs[-1], "f": f} for x, y in pts[1:]]
                mv += [{"t": "feed", "x": x, "y": y, "z": zs[-1], "f": f, "lead": True} for x, y in lout]
                E = lout[-1] if lout else pts[-1]
            else:
                zp = z_top
                for k, z in enumerate(zs):
                    if k:
                        mv.append({"t": "rapid", "x": S[0], "y": S[1], "z": hi})
                    mv.append({"t": "feed", "x": S[0], "y": S[1], "z": zp, "f": f_plunge})
                    mv += [{"t": "feed", "x": x, "y": y, "z": zp, "f": f, "lead": True} for x, y in (lin[1:] + [pts[0]] if lin else [])]
                    mv += _ramp_zigzag(pts, zp, z, ta, f)
                    mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": f} for x, y in pts[1:]]
                    mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": f, "lead": True} for x, y in lout]
                    E = lout[-1] if lout else pts[-1]
                    mv.append({"t": "rapid", "x": E[0], "y": E[1], "z": hi})
                    zp = z
            mv.append({"t": "rapid", "x": E[0], "y": E[1], "z": z_top + clear})
            continue
        if lin:                                     # 切入切出圆弧（ADR-0301）：每层在 S 下刀、切出到 Q 抬刀
            S, Q = lin[0], lout[-1]
            mv += [{"t": "rapid", "x": S[0], "y": S[1], "z": z_top + clear}, {"t": "rapid", "x": S[0], "y": S[1], "z": hi}]
            for k, z in enumerate(zs):
                if k:
                    mv.append({"t": "rapid", "x": S[0], "y": S[1], "z": hi})
                mv.append({"t": "feed", "x": S[0], "y": S[1], "z": z, "f": f_plunge})
                mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": f, "lead": True} for x, y in lin[1:] + [pts[0]]]
                mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": f} for x, y in pts[1:]]
                mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": f, "lead": True} for x, y in lout]
                mv.append({"t": "rapid", "x": Q[0], "y": Q[1], "z": hi})
            mv.append({"t": "rapid", "x": Q[0], "y": Q[1], "z": z_top + clear})
            continue
        x0, y0 = pts[0]
        mv += [{"t": "rapid", "x": x0, "y": y0, "z": z_top + clear}, {"t": "rapid", "x": x0, "y": y0, "z": hi}]
        for k, z in enumerate(zs):
            if k and not closed:
                mv += [{"t": "rapid", "x": pts[-1][0], "y": pts[-1][1], "z": hi}, {"t": "rapid", "x": x0, "y": y0, "z": hi}]
            mv.append({"t": "feed", "x": x0, "y": y0, "z": z, "f": f_plunge})
            mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": f} for x, y in pts[1:]]
        mv.append({"t": "rapid", "x": pts[-1][0], "y": pts[-1][1], "z": z_top + clear})
    return mv


def vbit_width(depth, half_angle_deg, tip_d=0.0):
    """V 形刀刻深 depth 时的线宽：刀尖直径 + 2·刻深·tan(半锥角)"""
    return tip_d + 2 * depth * math.tan(math.radians(half_angle_deg))

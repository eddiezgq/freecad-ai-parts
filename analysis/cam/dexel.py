"""三向 dexel 材料去除（ADR-0106 Q2 第 1 步）。

毛坯用三组平行射线表示：沿 X、沿 Y、沿 Z 各一组，射线穿过网格中心（间距 h），每根射线存它在材料里的区间。
刀具扫过时，从每根射线上减去刀具扫过的区间。三组射线一起用：
- 体积：三组各自算（区间长度 × 格面积），取平均；三轴竖直刀具（vol_k = 2）只用 Z 组（X、Y 组在水平面上有一阶误差，书 25 章⑤）；
- 表面：每个区间端点就是材料表面上的一点（带法向所在的轴），画在制毛坯、比色差都用它。

刀具是回转体：从刀尖沿刀轴往上，一串截圆锥（平底、钻头）加可选的一个球（球头）；牛鼻刀的圆角用 8 段截圆锥内接逼近，
少切不超过圆角半径的 0.5%（1 − cos(π/32)）。刀轴方向任意（3+2、五轴）。
刀具是凸的、一段走刀里刀轴不变时扫过的体积也是凸的，一根射线和它的交是一段区间 [min_s t_in(s), max_s t_out(s)]，
且 t_in(s) 是走刀参数 s 的凸函数、t_out(s) 是凹函数（只在射线碰到刀具的那段 s 上，这段 s 连成一片）。做法：
1. 按走刀方向取若干刀位（垂直于射线的间距不超过 h），再给每根射线加一个“离刀轴最近”的刀位（与刀轴平行的射线靠它，
   平底刀槽边那条宽约 h²/(8R) 的缝里的射线才不会整根漏掉）；
2. 每根射线在取到的刀位里找最小进入、最大离开，再在这个刀位两边各一个间距里按黄金分割求一维极值
   （没碰到刀具的 s 记成随离开距离增大的罚值，函数仍是单峰），括号缩到 1e-4 mm；取样点已能证明差不到 1e-5 mm、
   或搜出来也碰不到材料的射线不搜。
这样“几乎沿射线方向”的走刀不会在射线上多留料（以前只按刀位取，与 X 差 1° 时 X 组多留 7.5 mm）。
刀轴在一段走刀里变（五轴联动）时，把这段按刀轴转角不超过 2° 拆开；小段里刀轴在变、不保证凸，不做第 2 步，
刀位间距按整段位移不超过 h 取，沿射线方向的误差不超过 h（书第 25 章 F.25.3 第 1 条建议 (a)）。
平底、球头刀（竖直圆柱 + 球）刀轴竖直走刀时不用上面的取样与搜索：扫过的体积与坐标轴射线的交有解析解
（球扫过是胶囊体，圆柱对 Z 向射线是线性平移、对水平射线是圆盘扫过一段再限高度窗口），直接算（ADR-0174）。
回放时同一把刀、刀轴不变的相邻走刀成批算（cut_many），减料仍逐段按先后减。

纯 numpy，不调用 FreeCAD；长度 mm。
"""

from __future__ import annotations

import itertools
import math

import numpy as np

from analysis.common import progress as _PG

AIR = np.nan
_EPS = 1e-9
PLAN_PAIRS = 4_000_000   # 一批走刀“刀位 × 射线”对的上限（ADR-0258：倾斜刀轴的大工序一次铺开要几 GB 内存）


# ---------------------------------------------------------------- 刀具
class Tool:
    """回转体刀具：frusta = [(z0, z1, r0, r1), …]（离刀尖的距离 z，半径 r），sphere = (球心离刀尖的距离, 半径) 或 None。
    所有部分合起来是凸的（平底、球头、牛鼻、钻头都是）。"""

    def __init__(self, frusta, sphere=None):
        self.frusta = [tuple(float(v) for v in f) for f in frusta]
        self.sphere = None if sphere is None else (float(sphere[0]), float(sphere[1]))
        self.length = max([f[1] for f in self.frusta] + ([sum(self.sphere)] if self.sphere else []))
        self.radius = max([max(f[2], f[3]) for f in self.frusta] + ([self.sphere[1]] if self.sphere else []))

    @classmethod
    def from_spec(cls, spec: dict) -> Tool:
        """spec：{"kind": endmill | ballend | bullnose | drill | chamfer | tap, "d": 直径, "L": 刃长或伸出长（缺省 3d）,
        "corner_r": 牛鼻圆角, "tip_angle": 钻头顶角（缺省 118°）, "tip_d"、"angle": 倒角刀刀尖直径与锥角, "pitch": 丝锥螺距}"""
        d = float(spec["d"])
        R = d / 2
        L = float(spec.get("L") or 3 * d)
        kind = spec.get("kind", "endmill")
        if kind == "ballend":
            return cls([(R, max(L, R + _EPS), R, R)], sphere=(R, R))
        if kind == "bullnose":
            rc = float(spec["corner_r"])
            if not 0 < rc <= R:
                raise ValueError(f"牛鼻刀圆角 {rc} 要在 0 和半径 {R} 之间")
            fr = []
            for i in range(8):                   # 圆角：圆心在 (R − rc, rc)，从刀底 (R − rc, 0) 转到侧面 (R, rc)
                a0, a1 = -math.pi / 2 + i * math.pi / 16, -math.pi / 2 + (i + 1) * math.pi / 16
                z0, z1 = rc + rc * math.sin(a0), rc + rc * math.sin(a1)
                r0, r1 = R - rc + rc * math.cos(a0), R - rc + rc * math.cos(a1)
                fr.append((z0, z1, r0, r1))
            # 刀底平面不单列：第一段圆角截圆锥在 z = 0 处就是半径 R − rc 的实心圆盘。以前另加一段高 1e-9 的截圆锥，
            # 斜率 3e9，刀轴倾斜时离刀轴很远的射线也“交”到它（前倾 5° 多切 0.22 mm）
            fr.append((rc, max(L, rc + _EPS), R, R))
            return cls(fr)
        if kind == "taper":                      # 锥度立铣刀（ADR-0188）：刀尖平面上锥面半径 r0 = d/2，往上按半锥角张开；可选刀尖圆角
            ha = math.radians(float(spec["half_angle"]))
            r0 = R
            rc = float(spec.get("corner_r") or 0.0)
            if not 0.0 <= ha < math.radians(45.0) or rc < 0:
                raise ValueError(f"锥度刀半锥角 {math.degrees(ha):g}° 要在 0 ~ 45° 之间")
            ta = math.tan(ha)
            if rc <= 0:
                return cls([(0.0, L, r0, r0 + L * ta)])
            cx = r0 + rc * ta - rc / math.cos(ha)            # 圆角圆心离刀轴的距离（圆角与刀底、锥面都相切）
            if cx < 0:
                raise ValueError(f"锥度刀圆角 {rc} 太大")
            fr, n = [], 8
            for i in range(n):                   # 圆角从刀底（−90°）转到与锥面相切（−α）
                a0 = -math.pi / 2 + i * (math.pi / 2 - ha) / n
                a1 = -math.pi / 2 + (i + 1) * (math.pi / 2 - ha) / n
                fr.append((rc + rc * math.sin(a0), rc + rc * math.sin(a1), cx + rc * math.cos(a0), cx + rc * math.cos(a1)))
            z1, r1 = fr[-1][1], fr[-1][3]
            fr.append((z1, max(L, z1 + _EPS), r1, r1 + (max(L, z1 + _EPS) - z1) * ta))
            return cls(fr)
        if kind == "barrel":                     # 圆弧段刀具（ADR-0259）：刀尖精确球 + 圆弧按弦高 0.001 分成截圆锥
            from analysis.cam import barrel as BR

            fr, sph = BR.from_spec(spec).frusta()
            return cls(fr, sphere=sph)
        if kind == "chamfer":                    # 倒角刀：刀尖小端直径 tip_d、锥角 angle，锥面到刀径 d 为止，再往上是圆柱
            r0 = float(spec.get("tip_d") or 0.0) / 2
            hc = (R - r0) / math.tan(math.radians(float(spec.get("angle") or 90.0)) / 2)
            return cls([(0.0, hc, r0, R), (hc, max(L, hc + _EPS), R, R)])
        if kind == "thread_mill":                # 螺纹铣刀：牙不画，按齿根圆柱算
            rc = float(spec.get("core_d") or d) / 2
            return cls([(0.0, L, rc, rc)])
        if kind == "tap":                        # 丝锥：螺纹不画，按小径的圆柱算（不切掉攻丝底孔以外的料）
            rm = (d - 1.0825 * float(spec.get("pitch") or 0.0)) / 2
            return cls([(0.0, L, rm, rm)])
        if kind == "drill":
            ang = math.radians(float(spec.get("tip_angle") or 118.0))
            hc = R / math.tan(ang / 2)
            return cls([(0.0, hc, 0.0, R), (hc, max(L, hc + _EPS), R, R)])
        return cls([(0.0, L, R, R)])

    def bbox(self, tip, w):
        """刀尖在 tip、刀轴 w（单位向量，刀尖指向主轴）时的包围盒"""
        tip = np.asarray(tip, float)
        w = np.asarray(w, float)
        ext = np.sqrt(np.clip(1.0 - w * w, 0.0, None))
        lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
        rings = [(f[0], f[2]) for f in self.frusta] + [(f[1], f[3]) for f in self.frusta]
        if self.sphere:
            c, r = self.sphere
            lo = np.minimum(lo, tip + c * w - r)
            hi = np.maximum(hi, tip + c * w + r)
        for z, r in rings:
            p = tip + z * w
            lo = np.minimum(lo, p - r * ext)
            hi = np.maximum(hi, p + r * ext)
        return lo, hi


def _ray_tool(o, d, tip, w, tool: Tool):
    """射线 o + t·d（d 是坐标轴方向）与刀具的交，逐对算。o、tip、w:(P,3) → t_in, t_out:(P,)，不相交为 nan。"""
    rel = o - tip
    wd = w @ d                                                   # 射线方向在刀轴上的分量 (P,)
    pz = np.einsum("pk,pk->p", rel, w)                           # 刀轴方向坐标
    perp0 = rel - pz[:, None] * w                                # 垂直刀轴的分量
    dperp = d[None, :] - wd[:, None] * w
    a = np.einsum("pk,pk->p", dperp, dperp)
    b = 2 * np.einsum("pk,pk->p", perp0, dperp)
    c = np.einsum("pk,pk->p", perp0, perp0)
    P = len(pz)
    t_in = np.full(P, np.inf)
    t_out = np.full(P, -np.inf)
    with np.errstate(divide="ignore", invalid="ignore"):
        for z0, z1, r0, r1 in tool.frusta:
            if z1 - z0 < 1e-6:                                   # 极薄的一段当圆盘（圆柱）：斜率不放大 z 方向的容差
                k, g0 = 0.0, max(r0, r1)
            else:
                k = (r1 - r0) / (z1 - z0)
                g0 = r0 - k * z0                                 # 半径 g(z) = g0 + k z
            # 条件：|perp(t)|² ≤ g(z(t))²，g ≥ 0，z0 ≤ z(t) ≤ z1；z(t) = pz + t·wd
            gp = g0 + k * pz
            A = a - (k * wd) ** 2
            B = b - 2 * k * wd * gp
            C = c - gp * gp
            disc = B * B - 4 * A * C
            sq = np.sqrt(np.where(disc >= 0, disc, np.nan))
            lin = np.abs(A) < 1e-12
            # 候选端点只取有限的根与平面交点：交区间的两端一定落在某个约束的边界上。以前还放 ±1e9 当哨兵，
            # 射线与侧面相切时判别式舍入成负、两个根变 nan，[−1e9, 1e9] 的中点又被 +1e-9 的容差放行，整根射线被删
            cand = [np.where(lin, -C / B, (-B - sq) / (2 * A)), np.where(lin, np.nan, (-B + sq) / (2 * A)),
                    (z0 - pz) / wd, (z1 - pz) / wd]
            if abs(k) > 1e-12:
                cand.append((-g0 / k - pz) / wd)
            T = np.stack(cand, -1)
            T = np.where(np.isfinite(T), T, np.nan)
            T = np.sort(T, -1)                                   # nan 排在最后
            mid = 0.5 * (T[:, :-1] + T[:, 1:])
            zm = pz[:, None] + mid * wd[:, None]
            rr = a[:, None] * mid * mid + b[:, None] * mid + c[:, None]
            gm = g0 + k * zm
            ok = (zm >= z0 - 1e-9) & (zm <= z1 + 1e-9) & (gm >= -1e-12) & (rr <= gm * gm + 1e-9) & np.isfinite(mid)
            t_in = np.minimum(t_in, np.where(ok, T[:, :-1], np.inf).min(-1))
            t_out = np.maximum(t_out, np.where(ok, T[:, 1:], -np.inf).max(-1))
    if tool.sphere:
        cz, R = tool.sphere
        q = rel - cz * w
        qb = q @ d
        qc = np.einsum("pk,pk->p", q, q) - R * R
        disc = qb * qb - qc
        sq = np.sqrt(np.where(disc >= 0, disc, np.nan))
        hit = disc >= 0
        t_in = np.where(hit, np.minimum(t_in, -qb - sq), t_in)
        t_out = np.where(hit, np.maximum(t_out, -qb + sq), t_out)
    miss = ~(t_out > t_in)
    t_in[miss] = np.nan
    t_out[miss] = np.nan
    return t_in, t_out


# ---------------------------------------------------------------- 毛坯
class Dexel:
    """三向 dexel。lo、hi：包围盒；h：射线间距。S[k]、E[k]：沿第 k 轴的射线，形状 (n_u, n_v, K)，区间 [S, E)，空位 nan。"""

    def __init__(self, lo, hi, h):
        self.lo = np.asarray(lo, float)
        self.hi = np.asarray(hi, float)
        self.h = float(h)
        self.vol_k = None                        # 体积按哪组射线量：None 三组平均；2 只用 Z 组（三轴竖直刀具，书 25 章⑤）
        self.n = np.maximum(1, np.ceil((self.hi - self.lo) / self.h).astype(int))
        self.c = [self.lo[i] + (np.arange(self.n[i]) + 0.5) * self.h for i in range(3)]
        self.S, self.E = [], []
        for k in range(3):
            u, v = [i for i in range(3) if i != k]
            self.S.append(np.full((self.n[u], self.n[v], 1), np.nan))
            self.E.append(np.full((self.n[u], self.n[v], 1), np.nan))

    # ---- 建毛坯
    @classmethod
    def box(cls, lo, hi, h, pad=0.0):
        """长方体毛坯；网格比毛坯大 pad（刀具在毛坯外面也要有射线可减）"""
        lo, hi = np.asarray(lo, float), np.asarray(hi, float)
        # 网格对齐毛坯面（书 25 章⑤）：从毛坯上面往下数整层，毛坯各面都落在格边界上（尺寸是 h 的整数倍时）
        lo_g = hi - np.ceil((hi - lo + pad) / h - 1e-9) * h
        dx = cls(lo_g, hi + np.ceil(pad / h - 1e-9) * h, h)
        dx.fill(lambda k, U, V: _box_interval(k, U, V, lo, hi))
        return dx

    @classmethod
    def from_triangles(cls, tri, h, lo=None, hi=None):
        """封闭三角网格（tri: (n,3,3)）→ dexel：每根射线与三角形求交，交点排序后两两配成区间（奇偶规则）"""
        tri = np.asarray(tri, float)
        lo = tri.reshape(-1, 3).min(0) if lo is None else np.asarray(lo, float)
        hi = tri.reshape(-1, 3).max(0) if hi is None else np.asarray(hi, float)
        dx = cls(lo, hi, h)
        for k in range(3):
            dx._set_from_triangles(k, tri)
        return dx

    def fill(self, interval):
        """interval(k, U, V) → (s, e) 数组：每根射线一个区间（nan 表示没有材料）"""
        for k in range(3):
            u, v = [i for i in range(3) if i != k]
            U, V = np.meshgrid(self.c[u], self.c[v], indexing="ij")
            s, e = interval(k, U, V)
            self.S[k] = np.asarray(s, float)[..., None]
            self.E[k] = np.asarray(e, float)[..., None]

    def _set_from_triangles(self, k, tri):
        u, v = [i for i in range(3) if i != k]
        U, V = np.meshgrid(self.c[u], self.c[v], indexing="ij")
        # 射线挪开一点点（无理数倍的 1e-7·h）：正好穿过三角形公共边、顶点时只算进一个三角形，不重不漏
        U, V = U + 1.234567e-7 * math.pi * self.h, V + 0.987654e-7 * math.e * self.h
        hits = [[[] for _ in range(self.n[v])] for _ in range(self.n[u])]
        a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
        for i in range(len(tri)):                 # 每个三角形只看它投影包围盒里的射线
            pu = np.array([a[i, u], b[i, u], c[i, u]])
            pv = np.array([a[i, v], b[i, v], c[i, v]])
            i0 = max(0, int(np.ceil((pu.min() - self.lo[u]) / self.h - 0.5)))
            i1 = min(self.n[u] - 1, int(np.floor((pu.max() - self.lo[u]) / self.h - 0.5)))
            j0 = max(0, int(np.ceil((pv.min() - self.lo[v]) / self.h - 0.5)))
            j1 = min(self.n[v] - 1, int(np.floor((pv.max() - self.lo[v]) / self.h - 0.5)))
            if i1 < i0 or j1 < j0:
                continue
            uu, vv = U[i0:i1 + 1, j0:j1 + 1], V[i0:i1 + 1, j0:j1 + 1]
            # 投影到 (u, v) 平面的重心坐标
            x0, y0, x1, y1, x2, y2 = pu[0], pv[0], pu[1], pv[1], pu[2], pv[2]
            den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
            if abs(den) < 1e-14:
                continue
            l0 = ((y1 - y2) * (uu - x2) + (x2 - x1) * (vv - y2)) / den
            l1 = ((y2 - y0) * (uu - x2) + (x0 - x2) * (vv - y2)) / den
            l2 = 1 - l0 - l1
            ok = (l0 >= 0) & (l1 >= 0) & (l2 >= 0)
            t = l0 * a[i, k] + l1 * b[i, k] + l2 * c[i, k]
            for ii, jj in zip(*np.nonzero(ok), strict=True):
                hits[i0 + ii][j0 + jj].append(float(t[ii, jj]))
        K = max(1, max((len(h) for row in hits for h in row), default=0) // 2)
        S = np.full((self.n[u], self.n[v], K), np.nan)
        E = np.full((self.n[u], self.n[v], K), np.nan)
        for i in range(self.n[u]):
            for j in range(self.n[v]):
                h = sorted(hits[i][j])
                for q in range(len(h) // 2):
                    S[i, j, q], E[i, j, q] = h[2 * q], h[2 * q + 1]
        self.S[k], self.E[k] = S, E

    def copy(self) -> Dexel:
        dx = Dexel.__new__(Dexel)
        dx.lo, dx.hi, dx.h, dx.n, dx.c = self.lo, self.hi, self.h, self.n, self.c
        dx.vol_k = getattr(self, "vol_k", None)
        dx.S = [s.copy() for s in self.S]
        dx.E = [e.copy() for e in self.E]
        return dx

    # ---- 量
    def lengths(self, k):
        return np.nansum(self.E[k] - self.S[k], -1)

    def _vol_w(self, k):
        """第 k 组射线上切掉的长度换成体积的权"""
        vk = getattr(self, "vol_k", None)
        return self.h * self.h / 3.0 if vk is None else (self.h * self.h if k == vk else 0.0)

    def volume(self, k=None):
        """体积 mm³；k 给定时只用那一组射线，否则按 vol_k（没设三组平均）"""
        if k is None:
            k = getattr(self, "vol_k", None)
        if k is not None:
            return float(self.lengths(k).sum() * self.h * self.h)
        return float(np.mean([self.volume(i) for i in range(3)]))

    # ---- 查（不切）
    def probe(self, tool: Tool, tip, w=(0, 0, 1)) -> float:
        """刀具（或刀杆）停在 tip、刀轴 w 时与材料重叠的最长一段（mm，沿射线量；0 = 不碰）。不改毛坯（ADR-0188，书 22 章⑥）"""
        tip, w = np.asarray(tip, float), _unit(w)
        lo, hi = tool.bbox(tip, w)
        worst = 0.0
        for k in range(3):
            u, v = [i for i in range(3) if i != k]
            iu0, iu1 = self._range(u, lo[u], hi[u])
            iv0, iv1 = self._range(v, lo[v], hi[v])
            if iu1 < iu0 or iv1 < iv0:
                continue
            UU, VV = np.meshgrid(np.arange(iu0, iu1 + 1), np.arange(iv0, iv1 + 1), indexing="ij")
            UU, VV = UU.ravel(), VV.ravel()
            S, E = self.S[k][UU, VV], self.E[k][UU, VV]
            has = np.isfinite(S).any(-1)
            if not has.any():
                continue
            UU, VV, S, E = UU[has], VV[has], S[has], E[has]
            O = np.zeros((len(UU), 3))
            O[:, u], O[:, v] = self.c[u][UU], self.c[v][VV]
            d = np.zeros(3)
            d[k] = 1.0
            t_in, t_out = _ray_tool(O, d, np.broadcast_to(tip, O.shape), np.broadcast_to(w, O.shape), tool)
            ok = np.isfinite(t_in)
            if not ok.any():
                continue
            a_, b_ = t_in[ok][:, None], t_out[ok][:, None]
            ov = np.minimum(E[ok], b_) - np.maximum(S[ok], a_)
            ov = np.where(np.isfinite(ov), ov, 0.0)
            worst = max(worst, float(ov.max(initial=0.0)))
        return worst

    # ---- 切
    def subtract(self, k, iu, iv, a, b):
        """从第 k 组的射线 (iu, iv) 上减去区间 [a, b]（数组，等长）。返回每根射线被切掉的长度。"""
        S, E = self.S[k][iu, iv], self.E[k][iu, iv]            # (n, K)
        a, b = a[:, None], b[:, None]
        before = np.nansum(E - S, -1)
        ls, le = S, np.minimum(E, a)                             # 左边剩下的
        rs, re = np.maximum(S, b), E                             # 右边剩下的
        lok, rok = le > ls + 1e-12, re > rs + 1e-12
        NS = np.concatenate([np.where(lok, ls, np.nan), np.where(rok, rs, np.nan)], -1)
        NE = np.concatenate([np.where(lok, le, np.nan), np.where(rok, re, np.nan)], -1)
        order = np.argsort(np.where(np.isnan(NS), np.inf, NS), -1)
        NS = np.take_along_axis(NS, order, -1)
        NE = np.take_along_axis(NE, order, -1)
        Kn = max(1, int((~np.isnan(NS)).sum(-1).max()) if NS.size else 1)
        Kold = self.S[k].shape[2]
        if Kn > Kold:                                             # 区间变多：所有射线都加宽
            padw = Kn - Kold
            self.S[k] = np.concatenate([self.S[k], np.full(self.S[k].shape[:2] + (padw,), np.nan)], -1)
            self.E[k] = np.concatenate([self.E[k], np.full(self.E[k].shape[:2] + (padw,), np.nan)], -1)
        Kc = self.S[k].shape[2]
        if NS.shape[1] < Kc:
            fill = np.full((NS.shape[0], Kc - NS.shape[1]), np.nan)
            NS, NE = np.concatenate([NS, fill], -1), np.concatenate([NE, fill], -1)
        self.S[k][iu, iv] = NS[:, :Kc]
        self.E[k][iu, iv] = NE[:, :Kc]
        return before - np.nansum(NE[:, :Kc] - NS[:, :Kc], -1)

    def cut(self, tool: Tool, a, b, w=(0, 0, 1), w_end=None, step=None):
        """刀尖从 a 直线走到 b（刀轴 w，五轴联动时到 b 变成 w_end），从毛坯上减去扫过的体积。
        返回 {"volume": 切掉的体积 mm³（三组平均）, "depth": 沿刀轴方向最深切进多少（Z 组射线上量，竖直刀具时就是切深）}"""
        a, b = np.asarray(a, float), np.asarray(b, float)
        w0 = _unit(w)
        if w_end is None and step is None and _round_vertical(tool) and w0[0] == 0.0 and w0[1] == 0.0 and w0[2] == 1.0:
            return self.cut_many(tool, a[None], b[None], w0)[0]     # 平底、球头刀竖直走：解析解（ADR-0174）
        w1 = _unit(w_end) if w_end is not None else w0
        ang = math.degrees(math.acos(float(np.clip(w0 @ w1, -1, 1))))
        if ang > 2.0:                                             # 刀轴转得多：拆成小段
            n = math.ceil(ang / 2.0)
            out = {"volume": 0.0, "depth": 0.0}
            for i in range(n):
                s0, s1 = i / n, (i + 1) / n
                r = self.cut(tool, a + (b - a) * s0, a + (b - a) * s1, _slerp(w0, w1, s0), _slerp(w0, w1, s1), step)
                out["volume"] += r["volume"]
                out["depth"] = max(out["depth"], r["depth"])
            return out
        step = step or self.h
        vol, depth = 0.0, 0.0
        mvec = b - a
        lo0, hi0 = tool.bbox(a, w0)
        for k in range(3):
            u, v = [i for i in range(3) if i != k]
            d = np.zeros(3)
            d[k] = 1.0
            # 取刀位只为找出哪些射线碰到刀具、极值大概在哪：间距看垂直射线的那部分位移；
            # 沿射线方向的误差由后面的一维极值搜索消掉（以前只靠取刀位，几乎沿射线的走刀会多留料）
            # 至少 2 个间距：取样点够算出“还差多少”的下界，多数射线就不用再搜（见 _to_refine）。
            # 五轴联动的小段（刀轴在变）不保证凸，不搜：刀位间距按整段位移取（不只垂直射线的部分），沿射线的误差不超过 step
            along = w_end is None and math.hypot(mvec[u], mvec[v]) < 1e-12
            if w_end is not None:
                m = max(1, math.ceil(float(np.linalg.norm(mvec)) / step))
            else:
                m = 1 if along else max(2, math.ceil(math.hypot(mvec[u], mvec[v]) / step))
            sv = np.linspace(0.0, 1.0, m + 1)
            tips = a[None] + mvec[None] * sv[:, None]
            ws = np.array([_slerp(w0, w1, x) for x in sv]) if w_end is not None else np.broadcast_to(w0, tips.shape)
            # 每个刀位只配它包围盒里的射线
            pi, ri, rj = [], [], []
            tlo, thi = np.inf, -np.inf                            # 扫过的范围沿射线方向的上下限
            for q in range(len(sv)):
                if w_end is not None:
                    blo, bhi = tool.bbox(tips[q], ws[q])
                else:
                    blo, bhi = lo0 + tips[q] - a, hi0 + tips[q] - a
                i0, i1 = self._range(u, blo[u], bhi[u])
                j0, j1 = self._range(v, blo[v], bhi[v])
                if i1 < i0 or j1 < j0:
                    continue
                if blo[k] > self.hi[k] or bhi[k] < self.lo[k]:
                    continue
                tlo, thi = min(tlo, blo[k]), max(thi, bhi[k])
                II, JJ = np.meshgrid(np.arange(i0, i1 + 1), np.arange(j0, j1 + 1), indexing="ij")
                ri.append(II.ravel())
                rj.append(JJ.ravel())
                pi.append(np.full(II.size, q))
            if not ri:
                continue
            ri, rj, pi = np.concatenate(ri), np.concatenate(rj), np.concatenate(pi)
            uk, inv = np.unique(ri * self.n[v] + rj, return_inverse=True)
            # 在扫过的范围里没有材料的射线不用算
            Sk, Ek = self.S[k][uk // self.n[v], uk % self.n[v]], self.E[k][uk // self.n[v], uk % self.n[v]]
            with np.errstate(invalid="ignore"):
                has = ((Sk < thi) & (Ek > tlo)).any(-1)
            if not has.any():
                continue
            keep = has[inv]
            pi = pi[keep]
            uk, inv = np.unique(uk[inv[keep]], return_inverse=True)
            Sk_, Ek_ = self.S[k][uk // self.n[v], uk % self.n[v]], self.E[k][uk // self.n[v], uk % self.n[v]]
            O = np.zeros((len(uk), 3))
            O[:, u], O[:, v] = self.c[u][uk // self.n[v]], self.c[v][uk % self.n[v]]
            # 每根射线再加一个刀位：射线离刀轴最近的那一刻
            sx = _closest_s(O, d, a, mvec, _slerp(w0, w1, 0.5) if w_end is not None else w0)
            nx = np.nonzero(~np.isnan(sx))[0]
            rid = np.concatenate([inv, nx])
            qq = np.concatenate([pi, np.full(len(nx), -1)])        # 取的第几个刀位；−1 是加的那个
            ss = np.concatenate([sv[pi], sx[nx]])
            ti, to = _ray_tool(O[rid], d, a + mvec * ss[:, None], self._axes(w0, w1, w_end, ss), tool)
            ok = ~np.isnan(ti)
            if not ok.any():
                continue
            rid, qq, ss, ti, to = rid[ok], qq[ok], ss[ok], ti[ok], to[ok]
            hit = np.unique(rid)                                  # 碰到刀具的射线
            tin = np.full(len(uk), np.inf)
            tout = np.full(len(uk), -np.inf)
            np.minimum.at(tin, rid, ti)
            np.maximum.at(tout, rid, to)
            # 一维极值：t_in(s) 凸、t_out(s) 凹，极值在最好的刀位两边各一个间距之内；取刀位已经够准的射线不再搜
            width = 2.0 * float(np.linalg.norm(mvec)) / m
            # 走刀正好沿射线、刀轴不变（along）：各刀位的交只是整体平移，t_in、t_out 是 s 的线性函数，首尾两个刀位就准
            for sign, val, best in () if along or w_end is not None else ((1.0, ti, tin), (-1.0, to, tout)):
                idx, s0 = _to_refine(rid, qq, ss, sign * val, sign * best, m, hit)
                # 搜出来的端点只会往外挪（进入点往 tlo、离开点往 thi）：那一段没有材料，搜不搜结果一样
                g0, g1 = (np.full(len(idx), tlo), best[idx]) if sign > 0 else (best[idx], np.full(len(idx), thi))
                with np.errstate(invalid="ignore"):
                    mat = ((Sk_[idx] < g1[:, None]) & (Ek_[idx] > g0[:, None])).any(-1)
                idx, s0 = idx[mat], s0[mat]
                if not len(idx):
                    continue

                def f_ray(sq, Oi=O[idx], d=d, w0=w0, w1=w1, w_end=w_end, mvec=mvec):
                    return _ray_tool(Oi, d, a + mvec * sq[:, None], self._axes(w0, w1, w_end, sq), tool)

                best[idx] = sign * _refine(f_ray, s0, 1.0 / m, sign * best[idx], width, sign)
            removed = self.subtract(k, uk[hit] // self.n[v], uk[hit] % self.n[v], tin[hit], tout[hit])
            vol += float(removed.sum()) * self._vol_w(k)
            if k == 2:
                depth = max(depth, float(removed.max()))
        return {"volume": vol, "depth": depth}

    def cut_many(self, tool: Tool, A, B, w=(0, 0, 1), step=None):
        """一串刀轴不变的走刀（刀尖 A[i] → B[i]，同一把刀、同一刀轴）一起切，结果与逐段 cut 相同（ADR-0174）。
        几何（哪些射线碰到刀具、进入离开点、一维极值）按所有段一起算；减料仍按段的先后逐段减，每段切掉的体积、切深照旧。
        一起算时“这根射线在扫过的范围里有没有材料”按这一批开始前的毛坯判断：只会多算没有材料的射线，减不掉东西，结果不变。
        返回每段的 {"volume", "depth"}。"""
        A = np.asarray(A, float).reshape(-1, 3)
        B = np.asarray(B, float).reshape(-1, 3)
        N = len(A)
        w0 = _unit(w)
        step = step or self.h
        M = B - A
        vols = [[0.0] * 3 for _ in range(N)]
        depth = [0.0] * N
        if not N:
            return []
        lo0, hi0 = _bbox_many(tool, A, w0)
        mnorm = [float(np.linalg.norm(M[i])) for i in range(N)]
        exact = _round_vertical(tool) and w0[0] == 0.0 and w0[1] == 0.0 and w0[2] == 1.0
        for k in range(3):
            if exact:
                plan = self._plan_exact(tool, A, M, lo0, hi0, k)
            else:
                plan = self._plan_many(tool, A, M, w0, lo0, hi0, k, step, mnorm)
            if plan is None:
                continue
            segr, loc, tin, tout = plan
            self._apply_many(k, segr, loc, tin, tout, vols, depth if k == 2 else None)
        return [{"volume": vols[i][0] + vols[i][1] + vols[i][2], "depth": depth[i]} for i in range(N)]

    def cut_union(self, tool: Tool, A, B, w=(0, 0, 1), step=None) -> None:
        """一串刀轴不变的走刀一次减去全部扫掠（ADR-0247）：最后的毛坯与按段先后逐段 cut_many 逐射线相同（减区间与先后无关），
        但不算每段的去除体积、切深。三维偏差比对只要最后的毛坯时用。"""
        A = np.asarray(A, float).reshape(-1, 3)
        B = np.asarray(B, float).reshape(-1, 3)
        if not len(A):
            return
        w0 = _unit(w)
        step = step or self.h
        M = B - A
        lo0, hi0 = _bbox_many(tool, A, w0)
        mnorm = [float(np.linalg.norm(M[i])) for i in range(len(A))]
        exact = _round_vertical(tool) and w0[0] == 0.0 and w0[1] == 0.0 and w0[2] == 1.0
        for k in range(3):
            if exact:
                plans = [self._plan_exact(tool, A, M, lo0, hi0, k)]
            else:                                     # 分批算（结果相同：减并集与先后无关），免得一次铺开内存不够
                plans = (self._plan_many(tool, A[b], M[b], w0, lo0[b], hi0[b], k, step, [mnorm[i] for i in b])
                         for b in self.batches(A, M, lo0, hi0, k, step))
            for plan in plans:
                if plan is not None:
                    _segr, loc, tin, tout = plan
                    self._subtract_union(k, loc, tin, tout)

    def batches(self, A, M, lo0, hi0, k, step, pairs: int | None = None) -> list[np.ndarray]:
        """第 k 组射线按“刀位 × 射线”对的估计数把走刀分批（每批不超过 pairs，一段超过的单独一批），返回各批的段下标"""
        pairs = PLAN_PAIRS if pairs is None else pairs
        u, v = [i for i in range(3) if i != k]
        h = self.h
        nr = ((hi0[:, u] - lo0[:, u]) / h + 2) * ((hi0[:, v] - lo0[:, v]) / h + 2)
        m = np.maximum(2, np.ceil(np.hypot(M[:, u], M[:, v]) / step))
        cost = np.cumsum((m + 1) * nr)
        cut = np.searchsorted(cost, np.arange(pairs, cost[-1] if len(cost) else 0, pairs), side="right")
        edges = np.unique(np.concatenate([[0], cut, [len(A)]]))
        return [np.arange(a, b) for a, b in itertools.pairwise(edges.tolist()) if b > a]

    def _subtract_union(self, k, loc, tin, tout) -> None:
        """第 k 组：各射线上的区间先合并成并集，再按“每根射线一次一个”分几轮减（ADR-0247）"""
        nv = int(self.n[[i for i in range(3) if i != k][1]])
        o = np.lexsort((tin, loc))
        loc, tin, tout = loc[o], tin[o], tout[o]
        g0 = float(min(tin.min(), tout.min()))
        span = float(tout.max() - g0) + 1.0
        key = loc.astype(np.float64) * span + (tout - g0)
        run = np.maximum.accumulate(key) - loc.astype(np.float64) * span + g0     # 同一射线里到这里为止的最远离开点
        prev = np.r_[-np.inf, run[:-1]]
        new = np.r_[True, loc[1:] != loc[:-1]] | (tin > prev + 1e-9)
        st = np.nonzero(new)[0]
        en = np.r_[st[1:], len(loc)] - 1
        uloc, ua, ub = loc[st], tin[st], run[en]
        first = np.r_[True, uloc[1:] != uloc[:-1]]
        grp = np.cumsum(first) - 1
        rank = np.arange(len(uloc)) - np.nonzero(first)[0][grp]
        for r in range(int(rank.max()) + 1 if len(rank) else 0):
            m = rank == r
            L = uloc[m]
            self.subtract(k, L // nv, L % nv, ua[m], ub[m])

    def _plan_many(self, tool, A, M, w0, lo0, hi0, k, step, mnorm):
        """cut_many 的第 k 组射线：返回 (每根射线属于第几段, 射线下标 iu·n_v + iv, t_in, t_out)，按段、射线排好；没有就 None"""
        N = len(A)
        u, v = [i for i in range(3) if i != k]
        nu, nv = int(self.n[u]), int(self.n[v])
        NR = nu * nv
        d = np.zeros(3)
        d[k] = 1.0
        hyp = np.hypot(M[:, u], M[:, v])
        along = hyp < 1e-12
        m = np.where(along, 1, np.maximum(2, np.ceil(hyp / step))).astype(np.int64)
        # 每段 m + 1 个刀位：s = j·(1/m)，最后一个是 1（与 np.linspace 相同）
        sq = np.repeat(np.arange(N), m + 1)
        start = np.concatenate([[0], np.cumsum(m + 1)[:-1]])
        qi = np.arange(len(sq)) - start[sq]
        sv = qi.astype(float) * (1.0 / m[sq].astype(float)) + 0.0
        sv[start + m] = 1.0
        tips = A[sq] + M[sq] * sv[:, None]
        blo = lo0[sq] + tips - A[sq]
        bhi = hi0[sq] + tips - A[sq]
        h = self.h
        i0 = np.maximum(0, np.ceil((blo[:, u] - self.lo[u]) / h - 0.5)).astype(np.int64)
        i1 = np.minimum(nu - 1, np.floor((bhi[:, u] - self.lo[u]) / h - 0.5)).astype(np.int64)
        j0 = np.maximum(0, np.ceil((blo[:, v] - self.lo[v]) / h - 0.5)).astype(np.int64)
        j1 = np.minimum(nv - 1, np.floor((bhi[:, v] - self.lo[v]) / h - 0.5)).astype(np.int64)
        good = (i1 >= i0) & (j1 >= j0) & ~((blo[:, k] > self.hi[k]) | (bhi[:, k] < self.lo[k]))
        if not good.any():
            return None
        tlo = np.full(N, np.inf)
        thi = np.full(N, -np.inf)
        np.minimum.at(tlo, sq[good], blo[good, k])
        np.maximum.at(thi, sq[good], bhi[good, k])
        tp = np.nonzero(good)[0]                                  # 用到的刀位
        nj = (j1 - j0 + 1)[tp]
        cnt = (i1 - i0 + 1)[tp] * nj
        tip = np.repeat(tp, cnt)                                  # 每个 (刀位, 射线) 对属于哪个刀位
        off = np.concatenate([[0], np.cumsum(cnt)[:-1]])
        local = np.arange(int(cnt.sum())) - np.repeat(off, cnt)
        njr = np.repeat(nj, cnt)
        ri = i0[tip] + local // njr
        rj = j0[tip] + local % njr
        key = sq[tip] * NR + ri * nv + rj
        uk, inv = np.unique(key, return_inverse=True)
        Sk, Ek = self.S[k][(uk % NR) // nv, uk % nv], self.E[k][(uk % NR) // nv, uk % nv]
        sg = uk // NR
        with np.errstate(invalid="ignore"):
            has = ((Sk < thi[sg][:, None]) & (Ek > tlo[sg][:, None])).any(-1)
        if not has.any():
            return None
        keep = has[inv]
        tip = tip[keep]
        uk, inv = np.unique(uk[inv[keep]], return_inverse=True)
        loc = uk % NR
        segr = uk // NR
        Sk_, Ek_ = self.S[k][loc // nv, loc % nv], self.E[k][loc // nv, loc % nv]
        O = np.zeros((len(uk), 3))
        O[:, u], O[:, v] = self.c[u][loc // nv], self.c[v][loc % nv]
        sx = _closest_s_many(O, d, A, M, w0, segr)
        nx = np.nonzero(~np.isnan(sx))[0]
        rid = np.concatenate([inv, nx])
        qq = np.concatenate([qi[tip], np.full(len(nx), -1)])
        ss = np.concatenate([sv[tip], sx[nx]])
        sr = segr[rid]
        W = np.broadcast_to(w0, (len(rid), 3))
        ti, to = _ray_tool(O[rid], d, A[sr] + M[sr] * ss[:, None], W, tool)
        ok = ~np.isnan(ti)
        if not ok.any():
            return None
        rid, qq, ss, ti, to = rid[ok], qq[ok], ss[ok], ti[ok], to[ok]
        hit = np.unique(rid)
        tin = np.full(len(uk), np.inf)
        tout = np.full(len(uk), -np.inf)
        np.minimum.at(tin, rid, ti)
        np.maximum.at(tout, rid, to)
        mr = m[segr]                                              # 每根射线所在段的刀位间隔数
        width = np.array([2.0 * mnorm[i] / int(m[i]) for i in range(N)])[segr]
        for sign, val, best in ((1.0, ti, tin), (-1.0, to, tout)):
            idx, s0 = _to_refine_many(rid, qq, ss, sign * val, sign * best, mr, hit)
            keepr = ~along[segr[idx]]
            idx, s0 = idx[keepr], s0[keepr]
            g0, g1 = (tlo[segr[idx]], best[idx]) if sign > 0 else (best[idx], thi[segr[idx]])
            with np.errstate(invalid="ignore"):
                mat = ((Sk_[idx] < g1[:, None]) & (Ek_[idx] > g0[:, None])).any(-1)
            idx, s0 = idx[mat], s0[mat]
            if not len(idx):
                continue
            Oi, ai, mi = O[idx], A[segr[idx]], M[segr[idx]]

            def f_ray(sq_, sub, Oi=Oi, ai=ai, mi=mi, d=d):
                return _ray_tool(Oi[sub], d, ai[sub] + mi[sub] * sq_[:, None], np.broadcast_to(w0, (len(sub), 3)), tool)

            best[idx] = sign * _refine_many(f_ray, s0, 1.0 / mr[idx].astype(float), sign * best[idx], width[idx], sign)
        return segr[hit], loc[hit], tin[hit], tout[hit]

    def _plan_exact(self, tool, A, M, lo0, hi0, k):
        """刀轴竖直、刀具只由竖直圆柱和球组成（平底、球头）时，扫过的体积与坐标轴方向射线的交有解析解（ADR-0174）：
        球扫过一段是胶囊体；竖直圆柱对 Z 向射线是“高度随走刀线性变”的平移，对水平射线是“圆盘扫过一段”在一个高度窗口里。
        每根射线的进入、离开点都是一元凸（凹）函数的极值，在区间端点或驻点取到，直接算，不取样、不搜索。"""
        u, v = [i for i in range(3) if i != k]
        nu, nv = int(self.n[u]), int(self.n[v])
        blo = np.minimum(lo0, lo0 + M)                            # 扫过范围的包围盒 = 起点、终点刀具包围盒的并
        bhi = np.maximum(hi0, hi0 + M)
        h = self.h
        i0 = np.maximum(0, np.ceil((blo[:, u] - self.lo[u]) / h - 0.5)).astype(np.int64)
        i1 = np.minimum(nu - 1, np.floor((bhi[:, u] - self.lo[u]) / h - 0.5)).astype(np.int64)
        j0 = np.maximum(0, np.ceil((blo[:, v] - self.lo[v]) / h - 0.5)).astype(np.int64)
        j1 = np.minimum(nv - 1, np.floor((bhi[:, v] - self.lo[v]) / h - 0.5)).astype(np.int64)
        good = np.nonzero((i1 >= i0) & (j1 >= j0) & ~((blo[:, k] > self.hi[k]) | (bhi[:, k] < self.lo[k])))[0]
        if not len(good):
            return None
        nj = j1[good] - j0[good] + 1
        cnt = (i1[good] - i0[good] + 1) * nj
        seg = np.repeat(good, cnt)
        off = np.concatenate([[0], np.cumsum(cnt)[:-1]])
        local = np.arange(int(cnt.sum())) - np.repeat(off, cnt)
        njr = np.repeat(nj, cnt)
        ri = i0[seg] + local // njr
        rj = j0[seg] + local % njr
        Sk, Ek = self.S[k][ri, rj], self.E[k][ri, rj]
        with np.errstate(invalid="ignore"):
            has = ((Sk < bhi[seg, k][:, None]) & (Ek > blo[seg, k][:, None])).any(-1)
        seg, ri, rj = seg[has], ri[has], rj[has]
        if not len(seg):
            return None
        O = np.zeros((len(seg), 3))
        O[:, u], O[:, v] = self.c[u][ri], self.c[v][rj]
        tin, tout = _sweep_round_vertical(tool, O, k, A[seg], M[seg])
        ok = tout > tin
        if not ok.any():
            return None
        return seg[ok], (ri * nv + rj)[ok], tin[ok], tout[ok]

    def _apply_many(self, k, segr, loc, tin, tout, vols, depth):
        """按段的先后逐段减料；相邻几段的射线不重叠时并成一次减（每根射线的结果与逐段减相同）"""
        bounds = np.flatnonzero(np.diff(segr)) + 1
        starts = np.concatenate([[0], bounds])
        ends = np.concatenate([bounds, [len(segr)]])
        u, v = [i for i in range(3) if i != k]
        nv = int(self.n[v])
        stamp = np.full(int(self.n[u]) * nv, -1, np.int64)
        g0 = 0                                                    # 当前这一组从第几段开始

        def flush(a, b):
            if a >= b:
                return
            lo_, hi_ = starts[a], ends[b - 1]
            L = loc[lo_:hi_]
            removed = self.subtract(k, L // nv, L % nv, tin[lo_:hi_], tout[lo_:hi_])
            for g in range(a, b):
                r = removed[starts[g] - lo_:ends[g] - lo_]
                s = int(segr[starts[g]])
                vols[s][k] = float(r.sum()) * self._vol_w(k)
                if depth is not None:
                    depth[s] = max(depth[s], float(r.max()))

        for g in range(len(starts)):
            L = loc[starts[g]:ends[g]]
            if (stamp[L] >= g0).any():
                flush(g0, g)
                g0 = g
            stamp[L] = g
        flush(g0, len(starts))

    @staticmethod
    def _axes(w0, w1, w_end, s):
        """走刀参数 s (n,) 处的刀轴 (n,3)"""
        if w_end is None:
            return np.broadcast_to(w0, (len(s), 3))
        return _slerp_many(w0, w1, s)

    def _range(self, ax, lo, hi):
        i0 = max(0, math.ceil((lo - self.lo[ax]) / self.h - 0.5))
        i1 = min(self.n[ax] - 1, math.floor((hi - self.lo[ax]) / self.h - 0.5))
        return i0, i1

    # ---- 表面
    def surface_points(self):
        """材料表面上的点（各组射线的区间端点）：{"p": (n,3), "n": (n,3) 法向（朝材料外）}"""
        P, Nn = [], []
        for k in range(3):
            u, v = [i for i in range(3) if i != k]
            S, E = self.S[k], self.E[k]
            for arr, sign in ((S, -1.0), (E, 1.0)):
                ii, jj, qq = np.nonzero(~np.isnan(arr))
                p = np.zeros((len(ii), 3))
                p[:, u], p[:, v], p[:, k] = self.c[u][ii], self.c[v][jj], arr[ii, jj, qq]
                n = np.zeros((len(ii), 3))
                n[:, k] = sign
                P.append(p)
                Nn.append(n)
        return {"p": np.concatenate(P), "n": np.concatenate(Nn)}

    def z_mesh(self):
        """在制毛坯画成网格面：按 Z 组射线，每根射线的每个区间是一根小方柱（h × h），相邻方柱高度一样的面不画。
        返回 (顶点 (n,3), 三角形 (m,3))。"""
        S, E = self.S[2], self.E[2]
        h = self.h
        xs, ys = self.c[0], self.c[1]
        verts, tris = [], []

        def quad(p0, p1, p2, p3):
            i = len(verts)
            verts.extend([p0, p1, p2, p3])
            tris.extend([(i, i + 1, i + 2), (i, i + 2, i + 3)])

        nx, ny, K = S.shape
        for i in range(nx):
            x0, x1 = xs[i] - h / 2, xs[i] + h / 2
            for j in range(ny):
                y0, y1 = ys[j] - h / 2, ys[j] + h / 2
                for q in range(K):
                    s, e = S[i, j, q], E[i, j, q]
                    if np.isnan(s):
                        break
                    quad((x0, y0, e), (x1, y0, e), (x1, y1, e), (x0, y1, e))
                    quad((x0, y0, s), (x0, y1, s), (x1, y1, s), (x1, y0, s))
                    for di, dj, a0, a1 in ((1, 0, (x1, y0), (x1, y1)), (-1, 0, (x0, y1), (x0, y0)),
                                           (0, 1, (x1, y1), (x0, y1)), (0, -1, (x0, y0), (x1, y0))):
                        ni, nj = i + di, j + dj
                        segs = [(s, e)]
                        if 0 <= ni < nx and 0 <= nj < ny:
                            for q2 in range(K):
                                s2, e2 = S[ni, nj, q2], E[ni, nj, q2]
                                if np.isnan(s2):
                                    break
                                segs = _minus(segs, s2, e2)
                        for zs, ze in segs:
                            quad((*a0, zs), (*a1, zs), (*a1, ze), (*a0, ze))
        return np.asarray(verts, float).reshape(-1, 3), np.asarray(tris, int).reshape(-1, 3)


def _minus(segs, a, b):
    out = []
    for s, e in segs:
        if b <= s or a >= e:
            out.append((s, e))
            continue
        if a > s:
            out.append((s, a))
        if b < e:
            out.append((b, e))
    return out


def _box_interval(k, U, V, lo, hi):
    u, v = [i for i in range(3) if i != k]
    inside = (U >= lo[u]) & (U <= hi[u]) & (V >= lo[v]) & (V <= hi[v])
    return np.where(inside, lo[k], np.nan), np.where(inside, hi[k], np.nan)


def _unit(w):
    w = np.asarray(w, float)
    return w / np.linalg.norm(w)


def _slerp_many(a, b, t):
    """_slerp 对一串 t (n,) 一起算 → (n,3)"""
    t = np.asarray(t, float)[:, None]
    ang = math.acos(float(np.clip(a @ b, -1, 1)))
    if ang < 1e-9:
        return np.broadcast_to(a, (len(t), 3)).copy()
    return (np.sin((1 - t) * ang) * a + np.sin(t * ang) * b) / math.sin(ang)


def _closest_s(O, d, a, mvec, w):
    """射线 O + t·d (n,3) 离刀轴（刀尖 a + s·mvec、方向 w）最近时的走刀参数 s ∈ [0, 1]；算不出（走刀不改变这个距离）为 nan"""
    rel = O - a
    if abs(float(d @ w)) > 1 - 1e-9:                    # 射线与刀轴平行：垂直刀轴的距离是 s 的二次函数
        pm = mvec - (mvec @ w) * w
        den = float(pm @ pm)
        if den < 1e-24:
            return np.full(len(O), np.nan)
        s = (rel - np.outer(rel @ w, w)) @ pm / den
    else:                                               # 两条直线的距离 |(rel − s·mvec)·n|，n ⊥ 两者，是 s 的线性函数
        n = np.cross(d, w)
        n /= np.linalg.norm(n)
        den = float(mvec @ n)
        if abs(den) < 1e-12:
            return np.full(len(O), np.nan)
        s = (rel @ n) / den
    return np.clip(s, 0.0, 1.0)


_GOLD = (math.sqrt(5.0) - 1) / 2


def _bbox_many(tool: Tool, tips, w):
    """Tool.bbox 对一串刀尖 (N,3)、同一刀轴一起算，逐个元素与 Tool.bbox 相同"""
    w = np.asarray(w, float)
    ext = np.sqrt(np.clip(1.0 - w * w, 0.0, None))
    lo = np.full(tips.shape, np.inf)
    hi = np.full(tips.shape, -np.inf)
    rings = [(f[0], f[2]) for f in tool.frusta] + [(f[1], f[3]) for f in tool.frusta]
    if tool.sphere:
        c, r = tool.sphere
        lo = np.minimum(lo, tips + c * w - r)
        hi = np.maximum(hi, tips + c * w + r)
    for z, r in rings:
        p = tips + z * w
        lo = np.minimum(lo, p - r * ext)
        hi = np.maximum(hi, p + r * ext)
    return lo, hi


def _round_vertical(tool: Tool) -> bool:
    """刀具只由竖直圆柱（截圆锥上下半径相同）和一个球组成：平底刀、球头刀、螺纹铣刀、丝锥"""
    return all(abs(f[2] - f[3]) <= 0.0 for f in tool.frusta)


def _round_sweep(P0, Mp, c0, mk, R, slo, shi):
    """一组“圆”扫过一段：s ∈ [slo, shi]（再交上 |P0 − s·Mp| ≤ R）时，沿射线的进入 c0 + s·mk − √(R² − |P0 − s·Mp|²) 的最小值、
    离开 c0 + s·mk + √(…) 的最大值。P0、Mp: (n,2)（垂直射线的平面里，射线到圆心的向量与它随 s 的变化），c0、mk: (n,)。
    进入是 s 的凸函数、离开是凹函数，极值在可行区间两端或驻点。返回 (t_in, t_out)，不相交为 (inf, −inf)。"""
    L = np.hypot(Mp[:, 0], Mp[:, 1])
    mv = L > 1e-12
    Ls = np.where(mv, L, 1.0)
    e = Mp / Ls[:, None]
    a0 = np.where(mv, P0[:, 0] * e[:, 0] + P0[:, 1] * e[:, 1], 0.0)
    b2 = np.where(mv, (P0[:, 0] * e[:, 1] - P0[:, 1] * e[:, 0]) ** 2, P0[:, 0] ** 2 + P0[:, 1] ** 2)
    rho2 = R * R - b2
    rho = np.sqrt(np.maximum(rho2, 0.0))
    with np.errstate(divide="ignore", invalid="ignore"):
        lo = np.where(mv, np.maximum(slo, (a0 - rho) / Ls), slo)
        hi = np.where(mv, np.minimum(shi, (a0 + rho) / Ls), shi)
    feas = (rho2 >= 0) & (hi >= lo)
    den = np.sqrt(L * L + mk * mk)
    with np.errstate(divide="ignore", invalid="ignore"):
        qa = np.where(den > 0, rho * mk / den, 0.0)
    s_in = np.where(mv, (a0 - qa) / Ls, lo)                       # 进入的驻点：a = ρ·mk/√(L² + mk²)
    s_out = np.where(mv, (a0 + qa) / Ls, lo)

    def g(sv, sign):
        a = a0 - sv * L
        return c0 + sv * mk + sign * np.sqrt(np.maximum(rho2 - a * a, 0.0))

    tin = np.minimum(g(lo, -1.0), g(hi, -1.0))
    tout = np.maximum(g(lo, 1.0), g(hi, 1.0))
    inside = mv & (s_in > lo) & (s_in < hi)
    tin = np.where(inside, np.minimum(tin, g(np.clip(s_in, lo, hi), -1.0)), tin)
    inside = mv & (s_out > lo) & (s_out < hi)
    tout = np.where(inside, np.maximum(tout, g(np.clip(s_out, lo, hi), 1.0)), tout)
    return np.where(feas, tin, np.inf), np.where(feas, tout, -np.inf)


def _sweep_round_vertical(tool: Tool, O, k, A, M):
    """刀轴 +Z、刀具是竖直圆柱 + 球：射线 O + t·e_k 与刀尖从 A 走到 A + M 扫过的体积的交（解析解）。返回 (t_in, t_out)，不相交 tout ≤ tin"""
    n = len(O)
    u, v = [i for i in range(3) if i != k]
    tin = np.full(n, np.inf)
    tout = np.full(n, -np.inf)
    zero, one = np.zeros(n), np.ones(n)
    if tool.sphere:
        cz, R = tool.sphere
        C0 = A.copy()
        C0[:, 2] += cz
        P0 = np.stack([O[:, u] - C0[:, u], O[:, v] - C0[:, v]], -1)
        Mp = np.stack([M[:, u], M[:, v]], -1)
        ti, to = _round_sweep(P0, Mp, C0[:, k], M[:, k], R, zero, one)
        tin, tout = np.minimum(tin, ti), np.maximum(tout, to)
    for z0, z1, r, _ in tool.frusta:
        if k == 2:                                                # 竖直射线：圆盘里的射线，进入 = 刀尖高 + z0，离开 = 刀尖高 + z1
            P0 = np.stack([O[:, 0] - A[:, 0], O[:, 1] - A[:, 1]], -1)
            Mp = M[:, :2]
            L2 = (Mp * Mp).sum(-1)
            pm = (P0 * Mp).sum(-1)
            disc = pm * pm - L2 * ((P0 * P0).sum(-1) - r * r)
            sq = np.sqrt(np.maximum(disc, 0.0))
            mv = L2 > 1e-24
            with np.errstate(divide="ignore", invalid="ignore"):
                lo = np.where(mv, np.maximum(0.0, (pm - sq) / L2), 0.0)
                hi = np.where(mv, np.minimum(1.0, (pm + sq) / L2), 1.0)
            feas = np.where(mv, disc >= 0, (P0 * P0).sum(-1) <= r * r) & (hi >= lo)
            za, zb = A[:, 2] + lo * M[:, 2], A[:, 2] + hi * M[:, 2]
            tin = np.where(feas, np.minimum(tin, np.minimum(za, zb) + z0), tin)
            tout = np.where(feas, np.maximum(tout, np.maximum(za, zb) + z1), tout)
        else:                                                     # 水平射线：高度窗口里，圆盘扫过一段
            oth = v if u == 2 else u                              # 另一个水平坐标
            dz = O[:, 2] - A[:, 2]                                # 射线高度 − 刀尖高 = dz − s·Mz，要在 [z0, z1]
            mz = M[:, 2]
            mvz = np.abs(mz) > 1e-12
            with np.errstate(divide="ignore", invalid="ignore"):
                sa, sb = (dz - z1) / mz, (dz - z0) / mz
            lo = np.where(mvz, np.maximum(0.0, np.minimum(sa, sb)), np.where((dz >= z0) & (dz <= z1), 0.0, 1.0))
            hi = np.where(mvz, np.minimum(1.0, np.maximum(sa, sb)), np.where((dz >= z0) & (dz <= z1), 1.0, 0.0))
            ok = hi >= lo
            if not mvz.all():
                ok &= mvz | ((dz >= z0) & (dz <= z1))
            P0 = np.stack([O[:, oth] - A[:, oth], np.zeros(n)], -1)
            Mp = np.stack([M[:, oth], np.zeros(n)], -1)
            ti, to = _round_sweep(P0, Mp, A[:, k], M[:, k], r, lo, hi)
            tin = np.where(ok, np.minimum(tin, ti), tin)
            tout = np.where(ok, np.maximum(tout, to), tout)
    return tin, tout


def _closest_s_many(O, d, A, M, w, seg):
    """_closest_s 对一批射线一起算：射线 O[i] 属于第 seg[i] 段（刀尖 A + s·M，刀轴 w 各段相同）"""
    out = np.full(len(O), np.nan)
    if abs(float(d @ w)) > 1 - 1e-9:
        for s in np.unique(seg):
            sel = seg == s
            pm = M[s] - (M[s] @ w) * w
            den = float(pm @ pm)
            if den < 1e-24:
                continue
            rel = O[sel] - A[s]
            out[sel] = (rel - np.outer(rel @ w, w)) @ pm / den
    else:
        n = np.cross(d, w)
        n /= np.linalg.norm(n)
        for s in np.unique(seg):
            den = float(M[s] @ n)
            if abs(den) < 1e-12:
                continue
            sel = seg == s
            out[sel] = ((O[sel] - A[s]) @ n) / den
    return np.clip(out, 0.0, 1.0)


def _to_refine_many(rid, q, s, f, fbest, mr, hit, tol=1e-5):
    """_to_refine 的多段版：每根射线的刀位间隔数 mr[射线] 各自不同"""
    n = len(fbest)
    on = f == fbest[rid]
    sb = np.zeros(n)
    sb[rid[on]] = s[on]
    g = q >= 0
    Mx = int(mr.max()) + 1
    keys = rid[g] * Mx + q[g]
    o = np.argsort(keys)
    keys, fv = keys[o], f[g][o]

    def look(r, qn):
        t = r * Mx + qn
        i = np.minimum(np.searchsorted(keys, t), len(keys) - 1)
        return np.where((qn >= 0) & (qn <= mr[r]) & (keys[i] == t), fv[i], np.inf)

    gap = np.full(n, np.inf)
    sel = on & g
    if sel.any() and len(keys):
        r, q0, f0 = rid[sel], q[sel], f[sel]
        fm2, fm1, fp1, fp2 = (look(r, q0 + j) for j in (-2, -1, 1, 2))
        with np.errstate(invalid="ignore"):
            right = np.fmin(fm1 - f0, np.maximum(f0 - 2 * fp1 + fp2, 0.0))
            left = np.fmin(fp1 - f0, np.maximum(f0 - 2 * fm1 + fm2, 0.0))
        gp = np.maximum(np.where(q0 < mr[r], right, 0.0), np.where(q0 > 0, left, 0.0))
        np.minimum.at(gap, r, gp)
        pick = gp == gap[r]
        sb[r[pick]] = s[sel][pick]
    need = gap[hit] > tol
    return hit[need], sb[hit[need]]


def _refine_many(f_ray, s0, ds, best, width, sign):
    """_refine 的多段版：括号半宽 ds、空间长度 width 每根射线各自不同，迭代次数也各自按 width 定（与逐段 _refine 相同）"""
    if not len(s0):
        return best
    nit = np.array([max(1, math.ceil(math.log(max(float(x), 1e-4) / 1e-4) / -math.log(_GOLD))) for x in width])
    allr = np.arange(len(s0))

    def F(s, sub):
        ti, to = f_ray(s, sub)
        t = ti if sign > 0 else to
        return np.where(np.isnan(t), 1e12 * (1.0 + np.abs(s - s0[sub])), sign * t)

    lo, hi = np.clip(s0 - ds, 0.0, 1.0), np.clip(s0 + ds, 0.0, 1.0)
    c, e = hi - _GOLD * (hi - lo), lo + _GOLD * (hi - lo)
    fc, fe = F(c, allr), F(e, allr)
    best = np.minimum(best, np.minimum(fc, fe))
    for it in range(int(nit.max())):
        a = np.nonzero(nit > it)[0]
        left = fc[a] < fe[a]
        hi_a = np.where(left, e[a], hi[a])
        lo_a = np.where(left, lo[a], c[a])
        x = np.where(left, hi_a - _GOLD * (hi_a - lo_a), lo_a + _GOLD * (hi_a - lo_a))
        fx = F(x, a)
        best[a] = np.minimum(best[a], fx)
        c_a, e_a = np.where(left, x, e[a]), np.where(left, c[a], x)
        fc_a, fe_a = np.where(left, fx, fe[a]), np.where(left, fc[a], fx)
        hi[a], lo[a], c[a], e[a], fc[a], fe[a] = hi_a, lo_a, c_a, e_a, fc_a, fe_a
    return best


def _to_refine(rid, q, s, f, fbest, m, hit, tol=1e-5):
    """哪些射线要做一维搜索。f：每个 (射线, 刀位) 的值（按最小化），fbest：每根射线的最小值。
    凸函数的真极小在任何一个取样极小点 q* 两边各一个间距之内，那里的下界由旁边两点连成的弦延长给出
    （每一边取左、右两条弦里紧的那条）。下界算不出（邻点没碰到刀具）、最好的只有加的那个刀位、
    或缺口 > tol 的射线要搜。
    返回 (射线下标, 括号中心 s)。"""
    n = len(fbest)
    on = f == fbest[rid]
    sb = np.zeros(n)
    sb[rid[on]] = s[on]
    g = q >= 0
    keys = rid[g] * (m + 1) + q[g]
    o = np.argsort(keys)
    keys, fv = keys[o], f[g][o]

    def look(r, qn):
        t = r * (m + 1) + qn
        i = np.minimum(np.searchsorted(keys, t), len(keys) - 1)
        return np.where((qn >= 0) & (qn <= m) & (keys[i] == t), fv[i], np.inf)

    gap = np.full(n, np.inf)
    sel = on & g
    if sel.any() and len(keys):
        r, q0, f0 = rid[sel], q[sel], f[sel]
        fm2, fm1, fp1, fp2 = (look(r, q0 + j) for j in (-2, -1, 1, 2))
        with np.errstate(invalid="ignore"):
            # [q*, q*+1] 上：左边的弦 (q*−1, q*) 往右延长，或右边的弦 (q*+1, q*+2) 往左延长，取紧的那个
            right = np.fmin(fm1 - f0, np.maximum(f0 - 2 * fp1 + fp2, 0.0))
            left = np.fmin(fp1 - f0, np.maximum(f0 - 2 * fm1 + fm2, 0.0))
        gp = np.maximum(np.where(q0 < m, right, 0.0), np.where(q0 > 0, left, 0.0))
        np.minimum.at(gap, r, gp)
        pick = gp == gap[r]                             # 括号中心取缺口最小的那个取样点
        sb[r[pick]] = s[sel][pick]
    need = gap[hit] > tol
    return hit[need], sb[hit[need]]


def _refine(f_ray, s0, ds, best, width, sign):
    """在 [s0 − ds, s0 + ds]∩[0, 1] 上按黄金分割求 sign·t 的最小值（sign = 1：进入点 t_in；−1：离开点 t_out）。
    s0 处射线碰到刀具；没碰到的 s 记成 1e12·(1 + |s − s0|)，函数仍单峰。best：已知的最好值（取刀位得到的），只会变好。
    width：括号在空间里的长度 mm，迭代到括号缩到 1e-4 mm 为止（极值处函数光滑，值的误差远小于此）。"""
    if not len(s0):
        return best
    n = max(1, math.ceil(math.log(max(width, 1e-4) / 1e-4) / -math.log(_GOLD)))

    def F(s):
        ti, to = f_ray(s)
        t = ti if sign > 0 else to
        val = np.where(np.isnan(t), 1e12 * (1.0 + np.abs(s - s0)), sign * t)
        return val

    lo, hi = np.clip(s0 - ds, 0.0, 1.0), np.clip(s0 + ds, 0.0, 1.0)
    c, e = hi - _GOLD * (hi - lo), lo + _GOLD * (hi - lo)
    fc, fe = F(c), F(e)
    best = np.minimum(best, np.minimum(fc, fe))
    for _ in range(n):
        left = fc < fe                                  # 极小在 [lo, e]
        hi = np.where(left, e, hi)
        lo = np.where(left, lo, c)
        x = np.where(left, hi - _GOLD * (hi - lo), lo + _GOLD * (hi - lo))
        fx = F(x)
        best = np.minimum(best, fx)
        c, e, fc, fe = np.where(left, x, e), np.where(left, c, x), np.where(left, fx, fe), np.where(left, fc, fx)
    return best


def _slerp(a, b, t):
    cosang = float(np.clip(a @ b, -1, 1))
    ang = math.acos(cosang)
    if ang < 1e-9:
        return a.copy()
    return (math.sin((1 - t) * ang) * a + math.sin(t * ang) * b) / math.sin(ang)


# ---------------------------------------------------------------- 比对
def _pt_tri(q, a, b, c):
    """点 q (n,1,3) 到三角形 (a, b, c)（(m,3) 或 (n,m,3)）的距离 (n,m)（Ericson《Real-Time Collision Detection》5.1.5，向量化）"""
    ab, ac = b - a, c - a
    ap, bp, cp = q - a, q - b, q - c
    d1, d2 = (ab * ap).sum(-1), (ac * ap).sum(-1)
    d3, d4 = (ab * bp).sum(-1), (ac * bp).sum(-1)
    d5, d6 = (ab * cp).sum(-1), (ac * cp).sum(-1)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    with np.errstate(divide="ignore", invalid="ignore"):
        den = va + vb + vc
        v = np.where(den != 0, vb / den, 0.0)
        w = np.where(den != 0, vc / den, 0.0)
        closest = a + v[..., None] * ab + w[..., None] * ac       # 面内
        # 边与顶点
        t_ab = np.clip(np.where((d1 - d3) != 0, d1 / (d1 - d3), 0.0), 0, 1)
        t_ac = np.clip(np.where((d2 - d6) != 0, d2 / (d2 - d6), 0.0), 0, 1)
        t_bc = np.clip(np.where(((d4 - d3) + (d5 - d6)) != 0, (d4 - d3) / ((d4 - d3) + (d5 - d6)), 0.0), 0, 1)
    inside = (va >= 0) & (vb >= 0) & (vc >= 0)
    e_ab = a + t_ab[..., None] * ab
    e_ac = a + t_ac[..., None] * ac
    e_bc = b + t_bc[..., None] * (c - b)
    dist = np.minimum.reduce([np.linalg.norm(q - e, axis=-1) for e in (e_ab, e_ac, e_bc)])
    return np.where(inside, np.linalg.norm(q - closest, axis=-1), dist)


def point_triangle_distance(p, tris, chunk=2_000_000):
    """点 (P,3) 到三角形集合 (T,3,3) 的最近距离 (P,)（逐对向量化）"""
    p = np.asarray(p, float)
    out = np.full(len(p), np.inf)
    if not len(tris) or not len(p):
        return out
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    step = max(1, chunk // max(len(tris), 1))
    for i0 in range(0, len(p), step):
        out[i0:i0 + step] = _pt_tri(p[i0:i0 + step, None, :], a, b, c).min(1)
    return out


def _split_long(tris, r0, cap=400_000):
    """三角形沿最长边对半分，直到每个三角形重心到顶点的最远距离 ≤ r0（分出的三角形拼起来还是原来的面，距离不变）。
    三角形总数超过 cap 时 r0 自动放大"""
    tris = np.asarray(tris, float)
    area = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1).sum()
    r0 = max(r0, math.sqrt(4.0 * area / cap))
    done = []
    while len(tris):
        cen = tris.mean(1)
        r = np.linalg.norm(tris - cen[:, None, :], axis=-1).max(1)
        ok = r <= r0
        done.append(tris[ok])
        t = tris[~ok]
        if not len(t):
            break
        L = np.stack([np.linalg.norm(t[:, (i + 1) % 3] - t[:, i], axis=1) for i in range(3)], 1)
        i = L.argmax(1)                                            # 最长边 i → i+1，对顶点 i+2
        n = np.arange(len(t))
        p0, p1, p2 = t[n, i], t[n, (i + 1) % 3], t[n, (i + 2) % 3]
        m = 0.5 * (p0 + p1)
        tris = np.concatenate([np.stack([p0, m, p2], 1), np.stack([m, p1, p2], 1)])
    return np.concatenate(done) if done else np.zeros((0, 3, 3))


def nearest_triangle_distance(p, tris, r0=0.5, k=8, chunk=2_000_000):
    """点 (P,3) 到三角形集合 (T,3,3) 的精确最近距离，局部搜索（ADR-0316；结果与 point_triangle_distance 相同，快得多）。
    三角形先沿最长边对半分到“重心到顶点最远 ≤ r0”（曲面三角化的细长条、大平面的大三角形都分小），按重心建 k-d 树，
    每点算最近 k 个；没算到的三角形距离 ≥ 第 k 个重心距离 − r0，这个下界不小于已得最近距离的点就是精确的；
    其余点（少数）邻居数乘 4 再算，直到都满足（最多算到全部三角形）。"""
    from scipy.spatial import cKDTree

    p = np.asarray(p, float)
    out = np.full(len(p), np.inf)
    if not len(tris) or not len(p):
        return out
    sub = _split_long(tris, r0)
    r0 = float(np.linalg.norm(sub - sub.mean(1)[:, None, :], axis=-1).max())
    tree = cKDTree(sub.mean(1))
    todo = np.arange(len(p))
    while len(todo):
        kk = min(k, len(sub))
        dk, idx = tree.query(p[todo], kk)
        dk, idx = dk.reshape(len(todo), kk), idx.reshape(len(todo), kk)
        step = max(1, chunk // kk)
        for i0 in range(0, len(todo), step):
            sl = slice(i0, i0 + step)
            t = sub[idx[sl]]                                       # (n,k,3,3)
            out[todo[sl]] = _pt_tri(p[todo[sl], None, :], t[:, :, 0], t[:, :, 1], t[:, :, 2]).min(1)
        if kk >= len(sub):
            break
        todo = todo[out[todo] > dk[:, -1] - r0]                    # 下界还不够：这些点多取 4 倍邻居再算
        k *= 4
    return out


def compare(stock: Dexel, part: Dexel, tol=0.01, tris=None, *, carved: bool = False):
    """加工后的毛坯与零件（同一网格）比：毛坯表面上每一点（射线区间端点）到零件表面的距离，
    点在零件里面为负（过切），在外面为正（残留）。距离先按到零件表面采样点（零件的区间端点）的最近距离算——只会偏大，
    不小于到零件表面的真距离（80° 斜面上多留 0.01 能读成 0.058）；给了零件三角网格 tris 时，过切点与最大残留按到三角网格的精确距离重算。
    carved（ADR-0371）：零件先按刻字刀路刻过（part 比 tris 的模型少一些）。这时过切点取“采样读数”与“到模型三角网格的精确距离”的小者——
    点在刻后零件里、模型表面上的点在刻后零件外或表面上，两点连线必穿过刻后零件表面，所以到模型的精确距离也不小于真过切深度，
    小者仍是上界（不会少报过切）；残留不按模型重算（刻槽里的残留到模型表面的距离不是上界）。
    返回 {"over_max": 最深过切 mm, "under_max": 最厚残留 mm, "over": 是否超过 tol, "at": 最深过切的位置, "points": {"p", "dev"}}"""
    if not (np.allclose(stock.lo, part.lo) and stock.h == part.h and (stock.n == part.n).all()):
        raise ValueError("毛坯和零件的 dexel 网格要一样（同 lo、h、大小）")
    pts = surface_deviation(stock, part)
    dev = pts["dev"]
    if tris is not None and len(tris):
        # 过切点的深度按到零件三角网格的精确距离重算（采样点距离误差半格，斜面、锥面擦边的点会被夸大成过切；ADR-0106 Q3b）
        bad = np.nonzero(dev < -tol)[0]
        if len(bad):
            dev = dev.copy()
            exact = point_triangle_distance(pts["p"][bad], np.asarray(tris, float))
            dev[bad] = -np.minimum(exact, -dev[bad]) if carved else -exact
            pts = {**pts, "dev": dev}
        if not carved:
            dev = _exact_leftover(pts["p"], dev, np.asarray(tris, float))
            pts = {**pts, "dev": dev}
    over = float(max(0.0, -dev.min())) if dev.size else 0.0
    under = float(max(0.0, dev.max())) if dev.size else 0.0
    at = pts["p"][int(dev.argmin())].tolist() if over > 0 else None
    return {"over_max": over, "under_max": under, "over": over > tol, "at": at, "points": pts}


def _exact_leftover(p, dev, tris, budget=5e7):
    """残留点（dev > 0）按读数从大到小重算到三角网格的精确距离，直到剩下的读数都不大于已算出的最大值：
    读数不小于真距离，所以这时的最大值就是精确的（ADR-0106 Q2 第 6 步的残留）。
    点数 × 三角形数超过 budget 就停，剩下的保留原读数（偏大的一边）。"""
    pos = np.nonzero(dev > 0)[0]
    if not len(pos) or not len(tris):
        return dev
    dev = dev.copy()
    order = pos[np.argsort(-dev[pos], kind="stable")]
    chunk = max(64, int(2_000_000 // len(tris)))
    best, i = 0.0, 0
    while i < len(order) and dev[order[i]] > best and budget > 0:
        idx = order[i:i + chunk]
        dev[idx] = point_triangle_distance(p[idx], tris)
        best = max(best, float(dev[idx].max()))
        budget -= len(idx) * len(tris)
        i += chunk
    return dev


def surface_deviation(stock: Dexel, part: Dexel):
    """毛坯表面点到零件表面的有符号距离：正 = 残留（毛坯比零件多），负 = 过切。
    里外按点所在的那根射线判断（零件在这根射线上的区间盖住它就在里面）。"""
    from scipy.spatial import cKDTree

    ref = part.surface_points()["p"]
    tree = cKDTree(ref) if len(ref) else None
    P, inside_all = [], []
    for k in range(3):
        u, v = [i for i in range(3) if i != k]
        S, E = stock.S[k], stock.E[k]
        PS, PE = part.S[k], part.E[k]
        for arr in (S, E):
            ii, jj, qq = np.nonzero(~np.isnan(arr))
            t = arr[ii, jj, qq]
            ps, pe = PS[ii, jj], PE[ii, jj]
            with np.errstate(invalid="ignore"):
                inside = ((t[:, None] > ps + 1e-6) & (t[:, None] < pe - 1e-6)).any(1)
            p = np.zeros((len(ii), 3))
            p[:, u], p[:, v], p[:, k] = stock.c[u][ii], stock.c[v][jj], t
            P.append(p)
            inside_all.append(inside)
    p = np.concatenate(P)
    inside = np.concatenate(inside_all)
    dist = tree.query(p)[0] if tree is not None else np.full(len(p), np.inf)
    return {"p": p, "dev": np.where(inside, -dist, dist)}


# ---------------------------------------------------------------- 按程序仿真
def _touch_trim(a, b, h):
    from analysis.cam.probe import touch_trim

    return touch_trim(a, b, h)


def simulate(parsed, stock: Dexel, tools: dict, part: Dexel | None = None, tol=0.01, keep_every=0, on_move=None):
    """按 sim.parse 的走刀在 dexel 毛坯上切（会改 stock）。tools：{刀号: Tool.from_spec 的 spec}；
    走刀可带 "axis"（刀轴，缺省 [0, 0, 1]）与 "axis_b"（走到终点时的刀轴，五轴联动）。
    keep_every > 0 时每隔这么多段存一份毛坯（回放拖时间轴用）。
    返回 {"issues", "moves": [{"i", "line", "volume", "depth"}], "removed", "checkpoints": [(段号, Dexel)], "compare"}"""
    built = {t: Tool.from_spec(s) for t, s in tools.items()}
    issues, out, removed = [], [], 0.0
    checkpoints = [(0, stock.copy())] if keep_every else []
    n_mv = len(parsed["moves"])
    for i, mv in enumerate(parsed["moves"]):
        _PG.tick(i, n_mv)                            # 进度、中断（ADR-0235）
        if on_move is not None:
            on_move(i, mv, stock)
        tl = built.get(mv["tool"])
        if tl is None or mv.get("home"):
            out.append({"i": i, "line": mv["line"], "volume": 0.0, "depth": 0.0})
            continue
        probe = bool((tools.get(mv["tool"]) or {}).get("probe"))     # 测头（ADR-0245）：碰到材料就报错；碰面那一段停在碰面前两个网格
        b_ = _touch_trim(mv["a"], mv["b"], 2 * stock.h) if probe and mv.get("touch") else mv["b"]
        r = stock.cut(tl, mv["a"], b_, w=mv.get("axis", (0, 0, 1)), w_end=mv.get("axis_b"))
        removed += r["volume"]
        out.append({"i": i, "line": mv["line"], **r})
        if probe and r["volume"] > (stock.h ** 3):
            issues.append({"line": mv["line"], "level": "error",
                           "text": f"测头碰到工件：碰掉 {r['volume']:.1f} mm³（测针只能碰被测面，要测的特征还没加工出来或测量位置不对）"})
        elif r["volume"] > (stock.h ** 3) and mv["t"] == "rapid":
            issues.append({"line": mv["line"], "level": "error",
                           "text": f"快移撞到工件：切掉 {r['volume']:.1f} mm³（快移不能切削）"})
        if keep_every and (i + 1) % keep_every == 0:
            checkpoints.append((i + 1, stock.copy()))
    res = {"issues": issues, "moves": out, "removed": removed, "checkpoints": checkpoints}
    if part is not None:
        c = compare(stock, part, tol)
        res["compare"] = c
        if c["over"]:
            x, y, z = c["at"]
            issues.append({"line": None, "level": "error",
                           "text": f"过切：最多切进零件 {c['over_max']:.3f} mm，在 X{x:.2f} Y{y:.2f} Z{z:.2f} 附近（三维比对，误差半个网格）"})
    return res

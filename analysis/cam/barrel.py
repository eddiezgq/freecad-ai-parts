"""圆弧段刀具（桶形刀，ADR-0259，对标清单 C9）：刀刃外形、刀位、法曲率与残留高度。

刀尖为原点，r 为离刀轴的距离，z 为离刀尖的高度，φ 为刀刃外法向与刀轴向下方向的夹角（刀尖处 0，圆柱侧面 90°）。
刀刃是几段相切的圆弧 Arc(a, c, ρ, φ_lo, φ_hi)：r = a + ρ·sin φ，z = c − ρ·cos φ；最上面一段之上是半径 d/2 的圆柱。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

FORMS = ("tapered", "tangent", "lens")
SAG = 0.001          # 圆弧分成截圆锥的弦高（mm）：弦在圆弧里面，仿真只会少切


class BarrelError(ValueError):
    pass


@dataclass(frozen=True)
class Arc:
    a: float
    c: float
    rho: float
    lo: float
    hi: float

    def point(self, phi):
        return self.a + self.rho * np.sin(phi), self.c - self.rho * np.cos(phi)


@dataclass(frozen=True)
class Barrel:
    form: str
    R: float                 # d/2
    rt: float                # 刀尖球半径（锥形桶、切线形）/ 外缘圆角半径（透镜形）
    Rs: float                # 大圆弧半径
    L: float                 # 刃长
    arcs: tuple
    seg: int                 # 大圆弧在 arcs 里的下标

    @property
    def segment(self) -> Arc:
        return self.arcs[self.seg]

    @property
    def phi_max(self) -> float:
        return self.arcs[-1].hi

    def cut_hi(self, a: Arc) -> float:
        """这段圆弧在刃长以内的最大 φ（刃长以上是刀杆，不切削）"""
        if a.c - a.rho * math.cos(a.hi) <= self.L + 1e-9:
            return a.hi
        cz = (a.c - self.L) / a.rho                    # z = c − ρ cos φ = L
        return max(a.lo, math.acos(min(1.0, max(-1.0, cz))))

    def auto_phi(self) -> float:
        """自动刀轴时让接触点落在大圆弧（刃长以内那段）中点"""
        s = self.segment
        return 0.5 * (s.lo + self.cut_hi(s))

    def arc_at(self, phi: float, tol: float = 1e-9) -> Arc | None:
        """接触角 φ 落在哪段刀刃上（刃长以上不算）"""
        for a in self.arcs:
            if a.lo - tol <= phi <= self.cut_hi(a) + tol:
                return a
        return None

    def lower(self, r):
        """离刀轴 r 处刀刃比刀尖高多少（r ≤ R；r > R 返回 +inf）"""
        r = np.asarray(r, float)
        z = np.full(r.shape, np.inf)
        for a in self.arcs:
            r0, _ = a.point(a.lo)
            r1, _ = a.point(a.hi)
            m = (r >= r0 - 1e-12) & (r <= r1 + 1e-12) & ~np.isfinite(z)
            if m.any():
                s = np.clip((r[m] - a.a) / a.rho, -1.0, 1.0)
                z[m] = a.c - a.rho * np.sqrt(1.0 - s * s)       # φ ≤ 90°：cos φ ≥ 0
        return z

    def frusta(self) -> tuple[list, tuple | None]:
        """dexel 刀具：截圆锥 [(z0, z1, r0, r1)] 和刀尖精确球（锥形桶、切线形）"""
        fr, sphere = [], None
        arcs = list(self.arcs)
        if self.form in ("tapered", "tangent"):
            t = arcs.pop(0)
            sphere = (t.c, t.rho)
        for a in arcs:
            span = a.hi - a.lo
            if span <= 0:
                continue
            dphi = 2.0 * math.acos(max(-1.0, 1.0 - SAG / a.rho)) if a.rho > SAG else span
            n = max(1, min(256, math.ceil(span / max(dphi, 1e-9))))
            ph = np.linspace(a.lo, a.hi, n + 1)
            r, z = a.point(ph)
            for i in range(n):
                if z[i + 1] > z[i] + 1e-12:
                    fr.append((float(z[i]), float(z[i + 1]), float(r[i]), float(r[i + 1])))
        top = self.arcs[-1].point(self.arcs[-1].hi)[1]
        fr.append((float(top), float(max(self.L, top + 1e-6)), self.R, self.R))
        return fr, sphere


def make(form: str, d: float, rt: float, Rs: float, taper_deg: float | None = None, L: float | None = None) -> Barrel:
    """按刀具样本的几个数建刀刃外形（ADR-0259 第 2 条），形状不成立报 BarrelError"""
    if form not in FORMS:
        raise BarrelError(f"圆弧段刀具形状 {form!r} 不认识（只认 {'、'.join(FORMS)}）")
    R, rt, Rs = float(d) / 2, float(rt), float(Rs)
    L = float(L) if L else 3 * float(d)
    if not (0 < rt < R < Rs):
        raise BarrelError(f"圆弧段刀具要 0 < 小圆弧半径 {rt:g} < 刀径一半 {R:g} < 大圆弧半径 {Rs:g}")
    hp = math.pi / 2
    if form in ("tapered", "tangent"):
        if form == "tapered":
            if taper_deg is None or not 0 < float(taper_deg) < 90:
                raise BarrelError("锥形桶要写锥角（0 ~ 90°）")
            p1 = hp - math.radians(float(taper_deg))
        else:
            p1 = math.asin((Rs - R) / (Rs - rt))
        a = (rt - Rs) * math.sin(p1)
        c = rt + (Rs - rt) * math.cos(p1)
        s2 = (R - a) / Rs
        if s2 > 1 + 1e-12:
            raise BarrelError(f"大圆弧 R{Rs:g} 够不着刀径 Ø{d:g}（最粗只到 Ø{2 * (a + Rs):.3f}），锥角或大圆弧半径不对")
        p2 = math.asin(min(1.0, s2))
        if p2 <= p1 + 1e-9:
            raise BarrelError(f"刀尖球与大圆弧相接处已经比刀径 Ø{d:g} 粗，锥角太小或刀尖球太大")
        arcs = (Arc(0.0, rt, rt, 0.0, p1), Arc(a, c, Rs, p1, p2))
        return Barrel(form, R, rt, Rs, L, arcs, 1)
    p1 = math.asin((R - rt) / (Rs - rt))
    arcs = (Arc(0.0, Rs, Rs, 0.0, p1), Arc(R - rt, Rs - (Rs - rt) * math.cos(p1), rt, p1, hp))
    return Barrel("lens", R, rt, Rs, L, arcs, 0)


def from_tool(t: dict) -> Barrel:
    """cam-tool/1 的 barrel_endmill → Barrel"""
    return make(t["barrel_form"], t["diameter_mm"], t["corner_radius_mm"], t["segment_radius_mm"], t.get("barrel_taper_deg"),
                t.get("flute_length_mm"))


def from_spec(sp: dict) -> Barrel:
    """中间格式程序里的刀（sim_tool）→ Barrel"""
    return make(sp["form"], sp["d"], sp["corner_r"], sp["seg_r"], sp.get("taper"), sp.get("L"))


def _unit(v):
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-15:
        raise BarrelError("零向量")
    return v / n


def contact_tip(b: Barrel, p, n, w, tol_deg: float = 1e-6):
    """接触点 p、曲面法向 n（指向刀具一侧）、刀轴 w → 刀尖（ADR-0259 第 3 条）；接触点不在刀刃上返回 None"""
    n, w = _unit(n), _unit(w)
    cphi = float(np.clip(np.dot(n, w), -1.0, 1.0))
    phi = math.acos(cphi)
    arc = b.arc_at(phi, math.radians(tol_deg))
    if arc is None:
        return None
    e = n - cphi * w
    ne = float(np.linalg.norm(e))
    if ne < 1e-12:
        if abs(arc.a) > 1e-12:
            return None
        e = np.zeros(3)
    else:
        e = e / ne
    return np.asarray(p, float) + (arc.a + arc.rho * math.sin(phi)) * e - (arc.c - arc.rho * math.cos(phi)) * w


def side_radius(b: Barrel, n, w, s) -> float:
    """刀刃在方向 s（切平面里，一般是行距方向）上的法曲率半径：Euler 1/R_e = cos²θ/ρ + sin²θ·sin φ/(a + ρ sin φ)，
    θ 为 s 与接触点子午线方向的夹角"""
    n, w, s = _unit(n), _unit(w), _unit(s)
    cphi = float(np.clip(np.dot(n, w), -1.0, 1.0))
    phi = math.acos(cphi)
    arc = b.arc_at(phi, 1e-6)
    if arc is None:
        raise BarrelError("接触点不在刀刃上")
    e = n - cphi * w
    ne = float(np.linalg.norm(e))
    if ne < 1e-12:                               # 刀尖正下方：只有中心在刀轴上的圆弧，各方向都是 ρ
        return arc.rho
    e = e / ne
    mer = _unit(-math.cos(phi) * e + math.sin(phi) * w)   # 子午线切向（刀刃外形沿 φ 增大的方向）
    c = float(np.dot(s, mer))
    k1 = 1.0 / arc.rho
    r = arc.a + arc.rho * math.sin(phi)
    k2 = math.sin(phi) / r if r > 1e-12 else k1
    k = c * c * k1 + (1.0 - c * c) * k2
    return math.inf if k <= 0 else 1.0 / k


def scallop(radius: float, step: float) -> float:
    """平面上半径 radius 的刀刃、行距 step 的残留高度"""
    if radius == math.inf:
        return 0.0
    h = step / 2
    if h >= radius:
        return radius
    return radius - math.sqrt(radius * radius - h * h)


def axis(b: Barrel, n, f, lead_dir=None, phi: float | None = None) -> np.ndarray:
    """自动刀轴（ADR-0259 第 4 条）：锥形桶、切线形往走刀方向的侧面倒 φ（缺省 φ* = 大圆弧中点），取刀轴更朝上的一侧；透镜形往走刀方向前倾 φ*"""
    from analysis.cam import fiveaxis as FA

    phi = math.degrees(b.auto_phi() if phi is None else phi)
    if b.form == "lens":
        return FA.tilt_axis(n, f if lead_dir is None else lead_dir, phi, 0.0)
    a = FA.tilt_axis(n, f, 0.0, phi)
    c = FA.tilt_axis(n, f, 0.0, -phi)
    return a if a[2] >= c[2] - 1e-12 else c


def floor_phi(b: Barrel, p, n, f, z_floor: float) -> float | None:
    """锥形桶、切线形靠近壁底时接触点沿大圆弧往下移（ADR-0259 实现补记）：在大圆弧 [φ₁, φ*] 里取最大的 φ，使刀尖不低于 z_floor；
    φ₁ 也不行返回 None（壁根留给清根）"""
    def tz(ph):
        return float(contact_tip(b, p, n, axis(b, n, f, phi=ph), tol_deg=1e-3)[2])

    hi, lo = b.auto_phi(), b.segment.lo
    if tz(hi) >= z_floor:
        return hi
    if tz(lo) < z_floor:
        return None
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if tz(mid) >= z_floor else (lo, mid)
    return lo

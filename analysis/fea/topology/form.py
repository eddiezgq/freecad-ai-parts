"""制造约束（细则-F21 第四节之三）：对称、等截面、单面或两面可加工。

三处用到：优化时（tie 绑格子、shade 传密度）、变回实体时（enforce 再强制一遍）、最后在实体外形上量（violation）。
"""

from __future__ import annotations

import numpy as np

AXES = {"x": 0, "y": 1, "z": 2}
SOFT_MAX = 20                        # “刀具这一侧最大的密度”的光滑近似（p 范数）
SOFT_MIN = 8                         # 两个方向取“够得着”的光滑最小值


class FormInvalid(ValueError):
    pass


def _flip(a, ax, twice):
    """关于 i ↦ twice − 1 − i 的镜像（格号）；落到外面的给 0"""
    n = a.shape[ax]
    j = twice - 1 - np.arange(n)
    ok = (j >= 0) & (j < n)
    out = np.zeros_like(a)
    src, dst = [slice(None)] * 3, [slice(None)] * 3
    src[ax], dst[ax] = j[ok], np.flatnonzero(ok)
    out[tuple(dst)] = a[tuple(src)]
    return out


class Form:
    def __init__(self, spec: dict | None, active, size, origin, bbox):
        spec = spec or {}
        self.active, self.any = active, bool(spec)
        self.mirrors, self.along, self.access = [], None, []
        for s in spec.get("symmetry") or []:
            ax = AXES[s["normal"]]
            at = s.get("at_mm", (bbox[ax] + bbox[ax + 3]) / 2)
            twice = 2 * (at - origin[ax]) / size[ax]
            if abs(twice - round(twice)) > 0.02:
                raise FormInvalid(f"对称面 {s['normal']} = {at:g} mm 不在格线上：不写坐标（取中间），或改格子边长 {size[ax]:.4g} mm 的整半数")
            twice = round(twice)
            off = float((active ^ _flip(active, ax, twice)).sum() / active.sum())
            if off > 0.02:
                raise FormInvalid(f"零件本身不对称于 {s['normal']} = {at:g} mm（{off:.0%} 的地方对不上），不能要求对称")
            if any(m[0] == ax for m in self.mirrors):
                raise FormInvalid(f"同一个方向 {s['normal']} 写了两个对称面")
            self.mirrors.append((ax, twice))
        if spec.get("uniform_along"):
            self.along = AXES[spec["uniform_along"]]
        for d in spec.get("access") or []:
            self.access.append((AXES[d[1]], d[0] == "+"))
        if len(self.access) == 2 and (self.access[0][0] != self.access[1][0] or self.access[0][1] == self.access[1][1]):
            raise FormInvalid("两个加工方向要是相反的一对，例如 +z 和 -z")

    # ---- 优化时
    def widen(self, keep):
        """保留区补到满足约束：对称的另一半、整列"""
        for ax, tw in self.mirrors:
            keep = keep | (_flip(keep, ax, tw) & self.active)
        if self.along is not None:
            keep = np.broadcast_to(keep.any(self.along, keepdims=True), keep.shape) & self.active
        return keep

    def tie(self, a):
        """同一组格子取平均"""
        for ax, tw in self.mirrors:
            w = self.active.astype(float)
            a = (a * w + _flip(a * w, ax, tw)) / np.maximum(w + _flip(w, ax, tw), 1) * w
        if self.along is not None:
            n = np.maximum(self.active.sum(self.along, keepdims=True), 1)
            a = np.where(self.active, (a * self.active).sum(self.along, keepdims=True) / n, 0.0)
        return a

    def _sum(self, a, ax, plus, back=False):
        """从刀具一侧往里累加（plus：刀具从正方向来）。back：转置"""
        b = np.flip(a, ax) if plus != back else a
        b = np.cumsum(b, ax)
        return np.flip(b, ax) if plus != back else b

    def shade(self, t):
        """密度 → 考虑刀具够不够得着之后的密度；同时返回反传用的中间量"""
        if not self.access:
            return t, None
        # 取最大，不取和：和会把几层半密度加成实心，长出比最小壁厚薄得多的底板（12-28 界面验收时最薄 1.9 mm，要求 10）
        t = np.maximum(t, 0.0)
        s = [np.maximum(self._sum(t ** SOFT_MAX, ax, plus), 1e-300) ** (1 / SOFT_MAX) for ax, plus in self.access]
        up = t ** (SOFT_MAX - 1)
        ds = [(v ** (1 - SOFT_MAX), up) for v in s]
        if len(s) == 1:
            return np.minimum(s[0], 1.0), [(ds[0][0] * (s[0] < 1.0), up)]
        e = [np.maximum(v, 1e-9) for v in s]
        m = (e[0] ** -SOFT_MIN + e[1] ** -SOFT_MIN) ** (-1 / SOFT_MIN)
        m = m * 2 ** (1 / SOFT_MIN)                               # 两边相等时取原值
        dm = [2 ** (1 / SOFT_MIN) * (m / 2 ** (1 / SOFT_MIN) / v) ** (SOFT_MIN + 1) for v in e]
        return np.minimum(m, 1.0), [(a * b * (m < 1.0), up) for (a, up), b in zip(ds, dm)]

    def shade_back(self, g, inner):
        if inner is None:
            return g
        return sum(self._sum(g * d, ax, plus, back=True) * up for (ax, plus), (d, up) in zip(self.access, inner))

    def beyond(self, pad):
        """零件外面、沿加工方向挡在远端的格子（四周各多 pad 格）：过滤时按空的算，贴着外壁的底板才不会比最小壁厚薄。没有加工方向就全是 False"""
        a = np.pad(self.active, [(k, k) for k in pad])
        out = np.zeros_like(a)
        for ax, plus in self.access:
            b = a if plus else np.flip(a, ax)                      # 刀具从正方向来，远端在小号一侧
            far = ~np.logical_or.accumulate(b, ax) & b.any(ax, keepdims=True)
            out |= far if plus else np.flip(far, ax)
        return out

    # ---- 变回实体时
    def enforce(self, v, pad):
        """在延伸过的场上再强制一遍（格号比零件的多 pad）"""
        for ax, tw in self.mirrors:
            w = _flip(v, ax, tw + 2 * pad)
            j = tw + 2 * pad - 1 - np.arange(v.shape[ax])
            ok = ((j >= 0) & (j < v.shape[ax])).reshape([-1 if d == ax else 1 for d in range(3)])
            v = np.where(ok, (v + w) / 2, v)
        if self.along is not None:
            inner = [slice(None)] * 3
            inner[self.along] = slice(pad, -pad)
            v = np.broadcast_to(v[tuple(inner)].mean(self.along, keepdims=True), v.shape).copy()
        if self.access:
            top = []
            for ax, plus in self.access:
                b = np.flip(v, ax) if plus else v
                b = np.maximum.accumulate(b, ax)
                top.append(np.flip(b, ax) if plus else b)
            v = np.minimum.reduce(top)
        return v

    # ---- 在实体外形上量
    def violation(self, on, whole, factor: int) -> list[tuple[str, float]]:
        """on 实体、whole 原零件（格子比优化用的细 factor 倍）。返回 [(说明, 比例)]"""
        out = []
        for ax, tw in self.mirrors:
            both = whole & _flip(whole, ax, tw * factor)
            out.append((f"关于 {'xyz'[ax]} 不对称的材料", float(((on ^ _flip(on, ax, tw * factor)) & both).sum() / 2 / max(on.sum(), 1))))
        if self.along is not None:
            part = np.where(whole, on, False).sum(self.along, keepdims=True) / np.maximum(whole.sum(self.along, keepdims=True), 1)
            odd = whole & (on != (part >= 0.5))
            out.append(("截面不一致的材料", float(odd.sum() / max(on.sum(), 1))))
        if self.access:
            blocked = np.ones_like(on)
            for ax, plus in self.access:
                b = np.flip(on, ax) if plus else on
                b = np.logical_or.accumulate(b, ax)
                blocked &= np.flip(b, ax) if plus else b
            gone = whole & ~on
            out.append(("刀具够不着的空处", float((gone & blocked).sum() / max(gone.sum(), 1))))
        return out

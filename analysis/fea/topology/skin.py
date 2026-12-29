"""优化出的光滑场 → 几百张处处相切的光滑曲面 → 与原零件求交成实体（细则-F22，ADR-0362）。

等值面取成三角面 → 四边形网格（Instant Meshes，BSD，可选依赖）→ 每个四边形一张曲面（patches）→ 缝合、求交、写 STEP。
没过核查就不用它，留小平面实体。
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from analysis.fea import trust
from analysis.fea.topology import patches, smooth, solid

EDGE_SHARE = 0.5                     # 四边形边长 ÷ 最小壁厚
FINER = (1.0, 0.85, 1.15, 0.72, 0.6)  # 没过就换个疏密再来：碎片多半换个位置就没了
BEYOND = 4.0                         # 曲面伸出零件几格再收口：收口处是尖棱，离零件太近会把零件上的曲面带皱
CLEAR = 0.25                         # 四边形的角离零件平面至少几个边长：否则求交切出零点零几毫米的碎片，网格划不动
DEVIATE_99, DEVIATE_MAX = 0.10, 0.25  # 与优化形状的偏差 ÷ 最小壁厚
FOLD_MAX = 1.0                       # 相邻曲面折角的上限（度）
VOLUME_TOL = 0.02                    # 与小平面版的体积差
RELAX = 5                            # 拟合前把四边形抹匀几遍：压扁的四边形会让曲面打结。太多遍（40）尖角处反而挤在一起
RADIUS_MIN = 0.08                    # 曲面最尖处的曲率半径 ÷ 最小壁厚
EDGE_MIN = 0.05                      # 最短的棱 ÷ 四边形边长


class SkinFailed(ValueError):
    pass


def available() -> bool:
    try:
        import pynanoinstantmeshes  # noqa: F401
    except ImportError:
        return False
    return True


def _drop_doublets(q: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """只连两条棱的点：两个四边形夹着它、共用两条棱，合成一个"""
    f = [list(r) for r in np.asarray(f, int).tolist()]
    while True:
        at: dict = {}
        for i, r in enumerate(f):
            for a in r:
                at.setdefault(a, []).append(i)
        two = next((a for a, w in at.items() if len(w) == 2), None)
        if two is None:
            break
        i, j = at[two]
        r, s = f[i], f[j]
        k, m = r.index(two), s.index(two)
        if r[(k + 1) % 4] != s[(m + 3) % 4] or r[(k + 3) % 4] != s[(m + 1) % 4] or r[(k + 2) % 4] == s[(m + 2) % 4]:
            raise SkinFailed("四边形网格在一处叠在一起")
        r[k] = s[(m + 2) % 4]
        f.pop(j)
    used = np.unique(f)
    back = np.full(len(q), -1)
    back[used] = np.arange(len(used))
    return np.asarray(q, float)[used], back[np.array(f)]


def quads(p: np.ndarray, t: np.ndarray, edge: float) -> tuple[np.ndarray, np.ndarray]:
    """三角面 → 纯四边形网格，边长约 edge"""
    import pynanoinstantmeshes as im

    x = p[t]
    area = float(np.linalg.norm(np.cross(x[:, 1] - x[:, 0], x[:, 2] - x[:, 0]), axis=1).sum() / 2)
    q, f = im.remesh(p.astype(np.float32), t.astype(np.uint32), -1, face_count=max(24, round(area / edge**2 / 4)), creaseAngle=0, smooth_iter=2, deterministic=True)
    return _drop_doublets(q, f)


class Shape:
    """光滑场和它在零件外 BEYOND 格收口的样子"""

    def __init__(self, field: smooth.Field, bbox):
        self.field, self.lo, self.hi = field, np.array(bbox[:3], float), np.array(bbox[3:], float)
        at = [field.base[k] + field.step[k] * np.arange(field.v.shape[k]) for k in range(3)]
        out = [np.maximum(self.lo[k] - at[k], at[k] - self.hi[k]) / field.step[k] for k in range(3)]
        far = np.maximum(np.maximum(out[0][:, None, None], out[1][None, :, None]), out[2][None, None, :])
        room = min((min(self.lo[k] - at[k][0], at[k][-1] - self.hi[k]) / field.step[k]) for k in range(3))
        self.beyond = min(BEYOND, room - 0.6)                      # 最外一层总要清零，表面才封得上
        v = np.where(far > self.beyond, 0.0, field.v)
        self.closed = smooth.Field(v, field.base, field.step, field.iso)

    def triangles(self):
        p, t = solid.surface(self.closed.v, self.field.iso)
        return self.pull(p * self.field.step + self.field.base), t

    def pull(self, x):
        m = (self.beyond - 1.2) * self.field.step
        near = ((x > self.lo - m) & (x < self.hi + m)).all(1)      # 收口附近按收口后的场拉，其余按原来的场
        y = x.copy()
        for on, f in ((near, self.field), (~near, self.closed)):
            if on.any():
                y[on] = f.pull(x[on])
        return y


def _relax(shape: Shape, x: np.ndarray, f: np.ndarray, times: int = RELAX) -> np.ndarray:
    """四边形的角沿曲面往周围形心的平均走：大小、夹角变匀"""
    n = np.bincount(f.ravel(), minlength=len(x))[:, None]
    for _ in range(times):
        g = np.zeros_like(x)
        for k in range(4):
            np.add.at(g, f[:, k], x[f].mean(1))
        d = g / n - x
        m = shape.closed.off(x)[1]
        x = shape.pull(x + 0.6 * (d - np.einsum("ij,ij->i", d, m)[:, None] * m))
    return x


def _clear(shape: Shape, x: np.ndarray, planes, gap: float, edge: float) -> np.ndarray:
    """四边形的角离零件的平面太近：沿曲面挪开，让平面从四边形中间切过去"""
    x = x.copy()
    for _ in range(4):
        moved = False
        for n, c, lo, hi in planes:
            d = x @ n - c
            on = (np.abs(d) < gap) & (x > lo - edge).all(1) & (x < hi + edge).all(1)
            if not on.any():
                continue
            m = shape.field.off(x[on])[1]
            along = n - (m @ n)[:, None] * m
            size = np.linalg.norm(along, axis=1)
            ok = size > 0.35                                       # 曲面几乎与平面平行：挪不开
            if ok.any():
                w = np.nonzero(on)[0][ok]
                s = np.where(d[w] >= 0, 1, -1) * 1.05 * gap - d[w]
                x[w] += (s / size[ok] ** 2)[:, None] * along[ok]
                moved = True
        x = shape.pull(x)
        if not moved:
            break
    return x


def nets(q: np.ndarray, f: np.ndarray, target: np.ndarray) -> tuple[patches.Quads, list[np.ndarray]]:
    Q = patches.Quads(f, len(q))
    B = patches.cubic(Q, patches.fit(Q, target))
    out = list(B)
    for i, x in zip(*patches.tangent(Q, B)):
        out[i] = x
    return Q, out


def sample(net: list[np.ndarray], n: int = 7) -> tuple[np.ndarray, np.ndarray]:
    """曲面片取点连成三角面（量壁厚、倒扣、偏差用）"""
    u, v = (a.ravel() for a in np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n), indexing="ij"))
    cell = np.array([(i * n + j, (i + 1) * n + j, (i + 1) * n + j + 1, i * n + j + 1) for i in range(n - 1) for j in range(n - 1)])
    tri = np.concatenate([cell[:, [0, 1, 2]], cell[:, [0, 2, 3]]])
    p = np.empty((len(net), n * n, 3))
    for d in {len(x) for x in net}:
        w = [i for i, x in enumerate(net) if len(x) == d]
        p[w] = patches.value(np.stack([net[i] for i in w]), u, v)[0]
    return p.reshape(-1, 3), (tri[None] + (np.arange(len(net)) * n * n)[:, None, None]).reshape(-1, 3)


def _attempt(model: dict, shape: Shape, p, t, edge: float, min_size: float, out: Path) -> dict:
    q, f = quads(p, t, edge)
    planes = [(np.array(g["normal"], float), float(np.dot(g["normal"], g["center"])), np.array(g["bbox"][:3], float), np.array(g["bbox"][3:], float))
              for g in (model.get("faces") or {}).values() if g["kind"] == "plane"]
    Q, net = nets(q, f, _clear(shape, _relax(shape, shape.pull(q), f), planes, CLEAR * edge, edge))
    ang, at = patches.folds(Q, net)
    if ang.max() > FOLD_MAX:
        x = at[int(ang.argmax())]
        raise SkinFailed(f"相邻曲面折了 {ang.max():.1f}°，在 ({x[0]:.1f}, {x[1]:.1f}, {x[2]:.1f})")
    lo, hi = shape.lo, shape.hi
    tight = math.inf
    for d in {len(x) for x in net}:
        r, x = patches.sharpest(np.stack([y for y in net if len(y) == d]))
        r = r[((x > lo) & (x < hi)).all(1)]
        tight = min(tight, float(r.min(initial=math.inf)))
    if tight < RADIUS_MIN * min_size:
        raise SkinFailed(f"曲面有一处太尖，曲率半径只有 {tight:.3f} mm")
    sp, st = sample(net)
    on = ((sp > lo) & (sp < hi)).all(1)
    dev, _n = shape.field.off(sp[on])
    d99, dmax = float(np.quantile(dev, 0.99)), float(dev.max())
    if d99 > DEVIATE_99 * min_size or dmax > DEVIATE_MAX * min_size:
        raise SkinFailed(f"与优化形状差得太多：99 % 的点在 {d99:.2f} mm 以内，最大 {dmax:.2f} mm")
    w = solid.write_step(model, None, None, out, net=net)
    if w["shortest_mm"] < EDGE_MIN * edge:
        raise SkinFailed(f"求交切出了碎片，最短的棱只有 {w['shortest_mm']:.3f} mm")
    return {**w, "patches": len(net), "edge_mm": round(edge, 2), "deviation_99_mm": round(d99, 3), "deviation_max_mm": round(dmax, 3),
            "radius_min_mm": round(tight, 2), "fold_max_deg": round(float(ang.max()), 4), "surface": (sp, st)}


def build(model: dict, field: smooth.Field, min_size: float, out, watch=None) -> dict:
    """光滑实体写到 out。返回 write_step 的结果加上偏差、折角、取样三角面；几种疏密都不行就抛 SkinFailed（带最后一次的原因）"""
    if not available():
        raise SkinFailed("没有装四边形网格程序（pynanoinstantmeshes）")
    shape = Shape(field, model["bbox"])
    p, t = shape.triangles()
    why = []
    for k, s in enumerate(FINER):
        if watch is not None and watch(k) is False:
            break
        try:
            return _attempt(model, shape, p, t, EDGE_SHARE * s * min_size, min_size, Path(out))
        except (SkinFailed, patches.PatchFailed, solid.SolidFailed) as e:
            why.append(str(e))
        except Exception as e:  # noqa: BLE001 — 几何内核的错误五花八门：记下原因，换个疏密再来
            why.append(f"几何内核出错：{str(e)[:120]}")
    raise SkinFailed(why[-1] if why else "停了")


def checks(model: dict, got: dict, facet_mm3: float, min_size: float, thick_share: float, form_tol: float) -> list[dict]:
    """光滑实体自己的核查（复核另做）"""
    return [trust.item("实体", trust.PASS if got["solids"] == 1 else trust.FAIL, f"{got['facets']} 张曲面，共 {got['solids']} 块", "用小平面版"),
             trust.item("与优化形状的偏差", trust.PASS, f"99 % 的点在 {got['deviation_99_mm']:.2f} mm 以内，最大 {got['deviation_max_mm']:.2f} mm"),
             trust.item("光滑", trust.PASS, f"相邻曲面处处相切（最大折角 {got['fold_max_deg']:.2g}°）"),
            *common_checks(model, got["volume_mm3"], got["surface"], facet_mm3, min_size, thick_share, form_tol)]


def common_checks(model: dict, volume_mm3: float, surface, facet_mm3: float, min_size: float, thick_share: float, form_tol: float) -> list[dict]:
    """换了模型之后重新量一遍的：体积、壁厚、制造约束"""
    off = volume_mm3 / facet_mm3 - 1
    items = [trust.item("体积", trust.PASS if abs(off) <= VOLUME_TOL else trust.FAIL, f"与小平面版差 {off * 100:+.2f} %（限 {VOLUME_TOL * 100:.0f} %）", "用小平面版")]
    p, t = surface
    thick = solid.thickness(model, p, t)
    items.append(trust.item("最小壁厚", trust.PASS if thick >= thick_share * min_size else trust.UNKNOWN,
                            f"最薄处约 {thick:.1f} mm（要求 {min_size:g} mm，限 {thick_share * 100:.0f} %）；原零件自己的薄壁、保留区不算" if math.isfinite(thick)
                            else "没有新做出来的薄壁", "把最小壁厚调大一些再算"))
    if model.get("form") is not None and model["form"].any:
        worst = max(solid.form_violation(model, p, t), key=lambda v: v[1])
        items.append(trust.item("制造约束", trust.PASS if worst[1] <= form_tol else trust.UNKNOWN,
                                f"{worst[0]}占 {worst[1] * 100:.1f} %（限 {form_tol * 100:.0f} %）", "把最小壁厚调小（格子变细）再算"))
    return items

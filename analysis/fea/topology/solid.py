"""密度 → 实体。

先把密度往零件外面延伸几格，再取等值面、光顺，最后与原零件求交：外表面、安装面、孔都是原来的精确几何，只有去掉材料的地方是小平面。
等值面用“每格一个点”的办法取（表面网），每个面片都在两格之间，封闭；一条棱上接了四个面片的地方（两块只靠一条棱相连）先填实。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import scipy.sparse as sp
from scipy.ndimage import (
    binary_dilation,
    distance_transform_edt,
    gaussian_filter,
    label,
    map_coordinates,
    maximum_filter,
)

EXTEND = 5                           # 往零件外延伸几格（要盖得住抹匀的范围）
OUTSIDE = 1                          # 做表面时零件外只留几格：外面的小平面求交后都扔掉，原来占三分之二，求交要五分钟
MAX_FACETS = 13000                   # 三角面太多时布尔运算很慢：超过就把场取稀一些
CHIP_SHARE = 0.01


class SolidFailed(RuntimeError):
    pass


def largest_piece(model: dict, rho: np.ndarray, iso: float = 0.5):
    """留下与约束面相连的那一块。返回（清理后的密度, {pieces, removed_ratio, loads_connected}）"""
    on = (rho >= iso) & model["active"]
    lab, m = label(on)                                            # 面相邻才算连着
    keep = lab[model["keep"] & on]
    if not keep.size:
        raise SolidFailed("没有留下材料")
    main = int(np.bincount(keep).argmax())
    joined = bool((keep == main).all())
    out = np.where(on & (lab != main), 0.0, rho)
    return out, {"pieces": int(m), "removed_ratio": float((on & (lab != main)).sum() / on.sum()), "keep_connected": joined}


def drop_thin(model: dict, rho: np.ndarray, width: float, iso: float = 0.5, mend: bool = False):
    """去掉比 width 薄的筋、杆：直径 width 的球滚不到的格子清空（保留区不动）。过滤只能让大多数地方够厚，保证不了每一处。
    mend：两头都连着的细杆补厚，不去掉（按安全系数找最轻时用：去掉就断，细则-F23）。返回（密度, 去掉的材料占比）"""
    v, pad = _extend(model, rho)
    h = model["size"]
    on = v >= iso
    reach = _rolls(on, width, h)
    cut = tuple(slice(pad, -pad) for _ in range(3))
    gone = (on & ~reach)[cut] & model["active"] & ~model["keep"]
    total = float((on[cut] & model["active"]).sum())
    bars = _bridges(gone, (on & reach)[cut] & model["active"]) if mend else gone & False
    if bars.any():
        whole = np.zeros_like(on)
        whole[cut] = bars
        fat = _thicken(on, whole, width, h)[cut] & model["active"]
        gone, rho = gone & ~bars, np.where(fat, np.maximum(rho, 1.0), rho)
    return np.where(gone, 0.0, rho), float(gone.sum() / total) if total else 0.0


def _bridges(gone, rest):
    """gone 里连着 rest 两处以上（两处互不相邻）的那些块"""
    out = np.zeros_like(gone)
    around = np.ones((3, 3, 3), bool)
    parts, n = label(gone, around)
    for k in range(1, n + 1):
        one = parts == k
        touch = binary_dilation(one, around) & rest
        if label(touch, around)[1] >= 2:
            out |= one
    return out


def _rolls(on, width, h):
    """直径 width 的球在 on 里滚得到的格子"""
    half = (width - min(h)) / 2                                   # 格心到格心：量到的比真实的多半格
    core = distance_transform_edt(np.pad(on, 1, mode="edge"), sampling=h)[1:-1, 1:-1, 1:-1] > half
    if not core.any():
        return np.zeros_like(on)
    return on & (distance_transform_edt(~core, sampling=h) <= half + 0.5 * min(h))


def _tidy(v, held, h, round_mm, width, share, enforce=None):
    """抹匀，再把抹匀后冒出来的薄皮、细颈去掉，窄缝、尖凹角填实，重新抹匀，直到没有（最多 8 遍）。
    只在抹匀之前去薄不够：密度刚好在分界值上下的地方，抹匀后会变成快断没断的一层薄皮，应力不收敛（细则-F21）。
    held：不许动的格子；share：实心格子的占比（等值面高度按它取）"""
    enforce = enforce or (lambda a: a)
    out = v
    solid = v >= 0.5                                              # 抹匀之前就有的料：本来够厚、抹细了的，是受力的杆，补厚；只有抹出来的薄皮才去掉
    for k in range(8):
        v = enforce(v)
        out = gaussian_filter(v, round_mm / np.array(h), mode="nearest", truncate=2.5)
        on = out >= np.quantile(out, 1 - share)
        thin = on & ~_rolls(on, width, h) & ~held
        narrow = ~on & ~_rolls(~on, width, h) & ~held if k < 5 else np.zeros_like(on)      # 后几遍只去薄，免得一边填一边挖
        if thin.sum() + narrow.sum() <= 2e-4 * on.sum():
            break
        v = np.where(thin & ~solid, 0.0, np.where(narrow | _thicken(on, thin & solid, width, h) & ~held, 1.0, v))
    return enforce(out)


def _thicken(on, thin, width, h):
    """太细的杆补到 width 粗：沿杆的中线滚一个直径 width 的球"""
    if not thin.any():
        return np.zeros_like(on)
    d = distance_transform_edt(np.pad(on, 1, mode="edge"), sampling=h)[1:-1, 1:-1, 1:-1]
    middle = thin & (d >= maximum_filter(d, 3) - 0.25 * min(h))
    return distance_transform_edt(~middle, sampling=h) <= width / 2


def _extend(model, rho):
    pad = EXTEND + 1
    a, r = np.pad(model["active"], pad), np.pad(rho, pad)
    dist, idx = distance_transform_edt(~a, return_indices=True)
    return np.where(dist <= EXTEND, r[tuple(idx)], 0.0), pad


def _fill_pinches(v, iso):
    """2×2 的对角两格是实的、另两格是空的：填实一格，直到没有（否则表面在那条棱上自己碰自己）"""
    for _ in range(20):
        on, hit = v >= iso, False
        for ax in range(3):
            o = np.moveaxis(on, ax, 0)
            a, b, c, d = o[:, :-1, :-1], o[:, 1:, :-1], o[:, :-1, 1:], o[:, 1:, 1:]
            w = np.moveaxis(v, ax, 0)
            for bad, sh in (((a & d & ~b & ~c), (1, 0)), ((b & c & ~a & ~d), (0, 0))):
                if bad.any():
                    hit = True
                    i, j, k = np.nonzero(bad)
                    w[i, j + sh[0], k + sh[1]] = iso + 0.05
            on = v >= iso
        if not hit:
            return v
    raise SolidFailed("表面有自己碰自己的地方，修不掉")


def surface(v: np.ndarray, iso: float):
    """返回（点，按格计；三角形，朝外）。点在格心坐标系里：格 (i,j,k) 的中心就是 (i,j,k)"""
    v = _fill_pinches(v.copy(), iso)
    on = v >= iso
    # 每个“对偶格”（8 个格心围成）一个点：放在各条穿过等值面的棱的交点平均处
    n = tuple(s - 1 for s in v.shape)
    acc, cnt = np.zeros((*n, 3)), np.zeros(n)
    for ax in range(3):
        a, b = np.moveaxis(v, ax, 0)[:-1], np.moveaxis(v, ax, 0)[1:]
        cross = (a >= iso) != (b >= iso)
        t = np.where(cross, (iso - a) / np.where(cross, b - a, 1.0), 0.0)
        for p in (0, 1):
            for q in (0, 1):
                m = cross[:, p:cross.shape[1] - 1 + p, q:cross.shape[2] - 1 + q]
                tt = t[:, p:t.shape[1] - 1 + p, q:t.shape[2] - 1 + q]
                rest = [d for d in range(3) if d != ax]
                back = np.moveaxis(cnt, ax, 0)
                back += m
                A = np.moveaxis(acc, ax, 0)
                A[..., ax] += tt * m
                A[..., rest[0]] += p * m
                A[..., rest[1]] += q * m
    use = cnt > 0
    ident = np.full(n, -1)
    ident[use] = np.arange(use.sum())
    pts = np.argwhere(use) + acc[use] / cnt[use][:, None]
    tris = []
    for ax in range(3):
        o, idn = np.moveaxis(on, ax, 0), np.moveaxis(ident, ax, 0)
        a, b = o[:-1, 1:-1, 1:-1], o[1:, 1:-1, 1:-1]
        for flip, m in ((False, a & ~b), (True, ~a & b)):
            i, j, k = np.nonzero(m)
            q = np.stack([idn[i, j, k], idn[i, j + 1, k], idn[i, j + 1, k + 1], idn[i, j, k + 1]], 1)      # j、k 已经是 +1 之前的对偶格
            if flip != (ax == 1):                                 # 第二个轴移到最前后，手性反了
                q = q[:, ::-1]
            tris += [q[:, [0, 1, 2]], q[:, [0, 2, 3]]]
    return pts, np.concatenate(tris)


def volume_of(p, t) -> float:
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    return float(np.einsum("ij,ij->", a, np.cross(b, c)) / 6)


def smooth(p, t, times: int = 4):
    """Taubin 光顺：一收一放，不缩体积"""
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    A = sp.coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), (len(p),) * 2).tocsr()
    A = ((A + A.T) > 0).astype(float)
    W = sp.diags(1 / np.asarray(A.sum(1)).ravel()) @ A
    for _ in range(times):
        p = p + 0.5 * (W @ p - p)
        p = p - 0.53 * (W @ p - p)
    return p


def _straddle(p0, p, lo, hi):
    """外包盒的面正好从一层“每格一个点”中间穿过：求交时小平面在顶点上相切，会切出极细的碎片，网格划不好（12-28 支架实测）。
    把这一层统一往外挪到离面 0.4 格处，小平面就都从中间切开（按格计；密度往外是照抄的，这一层的表面本来就垂直于外表面）"""
    for ax in range(3):
        for plane, out in ((lo[ax], -1), (hi[ax], 1)):
            near = np.abs(p0[:, ax] - plane) < 0.5
            p[near, ax] = plane + 0.4 * out
    return p


def _resample(v, pad, count, new):
    """把场从每向 count 格换成每向 new 格（零件外包盒不变，外面仍留 pad 层）。抹匀后的场光滑，三次插值即可"""
    at = [(np.arange(m + 2 * pad) - pad + 0.5) * c / m - 0.5 + pad for m, c in zip(new, count)]
    return map_coordinates(v, np.meshgrid(*at, indexing="ij"), order=3, mode="nearest")


def shape(model: dict, rho: np.ndarray, target_mm3: float, round_mm: float = 0.0, width: float = 0.0):
    """光顺后的封闭表面（mm）。等值面的高度调到与原零件求交后的体积等于目标。返回（点, 三角形, 等值, 估计体积, 光滑场）"""
    from analysis.fea.topology import smooth as F
    from analysis.fea.topology.model import fill

    v, pad = _extend(model, rho)
    size, origin = np.array(model["size"]), np.array(model["origin"])
    form = model.get("form")
    if round_mm:                                                  # 按长度抹匀：斜撑交汇处的尖凹角变成圆角（应力才收敛）；比它厚的壁不变薄
        held = np.pad(~model["active"] | model["keep"], pad, constant_values=True)
        on = v >= 0.5
        v = _tidy(v, held & (on | np.pad(model["keep"], pad)), model["size"], round_mm, width, float(on.mean()),
                  (lambda a: form.enforce(a, pad)) if form is not None and form.any else None)
    # 小平面的疏密：接近上限又不超过。变粗一倍太狠：圆角只剩一两片，折角近 60°，最大应力不收敛（细则-F21）
    length = np.array(model["bbox"][3:]) - origin
    count = np.round(length / size).astype(int)
    v = v[tuple(slice(0, c + 2 * pad) for c in count)]
    new, fine = count, v

    def near(a):
        """只留零件和它外面 OUTSIDE 格，再往外清零：表面一定封闭"""
        k = pad - OUTSIDE
        return np.pad(a[k:-k, k:-k, k:-k], k)
    for _ in range(6):
        t = surface(near(fine), 0.5)[1]
        if len(t) <= MAX_FACETS:
            break
        new = np.maximum(2, np.round(new * min(0.97, (0.97 * MAX_FACETS / len(t)) ** 0.5))).astype(int)
        fine = _resample(v, pad, count, new)
    v, step = near(fine), length / new
    base = origin + step * (0.5 - pad)
    first = np.full(3, pad - 0.5)                                 # 外包盒的六个面（按格计）
    last = first + new
    flat = [f for f in (model.get("faces") or {}).values() if f["kind"] == "plane"]
    planes = [[*f["normal"], float(np.dot(f["normal"], f["center"]))] for f in flat]
    lo, hi, best = 0.15, 0.85, None
    for _ in range(9):
        iso = (lo + hi) / 2
        p, t = surface(v, iso)
        # 点落在光滑场的等值面上（贴外包盒的那一层只在面内挪）：有限元复核时节点要挪的距离就小
        q = smooth(p, t)
        inner = ((p > first - 0.5) & (p < last + 0.5)).all(1)      # 零件上的点按没清零的场拉（清零会让三次插值在外壁附近起波纹）
        q[inner], q[~inner] = F.Field(fine, np.zeros(3), np.ones(3), iso).pull(q[inner]), F.Field(v, np.zeros(3), np.ones(3), iso).pull(q[~inner])
        p = _straddle(p, q, first, last) * step + base
        got = float((fill(p[t], model["n"], model["size"], model["origin"]) * model["fraction"]).sum() * np.prod(size))
        best = (p, t, iso, got, F.Field(fine, base, step, iso, planes))
        if abs(got / target_mm3 - 1) < 0.004:
            break
        lo, hi = (iso, hi) if got > target_mm3 else (lo, iso)
    return best


def _facets(occ, p, t) -> int:
    """三角面 → 小平面实体"""
    P = [occ.addPoint(*map(float, q)) for q in p]
    lines = {}

    def edge(a, b):
        k = (a, b) if a < b else (b, a)
        if k not in lines:
            lines[k] = occ.addLine(P[k[0]], P[k[1]])
        return lines[k] if a < b else -lines[k]
    faces = [occ.addPlaneSurface([occ.addCurveLoop([edge(a, b), edge(b, c), edge(c, a)])]) for a, b, c in t.tolist()]
    return occ.addVolume([occ.addSurfaceLoop(faces)])


def _patches(occ, net) -> int:
    """Bézier 曲面片（控制点）→ 缝成一个实体。缝合会另造一份，散的那份和控制点要删掉，不然跟着写进 STEP、网格也去划它们"""
    faces, loose = [], []
    for x in net:
        n = len(x)
        pts = [occ.addPoint(*map(float, x[a, b])) for b in range(n) for a in range(n)]
        faces.append((2, occ.addBezierSurface(pts, n)))
        loose += [(0, q) for q in pts]
    body = occ.addVolume([occ.addSurfaceLoop([f for _, f in faces], sewing=True)])
    occ.remove(loose)
    occ.remove(faces, recursive=True)
    return body


def write_step(model: dict, p, t, out: str | Path, net=None) -> dict:
    """优化出的外形（小平面 p、t，或曲面片 net）与原零件求交，写 STEP。返回 {volume_mm3, facets, solids, chips_mm3, shortest_mm}"""
    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    with _LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = _gmsh()
        part = load_step(gmsh, model["step_path"], tmp)
        occ = gmsh.model.occ
        full = sum(occ.getMass(3, v[1]) for v in part)
        body = _facets(occ, p, t) if net is None else _patches(occ, net)
        own = abs(occ.getMass(3, body))
        got, _ = occ.intersect(part, [(3, body)])
        got = [g for g in got if g[0] == 3]
        mass = {g: abs(occ.getMass(3, g[1])) for g in got}
        chips = 0.0
        if len(got) > 1:                                          # 表面擦着外表面走的地方会切下几块碎屑：合计不到 1 % 就去掉
            main = max(mass, key=mass.get)
            chips = sum(mass.values()) - mass[main]
            if chips <= CHIP_SHARE * mass[main]:
                occ.remove([g for g in got if g != main], recursive=True)
                got = [main]
        occ.synchronize()
        vol = sum(mass[g] for g in got)
        if not got or not 0 < vol <= min(full, own) * (1 + 1e-6):
            raise SolidFailed(f"与原零件求交出错：得到 {vol:.0f} mm³（原零件 {full:.0f}，优化后的外形 {own:.0f}）")
        n = len(gmsh.model.getEntities(2))
        shortest = min(occ.getMass(1, e) for _, e in gmsh.model.getEntities(1))
        gmsh.write(str(out))
        try:                                                      # 读回来核对：坏的实体写出去再读就散成曲面
            back = load_step(gmsh, out, tmp)
        except ValueError:
            back = []
        again = sum(abs(gmsh.model.occ.getMass(3, v[1])) for v in back)
        if len(back) != len(got) or abs(again / vol - 1) > 1e-3:
            raise SolidFailed(f"写出的 STEP 读回来不是完整的实体（{len(back)} 块，{again:.0f} mm³）")
        return {"volume_mm3": float(vol), "facets": n, "solids": len(got), "chips_mm3": float(chips), "shortest_mm": float(shortest)}


THIN_SHARE = 0.02                    # 中间层上比“最薄处”还薄的点最多占多少


def thickness(model: dict, p, t) -> float:
    """实体外形（点、三角形，mm）上量的最薄处：壁、杆中间层上内切球的直径，取 2 % 分位。格子比优化用的细到四分之一。
    直角边、尖角处内切球沿角平分线一路变大，不是中间层，不算；保留区（人给的保留厚度）也不算"""
    from analysis.fea.topology.model import fill

    k = 4
    n, h = tuple(k * v for v in model["n"]), tuple(v / k for v in model["size"])
    part = np.concatenate(list(model["tri"].values())) if model.get("tri") else None
    whole = fill(part, n, h, model["origin"], 1) >= 0.5 if part is not None else model["active"].repeat(k, 0).repeat(k, 1).repeat(k, 2)
    on = np.pad((fill(p[t], n, h, model["origin"], 1) >= 0.5) & whole, 1)
    if not on.any():
        return 0.0

    def middle(v):
        d = distance_transform_edt(v, sampling=h)
        return d, v & (d >= maximum_filter(d, 3) - 0.35 * min(h))
    d, mid = middle(on)
    mid &= ~binary_dilation(middle(np.pad(whole, 1))[1], iterations=k)      # 原零件自己的薄壁不是优化造成的
    if model.get("keep") is not None:
        mid &= ~binary_dilation(np.pad(model["keep"].repeat(k, 0).repeat(k, 1).repeat(k, 2), 1), iterations=k)      # 保留区多厚由人定（保留厚度），不按最小壁厚查
    if not mid.any():
        return float("inf")
    return float(2 * np.quantile(d[mid], THIN_SHARE) - min(h) / 2)


def form_violation(model: dict, p, t) -> list[tuple[str, float]]:
    """制造约束在实体外形上差多少（form.Form.violation），格子比优化用的细一倍"""
    from analysis.fea.topology.model import fill

    n, h = tuple(2 * v for v in model["n"]), tuple(v / 2 for v in model["size"])
    part = np.concatenate(list(model["tri"].values())) if model.get("tri") else None
    whole = fill(part, n, h, model["origin"], 1) >= 0.5 if part is not None else model["active"].repeat(2, 0).repeat(2, 1).repeat(2, 2)
    return model["form"].violation((fill(p[t], n, h, model["origin"], 1) >= 0.5) & whole, whole, 2)

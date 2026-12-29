"""在光滑曲面实体上加厚、减薄（细则-F22，ADR-0362）：点一处、动几毫米、影响多大一片。

改的是优化留下的光滑场：新场在 x 处取旧场在 x − 位移 处的值，表面就沿法向挪那么多；再照原来的办法变成光滑曲面实体。
每次都从没改过的场重新来，几条改动按顺序做，所以删一条、改个数都行。保留区不减薄，原零件的外表面不动（求交时切齐）。
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import numpy as np

from analysis.fea import trust
from analysis.fea.topology import model, skin, smooth

NEAR = 0.15                          # 点中的位置离优化出来的面多远以内才算点在上面（÷ 最小壁厚；至少 0.5 mm）
FACING = 0.5                         # 与点中处法向夹角的余弦小于 0 的不动，到这个数以上全动：薄壁只动点中的那一面
MOVE_TOL = 0.2                       # 实际动的与要求的差多少（mm）


class EditFailed(ValueError):
    pass


class _Surface:
    """等值面的点和朝外的法向，查最近处用"""

    def __init__(self, field: smooth.Field, bbox):
        from scipy.spatial import cKDTree

        self.field = field
        self.p, _t = skin.Shape(field, bbox).triangles()
        self.p = field.pull(self.p)
        g = field.slope(self.p)
        self.n = -g / np.maximum(np.linalg.norm(g, axis=1), 1e-12)[:, None]
        self.tree = cKDTree(self.p)

    def normal(self, x, k: int = 6):
        d, i = self.tree.query(x, k=k)
        w = 1 / np.maximum(d, 1e-6) ** 2
        n = (self.n[i] * w[..., None]).sum(1)
        return n / np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None]


def _bump(s):
    """中间是 1，到边上平滑减到 0"""
    return np.where(s < 1, (1 - np.minimum(s, 1) ** 2) ** 2, 0.0)


def _step(c):
    c = np.clip(c, 0, 1)
    return c * c * (3 - 2 * c)


def one(field: smooth.Field, bbox, e: dict, min_size: float, held=None) -> tuple[smooth.Field, dict]:
    """做一条改动。held(点) → 0–1，1 是保留区。返回（新场, {foot, normal}：点中处落在面上的位置和朝外的法向）"""
    s = _Surface(field, bbox)
    at, a, R = np.array(e["at_mm"], float), float(e["amount_mm"]), float(e["radius_mm"])
    d, _i = s.tree.query(at)
    if d > max(0.5, NEAR * min_size) + float(field.step.max()):
        raise EditFailed("点中的地方不是优化做出来的面（原零件的面、保留区不动），换一处点")
    foot = field.pull(at[None])[0]
    n0 = s.normal(foot[None])[0]
    if R <= abs(a):
        raise EditFailed(f"影响范围 {R:g} mm 太小：要比加厚、减薄的量大")
    base, step, shape = field.base, field.step, np.array(field.v.shape)
    lo = np.maximum(0, np.floor((foot - R - abs(a) - base) / step).astype(int) - 1)
    hi = np.minimum(shape, np.ceil((foot + R + abs(a) - base) / step).astype(int) + 2)
    ax = [base[k] + step[k] * np.arange(lo[k], hi[k]) for k in range(3)]
    x = np.stack(np.meshgrid(*ax, indexing="ij"), -1).reshape(-1, 3)
    n = s.normal(x)
    # 离中心多远按“挪之前”的位置算：中心正好动 a
    away = np.linalg.norm(x - foot - np.clip((x - foot) @ n0, min(0, a), max(0, a))[:, None] * n0, axis=1)
    w = _bump(away / R) * _step((n @ n0) / FACING)
    new = field.value(x - (a * w)[:, None] * n)
    old = field.v[tuple(slice(p, q) for p, q in zip(lo, hi))].reshape(-1)
    new = np.where(w > 0, new, old)
    if held is not None:                                            # 保留区只许加，不许减
        k = held(x)
        new = new + k * np.maximum(old - new, 0)
    v = field.v.copy()
    v[tuple(slice(p, q) for p, q in zip(lo, hi))] = np.clip(new, field.v.min(), field.v.max()).reshape(hi - lo)
    return smooth.Field(v, field.base, field.step, field.iso, field.planes), {"foot": foot, "normal": n0}


def keeper(M: dict):
    """保留区的 0–1 场（格心取样，线性内插）。先往外扩一格：过渡落在保留区外面，保留区里处处是 1"""
    from scipy.ndimage import binary_dilation, map_coordinates

    keep = binary_dilation(np.pad(M["keep"], 1), np.ones((3, 3, 3), bool)).astype(float)
    size, origin = np.array(M["size"]), np.array(M["origin"])
    return lambda x: map_coordinates(keep, ((x - origin) / size + 0.5).T, order=1, mode="constant")


def moved(surface, foot, normal, expect: float) -> float | None:
    """实体表面（点, 三角形）沿法向离原来的位置多远：取离预期最近的那个交点。没有交点返回 None"""
    p, t = surface
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    e1, e2 = b - a, c - a
    h = np.cross(normal, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-12
    inv = np.where(ok, 1 / np.where(ok, det, 1), 0)
    s = foot - a
    u = inv * np.einsum("ij,ij->i", s, h)
    q = np.cross(s, e1)
    v = inv * (q @ normal)
    r = inv * np.einsum("ij,ij->i", e2, q)
    hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9)
    return float(r[hit][np.argmin(np.abs(r[hit] - expect))]) if hit.any() else None


def apply(field: smooth.Field, bbox, edits: list[dict], min_size: float, held=None) -> tuple[smooth.Field, list[dict]]:
    seen = []
    for k, e in enumerate(edits, 1):
        try:
            field, at = one(field, bbox, e, min_size, held)
        except EditFailed as x:
            raise EditFailed(f"第 {k} 处：{x}") from x
        seen.append(at)
    return field, seen


def _source(design: dict) -> smooth.Field:
    if (design.get("cad") or {}).get("kind") != "surface" or not design["cad"].get("adopted"):
        raise EditFailed("只有光滑曲面的方案能在这里加厚减薄；等截面的直接改草图")
    f = smooth.load(design.get("facet_step_path"))
    if f is None:
        raise EditFailed("这个方案的光滑面文件不在了：重新优化一次再改")
    return f


def _said(want: float, real: float | None) -> str:
    if real is None:
        return f"要加厚 {want:g} mm，量不出实际动了多少" if want > 0 else f"要减薄 {-want:g} mm，量不出实际动了多少"
    return f"要加厚 {want:g} mm，实际动了 {real:.2f} mm" if want > 0 else f"要减薄 {-want:g} mm，实际动了 {-real:.2f} mm"


def shape(spec: dict, design: dict, ccx: str, out) -> dict:
    """按 spec["edits"] 改 design，做出新实体。还没有重新做有限元：强度、变形一律不带，复核一项是“未知”"""
    from analysis.fea import solve
    from analysis.fea.topology import study as S

    S.validate(spec)
    field, size = _source(design), float(spec["min_size_mm"])
    M = model.build(spec["study"], S._inner(spec["study"])[0], spec, ccx)
    solve.progress("按改动挪动表面")
    new, seen = apply(field, M["bbox"], spec["edits"], size, keeper(M))
    step = Path(out) / f"edited-{round(design['volume_ratio'] * 100):02d}.step"
    solve.progress("把改过的形状做成光滑曲面")
    try:
        got = skin.build(M, new, size, step, lambda _k: not solve.CANCEL.is_set())
    except skin.SkinFailed as e:
        step.unlink(missing_ok=True)
        raise EditFailed(f"改过的形状没有做成实体（{e}）：把影响范围放大，或把加厚减薄的量改小") from e
    items = [i for i in skin.checks(M, got, got["volume_mm3"], size, S.THICK_SHARE, S.FORM_TOL) if i["name"] != "体积"]
    alone = len(seen) == 1
    for k, (e, at) in enumerate(zip(spec["edits"], seen), 1):
        want = float(e["amount_mm"])
        real = moved(got["surface"], at["foot"], at["normal"], want)
        later = any(np.linalg.norm(b["foot"] - at["foot"]) < f["radius_mm"] + 1e-9 for b, f in list(zip(seen, spec["edits"]))[k:])
        if later:                                                   # 后面的改动又动了这一处：单独量没有意义
            continue
        good = real is not None and abs(real - want) <= max(MOVE_TOL, 0.1 * abs(want))
        items.append(trust.item("改动" if alone else f"改动 {k}", trust.PASS if good else trust.UNKNOWN,
                                _said(want, real),
                                None if good else "这一处碰到了原零件的外表面或保留区，动不了那么多：换一处，或把量改小"))
    kept = [i for i in design["trust"]["items"] if i["name"] in ("格子模型", "黑白", "连通")]
    items = [*kept, *items, trust.item("复核", trust.UNKNOWN, "改过，还没有重新做有限元", "点“重新复核”")]
    old = {k: copy.deepcopy(design[k]) for k in ("volume_ratio", "iterations", "greyness", "strain_energy_nmm", "facet_step_path") if k in design}
    density = design["mass_kg"] / design["volume_mm3"]
    return {**old, "edits": spec["edits"], "step_path": str(step), "volume_mm3": round(got["volume_mm3"], 1), "facets": got["facets"],
            "mass_kg": round(got["volume_mm3"] * density, 5),
            "cad": {"kind": "surface", "adopted": True, "step_path": str(step), "faces": got["facets"], "volume_mm3": round(got["volume_mm3"], 1),
                    **{k: got[k] for k in ("deviation_99_mm", "deviation_max_mm", "fold_max_deg", "radius_min_mm")}},
            "trust": {"items": items, "verdict": trust.verdict(items)}}


def recheck(spec: dict, design: dict, original: dict, ccx: str, out) -> dict:
    """对改过的实体用原来的载荷重新做有限元，返回带强度、变形的 design。original：结果里原零件的应变能"""
    from analysis.fea.topology import study as S

    if not design.get("edits") or design["edits"] != spec.get("edits"):
        raise EditFailed("改动变了：先重新做出形状，再复核")
    inner, mat = S._inner(spec["study"])
    M = model.build(spec["study"], inner, spec, ccx)
    E, n = float(mat["elastic_modulus_mpa"]), round(design["volume_ratio"] * 100)
    r = {"cases": [design["strain_energy_nmm"][c["id"] or "all"] * 2 * E for c in M["cases"]]}
    base = {c["id"]: original["strain_energy_nmm"][c["id"] or "all"] * 2 for c in M["cases"]}
    got = S._recheck(M, r, spec, spec["study"], ccx, out, base, E, design["volume_ratio"], design["step_path"], folder=f"verify-{n:02d}-edited", deliver=False)
    items = [i for i in design["trust"]["items"] if i["name"] != "复核"] + got["trust"]["items"]
    done = {**design, **got, "trust": {"items": items, "verdict": trust.verdict(items)}}
    if got.get("verify_dir"):
        (Path(got["verify_dir"]) / "edits.json").write_text(json.dumps(spec["edits"], ensure_ascii=False) + "\n", encoding="utf-8")
    return done


def suggest_radius(min_size: float) -> float:
    return float(math.ceil(1.5 * min_size))

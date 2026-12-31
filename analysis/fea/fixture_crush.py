"""压板压不压得坏的有限元部分（ADR-0260 S23）：只夹紧，取最大应力（接触点近处不看，薄壁正对压点的背面照看）。调用本机 CalculiX；不联网、不调用 LLM。

粗筛，不是精算：线弹性，支承是只推不拉的弹簧（接触迭代用 fixture_contact），切向几乎不管（不替零件抗弯，偏安全）。相邻两档网格差太多就再加一档，到最后一档还差太多不下结论。
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence

import numpy as np

from analysis.fea import fixture_contact as FC
from analysis.fea import solve as SV
from analysis.fea import study as S
from analysis.fea import trust


def peak(surface: dict, contacts: Sequence[dict], exclude_mm: float) -> tuple[float, list[float]] | None:
    """表面节点里最大的 von Mises 应力和它的位置；全被排除了返回 None。实体的弯曲、薄壁的最大应力都在表面上。
    contacts：{point_mm, faces, direction 或 vector_n}。接触点 exclude_mm 以内的不看（压点挨着棱边时，侧面上的也是局部压痕）；
    只有背面除外——不是接触点所在的面、和受力方向大致垂直：薄壁背面、管子内壁正对压点处是真的弯曲，要看"""
    p, v = np.asarray(surface["positions"], float), np.asarray(surface["vm"], float)
    tri, of = np.asarray(surface["triangles"]), np.asarray(surface["face_of_triangle"])
    nt = np.cross(p[tri[:, 1]] - p[tri[:, 0]], p[tri[:, 2]] - p[tri[:, 0]])
    nt = nt / np.maximum(np.linalg.norm(nt, axis=1), 1e-30)[:, None]
    skip = np.zeros(len(p), bool)
    for c in contacts:
        d = np.asarray(c.get("direction", c.get("vector_n")), float)
        back = np.zeros(len(p), bool)
        back[np.unique(tri[~np.isin(of, list(c["faces"])) & (np.abs(nt @ (d / np.linalg.norm(d))) > 0.7)])] = True
        on = np.zeros(len(p), bool)
        on[np.unique(tri[np.isin(of, list(c["faces"]))])] = True
        skip |= (np.linalg.norm(p - np.asarray(c["point_mm"], float), axis=1) <= exclude_mm) & (on | ~back)
    far = ~skip
    if not far.any():
        return None
    i = int(np.argmax(np.where(far, v, -1.0)))
    return float(v[i]), [round(float(q), 2) for q in p[i]]


def run(make: Callable[[float], dict], sizes: Sequence[float], ccx: str, *, exclude_mm: float, agree: float, enough: Callable[[float], bool], walls: bool = True) -> dict:
    """make(单元大小) → 算例；sizes 从粗到细。enough(应力)：粗网格就看得出会压坏，不用再算。walls 假：不按壁厚加密（面特别多的零件，见 solve.no_walls）。
    返回 {meshes, stress_mpa, where_mm} 或 {why, meshes}"""
    got: list[dict] = []
    where = None
    for h in sizes:
        st = make(h)
        try:
            with contextlib.nullcontext() if walls else SV.no_walls():
                r = FC.solve(st, ccx, None, {x["name"] for x in st["loads"]})
        except (S.StudyInvalid, RuntimeError, ValueError, LookupError, MemoryError) as e:
            if "要沿接触法向" in str(e) and h != sizes[-1]:            # 单元比小圆柱还大，表面的方向算歪了：换细一档再算（ADR-0260 S35）
                continue
            return {"meshes": got, "why": f"有限元（单元 {h:g} mm）没算成：{str(e)[:200]}"}
        if r["status"] != "ok" or r["mesh_quality"]["verdict"] == trust.FAIL:
            return {"meshes": got, "why": f"有限元（单元 {h:g} mm）没有可用的结果：{r.get('message') or '网格质量不行'}"[:300]}
        if bad := [*r["coarse"], *(c["name"] for c in r["coarse_loads"] if c["coarse"])]:
            return {"meshes": got, "why": f"有限元（单元 {h:g} mm）接触处网格太粗：{'、'.join(bad)}"}
        top = peak(r["surface"], st["supports"] + st["loads"], exclude_mm)
        if top is None:
            return {"meshes": got, "why": f"零件太小，去掉接触点附近 {exclude_mm:g} mm 就没有地方可看，这个办法看不出来"}
        got.append({"size_mm": round(h, 2), "stress_mpa": round(top[0], 1)})
        if top[0] >= max(m["stress_mpa"] for m in got) - 0.05:
            where = top[1]
        s = [m["stress_mpa"] for m in got]
        if enough(top[0]) or len(s) > 1 and abs(s[-1] - s[-2]) <= agree * max(s[-2:]):
            return {"meshes": got, "stress_mpa": max(s), "where_mm": where}
    return {"meshes": got, "why": f"加密到单元 {got[-1]['size_mm']:g} mm，应力还从 {s[-2]:g} 变到 {s[-1]:g} MPa，没收敛"}


__all__ = ["peak", "run"]

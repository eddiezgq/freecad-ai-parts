"""压板压不压得坏的有限元部分（ADR-0260 S23）：只夹紧，取最大应力（被压的面上离接触点近的一小块不看）。调用本机 CalculiX；不联网、不调用 LLM。

粗筛，不是精算：线弹性，支承是只推不拉的弹簧（接触迭代用 fixture_contact），切向几乎不管（不替零件抗弯，偏安全）。相邻两档网格差太多就再加一档，到最后一档还差太多不下结论。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np

from analysis.fea import fixture_contact as FC
from analysis.fea import study as S
from analysis.fea import trust


def peak(surface: dict, contacts: Sequence[dict], exclude_mm: float) -> tuple[float, list[float]] | None:
    """表面节点里最大的 von Mises 应力和它的位置；全被排除了返回 None。实体的弯曲、薄壁的最大应力都在表面上。
    contacts：{point_mm, faces}。只排除接触点所在的那个面上 exclude_mm 以内的节点：薄壁背面、管子内壁正对压点处是真的弯曲，要看"""
    p, v = np.asarray(surface["positions"], float), np.asarray(surface["vm"], float)
    tri, of = np.asarray(surface["triangles"]), np.asarray(surface["face_of_triangle"])
    far = np.ones(len(p), bool)
    for c in contacts:
        on = np.zeros(len(p), bool)
        on[np.unique(tri[np.isin(of, list(c["faces"]))])] = True
        far &= ~(on & (np.linalg.norm(p - np.asarray(c["point_mm"], float), axis=1) <= exclude_mm))
    if not far.any():
        return None
    i = int(np.argmax(np.where(far, v, -1.0)))
    return float(v[i]), [round(float(q), 2) for q in p[i]]


def run(make: Callable[[float], dict], sizes: Sequence[float], ccx: str, *, exclude_mm: float, agree: float, enough: Callable[[float], bool]) -> dict:
    """make(单元大小) → 算例；sizes 从粗到细。enough(应力)：粗网格就看得出会压坏，不用再算。
    返回 {meshes, stress_mpa, where_mm} 或 {why, meshes}"""
    got: list[dict] = []
    where = None
    for h in sizes:
        st = make(h)
        try:
            r = FC.solve(st, ccx, None, {x["name"] for x in st["loads"]})
        except (S.StudyInvalid, RuntimeError, ValueError, LookupError, MemoryError) as e:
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

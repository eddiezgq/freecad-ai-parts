"""AI 设计的零件入企业库时的接口（ADR-0341）。纯函数：设计几何 + 对 STEP 的测量 → 端口列表。

孔数、孔径、分布圆用量出来的数，和设计核对；螺纹规格、孔位转角 STEP 里量不出来（只有底孔），取设计记录。
"""

from __future__ import annotations

from collections.abc import Mapping

TOL_MM = 0.02


class PortError(ValueError):
    pass


def _pv(value, doc: str, note: str, method: str = "measured") -> dict:
    return {"value": value, "source": {"doc": doc, "note": note}, "method": method, "confidence": 1, "reviewed": False}


def _pattern(meas: Mapping, what: str, count: int, d: float, pcd: float) -> dict:
    for h in meas.get("hole_patterns") or []:
        if h["count"] == count and abs(h["diameter_mm"] - d) <= TOL_MM and abs(h["pcd_mm"] - pcd) <= TOL_MM:
            return h
    raise PortError(f"{what}：模型上量不到 {count} × Ø{d:g}、分布圆 {pcd:g} 的孔组，和设计对不上，不能写接口")


def flange(g: Mapping, meas: Mapping, *, step_doc: str, record_doc: str) -> list[dict]:
    from assist.flange_design import tap_drill

    a, b, total = g["a"], g["b"], g["thickness_mm"] + g["boss_height_mm"]
    out = []                                             # 两个接口轴向都是 +z：对接时两面的轴向同向对齐（与库里的电机、减速器法兰同一规矩），零件往 +z 长出去
    for pid, side, grp, d, z, axis in (("a_face", "A 面", a, a["hole_d_mm"], 0.0, [0, 0, 1]), ("b_face", "B 面", b, tap_drill(b), total, [0, 0, 1])):
        h = _pattern(meas, side, grp["count"], d, grp["pcd_mm"])
        spec = {"pcd_mm": _pv(h["pcd_mm"], step_doc, f"{side}孔组分布圆，三维模型测量"), "hole_count": _pv(int(h["count"]), step_doc, f"{side}孔组孔数，三维模型测量"),
                "hole_kind": _pv("through" if side == "A 面" else "threaded", record_doc, f"{side}孔的形式，AI 设计记录，人确认", "manual"),
                "hole_angle_offset_deg": _pv(float(grp["offset_deg"]), record_doc, f"{side}第一个孔的角度，AI 设计记录，人确认", "manual")}
        if side == "A 面":
            spec["hole_diameter_mm"] = _pv(h["diameter_mm"], step_doc, "A 面通孔直径，三维模型测量")
        else:
            spec["thread"] = _pv(b["size"], record_doc, f"B 面螺纹，AI 设计记录，人确认（模型上是 Ø{d:g} 底孔）", "manual")
        if g["bore_mm"]:
            spec["center_hole_diameter_mm"] = _pv(float(g["bore_mm"]), record_doc, "中心孔，AI 设计记录，人确认（回读过模型）", "manual")
        out.append({"id": pid, "type": "mechanical.flange", "dir": "in" if side == "A 面" else "out", "motion": "rotating",
                    "frame": {"origin_mm": [0.0, 0.0, float(z)], "axis": axis}, "spec": spec, "note": "坐标系就是三维模型的坐标系（ADR-0341）"})
    return out


def ports_of(result: Mapping, meas: Mapping, *, step_doc: str, record_doc: str) -> list[dict]:
    """这一种零件有接口就写，没有定义接口的返回空"""
    if result.get("part_type") != "flange":
        return []
    from assist.design import chosen

    return flange(chosen(result)["geometry"], meas, step_doc=step_doc, record_doc=record_doc)

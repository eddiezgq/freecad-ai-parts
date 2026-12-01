"""“按尺寸生成”结构件的表单（ADR-0142 第 2 步）：表单里有哪些格子、默认值、可照抄的对接端口，
以及把填好的表单变成 generate_structural 的入参。纯函数，不依赖 FreeCAD 与 Qt。

尺寸默认值只是表单初值（人会改），不写进任何零件数据；生成件的每个数都来自人填的表单或对接端口。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from engine import structural as S

KINDS = {"st_link": "link", "st_u_bracket": "u_bracket", "st_flange_plate": "flange_plate"}   # 分类树叶节点 → 种类

# (字段, 标签, 表单初值)
DIMENSIONS = {
    "link": [("length_mm", "两端孔心距（mm）", 100.0), ("width_mm", "板宽（mm）", 30.0), ("thickness_mm", "板厚（mm）", 3.0)],
    "u_bracket": [("inner_width_mm", "两侧板内距（mm）", 50.0), ("height_mm", "底面到侧板孔心（mm）", 40.0),
                  ("width_mm", "板宽（mm）", 32.0), ("thickness_mm", "板厚（mm）", 3.0)],
    "flange_plate": [("diameter_mm", "外径（mm）", 50.0), ("thickness_mm", "板厚（mm）", 5.0)],
}
PORTS = {
    "link": [("end_a", "A 端孔组（左端）"), ("end_b", "B 端孔组（右端）")],
    "u_bracket": [("side_a", "侧板孔组（接输出舵盘）"), ("side_b", "侧板孔组（接惰轮舵盘）"), ("base", "底面安装孔")],
    "flange_plate": [("face_a", "底面孔组（下面，例如固定到桌面）"), ("face_b", "顶面孔组（上面，例如接舵机）")],
}
MATERIALS = [("aluminum_alloy", "铝合金"), ("steel", "钢")]
PATTERNS = [("circle", "分度圆"), ("rect", "矩形 4 孔"), ("mate", "照对接端口")]


class FormError(ValueError):
    pass


@dataclass(frozen=True)
class Mate:
    ref: str          # “组件id.端口id”
    label: str        # 列表里显示的文字


def mates(components: Iterable[Mapping]) -> list[Mate]:
    """库里能照抄的机械端口：法兰与安装面，带孔组数据的（按配套件定制的不列）"""
    out = []
    for c in components:
        for p in c.get("ports", []):
            if p.get("type") not in ("mechanical.flange", "mechanical.mount_face") or p.get("configurable"):
                continue
            try:
                h = S.mating(p)
            except S.StructuralError:
                continue
            what = (f"{h.count} × " + (f"Ø{h.diameter_mm:g}" if h.kind == "through" else h.thread)
                    + (f" @ PCD {h.pcd_mm:g}" if h.pattern == "circle" else f" @ {h.pitch_x_mm:g} × {h.pitch_y_mm:g}"))
            out.append(Mate(f"{c['id']}.{p['id']}", f"{c.get('model', c['id'])} · {p['id']}（本件开 {what}）"))
    return sorted(out, key=lambda m: m.label)


def actuators(components: Iterable[Mapping]) -> list[tuple[str, str]]:
    """能按它生成 U 型支架的执行器：有同轴、反向的输出与惰轮法兰（id, 型号）"""
    out = []
    for c in components:
        try:
            S.coaxial_flanges(c)
        except S.StructuralError:
            continue
        out.append((c["id"], c.get("model", c["id"])))
    return sorted(out, key=lambda x: x[1])


def _num(text: str, what: str) -> float:
    try:
        return float(str(text).strip())
    except ValueError as exc:
        raise FormError(f"{what} 要填数字") from exc


def hole_arg(pattern: str, fields: Mapping[str, str], what: str) -> dict:
    """一个端口的孔组入参。fields：pcd、count、pitch_x、pitch_y、hole（孔径数字或螺纹如 M3）、offset、center（中心孔径，可空）、mate"""
    if pattern == "mate":
        if not fields.get("mate"):
            raise FormError(f"{what}：选一个对接端口")
        return {"mate": fields["mate"]}
    hole = str(fields.get("hole", "")).strip()
    if not hole:
        raise FormError(f"{what}：填孔径（如 2.9）或螺纹（如 M3）")
    h = {"thread": hole.upper()} if hole[:1] in "Mm" else {"diameter_mm": _num(hole, f"{what}孔径")}
    if pattern == "circle":
        out = {"pcd_mm": _num(fields.get("pcd", ""), f"{what}分度圆"),
               "count": int(_num(fields.get("count", ""), f"{what}孔数")),
               "offset_deg": _num(fields.get("offset", "0") or "0", f"{what}角度"), **h}
        if str(fields.get("center", "")).strip():                       # 中心孔可不填（ADR-0142 第 7 节七）
            out["center_hole_mm"] = _num(fields["center"], f"{what}中心孔径")
        return out
    if pattern == "rect":
        return {"pitch_x_mm": _num(fields.get("pitch_x", ""), f"{what}孔距 x"),
                "pitch_y_mm": _num(fields.get("pitch_y", ""), f"{what}孔距 y"), **h}
    raise FormError(f"{what}：孔位形式只能是分度圆、矩形或照对接端口")


def tool_args(kind: str, dims: Mapping[str, str], holes: Mapping[str, tuple[str, Mapping[str, str]]],
              material: str = "aluminum_alloy", for_actuator: str | None = None, end_b_opposite: bool = False) -> dict:
    """填好的表单 → generate_structural 的入参。按执行器生成 U 型支架时不要内距和两侧孔组"""
    names = {k: label for k, label, _ in DIMENSIONS[kind]}
    skip = {"inner_width_mm"} if (kind == "u_bracket" and for_actuator) else set()
    d = {k: _num(dims.get(k, ""), names[k]) for k in names if k not in skip}
    ports = [(p, label) for p, label in PORTS[kind] if not (for_actuator and kind == "u_bracket" and p.startswith("side_"))]
    h = {p: hole_arg(holes[p][0], holes[p][1], label) for p, label in ports}
    args: dict = {"kind": kind, "dimensions": d, "holes": h, "material": material}
    if kind == "u_bracket" and for_actuator:
        args["for_actuator"] = for_actuator
    if kind == "link" and end_b_opposite:
        args["end_b_opposite"] = True
    return args

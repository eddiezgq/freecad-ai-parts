"""按尺寸生成孔系组合夹具元件（ADR-0164 第 1a 步）。

元件尺寸由人或企业给出（每个参数 method: computed，source.formula 写明来历）；孔系（孔距、定位孔径、螺纹）
同样由人给，或第 1b 步起取自登记过的厂商目录。同一输入结果相同。尺寸不合格时抛出 FixtureError 说明原因，不猜尺寸。
不算质量：元件的质量要按真实形状（槽、孔、倒角）算，第一版不写这个字段（缺数据就不写）。

坐标（ADR-0164 第 2a 节）：原点在安装面（底面）中心，z 向上；外形 x 向为长、y 向为宽。
- 孔网（grid）：孔数取 floor(边长 / 孔距)（至少 1），孔网在面内居中；面内方向按 plane_axes（右手，u × v = 外法向）；
  端口原点在第一个孔（u、v 都最小），轴向为面外法向。
- 装到孔网上的一面（mount）：位置与同一面上的孔网格点相同（底面朝下，轴向 −z）。
- 基础板没有 mount；角铁、方箱的工作面孔网在侧面或顶面。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass

from engine.workholding import tables

VENDOR = "freecad-ai-parts (generated)"
NOTE = "按尺寸生成的夹具元件（ADR-0164 第 1a 步）；尺寸、孔系由人给出，用前按实物或厂商目录复核"
MATERIAL_TEXT = {"steel": "钢", "cast_iron": "铸铁", "aluminum_alloy": "铝合金"}
KIND_TEXT = {
    "base_plate": "基础板", "base_angle": "基础角铁", "base_cube": "方箱",
    "support_block": "支承块", "spacer": "垫块", "adjustable_support": "可调支承",
    "locating_pin_round": "圆柱定位销", "locating_pin_diamond": "菱形定位销", "locating_plate": "定位板",
    "v_block": "V 形块", "stop": "挡块",
    "clamp_strap": "压板", "side_clamp": "侧压器", "toggle_clamp": "快速夹钳",
    "connection_plate": "连接板",
    "hydraulic_swing_clamp": "液压转角缸", "hydraulic_block_cylinder": "液压块式缸",
    "pneumatic_swing_clamp": "气动转角缸", "pneumatic_cylinder": "气动直压缸", "hydraulic_work_support": "液压支撑",
    "rest_pad": "支承钉",
}
# 只从厂商目录入库、没有当场生成器的种类（ADR-0205）：拼装搜索认得，生成器不生成
CATALOG_KINDS = ("rest_pad",)
KINDS = tuple(k for k in KIND_TEXT if k not in CATALOG_KINDS)
STACKABLE = ("support_block", "spacer", "connection_plate")          # mount + grid_top
SINGLE = ("adjustable_support", "locating_pin_round", "locating_pin_diamond", "locating_plate", "v_block", "stop",
          "clamp_strap", "side_clamp", "toggle_clamp", "hydraulic_swing_clamp", "hydraulic_block_cylinder",
          "pneumatic_swing_clamp", "pneumatic_cylinder", "hydraulic_work_support", "rest_pad")    # 只有 mount
PIN_MOUNT = ("locating_pin_round", "locating_pin_diamond")
MANUAL_CLAMPS = ("clamp_strap", "side_clamp", "toggle_clamp")
SWING = ("hydraulic_swing_clamp", "pneumatic_swing_clamp")
POWERED_CLAMPS = (*SWING, "hydraulic_block_cylinder", "pneumatic_cylinder")
CLAMP_KINDS = (*MANUAL_CLAMPS, *POWERED_CLAMPS)
# 气动、液压元件的驱动方式由种类定（ADR-0164 第 9 节）；手动压紧件不写这个参数（第 1a 步的元件不变）
ACTUATION = {"hydraulic_swing_clamp": "hydraulic", "hydraulic_block_cylinder": "hydraulic",
             "pneumatic_swing_clamp": "pneumatic", "pneumatic_cylinder": "pneumatic", "hydraulic_work_support": "hydraulic"}
ACTUATION_TEXT = {"manual": "手动", "pneumatic": "气动", "hydraulic": "液压"}
# 装在哪一层（ADR-0177 第 2 条）：基础件、连接板是基础层；直接碰工件定位、支承的是接触层；压紧件、气液压缸是夹持层。
# 每个能生成的种类都要在表里（测试核对），不给默认值，免得以后加的种类被悄悄归错层
LAYER = {"base_plate": "base", "base_angle": "base", "base_cube": "base", "connection_plate": "base",
         **dict.fromkeys(("support_block", "spacer", "adjustable_support", "hydraulic_work_support", "locating_pin_round",
                          "locating_pin_diamond", "locating_plate", "v_block", "stop"), "contact"),
         **dict.fromkeys(("clamp_strap", "side_clamp", "toggle_clamp", "hydraulic_swing_clamp", "hydraulic_block_cylinder",
                          "pneumatic_swing_clamp", "pneumatic_cylinder"), "holding")}


class FixtureError(ValueError):
    """生成不了元件；消息说明原因。"""


@dataclass(frozen=True)
class HoleSystem:
    """一套孔系：孔距、定位孔直径，可选螺纹、公差带、名称。source 写明来历（人给的，或登记的目录）。"""

    pitch_x_mm: float
    pitch_y_mm: float
    bore_d_mm: float
    thread: str | None = None
    fit: str | None = None
    name: str | None = None
    source: str = "人给的孔系"


def _pv(value, formula: str) -> dict:
    return {"value": value, "source": {"formula": formula}, "method": "computed", "confidence": 1.0,
            "reviewed": False}


def _r(x: float) -> float:
    return round(float(x), 6)


def _fmt(x: float) -> str:
    return f"{x:g}"


def grid_layout(length_mm: float, width_mm: float, hs: HoleSystem) -> tuple[int, int, float, float]:
    """面内孔网：(count_x, count_y, 第一个孔的 x, 第一个孔的 y)，坐标相对面中心；孔网居中"""
    nx = max(1, math.floor(length_mm / hs.pitch_x_mm + 1e-9))
    ny = max(1, math.floor(width_mm / hs.pitch_y_mm + 1e-9))
    return nx, ny, -(nx - 1) * hs.pitch_x_mm / 2, -(ny - 1) * hs.pitch_y_mm / 2


def _system_spec(hs: HoleSystem) -> dict:
    spec = {"locating_bore_diameter_mm": _pv(hs.bore_d_mm, hs.source)}
    if hs.thread:
        spec["thread"] = _pv(hs.thread, hs.source)
    if hs.fit:
        spec["locating_fit"] = _pv(hs.fit, hs.source)
    if hs.name:
        spec["system_name"] = _pv(hs.name, hs.source)
    return spec


def _grid_port(pid: str, hs: HoleSystem, length_mm: float, width_mm: float, center, normal) -> dict:
    """面中心 center、外法向 normal 的孔网；面内方向按 plane_axes，length_mm 沿 u、width_mm 沿 v"""
    u, v = plane_axes(normal)
    nx, ny, x0, y0 = grid_layout(length_mm, width_mm, hs)
    origin = [_r(center[k] + x0 * u[k] + y0 * v[k]) for k in range(3)]
    spec = {"role": _pv("grid", "孔网面"), "pitch_x_mm": _pv(hs.pitch_x_mm, hs.source),
            "pitch_y_mm": _pv(hs.pitch_y_mm, hs.source),
            "count_x": _pv(nx, f"floor({_fmt(length_mm)} / {_fmt(hs.pitch_x_mm)})，孔网居中"),
            "count_y": _pv(ny, f"floor({_fmt(width_mm)} / {_fmt(hs.pitch_y_mm)})，孔网居中"), **_system_spec(hs)}
    return {"id": pid, "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": origin, "axis": [float(c) for c in normal]}, "spec": spec}


def _mount_port(hs: HoleSystem, length_mm: float, width_mm: float, kind: str, adapter: bool = False,
                holes=None) -> dict:
    """底面（外法向 −z）：位置为底面上的孔网格点，原点在第一个格点。气动、液压元件带转接板时，
    安装位置取转接板上对孔系的孔（与多孔元件相同）；逐个给了孔（holes，相对元件中心）时只取这些孔"""
    if holes:
        pts = sorted((float(x), float(y)) for x, y in holes)
        pts.sort(key=lambda q: (q[1], q[0]))
        x0, y0 = pts[0]
        positions = [[_r(x - x0), _r(y - y0)] for x, y in pts]
        nx = ny = 0
    elif kind in SINGLE and not adapter:
        nx, ny, x0, y0 = 1, 1, 0.0, 0.0
    else:
        nx, ny, x0, y0 = grid_layout(length_mm, width_mm, hs)
    if not holes:
        positions = [[_r(i * hs.pitch_x_mm), _r(j * hs.pitch_y_mm)] for j in range(ny) for i in range(nx)]
    mk = "pin" if kind in PIN_MOUNT else "locating_screw"
    spec = {"role": _pv("mount", "装到孔网上的底面"), "positions_mm": positions,
            "mount_kind": _pv(mk, {"pin": "定位销插进定位孔", "locating_screw": "定位螺钉（定位兼紧固）"}[mk]),
            **_system_spec(hs)}
    if holes:
        x0, y0 = min(((float(x), float(y)) for x, y in holes), key=lambda q: (q[1], q[0]))
    return {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [_r(x0), _r(y0), 0.0], "axis": [0.0, 0.0, -1.0]}, "spec": spec}


def _positive(**dims) -> None:
    bad = [k for k, v in dims.items() if not (isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0)]
    if bad:
        raise FixtureError(f"尺寸要为正：{'、'.join(bad)}")


def _floats(v):
    return [_floats(x) for x in v] if isinstance(v, (list, tuple)) else float(v)


def _model(kind: str, dims: list[float], ports: list[dict], material: str, extra: Mapping) -> str:
    prefix = {"base_plate": "BP", "base_angle": "BA", "base_cube": "BC", "support_block": "SB", "spacer": "SP",
              "adjustable_support": "AS", "locating_pin_round": "PR", "locating_pin_diamond": "PD",
              "locating_plate": "LP", "v_block": "VB", "stop": "ST", "clamp_strap": "CS", "side_clamp": "SC",
              "toggle_clamp": "TC", "connection_plate": "CP", "hydraulic_swing_clamp": "HS",
              "hydraulic_block_cylinder": "HB", "pneumatic_swing_clamp": "PS", "pneumatic_cylinder": "PC",
              "hydraulic_work_support": "HW"}[kind]
    digest = hashlib.sha1(json.dumps([[p["spec"], p["frame"]] for p in ports] + [material, dict(extra)],
                                     sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:6]
    return f"{prefix}-{'x'.join(_fmt(d) for d in dims)}-{digest}"


def _envelope(length_mm: float, width_mm: float, height_mm: float) -> dict:
    box = {"shape": "box", "z_start_mm": 0, "length_mm": _pv(_r(height_mm), "= 高"),
           "width_mm": _pv(_r(length_mm), "= 长"), "height_mm": _pv(_r(width_mm), "= 宽"), "label": "body"}
    return {"parts": [box]}


def element(kind: str, *, system: HoleSystem, length_mm: float, width_mm: float, height_mm: float,
            material: str = "steel", height_range_mm: tuple[float, float] | None = None,
            pin_diameter_mm: float | None = None, pin_land_width_mm: float | None = None,
            v_angle_deg: float | None = None, v_width_mm: float | None = None, clamping_force_n: float | None = None,
            clamping_force_condition: str | None = None, clamp_reach_mm: float | None = None,
            clamp_height_range_mm: tuple[float, float] | None = None, max_load_n: float | None = None,
            faces: tuple[str, ...] = ("front",), operating_pressure_range_mpa: tuple[float, float] | None = None,
            clamping_force_table=None, clamp_stroke_mm: float | None = None, swing_angle_deg: float | None = None,
            swing_direction: str | None = None, arm_length_range_mm: tuple[float, float] | None = None,
            support_load_table=None, admissible_pressure_table=None, **shape) -> dict:
    """生成一个元件（组件 dict，合乎 schema/component.schema.json 与 fixture_element 品类）。

    长、宽、高为外形（高 = 安装面到工作面）。种类专属参数只在给出时写入；定位销须给销径，菱形销还须给圆弧带宽，
    V 形块须给夹角和开口宽度，可调支承须给调节范围——这些缺了生成不了（是这些元件的身份）。厂商给的夹紧力、允许载荷
    只在人给出时写（夹紧力须同时写明工况）。角铁 faces 取 front（−y 面）；方箱 faces 取 top/front/back/left/right 中的若干。

    气动、液压元件（ADR-0164 第 9 节）：驱动方式由种类定；液压支撑和可调支承一样要给高度范围（柱塞能托到的高度）。
    工作压力范围、夹紧力表 [压力 MPa, 臂长 mm, 夹紧力 N]、承载表 [压力 MPa, 承载力 N]、压紧行程、转角缸的转角、转向、
    允许臂长只在给出时写；块式缸、直压缸的夹紧力表臂长写 0，压紧点位置用 clamp_reach_mm。
    外形（shape，见 SHAPE_PARAMS）：转角行程、缸体高与直径、法兰厚、活塞杆直径、压臂宽厚、压紧螺钉、柱塞直径，照厂商样本给。"""
    if kind not in KIND_TEXT:
        raise FixtureError(f"不认识的元件种类 {kind}")
    if material not in MATERIAL_TEXT:
        raise FixtureError(f"材料只能是 {'、'.join(MATERIAL_TEXT.values())}")
    _positive(length_mm=length_mm, width_mm=width_mm, height_mm=height_mm, pitch_x_mm=system.pitch_x_mm,
              pitch_y_mm=system.pitch_y_mm, bore_d_mm=system.bore_d_mm)
    system = HoleSystem(float(system.pitch_x_mm), float(system.pitch_y_mm), float(system.bore_d_mm), system.thread,
                        system.fit, system.name, system.source)             # 50 与 50.0 生成同一个元件
    if system.bore_d_mm >= min(system.pitch_x_mm, system.pitch_y_mm):
        raise FixtureError("定位孔直径要小于孔距")
    L, W, H = float(length_mm), float(width_mm), float(height_mm)
    params: dict = {"length_mm": _pv(L, "人给的长"), "width_mm": _pv(W, "人给的宽"),
                    "height_mm": _pv(H, "人给的高（安装面到工作面）")}
    extra: dict = {}

    if kind in PIN_MOUNT:
        if pin_diameter_mm is None:
            raise FixtureError("定位销要给工作段直径")
        _positive(pin_diameter_mm=pin_diameter_mm)
        params["pin_diameter_mm"] = _pv(float(pin_diameter_mm), "人给的销径"); extra["pin_d"] = pin_diameter_mm
        if kind == "locating_pin_diamond":
            if pin_land_width_mm is None:
                raise FixtureError("菱形定位销要给圆弧带宽")
            _positive(pin_land_width_mm=pin_land_width_mm)
            if pin_land_width_mm >= pin_diameter_mm:
                raise FixtureError("菱形销的圆弧带宽要小于销径")
            params["pin_land_width_mm"] = _pv(float(pin_land_width_mm), "人给的圆弧带宽"); extra["land"] = pin_land_width_mm
    if kind == "v_block":
        if v_angle_deg is None or v_width_mm is None:
            raise FixtureError("V 形块要给 V 形夹角和开口宽度")
        if not 0 < v_angle_deg < 180:
            raise FixtureError("V 形夹角要在 0 到 180° 之间")
        _positive(v_width_mm=v_width_mm)
        depth = v_width_mm / 2 / math.tan(math.radians(v_angle_deg) / 2)
        if v_width_mm >= W or depth >= H:
            raise FixtureError(f"V 口太大：开口 {v_width_mm:g} 要小于宽 {W:g}，深 {depth:.3g} 要小于高 {H:g}")
        params["v_angle_deg"] = _pv(float(v_angle_deg), "人给的 V 形夹角")
        params["v_width_mm"] = _pv(float(v_width_mm), "人给的 V 口开口宽度")
        extra["v"] = [v_angle_deg, v_width_mm]
    if kind in ("adjustable_support", "hydraulic_work_support"):
        if height_range_mm is None:
            raise FixtureError(f"{KIND_TEXT[kind]}要给高度调节范围")
        lo, hi = (float(x) for x in height_range_mm)
        if not 0 < lo <= hi:
            raise FixtureError("调节范围要满足 0 < 最小 ≤ 最大")
        if abs(lo - H) > 1e-9:
            raise FixtureError(f"{KIND_TEXT[kind]}的高要等于调节范围的最小值")
        params["height_range_mm"] = _pv([lo, hi], "人给的调节范围"); extra["range"] = [lo, hi]
    if clamping_force_n is not None:
        if kind not in MANUAL_CLAMPS:
            raise FixtureError("只有手动压紧件有单个夹紧力；气动、液压缸给夹紧力表")
        if not clamping_force_condition:
            raise FixtureError("夹紧力要写明工况（例如拧紧力矩），照厂商原文")
        _positive(clamping_force_n=clamping_force_n)
        params["clamping_force_n"] = {**_pv(float(clamping_force_n), "人给的夹紧力"), "condition": clamping_force_condition}
        extra["F"] = clamping_force_n
    if clamp_reach_mm is not None:
        if kind not in CLAMP_KINDS or kind in SWING:
            raise FixtureError("只有压紧件有压紧距离（转角缸给允许臂长）")
        _positive(clamp_reach_mm=clamp_reach_mm)
        params["clamp_reach_mm"] = _pv(float(clamp_reach_mm), "人给的压紧点到安装孔中心距离"); extra["reach"] = clamp_reach_mm
    if clamp_height_range_mm is not None:
        if kind not in CLAMP_KINDS:
            raise FixtureError("只有压紧件有压紧高度范围")
        lo, hi = (float(x) for x in clamp_height_range_mm)
        if not 0 < lo <= hi:
            raise FixtureError("压紧高度范围要满足 0 < 最小 ≤ 最大")
        params["clamp_height_range_mm"] = _pv([lo, hi], "人给的压紧高度范围（压紧点离元件安装面的高度）")
        extra["chr"] = [lo, hi]
    if max_load_n is not None:
        _positive(max_load_n=max_load_n)
        params["max_load_n"] = _pv(float(max_load_n), "人给的允许载荷"); extra["load"] = max_load_n
    _powered(kind, params, extra, operating_pressure_range_mpa, clamping_force_table, clamp_stroke_mm, swing_angle_deg,
             swing_direction, arm_length_range_mm, support_load_table)
    _shape(kind, params, extra, shape, L, W, H)
    if admissible_pressure_table is not None:
        if kind not in SWING:
            raise FixtureError("只有转角缸有允许压力表")
        try:
            rows = tables.check_table(admissible_pressure_table, 2, "允许压力表")
        except ValueError as exc:
            raise FixtureError(str(exc)) from None
        params["admissible_pressure_table"] = _pv([list(r) for r in rows], "人给的允许压力表：[臂长 mm, 最高压力 MPa]（照厂商样本）")
        extra["adm"] = [list(r) for r in rows]

    ports: list[dict] = []
    if kind == "base_plate":
        ports.append(_grid_port("grid_top", system, L, W, (0, 0, H), (0, 0, 1)))
    else:
        ports.append(_mount_port(system, L, W, kind, adapter=bool(shape.get("adapter_thickness_mm")),
                                 holes=_adapter_holes(shape.get("adapter_holes_mm"), shape, system, L, W)))
        if kind in STACKABLE:
            ports.append(_grid_port("grid_top", system, L, W, (0, 0, H), (0, 0, 1)))
        elif kind == "base_angle":
            if tuple(faces) != ("front",):
                raise FixtureError("角铁的工作面第一版只有 front（−y 面）")
            ports.append(_grid_port("grid_front", system, L, H, (0, -W / 2, H / 2), (0, -1, 0)))
        elif kind == "base_cube":
            faces_ok = {"top": ((0, 0, H), (0, 0, 1), L, W), "front": ((0, -W / 2, H / 2), (0, -1, 0), L, H),
                        "back": ((0, W / 2, H / 2), (0, 1, 0), L, H), "left": ((-L / 2, 0, H / 2), (-1, 0, 0), W, H),
                        "right": ((L / 2, 0, H / 2), (1, 0, 0), W, H)}
            if not faces or len(set(faces)) != len(faces) or any(f not in faces_ok for f in faces):
                raise FixtureError("方箱的工作面取 top、front、back、left、right 中不重复的若干个")
            for f in faces:
                c, n, a, b = faces_ok[f]
                ports.append(_grid_port(f"grid_{f}", system, a, b, c, n))
    extra = {k: _floats(v) for k, v in extra.items()}
    model = _model(kind, [L, W, H], ports, material, extra)
    return {
        "id": f"fixture_element.fap-generated.{model.lower()}",
        "category": "fixture_element", "vendor": VENDOR, "model": model, "status": "active", "license": "open",
        "params": {"element_kind": _pv(kind, f"人选的种类：{KIND_TEXT[kind]}"),
                   "layer": _pv(LAYER[kind], "按种类定（ADR-0177 第 2 条）"),
                   "material": _pv(material, f"人选的材料：{MATERIAL_TEXT[material]}"), **params},
        "ports": ports,
        "envelope": _envelope(L, W, H),
        "note": NOTE,
    }


def _powered(kind, params, extra, pressure, table, stroke, angle, direction, arms, load_table) -> None:
    """气动、液压元件的参数（ADR-0164 第 9 节）：只在给出时写，写之前核对"""
    def only(ok, what, name):
        if not ok:
            raise FixtureError(f"只有{what}有{name}")
    if kind in ACTUATION:
        a = ACTUATION[kind]
        params["actuation"] = _pv(a, f"种类决定：{ACTUATION_TEXT[a]}")
    if pressure is not None:
        only(kind in ACTUATION, "气动、液压元件", "工作压力范围")
        lo, hi = (float(x) for x in pressure)
        if not (math.isfinite(hi) and 0 < lo <= hi):
            raise FixtureError("工作压力范围要满足 0 < 最小 ≤ 最大")
        params["operating_pressure_range_mpa"] = _pv([lo, hi], "人给的工作压力范围（MPa）"); extra["p"] = [lo, hi]
    if table is not None:
        only(kind in POWERED_CLAMPS, "气动、液压缸", "夹紧力表")
        try:
            rows = tables.check_table(table, 3, "夹紧力表")
        except ValueError as exc:
            raise FixtureError(str(exc)) from None
        if kind in SWING and any(r[1] <= 0 for r in rows):
            raise FixtureError("转角缸的夹紧力表臂长要为正")
        if kind not in SWING and any(r[1] != 0 for r in rows):
            raise FixtureError("块式缸、直压缸的夹紧力表臂长写 0")
        params["clamping_force_table"] = _pv([list(r) for r in rows], "人给的夹紧力表：[压力 MPa, 臂长 mm, 夹紧力 N]")
        extra["table"] = [list(r) for r in rows]
    if stroke is not None:
        only(kind in POWERED_CLAMPS, "气动、液压缸", "压紧行程")
        _positive(clamp_stroke_mm=stroke)
        params["clamp_stroke_mm"] = _pv(float(stroke), "人给的压紧行程"); extra["stroke"] = stroke
    if angle is not None:
        only(kind in SWING, "转角缸", "转角")
        if not (isinstance(angle, (int, float)) and 0 < angle <= 180):
            raise FixtureError("转角要在 0 到 180° 之间")
        params["swing_angle_deg"] = _pv(float(angle), "人给的转角"); extra["swing"] = angle
    if direction is not None:
        only(kind in SWING, "转角缸", "转向")
        if direction not in ("cw", "ccw"):
            raise FixtureError("转向只能是 cw（顺时针）或 ccw（逆时针）")
        params["swing_direction"] = _pv(direction, "人给的转向（从上往下看压下时）"); extra["dir"] = 1.0 if direction == "cw" else -1.0
    if arms is not None:
        only(kind in SWING, "转角缸", "允许臂长")
        lo, hi = (float(x) for x in arms)
        if not (math.isfinite(hi) and 0 < lo <= hi):
            raise FixtureError("允许臂长要满足 0 < 最短 ≤ 最长")
        params["arm_length_range_mm"] = _pv([lo, hi], "人给的允许臂长"); extra["arm"] = [lo, hi]
    if load_table is not None:
        only(kind == "hydraulic_work_support", "液压支撑", "承载表")
        try:
            rows = tables.check_table(load_table, 2, "承载表")
        except ValueError as exc:
            raise FixtureError(str(exc)) from None
        params["support_load_table"] = _pv([list(r) for r in rows], "人给的承载表：[压力 MPa, 承载力 N]")
        extra["load_table"] = [list(r) for r in rows]


# 外形参数（ADR-0164 第 9 节）：名 → (哪些种类有, 说明)
SHAPE_PARAMS = {
    "swing_stroke_mm": (SWING, "转角行程"),
    "body_height_mm": (("hydraulic_work_support",), "缸体高"),
    "body_diameter_mm": (tuple(ACTUATION), "缸体直径"),
    "flange_thickness_mm": (tuple(ACTUATION), "法兰厚"),
    "rod_diameter_mm": (POWERED_CLAMPS, "活塞杆直径"),
    "arm_width_mm": (POWERED_CLAMPS, "压臂宽"),
    "arm_thickness_mm": (POWERED_CLAMPS, "压臂厚"),
    "contact_bolt_diameter_mm": (POWERED_CLAMPS, "压紧螺钉直径"),
    "contact_bolt_length_mm": (POWERED_CLAMPS, "压紧螺钉伸出长"),
    "plunger_diameter_mm": (("hydraulic_work_support",), "柱塞直径"),
    "adapter_thickness_mm": (tuple(ACTUATION), "转接板厚"),
    "flange_length_mm": (tuple(ACTUATION), "法兰长"),
    "flange_width_mm": (tuple(ACTUATION), "法兰宽"),
    "arm_bottom_height_mm": (POWERED_CLAMPS, "压臂底面最低高度"),
}
FLANGE_MOUNT_TEXT = {"bottom": "底法兰", "top": "上法兰"}
LIST_PARAMS = ("adapter_holes_mm", "contact_bolt_length_range_mm")       # 外形里不是单个数的


def _adapter_holes(holes, shape, hs: HoleSystem, L: float, W: float):
    """转接板上装到孔系的孔：每个 [x, y] 在转接板里、彼此相差孔距的整数倍、不重复"""
    if holes is None:
        return None
    if not shape.get("adapter_thickness_mm"):
        raise FixtureError("逐个给转接板的孔要先有转接板（转接板厚）")
    try:
        pts = [(float(x), float(y)) for x, y in holes]
    except (TypeError, ValueError):
        raise FixtureError("转接板的孔每行要 [x, y] 两个数") from None
    if not pts or len(set(pts)) != len(pts) or not all(math.isfinite(v) for q in pts for v in q):
        raise FixtureError("转接板的孔要至少一个、不重复、都是有限数")
    if any(abs(x) > L / 2 or abs(y) > W / 2 for x, y in pts):
        raise FixtureError("转接板的孔要在转接板里")
    x0, y0 = pts[0]
    for x, y in pts:
        for d, pitch in ((x - x0, hs.pitch_x_mm), (y - y0, hs.pitch_y_mm)):
            if abs(d / pitch - round(d / pitch)) > 1e-6:
                raise FixtureError("转接板的孔彼此要相差孔距的整数倍（才能都对上孔系）")
    return pts


def body_prims(L: float, W: float, H: float, g: Mapping, mount: str | None) -> list[dict]:
    """气动、液压元件不动的部分（元件坐标）：转接板（长 × 宽 × 转接板厚）、法兰、缸体。
    底法兰：法兰坐在转接板上，缸体在法兰上面；上法兰：缸体插在转接板的孔里（看不见），法兰压在转接板上。
    没给缸体直径时缸体按法兰外形的方块；没给法兰厚时整个按方块（法兰外形 × 缸体高）"""
    at = float(g.get("adapter_thickness_mm") or 0.0)
    fl, fw = float(g.get("flange_length_mm") or L), float(g.get("flange_width_mm") or W)
    ft = g.get("flange_thickness_mm")
    bd = g.get("body_diameter_mm")
    body_h = float(g.get("body_height_mm") or H)
    up = [0.0, 0.0, 1.0]

    def box(lo_z, hi_z, a=fl, b=fw):
        return {"shape": "box", "min_mm": [_r(-a / 2), _r(-b / 2), _r(lo_z)], "size_mm": [_r(a), _r(b), _r(hi_z - lo_z)]}
    out = [box(0.0, at, L, W)] if at else []
    if not ft:
        return [*out, box(at, body_h)]
    if (mount or "bottom") == "top":
        return [*out, box(body_h - ft, body_h)]
    out.append(box(at, at + ft))
    if bd:
        out.append({"shape": "cylinder", "base_mm": [0.0, 0.0, _r(at + ft)], "dir": up, "radius_mm": float(bd) / 2,
                    "length_mm": _r(body_h - at - ft)})
    else:
        out.append(box(at + ft, body_h))
    return out


def _shape(kind, params, extra, shape, L, W, H) -> None:
    unknown = sorted(set(shape) - set(SHAPE_PARAMS) - {"flange_mount", *LIST_PARAMS})
    if unknown:
        raise TypeError(f"不认识的参数：{'、'.join(unknown)}")
    mount = shape.get("flange_mount")
    holes, bolts = shape.get("adapter_holes_mm"), shape.get("contact_bolt_length_range_mm")
    got = {k: v for k, v in shape.items() if v is not None and k not in ("flange_mount", *LIST_PARAMS)}
    if holes is not None:
        if kind not in ACTUATION:
            raise FixtureError(f"{KIND_TEXT[kind]}没有转接板")
        rows = [[float(x), float(y)] for x, y in holes]
        params["adapter_holes_mm"] = _pv(rows, "人给的转接板装到孔系的孔（相对元件中心，夹具设计者做的件）")
        extra["holes"] = rows
    if bolts is not None:
        if kind not in POWERED_CLAMPS:
            raise FixtureError(f"{KIND_TEXT[kind]}没有压紧螺钉")
        lo, hi = (float(x) for x in bolts)
        if not (math.isfinite(hi) and 0 <= lo <= hi):
            raise FixtureError("压紧螺钉伸出范围要满足 0 ≤ 最短 ≤ 最长")
        if "contact_bolt_length_mm" in got:
            raise FixtureError("压紧螺钉伸出给固定值或可调范围，二选一")
        if "arm_bottom_height_mm" not in got:
            raise FixtureError("压紧螺钉伸出可调时要给压臂底面最低高度（压紧行程走到底时）")
        params["contact_bolt_length_range_mm"] = _pv([lo, hi], "人给的压紧螺钉伸出可调范围（照厂商样本）")
        extra["bolts"] = [lo, hi]
    for k, v in got.items():
        kinds, text = SHAPE_PARAMS[k]
        if kind not in kinds:
            raise FixtureError(f"{KIND_TEXT[kind]}没有{text}")
        if k == "contact_bolt_length_mm":                 # 0 表示没有压紧螺钉、压臂直接压
            if not (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0):
                raise FixtureError("压紧螺钉伸出长要为不小于 0 的有限数")
        else:
            _positive(**{k: v})
    body_h = got.get("body_height_mm", H)
    if body_h > H + 1e-9:
        raise FixtureError("缸体高不能超过元件的高（液压支撑柱塞最低时的高度）")
    fl, fw = got.get("flange_length_mm", L), got.get("flange_width_mm", W)
    if fl > L + 1e-9 or fw > W + 1e-9:
        raise FixtureError("法兰不能比元件（转接板）的长、宽大")
    if ("flange_length_mm" in got or "flange_width_mm" in got) and "adapter_thickness_mm" not in got:
        raise FixtureError("法兰长、宽另写只在有转接板时用（没有转接板时法兰外形就是元件的长 × 宽）")
    if "body_diameter_mm" in got:
        if "flange_thickness_mm" not in got:
            raise FixtureError("圆柱缸体要同时给法兰厚（缸体坐在法兰上）")
        if got["body_diameter_mm"] > min(fl, fw) + 1e-9:
            raise FixtureError("缸体直径不能大于法兰的长、宽")
    at, ft = got.get("adapter_thickness_mm", 0.0), got.get("flange_thickness_mm", 0.0)
    if mount is not None:
        if kind not in ACTUATION:
            raise FixtureError(f"{KIND_TEXT[kind]}没有法兰位置")
        if mount not in FLANGE_MOUNT_TEXT:
            raise FixtureError("法兰位置只能是 bottom（底法兰）或 top（上法兰）")
    if mount == "top":
        if not (at and ft) or abs(body_h - ft - at) > 1e-6:
            raise FixtureError("上法兰：要给转接板厚和法兰厚，且法兰压在转接板上（缸体高 = 转接板厚 + 法兰厚）")
    elif at + ft >= body_h:
        raise FixtureError("转接板厚加法兰厚要小于缸体高")
    if got.get("contact_bolt_diameter_mm", 0) > got.get("arm_width_mm", math.inf):
        raise FixtureError("压紧螺钉直径不能大于压臂宽")
    if got.get("plunger_diameter_mm", 0) > got.get("body_diameter_mm", min(L, W)) + 1e-9:
        raise FixtureError("柱塞直径不能大于缸体")
    for k in SHAPE_PARAMS:
        if k in got:
            src = "人给的转接板厚（夹具设计者做的件）" if k == "adapter_thickness_mm" else f"人给的{SHAPE_PARAMS[k][1]}（照厂商样本）"
            params[k] = _pv(float(got[k]), src)
            extra[k] = got[k]
    if mount is not None:
        params["flange_mount"] = _pv(mount, f"人给的法兰位置：{FLANGE_MOUNT_TEXT[mount]}（照厂商样本）")
        extra["fm"] = 1.0 if mount == "top" else 0.0


# ---------------------------------------------------------------- 按自己的参数重算（存盘后恢复时核对）

def regenerate(comp: Mapping) -> dict:
    """按元件自己记下的参数和端口重新生成一遍（打开文档恢复生成件时核对没被改过）。
    孔系取自孔网端口；只有一个安装位置的元件（定位件、压紧件等）孔距不影响结果，取比定位孔大的任意值。"""
    p = {k: v["value"] for k, v in comp["params"].items()}
    ports = {q["id"]: q for q in comp["ports"]}
    grid = next((q for q in comp["ports"] if q["spec"]["role"]["value"] == "grid"), None)
    spec = (grid or ports["mount"])["spec"]
    sv = {k: (v["value"] if isinstance(v, Mapping) else v) for k, v in spec.items()}
    src = next(iter(spec["locating_bore_diameter_mm"]["source"].values()))
    if grid is not None:
        px, py = float(sv["pitch_x_mm"]), float(sv["pitch_y_mm"])
    else:                                      # 只有安装面：孔距从安装位置量；只有一个孔的方向取大于边长的任意值
        pos = ports["mount"]["spec"]["positions_mm"]
        pos = pos.get("value") if isinstance(pos, Mapping) else pos
        dx = sorted({float(a) for a, _ in pos})
        dy = sorted({float(b) for _, b in pos})
        px = dx[1] - dx[0] if len(dx) > 1 else float(p["length_mm"]) + 1.0
        py = dy[1] - dy[0] if len(dy) > 1 else float(p["width_mm"]) + 1.0
        px, py = max(px, 2.0 * float(sv["locating_bore_diameter_mm"]) + 1.0), max(py, 2.0 * float(sv["locating_bore_diameter_mm"]) + 1.0)
    hs = HoleSystem(px, py, float(sv["locating_bore_diameter_mm"]), sv.get("thread"), sv.get("locating_fit"),
                    sv.get("system_name"), src)
    kw: dict = {}
    for name in ("pin_diameter_mm", "pin_land_width_mm", "v_angle_deg", "v_width_mm", "clamp_reach_mm", "max_load_n",
                 "clamp_stroke_mm", "swing_angle_deg", "swing_direction", "clamping_force_table", "support_load_table",
                 "admissible_pressure_table", "flange_mount", *LIST_PARAMS,
                 *SHAPE_PARAMS):
        if name in p:
            kw[name] = p[name]
    if "height_range_mm" in p:
        kw["height_range_mm"] = tuple(p["height_range_mm"])
    for name in ("clamp_height_range_mm", "operating_pressure_range_mpa", "arm_length_range_mm"):
        if name in p:
            kw[name] = tuple(p[name])
    if "clamping_force_n" in p:
        kw["clamping_force_n"] = p["clamping_force_n"]
        kw["clamping_force_condition"] = comp["params"]["clamping_force_n"].get("condition")
    if p["element_kind"] == "base_cube":
        kw["faces"] = tuple(q["id"].removeprefix("grid_") for q in comp["ports"] if q["id"].startswith("grid_"))
    return element(p["element_kind"], system=hs, length_mm=p["length_mm"], width_mm=p["width_mm"],
                   height_mm=p["height_mm"], material=p["material"], **kw)


# ---------------------------------------------------------------- 造实体（显示、干涉用）

HOLE_SHOW_DEPTH = 1.5   # 孔网的孔只做显示：深 1.5 × 定位孔径（不超过元件高）；孔深厂商另有规定，这里不用于任何判定


def _p(comp: Mapping, name: str) -> float | None:
    pv = comp["params"].get(name)
    return None if pv is None else pv["value"]


def powered_parts(comp: Mapping, reach: float | None = None, press_z: float | None = None, arm_deg: float = 0.0,
                  lift: float = 0.0, bolt: float | None = None) -> list[dict]:
    """气动、液压元件的真实外形（元件坐标）：法兰 + 圆柱缸体（没给直径时为长 × 宽的方块缸体），
    缸：活塞杆、压臂（转轴一端为半圆）、压紧螺钉；液压支撑：柱塞。外形参数缺哪项就不画那一部分。
    reach、press_z：压臂长和压紧点高度（离安装面），默认取允许臂长或压紧距离的最小值、压紧高度范围的最小值；
    arm_deg、lift：压臂绕缸轴转过的角度（逆时针为正）和抬起高度（动画用）"""
    kind = comp["params"]["element_kind"]["value"]
    L, W, H = (float(_p(comp, k)) for k in ("length_mm", "width_mm", "height_mm"))
    g = {k: _p(comp, k) for k in SHAPE_PARAMS}
    up = [0.0, 0.0, 1.0]
    body_h = float(g["body_height_mm"] or H)
    out = body_prims(L, W, H, g, _p(comp, "flange_mount"))
    if kind == "hydraulic_work_support":
        if not any(g.values()):
            return [{"shape": "cylinder", "base_mm": [0.0, 0.0, 0.0], "dir": up, "radius_mm": min(L, W) / 2,
                     "length_mm": H}]                    # 没给外形：画成整根圆柱（只是显示）
        if g["plunger_diameter_mm"] and H > body_h:
            out.append({"shape": "cylinder", "base_mm": [0.0, 0.0, body_h], "dir": up,
                        "radius_mm": float(g["plunger_diameter_mm"]) / 2, "length_mm": _r(H - body_h)})
        return out
    if not (g["rod_diameter_mm"] and g["arm_width_mm"] and g["arm_thickness_mm"]):
        return out
    if reach is None:
        arms = _p(comp, "arm_length_range_mm")
        reach = float(arms[0]) if arms else float(_p(comp, "clamp_reach_mm") or 0.0)
    br = _p(comp, "contact_bolt_length_range_mm")
    if bolt is None:                              # 伸出量：给了用给的，固定值，可调时取中间（只是显示）
        bolt = float(g["contact_bolt_length_mm"] or 0.0) if not br else (float(br[0]) + float(br[1])) / 2
    if press_z is None:
        hr = _p(comp, "clamp_height_range_mm")
        m, st = g.get("arm_bottom_height_mm"), _p(comp, "clamp_stroke_mm")
        press_z = (float(hr[0]) if hr else m + (st or 0.0) / 2 - bolt if m else body_h + float(g["arm_thickness_mm"]))
    aw, at = float(g["arm_width_mm"]), float(g["arm_thickness_mm"])
    z_arm = press_z + bolt + lift
    if z_arm > body_h:
        out.append({"shape": "cylinder", "base_mm": [0.0, 0.0, body_h], "dir": up, "radius_mm": float(g["rod_diameter_mm"]) / 2,
                    "length_mm": _r(z_arm + at / 2 - body_h)})
    a = math.radians(arm_deg)
    u = (math.cos(a), math.sin(a))
    out.append({"shape": "bar", "start_mm": [0.0, 0.0, _r(z_arm)], "end_mm": [_r(reach * u[0]), _r(reach * u[1]), _r(z_arm)],
                "width_mm": aw, "height_mm": at})
    if bolt > 0 and g["contact_bolt_diameter_mm"]:
        out.append({"shape": "cylinder", "base_mm": [_r(reach * u[0]), _r(reach * u[1]), _r(press_z + lift)], "dir": up,
                    "radius_mm": float(g["contact_bolt_diameter_mm"]) / 2, "length_mm": _r(bolt)})
    return out


def solid(comp: Mapping) -> dict:
    """造实体用的描述：{"add": [...], "cut": [...]}，元素为 box（min_mm、size_mm）、cylinder（base_mm、dir、
    radius_mm、length_mm）、prism（在 y–z 面内的多边形 points_yz_mm，沿 x 从 x0_mm 拉伸 length_mm）。
    外形按种类：板块类为长方体；V 形块减去 V 槽；定位销为圆柱（菱形销切去两侧，留圆弧带）；可调支承、支承钉为圆柱（支承钉直径取长、宽中小的，即六角对角，偏保守）。
    角铁、方箱按外形实体（不区分立板、底板和内腔），用于干涉判定时偏保守。孔网的孔只做显示（HOLE_SHOW_DEPTH）。"""
    kind = comp["params"]["element_kind"]["value"]
    L, W, H = (float(_p(comp, k)) for k in ("length_mm", "width_mm", "height_mm"))
    add: list[dict] = []
    cut: list[dict] = []
    if kind in ("locating_pin_round", "locating_pin_diamond"):
        d = float(_p(comp, "pin_diameter_mm"))
        add.append({"shape": "cylinder", "base_mm": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "radius_mm": d / 2,
                    "length_mm": H})
        if kind == "locating_pin_diamond":
            b = float(_p(comp, "pin_land_width_mm"))
            # 菱形销：圆弧带在 ±x 两侧（宽 b），y 向两侧切掉
            for y0 in (b / 2, -d / 2 - 1.0):
                cut.append({"shape": "box", "min_mm": [_r(-d / 2 - 1.0), _r(y0), -1.0],
                            "size_mm": [_r(d + 2.0), _r(d / 2 + 1.0 - b / 2), _r(H + 2.0)]})
    elif kind in ACTUATION:
        add += powered_parts(comp)
    elif kind in ("adjustable_support", "rest_pad"):
        add.append({"shape": "cylinder", "base_mm": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0],
                    "radius_mm": min(L, W) / 2, "length_mm": H})
    else:
        add.append({"shape": "box", "min_mm": [_r(-L / 2), _r(-W / 2), 0.0], "size_mm": [L, W, H]})
        if kind == "v_block":
            a, w = float(_p(comp, "v_angle_deg")), float(_p(comp, "v_width_mm"))
            depth = w / 2 / math.tan(math.radians(a) / 2)
            cut.append({"shape": "prism", "x0_mm": _r(-L / 2 - 1.0), "length_mm": _r(L + 2.0),
                        "points_yz_mm": [[_r(-w / 2), H + 1.0], [_r(-w / 2), H], [0.0, _r(H - depth)], [_r(w / 2), H],
                                         [_r(w / 2), H + 1.0]]})
    for port in comp["ports"]:
        spec = port["spec"]
        if spec.get("role", {}).get("value") != "grid":
            continue
        d = spec["locating_bore_diameter_mm"]["value"]
        depth = min(HOLE_SHOW_DEPTH * d, H if port["id"] == "grid_top" else min(L, W))
        o, n = port["frame"]["origin_mm"], port["frame"]["axis"]
        u, v = plane_axes(n)
        nx, ny = spec["count_x"]["value"], spec["count_y"]["value"]
        px, py = spec["pitch_x_mm"]["value"], spec["pitch_y_mm"]["value"]
        for i in range(nx):
            for j in range(ny):
                c = [o[k] + i * px * u[k] + j * py * v[k] for k in range(3)]
                cut.append({"shape": "cylinder", "base_mm": [_r(c[k] + n[k]) for k in range(3)],
                            "dir": [-float(x) for x in n], "radius_mm": d / 2, "length_mm": _r(depth + 1.0)})
    return {"add": add, "cut": cut}


def plane_axes(normal) -> tuple[tuple, tuple]:
    """孔网面内的 (u, v)（孔网的 x、y 方向），右手：u × v = 外法向。按元件坐标的外法向取：
    +z：(+x, +y)；−z：(+x, −y)；−y：(+x, +z)；+y：(−x, +z)；+x：(+y, +z)；−x：(−y, +z)。
    装到孔网上的底面（外法向 −z）的安装位置按 (+x, +y) 写：贴到孔网上后两者重合（ADR-0164 第 2a 节）。"""
    n = tuple(round(float(c)) for c in normal)
    table = {(0, 0, 1): ((1, 0, 0), (0, 1, 0)), (0, 0, -1): ((1, 0, 0), (0, -1, 0)),
             (0, -1, 0): ((1, 0, 0), (0, 0, 1)), (0, 1, 0): ((-1, 0, 0), (0, 0, 1)),
             (1, 0, 0): ((0, 1, 0), (0, 0, 1)), (-1, 0, 0): ((0, -1, 0), (0, 0, 1))}
    if n not in table:
        raise FixtureError(f"孔网面的法向要沿坐标轴，收到 {normal}")
    u, v = table[n]
    return tuple(float(c) for c in u), tuple(float(c) for c in v)

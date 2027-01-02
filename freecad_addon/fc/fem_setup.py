"""分析设置（细则-F2.5 G1）：不用 AI，在界面里手选零件的材料与材料模型、工况与组合、分析步。需要 FreeCAD，不需要界面。

规矩 ①“AI 起草可以代替手点，但手点也必须能做”：一句话起草能写出的算例（多零件、弹塑性、工况组合、谐响应、瞬态），
这里手点也能写出同样的 `fea-study/1`，同样过 `validate`。不改求解，不改 schema。

- `current(analysis)`：面板打开时的现状（零件、载荷对象、工况、组合、分析步）。
- `apply(analysis, cfg)`：写进分析节点。手建的分析由它接管（多个零件也可以）；已接管或 AI 起草的，就地改。
  AI 起草并已确认的算例被这里改过，要重新确认（同 FreeCAD 里改约束）。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from assist.i18n import tr as T


def _crack():
    from freecad_addon.fc import fem_crack

    return fem_crack


def _drop():
    from freecad_addon.fc import fem_drop

    return fem_drop


def _rotor():
    from freecad_addon.fc import fem_rotor

    return fem_rotor


def _remote():
    from freecad_addon.fc import fem_remote

    return fem_remote


def _mods():
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_flow as F

    return B, F

# 完全法瞬态在算例里也是 transient（method = direct）；界面上单列一种，参数不同（细则-F13 PR ⑥）
STEP_TYPES = ("static", "modal", "buckling", "harmonic", "random", "response_spectrum", "transient", "creep", "collapse", "fracture", "crack_growth", "rotor", "drop")
STEP_NAMES = {"static": "静力", "modal": "模态", "buckling": "屈曲", "harmonic": "谐响应", "random": "随机振动", "response_spectrum": "响应谱",
              "transient": "瞬态（模态叠加）", "transient_direct": "瞬态（完全法：可带接触、塑性）", "creep": "蠕变（逐步）", "collapse": "压溃（带初始缺陷）",
              "fracture": "断裂（裂纹会不会突然断）", "crack_growth": "裂纹扩展（还能用多少次）",
              "rotor": "转子动力学（临界转速）", "drop": "跌落"}
CASE_KINDS = ("dead", "operating", "accidental", "test", "other")
CASE_NAMES = {"dead": "自重", "operating": "工作", "accidental": "偶然（急停、冲击）", "test": "试验", "other": "其他"}
SPECS = ("hyperelastic", "creep", "isochronous", "orthotropic", "layup")     # 参数写在“参数”一栏的材料模型
OWN = ("hyperelastic", "orthotropic", "layup")                               # 其中不选材料库的
PLASTIC = ("elastic", "perfectly_plastic", "curve", *SPECS)
PLASTIC_NAMES = {"elastic": "线弹性", "perfectly_plastic": "理想弹塑性（屈服强度取材料库）", "curve": "弹塑性曲线（真应力—塑性应变，须写出处）",
                 "hyperelastic": "超弹性（橡胶；不选材料库）", "creep": "蠕变（逐步算，配“蠕变”分析步）", "isochronous": "长期模量（等时应力—应变曲线）",
                 "orthotropic": "各向异性（实体；不选材料库）", "layup": "铺层（壳；不选材料库）"}


class SetupError(ValueError):
    pass


KIND_NAMES = {"solid": "实体", "shell": "壳", "beam": "梁"}
SHELL_ELEMENTS = {"S6": "二次三角形（S6）", "S8R": "二次四边形缩减积分（S8R）"}
_SEC_KEYS = (("width_mm", "宽"), ("height_mm", "高"), ("wall_mm", "壁厚"))


def format_section(sec: dict | None) -> str:
    """梁截面 → 面板“截面”一栏的文字（按界面语言）。只写 FEM 的梁截面对象表达不了的：箱形整套、矩形的方向（细则-F5b 决定 2）"""
    if not sec:
        return ""
    ori = sec.get("orientation")
    o = f"{T('方向')}={','.join(f'{float(x):g}' for x in ori)}" if ori else ""
    if sec.get("shape") == "box":
        return "; ".join([T("箱形"), *(f"{T(t)}={float(sec[k]):g}" for k, t in _SEC_KEYS), *([o] if o else [])])
    if sec.get("shape") == "rect":
        return o
    return ""


def _sec_names() -> dict:
    """“截面”一栏认的名字：中文、英文都认"""
    from assist import i18n

    out = {}
    for k, t in (*_SEC_KEYS, ("orientation", "方向")):
        out[t] = out[i18n.t(t, "en").lower()] = k
    return out


def parse_section(text: str) -> dict:
    """面板“截面”一栏 → {"shape": "box", …} 或 {"orientation": […]}；空 = {}（照 FEM 的梁截面对象）"""
    t = (text or "").replace("；", ";").replace("，", ",").strip()
    if not t:
        return {}
    parts = [x.strip() for x in t.split(";") if x.strip()]
    out: dict = {}
    if parts and parts[0].lower() in ("箱形", "box"):
        out["shape"] = "box"
        parts = parts[1:]
    names = _sec_names()
    for x in parts:
        if "=" not in x:
            raise SetupError(f"截面“{x}”要写成 名字=值（宽、高、壁厚、方向）")
        k, v = (y.strip() for y in x.split("=", 1))
        k = k if k in names else k.lower()
        if k not in names:
            raise SetupError(f"截面没有“{k}”（可写：宽、高、壁厚、方向）")
        try:
            if names[k] == "orientation":
                vec = [float(y) for y in v.split(",")]
                if len(vec) != 3 or not any(vec):
                    raise ValueError
                out["orientation"] = vec
            else:
                out[names[k]] = float(v)
                if out[names[k]] <= 0:
                    raise ValueError
        except ValueError:
            raise SetupError(f"截面“{k}”的值“{v}”写得不对") from None
    if out.get("shape") == "box":
        miss = [t for k, t in (*_SEC_KEYS, ("orientation", "方向")) if k not in out]
        if miss:
            raise SetupError("箱形截面要填齐：" + "、".join(miss))
        if out["wall_mm"] * 2 >= min(out["width_mm"], out["height_mm"]):
            raise SetupError("箱形截面的壁厚要小于宽、高的一半")
    elif set(out) - {"orientation"}:
        raise SetupError("宽、高、壁厚只给箱形填；矩形、圆、管的尺寸在 FEM 的“梁截面”对象里改，这里只填矩形的方向")
    return out


# 分析步参数：（schema 键, 界面上的名字, 类型）。物理参数（阻尼比、频率范围、时间）不给缺省值，由人填；不填的可选项不写
PARAMS = {
    "static": (("large_deformation", "大变形", "bool"), ("combination", "组合", "str"), ("contact_solver", "接触解法", "contact_solver")),
    "modal": (("n_modes", "阶数", "int"), ("prestress", "预应力", "bool")),
    "buckling": (("n_modes", "阶数", "int"),),
    "harmonic": (("f_min_hz", "最低频率 Hz", "float"), ("f_max_hz", "最高频率 Hz", "float"), ("damping_ratio", "阻尼比", "float"),
                 ("n_points", "点数", "int"), ("n_modes", "模态数", "int")),
    "random": (("direction", "方向", "vec3"), ("asd", "功率谱表 频率 Hz:(m/s²)²/Hz", "pairs:frequency_hz,asd_m2_s4_per_hz"),
               ("damping_ratio", "阻尼比", "float"), ("n_modes", "模态数", "int")),
    "response_spectrum": (("spectrum", "谱表 频率 Hz:加速度 m/s²", "pairs:frequency_hz,accel_m_s2"), ("damping_ratio", "阻尼比", "float"),
                          ("directions", "方向", "dirs"), ("mode_combination", "各阶合并", "cqc"), ("missing_mass", "补缺失质量", "yesno"),
                          ("zpa_m_s2", "零周期加速度 m/s²", "float"), ("n_modes", "模态数", "int")),
    "transient_direct": (("end_time_s", "结束时间 s", "float"), ("time_step_s", "输出间隔 s", "float"), ("max_increment_s", "步长上限 s", "float"),
                         ("shortest_period_s", "最短周期 s", "period"), ("amplitude", "幅值表 时间:系数", "amp"),
                         ("rayleigh", "瑞利阻尼 阻尼比,频率1,频率2", "rayleigh"), ("large_deformation", "大变形", "bool"),
                         ("increment_check", "步长核查", "yesno"), ("initial_velocity", "起步速度 m/s 零件:x,y,z", "velocity")),
    # 跌落（细则-F20）：时长、输出间隔、步长上限不写由程序定
    "drop": (("drop_height_mm", "跌落高度 mm", "float"), ("impact_speed_m_s", "撞击速度 m/s", "float"), ("down", "朝下方向", "vec3"), ("friction", "摩擦系数", "float"),
             ("end_time_s", "结束时间 s", "float"), ("time_step_s", "输出间隔 s", "float"), ("max_increment_s", "步长上限 s", "float"),
             ("rayleigh", "瑞利阻尼 阻尼比,频率1,频率2", "rayleigh"), ("increment_check", "步长核查", "yesno")),
    "transient": (("end_time_s", "结束时间 s", "float"), ("time_step_s", "时间步长 s", "float"), ("damping_ratio", "阻尼比", "float"),
                  ("amplitude", "幅值表 时间:系数", "amp"), ("n_modes", "模态数", "int")),
    "creep": (("duration_h", "保持时间 h", "float"), ("max_increment_h", "步长上限 h", "float"), ("increment_check", "步长核查", "yesno"),
              ("large_deformation", "大变形", "bool")),
    # 压溃（细则-F15 决定 3）：缺陷幅值没有缺省值，要写依据
    "collapse": (("amplitude_mm", "缺陷幅值 mm", "float"), ("basis", "幅值依据", "str"), ("required_factor", "所需系数", "float"),
                 ("max_load_factor", "最大加载倍数", "float"), ("sensitivity", "敏感度核查", "yesno")),
    # 断裂、裂纹扩展（细则-F16）：裂纹在裂纹表里定
    "fracture": (("crack", "裂纹", "str"), ("required_factor", "所需系数", "float"), ("compute_limit", "算塑性极限", "bool"), ("time_limit_s", "塑性极限时限 s", "float"),
                 ("limit_factor", "塑性极限倍数", "float"), ("limit_basis", "塑性极限依据", "str")),
    "crack_growth": (("crack", "裂纹", "str"), ("min_over_max", "最小载荷比最大载荷", "float"), ("cycles_required", "要求次数", "float"),
                     ("inspection_factor", "检查间隔系数", "float"), ("growth_step", "每步长大比例", "float"), ("step_check", "步长核查", "yesno"),
                     ("size_sensitivity", "初始尺寸核查", "yesno")),
    # 转子动力学（细则-F18）：盘、轴承、不平衡量在转子表里填
    "rotor": (("axis_origin", "轴线上一点 mm", "vec3"), ("axis_dir", "轴线方向", "vec3"), ("max_speed_rpm", "最高转速 转/分", "float"),
              ("operating_speed_rpm", "工作转速 转/分", "speeds"), ("required_margin_ratio", "要求的距离（比值）", "float"),
              ("x_dir", "x 方向", "vec3"), ("n_modes", "模态数", "int")),
}
PERIOD_PARTS = 20            # 完全法：步长上限 = 最短周期 / 20


def step_kind(step: dict) -> str:
    """分析步 → 界面上的类型"""
    return "transient_direct" if step.get("type") == "transient" and step.get("method") == "direct" else step.get("type")


def step_of(kind: str, params: dict) -> dict:
    """界面上的类型与参数 → 分析步（不含编号）"""
    if kind == "collapse":
        p = dict(params)
        miss = [t for k, t in (("amplitude_mm", "缺陷幅值 mm"), ("basis", "幅值依据")) if not p.get(k)]
        if miss:
            raise SetupError(f"压溃分析要写{'、'.join(miss)}（加工或安装的公差、实测值；没有缺省值）")
        return {"type": "collapse", "imperfection": {"amplitude_mm": p.pop("amplitude_mm"), "basis": p.pop("basis")}, **p}
    if kind == "fracture":
        p = dict(params)
        cal, sec, f, basis = p.pop("compute_limit", None), p.pop("time_limit_s", None), p.pop("limit_factor", None), p.pop("limit_basis", None)
        if cal and f:
            raise SetupError("塑性极限载荷由程序算、由人给，只写一样")
        if f and not basis:
            raise SetupError("写了塑性极限倍数，就要写塑性极限依据（手册公式、另算的结果）")
        ll = {"method": "given", "factor": f, "basis": basis} if f else {"method": "compute", **({"time_limit_s": sec} if sec else {})} if cal else None
        return {"type": "fracture", **p, **({"limit_load": ll} if ll else {})}
    if kind == "rotor":
        return _rotor().step_params(params)
    if kind == "drop":
        return _drop().step_params(params)
    if kind == "crack_growth":
        miss = [t for k, t in (("crack", "裂纹"), ("min_over_max", "最小载荷比最大载荷"), ("cycles_required", "要求次数")) if params.get(k) is None]
        if miss:
            raise SetupError(f"裂纹扩展要写{'、'.join(miss)}（最小载荷比最大载荷：从零到最大写 0，正负交替写 -1）")
    return {"type": "transient", "method": "direct", **params} if kind == "transient_direct" else {"type": kind, **params}


YES, NO = ("是", "yes", "true", "1"), ("否", "no", "false", "0", "")

# 连接单元（细则-F4 PR ④）：类型下拉里关节按种类分开；参数照分析步的写法“名字=值；…”。刚度没有缺省值，由人填
LINK_KINDS = ("spring", "bushing", "bearing", "joint:fixed", "joint:revolute", "joint:cylindrical", "joint:translational",
              "joint:spherical", "bolt")
LINK_NAMES = {"spring": "弹簧", "bushing": "衬套", "bearing": "轴承", "joint:fixed": "关节（固定）", "joint:revolute": "关节（转动）",
              "joint:cylindrical": "关节（圆柱）", "joint:translational": "关节（移动）", "joint:spherical": "关节（球铰）",
              "bolt": "螺栓（一侧 = 头部压着的面，另一侧 = 螺纹孔）"}
_AXIS, _POINT = ("axis_dir", "轴向方向", "vec3"), ("point_mm", "位置 mm", "vec3")
LINK_PARAMS = {
    "spring": (("direction", "方向", "vec3"), ("stiffness_n_per_mm", "刚度 N/mm", "float"), ("preload_n", "预载 N", "float")),
    "bushing": (("translational_stiffness_n_per_mm", "移动刚度 N/mm", "vec3"),
                ("rotational_stiffness_nmm_per_rad", "转动刚度 N·mm/rad", "vec3"), _AXIS, ("ref_dir", "参考方向", "vec3")),
    "bearing": (_AXIS, ("radial_stiffness_n_per_mm", "径向刚度 N/mm", "float"), ("axial", "轴向固定", "axial"),
                ("axial_stiffness_n_per_mm", "轴向刚度 N/mm", "float")),
    **{f"joint:{k}": ((_AXIS, _POINT) if k in ("revolute", "cylindrical", "translational") else (_POINT,))
       for k in ("fixed", "revolute", "cylindrical", "translational", "spherical")},
    # 螺栓（细则-F11 决定 1、PR ⑤）：规格查粗牙应力截面积，性能等级定弹性常数用的钢；预紧力二选一，K 没有缺省值
    "bolt": (("size", "规格", "str"), ("property_class", "性能等级", "str"), ("preload_n", "预紧力 N", "float"),
             ("tightening_torque_nm", "拧紧力矩 N·m", "float"), ("torque_coefficient", "扭矩系数 K", "float"),
             ("stress_area_mm2", "应力截面积 mm²", "float"), ("material", "螺栓材料", "str")),
}

# 温度载荷（细则-F11 决定 4、PR ⑤）：按面温度、整体均匀温度变化、带入热分析的温度场
TEMP_KINDS = ("face_temperature", "temperature", "temperature_field")
TEMP_NAMES = {"face_temperature": "按面温度（℃）", "temperature": "整体均匀温度变化（K）",
              "temperature_field": "带入热分析温度场（结果文件 | 分析步）"}
# 疲劳（细则-F11 决定 6）
FATIGUE_LOADINGS = {"": "（不算疲劳）", "fully_reversed": "正负交替（对称循环）", "pulsating": "从零到最大（脉动）",
                    "alternate_cases": "两个工况之间交替", "history": "按载荷块或历程变化（变幅）"}


def link_kind(it: dict) -> str:
    return f"joint:{it['kind']}" if it["type"] == "joint" else it["type"]


def bolt_item(params: dict) -> dict:
    """螺栓行的参数 → fea-study/1 的 bolt 条目的数值部分（不含 head / thread）。规格只认 M 数字；应力截面积不写就查
    Bossard F.004 粗牙表，查不到报缺；螺栓材料不写就按性能等级（ISO 898-1：8.8 调质中碳钢，10.9 / 12.9 调质合金钢）"""
    import re

    from analysis.fea import bolts as BT

    m = re.fullmatch(r"\s*[mM]\s*(\d+(?:\.\d+)?)\s*", str(params.get("size") or ""))
    if not m:
        raise SetupError("螺栓要写规格，如 规格=M8")
    d = float(m.group(1))
    out: dict = {"nominal_diameter_mm": d}
    area = params.get("stress_area_mm2") or BT.coarse_stress_area(f"M{m.group(1)}")
    if not area:
        raise SetupError(f"螺栓规格 M{m.group(1)} 的应力截面积查不到（表里是 M3–M24 粗牙）：写 应力截面积 mm²=…")
    out["stress_area_mm2"] = float(area)
    cls = str(params.get("property_class") or "")
    if cls:
        out["property_class"] = cls
    mat = params.get("material") or BT.CLASS_MATERIAL.get(cls)
    if not mat:
        raise SetupError("螺栓要写性能等级（8.8、10.9、12.9），或写螺栓材料（材料库牌号）")
    out["material"] = mat
    if params.get("preload_n") is not None:
        if params.get("tightening_torque_nm") is not None or params.get("torque_coefficient") is not None:
            raise SetupError("螺栓的预紧力和拧紧力矩只写一样")
        out["preload_n"] = float(params["preload_n"])
    elif params.get("tightening_torque_nm") is not None:
        if params.get("torque_coefficient") is None:
            raise SetupError("写了拧紧力矩就要写扭矩系数 K（随润滑、表面处理变，没有缺省值）")
        out["tightening_torque_nm"] = float(params["tightening_torque_nm"])
        out["torque_coefficient"] = float(params["torque_coefficient"])
    else:
        raise SetupError("螺栓要写预紧力 N，或拧紧力矩 N·m 和扭矩系数 K")
    return out


def bolt_params(it: dict) -> dict:
    """bolt 条目 → 面板上的参数（规格写回 M 数字；材料与等级对应的缺省一样时不写）"""
    from analysis.fea import bolts as BT

    out = {"size": f"M{it['nominal_diameter_mm']:g}"}
    for k in ("property_class", "preload_n", "tightening_torque_nm", "torque_coefficient"):
        if k in it:
            out[k] = it[k]
    if it.get("stress_area_mm2") and it["stress_area_mm2"] != BT.coarse_stress_area(out["size"]):
        out["stress_area_mm2"] = it["stress_area_mm2"]
    if it.get("material") and it["material"] != BT.CLASS_MATERIAL.get(str(it.get("property_class") or "")):
        out["material"] = it["material"]
    return out


def format_params(step: dict, table: dict | None = None, kind_key: str | None = None, digits: int = 6) -> str:
    """分析步 → 界面上的参数文字，如“最低频率 Hz=10；最高频率 Hz=2000；阻尼比=0.02”（英文界面用英文名、“; ”）。
    table / kind_key：连接用 LINK_PARAMS 与 link_kind(…)（细则-F4 PR ④）"""
    from assist import i18n

    en = i18n.lang() == "en"
    out = []
    if table is None and step.get("type") == "collapse":
        step = {**step, **(step.get("imperfection") or {})}
    if table is None and step.get("type") == "fracture" and step.get("limit_load"):
        ll = step["limit_load"]
        step = {**step, **({"limit_factor": ll["factor"], "limit_basis": ll["basis"]} if ll["method"] == "given" else
                           {"compute_limit": True, **({"time_limit_s": ll["time_limit_s"]} if "time_limit_s" in ll else {})})}
    if table is None and step.get("type") == "rotor":
        step = _rotor().flat(step)
    for key, label, kind in (table or PARAMS).get(kind_key or step_kind(step), ()):
        if key not in step:
            continue
        v = step[key]
        if kind == "bool":
            v = ("yes" if v else "no") if en else ("是" if v else "否")
        elif kind == "amp":
            v = ", ".join(f"{p['time_s']:g}:{p['factor']:g}" for p in v)
        elif kind == "vec3":
            v = ", ".join(f"{float(x):g}" for x in v)
        elif kind.startswith(("pairs:", "pairs1:")):
            a, b = kind.split(":", 1)[1].split(",")
            v = ", ".join(f"{p[a]:.{digits}g}:{p[b]:.{digits}g}" for p in v)
        elif kind == "behavior":
            v = i18n.t(_remote().BEHAVIOR[v], "en" if en else "zh")
        elif kind in ("range", "speeds"):
            v = ", ".join(f"{float(x):g}" for x in v)
        elif kind in ("hyper", "law", "criterion", "lib_basis", "basis", "cyl_zero", "contact_solver"):     # 下拉词表（细则-F14、F15）
            from freecad_addon.fc import fem_matl as M

            v = i18n.t(M.ENUMS[kind][v]) if en else M.ENUMS[kind][v]
        elif kind == "angles":
            v = "/".join(f"{float(x):g}" for x in v)
        elif kind == "dirs":
            v = " / ".join(", ".join(f"{float(x):g}" for x in d["direction"]) + (f" * {d['scale']:g}" if d.get("scale", 1) != 1 else "") for d in v)
        elif kind == "cqc":
            v = v.upper()
        elif kind == "yesno":
            v = ("yes" if v else "no") if en else ("是" if v else "否")
        elif kind == "velocity":
            v = _drop().format_velocity(v)
        elif kind == "rayleigh":
            v = f"{v['damping_ratio']:g}, {v['f1_hz']:g}, {v['f2_hz']:g}"
        elif kind == "axial":
            v = ("yes" if v == "fixed" else "no") if en else ("是" if v == "fixed" else "否")
        elif isinstance(v, float):
            v = f"{v:.{digits}g}"
        out.append(f"{i18n.t(label) if en else label}={v}")
    return ("; " if en else "；").join(out)


def parse_params(kind: str, text: str, table: dict | None = None, names: dict | None = None) -> dict:
    """界面上的参数文字 → 分析步的键值。名字认中文、英文和 schema 键名；认不得的名字、写错的数直接报错，不猜"""
    from assist import i18n

    table, names = table or PARAMS, names or STEP_NAMES
    spec = {}
    for key, label, t in table.get(kind, ()):
        for name in (label, i18n.t(label), key):
            spec[name] = (key, t)
    out: dict = {}
    for part in [p.strip() for p in text.replace(";", "；").split("；") if p.strip()]:
        if "=" not in part:
            raise SetupError(f"参数“{part}”要写成 名字=值")
        name, val = (x.strip() for x in part.split("=", 1))
        if name not in spec:
            raise SetupError(f"{names.get(kind, kind)}没有参数“{name}”（可写：{'、'.join(x[1] for x in table.get(kind, ()))}）")
        key, t = spec[name]
        try:
            if t == "bool":
                if val.lower() not in YES + NO:
                    raise ValueError
                if val.lower() in YES:
                    out[key] = True
            elif t == "yesno":                               # 缺省为“是”的开关：写了“否”要记下来
                if not val or val.lower() not in YES + NO:
                    raise ValueError
                out[key] = val.lower() in YES
            elif t in ("hyper", "law", "criterion", "lib_basis", "basis", "cyl_zero", "contact_solver"):
                from freecad_addon.fc import fem_matl as M

                src = M.ENUMS[t]
                hit = [k for k, n in src.items() if val.lower().replace("–", "-") in (k, n.lower(), i18n.t(n).lower(), i18n.t(n, "en").lower())]
                if not hit:
                    raise ValueError
                out[key] = hit[0]
            elif t == "behavior":                            # 远端点的连接方式（细则-F19）
                hit = [k for k, n in _remote().BEHAVIOR.items() if val.lower() in (k, n, i18n.t(n, "en").lower())]
                if not hit:
                    raise ValueError
                out[key] = hit[0]
            elif t == "angles":
                out[key] = [float(x) for x in val.strip("[] ").split("/") if x.strip()]
                if not out[key]:
                    raise ValueError
            elif t == "range":
                out[key] = sorted(float(x) for x in val.replace("，", ",").split(",") if x.strip())
                if len(out[key]) != 2:
                    raise ValueError
            elif t == "speeds":                              # 一个转速，或 最低, 最高
                out[key] = sorted(float(x) for x in val.replace("，", ",").split(",") if x.strip())
                if len(out[key]) not in (1, 2):
                    raise ValueError
            elif t.startswith(("pairs:", "pairs1:")):
                a, b = t.split(":", 1)[1].split(",")
                out[key] = [{a: float(x.split(":")[0]), b: float(x.split(":")[1])} for x in val.replace("，", ",").split(",") if x.strip()]
                if len(out[key]) < (1 if t.startswith("pairs1:") else 2):
                    raise ValueError
            elif t == "dirs":
                out[key] = []
                for d in [x for x in val.replace("，", ",").split("/") if x.strip()]:
                    vec, _s, scale = d.partition("*")
                    v = [float(x) for x in vec.split(",") if x.strip()]
                    if len(v) != 3:
                        raise ValueError
                    out[key].append({"direction": v, **({"scale": float(scale)} if scale.strip() else {})})
            elif t == "cqc":
                if val.lower() not in ("cqc", "srss"):
                    raise ValueError
                out[key] = val.lower()
            elif t == "velocity":                            # 起步速度（细则-F20）：零件: x, y, z / 零件: …
                out[key] = _drop().parse_velocity(val)
            elif t == "rayleigh":
                z, f1, f2 = (float(x) for x in val.replace("，", ",").split(","))
                out[key] = {"damping_ratio": z, "f1_hz": f1, "f2_hz": f2}
            elif t == "period":                              # 人给关心的最短周期，步长上限取它的 1/20
                if "max_increment_s" in out:
                    raise SetupError("步长上限和最短周期只写一样")
                out["max_increment_s"] = float(val) / PERIOD_PARTS
            elif t == "str":
                if val:
                    out[key] = val
            elif t == "int":
                out[key] = int(val)
            elif t == "float":
                out[key] = float(val)
            elif t == "vec3":
                v = [float(x) for x in val.replace("，", ",").split(",") if x.strip()]
                if len(v) != 3:
                    raise ValueError
                out[key] = v
            elif t == "axial":
                if val.lower() not in YES + NO:
                    raise ValueError
                out[key] = "fixed" if val.lower() in YES else "free"
            else:
                pts = []
                for pair in [x.strip() for x in val.replace("，", ",").split(",") if x.strip()]:
                    a, b = pair.split(":")
                    pts.append({"time_s": float(a), "factor": float(b)})
                out[key] = pts
        except SetupError:
            raise
        except ValueError:
            raise SetupError(f"参数“{name}”的值“{val}”写得不对") from None
    return out


def _parts(analysis) -> list:
    """分析里的实体零件：已接管的（有 FapBody），加上约束、载荷、连接引用到的"""
    _B, F = _mods()
    doc = analysis.Document
    out = [o for o in doc.Objects if "FapBody" in o.PropertiesList and getattr(o, "Shape", None) is not None]
    for p in F._ref_parts(analysis):
        if p not in out:
            out.append(p)
    return out or _only_solid(analysis)


def _part_ids(analysis) -> list[tuple[str, str, str]]:
    """[(实体编号, 对象名, 标签)]"""
    B, _F = _mods()
    return [((B._jget(p, "FapBody") or {}).get("id") or p.Name, p.Name, p.Label) for p in _parts(analysis)]


def _only_solid(analysis) -> list:
    """只靠轴承支承的轴没有 FEM 约束可认（细则-F18）：文档里只有一个成品实体时就是它；有几个就不猜"""
    group = {o.Name for o in analysis.Group}
    solid = [o for o in analysis.Document.Objects if o.Name not in group and getattr(o, "Shape", None) is not None
             and not o.Shape.isNull() and o.Shape.Solids]
    top = [o for o in solid if not any(x in solid for x in o.InList)]
    return top if len(top) == 1 else []


def _load_objects(analysis) -> list:
    """可以指定工况的载荷对象（FEM 自带的力、压力、离心、重力，和本仓库的载荷对象）。温度载荷在“温度”表里指定工况，不在这里列"""
    B, _F = _mods()
    out = []
    temps = {o.Name for o, _it in _temp_objects(analysis)}
    for o in analysis.Group:
        if "FapPartOf" in o.PropertiesList or "FapMaterialId" in o.PropertiesList or "FapGeomOf" in o.PropertiesList \
                or o.Name in temps:
            continue
        key = getattr(o, "FapKey", "") if "FapKey" in o.PropertiesList else ""
        t = B._fem_type(o)
        if key.startswith("loads/") or t in ("force", "pressure", "gravity", "centrifugal"):
            out.append(o)
    return out


def current(analysis) -> dict:
    """面板的初值。零件按名对应；没接管过的零件材料为空，等人选"""
    B, F = _mods()
    rest = B._jget(analysis, "FapStudy") or {}
    bodies = {b["id"]: b for b in rest.get("bodies") or []}
    parts = []
    for p in _parts(analysis):
        b = B._jget(p, "FapBody") or {}
        bb = bodies.get(b.get("id"), b)
        pl = bb.get("plasticity")
        kind, sec = "solid", None                          # 壳、梁（细则-F5b）：类型由零件形状与 FEM 的壳厚度 / 梁截面定
        try:
            kind, go = B.geometry_object(analysis, p)
            if kind == "beam":
                sec = B.section_of(go)
        except B.BridgeError:
            kind = bb.get("kind", "shell" if p.Shape.Faces and not p.Shape.Solids else "beam" if not p.Shape.Solids else "solid")
        parts.append({"name": p.Name, "label": p.Label, "material": bb.get("material"), "kind": kind,
                      "section": format_section(sec) if kind == "beam" else "",
                      "plasticity": next((k for k in SPECS if bb.get(k)), pl["model"] if pl else "elastic"),
                      "curve": pl if pl and pl["model"] == "curve" else None,
                      "spec": next((copy.deepcopy(bb[k]) for k in SPECS if bb.get(k)), None)})
    loads = []
    for o in _load_objects(analysis):
        it = B._jget(o, "FapItem") or {}
        loads.append({"name": o.Name, "label": o.Label, "case": it.get("case")})
    steps = rest.get("steps")
    if not steps:
        try:
            steps = F._fem_steps(analysis)
        except F.FlowError:
            steps = [{"id": "s1", "type": "static"}]
    return {"parts": parts, "loads": loads, "links": _links_now(analysis), "temps": _temps_now(analysis),
            "probes": _probes_now(analysis, rest), "lines": _lines_now(analysis, rest), "cracks": _crack().now(analysis, rest),
            "rotor": _rotor().now(analysis, rest), "remote": _remote().now(analysis),
            "reference_temperature_c": rest.get("reference_temperature_c"), "fatigue": copy.deepcopy(rest.get("fatigue")),
            "load_cases": copy.deepcopy(rest.get("load_cases") or []),
            "combinations": copy.deepcopy(rest.get("combinations") or []), "steps": _drop().names_for_panel(copy.deepcopy(steps), _part_ids(analysis)),
            "mesh_size_mm": (rest.get("mesh") or {}).get("size_mm"), "mesh_element": _mesh_element(rest.get("mesh") or {}),
            "mesh_adaptive": copy.deepcopy((rest.get("mesh") or {}).get("adaptive")),
            "shell_element": next((b.get("shell_element", "S6") for b in bodies.values() if b.get("kind") == "shell"), "S6")}


MESH_ELEMENTS = {"tet": "四面体（二次，C3D10）", "hex": "扫掠六面体（二次，C3D20R）", "hex8": "扫掠六面体（一次非协调，C3D8I）"}


def _mesh_element(mesh: dict) -> str:
    """算例的 mesh.element / hex_type → 界面上的三选一（ADR-0267，细则-F5）"""
    if mesh.get("element") != "hex":
        return "tet"
    return "hex8" if mesh.get("hex_type") == "C3D8I" else "hex"


LINKS = ("spring", "bushing", "bearing", "joint", "bolt")


def _link_objects(analysis) -> list:
    out = []
    for o in analysis.Group:
        if "FapItem" in o.PropertiesList and getattr(o, "FapKey", "").startswith("connections/"):
            it = json.loads(o.FapItem)
            if it.get("type") in LINKS:
                out.append((o, it))
    return out


def _face_maps(analysis) -> dict:
    """零件名 → {STEP 面号: FreeCAD 面序号}（已接管的零件）"""
    B, _F = _mods()
    out = {}
    for p in _parts(analysis):
        b = B._jget(p, "FapBody")
        if b:
            try:
                out[p.Name] = (b["id"], B.face_map(p.Shape, B.face_table(B._abs(b["step_path"], analysis.Document))))
            except B.BridgeError:                     # 装配 STEP（几块贴合的实体，细则-F12）对不上面号：几何准备拆开后用拆出的零件
                out[p.Name] = (b["id"], {})
    return out


def _links_now(analysis) -> list:
    """已有的连接（弹簧、衬套、轴承、关节）→ 面板行：两侧写成 零件 + FreeCAD 面名，参数写成文字"""
    rows = []
    objs = _link_objects(analysis)
    if not objs:
        return rows
    maps = _face_maps(analysis)
    by_body = {bid: (name, fm) for name, (bid, fm) in maps.items()}

    def side(sd):
        if not sd:
            return None
        name, fm = by_body[sd["body"]]
        return {"part": name, "faces": [f"Face{fm[int(f)]}" for f in sd["faces"]]}
    for o, it in objs:
        k = link_kind(it)
        if k == "bolt":
            rows.append({"name": o.Name, "id": it.get("id"), "kind": k, "a": side(it["head"]), "b": side(it["thread"]),
                         "params": bolt_params(it)})
            continue
        rows.append({"name": o.Name, "id": it.get("id"), "kind": k, "a": side(it["a"]), "b": side(it.get("b")),
                     "params": {key: it[key] for key, _l, _t in LINK_PARAMS[k] if key in it}})
    return rows


def _probes_now(analysis, rest: dict) -> list:
    """算例里的截面合力探针 → 面板行（零件 + FreeCAD 面名）；点探针不在面板里，原样保留"""
    rows = [p for p in rest.get("probes") or [] if p.get("section")]
    if not rows:
        return []
    by_body = {bid: (name, fm) for name, (bid, fm) in _face_maps(analysis).items()}
    out = []
    for p in rows:
        name, fm = by_body[p["section"]["body"]]
        out.append({"id": p["id"], "side": {"part": name, "faces": [f"Face{fm[int(f)]}" for f in p["section"]["faces"]]}})
    return out


LINE_CATEGORIES = {"": "（不判，只给数值）", "general": "一次总体薄膜（Pm ≤ S，Pm + Pb ≤ 1.5S）", "local": "一次局部薄膜（PL、PL + Pb ≤ 1.5S）",
                   "secondary": "含二次应力（P + Q ≤ 3S）"}


def _lines_now(analysis, rest: dict) -> list:
    """算例里“面 + 点”的应力线性化 → 面板行；写两个端点的不在面板里，原样保留"""
    rows = [p for p in rest.get("probes") or [] if (p.get("linearize") or {}).get("face")]
    if not rows:
        return []
    by_body = {bid: (name, fm) for name, (bid, fm) in _face_maps(analysis).items()}
    out = []
    for p in rows:
        sp = p["linearize"]
        name, fm = by_body[sp["body"]]
        out.append({"id": p["id"], "side": {"part": name, "faces": [f"Face{fm[int(sp['face'])]}"]}, "point_mm": list(sp["point_mm"]),
                    "category": sp.get("category") or "", "allowable_mpa": sp.get("allowable_mpa"),
                    "extra": {k: sp[k] for k in ("axis", "bending") if k in sp}})
    return out


def _lines_to_study(analysis, rows: list[dict], probes: list) -> list:
    """面板的线性化行 → 算例的 probes（接在别的探针后面）"""
    maps = _face_maps(analysis)
    out = [p for p in probes if not (p.get("linearize") or {}).get("face")]
    for r in rows:
        sd = r.get("side") or {}
        if sd.get("part") not in maps:
            raise SetupError(f"零件 {sd.get('part')} 不在这个分析里（先在“零件”表选材料、点应用）")
        bid, fm = maps[sd["part"]]
        rev = {v: k for k, v in fm.items()}
        try:
            f = rev[int(sd["faces"][0].removeprefix("Face"))]
        except (KeyError, ValueError):
            raise SetupError(f"探针引用了 {sd['part']} 上没有的面：{'、'.join(sd['faces'])}") from None
        sp = {"body": bid, "face": f, "point_mm": [float(x) for x in r["point_mm"]], **(r.get("extra") or {})}
        if r.get("category"):
            sp["category"] = r["category"]
        if r.get("allowable_mpa"):
            sp["allowable_mpa"] = float(r["allowable_mpa"])
        out.append({"id": r["id"], "linearize": sp})
    return out


def _probes_to_study(analysis, rows: list[dict], rest: dict) -> list:
    """面板的截面探针行 → 算例的 probes（面换成 STEP 面号）；点探针照旧放前面"""
    maps = _face_maps(analysis)
    out = [p for p in rest.get("probes") or [] if not p.get("section")]
    for r in rows:
        sd = r.get("side") or {}
        if sd.get("part") not in maps:
            raise SetupError(f"零件 {sd.get('part')} 不在这个分析里（先在“零件”表选材料、点应用）")
        bid, fm = maps[sd["part"]]
        rev = {v: k for k, v in fm.items()}
        try:
            faces = [rev[int(f.removeprefix("Face"))] for f in sd["faces"]]
        except (KeyError, ValueError):
            raise SetupError(f"探针引用了 {sd['part']} 上没有的面：{'、'.join(sd['faces'])}") from None
        out.append({"id": r["id"], "section": {"body": bid, "faces": faces}})
    return out


def _temp_objects(analysis) -> list:
    out = []
    for o in analysis.Group:
        if "FapItem" in o.PropertiesList and getattr(o, "FapKey", "").startswith("loads/"):
            it = json.loads(o.FapItem)
            if it.get("type") in TEMP_KINDS:
                out.append((o, it))
    return out


def _temps_now(analysis) -> list:
    """已有的温度载荷 → 面板行：零件 + FreeCAD 面名（整体温度变化、温度场只有零件），数值写成文字"""
    objs = _temp_objects(analysis)
    if not objs:
        return []
    maps = _face_maps(analysis)
    by_body = {bid: (name, fm) for name, (bid, fm) in maps.items()}
    rows = []
    for o, it in objs:
        name, fm = by_body[it["body"]]
        faces = [f"Face{fm[int(f)]}" for f in it.get("faces") or []]
        value = (f"{it['temperature_c']:g}" if it["type"] == "face_temperature" else f"{it['delta_t_k']:g}"
                 if it["type"] == "temperature" else " | ".join(x for x in (it["source"], it.get("step") or "") if x))
        rows.append({"name": o.Name, "kind": it["type"], "side": {"part": name, "faces": faces}, "value": value,
                     "case": it.get("case")})
    return rows


def temp_item(row: dict, bid: str, faces: list[int]) -> dict:
    """温度行 → fea-study/1 的温度载荷条目（数写错就报错，不猜）"""
    kind, val = row["kind"], str(row.get("value") or "").strip()
    it: dict = {"type": kind, "body": bid}
    try:
        if kind == "face_temperature":
            if not faces:
                raise SetupError("按面温度要选面")
            it["faces"] = faces
            it["temperature_c"] = float(val)
            if it["temperature_c"] <= -273.15:
                raise ValueError
        elif kind == "temperature":
            it["delta_t_k"] = float(val)
        else:
            src, _sep, step = (x.strip() for x in val.partition("|"))
            if not src:
                raise SetupError("温度场要写热分析的结果文件（相对算例文件），可再写“| 分析步编号”")
            it["source"] = src
            if step:
                it["step"] = step
    except ValueError:
        raise SetupError(f"温度“{val}”不是合适的数") from None
    if row.get("case"):
        it["case"] = row["case"]
    return it


def _check(cfg: dict) -> None:
    from analysis.common import materials

    if not cfg.get("parts"):
        raise SetupError("分析里还没有零件：先用 FEM 工作台的固定、力、压力等加在零件的面上")
    for p in cfg["parts"]:
        rubber = p.get("plasticity") in OWN                 # 橡胶、各向异性、铺层的参数写在这一行里，不选材料库（细则-F14、F15）
        if not p.get("material") and not rubber:
            raise SetupError(f"零件 {p.get('label') or p['name']} 还没选材料")
        if not rubber and p["material"] not in materials._table():
            raise SetupError(f"材料 {p['material']} 不在材料库里")
        model = p.get("plasticity") or "elastic"
        if model not in PLASTIC:
            raise SetupError(f"材料模型 {model} 不认")
        if model in SPECS and not p.get("spec"):
            raise SetupError(f"零件 {p.get('label') or p['name']} 的材料参数还没填")
        if model == "layup" and p.get("kind", "shell") != "shell":
            raise SetupError(f"零件 {p.get('label') or p['name']} 不是壳，不能用铺层：先抽中面")
        if model == "orthotropic" and p.get("kind", "solid") != "solid":
            raise SetupError(f"零件 {p.get('label') or p['name']} 不是实体：壳请用铺层")
        if model == "curve":
            c = p.get("curve") or {}
            if not (c.get("points") and str(c.get("source") or "").strip()):
                raise SetupError(f"零件 {p.get('label') or p['name']} 的弹塑性曲线要填点表和出处")
    ms = cfg.get("mesh_size_mm")
    if ms is not None and not (isinstance(ms, (int, float)) and ms > 0):
        raise SetupError("网格尺寸要是正数（mm），或留空 = 自动")
    if cfg.get("mesh_element", "tet") not in MESH_ELEMENTS:
        raise SetupError(f"网格单元 {cfg.get('mesh_element')} 不认")
    if cfg.get("shell_element", "S6") not in SHELL_ELEMENTS:
        raise SetupError(f"壳单元 {cfg.get('shell_element')} 不认")
    if not cfg.get("steps"):
        raise SetupError("至少要一个分析步")
    ids = [s.get("id") for s in cfg["steps"]]
    if len(set(ids)) != len(ids) or not all(ids):
        raise SetupError("分析步的编号要唯一、不能空")
    for s in cfg["steps"]:
        if s.get("type") not in STEP_TYPES:
            raise SetupError(f"分析步类型 {s.get('type')} 这里不认")
    cases = [c["id"] for c in cfg.get("load_cases") or []]
    if len(set(cases)) != len(cases):
        raise SetupError("工况编号要唯一")
    for c in cfg.get("combinations") or []:
        if not c.get("factors"):
            raise SetupError(f"组合 {c.get('id')} 没有系数")
        bad = [k for k in c["factors"] if k not in cases]
        if bad:
            raise SetupError(f"组合 {c.get('id')} 用到了没有的工况：{'、'.join(bad)}")
        if not str(c.get("basis") or "").strip():
            raise SetupError(f"组合 {c.get('id')} 的系数要写出处（标准与条款，或“用户指定”）：程序不替人定系数")
    for j, lk in enumerate(cfg.get("links") or [], 1):
        if lk.get("kind") not in LINK_KINDS:
            raise SetupError(f"第 {j} 个连接的类型 {lk.get('kind')} 不认")
        if not (lk.get("a") or {}).get("faces"):
            raise SetupError(f"第 {j} 个连接（{LINK_NAMES[lk['kind']]}）还没选一侧的面：在三维视图里选面，再点“取选中的面”")
    for j, lk in enumerate(cfg.get("links") or [], 1):
        if lk.get("kind") == "bolt":
            if not (lk.get("b") or {}).get("faces"):
                raise SetupError(f"第 {j} 个连接（螺栓）还没选螺纹孔：另一侧选螺纹所在的孔面")
            bolt_item(lk.get("params") or {})
    for j, t in enumerate(cfg.get("temps") or [], 1):
        if t.get("kind") not in TEMP_KINDS:
            raise SetupError(f"第 {j} 个温度的类型 {t.get('kind')} 不认")
        if not (t.get("side") or {}).get("part"):
            raise SetupError(f"第 {j} 个温度还没选零件（按面温度要选面）：在三维视图里选面，再点“取选中的面 → 温度”")
        if cases and t.get("case") not in cases:
            raise SetupError(f"有工况时每个温度也要指定工况（第 {j} 个）")
    pids = [p.get("id") for p in (cfg.get("probes") or []) + (cfg.get("lines") or [])]
    for p in cfg.get("lines") or []:
        if len((p.get("side") or {}).get("faces") or []) != 1 or len(p.get("point_mm") or []) != 3:
            raise SetupError(f"应力线性化 {p.get('id') or ''} 还没选点：在三维视图里点壁面上的一点，再点“取选中的点 → 线性化”")
    if len(set(pids)) != len(pids) or not all(pids):
        raise SetupError("截面探针的编号要唯一、不能空")
    for p in cfg.get("probes") or []:
        if not (p.get("side") or {}).get("faces"):
            raise SetupError(f"截面探针 {p['id']} 还没选面：在三维视图里选面，再点“取选中的面 → 探针”")
    _crack().check(cfg.get("cracks") or [], cfg["steps"])
    _rotor().check(cfg.get("rotor") or [], cfg["steps"])
    _remote().check(cfg.get("remote") or [])
    rt = cfg.get("reference_temperature_c")
    if rt is not None and not (isinstance(rt, (int, float)) and rt > -273.15):
        raise SetupError("参考温度（无应力温度）要是高于 -273.15 的数（℃），或留空 = 20 ℃")
    fat = cfg.get("fatigue")
    if fat:
        if fat.get("loading") not in FATIGUE_LOADINGS or not fat.get("loading"):
            raise SetupError(f"疲劳的载荷变化 {fat.get('loading')} 不认")
        many = "repeats_required" if fat["loading"] == "history" else "cycles_required"
        for k, name in ((many, "载荷历程要重复多少遍" if many == "repeats_required" else "要求的循环次数"), ("surface_factor", "表面系数"), ("size_factor", "尺寸系数")):
            v = fat.get(k)
            if not isinstance(v, (int, float)) or v <= 0 or (k != many and v > 1):
                raise SetupError(f"疲劳要填{name}（{'正数' if k == many else '0～1，查表由人定，程序不给缺省值'}）")
        if fat["loading"] == "history" and not fat.get("history"):
            raise SetupError("变幅疲劳要填载荷块，或导入历程")
        if fat["loading"] == "alternate_cases":
            if len(fat.get("cases") or []) != 2 or any(c not in cases for c in fat["cases"]):
                raise SetupError("两个工况之间交替：要写两个已有的工况编号")
        elif fat.get("step") and fat["step"] not in ids:
            raise SetupError(f"疲劳用的分析步 {fat['step']} 不存在")
    if cases:
        miss = [x.get("label") or x["name"] for x in cfg.get("loads") or [] if x.get("case") not in cases]
        if miss:
            raise SetupError("有工况时每个载荷都要指定工况：" + "、".join(miss))


def _plasticity(p: dict) -> dict | None:
    m = p.get("plasticity") or "elastic"
    if m == "elastic" or m in SPECS:
        return None
    if m == "perfectly_plastic":
        return {"model": "perfectly_plastic"}
    c = p["curve"]
    return {"model": "curve", "points": c["points"], "source": c["source"]}


def apply(analysis, cfg: dict, step_dir: Path | None = None) -> dict:
    """把面板里的设置写进分析节点，返回读回并过了 validate 的算例。出错时分析节点不变"""
    from analysis.fea.study import StudyInvalid, validate

    B, F = _mods()
    _check(cfg)
    if any(s["type"] == "rotor" for s in cfg["steps"]):
        cfg = {**cfg, "links": _rotor().name_bearings(cfg["links"] if "links" in cfg else _links_now(analysis))}
    doc = analysis.Document
    by_name = {p.Name: p for p in _parts(analysis)}
    old_rest = B._jget(analysis, "FapStudy")
    rest = copy.deepcopy(old_rest) if old_rest else {"format": "fea-study/1", "name": analysis.Label}
    old_bodies = {b["id"]: b for b in rest.get("bodies") or []}
    snapshot = {o.Name: {k: getattr(o, k) for k in ("FapBody", "FapMaterialId", "FapItem", "FapKey", "FapSection", "FapGeomOf")
                              if k in o.PropertiesList}
                for o in [analysis, *doc.Objects]}
    snapshot[analysis.Name]["FapStudy"] = getattr(analysis, "FapStudy", None)
    made: list[str] = []
    dropped: list = []                 # 面板里删掉的连接：先移出分析，成功后再删；出错就放回去
    try:
        used = {b["id"] for b in old_bodies.values()}
        bodies = []
        for p in cfg["parts"]:
            part = by_name.get(p["name"])
            if part is None:
                raise SetupError(f"零件 {p['name']} 不在这个分析里")
            b = B._jget(part, "FapBody")
            if b and b.get("split_of"):                      # 几何准备拆出的零件（细则-F12）：材料写进 multi_solid 那一行，计算时照它重拆
                for ms in (rest.get("geometry_prep") or {}).get("multi_solid") or []:
                    for row in ms.get("solids") or []:
                        if row["id"] == b["id"]:
                            row["material"] = p["material"]
                B._prop(part, "FapBody", json.dumps({**b, "material": p["material"]}, ensure_ascii=False))
                mat = next((o for o in analysis.Group if "FapMaterialId" in o.PropertiesList
                            and any(r[0] is part for r in o.References)), None)
                if mat is None:
                    made.append(B._material(doc, analysis, part, p["material"]).Name)
                else:
                    mat.FapMaterialId = p["material"]
                continue
            if b is None:
                n = 1
                while f"b{n}" in used:
                    n += 1
                used.add(f"b{n}")
                b = {"id": f"b{n}", "step_path": F.part_step(part, step_dir or F.work_dir(analysis) / "parts")}
            if "section" in p:                               # 细则-F5b 决定 2：箱形、矩形方向记在梁截面对象上
                kind, go = B.geometry_object(analysis, part)
                if kind == "beam":
                    B._prop(go, "FapSection", json.dumps(p["section"], ensure_ascii=False) if p["section"] else "")
            try:
                geo = F.body_geometry(analysis, part)
            except F.FlowError as e:
                raise SetupError(str(e)) from None
            b = {**old_bodies.get(b["id"], b), "material": p["material"]}
            for k in SPECS:                                       # 细则-F14 PR ⑥、F15 PR ⑥
                b.pop(k, None)
            rubber = p.get("plasticity") in OWN
            if rubber:
                b.pop("material")
            if p.get("plasticity") in SPECS:
                b[p["plasticity"]] = copy.deepcopy(p["spec"])
            keep_el = b.get("shell_element")
            for k in ("kind", "thickness_mm", "section", "shell_element"):
                b.pop(k, None)
            if geo["kind"] != "solid":
                b.update(geo)
                F.mark_geometry(analysis, part, b["id"])
            if p.get("plasticity") == "layup":                # 总厚 = 各层厚度之和，FEM 的壳厚度不用
                b.pop("thickness_mm", None)
            el = cfg.get("shell_element", keep_el) if geo["kind"] == "shell" else None
            if el == "S8R":                                   # 细则-F5b 决定 1；S6 是缺省，不写
                b["shell_element"] = "S8R"
            b.pop("plasticity", None)
            pl = _plasticity(p)
            if pl:
                b["plasticity"] = pl
            B._prop(part, "FapBody", json.dumps(b, ensure_ascii=False))
            mat = next((o for o in analysis.Group if "FapMaterialId" in o.PropertiesList
                        and any(r[0] is part for r in o.References)), None)
            if rubber:
                if mat is None:
                    made.append(B.own_material(doc, analysis, part, b).Name)
                elif p["plasticity"] == "hyperelastic":
                    B.rubber_card(mat, p["spec"])
                else:
                    B.ortho_card(mat, p["spec"], p["plasticity"])
            elif mat is None:
                made.append(B._material(doc, analysis, part, p["material"]).Name)
            else:
                mat.FapMaterialId = p["material"]
            bodies.append(b)
        if "cracks" in cfg:                                # 裂纹与断裂性能（细则-F16）
            cr = _crack().to_study(analysis, cfg["cracks"], bodies)
            for b in bodies:
                part = next(x for x in _parts(analysis) if (B._jget(x, "FapBody") or {}).get("id") == b["id"])
                B._prop(part, "FapBody", json.dumps(b, ensure_ascii=False))
            if cr:
                rest["cracks"] = cr
            else:
                rest.pop("cracks", None)
        rest["bodies"] = bodies
        rest["steps"] = _rotor().to_steps(analysis, cfg["rotor"], cfg["steps"], cfg.get("links") or []) if "rotor" in cfg \
            else copy.deepcopy(cfg["steps"])
        rest["steps"] = _drop().ids_for_study(rest["steps"], _part_ids(analysis))      # 细则-F20
        if "mesh_size_mm" in cfg or "mesh_element" in cfg or "mesh_adaptive" in cfg:   # 细则-F3：大模型在界面里调网格（空 = 自动：包络对角线 / 30）
            keep = {"size_mm"} if "mesh_size_mm" in cfg else set()
            keep |= {"element", "hex_type"} if "mesh_element" in cfg else set()
            keep |= {"adaptive"} if "mesh_adaptive" in cfg else set()
            mesh = {k: v for k, v in (rest.get("mesh") or {}).items() if k not in keep}
            if cfg.get("mesh_size_mm"):
                mesh["size_mm"] = float(cfg["mesh_size_mm"])
            if cfg.get("mesh_element") in ("hex", "hex8"):        # 扫掠六面体（细则-F5 决定 1）；不能扫掠的零件求解时照旧四面体并说明
                mesh["element"] = "hex"
                if cfg["mesh_element"] == "hex8":
                    mesh["hex_type"] = "C3D8I"
            if cfg.get("mesh_adaptive"):                         # 按误差自动加密（细则-F14 决定 4）
                mesh["adaptive"] = copy.deepcopy(cfg["mesh_adaptive"])
            if mesh:
                rest["mesh"] = mesh
            else:
                rest.pop("mesh", None)
        for k in ("load_cases", "combinations"):
            if cfg.get(k):
                rest[k] = copy.deepcopy(cfg[k])
            else:
                rest.pop(k, None)
        if "reference_temperature_c" in cfg:                # 细则-F11 PR ⑤：空 = 20 ℃（schema 缺省），不写
            if cfg["reference_temperature_c"] is None:
                rest.pop("reference_temperature_c", None)
            else:
                rest["reference_temperature_c"] = float(cfg["reference_temperature_c"])
        if "probes" in cfg:                                # 截面合力探针（细则-F11 PR ⑤，9.3）
            pr = _probes_to_study(analysis, cfg["probes"], rest)
            if pr:
                rest["probes"] = pr
            else:
                rest.pop("probes", None)
        if "lines" in cfg:                                 # 应力线性化（细则-F13 PR ⑥，9.2）
            pr = _lines_to_study(analysis, cfg["lines"], rest.get("probes") or [])
            if pr:
                rest["probes"] = pr
            else:
                rest.pop("probes", None)
        if "fatigue" in cfg:
            if cfg["fatigue"]:
                rest["fatigue"] = {k: v for k, v in cfg["fatigue"].items() if v not in (None, "", [])}
            else:
                rest.pop("fatigue", None)
        links_changed = "links" in cfg and _norm_links(cfg["links"]) != _norm_links(_links_now(analysis))
        links_changed = links_changed or ("remote" in cfg and _remote().norm(cfg["remote"]) != _remote().norm(_remote().now(analysis)))
        pv = rest.get("provenance")
        if pv and old_rest and (links_changed or any(old_rest.get(k) != rest.get(k)
                                                     for k in ("bodies", "steps", "load_cases", "combinations", "mesh",
                                                               "reference_temperature_c", "fatigue", "probes", "cracks"))
                                         or ("temps" in cfg and _norm_temps(cfg["temps"]) != _norm_temps(_temps_now(analysis)))):
            basis = [x for x in pv.get("basis") or [] if x.get("target") != "/steps"]
            basis.append({"target": "/steps", "source": "human", "note": "在“分析设置”里改过"})
            pv["basis"] = basis
            if pv.get("drafted_by") == "ai" and pv.get("confirmed_by_human"):
                pv["confirmed_by_human"] = False
                pv.pop("confirmed_by", None)
                pv.pop("confirmed_at", None)
        B._prop(analysis, "FapStudy", json.dumps(rest, ensure_ascii=False))
        if "links" in cfg:
            dropped += _write_links(analysis, cfg["links"], made)
        if "temps" in cfg:
            dropped += _write_temps(analysis, cfg["temps"], made)
        if "remote" in cfg:
            dropped += _remote().write(analysis, cfg["remote"], made)
        doc.recompute()
        study, note = B.fem_to_study(analysis)
        if note["unsupported"]:
            raise SetupError("有对象本仓库算不了：" + "；".join(note["unsupported"]))
        case_of = {x["name"]: x.get("case") for x in cfg.get("loads") or []}
        for key, name in note["objects"].items():
            k, i = key.split("/")
            if k != "loads":
                continue
            it = study["loads"][int(i)]
            if it["type"] in TEMP_KINDS or it["type"] == "mass":     # 温度的工况在温度表里给；附加质量不分工况
                continue
            if it["type"] == "remote_load" and rest.get("load_cases") and not case_of.get(name):      # 刚在远端点表里加的
                if not it.get("case"):
                    raise SetupError("有工况时，远端载荷要写工况（远端点表的参数“工况”）")
                continue
            if rest.get("load_cases"):
                if not case_of.get(name):
                    raise SetupError(f"载荷 {doc.getObject(name).Label} 没有指定工况")
                it["case"] = case_of[name]
            else:
                it.pop("case", None)
        try:
            validate(study)
        except StudyInvalid as e:
            raise SetupError(str(e)) from e
        B.commit(analysis, study, note["objects"])
        for o in dropped:
            doc.removeObject(o.Name)
        doc.recompute()
        return study
    except Exception:
        for o in dropped:
            analysis.addObject(o)
        for name in made:
            if doc.getObject(name):
                doc.removeObject(name)
        for oname, props in snapshot.items():
            o = doc.getObject(oname)
            if o is None:
                continue
            for k in ("FapBody", "FapMaterialId", "FapItem", "FapKey", "FapStudy", "FapSection", "FapGeomOf"):
                if k in o.PropertiesList and k not in props:
                    o.removeProperty(k)
                elif k in props and props[k] is not None:
                    setattr(o, k, props[k])
        doc.recompute()
        raise


def _norm_links(rows: list[dict]) -> list:
    return [{k: r.get(k) for k in ("name", "id", "kind", "a", "b", "params")} for r in rows or []]


def _write_links(analysis, rows: list[dict], made: list[str]) -> list:
    """面板里的连接行 → 分析里的连接对象（FapItem 记 fea-study/1 的条目，面换成 STEP 面号）。返回被删掉的旧对象"""
    B, _F = _mods()
    doc = analysis.Document
    maps = _face_maps(analysis)
    old = {o.Name: (o, it) for o, it in _link_objects(analysis)}
    keep = {r.get("name") for r in rows if r.get("name")}
    dropped = []
    for name, (o, _it) in old.items():
        if name not in keep:
            analysis.removeObject(o)
            dropped.append(o)
    base = max([int(o.FapKey.split("/")[1]) for o in analysis.Group if getattr(o, "FapKey", "").startswith("connections/")]
               + [-1]) + 1
    for j, r in enumerate(rows):
        def side(sd):
            if not sd or not sd.get("faces"):
                return None
            if sd["part"] not in maps:
                raise SetupError(f"零件 {sd['part']} 不在这个分析里")
            bid, fm = maps[sd["part"]]
            rev = {v: k for k, v in fm.items()}
            try:
                return {"body": bid, "faces": [rev[int(f.removeprefix("Face"))] for f in sd["faces"]]}
            except (KeyError, ValueError):
                raise SetupError(f"连接引用了 {sd['part']} 上没有的面：{'、'.join(sd['faces'])}") from None
        kind = r["kind"]
        it = {"type": "joint", "kind": kind.split(":")[1]} if kind.startswith("joint:") else {"type": kind}
        if r.get("id"):
            it["id"] = r["id"]
        if kind == "bolt":                                # 细则-F11：一侧 = 头部压着的面，另一侧 = 螺纹孔
            it.update(head=side(r["a"]), thread=side(r.get("b")), **bolt_item(r.get("params") or {}))
        else:
            it["a"] = side(r["a"])
            b = side(r.get("b"))
            if b:
                it["b"] = b
            it.update(r.get("params") or {})
        o = old[r["name"]][0] if r.get("name") in old else None
        if o is None:
            o = B._fap_object(doc, analysis, f"Fap_connections_link{j}")
            made.append(o.Name)
            B._prop(o, "FapKey", f"connections/{base + j}")
        o.Label = T(f"{LINK_NAMES[kind]}（零件库）")
        o.References = [(doc.getObject(sd["part"]), tuple(sd["faces"])) for sd in (r["a"], r.get("b")) if sd and sd.get("faces")]
        B._prop(o, "FapItem", json.dumps(it, ensure_ascii=False))
    return dropped


def _norm_temps(rows: list[dict]) -> list:
    return [{k: r.get(k) for k in ("name", "kind", "side", "value", "case")} for r in rows or []]


def _write_temps(analysis, rows: list[dict], made: list[str]) -> list:
    """面板里的温度行 → 分析里的温度载荷对象（FapKey 为 loads/…，FapItem 记 fea-study/1 的条目）。返回被删掉的旧对象"""
    B, _F = _mods()
    doc = analysis.Document
    maps = _face_maps(analysis)
    old = {o.Name: o for o, _it in _temp_objects(analysis)}
    keep = {r.get("name") for r in rows if r.get("name")}
    dropped = []
    for name, o in old.items():
        if name not in keep:
            analysis.removeObject(o)
            dropped.append(o)
    base = max([int(o.FapKey.split("/")[1]) for o in analysis.Group if getattr(o, "FapKey", "").startswith("loads/")]
               + [-1]) + 1
    for j, r in enumerate(rows):
        sd = r["side"]
        if sd["part"] not in maps:
            raise SetupError(f"零件 {sd['part']} 不在这个分析里（先在“零件”表选材料、点应用）")
        bid, fm = maps[sd["part"]]
        rev = {v: k for k, v in fm.items()}
        try:
            faces = [rev[int(f.removeprefix("Face"))] for f in sd.get("faces") or []] if r["kind"] == "face_temperature" else []
        except (KeyError, ValueError):
            raise SetupError(f"温度引用了 {sd['part']} 上没有的面：{'、'.join(sd['faces'])}") from None
        it = temp_item(r, bid, faces)
        o = old.get(r.get("name"))
        if o is None:
            o = B._fap_object(doc, analysis, f"Fap_loads_temp{j}")
            made.append(o.Name)
            B._prop(o, "FapKey", f"loads/{base + j}")
        o.Label = T(f"{TEMP_NAMES[r['kind']].split('（')[0]}（零件库）")
        part = doc.getObject(sd["part"])
        o.References = [(part, tuple(sd["faces"]))] if r["kind"] == "face_temperature" and sd.get("faces") else []
        B._prop(o, "FapItem", json.dumps(it, ensure_ascii=False))
    return dropped

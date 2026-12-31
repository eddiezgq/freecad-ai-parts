"""非线性材料在“分析设置”里的写法（细则-F14 PR ⑥）：超弹性、蠕变、长期模量。不需要 FreeCAD。

零件表的“参数”一栏照分析步的写法“名字=值；…”，出处写在“出处”一栏；试验数据由“由试验数据拟合”窗口带进来，跟着这一行走。
参数没有缺省值；认不得的名字、写错的数直接报错。
"""

from __future__ import annotations

from assist.i18n import tr as T
from freecad_addon.fc import fem_setup as S

MODELS = ("hyperelastic", "creep", "isochronous", "orthotropic", "layup")
OWN = ("hyperelastic", "orthotropic", "layup")       # 参数写在这一行里，不选材料库的各向同性材料
NAMES = {"hyperelastic": "超弹性（橡胶；不选材料库）", "creep": "蠕变（逐步算，配“蠕变”分析步）", "isochronous": "长期模量（等时应力—应变曲线）",
         "orthotropic": "各向异性（实体；不选材料库）", "layup": "铺层（壳；不选材料库）"}
HYPER = {"neo_hookean": "Neo-Hookean", "mooney_rivlin": "Mooney-Rivlin", "yeoh": "Yeoh", "ogden": "Ogden"}
LAWS = {"norton": "Norton", "time_hardening": "时间硬化"}
CRITERIA = {"hashin": "Hashin", "tsai_wu": "Tsai-Wu", "max_stress": "最大应力"}
LIB_BASIS = {"b_basis": "B 基值", "mean": "平均值"}
BASIS = {**LIB_BASIS, "b_basis_estimate": "B 基值估计", "a_basis": "A 基值", "specified_minimum": "规范最小值"}
ENUMS = {"hyper": HYPER, "law": LAWS, "criterion": CRITERIA, "lib_basis": LIB_BASIS, "basis": BASIS}
# 各向异性材料（细则-F15 决定 1）：选材料库，或自己写常数和强度
_ORTHO = (("library", "碳纤维库", "str"), ("strength_basis", "强度取", "lib_basis"), ("name", "名称", "str"),
          ("e1_mpa", "E1 MPa", "float"), ("e2_mpa", "E2 MPa", "float"), ("e3_mpa", "E3 MPa", "float"),
          ("nu12", "ν12", "float"), ("nu13", "ν13", "float"), ("nu23", "ν23", "float"),
          ("g12_mpa", "G12 MPa", "float"), ("g13_mpa", "G13 MPa", "float"), ("g23_mpa", "G23 MPa", "float"), ("density_kg_m3", "密度 kg/m³", "float"),
          ("xt_mpa", "Xt MPa", "float"), ("xc_mpa", "Xc MPa", "float"), ("yt_mpa", "Yt MPa", "float"), ("yc_mpa", "Yc MPa", "float"),
          ("s12_mpa", "S MPa", "float"), ("s23_mpa", "S23 MPa", "float"), ("basis", "强度依据", "basis"))
_STRENGTH = ("xt_mpa", "xc_mpa", "yt_mpa", "yc_mpa", "s12_mpa", "s23_mpa", "basis")
KEEP = "算例文件里的铺层，原样保留"        # 几种材料混铺、各层不等厚的铺层，这一栏写不下
PARAMS = {
    "hyperelastic": (("name", "名称", "str"), ("model", "模型", "hyper"), ("c10_mpa", "C10 MPa", "float"), ("c01_mpa", "C01 MPa", "float"),
                     ("c20_mpa", "C20 MPa", "float"), ("c30_mpa", "C30 MPa", "float"), ("ogden", "Ogden 各项 μ MPa:α", "pairs1:mu_mpa,alpha"),
                     ("bulk_modulus_mpa", "体积模量 MPa", "float"), ("density_kg_m3", "密度 kg/m³", "float"),
                     ("stretch_range", "适用伸长比", "range"), ("allowable_stretch", "许用伸长比", "float")),
    "creep": (("law", "蠕变律", "law"), ("a", "A（MPa、h）", "float"), ("n", "n", "float"), ("m", "m", "float"),
              ("max_stress_mpa", "试验最大应力 MPa", "float"), ("max_time_h", "试验最长时间 h", "float"), ("temperature_c", "温度 ℃", "float")),
    "isochronous": (("life_h", "曲线对应时间 h", "float"), ("design_life_h", "设计寿命 h", "float"), ("temperature_c", "温度 ℃", "float"),
                    ("points", "曲线 应变:应力 MPa", "pairs1:strain,stress_mpa")),
    "orthotropic": (*_ORTHO, ("direction_1", "1 方向", "vec3"), ("direction_2", "2 方向", "vec3")),
    "layup": (("angles", "角度", "angles"), ("ply_mm", "层厚 mm", "float"), ("symmetric", "对称", "bool"), ("repeat", "重复", "int"),
              ("zero_vector", "0° 方向", "vec3"), ("cyl_origin", "圆筒轴上一点 mm", "vec3"), ("cyl_dir", "圆筒轴向", "vec3"),
              ("cyl_zero", "圆筒 0° 沿", "cyl_zero"), ("criterion", "判据", "criterion"), *_ORTHO),
}
ENUMS["cyl_zero"] = {"axial": "轴向", "hoop": "环向"}
ENUMS["contact_solver"] = {"auto": "自动", "fast": "快速", "general": "通用"}      # 接触解法（ADR-0377）
REQUIRED = {"hyperelastic": ("name", "model"), "creep": ("law", "a", "n", "max_stress_mpa", "max_time_h", "temperature_c"),
            "isochronous": ("life_h", "design_life_h", "temperature_c", "points"),
            "orthotropic": ("direction_1", "direction_2"), "layup": ("angles", "ply_mm")}
MODES = {"uniaxial": "单轴拉伸 / 压缩", "equibiaxial": "等双轴拉伸", "planar": "平面拉伸（纯剪）"}


def text_of(kind: str, spec: dict) -> str:
    """算例里的材料段 → 面板“参数”一栏"""
    if kind == "orthotropic":
        spec = {**_flat(spec["material"]), "direction_1": spec["direction_1"], "direction_2": spec["direction_2"]}
    elif kind == "layup":
        spec = _flat_layup(spec)
        if spec is None:
            return T(KEEP)
    return S.format_params(spec, PARAMS, kind)


def source_of(kind: str, spec: dict) -> str:
    if kind == "orthotropic":
        return spec["material"].get("source") or ""
    if kind == "layup":
        return next((m["source"] for m in spec["materials"].values() if m.get("source")), "")
    return spec.get("source") or ""


def spec_of(kind: str, text: str, source: str, test_data: list | None = None) -> dict:
    """面板一行 → 算例里的材料段；缺必填的报错"""
    if kind == "layup" and text.strip() in (KEEP, T(KEEP)):
        if not test_data:
            raise S.SetupError("铺层的参数还没填")
        return test_data
    out = S.parse_params(kind, text, PARAMS, NAMES)
    miss = [label for k, label, _t in PARAMS[kind] if k in REQUIRED[kind] and k not in out]
    if miss:
        raise S.SetupError(f"{NAMES[kind].split('（')[0]}还要填：{'、'.join(miss)}")
    if kind in ("orthotropic", "layup"):
        return _ortho_spec(kind, out, source.strip())
    if not source.strip():
        raise S.SetupError(f"{NAMES[kind].split('（')[0]}的参数要写出处（试验报告、材料厂数据表、手册）")
    out["source"] = source.strip()
    if test_data and kind in ("hyperelastic", "creep"):
        out["test_data"] = test_data
    return out


def _flat(m: dict) -> dict:
    return {**{k: v for k, v in m.items() if k not in ("strength", "source")}, **(m.get("strength") or {})}


def _flat_layup(lay: dict) -> dict | None:
    """铺层 → 一行参数；几种材料混铺或不等厚时写不下，返回 None"""
    t = {p["thickness_mm"] for p in lay["plies"]}
    used = {p["material"] for p in lay["plies"]}
    if len(t) > 1 or len(used) > 1:
        return None
    z = lay["zero_direction"]
    out = {"angles": [p["angle_deg"] for p in lay["plies"]], "ply_mm": float(next(iter(t))),
           **{k: lay[k] for k in ("symmetric", "repeat", "criterion") if k in lay}, **_flat(lay["materials"][next(iter(used))])}
    if z["type"] == "vector":
        out["zero_vector"] = z["direction"]
    else:
        out.update(cyl_origin=z["axis"]["origin_mm"], cyl_dir=z["axis"]["dir"], cyl_zero=z["zero"])
    return out


def _ortho_spec(kind: str, v: dict, source: str) -> dict:
    """一行参数 → orthotropic / layup"""
    keys = [k for k, _l, _t in _ORTHO]
    m = {k: v[k] for k in keys if k in v}
    if m.get("library"):
        extra = set(m) - {"library", "strength_basis"}
        if extra:
            raise S.SetupError("选了碳纤维库，就不要再写弹性常数和强度")
        mat = m
    else:
        need = [label for k, label, _t in _ORTHO if k in ("name", "e1_mpa", "e2_mpa", "nu12", "g12_mpa") and k not in m]
        if need:
            raise S.SetupError(f"材料选碳纤维库里的一条，或自己写常数；还缺：{'、'.join(need)}")
        if not source:
            raise S.SetupError("自己写的弹性常数、强度要写出处（试验报告、材料厂数据表、手册）")
        m.pop("strength_basis", None)
        st = {k: m.pop(k) for k in _STRENGTH if k in m}
        if st:
            miss = [label for k, label, _t in _ORTHO if k in _STRENGTH and k != "s23_mpa" and k not in st]
            if miss:
                raise S.SetupError(f"强度要一起给全，还缺：{'、'.join(miss)}")
        mat = {**m, **({"strength": st} if st else {}), "source": source}
    if kind == "orthotropic":
        return {"material": mat, "direction_1": v["direction_1"], "direction_2": v["direction_2"]}
    cyl = [k for k in ("cyl_origin", "cyl_dir", "cyl_zero") if k in v]
    if ("zero_vector" in v) == bool(cyl) or (cyl and len(cyl) < 3):
        raise S.SetupError("铺层的 0° 方向写一种：平板写“0° 方向”；圆筒写齐“圆筒轴上一点 mm”“圆筒轴向”“圆筒 0° 沿”")
    zero = {"type": "cylindrical", "axis": {"origin_mm": v["cyl_origin"], "dir": v["cyl_dir"]}, "zero": v["cyl_zero"]} if cyl \
        else {"type": "vector", "direction": v["zero_vector"]}
    return {"materials": {"m1": mat}, "plies": [{"material": "m1", "thickness_mm": v["ply_mm"], "angle_deg": a} for a in v["angles"]],
            **{k: v[k] for k in ("symmetric", "repeat", "criterion") if k in v}, "zero_direction": zero}


def parse_table(text: str, n: int) -> list[list[float]]:
    """粘贴进来的数据：每行 n 个数，逗号、制表符、空格、分号隔开；空行跳过，第一行不是数就当表头"""
    rows = []
    for i, line in enumerate(text.replace("，", ",").replace("；", ";").splitlines()):
        q = [x for x in line.replace(",", " ").replace(";", " ").replace("\t", " ").split() if x]
        if not q:
            continue
        try:
            v = [float(x) for x in q]
        except ValueError:
            if not rows and i == 0:
                continue
            raise S.SetupError(f"第 {i + 1} 行“{line.strip()}”里有不是数的内容") from None
        if len(v) != n:
            raise S.SetupError(f"第 {i + 1} 行“{line.strip()}”要有 {n} 个数")
        rows.append(v)
    return rows


def rubber_data(tables: dict[str, str], as_strain: bool = False) -> list[dict]:
    """三个文本框 → 试验数据。as_strain：第一列是名义应变（伸长比 − 1）"""
    out = []
    for mode in MODES:
        rows = parse_table(tables.get(mode) or "", 2)
        if rows:
            out.append({"mode": mode, "points": [{"stretch": a + 1 if as_strain else a, "nominal_stress_mpa": b} for a, b in sorted(rows)]})
    if not out:
        raise S.SetupError("还没有试验数据：至少填一种受力方式")
    if any(p["stretch"] <= 0 for d in out for p in d["points"]):
        raise S.SetupError("伸长比要大于 0：第一列是名义应变时，勾上“第一列是应变”")
    return out


def fit_rubber(data: list[dict]) -> dict:
    from analysis.fea import hyper

    try:
        return hyper.fit(data)
    except ValueError as e:
        raise S.SetupError(str(e)) from None


def stable_text(row: dict) -> str:
    """失稳起点一句话"""
    bad = []
    for mode, r in row["stability"].items():
        for end, word in (("compression", "压到"), ("tension", "拉到")):
            if r[end] is not None:
                bad.append(f"{MODES[mode].split(' ')[0]}{word} {r[end]:.3g} 失稳")
    return "；".join(bad) or "伸长比 0.3～8 内都稳定"


def rubber_spec(name: str, row: dict, data: list[dict]) -> tuple[str, list[dict]]:
    """选中的一行拟合结果 → (参数文字, 试验数据)"""
    keep = {k: row[k] for k in ("model", "c10_mpa", "c01_mpa", "c20_mpa", "c30_mpa", "ogden") if row.get(k) is not None}
    return S.format_params({"name": name, **keep}, PARAMS, "hyperelastic", digits=8), data


def creep_curves(text: str) -> list[dict]:
    """应力、时间 h、蠕变应变三列 → 按应力分组的曲线"""
    by: dict[float, list] = {}
    for s, t, e in parse_table(text, 3):
        by.setdefault(s, []).append({"time_h": t, "creep_strain": e})
    out = [{"stress_mpa": s, "points": sorted(p, key=lambda x: x["time_h"])} for s, p in sorted(by.items())]
    if any(c["stress_mpa"] <= 0 or p["time_h"] <= 0 or p["creep_strain"] < 0 for c in out for p in c["points"]):
        raise S.SetupError("应力、时间要大于 0，蠕变应变不能为负")
    if any(len(c["points"]) < 2 for c in out):
        raise S.SetupError("每个应力至少要两个时间点")
    return out


def fit_creep(curves: list[dict], law: str) -> dict:
    from analysis.fea import nlmat

    try:
        return nlmat.fit_creep(curves, law)
    except ValueError as e:
        raise S.SetupError(str(e)) from None


def creep_spec(row: dict, temperature_c: float) -> str:
    return S.format_params({**row, "temperature_c": temperature_c}, PARAMS, "creep", digits=8)

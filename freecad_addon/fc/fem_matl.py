"""非线性材料在“分析设置”里的写法（细则-F14 PR ⑥）：超弹性、蠕变、长期模量。不需要 FreeCAD。

零件表的“参数”一栏照分析步的写法“名字=值；…”，出处写在“出处”一栏；试验数据由“由试验数据拟合”窗口带进来，跟着这一行走。
参数没有缺省值；认不得的名字、写错的数直接报错。
"""

from __future__ import annotations

from freecad_addon.fc import fem_setup as S

MODELS = ("hyperelastic", "creep", "isochronous")
NAMES = {"hyperelastic": "超弹性（橡胶；不选材料库）", "creep": "蠕变（逐步算，配“蠕变”分析步）", "isochronous": "长期模量（等时应力—应变曲线）"}
HYPER = {"neo_hookean": "Neo-Hookean", "mooney_rivlin": "Mooney-Rivlin", "yeoh": "Yeoh", "ogden": "Ogden"}
LAWS = {"norton": "Norton", "time_hardening": "时间硬化"}
PARAMS = {
    "hyperelastic": (("name", "名称", "str"), ("model", "模型", "hyper"), ("c10_mpa", "C10 MPa", "float"), ("c01_mpa", "C01 MPa", "float"),
                     ("c20_mpa", "C20 MPa", "float"), ("c30_mpa", "C30 MPa", "float"), ("ogden", "Ogden 各项 μ MPa:α", "pairs1:mu_mpa,alpha"),
                     ("bulk_modulus_mpa", "体积模量 MPa", "float"), ("density_kg_m3", "密度 kg/m³", "float"),
                     ("stretch_range", "适用伸长比", "range"), ("allowable_stretch", "许用伸长比", "float")),
    "creep": (("law", "蠕变律", "law"), ("a", "A（MPa、h）", "float"), ("n", "n", "float"), ("m", "m", "float"),
              ("max_stress_mpa", "试验最大应力 MPa", "float"), ("max_time_h", "试验最长时间 h", "float"), ("temperature_c", "温度 ℃", "float")),
    "isochronous": (("life_h", "曲线对应时间 h", "float"), ("design_life_h", "设计寿命 h", "float"), ("temperature_c", "温度 ℃", "float"),
                    ("points", "曲线 应变:应力 MPa", "pairs1:strain,stress_mpa")),
}
REQUIRED = {"hyperelastic": ("name", "model"), "creep": ("law", "a", "n", "max_stress_mpa", "max_time_h", "temperature_c"),
            "isochronous": ("life_h", "design_life_h", "temperature_c", "points")}
MODES = {"uniaxial": "单轴拉伸 / 压缩", "equibiaxial": "等双轴拉伸", "planar": "平面拉伸（纯剪）"}


def text_of(kind: str, spec: dict) -> str:
    """算例里的材料段 → 面板“参数”一栏"""
    return S.format_params(spec, PARAMS, kind)


def spec_of(kind: str, text: str, source: str, test_data: list | None = None) -> dict:
    """面板一行 → 算例里的材料段；缺必填的报错"""
    out = S.parse_params(kind, text, PARAMS, NAMES)
    miss = [label for k, label, _t in PARAMS[kind] if k in REQUIRED[kind] and k not in out]
    if miss:
        raise S.SetupError(f"{NAMES[kind].split('（')[0]}还要填：{'、'.join(miss)}")
    if not source.strip():
        raise S.SetupError(f"{NAMES[kind].split('（')[0]}的参数要写出处（试验报告、材料厂数据表、手册）")
    out["source"] = source.strip()
    if test_data and kind in ("hyperelastic", "creep"):
        out["test_data"] = test_data
    return out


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

"""零件的质量属性：看、改、恢复（问渠 CAD 0.7.4，对标 Adams 1.2 零件属性 / Mass Properties）。

三种来源（describe 也按这个顺序用）：
1. 用户在“零件属性”里填的——存在零件上（FapMassKg、FapCmMm、FapInertia，零件坐标系），FapSource = “用户填写”；
2. 模板转来的（MJCF 的 <inertial>，0.7.3）——同样的属性，FapSource = “MJCF …”；
3. 按材料 × 几何算（FreeCAD 的体积、质心、惯性矩阵 × 材料密度）。
用户改模板零件时，模板原值存进 FapOrigProps，“恢复原来的”放回去；改按材料算的零件，“恢复”就是删掉这些属性。
单位：kg、mm、kg·m²；对外一律地面系（装配位置），存的是零件坐标系，零件挪了也对。
"""

from __future__ import annotations

import json

import numpy as np

PROPS = ("FapMassKg", "FapCmMm", "FapInertia", "FapSource")
USER = "用户填写（零件属性对话框）"


def _R(part):
    return np.array(part.Placement.Rotation.Matrix.A).reshape(4, 4)[:3, :3]


def from_material(assembly, part) -> dict:
    """按材料 × 几何算（不管零件上存的值）"""
    from analysis.mbd.assembly import mass_properties
    from freecad_addon.fc.mbd_assembly import _leaves, _solid_props

    solids = [sp for sp in (_solid_props(assembly, part, sub, leaf) for sub, leaf in _leaves(part)) if sp]
    m, c, I, problems = mass_properties({"id": part.Name, "label": part.Label, "solids": solids})
    mats = sorted({f"{s['material']}（{s['density_kg_m3']:g} kg/m³）" for s in solids if s.get("density_kg_m3")})
    return {"mass_kg": m, "cm_mm": [float(x) for x in c], "inertia_kg_m2": np.asarray(I).tolist(), "problems": problems,
            "source": f"按材料算：{'、'.join(mats)}" if mats else "按材料算", "kind": "material"}


def current(assembly, part) -> dict:
    """动力学现在用的值：零件上存的（用户 / 模板），没有就按材料算"""
    from freecad_addon.fc.template_assembly import mass_props

    given = mass_props(part)
    if given:
        kind = "user" if str(given.get("source", "")).startswith(USER) else "template"
        return {**given, "problems": [], "kind": kind}
    return from_material(assembly, part)


def principal(inertia) -> tuple[list, list]:
    """主惯量（由小到大，kg·m²）和主轴（地面系单位向量，按列）"""
    w, v = np.linalg.eigh(np.asarray(inertia, float))
    return w.tolist(), v.T.tolist()


def check(mass_kg, inertia) -> list[str]:
    """填的数合不合理：质量 > 0；惯量对称正定、满足三角不等式（任两个主惯量之和不小于第三个）"""
    out = []
    if not mass_kg or mass_kg <= 0:
        out.append("质量要大于 0")
    I = np.asarray(inertia, float)
    if not np.allclose(I, I.T, atol=1e-15 + 1e-9 * abs(I).max()):
        out.append("惯量张量要对称")
    w = np.linalg.eigvalsh(0.5 * (I + I.T))
    if w.min() <= 0:
        out.append("惯量张量要正定（主惯量都大于 0）")
    elif w[0] + w[1] < w[2] * (1 - 1e-9):
        out.append("主惯量不满足三角不等式（任两个之和不能小于第三个），物理上不存在这样的刚体")
    return out


def set_user(part, mass_kg, cm_mm, inertia_kg_m2):
    """用户填的值（地面系）存到零件上（零件坐标系）；原来是模板值的先备份"""
    import FreeCAD as App

    probs = check(mass_kg, inertia_kg_m2)
    if probs:
        raise ValueError("；".join(probs))
    if hasattr(part, "FapMassKg") and not str(getattr(part, "FapSource", "")).startswith(USER) \
            and not getattr(part, "FapOrigProps", ""):
        if not hasattr(part, "FapOrigProps"):
            part.addProperty("App::PropertyString", "FapOrigProps", "AI Parts", "改之前的质量属性（JSON，恢复用）")
            part.setEditorMode("FapOrigProps", 2)
        part.FapOrigProps = json.dumps({"FapMassKg": part.FapMassKg, "FapCmMm": list(part.FapCmMm),
                                        "FapInertia": list(part.FapInertia), "FapSource": part.FapSource}, ensure_ascii=False)
    c = part.Placement.inverse().multVec(App.Vector(*cm_mm))
    R = _R(part)
    Il = R.T @ np.asarray(inertia_kg_m2, float) @ R
    vals = {"FapMassKg": ("App::PropertyFloat", float(mass_kg)), "FapCmMm": ("App::PropertyVector", c),
            "FapInertia": ("App::PropertyFloatList", [float(Il[0, 0]), float(Il[1, 1]), float(Il[2, 2]),
                                                       float(Il[0, 1]), float(Il[0, 2]), float(Il[1, 2])]),
            "FapSource": ("App::PropertyString", USER)}
    for prop, (typ, val) in vals.items():
        if not hasattr(part, prop):
            part.addProperty(typ, prop, "AI Parts", "质量属性（问渠动力学直接用）")
        setattr(part, prop, val)


def reset(part) -> str:
    """恢复原来的：模板值放回去，或删掉（回到按材料算）；返回恢复成了哪种"""
    orig = getattr(part, "FapOrigProps", "")
    if orig:
        for k, v in json.loads(orig).items():
            setattr(part, k, tuple(v) if k == "FapCmMm" else v)
        part.removeProperty("FapOrigProps")
        return "template"
    for p in (*PROPS, "FapOrigProps"):
        if hasattr(part, p):
            part.removeProperty(p)
    return "material"

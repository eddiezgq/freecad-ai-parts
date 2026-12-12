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


def _mods():
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_flow as F

    return B, F

STEP_TYPES = ("static", "modal", "buckling", "harmonic", "transient")
STEP_NAMES = {"static": "静力", "modal": "模态", "buckling": "屈曲", "harmonic": "谐响应", "transient": "瞬态"}
CASE_KINDS = ("dead", "operating", "accidental", "test", "other")
CASE_NAMES = {"dead": "自重", "operating": "工作", "accidental": "偶然（急停、冲击）", "test": "试验", "other": "其他"}
PLASTIC = ("elastic", "perfectly_plastic", "curve")
PLASTIC_NAMES = {"elastic": "线弹性", "perfectly_plastic": "理想弹塑性（屈服强度取材料库）", "curve": "弹塑性曲线（真应力—塑性应变，须写出处）"}


class SetupError(ValueError):
    pass


# 分析步参数：（schema 键, 界面上的名字, 类型）。物理参数（阻尼比、频率范围、时间）不给缺省值，由人填；不填的可选项不写
PARAMS = {
    "static": (("large_deformation", "大变形", "bool"), ("combination", "组合", "str")),
    "modal": (("n_modes", "阶数", "int"), ("prestress", "预应力", "bool")),
    "buckling": (("n_modes", "阶数", "int"),),
    "harmonic": (("f_min_hz", "最低频率 Hz", "float"), ("f_max_hz", "最高频率 Hz", "float"), ("damping_ratio", "阻尼比", "float"),
                 ("n_points", "点数", "int"), ("n_modes", "模态数", "int")),
    "transient": (("end_time_s", "结束时间 s", "float"), ("time_step_s", "时间步长 s", "float"), ("damping_ratio", "阻尼比", "float"),
                  ("amplitude", "幅值表 时间:系数", "amp"), ("n_modes", "模态数", "int")),
}
YES, NO = ("是", "yes", "true", "1"), ("否", "no", "false", "0", "")


def format_params(step: dict) -> str:
    """分析步 → 界面上的参数文字，如“最低频率 Hz=10；最高频率 Hz=2000；阻尼比=0.02”（英文界面用英文名、“; ”）"""
    from assist import i18n

    en = i18n.lang() == "en"
    out = []
    for key, label, kind in PARAMS.get(step.get("type"), ()):
        if key not in step:
            continue
        v = step[key]
        if kind == "bool":
            v = ("yes" if v else "no") if en else ("是" if v else "否")
        elif kind == "amp":
            v = ", ".join(f"{p['time_s']:g}:{p['factor']:g}" for p in v)
        elif isinstance(v, float):
            v = f"{v:g}"
        out.append(f"{i18n.t(label) if en else label}={v}")
    return ("; " if en else "；").join(out)


def parse_params(kind: str, text: str) -> dict:
    """界面上的参数文字 → 分析步的键值。名字认中文、英文和 schema 键名；认不得的名字、写错的数直接报错，不猜"""
    from assist import i18n

    spec = {}
    for key, label, t in PARAMS.get(kind, ()):
        for name in (label, i18n.t(label), key):
            spec[name] = (key, t)
    out: dict = {}
    for part in [p.strip() for p in text.replace(";", "；").split("；") if p.strip()]:
        if "=" not in part:
            raise SetupError(f"参数“{part}”要写成 名字=值")
        name, val = (x.strip() for x in part.split("=", 1))
        if name not in spec:
            raise SetupError(f"{STEP_NAMES.get(kind, kind)}没有参数“{name}”（可写：{'、'.join(x[1] for x in PARAMS.get(kind, ()))}）")
        key, t = spec[name]
        try:
            if t == "bool":
                if val.lower() not in YES + NO:
                    raise ValueError
                if val.lower() in YES:
                    out[key] = True
            elif t == "str":
                if val:
                    out[key] = val
            elif t == "int":
                out[key] = int(val)
            elif t == "float":
                out[key] = float(val)
            else:
                pts = []
                for pair in [x.strip() for x in val.replace("，", ",").split(",") if x.strip()]:
                    a, b = pair.split(":")
                    pts.append({"time_s": float(a), "factor": float(b)})
                out[key] = pts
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
    return out


def _load_objects(analysis) -> list:
    """可以指定工况的载荷对象（FEM 自带的力、压力、离心、重力，和本仓库的载荷对象）"""
    B, _F = _mods()
    out = []
    for o in analysis.Group:
        if "FapPartOf" in o.PropertiesList or "FapMaterialId" in o.PropertiesList or "FapGeomOf" in o.PropertiesList:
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
        parts.append({"name": p.Name, "label": p.Label, "material": bb.get("material"),
                      "plasticity": pl["model"] if pl else "elastic", "curve": pl if pl and pl["model"] == "curve" else None})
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
    return {"parts": parts, "loads": loads, "load_cases": copy.deepcopy(rest.get("load_cases") or []),
            "combinations": copy.deepcopy(rest.get("combinations") or []), "steps": copy.deepcopy(steps),
            "mesh_size_mm": (rest.get("mesh") or {}).get("size_mm")}


def _check(cfg: dict) -> None:
    from analysis.common import materials

    if not cfg.get("parts"):
        raise SetupError("分析里还没有零件：先用 FEM 工作台的固定、力、压力等加在零件的面上")
    for p in cfg["parts"]:
        if not p.get("material"):
            raise SetupError(f"零件 {p.get('label') or p['name']} 还没选材料")
        if p["material"] not in materials._table():
            raise SetupError(f"材料 {p['material']} 不在材料库里")
        model = p.get("plasticity") or "elastic"
        if model not in PLASTIC:
            raise SetupError(f"材料模型 {model} 不认")
        if model == "curve":
            c = p.get("curve") or {}
            if not (c.get("points") and str(c.get("source") or "").strip()):
                raise SetupError(f"零件 {p.get('label') or p['name']} 的弹塑性曲线要填点表和出处")
    ms = cfg.get("mesh_size_mm")
    if ms is not None and not (isinstance(ms, (int, float)) and ms > 0):
        raise SetupError("网格尺寸要是正数（mm），或留空 = 自动")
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
    if cases:
        miss = [x.get("label") or x["name"] for x in cfg.get("loads") or [] if x.get("case") not in cases]
        if miss:
            raise SetupError("有工况时每个载荷都要指定工况：" + "、".join(miss))


def _plasticity(p: dict) -> dict | None:
    m = p.get("plasticity") or "elastic"
    if m == "elastic":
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
    doc = analysis.Document
    by_name = {p.Name: p for p in _parts(analysis)}
    old_rest = B._jget(analysis, "FapStudy")
    rest = copy.deepcopy(old_rest) if old_rest else {"format": "fea-study/1", "name": analysis.Label}
    old_bodies = {b["id"]: b for b in rest.get("bodies") or []}
    snapshot = {o.Name: {k: getattr(o, k) for k in ("FapBody", "FapMaterialId", "FapItem", "FapKey") if k in o.PropertiesList}
                for o in [analysis, *doc.Objects]}
    snapshot[analysis.Name]["FapStudy"] = getattr(analysis, "FapStudy", None)
    made: list[str] = []
    try:
        used = {b["id"] for b in old_bodies.values()}
        bodies = []
        for p in cfg["parts"]:
            part = by_name.get(p["name"])
            if part is None:
                raise SetupError(f"零件 {p['name']} 不在这个分析里")
            b = B._jget(part, "FapBody")
            if b is None:
                n = 1
                while f"b{n}" in used:
                    n += 1
                used.add(f"b{n}")
                b = {"id": f"b{n}", "step_path": F.part_step(part, step_dir or F.work_dir(analysis) / "parts")}
            b = {**old_bodies.get(b["id"], b), "material": p["material"]}
            b.pop("plasticity", None)
            pl = _plasticity(p)
            if pl:
                b["plasticity"] = pl
            B._prop(part, "FapBody", json.dumps(b, ensure_ascii=False))
            mat = next((o for o in analysis.Group if "FapMaterialId" in o.PropertiesList
                        and any(r[0] is part for r in o.References)), None)
            if mat is None:
                made.append(B._material(doc, analysis, part, p["material"]).Name)
            else:
                mat.FapMaterialId = p["material"]
            bodies.append(b)
        rest["bodies"] = bodies
        rest["steps"] = copy.deepcopy(cfg["steps"])
        if "mesh_size_mm" in cfg:                    # 细则-F3：大模型在界面里调网格（空 = 自动：包络对角线 / 30）
            mesh = {k: v for k, v in (rest.get("mesh") or {}).items() if k != "size_mm"}
            if cfg["mesh_size_mm"]:
                mesh["size_mm"] = float(cfg["mesh_size_mm"])
            if mesh:
                rest["mesh"] = mesh
            else:
                rest.pop("mesh", None)
        for k in ("load_cases", "combinations"):
            if cfg.get(k):
                rest[k] = copy.deepcopy(cfg[k])
            else:
                rest.pop(k, None)
        pv = rest.get("provenance")
        if pv and old_rest and any(old_rest.get(k) != rest.get(k) for k in ("bodies", "steps", "load_cases", "combinations", "mesh")):
            basis = [x for x in pv.get("basis") or [] if x.get("target") != "/steps"]
            basis.append({"target": "/steps", "source": "human", "note": "在“分析设置”里改过"})
            pv["basis"] = basis
            if pv.get("drafted_by") == "ai" and pv.get("confirmed_by_human"):
                pv["confirmed_by_human"] = False
                pv.pop("confirmed_by", None)
                pv.pop("confirmed_at", None)
        B._prop(analysis, "FapStudy", json.dumps(rest, ensure_ascii=False))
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
        doc.recompute()
        return study
    except Exception:
        for name in made:
            if doc.getObject(name):
                doc.removeObject(name)
        for oname, props in snapshot.items():
            o = doc.getObject(oname)
            if o is None:
                continue
            for k in ("FapBody", "FapMaterialId", "FapItem", "FapKey", "FapStudy"):
                if k in o.PropertiesList and k not in props:
                    o.removeProperty(k)
                elif k in props and props[k] is not None:
                    setattr(o, k, props[k])
        doc.recompute()
        raise

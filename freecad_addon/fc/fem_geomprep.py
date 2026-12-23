"""“几何准备”页的文档操作（细则-F12 决定 8）：体检单、AI 建议、应用到分析、准备后的几何放进模型树、点一条高亮。

- 原模型不改：拆装配拆出的零件、准备后的几何都是新对象；原零件只是隐藏。
- 拆装配：拆出的每块成一个零件对象（FapBody 带新零件 id 与拆出的 STEP），候选连接、以后的支承载荷都引用它们；
  算例里仍是原零件 + geometry_prep.multi_solid，计算时按同样的签名重拆，面号一致。
- 合并碎面、去小特征、抽中面、抽梁、对称切割写进算例的 geometry_prep，计算时做；“准备后的几何”只是预览。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import FreeCAD
import Part

from assist.i18n import tr as T
from freecad_addon.fc import fem_bridge as B

PREP_GROUP = "FapPreparedGeometry"


def adopt(analysis, candidates: list, work: Path) -> list[str]:
    """几何准备在“分析设置”之前做：分析里还没有接管的零件（没有 FapBody）就先接管——导出 STEP、编号 b1、b2……
    材料留给“分析设置”填。candidates：约束引用到的零件、选中的零件或文档里的实体。返回新接管的零件 id（界面线程里调）"""
    from freecad_addon.fc import fem_flow as F

    doc = analysis.Document
    have = _parts(doc)
    if have:
        return []
    rest = copy.deepcopy(B._jget(analysis, "FapStudy") or {"format": "fea-study/1", "name": analysis.Label,
                                                           "steps": [{"id": "s1", "type": "static"}]})
    used = {b["id"] for b in rest.get("bodies") or []}
    out = []
    for part in [*F._ref_parts(analysis), *[c for c in candidates if c not in F._ref_parts(analysis)]]:
        if not getattr(part, "Shape", None) or not part.Shape.Solids or B._jget(part, "FapBody"):
            continue
        n = 1
        while f"b{n}" in used:
            n += 1
        used.add(f"b{n}")
        b = {"id": f"b{n}", "step_path": F.part_step(part, work / "parts")}
        B._prop(part, "FapBody", json.dumps(b, ensure_ascii=False))
        rest.setdefault("bodies", []).append(b)
        out.append(b["id"])
    if out:
        B._prop(analysis, "FapStudy", json.dumps(rest, ensure_ascii=False))
    return out


def survey(analysis) -> tuple[dict, dict]:
    """(算例, 体检单)。可在后台线程里调：只读文档"""
    from analysis.fea import geomsurvey

    study, _note = B.fem_to_study(analysis)
    for b in study["bodies"]:
        b["step_path"] = B._abs(b["step_path"], analysis.Document)
    return study, geomsurvey.survey(study)


def ui_text(it: dict) -> str:
    """体检单一条 → 面板上的一行（可翻译）"""
    d, k = it["detail"], it["kind"]
    if k == "overlap":
        return T(f"重叠 {d['volume_mm3']:.6g} mm³：只能回 CAD 改")
    if k == "assembly":
        return T(f"一个 STEP 里 {d['solids']} 块实体：拆成 {len(d['new_ids'])} 个零件")
    if k == "contact":
        return T(f"零件 {d['a']['body']} 与 {d['b']['body']} 贴合（面 {d['a']['faces'][0]} / 面 {d['b']['faces'][0]}）")
    if k == "gap":
        return T(f"零件 {d['a']['body']} 与 {d['b']['body']} 之间缝隙 {d['distance_mm']:.6g} mm")
    if k == "narrow_face":
        return T(f"{len(d['faces'])} 个窄条面，最窄 {d['width_min_mm']:.6g} mm：合并碎面")
    if k == "small_feature":
        size = d.get("radius_mm", d.get("width_mm"))
        if d["what"] == "hole":
            return T(f"面 {d['face']}：小孔 {size:.6g} mm：只为划网格去掉")
        return T(f"面 {d['face']}：小圆角 {size:.6g} mm：只为划网格去掉")
    if k == "thin_wall":
        return T(f"等厚薄壁 {d['thickness_mm']:.6g} mm：抽中面按壳算")
    if k == "member":
        return T(f"等截面直杆，长 {d['length_mm']:.6g} mm：抽梁")
    if k == "symmetry":
        return T("几何对称（两个面）：切四分之一") if d.get("quarter") else T("几何对称（一个面）：切一半")
    return k


def _parts(doc) -> dict:
    return {B._jget(o, "FapBody")["id"]: o for o in doc.Objects if B._jget(o, "FapBody")}


def highlight(analysis, it: dict) -> list[tuple[object, list[str]]]:
    """点一条要选中的东西：[(零件对象, ["Face3", …])]；面对不上（拆开后才有的零件还没建）时只选零件"""
    doc = analysis.Document
    parts = _parts(doc)
    d = it["detail"]
    want: list[tuple[str, list[int]]] = []
    if it["kind"] in ("contact", "gap"):
        want = [(d["a"]["body"], d["a"]["faces"]), (d["b"]["body"], d["b"]["faces"])]
    elif it["kind"] == "small_feature":
        want = [(it["body"], [d["face"]])]
    elif it["kind"] == "narrow_face":
        want = [(it["body"], d["faces"])]
    else:
        want = [(it["body"], [])]
    out = []
    for bid, faces in want:
        part = parts.get(bid)
        if part is None:
            continue
        subs = []
        if faces:
            b = B._jget(part, "FapBody")
            try:
                fm = B.face_map(part.Shape, B.face_table(B._abs(b["step_path"], doc)))
            except B.BridgeError:                     # 装配 STEP 的原零件对不上面号：只选零件
                fm = {}
            subs = [f"Face{fm[f]}" for f in faces if f in fm]
        out.append((part, subs))
    return out


def _split_parts(analysis, study: dict, work: Path) -> list[str]:
    """拆装配：按 multi_solid 拆出的零件建成对象（已有的不重建），原零件隐藏。返回新建的零件 id"""
    from analysis.fea import geomprep

    doc = analysis.Document
    have = _parts(doc)
    todo = [ms for ms in (study.get("geometry_prep") or {}).get("multi_solid") or [] if ms["action"] == "split"]
    if not todo:
        return []
    only = {**study, "geometry_prep": {"multi_solid": todo}}
    new, _notes = geomprep.split(only, work)
    made = []
    olds = {ms["body"] for ms in todo}
    for b in new["bodies"]:
        if b["id"] in have or b["id"] in {x["id"] for x in study["bodies"]}:
            continue
        shape = Part.Shape()
        shape.read(b["step_path"])
        o = doc.addObject("Part::Feature", f"Fap_{b['id']}")
        o.Shape = shape
        parent = next(ms["body"] for ms in todo if any(s["id"] == b["id"] for s in ms["solids"]))
        o.Label = T(f"{b['id']}（拆自 {parent}）")
        B._prop(o, "FapBody", json.dumps({**{k: b[k] for k in ("id", "step_path", "material") if k in b}, "split_of": parent},
                                         ensure_ascii=False))
        made.append(b["id"])
    for bid in olds:
        if bid in have and getattr(have[bid], "ViewObject", None) is not None:
            have[bid].ViewObject.Visibility = False
    return made


def _add_connections(analysis, items: list[dict]) -> int:
    """候选连接建成 FEM 的绑定（Tie）/ 接触对象（与 study_to_fem 同样的对象，读回时缝隙容差、自动认出照留）"""
    import ObjectsFem
    from femtools.femutils import is_of_type

    doc = analysis.Document
    parts = _parts(doc)
    n0 = sum(1 for o in analysis.Group if str(getattr(o, "FapKey", "")).startswith("connections/")
             or is_of_type(o, "Fem::ConstraintTie") or is_of_type(o, "Fem::ConstraintContact"))

    def refs(body, ids):
        part = parts[body]
        b = B._jget(part, "FapBody")
        fm = B.face_map(part.Shape, B.face_table(B._abs(b["step_path"], doc)))
        return [(part, tuple(f"Face{fm[f]}" for f in ids))]
    for i, it in enumerate(items):
        name = f"Fap_connections_{n0 + i}"
        o = (ObjectsFem.makeConstraintTie if it["type"] == "bonded" else ObjectsFem.makeConstraintContact)(doc, name)
        o.References = refs(it["a"]["body"], it["a"]["faces"]) + refs(it["b"]["body"], it["b"]["faces"])
        if it.get("tolerance_mm") and "Tolerance" in o.PropertiesList:
            o.Tolerance = FreeCAD.Units.Quantity(f"{it['tolerance_mm']!r} mm")
        o.Label = T("绑定（几何准备认出）") if it["type"] == "bonded" else T("接触（几何准备认出）")
        analysis.addObject(o)
        B._prop(o, "FapItem", json.dumps(it, ensure_ascii=False))
        B._prop(o, "FapKey", f"connections/{n0 + i}")
    return len(items)


def _preview(analysis, work: Path) -> list:
    """准备后的几何放进模型树一个组里（只是预览；计算时按算例重做）"""
    from analysis.fea.study import prepare_geometry

    doc = analysis.Document
    study, _ = B.fem_to_study(analysis)
    old = doc.getObject(PREP_GROUP)
    if old is not None:
        for o in list(old.Group):
            doc.removeObject(o.Name)
        doc.removeObject(old.Name)
    if not study.get("geometry_prep"):
        return []
    for b in study["bodies"]:
        b["step_path"] = B._abs(b["step_path"], doc)
    from analysis.fea.study import StudyInvalid

    try:
        prepared, notes, _removed, _sym = prepare_geometry(study, work / "prepared", check=False)
    except StudyInvalid as e:                         # 几何做不出来（例如不等厚）：说明原因，不出预览
        FreeCAD.Console.PrintWarning(T(f"准备后的几何暂时出不了：{e}") + "\n")
        return []
    grp = doc.addObject("App::DocumentObjectGroup", PREP_GROUP)
    grp.Label = T("准备后的几何")
    out = []
    for b in prepared["bodies"]:
        shape = Part.Shape()
        shape.read(b["step_path"])
        o = doc.addObject("Part::Feature", f"FapPrepared_{b['id']}")
        o.Shape = shape
        o.Label = T(f"{b['id']}（准备后）")
        grp.addObject(o)
        if getattr(o, "ViewObject", None) is not None:       # 和原零件重合：缺省藏起来、点不中，免得把支承、载荷加到预览上
            o.ViewObject.Selectable = False
            o.ViewObject.Visibility = False
        out.append(o)
    B._prop(grp, "FapNotes", json.dumps(notes, ensure_ascii=False))
    return out


def apply(analysis, study: dict, sv: dict, chosen: dict, work: Path, suggestion: dict | None = None) -> dict:
    """应用勾选：写进算例（geometry_prep）、建拆出的零件与候选连接、出准备后的几何。返回 {refused, parts, connections, prepared}"""
    from analysis.fea import geomsurvey

    new, refused = geomsurvey.apply(study, sv, chosen)
    work.mkdir(parents=True, exist_ok=True)
    rest = B._jget(analysis, "FapStudy") or {}
    rest = copy.deepcopy(rest)
    if new.get("geometry_prep"):
        rest["geometry_prep"] = new["geometry_prep"]
    else:
        rest.pop("geometry_prep", None)
    B._prop(analysis, "FapStudy", json.dumps(rest, ensure_ascii=False))
    made = _split_parts(analysis, {**study, "geometry_prep": new.get("geometry_prep") or {}}, work / "split")
    have = [c for c in study.get("connections") or []]
    added = [c for c in new.get("connections") or [] if c not in have]
    n = _add_connections(analysis, added)
    log = {"survey": sv, "chosen": chosen, "refused": refused, "ai": suggestion}
    B._prop(analysis, "FapGeomPrep", json.dumps(log, ensure_ascii=False))
    analysis.Document.recompute()
    prepared = _preview(analysis, work)
    analysis.Document.recompute()
    return {"refused": refused, "parts": made, "connections": n, "prepared": [o.Name for o in prepared]}

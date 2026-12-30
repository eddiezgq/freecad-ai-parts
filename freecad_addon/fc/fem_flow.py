"""FEM 工作台里的三步：一句话起草、计算并核查、出报告（ADR-0093 补充十二第 3 步）。需要 FreeCAD，不需要界面。

界面（`freecad_addon/gui/fem_commands.py`）只管输入与显示，逻辑都在这里，便于测试：
- `draft_into`：选中的零件 + 一句话 → AI 起草、程序核对 → 在文档里建 FEM 分析（约束、载荷是 FEM 工作台的对象），追问、未采用的提议记在节点上；
- `confirm_analysis`：工程师确认（写确认人；追问须由人处理完）；
- `prepare_run` / `compute` / `finish_run`：读回算例 → 后台计算（带可信度核查，留下求解器文件）→ 结果进原生后处理；
- `make_report`：Word（与 PDF）报告，带审核清单与可追溯信息；算例在计算后改过就拒绝出报告，要先重算；
- `adopt`：接管用 FEM 工作台自己的工具手建的分析（ADR-0096 第 6 步前补：免费版的主路径）——给零件选材料库的材料、
  按 CalculiX 求解器的分析类型定分析步，之后与起草来的分析一样“计算并核查”；
- `fatigue_inputs`：疲劳寿命用的参考应力与参考载荷，取自这次“计算并核查”的结果（ADR-0096 第 1 步：旧窗口的有限元部分退役）。

文档对象只能在界面线程里动：`compute` 不碰文档，可以放后台线程；其余在界面线程调用。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import FreeCAD

from freecad_addon.fc import fem_bridge as B


class FlowError(ValueError):
    pass


def work_dir(analysis) -> Path:
    """算例、结果、求解器文件、报告放在哪：文档存过盘就放在文档旁 <文档名>_fea/<分析名>/，否则放在 FreeCAD 用户目录下"""
    doc = analysis.Document
    if doc.FileName:
        base = Path(doc.FileName).with_suffix("")
        d = base.parent / f"{base.name}_fea" / analysis.Name
    else:
        d = Path(FreeCAD.getUserAppDataDir()) / "fap_fea" / doc.Name / analysis.Name
    d.mkdir(parents=True, exist_ok=True)
    return d


def adopted(analysis) -> bool:
    """这个分析是不是本仓库建的或已接管的（有算例）"""
    return "FapStudy" in analysis.PropertiesList


def _ref_parts(analysis) -> list:
    """手建分析里约束、载荷、网格引用到的零件（有实体的对象）"""
    out = []
    for o in analysis.Group:
        if o.TypeId.startswith("App::MaterialObject") or "Result" in o.TypeId or o.TypeId.startswith("Fem::FemSolver"):
            continue
        objs = [r[0] for r in (getattr(o, "References", None) or [])]
        if getattr(o, "Shape", None) is not None and o.TypeId.startswith("Fem::FemMesh"):
            objs.append(o.Shape)
        for x in objs:
            sh = getattr(x, "Shape", None) if x is not None else None
            if sh is not None and not sh.isNull() and (sh.Solids or sh.Faces or sh.Edges) and x not in out:
                out.append(x)                          # 壳（面）、梁（线）也算零件（细则-F5b）
    return out


def body_geometry(analysis, part) -> dict:
    """零件当实体、壳还是梁算：{"kind": …, "thickness_mm" / "section"}，并在壳厚度 / 梁截面对象上记下属于哪个实体（FapGeomOf
    由调用方写）。说不清的报 FlowError（细则-F5b）"""
    try:
        geo, _o = B.native_geometry(analysis, part)
    except B.BridgeError as e:
        raise FlowError(str(e)) from None
    return geo


def mark_geometry(analysis, part, body_id: str) -> None:
    """把零件上的壳厚度 / 梁截面对象记成这个实体的（读回算例时据此取厚度、截面）"""
    _geo, o = B.native_geometry(analysis, part)
    if o is not None:
        B._prop(o, "FapGeomOf", body_id)


def _fem_steps(analysis) -> list[dict]:
    """CalculiX 求解器对象的分析类型 → 分析步（没有求解器对象就是静力）"""
    solver = next((o for o in analysis.Group if hasattr(o, "AnalysisType")), None)
    if solver is None:
        return [{"id": "s1", "type": "static"}]
    t = solver.AnalysisType
    if t == "static":
        st = {"id": "s1", "type": "static"}
        # 1.1 是文字选项（linear / nonlinear），26.3 改成了是 / 否：只认文字的话，大变形会不声不响按线性算
        if getattr(solver, "GeometricalNonlinearity", "linear") in ("nonlinear", True):
            st["large_deformation"] = True
        return [st]
    if t == "frequency":
        return [{"id": "m1", "type": "modal", "n_modes": int(getattr(solver, "EigenmodesCount", 6) or 6)}]
    if t == "buckling":
        return [{"id": "b1", "type": "buckling", "n_modes": int(getattr(solver, "BucklingFactors", 1) or 1)}]
    raise FlowError(f"求解器的分析类型“{t}”本仓库不算：请在求解器里选静力（static）、模态（frequency）或屈曲（buckling）")


def adopt(analysis, material_id: str, step_dir: Path | None = None) -> dict:
    """接管手建的分析：引用到的零件（只认一个实体零件）导出 STEP，材料用材料库的 material_id（数值有出处，
    FEM 自己的材料卡不用），分析步按求解器的分析类型。之后用法与起草来的分析一样。返回算例"""
    from analysis.common import materials

    if adopted(analysis):
        raise FlowError("这个分析已经接管过了")
    if material_id not in materials._table():
        raise FlowError(f"材料 {material_id} 不在材料库里")
    parts = _ref_parts(analysis)
    if not parts:
        raise FlowError("分析里还没有约束或载荷引用零件：先用 FEM 工作台的固定、力、压力等加在零件的面上")
    if len(parts) > 1:
        raise FlowError("手建的分析现在只接管单个零件（引用到了 {}）；多个零件请用一句话起草".format(
            "、".join(p.Label for p in parts)))
    part = parts[0]
    if len(part.Shape.Solids) > 1:
        raise FlowError(f"{part.Label} 有 {len(part.Shape.Solids)} 个实体：手建的分析只接管单个实体")
    geo = body_geometry(analysis, part)
    step = part_step(part, step_dir or work_dir(analysis) / "parts")
    body = {"id": "b1", "step_path": step, "material": material_id, **({} if geo["kind"] == "solid" else geo)}
    mark_geometry(analysis, part, "b1")
    study = {"format": "fea-study/1", "name": analysis.Label, "bodies": [body], "steps": _fem_steps(analysis)}
    B._prop(part, "FapBody", json.dumps(body, ensure_ascii=False))
    B._prop(analysis, "FapStudy", json.dumps(study, ensure_ascii=False))
    B._material(analysis.Document, analysis, part, material_id)
    analysis.Document.recompute()
    return study


def part_step(obj, out_dir: Path) -> str:
    """零件对应的 STEP：零件是从 STEP 来的（FapStepPath）就用原文件；否则把形状导出成 STEP（面号由它定）"""
    p = getattr(obj, "FapStepPath", "") if "FapStepPath" in obj.PropertiesList else ""
    if p and Path(p).is_file():
        return p
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{obj.Name}.step"
    obj.Shape.exportStep(str(path))
    if "FapStepPath" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "FapStepPath", "Fap", "这个零件做有限元时用的 STEP 文件")
    obj.FapStepPath = str(path)
    return str(path)


def llm_client():
    """AI 客户端：设了 FAP_LLM_REPLAY（录制目录）就回放录制（演示、离线用，界面上会标明“回放”）；
    否则经模型网关真实调用（ADR-0096 第 2 步）：国内用 DeepSeek、其他地方用 Claude，出错换另一家；要对应的密钥。
    回放时请求里的模型按 FAP_AI_PROVIDER（claude / deepseek，缺省 claude）定，与录制对得上。"""
    from ingest.llm_extract import RecordedClient

    replay = os.environ.get("FAP_LLM_REPLAY")
    if replay:
        from assist.fea_draft import provider_model

        c = RecordedClient(Path(replay))
        c.model = provider_model((os.environ.get("FAP_AI_PROVIDER") or "").strip().lower() or None)
        return c
    from assist.llm import GatewayClient

    return GatewayClient()


def _model(client) -> str:
    from assist.fea_draft import DEFAULT_MODEL

    return getattr(client, "model", None) or DEFAULT_MODEL


def _pro(study: dict | None = None, feature: str | None = None) -> None:
    """问渠有限元免费版遇到专业版功能就拒绝（ADR-0096 第 5 步）；全功能版、有专业版授权时不拦"""
    from assist import fea_edition

    try:
        fea_edition.gate(study, feature=feature)
    except fea_edition.NeedsPro as e:
        raise FlowError(str(e)) from e


def draft_steps(doc, statement: str, part_objs: list, tmp_dir: Path | None = None) -> list[str]:
    """起草前的准备（界面线程）：检查输入，零件对应的 STEP"""
    _pro(feature="AI 一句话起草")
    if not statement.strip():
        raise FlowError("先写一句话：零件、材料、怎么支承、受什么载荷、要算什么")
    if not part_objs:
        raise FlowError("先在三维视图或模型树里选中要算的零件")
    tmp = tmp_dir or Path(FreeCAD.getUserAppDataDir()) / "fap_fea" / doc.Name / "parts"
    return [part_step(o, tmp) for o in part_objs]


def draft_study(statement: str, steps: list[str], client) -> dict:
    """识别特征、AI 起草、程序核对（不碰文档，可在后台线程里调）"""
    from assist import fea_draft as D

    return D.draft(statement, steps, client, model=_model(client))


def place_draft(doc, statement: str, part_objs: list, r: dict) -> dict:
    """把起草结果放进文档（界面线程）。返回 {"analysis", "questions", "rejected", "errors", "simulated", "replay"}"""
    study = r["study"]
    an = B.study_to_fem(doc, study, parts={b["id"]: part_objs[i] for i, b in enumerate(study["bodies"])})
    info = {"statement": statement, "questions": r["questions"], "rejected": r["rejected"], "errors": r["errors"],
            "simulated": r["simulated"], "replay": bool(os.environ.get("FAP_LLM_REPLAY")), "elapsed_s": r["elapsed_s"]}
    B._prop(an, "FapDraft", json.dumps(info, ensure_ascii=False))
    doc.recompute()
    return {"analysis": an, **info}


def draft_into(doc, statement: str, part_objs: list, client, tmp_dir: Path | None = None) -> dict:
    """三步合一（测试、脚本用）"""
    steps = draft_steps(doc, statement, part_objs, tmp_dir)
    return place_draft(doc, statement, part_objs, draft_study(statement, steps, client))


def confirm_analysis(analysis, by: str, questions_handled: bool) -> dict:
    """工程师确认。questions_handled：工程师声明追问都处理了（在 FEM 里补了约束 / 载荷，或判断不需要）"""
    from assist import fea_draft as D

    study, note = B.fem_to_study(analysis)
    if note["unsupported"]:
        raise FlowError("有对象本仓库算不了：" + "；".join(note["unsupported"]) + "（删掉或换成支持的约束再确认）")
    pv = study.get("provenance")
    if pv and pv.get("questions"):
        if not questions_handled:
            raise FlowError("还有追问没处理：" + "；".join(pv["questions"]))
        pv["questions"] = []
    try:
        s = D.confirm(study, by)
    except D.ConfirmRefused as e:
        raise FlowError(str(e)) from e
    B.commit(analysis, s, note["objects"])
    return s


def _follow_sketch(analysis) -> None:
    """拓扑优化还原成草图的零件（细则-F22）改过尺寸：约束、载荷跟到新形状上再算"""
    from freecad_addon.fc import fem_topo as G

    try:
        G.follow(analysis)
    except G.TopoError as e:
        raise FlowError(str(e)) from e


def prepare_run(analysis) -> tuple[dict, Path]:
    """读回算例，核对能不能算。返回（算例, 工作目录）"""
    from analysis.fea.study import StudyInvalid, validate

    _follow_sketch(analysis)
    study, note = B.fem_to_study(analysis)
    if note["unsupported"]:
        raise FlowError("有对象本仓库算不了：" + "；".join(note["unsupported"]))
    try:
        validate(study)
    except StudyInvalid as e:
        raise FlowError(str(e)) from e
    _pro(study)
    return study, work_dir(analysis)


def compute(study: dict, wd: Path) -> dict:
    """计算（带可信度核查），可在后台线程里调；算例、结果写进工作目录"""
    from analysis.fea import run_study, solve
    from assist import fea_edition

    _pro(study)
    cap = fea_edition.element_cap()
    if cap and not (study.get("mesh") or {}).get("max_elements"):
        study = {**study, "mesh": {**(study.get("mesh") or {}), "max_elements": cap}}
    (wd / "study.json").write_text(json.dumps(study, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    with solve.interactive():          # 界面里算：不设时限，能点“停止”（细则-F3 第二节第 2 条）
        res = run_study(study, keep_dir=str(wd / "solver"))
    (wd / "result.json").write_text(json.dumps(res, ensure_ascii=False) + "\n", encoding="utf-8")
    return res


def finish_run(analysis, result: dict, wd: Path) -> dict:
    """结果进原生后处理；旧的结果对象先删掉"""
    from freecad_addon.fc import fem_results

    doc = analysis.Document
    old = [o for o in analysis.Group if o.TypeId in ("Fem::FemResultObjectPython", "Fem::FemPostPipeline")]
    meshes = [o.Mesh for o in old if o.TypeId == "Fem::FemResultObjectPython" and o.Mesh]
    for o in old + [m for m in meshes if m not in old]:
        if doc.getObject(o.Name):
            doc.removeObject(o.Name)
    fem_results.clear_markers(doc)                  # 细则-F5b：上一次的坏单元标记
    out = fem_results.results_to_fem(analysis, result, wd / "solver")
    B._prop(analysis, "FapWorkDir", str(wd))
    return out


def last_run(analysis, what: str = "出报告") -> tuple[dict, dict, Path]:
    """这次“计算并核查”的（算例, 结果, 工作目录）；没算过，或算例在计算后又改过（与 FEM 里现在的不一致）就拒绝"""
    from assist import fea_report as R

    wd = Path(getattr(analysis, "FapWorkDir", "") or work_dir(analysis))
    sp, rp = wd / "study.json", wd / "result.json"
    if not rp.is_file() or not sp.is_file():
        raise FlowError("还没有计算结果：先点“计算并核查”")
    study = json.loads(sp.read_text(encoding="utf-8"))
    result = json.loads(rp.read_text(encoding="utf-8"))
    now, _note = B.fem_to_study(analysis)
    if R.fingerprint(now) != R.fingerprint(study):
        raise FlowError(f"算例在计算之后改过：先重新“计算并核查”，再{what}")
    return study, result, wd


def last_design(study: dict, wd: Path) -> dict | None:
    """这份算例上做过的设计方案比较（细则-F17）；没有，或算例之后改过，就不写进报告"""
    from assist import fea_report as R

    dp, rp = wd / "design" / "design.json", wd / "design" / "result.json"
    if not dp.is_file() or not rp.is_file():
        return None
    research = json.loads(dp.read_text(encoding="utf-8"))
    if R.fingerprint(research["study"]) != R.fingerprint(study):
        return None
    return {"research": research, "result": json.loads(rp.read_text(encoding="utf-8"))}


def last_topology(study: dict, wd: Path) -> dict | None:
    """这个零件是拓扑优化得来的（细则-F21）：优化要求与核查；算例之后改过就不写进报告"""
    from assist import fea_report as R

    p = wd / "topology.json"
    if not p.is_file():
        return None
    t = json.loads(p.read_text(encoding="utf-8"))
    d = ((t.get("data") or {}).get("designs") or [{}])[0]
    return t if d.get("study") and R.fingerprint(d["study"]) == R.fingerprint(study) else None


# 疲劳按“应力与参考载荷成正比”换算载荷谱：只有一个可变载荷、其余都是约束，才成立
FATIGUE_LOADS = {"force": lambda ld: sum(x * x for x in ld["vector_n"]) ** 0.5,
                 "torque": lambda ld: abs(ld["value_nm"]),
                 "moment": lambda ld: sum(x * x for x in ld["vector_nm"]) ** 0.5,
                 "pressure": lambda ld: abs(ld["value_mpa"]),
                 "bearing_load": lambda ld: abs(ld["force_n"])}
FATIGUE_UNITS = {"force": "N", "torque": "N·m", "moment": "N·m", "pressure": "MPa", "bearing_load": "N"}


def fatigue_inputs(analysis) -> dict:
    """疲劳寿命的输入，取自这次“计算并核查”的结果：
    参考应力 = 静力步的最大 von Mises 应力（避开约束面），参考载荷 = 算例里唯一的那个载荷的大小，材料 = 算例的材料。
    条件不满足就说明原因、不给（与安全系数同一规则：可信度没判“通过”不给）。"""
    study, result, _wd = last_run(analysis, "算疲劳寿命")
    if result.get("status") != "ok":
        raise FlowError("上次计算没有算出：" + "；".join(result.get("messages") or []))
    if len(study["bodies"]) != 1:
        raise FlowError("疲劳寿命现在只按单个零件算：这个算例有多个实体")
    body = study["bodies"][0]
    if body.get("kind", "solid") != "solid" or body.get("plasticity"):
        raise FlowError("疲劳寿命只按线弹性实体零件算（壳、梁、弹塑性的不算）")
    for s in study.get("supports") or []:
        if s["type"] == "displacement" and any(s.get(k) for k in ("ux_mm", "uy_mm", "uz_mm")):
            raise FlowError("算例里有不为零的强制位移：应力不随载荷成正比，不能按载荷谱换算")
    loads = study.get("loads") or []
    active = [ld for ld in loads if ld["type"] in FATIGUE_LOADS]
    other = [ld["type"] for ld in loads if ld["type"] not in FATIGUE_LOADS]
    if len(active) != 1 or other:
        raise FlowError("疲劳寿命要求算例里只有一个载荷（力、扭矩、力矩、压力或轴承载荷之一）作参考载荷，"
                        f"现在有 {len(active)} 个" + (f"，另有 {'、'.join(sorted(set(other)))}" if other else ""))
    statics = [s for s in result["data"]["steps"] if s.get("type") == "static" and not s.get("combination")]
    if len(statics) != 1:
        raise FlowError("疲劳寿命要求算例里正好有一个静力分析步")
    st = statics[0]
    if st.get("large_deformation") or any(x.get("large_deformation") for x in study.get("steps") or []):
        raise FlowError("大变形计算的应力不随载荷成正比，不能按载荷谱换算")
    verdict = (st.get("trust") or {}).get("verdict")
    if verdict != "pass":
        raise FlowError("静力结果的可信度核查没有判“通过”（结论：{}），不给疲劳寿命——与安全系数同一规则".format(
            {"fail": "不通过", "unknown": "未知"}.get(verdict, verdict)))
    ld = active[0]
    return {"stress_ref_mpa": st["vm_max_mpa"], "stress_at_mm": st.get("vm_max_at"), "load_ref": FATIGUE_LOADS[ld["type"]](ld),
            "load_type": ld["type"], "load_unit": FATIGUE_UNITS[ld["type"]], "material": body["material"], "step": st["id"]}


def make_report(analysis, *, number: str | None, revision: str, reason: str, explain_client=None, lang: str = "zh") -> dict:
    """出报告：用工作目录里这次计算的算例与结果；算例在计算后又改过（与 FEM 里现在的不一致）就拒绝，要先重算。
    lang：报告语言（zh / en，ADR-0096 第 3 步）；英文报告的 AI 解释也用英文写"""
    from assist import fea_report as R

    _pro(feature="正式报告")
    study, result, wd = last_run(analysis)
    sp = wd / "study.json"
    expl = R.explain(result, explain_client, model=_model(explain_client), lang=lang) if explain_client is not None else None
    name = f"{study.get('name', 'fea')}-报告.docx" if lang == "zh" else f"{study.get('name', 'fea')}-report.docx"
    try:
        got = R.build(study, result, wd / name, number=number, revision=revision,
                      reason=reason, explanation=expl, study_path=sp, lang=lang, design=last_design(study, wd), topology=last_topology(study, wd))
    except ValueError as e:
        raise FlowError(str(e)) from e
    pdf = R.to_pdf(Path(got["docx"]))
    return {"docx": str(got["docx"]), "pdf": str(pdf) if pdf else None, "ledger": str(got["ledger"]),
            "record": str(got["record"]), "explanation_rejected": (expl or {}).get("rejected", [])}

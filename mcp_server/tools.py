"""MCP 工具与 REST 共用的工具函数（M4a）。纯 Python 函数：入参与出参都是 JSON 可序列化的对象。

出错时抛出 ToolInputError，说明哪里不对；不静默忽略未知参数。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from engine.values import bounds
from ingest.llm_extract import CATEGORIES, targets
from kb.library import WITH_GENERATED_PREFIXES, Library

SEARCH_LIMIT_MAX = 200


class ToolInputError(ValueError):
    """工具入参不合法。"""


def _summary(comp: dict) -> dict:
    tm = targets(comp["category"])
    key = {t.split("/", 1)[1]: comp["params"][t.split("/", 1)[1]] for t, (spec, _) in tm.items()
           if spec.key and t.startswith("params/") and t.split("/", 1)[1] in comp["params"]}
    return {
        "id": comp["id"], "category": comp["category"], "vendor": comp["vendor"], "model": comp["model"],
        "key_params": {k: {x: v[x] for x in ("value", "min", "max", "nominal", "tol_upper", "tol_lower", "condition")
                           if x in v} for k, v in sorted(key.items())},
    }


def _field(comp: dict, name: str) -> dict | None:
    """params/<名> 或 ports/<端口>/<字段> 的参数值；也接受裸参数名。"""
    if name.startswith("ports/"):
        _, pid, field = name.split("/", 2)
        port = next((p for p in comp["ports"] if p["id"] == pid), None)
        return None if port is None else port["spec"].get(field)
    return comp["params"].get(name.removeprefix("params/"))


def _check_filters(category: str | None, params: dict) -> dict[str, tuple[float | None, float | None]]:
    if not isinstance(params, dict):
        raise ToolInputError("params 须为对象：{参数名: {min, max}}")
    if params and category is None:
        raise ToolInputError("按参数筛选时须指定品类 category")
    valid = {t for t in targets(category)} if category else set()
    out = {}
    for name, rng in params.items():
        target = name if name.startswith(("params/", "ports/")) else f"params/{name}"
        if target not in valid or target.startswith("dims/"):
            raise ToolInputError(f"品类 {category} 没有参数 {name!r}")
        spec = targets(category)[target][0]
        if spec.kind not in ("number", "integer"):
            raise ToolInputError(f"{name} 不是数值参数，不能按范围筛选")
        if not isinstance(rng, dict) or not rng or set(rng) - {"min", "max"}:
            raise ToolInputError(f"{name} 的筛选须写成 {{min, max}}（单位为标准单位 {spec.unit or '无'}）")
        lo, hi = rng.get("min"), rng.get("max")
        for v in (lo, hi):
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
                raise ToolInputError(f"{name} 的范围须为数字")
        if lo is not None and hi is not None and lo > hi:
            raise ToolInputError(f"{name} 的 min 大于 max")
        out[target] = (lo, hi)
    return out


def search_components(library: Library, *, category: str | None = None, vendor: str | None = None,
                      text: str | None = None, params: dict | None = None, limit: int = 50) -> dict:
    """结构化筛选组件。

    - category：品类；vendor：厂商（不分大小写）；text：关键词（全部出现在 id、厂商、型号、系列中）
    - params：{参数名: {min, max}}，标准单位；组件的值（范围或公差取两端）须全部落在区间内；缺该参数的组件不返回，
      数量记在 excluded_missing
    """
    if category is not None and category not in CATEGORIES:
        raise ToolInputError(f"未知品类 {category!r}，可选：{', '.join(CATEGORIES)}")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SEARCH_LIMIT_MAX:
        raise ToolInputError(f"limit 须为 1–{SEARCH_LIMIT_MAX} 的整数")
    filters = _check_filters(category, params or {})
    words = (text or "").casefold().split()
    hits, missing = [], 0
    for comp in library.all(category):
        if vendor and comp["vendor"].casefold() != vendor.casefold():
            continue
        hay = " ".join(str(comp.get(k, "")) for k in ("id", "vendor", "model", "series")).casefold()
        if any(w not in hay for w in words):
            continue
        ok = True
        for name, (lo, hi) in filters.items():
            c_lo, c_hi = bounds(_field(comp, name))
            if c_lo is None or c_hi is None:
                ok = False
                missing += 1
                break
            if (lo is not None and c_lo < lo) or (hi is not None and c_hi > hi):
                ok = False
                break
        if ok:
            hits.append(comp)
    return {"total": len(hits), "excluded_missing": missing,
            "components": [_summary(c) for c in hits[:limit]], "truncated": len(hits) > limit}


def get_component(library: Library, component_id: str) -> dict:
    comp = library.get(component_id)
    if comp is None:
        raise ToolInputError(f"组件不存在：{component_id}")
    return comp


_RANK = {"pass": 0, "warn": 1, "unknown": 2, "fail": 3}


def find_compatible(library: Library, component_id: str, port_id: str, *, category: str | None = None,
                    include_unknown: bool = True, via_adapters: bool = True, limit: int = 50) -> dict:
    """能连到该端口的组件及端口，附单连接校验结果（engine.link.check_link）。

    - 只返回不为 fail 的连接；include_unknown 为假时也去掉 unknown（数据缺失）的
    - via_adapters：对直连不通过的圆柱与法兰端口，再找能补上的转接件（轴套、适配法兰板），结果注明 via
    """
    from engine.checks_interface import connects_to
    from engine.link import check_link

    src = get_component(library, component_id)
    sport = next((p for p in src["ports"] if p["id"] == port_id), None)
    if sport is None:
        raise ToolInputError(f"组件 {component_id} 没有端口 {port_id}")
    if category is not None and category not in CATEGORIES:
        raise ToolInputError(f"未知品类 {category!r}")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SEARCH_LIMIT_MAX:
        raise ToolInputError(f"limit 须为 1–{SEARCH_LIMIT_MAX} 的整数")
    allowed = {"pass", "warn"} | ({"unknown"} if include_unknown else set())
    targets_types = connects_to(sport["type"])
    adapters = library.all("adapter") if via_adapters else []
    results = []
    for comp in library.all(category):
        if comp["id"] == component_id:
            continue
        for port in comp["ports"]:
            if port["type"] not in targets_types:
                continue
            direct = check_link(src, port_id, comp, port["id"])
            if direct["status"] in allowed:
                results.append({"component_id": comp["id"], "port_id": port["id"], **direct})
                continue
            if comp["category"] == "adapter" or port["type"] not in (
                    "mechanical.cyl_male", "mechanical.cyl_female", "mechanical.flange"):
                continue
            for ad in adapters:
                for p1 in ad["ports"]:
                    if p1["type"] not in targets_types:
                        continue
                    first = check_link(src, port_id, ad, p1["id"])
                    if first["status"] not in allowed:
                        continue
                    for p2 in ad["ports"]:
                        if p2["id"] == p1["id"] or port["type"] not in connects_to(p2["type"]):
                            continue
                        second = check_link(ad, p2["id"], comp, port["id"])
                        if second["status"] not in allowed:
                            continue
                        status = max(first["status"], second["status"], key=_RANK.__getitem__)
                        results.append({"component_id": comp["id"], "port_id": port["id"], "status": status,
                                        "via": {"adapter": ad["id"], "in": p1["id"], "out": p2["id"]},
                                        "findings": first["findings"] + second["findings"]})
    results.sort(key=lambda r: (_RANK[r["status"]], "via" in r, r["component_id"], r["port_id"],
                                (r.get("via") or {}).get("adapter", "")))
    return {"source": {"component_id": component_id, "port_id": port_id, "type": sport["type"]},
            "total": len(results), "results": results[:limit], "truncated": len(results) > limit}


def _schema_check(relative: str, obj: Any, what: str) -> None:
    from kb.validation import errors

    errs = errors(relative, obj)
    if errs:
        raise ToolInputError(f"{what}不符合 schema：" + "；".join(errs[:5]))


def _lang(lang: str) -> str:
    if lang not in ("zh", "en"):
        raise ToolInputError("lang 须为 zh 或 en")
    return lang


# ------------------------------------------------------------ 需求在一次会话里不丢条件（ADR-0099 41.0）

REQ_CONDITIONS = ("output_torque_cont_nm", "output_torque_peak_nm", "output_speed_rpm", "safety_factor", "load_inertia_kgm2",
                  "inertia_ratio_limit", "ambient_temp_c", "max_envelope_diameter_mm", "max_envelope_length_mm", "supply",
                  "fieldbus_protocol")
_COND_NAME = {"zh": {"supply": "供电", "ambient_temp_c": "环境温度", "max_envelope_diameter_mm": "外径上限",
                     "max_envelope_length_mm": "长度上限", "fieldbus_protocol": "总线", "safety_factor": "安全系数",
                     "output_torque_cont_nm": "连续扭矩", "output_torque_peak_nm": "峰值扭矩", "output_speed_rpm": "输出转速",
                     "load_inertia_kgm2": "负载惯量", "inertia_ratio_limit": "惯量比上限"},
              "en": {"supply": "supply", "ambient_temp_c": "ambient temperature", "max_envelope_diameter_mm": "max diameter",
                     "max_envelope_length_mm": "max length", "fieldbus_protocol": "fieldbus", "safety_factor": "safety factor",
                     "output_torque_cont_nm": "continuous torque", "output_torque_peak_nm": "peak torque",
                     "output_speed_rpm": "output speed", "load_inertia_kgm2": "load inertia", "inertia_ratio_limit": "inertia ratio limit"}}


def _same_ids(a: dict, b: dict) -> bool:
    return bool((a.get("id") and a.get("id") == b.get("id")) or (a.get("statement") and a.get("statement") == b.get("statement")))


def _same_requirement(a: dict, b: dict) -> bool:
    """是不是同一个需求：id 或原话相同；或者 a 写了的条件都与 b 一致（只是漏了几项）"""
    if _same_ids(a, b):
        return True
    return all(a[k] == b.get(k) for k in REQ_CONDITIONS if k in a)


def complete_requirement(system: dict, remembered: dict | None) -> tuple[dict, dict]:
    """系统里的需求少了这次会话确认过的条件（AI 组装系统时漏了，例如供电）就按原需求补上；同一需求而值不同的以原需求为准。
    返回（系统, {"carried": [...], "kept": [...]}）。remembered 为空或不是同一需求时原样返回"""
    note: dict[str, list] = {"carried": [], "kept": []}
    req = system.get("requirement") if isinstance(system, dict) else None
    if not remembered or not isinstance(req, dict) or not _same_requirement(req, remembered):
        return system, note
    new = dict(req)
    for k in REQ_CONDITIONS:
        if k not in remembered:
            continue
        if k not in new:
            new[k] = remembered[k]
            note["carried"].append(k)
        elif new[k] != remembered[k]:
            new[k] = remembered[k]
            note["kept"].append(k)
    if not note["carried"] and not note["kept"]:
        return system, note
    return {**system, "requirement": new}, note


def requirement_note_text(note: dict, lang: str = "zh") -> str:
    names = _COND_NAME["en" if lang == "en" else "zh"]
    parts = []
    if note.get("carried"):
        items = "、".join(names.get(k, k) for k in note["carried"]) if lang != "en" else ", ".join(names.get(k, k) for k in note["carried"])
        parts.append(("按原需求带入：" if lang != "en" else "Carried over from the confirmed requirement: ") + items)
    if note.get("kept"):
        items = "、".join(names.get(k, k) for k in note["kept"]) if lang != "en" else ", ".join(names.get(k, k) for k in note["kept"])
        parts.append(("与原需求不一致，按原需求：" if lang != "en" else "Differed from the confirmed requirement; the confirmed value was used: ") + items)
    return "；".join(parts) if lang != "en" else "; ".join(parts)


def with_requirement_note(out: dict, note: dict, lang: str = "zh") -> dict:
    """把“按原需求带入了哪些条件”写进工具结果（说明的开头也加一句，AI 和人都看得见）"""
    if not note or not (note.get("carried") or note.get("kept")):
        return out
    text = requirement_note_text(note, lang)
    out = {**out, "requirement_note": text, "requirement_carried": note.get("carried", []),
           "requirement_kept": note.get("kept", [])}
    if isinstance(out.get("explanation"), str):
        out["explanation"] = text + "\n" + out["explanation"]
    return out


def verify_system(library: Library, system: dict, *, lang: str = "zh") -> dict:
    """对一个系统（schema/system.schema.json）做全部 11 项校验，返回结构化报告与说明。"""
    from engine.explain import explain
    from engine.system import SystemError_
    from engine.validate import validate

    _lang(lang)
    _schema_check("system.schema.json", system, "系统")
    try:
        report = validate(system, library.get)
    except SystemError_ as exc:
        raise ToolInputError(str(exc)) from exc
    return {"report": report, "explanation": explain(report, lang)}


def compose_chain(library: Library, requirement: dict, *, top_n: int = 5, include_unknown: bool = False,
                  lang: str = "zh", generate_adapters: bool | None = None, allow_missing_drive: bool = False) -> dict:
    """按需求从组件库组合“电机 →（转接件）→ 减速器 + 驱动器”，返回校验过、排好序的候选方案（ADR-0029）。

    generate_adapters：库中没有合适的轴套或转接板时按端口尺寸生成（ADR-0041）。缺省（None）时，组件库里
    一个转接件都没有（如由公开目录建的真实组件库）就生成，否则不生成。生成件登记到会话中，后续复核、布局与
    导出按 id 能找到。
    allow_missing_drive：电机 + 减速器够用、只是库里没有带得动的驱动器时也给出，写明要什么样的驱动器（ADR-0319）；
    要同时 include_unknown。每个候选带 verdict：分清“通过，法兰按图订货”和“缺数据，待确认”。
    """
    from engine.compose import compose_chain as solve
    from engine.explain import explain, explain_candidates
    from engine.verdict import classify

    _lang(lang)
    _schema_check("requirement.schema.json", requirement, "需求")
    if isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 20:
        raise ToolInputError("top_n 须为 1–20 的整数")
    if generate_adapters is not None and not isinstance(generate_adapters, bool):
        raise ToolInputError("generate_adapters 须为 true、false 或不填")
    comps = library.all()
    if generate_adapters is None:
        generate_adapters = not any(c["category"] == "adapter" for c in comps)
    cands = solve(requirement, comps, top_n=top_n, include_unknown=include_unknown,
                  generate_adapters=generate_adapters, allow_missing_drive=allow_missing_drive)
    register = getattr(library, "register", None)
    for c in cands:
        for g in c.generated:
            if register is None:
                raise ToolInputError("当前组件库不能登记生成的转接件；请关闭 generate_adapters")
            register(g)
    return {
        "count": len(cands),
        "candidates": [{**c.to_dict(), "overall": c.overall, "explanation": explain(c.report, lang),
                        "verdict": classify(c.report, c.system, library.get)} for c in cands],
        "explanation": explain_candidates(cands, lang),
    }


def suggest_replacements(library: Library, layout: dict, instance: str, *, requirement: dict | None = None,
                         top_n: int = 5) -> dict:
    """换件建议（ADR-0052）：把布局中的一个实例换成同品类的其他组件，连接不变，整体重新校验；
    返回不为不通过的候选（排好序）及与当前相比结论变化的校验项。"""
    from freecad_addon.core import swap

    if requirement is not None:
        _schema_check("requirement.schema.json", requirement, "需求")
    if isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 20:
        raise ToolInputError("top_n 须为 1–20 的整数")
    item = next((i for i in layout.get("instances", []) if i["instance"] == instance), None)
    if item is None:
        raise ToolInputError(f"场景中没有实例 {instance}")
    comp = library.get(item["component"])
    if comp is None:
        raise ToolInputError(f"组件库中没有 {item['component']}")
    try:
        return swap.suggest(layout, instance, library.get, library.all(comp["category"]), requirement, top_n)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc


EXPORT_FORMATS = ("bom_csv", "bom_json", "system_json", "urdf")


def list_analyses() -> dict:
    """本机可用的分析模块（ADR-0056）：id、名称、是否可用、缺什么、怎么装。"""
    import analysis

    return {"modules": analysis.modules()}


def run_analysis(module: str, setup: dict, library: Library | None = None) -> dict:
    """运行一个分析模块（本机计算，不联网）；返回结果外壳（analysis-result/1）。结果不写入零件参数。
    数字孪生的 setup 可给 system（实例 → 组件 id），零件参数从组件库取（ADR-0057）。"""
    import analysis

    if not isinstance(setup, dict):
        raise ToolInputError("setup 须为对象")
    if module == "twin" and "system" in setup and library is not None:
        from analysis import twin

        setup = {k: v for k, v in setup.items() if k != "system"} | {
            "parts": twin.parts_from_system(setup["system"], library.get)}
    try:
        return analysis.run(module, setup)
    except analysis.UnknownModule as exc:
        raise ToolInputError(str(exc)) from exc


def export_system(library: Library, system: dict, *, format: str = "bom_csv") -> dict:
    """导出方案：bom_csv / bom_json / system_json（含校验报告与所用组件数据）/ urdf（须带 layout，ADR-0035）。

    返回 {"filename", "media_type", "content"}；content 为文本（CSV）或对象（JSON）。
    """
    import json

    from engine import export
    from engine.system import SystemError_
    from engine.validate import validate

    if format not in EXPORT_FORMATS:
        raise ToolInputError(f"format 须为 {', '.join(EXPORT_FORMATS)} 之一")
    _schema_check("system.schema.json", system, "系统")
    try:
        report = validate(system, library.get)
    except SystemError_ as exc:
        raise ToolInputError(str(exc)) from exc
    sid = system["id"]
    if format == "bom_csv":
        return {"filename": f"{sid}-bom.csv", "media_type": "text/csv",
                "content": export.bom_csv(system, library.get), "overall": report["overall"]}
    if format == "bom_json":
        return {"filename": f"{sid}-bom.json", "media_type": "application/json",
                "content": export.bom_json(system, library.get), "overall": report["overall"]}
    if format == "urdf":
        try:
            text = export.urdf(system, library.get)
        except ValueError as exc:
            raise ToolInputError(str(exc)) from exc
        return {"filename": f"{sid}.urdf", "media_type": "application/xml", "content": text,
                "overall": report["overall"], "note": export.URDF_DYNAMICS_NOTE}
    content = export.system_json(system, library.get, report)
    json.dumps(content, allow_nan=False)  # 确保是合法 JSON
    return {"filename": f"{sid}.json", "media_type": "application/json", "content": content,
            "overall": report["overall"]}


__all__: list[Any] = [
    "EXPORT_FORMATS",
    "SEARCH_LIMIT_MAX",
    "ToolInputError",
    "compose_chain",
    "export_system",
    "find_compatible",
    "get_component",
    "list_analyses",
    "run_analysis",
    "search_components",
    "verify_system",
]


def fea_draft(statement: str, step_paths: list[str], proposal: dict | None = None) -> dict:
    """AI 起草有限元算例（ADR-0093 补充十一）。不给 proposal：返回零件特征清单、起草规则与提议格式，由调用方的 AI 按它提议；
    给了 proposal：程序逐项核对，返回算例草稿（未确认，不能算）、未采用的提议及原因、追问。"""
    from assist import fea_draft as D

    if not isinstance(statement, str) or not statement.strip():
        raise ToolInputError("statement 须为一句话需求")
    if not step_paths or not all(isinstance(p, str) and Path(p).is_file() for p in step_paths):
        raise ToolInputError("step_paths 须为存在的 STEP 文件路径")
    parts = D.part_features(step_paths)
    if proposal is None:
        req = D.build_request(statement, parts)
        return {"instructions": req["system"], "context": req["user"], "proposal_schema": D.TOOL_SCHEMA,
                "next": "按 instructions 写 proposal（只用特征编号选面、每项附原话引用），再调用本工具并传入 proposal"}
    try:
        out = D.verify(proposal, statement, parts, response_id="mcp", model="调用方的 AI")
    except TypeError as exc:
        raise ToolInputError(str(exc)) from exc
    return {**out, "features": [p["text"] for p in parts],
            "next": "工程师逐项核对、答完追问并删掉 provenance.questions 后，用 python -m assist.fea confirm 算例 --by 姓名 确认"}


def fea_report(study: dict, out_path: str, result: dict | None = None, number: str | None = None,
               revision: str = "草稿", reason: str = "首次出稿", explanation: dict | None = None) -> dict:
    """有限元报告（Word，本机有 LibreOffice 时另出 PDF）。不给 result 就先算。explanation 是调用方 AI 写的解释与建议
    （{"paragraphs": [...], "suggestions": [...]}，数值只能用事实清单里的占位符），程序逐段核对，不合规的退回。
    不给 explanation 时，结果里带 explain_request（事实清单与规则），调用方可据此写一份再调用。"""
    from assist import fea_report as R

    if not isinstance(study, dict):
        raise ToolInputError("study 须为算例对象")
    if result is None:
        import analysis

        result = analysis.run("fea", study)
        if result["status"] != "ok":
            return {"status": "failed", "messages": result["messages"]}
    expl = None
    if explanation is not None:
        expl = R.verify_explanation(explanation, result)
        expl.update(model="调用方的 AI", response_id="mcp", prompt_version=R.PROMPT_VERSION, simulated=False)
    try:
        got = R.build(study, result, Path(out_path), number=number, revision=revision, reason=reason, explanation=expl)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc
    pdf = R.to_pdf(Path(got["docx"]))
    out = {"status": "ok", "docx": str(got["docx"]), "pdf": str(pdf) if pdf else None, "ledger": str(got["ledger"]),
           "record": str(got["record"]), "trust_verdict": result["data"].get("trust_verdict")}
    if expl is not None:
        out["explanation_rejected"] = expl["rejected"]
    else:
        req = R.build_request(result)
        out["explain_request"] = {"instructions": req["system"], "facts": req["user"], "schema": R.TOOL_SCHEMA}
    return out


def fea_question(study: dict, result: dict, question: str, kind: str = "question", out_dir: str | None = None) -> dict:
    """用户的疑问 / 报错 → 回归题草稿（待审，不进测试；ADR-0212 F9-9）"""
    from assist import fea_feedback as FB

    if not isinstance(study, dict) or not isinstance(result, dict):
        raise ToolInputError("study、result 须为对象")
    try:
        path = FB.draft(study, result, question, kind=kind, out_dir=Path(out_dir) if out_dir else None)
    except FB.FeedbackError as exc:
        raise ToolInputError(str(exc)) from exc
    return {"status": "pending", "draft": str(path),
            "next": "草稿不进测试：工程师核对后用 python -m assist.fea regress-confirm 草稿 --by 姓名 --public 确认"}


# ---------------------------------------------------------------- 结构件（ADR-0142 第 2 步）

STRUCTURAL_PORTS = {"link": ("end_a", "end_b"), "u_bracket": ("side_a", "side_b", "base"),
                    "flange_plate": ("face_a", "face_b")}


def _holes_arg(library: Library, name: str, spec: Any):
    """孔组入参：{pcd_mm, count, diameter_mm | thread, offset_deg, center_hole_mm}、{pitch_x_mm, pitch_y_mm, diameter_mm | thread}，
    或 {mate: "组件 id 端口 id"}（照对面端口开孔，ADR-0041 同一规则；对面有凸台时开中心孔，ADR-0142 第 7 节）"""
    from engine import structural as S

    if not isinstance(spec, dict):
        raise ToolInputError(f"孔组 {name} 要写成对象")
    try:
        if "mate" in spec:
            cid, _, pid = str(spec["mate"]).rpartition(".")
            comp = library.get(cid) if cid else None
            port = next((p for p in (comp or {}).get("ports", []) if p.get("id") == pid), None)
            if port is None:
                raise ToolInputError(f"孔组 {name}：找不到端口 {spec['mate']}（写成 组件id.端口id）")
            return S.mating(port, f"{comp.get('model', cid)} {pid}", comp)
        hole = {k: spec[k] for k in ("diameter_mm", "thread") if spec.get(k) is not None}
        if "pcd_mm" in spec:
            h = S.circle(spec["pcd_mm"], spec.get("count", 0), offset_deg=spec.get("offset_deg", 0.0), **hole)
            if spec.get("center_hole_mm") is not None:
                h = replace(h, center_d=float(spec["center_hole_mm"]), center_source="人给的中心孔径")
            return h
        if "pitch_x_mm" in spec:
            return S.rect(spec["pitch_x_mm"], spec.get("pitch_y_mm", 0), **hole)
    except S.StructuralError as exc:
        raise ToolInputError(f"孔组 {name}：{exc}") from exc
    raise ToolInputError(f"孔组 {name} 要给 pcd_mm（分度圆）、pitch_x_mm（矩形）或 mate（照对面端口）")


def generate_structural(library: Library, kind: str, dimensions: dict, holes: dict | None = None, *,
                        material: str = "aluminum_alloy", for_actuator: str | None = None,
                        end_b_opposite: bool = False) -> dict:
    """按尺寸生成结构件并登记到本会话（之后 place_component 能按 id 放）；返回组件"""
    from engine import structural as S

    if kind not in STRUCTURAL_PORTS:
        raise ToolInputError(f"kind 只能是 {'、'.join(STRUCTURAL_PORTS)}")
    holes = dict(holes or {})
    d = dict(dimensions or {})
    need = {"link": ("length_mm", "width_mm", "thickness_mm"),
            "u_bracket": ("height_mm", "width_mm", "thickness_mm") + (() if for_actuator else ("inner_width_mm",)),
            "flange_plate": ("diameter_mm", "thickness_mm")}[kind]
    missing = [k for k in need if d.get(k) is None]
    ports = [p for p in STRUCTURAL_PORTS[kind] if not (for_actuator and p.startswith("side_"))]
    missing += [f"holes.{p}" for p in ports if p not in holes]
    if missing:
        raise ToolInputError(f"缺少 {'、'.join(missing)}")
    h = {p: _holes_arg(library, p, holes[p]) for p in ports}
    try:
        if kind == "link":
            comp = S.link(d["length_mm"], d["width_mm"], d["thickness_mm"], h["end_a"], h["end_b"],
                          end_b_opposite=end_b_opposite, material=material)
        elif kind == "flange_plate":
            comp = S.flange_plate(d["diameter_mm"], d["thickness_mm"], h["face_a"], h["face_b"], material=material)
        elif for_actuator:
            act = library.get(for_actuator)
            if act is None:
                raise ToolInputError(f"组件库里没有 {for_actuator}")
            comp = S.u_bracket_for(act, d["height_mm"], d["width_mm"], d["thickness_mm"], h["base"], material=material)
        else:
            comp = S.u_bracket(d["inner_width_mm"], d["height_mm"], d["width_mm"], d["thickness_mm"],
                               h["side_a"], h["side_b"], h["base"], material=material)
    except S.StructuralError as exc:
        raise ToolInputError(str(exc)) from exc
    _register(library, comp)
    return {"component": comp}


def generate_fixture_element(library: Library, kind: str, dimensions: dict, system: dict, *,
                             material: str = "steel", options: dict | None = None) -> dict:
    """按尺寸生成孔系组合夹具元件（ADR-0164 第 1a 步）并登记到本会话（之后 place_component、connect_ports 用）"""
    from engine.fixture import elements as E

    if kind not in E.KIND_TEXT:
        raise ToolInputError(f"kind 只能是 {'、'.join(E.KINDS)}")
    d, sysd, opt = dict(dimensions or {}), dict(system or {}), dict(options or {})
    missing = [k for k in ("length_mm", "width_mm", "height_mm") if d.get(k) is None]
    missing += [f"system.{k}" for k in ("pitch_x_mm", "pitch_y_mm", "locating_bore_diameter_mm") if sysd.get(k) is None]
    if missing:
        raise ToolInputError(f"缺少 {'、'.join(missing)}（孔系按你的元件目录填，程序不猜）")
    allowed = {"height_range_mm", "pin_diameter_mm", "pin_land_width_mm", "v_angle_deg", "v_width_mm",
               "clamping_force_n", "clamping_force_condition", "clamp_reach_mm", "clamp_height_range_mm", "max_load_n",
               "faces", "operating_pressure_range_mpa", "clamping_force_table", "clamp_stroke_mm", "swing_angle_deg",
               "swing_direction", "arm_length_range_mm", "support_load_table", "admissible_pressure_table", *E.SHAPE_PARAMS}
    unknown = sorted(set(opt) - allowed)
    if unknown:
        raise ToolInputError(f"options 不认识：{'、'.join(unknown)}")
    if "faces" in opt:
        opt["faces"] = tuple(opt["faces"])
    if "height_range_mm" in opt:
        opt["height_range_mm"] = tuple(opt["height_range_mm"])
    try:
        hs = E.HoleSystem(sysd["pitch_x_mm"], sysd["pitch_y_mm"], sysd["locating_bore_diameter_mm"], sysd.get("thread"),
                          sysd.get("locating_fit"), sysd.get("system_name"), sysd.get("source") or "人给的孔系")
        comp = E.element(kind, system=hs, length_mm=d["length_mm"], width_mm=d["width_mm"], height_mm=d["height_mm"],
                         material=material, **opt)
    except (E.FixtureError, TypeError) as exc:
        raise ToolInputError(str(exc)) from exc
    _register(library, comp)
    return {"component": comp}


def _register(library: Library, comp: dict) -> None:
    register = getattr(library, "register", None)
    if register is None:
        raise ToolInputError("当前组件库不能登记生成件")
    try:
        register(comp)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc


def restore_generated(library: Library, component: dict) -> dict:
    """打开文档时把方案里存的生成件（转接件、结构件、夹具元件）重新登记到本会话。只认生成件；
    结构件按自己的参数与端口重算体积、质量，夹具元件按自己的参数重新生成，对不上的不登记（防止文档里的数被改过）。"""
    from engine import structural as S
    from kb.validation import errors

    cid = str((component or {}).get("id", ""))
    if not cid.startswith(WITH_GENERATED_PREFIXES):
        raise ToolInputError(f"只能恢复生成件（id 以 {'、'.join(WITH_GENERATED_PREFIXES)} 开头）：{cid}")
    bad = errors("component.schema.json", component)
    if bad:
        raise ToolInputError(f"{cid} 不合格：{'；'.join(bad[:3])}")
    if component["category"] == "structural":
        try:
            vol = S.volume_mm3(component)
        except (S.StructuralError, KeyError, TypeError, ValueError) as exc:
            raise ToolInputError(f"{cid} 造不出实体：{exc}") from exc
        mat = component["params"]["material"]["value"]
        want = round(S.DENSITY_KG_M3[mat] * vol * 1e-9, 5)
        if abs(component["params"]["mass_kg"]["value"] - want) > 1e-5:
            raise ToolInputError(f"{cid} 的质量与按尺寸重算的 {want} kg 对不上，不恢复")
    if component["category"] == "fixture_element":
        from engine.fixture import elements as E

        try:
            again = E.regenerate(component)
        except (E.FixtureError, KeyError, TypeError, ValueError) as exc:
            raise ToolInputError(f"{cid} 按自己的参数重算不出来：{exc}") from exc
        if again != {k: v for k, v in component.items()}:
            raise ToolInputError(f"{cid} 与按自己的参数重算的结果对不上，不恢复")
    _register(library, component)
    return {"restored": cid}


# ---------------------------------------------------------------- 组合夹具：库存台账、夹具记录、找旧夹具（ADR-0164 第 11 节）
def _fixture_store(enterprise_dir: str):
    from kb.fixture_store import FixtureStore

    if not enterprise_dir:
        raise ToolInputError("要给企业目录（库存台账、夹具记录放在那里，不进仓库）")
    return FixtureStore(Path(enterprise_dir))


def _fixture_part(part: dict):
    """零件 JSON（同 examples/fixtures/*.json：name、boxes、faces 或 "auto"、machined、mass_kg）→ PartDef"""
    import tempfile

    from assist import fixture_design as D

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "part.json"
        p.write_text(json.dumps(part, ensure_ascii=False), encoding="utf-8")
        try:
            return D.load_part(p)
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolInputError(f"零件格式不对：{exc}") from exc


def _fixture_lib(element_file: str, store):
    """元件库文件（同 examples/fixtures/stock.json）→ 底板、元件、设置；件数改用台账（在用的已扣掉）"""
    from assist import fixture_design as D
    from engine.fixture import inventory as I

    try:
        plates, _stock, comps, settings = D.load_stock(Path(element_file))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ToolInputError(f"元件库文件读不了：{exc}") from exc
    have = store.stock()
    return I.usable_plates(plates, have), plates, {k: have.get(k, 0) for k in comps}, comps, settings


def _inv(fn):
    from engine.fixture.inventory import InventoryError

    try:
        return fn()
    except InventoryError as exc:
        raise ToolInputError(str(exc)) from exc


def fixture_stock(enterprise_dir: str) -> dict:
    """现有库存（台账逐行相加，在用的已扣掉）与夹具记录的状态"""
    from engine.fixture import inventory as I

    st = _fixture_store(enterprise_dir)

    def run():
        lines = st.lines()
        return {"stock": I.replay(lines), "lines": len(lines), "ignored_files": st.stray_files(),
                "records": [{"id": r["id"], "part": r["part"]["name"], "version": r["version"],
                             "state": I.state(lines, r["id"])} for r in st.records()]}
    return _inv(run)


def fixture_receive(enterprise_dir: str, items: dict, operator: str, note: str = "") -> dict:
    return _inv(lambda: {"line": _fixture_store(enterprise_dir).receive(items, operator, note)})


def fixture_mount(enterprise_dir: str, record_id: str, operator: str) -> dict:
    return _inv(lambda: {"line": _fixture_store(enterprise_dir).mount(record_id, operator)})


def fixture_dismount(enterprise_dir: str, record_id: str, operator: str, damaged: dict | None = None) -> dict:
    return _inv(lambda: {"lines": _fixture_store(enterprise_dir).dismount(record_id, operator, damaged)})


def fixture_save_record(enterprise_dir: str, element_file: str, part: dict, candidate: dict, released_by: str,
                        revision: str = "", supersedes: str | None = None) -> dict:
    """按台账的库存校核候选；通过了存成夹具记录（冻结），没通过返回原因、不存"""
    from engine.fixture import inventory as I
    from engine.fixture import plan as P

    st = _fixture_store(enterprise_dir)
    pd = _fixture_part(part)
    try:
        cand = P.candidate_from_tool(candidate)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc
    plates, allp, stock, comps, settings = _inv(lambda: _fixture_lib(element_file, st))
    ev = P.evaluate(cand, pd, plates, stock, comps, settings)
    if P.verdict(ev) != "pass":
        return {"saved": None, "verdict": P.verdict(ev), "feedback": ev.feedback}

    def run():
        from kb.fixture_store import now

        version = int(st.record(supersedes)["version"]) + 1 if supersedes else 1
        rec = I.build_record(st.next_id(), pd, cand, settings, ev, comps, allp, released_by, now(), revision=revision,
                             version=version, supersedes=supersedes)
        st.save(rec)
        return {"saved": rec["id"], "verdict": "pass", "bom": rec["bom"], "steps": rec["assembly"]["steps"]}
    return _inv(run)


def fixture_find_old(enterprise_dir: str, element_file: str, part: dict, top: int = 5, reuse_first: bool = True) -> dict:
    """按形状相近排旧夹具（不用大模型）；reuse_first 时把排第一的按新零件全套校核，报能不能复用"""
    from engine.fixture import inventory as I
    from engine.fixture import similar as S

    st = _fixture_store(enterprise_dir)
    pd = _fixture_part(part)

    def run():
        try:
            ms = S.rank(pd, st.records(), top=top, mounted=I.in_use(st.lines()))
        except ValueError as exc:
            raise ToolInputError(str(exc)) from exc
        out = {"matches": [{"record": m.record_id, "part": m.part_name, "score": m.score, "in_use": bool(m.note)} for m in ms]}
        if reuse_first and ms:
            plates, _allp, stock, comps, settings = _fixture_lib(element_file, st)
            ru = S.reuse(st.record(ms[0].record_id), pd, plates, stock, comps, settings)
            out["reuse"] = {"record": ru.record_id, "kind": ru.kind, "verdict": ru.verdict, "usable": ru.usable,
                            "changed": ru.changed,
                            "notes": ru.notes,
                            "candidate": I.candidate_dict(ru.candidate) if ru.candidate else None,
                            "steps": list(ru.evaluation.assembly.steps) if ru.usable else []}
        return out
    return _inv(run)

"""问渠 CAD「AI 设计零件」面板背后的逻辑（ADR-0100 42.4，§3.1）：不依赖 FreeCAD 界面，普通 pytest 可测。

- run：需求原话 → AI 设计循环（assist.design）→ 通过的话生成模型、回读、二维图、BOM（assist.shaft_model）
- 三个页签的内容（HTML）：条件（每个数 + 原话引用）、每一轮（轴段表 + 校核结论，按通过 / 待确认 / 不通过着色）、AI 的问题与假设
- confirm：人确认后入企业库——模型文件与设计记录登记为企业资料（带 SHA-256），自制件由 41.4 的测量写成组件

显示的文字照旧写中文，按界面语言在显示时翻（assist.i18n.tr）。
"""

from __future__ import annotations

import json
import tempfile
from html import escape
from pathlib import Path

from assist.i18n import tr as T

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "ai-design" / "ls-upper-shaft" / "requirement.txt"
PART_TYPES = ("阶梯轴", "关节空心轴", "法兰盘", "电机安装支架", "轴承座", "减速箱箱体")
PARTS = {"法兰盘": "flange", "电机安装支架": "bracket", "轴承座": "housing", "减速箱箱体": "gearbox"}      # 非回转零件（ADR-0330、0331、0334、0335）：零件类型 → 设计结果里的 part_type
ENTERPRISE_KIND = {"法兰盘": "plate", "电机安装支架": "bracket", "轴承座": "housing", "减速箱箱体": "housing"}                 # 入企业库时的零件类型（assist.measure.PART_KINDS），其余是轴
EXAMPLES = {"阶梯轴": EXAMPLE, "关节空心轴": ROOT / "examples" / "ai-design" / "cobot-j2" / "requirement.txt",
            "法兰盘": ROOT / "examples" / "ai-design" / "cobot-j2-flange" / "requirement.txt",
            "电机安装支架": ROOT / "examples" / "ai-design" / "motor-bracket" / "requirement.txt",
            "轴承座": ROOT / "examples" / "ai-design" / "bearing-housing" / "requirement.txt",
            "减速箱箱体": ROOT / "examples" / "ai-design" / "gearbox-housing" / "requirement.txt"}
EXAMPLE_NAMES = {"阶梯轴": "平缝机上轴", "关节空心轴": "协作机器人 J2 输出轴", "法兰盘": "协作机器人 J2 连接法兰", "电机安装支架": "输送机伺服电机支架",
                 "轴承座": "平缝机上轴前轴承座", "减速箱箱体": "单级圆柱齿轮减速箱"}
DEFAULT_NAMES = {"阶梯轴": "上轴", "关节空心轴": "关节输出轴", "法兰盘": "连接法兰", "电机安装支架": "电机支架", "轴承座": "轴承座", "减速箱箱体": "减速箱箱体"}
HINT = "需求原话（转速、电机、机构参数、轴向位置、材料……；轴承型号可以不指定）"
HINTS = {"法兰盘": "需求原话（接哪个零件、扭矩和力、螺钉规格与拧紧力矩、摩擦系数、材料、安全系数……；少了会先问，不替你定）",
         "电机安装支架": "需求原话（电机型号、轴线高度、皮带力的大小方向和位置、扭矩、螺钉与拧紧力矩、摩擦系数、材料、安全系数、允许位移……；少了会先问，不替你定）",
         "轴承座": "需求原话（轴承型号、轴线高度、转速和寿命、轴对轴承座的力和方向、端盖螺钉、底脚螺钉与拧紧力矩、摩擦系数、材料、安全系数……；少了会先问，不替你定）",
         "减速箱箱体": "需求原话（中心距、两个齿轮的分度圆和齿顶圆、齿宽、扭矩、轴承型号、中心高、齿轮与内壁的间隙、端盖螺钉、合箱螺钉、地脚螺钉与拧紧力矩、摩擦系数、材料、安全系数……；少了会先问，不替你定）"}
COLORS = {"pass": "#1b7f3b", "unknown": "#a26b00", "fail": "#b3261e"}
STATUS = {"pass": "通过", "unknown": "待确认", "fail": "不通过"}
RESULT = {"pass": "全部通过", "pass_pending_data": "通过，只剩零件库缺数据的待确认", "stuck": "没有通过，停下交给人（4 轮用完，或 AI 判断改轴解决不了、不再改方案）",
          "unconfirmed": "手算都通过，有限元没有得出结论：待确认，不算通过",
          "needs_input": "条件不齐，先补原话"}


class ConfirmError(ValueError):
    pass


def _kind(kind: str | None) -> str:
    kind = kind or PART_TYPES[0]
    if kind not in PART_TYPES:
        raise ValueError(f"不认识的零件类型：{kind}")
    return kind


def _module(kind: str):
    kind = _kind(kind)
    if kind == "关节空心轴":
        from assist import joint_design as M
    elif kind == "法兰盘":
        from assist import flange_design as M
    elif kind == "电机安装支架":
        from assist import bracket_design as M
    elif kind == "轴承座":
        from assist import housing_design as M
    elif kind == "减速箱箱体":
        from assist import gearbox_design as M
    else:
        from assist import design as M
    return M


def is_part(result: dict) -> bool:
    """非回转零件（法兰盘等）的设计结果"""
    return result.get("part_type") in PARTS.values()


def _part_model(result: dict):
    from assist import bracket_model, flange_model, gearbox_model, housing_model

    return {"flange": flange_model, "bracket": bracket_model, "housing": housing_model, "gearbox": gearbox_model}[result["part_type"]]


def example_text(kind: str | None = None) -> str:
    """示例原话。Windows 上 git 检出可能把换行变成 \\r\\n，录制是按 \\n 录的：统一成 \\n，否则回放对不上（2026-11-18）"""
    return EXAMPLES[_kind(kind)].read_text(encoding="utf-8").replace("\r\n", "\n")


def example_client(kind: str | None = None):
    """没有密钥时用的录制回放（只对示例原话有效）"""
    from ingest.llm_extract import RecordedClient

    M = _module(kind)
    c = RecordedClient(M.RECORDINGS_DIR)
    c.model = M.DEFAULT_MODEL
    return c


def bearings(library) -> list[dict]:
    return [c for c in library.all() if c.get("category") == "bearing"]


def run(statement: str, client, library, out_dir: str | Path | None = None, *, kind: str | None = None, replay: bool = False,
        progress=None) -> dict:
    """设计并（通过时）生成模型。返回 {"result", "model"（generate 的摘要或 None）, "out_dir", "replay", "kind"}"""
    from assist import kt_record

    kind = _kind(kind)
    M = _module(kind)
    statement = statement.replace("\r\n", "\n")
    model = getattr(client, "model", None) or M.DEFAULT_MODEL
    out = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="wq-ai-design-"))
    kt = kt_record.replaying(M.RECORDINGS_DIR / "kt.json") if replay and kind not in PARTS else None   # 回放：用录制时的有限元结果，提示词才对得上
    if kind in PARTS:
        from assist import part_loop

        fin = part_loop.fea_replaying(M.RECORDINGS_DIR / "fea.json", M.finish) if replay else None
        res = M.design(statement, client, library, model=model, finish=fin, work_dir=out / "fea", progress=progress)
    elif kind == "关节空心轴":
        loads_fn = M.loads_replaying(M.RECORDINGS_DIR / M.LOADS_RECORD) if replay else None
        res = M.design(statement, client, bearings(library), library.all("reducer"), library.get, model=model, kt=kt,
                       loads_fn=loads_fn, progress=progress)
    else:
        res = M.design(statement, client, bearings(library), library.get, model=model, kt=kt, progress=progress)
    out.mkdir(parents=True, exist_ok=True)
    (out / "design-record.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=_finite) + "\n", encoding="utf-8")
    gen = None
    if str(res.get("status", "")).startswith("pass") or res.get("status") == "unconfirmed":
        if progress is not None:
            progress("生成三维模型并测量回读", None, None)
        if kind in PARTS:
            gen = _part_model(res).generate(res, out, library.get)
        elif kind == "关节空心轴":
            from assist import joint_model

            gen = joint_model.generate(res, out, library.get)
        else:
            from assist import shaft_model

            gen = shaft_model.generate(res, out, library.get)
    return {"result": res, "model": gen, "out_dir": str(out), "replay": replay, "kind": kind}


def _finite(x):
    return None if isinstance(x, float) else str(x)


def segments(result: dict, get) -> list[dict]:
    """采用那一轮方案的建模轴段（直径、长度、圆角；阶梯轴另有轴承）"""
    if result.get("part_type") == "joint_shaft":
        from assist import joint_model

        return joint_model.model_segments(result)[0]
    from assist import shaft_design as SD

    segs, _ = SD.check_proposal(_chosen(result)["proposal"], get)
    return segs


def drawing_extras(result: dict) -> dict:
    """工程图的附加内容：空心轴的内孔直径与花键、螺纹的注"""
    if result.get("part_type") != "joint_shaft":
        return {}
    from assist import joint_model

    _, info = joint_model.model_segments(result)
    return {"bore": info["bore_mm"], "notes": joint_model.notes(info)}


# ---------------------------------------------------------------- 页签（HTML）


def _num(v) -> str:
    return f"{v:g}" if isinstance(v, (int, float)) else str(v)


def _fillet(s: dict) -> str:
    return "" if s.get("r") is None else f"R{s['r']:g}"


def conditions_html(result: dict) -> str:
    rows = [f"<tr><td>{escape(T(q['what']))}</td><td>{escape(_num(q['value']))} {escape(q['unit'])}</td>"
            f"<td>“{escape(q.get('quote') or '')}”</td></tr>" for q in result.get("quotes") or []]
    html = [f"<p><b>{escape(T('设计条件（代码已核对：每个数都在原话里、单位换算到标准单位）'))}</b></p>",
            (f"<table border='1' cellspacing='0' cellpadding='3'><tr><th>{escape(T('条件'))}</th><th>{escape(T('值'))}</th>"
             f"<th>{escape(T('原话引用'))}</th></tr>{''.join(rows)}</table>")]
    for x in result.get("missing") or []:
        html.append(f"<p style='color:{COLORS['fail']}'>{escape(T('缺：'))}{escape(T(x))}</p>")
    for x in result.get("rejected") or []:
        html.append(f"<p style='color:{COLORS['fail']}'>{escape(T('退回：'))}{escape(T(x))}</p>")
    return "".join(html)


def rounds_html(result: dict) -> str:
    html = [f"<p><b>{escape(T('结论：'))}{escape(T(RESULT.get(result.get('status'), str(result.get('status')))))}</b></p>"]
    for k, rd in enumerate(result.get("rounds") or [], 1):
        st = rd.get("overall")
        tag = T("（采用）") if result.get("chosen_round") == k else ""
        mass = T(f"　质量 {rd['mass_kg']:.3f} kg") if isinstance(rd.get("mass_kg"), (int, float)) else ""
        html.append(f"<h3>{escape(T(f'第 {k} 轮') + T('：'))}<span style='color:{COLORS.get(st, '#000')}'>"
                    f"{escape(T(STATUS.get(st, str(st))))}</span>{escape(tag + mass)}</h3>")
        segs = rd.get("segments") or []
        p = rd.get("proposal") if isinstance(rd.get("proposal"), dict) else {}
        if "bore_mm" in p:                                 # 关节空心轴：AI 选的是轴承、内孔、法兰圆角
            dl = T(f"，末端偏移 {rd['delta_mm']:.3f} mm") if isinstance(rd.get("delta_mm"), (int, float)) else ""
            b, bore, r = p.get("bearing", ""), p["bore_mm"], p.get("fillet_mm", 0)
            html.append(f"<p>{escape(T(f'轴承 {b}，内孔 Ø{bore:g}，法兰圆角 R{r:g}') + dl)}</p>")
        if segs:
            cells = "".join(f"<tr><td>{i}</td><td>{escape(T(s.get('role') or s.get('name', '')))}</td><td>Ø{s['d']:g}</td><td>{s['L']:g}</td>"
                            f"<td>{_fillet(s)}</td><td>{escape(s.get('bearing', ''))}</td></tr>"
                            for i, s in enumerate(segs, 1))
            html.append(f"<table border='1' cellspacing='0' cellpadding='3'><tr><th>#</th><th>{escape(T('用途'))}</th>"
                        f"<th>{escape(T('直径'))}</th><th>{escape(T('长度'))}</th><th>{escape(T('圆角'))}</th>"
                        f"<th>{escape(T('轴承'))}</th></tr>{cells}</table>")
        if rd.get("geometry"):
            html.append({"bracket": _bracket_html, "housing": _housing_html, "gearbox": _gearbox_html}.get(result.get("part_type"), _geometry_html)(rd["geometry"]))
        reason = p.get("reason")
        if reason:
            html.append(f"<p><i>{escape(T('AI 的说明：'))}</i>{escape(reason)}</p>")
        for it in rd.get("items") or []:
            c = COLORS.get(it["status"], "#000")
            v = T("：") + _num(it["value"]) if "value" in it else ""
            lim = T(f"（要求 {_num(it['limit'])}）") if it.get("limit") is not None else ""
            note = T("；") + T(it["note"]) if it.get("note") else ""
            html.append(f"<div style='color:{c}'>[{escape(T(STATUS.get(it['status'], it['status'])))}] "
                        f"{escape(T(it['item']))}{escape(v)}{escape(lim)}{escape(note)}</div>")
    return "".join(html)


def _geometry_html(g: dict) -> str:
    """法兰盘的尺寸"""
    a, b = g["a"], g["b"]
    rows = [("外径", f"Ø{g['diameter_mm']:g}"), ("盘厚", f"{g['thickness_mm']:g}")]
    if g["boss_height_mm"]:
        rows.append(("A 面凸台", f"Ø{g['boss_diameter_mm']:g} × {g['boss_height_mm']:g}"))
    if g["bore_mm"]:
        rows.append(("中心孔", f"Ø{g['bore_mm']:g}"))
    rows += [("A 面孔", f"{a['count']} × {a['size']}, PCD {a['pcd_mm']:g}, Ø{a['hole_d_mm']:g}, ⌴Ø{a['cb_d_mm']:g} ↧{a['cb_depth_mm']:g}"),
             ("B 面孔", f"{b['count']} × {b['size']}, PCD {b['pcd_mm']:g}, {b['offset_deg']:g}°")]
    return ("<table border='1' cellspacing='0' cellpadding='3'>"
            + "".join(f"<tr><td>{escape(T(k))}</td><td>{escape(v)}</td></tr>" for k, v in rows) + "</table>")


def _bracket_html(g: dict) -> str:
    """电机安装支架的尺寸"""
    rows = [("底板长 × 支架宽", f"{g['length_mm']:g} × {g['width_mm']:g}"), ("底板厚", f"{g['base_thickness_mm']:g}"), ("立板厚", f"{g['plate_thickness_mm']:g}"),
            ("筋厚", f"{g['rib_thickness_mm']:g}" if g["rib_thickness_mm"] else "—"), ("总高", f"{g['height_mm']:g}"),
            ("底板孔", f"4 × {g['base']['size']}, x {g['hole_x1_mm']:g} / {g['hole_x2_mm']:g}, y ±{g['hole_pitch_y_mm'] / 2:g}"),
            ("电机安装孔", f"{g['motor']['count']} × {g['motor']['size']}, PCD {g['motor']['pcd_mm']:g}, Ø{g['pilot_mm']:g}")]
    return ("<table border='1' cellspacing='0' cellpadding='3'>"
            + "".join(f"<tr><td>{escape(T(k))}</td><td>{escape(v)}</td></tr>" for k, v in rows) + "</table>")


def _housing_html(g: dict) -> str:
    """轴承座的尺寸"""
    cv = g["cover"]
    rows = [("底脚宽 × 长度", f"{g['width_mm']:g} × {g['length_mm']:g}"), ("底脚厚", f"{g['base_thickness_mm']:g}"), ("孔筒外径", f"Ø{g['barrel_diameter_mm']:g}"),
            ("轴线高", f"{g['axis_height_mm']:g}"), ("轴承孔", f"Ø{g['bore_d_mm']:g} H7 ↧{g['bore_depth_mm']:g}, R{g['bore_fillet_mm']:g}"),
            ("挡肩孔", f"Ø{g['shoulder_d_mm']:g}"), ("筋厚", f"{g['rib_thickness_mm']:g}" if g["rib_thickness_mm"] else "—"),
            ("底脚孔", f"{2 * g['holes_per_side']} × {g['base']['size']}, x {' / '.join(f'{x:g}' for x in g['hole_x_mm'])}, y ±{g['hole_pitch_y_mm'] / 2:g}"),
            ("端盖螺孔", f"{cv['count']} × {cv['size']} ↧{cv['thread_depth_mm']:g}, PCD {cv['pcd_mm']:g}")]
    return ("<table border='1' cellspacing='0' cellpadding='3'>"
            + "".join(f"<tr><td>{escape(T(k))}</td><td>{escape(v)}</td></tr>" for k, v in rows) + "</table>")


def _gearbox_html(g: dict) -> str:
    """减速箱箱体的尺寸"""
    j, b, cv = g["joint"], g["base"], g["cover"]
    at = lambda ys: " / ".join(f"{y:g}" for y in ys)
    rows = [("箱壁厚", f"{g['wall_mm']:g}"), ("凸缘厚（上、下各一）", f"{g['flange_thickness_mm']:g}"), ("底脚板厚", f"{g['foot_thickness_mm']:g}"),
            ("轴承孔壁厚", f"{g['boss_wall_mm']:g}"), ("筋厚", f"{g['rib_thickness_mm']:g}"),
            ("伸出箱壁：轴承一侧 / 两端凸缘 / 两端底脚", f"{g['side_flange_mm']:g} / {g['end_flange_mm']:g} / {g['foot_end_mm']:g}"),
            ("内腔", f"{2 * g['inner_half_mm']:g} × {g['inner_y_mm'][1] - g['inner_y_mm'][0]:g}"), ("轴承孔", " / ".join(f"Ø{x['d']:g} H7" for x in g["bores"])),
            ("合箱螺钉", f"{2 * len(j['y_mm'])} × {j['size']}, x ±{j['x_mm']:g}, y {at(j['y_mm'])}"), ("地脚螺钉", f"4 × {b['size']}, x ±{b['x_mm']:g}, y {at(b['y_mm'])}"),
            ("端盖螺孔", f"4 × {cv['count']} × {cv['size']} ↧{cv['thread_depth_mm']:g}, PCD {at(cv['pcd_mm'])}")]
    return ("<table border='1' cellspacing='0' cellpadding='3'>"
            + "".join(f"<tr><td>{escape(T(k))}</td><td>{escape(v)}</td></tr>" for k, v in rows) + "</table>")


def questions_html(result: dict) -> str:
    html = [f"<p><b>{escape(T('AI 提的问题（交给工程师回答，不挡设计）'))}</b></p><ul>"]
    html += [f"<li>{escape(q)}</li>" for q in result.get("questions") or []] or [f"<li>{escape(T('没有'))}</li>"]
    html.append(f"</ul><p><b>{escape(T('本次设计的假设'))}</b></p><ul>")
    html += [f"<li>{escape(T(a))}</li>" for a in result.get("assumptions") or []]
    html.append("</ul>")
    return "".join(html)


def drawing_html(marks: list[str], todo: list[str]) -> str:
    """工程图：公差类标注的依据、没有依据没标要人补的（ADR-0318）"""
    html = []
    for title, rows in (("图上公差、粗糙度的依据", marks), ("没有依据、没标，出图前请人补", todo)):
        if rows:
            html.append(f"<p><b>{escape(T(title))}</b></p><ul>" + "".join(f"<li>{escape(T(x))}</li>" for x in rows) + "</ul>")
    return "".join(html)


def model_line(gen: dict | None) -> str:
    if gen is None:
        return T("设计没有通过，不生成模型")
    if gen.get("readback") != "pass":
        return T("模型回读与设计不一致，不交付：") + "；".join(gen.get("problems") or [])
    if gen.get("parts"):
        each = T("、").join(f"{T(p['name'])} {p['mass_kg']} kg" for p in gen["parts"])
        return T(f"模型回读：{gen.get('readback_rows')} 处尺寸和体积都与设计一致，质量 {gen.get('mass_kg')} kg") + T("（") + each + T("）")
    if gen.get("step") == "part.step":
        return T(f"模型回读：{gen.get('readback_rows')} 处尺寸和体积都与设计一致，质量 {gen.get('mass_kg')} kg")
    return T(f"模型回读：{gen.get('readback_rows')} 段逐段一致，质量 {gen.get('mass_kg')} kg")


# ---------------------------------------------------------------- 确认入企业库


def confirm(enterprise_lib, run_out: dict, *, drawing_no: str, name: str, enterprise: str, actor: str) -> dict:
    """人确认后入企业库：登记模型与设计记录两份资料，测量写成自制件组件。返回写入的组件"""
    from assist import measure, part_ports

    drawing_no, name, enterprise, actor = (x.strip() for x in (drawing_no, name, enterprise, actor))
    if not drawing_no or not actor or not enterprise:
        raise ConfirmError("图号、企业、确认人都要填")
    gen = run_out.get("model")
    if not gen or gen.get("readback") != "pass":
        raise ConfirmError("模型没有生成或回读不一致，不能入库")
    if run_out["result"].get("status") == "unconfirmed":
        raise ConfirmError("有限元没有得出结论，强度还没确认，不能入库")
    if run_out.get("replay"):
        raise ConfirmError("这是录制回放的示例，不入企业库")
    out = Path(run_out["out_dir"])
    material = run_out["result"]["conditions"].get("material")
    rec_doc = enterprise_lib.register_document(out / "design-record.json", f"{drawing_no} {name} 设计记录（条件、各轮方案与校核）", actor)
    kind = run_out.get("kind") or ("关节空心轴" if run_out["result"].get("part_type") == "joint_shaft" else "阶梯轴")
    pieces = [(f"{drawing_no}-{i}", f"{name} {p['name']}", p["step"]) for i, p in enumerate(gen.get("parts") or [], 1)] or [(drawing_no, name, gen["step"])]
    comps = []
    for no, title, step in pieces:
        step_doc = enterprise_lib.register_document(out / step, f"{no} {title} 三维模型（AI 设计）", actor)
        meas = measure.measure(out / step, material=material)
        comp = measure.to_component(meas, enterprise=enterprise, drawing_no=no, doc=step_doc["id"], part_kind=ENTERPRISE_KIND.get(kind, "shaft"),
                                    kind_doc_note=f"零件类型：AI 设计{kind}，{actor} 确认")
        comp["note"] += f"；名称：{title}；AI 设计、代码校核，设计记录见企业资料 {rec_doc['id']}"
        try:
            comp["ports"] = part_ports.ports_of(run_out["result"], meas, step_doc=step_doc["id"], record_doc=rec_doc["id"])     # ADR-0341
        except part_ports.PortError as exc:
            raise ConfirmError(str(exc)) from exc
        if enterprise_lib.get(comp["id"]) is not None:
            raise ConfirmError(f"企业库里已有 {comp['id']}，换一个图号")
        comps.append(comp)
    for comp in comps:                                       # 都查过了再存：两件的零件不会只入一件
        enterprise_lib.save_component(comp, actor, f"AI 设计零件，人确认入库（设计记录 {rec_doc['id']}）")
    return {**comps[0], "id": "、".join(c["id"] for c in comps)} if len(comps) > 1 else comps[0]


def signed_texts(texts: dict, *, drawing_no: str, by: str, enterprise: str, date: str, was: str, name: str) -> dict:
    """人确认入库后标题栏该改的格子：图号、批准人和日期、企业、名称。模板没有的格子不加（FreeCAD 自带模板与问渠图框的格子名不同）"""
    want = {"drawing_number": drawing_no, "identification_number": drawing_no, "approver": by, "approval_person": by, "approver_date": date, "company": enterprise}
    out = {k: want.get(k, v) for k, v in texts.items()}
    if was and "title" in out:
        out["title"] = out["title"].replace(was, name)
    return out


def _chosen(result: dict) -> dict:
    from assist.design import chosen

    return chosen(result)

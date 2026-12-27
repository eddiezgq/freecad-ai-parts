"""问渠CAM：工艺卡与程序单（ADR-0104 第 1 节卖点 4、第 2 节“报告”；C1）。

Word（.docx）一份，中英两种：
1. 表头：零件、材料（Kienzle 行与 ISO 材料组）、机床、数控系统与后处理（是否经实机验证）、整机仿真指纹与结论、编号 / 版本 / 日期；
2. 工序表：每道工序的刀号、刀具、vc、f 或 fz、ap、主轴转速、每个数的出处、核对结论；AI 写的理由与说明单列“AI 写的，未核对”（底色区分、限长，ADR-0163 第 4 节），学习型推荐的认证单列；
3. 刀具清单：刀号、刀具库 id、名称、种类、直径或刀片、刀长、数据出处；
4. 程序单：每个程序的号、装夹、行数、时间（切削、快移、换刀、合计）、检查结论（错误、提示、未知各几条）；
5. 检查清单与起草说明（notes）；表头“起草”写真实起草者，“确认”写确认人与时间；
6. 首件须空运行、单段试切确认；后处理未经实机验证时写明；编制 / 审核 / 批准。
每个印出来的数都记进出处账（`*.ledger.json`）：来自哪个文件（工艺草稿 draft、计算结果 result、刀具库 library）的哪一处。
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path

from analysis.cam import progsheet as PS
from analysis.cam import tools as TL
from assist.fea_report import Ledger, fingerprint

LANGS = ("zh", "en")
TXT = {
    "title": ("数控加工工艺卡与程序单", "CNC Process Card and Program Sheet"),
    "draft": ("草稿：工艺由程序起草（AI 只在候选里挑刀、在刀具样本范围里定参数），须工艺员审核；首件须空运行、单段试切确认。",
              ("DRAFT: drafted by software (AI only picks among candidate tools within the tool catalogue ranges); "
               "must be reviewed by a process engineer. First part: dry run and single block.")),
    "head": ("基本信息", "General"), "ops": ("工序", "Operations"), "tools": ("刀具清单", "Tool list"),
    "progs": ("程序单", "Programs"), "checks": ("检查清单", "Checks"), "notes": ("起草说明", "Drafting notes"),
    "sign": ("审核", "Approval"),
    "part": ("零件", "Part"), "material": ("材料", "Material"), "machine": ("机床", "Machine"),
    "post": ("数控系统 / 后处理", "Control / post"), "sim": ("整机仿真", "Machine simulation"),
    "number": ("编号", "No."), "rev": ("版本", "Revision"), "date": ("日期", "Date"), "by": ("起草", "Drafted by"),
    "confirmed": ("确认", "Confirmed by"), "not_confirmed": ("未确认", "not confirmed"),
    "log_missing": ("（AI 记录缺失）", " (AI record missing)"),
    "op_cols": (["序", "工序", "刀号", "刀具", "vc m/min", "f mm/r · fz mm", "ap mm", "S r/min（参考）", "数的出处", "理由（程序或人写的）", "核对"],
                ["#", "Operation", "T", "Tool", "vc m/min", "f mm/r · fz mm", "ap mm", "S rpm (ref.)", "Source of values",
                 "Reason (software or person)", "Check"]),
    "ai_text": ("AI 写的，未核对", "Written by AI — not checked"),
    "ai_note": ("下面的文字是 AI 写的理由和说明，程序没有核对，只供参考；它们不进程序。",
                "The text below is the AI's reasoning, not checked by the software and for reference only; it never goes into a program."),
    "ai_cols": (["工序", "AI 写的理由"], ["Operation", "AI's reason"]), "ai_all": ("总说明", "Overall"),
    "cert": ("认证（学习型推荐）", "Certificates (learned recommender)"),
    "cert_note": ("认证是统计意义上的界，不免逐项核对：样本范围、功率照查。", "A certificate is a statistical bound; it does not replace the item-by-item checks."),
    "cert_cols": (["工序", "界", "α", "方法", "标定样本数", "标定指纹", "本作业适用"],
                  ["Operation", "Bound", "α", "Method", "Calibration n", "Calibration fingerprint", "Applies here"]),
    "src_legend": ("数的出处：规则 = 刀具样本；示意 = 教学示意值，待确认；AI = 大模型给的；学习 = 学习型推荐给的；人改 = 人在界面改过。",
                   ("Source of values: rule = tool catalogue; teaching = teaching value, to confirm; AI = language model; "
                    "learned = learned recommender; edited = changed by a person.")),
    "tool_cols": (["刀号", "刀具库 id", "名称", "种类", "直径 / 刀片", "刀长 mm", "出处", "H", "D"],
                  ["T", "Library id", "Name", "Kind", "Dia. / insert", "Length mm", "Source", "H", "D"]),
    "hd_note": ("H、D 是程序里用到的长度、半径补偿号（从程序正文读出，不由人填）；“—”= 程序里没有。",
                "H and D are the length and radius offset numbers used in the program (read from the program text, not typed in); \"—\" = not in the program."),
    "hd_lathe": ("车床 T 指令四位 Tttoo 的后两位是刀补号（长度与刀尖半径共用），列在 D。",
                 "Lathe: the last two digits of Tttoo are the offset number (lengths and nose radius together), listed under D."),
    "stock": ("毛坯", "Stock"), "stock_unknown": ("未知（读不出毛坯尺寸）", "unknown (stock size not readable)"),
    "zero": ("工件零点", "Work zero"),
    "zero_cols": (["程序", "坐标系", "零点在毛坯上的位置", "work_offset_mm（工件零点在机床上）"],
                  ["Program", "Work coordinate system", "Zero on the stock", "work_offset_mm (work zero on the machine)"]),
    "no_wcs": ("程序里没有 G54–G59（用机床当前坐标系）", "no G54–G59 in the program (machine's current system)"),
    "insp": ("检验计划", "Inspection plan"),
    "insp_none": ("未知：没有检验计划", "Unknown: no inspection plan"),
    "insp_note": ("特性与公差由起草列出；量具、频次由人填，空着的是还没填。", "Characteristics and tolerances are drafted; gauges and frequency are filled in by a person — blank means not filled yet."),
    "insp_cols": (["序", "特性", "公差", "量具", "频次"], ["#", "Characteristic", "Tolerance", "Gauge", "Frequency"]),
    "prog_cols": (["程序", "装夹", "行数", "切削 s", "快移 s", "换刀 s", "合计 s", "错误", "提示", "未知"],
                  ["Program", "Setup", "Lines", "Cut s", "Rapid s", "Tool s", "Total s", "Errors", "Warnings", "Unknown"]),
    "sign_cols": (["编制", "审核", "批准"], ["Prepared", "Reviewed", "Approved"]),
    "cam_ver": ("问渠CAM 版本", "WenQuest CAM version"), "drawing_rev": ("零件图版本", "Drawing revision"),
    "not_given": ("未填", "not given"),
    "ident": ("程序身份", "Program identity"),
    "ident_note": ("程序的身份是文件规范文本的 SHA-256（换行统一、去行尾空白）：手改一个字也会变；仿真指纹只说明仿真查过什么。",
                   ("A program's identity is the SHA-256 of its canonical text (line endings unified, trailing blanks removed): any edit changes it; "
                    "the simulation fingerprint only says what the simulation checked.")),
    "ident_cols": (["程序号", "文件名", "SHA-256（前 16 位）", "整机仿真指纹"], ["Program", "File name", "SHA-256 (first 16)", "Simulation fingerprint"]),
    "hash_full": ("附：程序 SHA-256 全长", "Appendix: full program SHA-256"),
    "time_lb": ("时间只是下限（≥）：机床文件没有加速度，没算加减速、拐角降速；真实时间只会更长。",
                "Times are lower bounds (≥): the machine file has no acceleration, so acceleration and corner slow-down are not included; real times are longer."),
    "pass": ("在样本范围内", "within catalogue"), "unknown": ("待确认（样本没有该材料组）", "to confirm (no catalogue data)"),
    "verified": ("已经实机验证", "verified on a machine"), "not_verified": ("未经实机验证", "NOT verified on a machine"),
    "no_release": ("没有出正式程序", "no released program"), "first": ("首件须空运行、单段试切确认", "First part: dry run and single block"),
    "sim_pass": ("通过", "pass"), "sim_unknown": ("通过，有未知项", "pass with unknown items"), "sim_error": ("不通过", "FAIL"),
    "none": ("无", "none"),
    "figs": ("图", "Drawings"), "fig_part": ("零件图", "Part drawing"), "fig_setup": ("装夹图", "Setup drawing"),
    "fig_tools": ("刀具图", "Tool drawings"),
    "no_model": ("没有零件模型，零件图没出。", "No part model; no part drawing."),
    "part_note": ("第一角画法：A 主视、B 左视、C 俯视；尺寸 mm，零件坐标与程序坐标相同。",
                  "First-angle projection: A front, B left side, C top; dimensions in mm, part coordinates = program coordinates."),
    "turn_note": ("零件外形（Z0 在右端面）；尺寸 mm；螺纹的小径线为示意。",
                  "Part outline (Z0 at the right face); dimensions in mm; thread minor diameter lines are schematic."),
    "setup_note": ("灰：毛坯；蓝：卡爪 / 夹具；红：零件（本次装夹车成的外形）；绿：工件零点。",
                   "Grey: stock; blue: jaws / fixtures; red: part (outline after this setup); green: work zero."),
    "tools_note": ("刀具外形按刀具库的尺寸画，L 是机床设置里的刀长；缺的尺寸不画不标。",
                   "Tools drawn from the tool library; L is the tool length in the machine setup; missing dimensions are not drawn."),
}
KIND = {"flat_endmill": ("平底立铣刀", "flat end mill"), "ball_endmill": ("球头立铣刀", "ball end mill"),
        "bull_endmill": ("圆鼻立铣刀", "bull nose end mill"), "drill": ("钻头", "drill"), "turn": ("外圆车刀", "turning tool"),
        "groove": ("切槽刀", "grooving tool"), "thread_turn": ("螺纹车刀", "threading tool"), "bore": ("镗刀", "boring bar"),
        "center_drill": ("中心钻", "center drill"), "chamfer_mill": ("倒角刀", "chamfer mill"), "face_mill": ("面铣刀", "face mill"),
        "tap": ("丝锥", "tap"), "reamer": ("铰刀", "reamer")}
LEVEL = {"error": 0, "warn": 1, "unknown": 2}
SRC = {"rule": ("规则", "rule"), "teach": ("示意", "teaching"), "ai": ("AI", "AI"), "learned": ("学习", "learned"), "human": ("人改", "edited")}
AI_FILL = "FFF2CC"                                  # “AI 写的，未核对”一栏的底色
# 车削工序 → 刀号（analysis.cam._turn 的约定）
TURN_T = {"rough": 1, "finish": 2, "groove": 3, "thread": 4, "drill": 5, "bore": 6, "part": 8, "face_groove": 9}   # 与 cam_objects.TURN_TOOL_N 一致（测试比对）


def _x(key, lang):
    v = TXT[key]
    return v[LANGS.index(lang)]


OP_EN = [(r"^粗车外圆$", "Rough turning"), (r"^精车外圆$", "Finish turning"), (r"^切槽 宽 (.+)$", r"Grooving, width \1"),
         (r"^车螺纹 M(.+)×(.+)$", r"Threading M\1x\2"), (r"^钻孔$", "Drilling"), (r"^钻孔 Ø(.+)$", r"Drilling Ø\1"),
         (r"^镗孔$", "Boring"), (r"^铣型腔$", "Pocket milling"), (r"^铣外轮廓$", "Contour milling"),
         (r"^铣槽 宽 (.+)$", r"Slot milling, width \1"), (r"^右端（第一次装夹）$", "Right end (1st setup)"),
         (r"^左端（调头装夹）$", "Left end (2nd setup, part flipped)"), (r"^铣削$", "Milling"),
         (r"^规则（没有用 AI）$", "Rules (no AI)"), (r"^草稿$", "Draft"),
         (r"^AI（(.*)，提示词 (.+)，响应 (.*)）$", r"AI (\1, prompt \2, response \3)"),
         (r"^学习型推荐（(.+)，模型 (\w+)）$", r"Learned recommender (\1, model \2)"),
         (r"^学习型推荐（(.+)，没报模型哈希）$", r"Learned recommender (\1, no model hash)"),
         (r"^规则（起草客户端）$", "Rules (drafting client)"), (r"^人工起草（(.+)）$", r"Drafted by hand (\1)"),
         (r"^起草者没记录（旧文档）$", "Drafter not recorded (older document)"),
         (r"^未定（未放行）$", "Not set (not released)")]


def _tr(text, lang):
    """程序生成的文字：英文时先查本模块的对照，再交给 assist.i18n（查不到的原样保留）"""
    from assist import i18n

    text = str(text)
    if lang != "en":
        return text
    for pat, rep in OP_EN:
        if re.match(pat, text):
            return re.sub(pat, rep, text)
    return i18n.t(text, lang)


def job_key(result) -> list:
    """这张工艺卡是哪个作业的：[零件号, 程序号…]"""
    return [str((result.get("setup") or {}).get("item") or ""),
            *[int((p.get("release") or {}).get("number", p.get("number", 0)) or 0) for p in result["data"]["programs"]]]


def file_for(folder, name: str, result):
    """工艺卡存到哪个文件：同名文件是另一个作业的（同一零件的车、铣两份存在一起），文件名加零件号和程序号，不盖掉它
    （不同零件常常都用占位号 O6001，只加程序号还会撞）"""
    out = folder / name
    try:
        other = json.loads(out.with_suffix(".ledger.json").read_text(encoding="utf-8")).get("job")
    except (OSError, ValueError):
        return out
    key = job_key(result)
    if not other or other == key:
        return out
    part = re.sub(r"[\\/:*?\"<>|\s]+", "_", key[0].strip()).strip("_") or "part"          # 同 analysis.cam.program_filename
    return out.with_name(f"{out.stem}_{part}_{'_'.join(f'O{n:04d}' for n in key[1:])}{out.suffix}")


def _tno(draft, row):
    if draft["setup"]["mode"] == "turn":
        k = row["id"].rstrip("0123456789")
        return TURN_T[k]
    return int(row["id"][1:])


def _rpm(vc, d, cap):
    return min(1000.0 * vc / (math.pi * d), cap) if d else None


def build_docx(draft: dict, result: dict, out, *, lang: str = "zh", number: str | None = None, revision: str = "未定（未放行）",
               today=None, company: str | None = None) -> dict:
    """draft：assist.cam_process.draft 的结果；result：analysis.cam.run(draft["setup"] + post) 的结果。
    写 out（.docx）与旁边的 *.ledger.json。"""
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    if lang not in LANGS:
        raise ValueError(f"语言只能是 {LANGS}")
    if result.get("status") != "ok":
        raise ValueError("计算没有成功，不出工艺卡")
    data = result["data"]
    lib_path = (draft["setup"].get("machine_sim") or {}).get("tool_library")
    lib = TL.load(lib_path) if lib_path else TL.load()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    today = today or datetime.now(UTC).date()
    L = Ledger({"draft": draft, "result": data, "library": lib}, lang)

    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = sec.page_height, sec.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(1.5))
    st = doc.styles["Normal"]
    st.font.name = "Noto Sans CJK SC"
    st.font.size = Pt(9)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")

    def table(cols, rows):
        t = doc.add_table(rows=1, cols=len(cols))
        t.style = "Table Grid"
        for i, c in enumerate(cols):
            t.rows[0].cells[i].text = c
        for r in rows:
            cells = t.add_row().cells
            for i, v in enumerate(r):
                cells[i].text = "" if v is None else str(v)
        return t

    doc.add_heading(_x("title", lang), level=0)
    doc.add_paragraph(_x("draft", lang))
    # 1. 基本信息
    setup = draft["setup"]
    progs = data["programs"]
    rel = next((p.get("release") for p in progs if p.get("release")), None)
    ms = next((p.get("machine_sim") for p in progs if p.get("machine_sim")), None)
    m = data["machine"]
    post = (f"{rel['post']} {rel['version']} — " + _x("verified" if rel["verified"] else "not_verified", lang)) if rel \
        else _x("no_release", lang)
    simtxt = (_x("sim_" + ms["status"], lang) + f" · {ms['fingerprint']}") if ms else _x("none", lang)
    head = [(_x("part", lang), setup.get("item") or "—"),
            (_x("material", lang), f"{setup.get('kienzle') or '—'} · ISO {draft['iso_group']}"),
            (_x("machine", lang), f"{m['id']} {m['name']}"),
            (_x("stock", lang), _stock(progs, L, lang)),
            (_x("post", lang), post), (_x("sim", lang), simtxt),
            (_x("number", lang), number or ("未编号" if lang == "zh" else "unnumbered")),
            (_x("rev", lang), _tr(revision, lang)), (_x("date", lang), today.isoformat()),
            (_x("by", lang), _drafter(draft, lang)), (_x("confirmed", lang), draft.get("confirmed") or _x("not_confirmed", lang))]
    cver = (rel or {}).get("cam_version") or _cam_version()            # ADR-0163 第 5 节：问渠CAM 版本、零件图版本
    head += [(_x("cam_ver", lang), cver), (_x("drawing_rev", lang), setup.get("drawing_rev") or _x("not_given", lang))]
    for v in (simtxt, today.isoformat(), post, cver, str(setup.get("drawing_rev") or "")):
        L.labels.append(v)
    doc.add_heading(_x("head", lang), level=1)
    table(["", ""], head)
    # 1b. 图（ADR-0106 Q6a）
    _figures(doc, draft, data, lib, L, lang, out)
    # 2. 工序
    doc.add_heading(_x("ops", lang), level=1)
    from analysis.cam import machines as Mc

    max_rpm = float(Mc.get(m["id"])["max_rpm"])
    rows = []
    for i, row in enumerate(draft["card"]):
        p = row["params"]
        base = f"/card/{i}/params"
        tool = TL.get(lib, row["tool"])
        feed = (L.num("draft", base + "/f") if "f" in p else L.num("draft", base + "/fz") if "fz" in p else "—")
        d = tool.get("diameter_mm")
        if d is None and setup["mode"] == "turn":
            d = _op_diameter(setup, row["id"])
        s = _rpm(p["vc"], d, max_rpm) if d else None
        if s is not None:
            L.entries.append({"text": str(round(s)), "source": "derived", "pointer": f"/card/{i}",
                              "kind": "formula", "formula": "S = 1000·vc/(π·d)，不超过机床最高转速"})
        rows.append([i + 1, _tr(row["title"], lang), f"T{_tno(draft, row):02d}", f"{row['tool']} {_tr(row['tool_name'], lang)}".strip(),
                     L.num("draft", base + "/vc"), feed, L.num("draft", base + "/ap") if "ap" in p else "—",
                     str(round(s)) if s is not None else "—", _src_cell(row, lang),
                     "" if row.get("reason_by") == "ai" else _tr(row.get("reason") or "", lang),
                     _x("pass" if row["status"] == "pass" else "unknown", lang)])
    table(TXT["op_cols"][LANGS.index(lang)], rows)
    doc.add_paragraph(_x("src_legend", lang))
    _ai_section(doc, draft, lang, table)
    _cert_section(doc, draft, L, lang, table)
    # 3. 刀具清单
    doc.add_heading(_x("tools", lang), level=1)
    mtools = (setup.get("machine_sim") or {}).get("tools") or {}
    lathe = data.get("mode") != "mill"
    hd: dict = {}                                       # ADR-0163 第 5 节：H、D 从程序正文里抽
    for p in progs:
        for tn, v in PS.offsets((p.get("release") or {}).get("text") or p.get("gcode") or "", lathe=lathe).items():
            e = hd.setdefault(tn, {"H": [], "D": []})
            for k in ("H", "D"):
                e[k] += [n for n in v[k] if n not in e[k]]

    def hdcell(tn, k):
        ns = (hd.get(int(tn)) or {}).get(k) or []
        v = " / ".join(f"{n:02d}" for n in ns) or "—"
        L.labels.append(v)
        return v

    trows = []
    for tno in sorted(mtools, key=int):
        e = mtools[tno]
        t = TL.get(lib, e["tool"])
        ti = lib["tools"].index(t)
        if "diameter_mm" in t:
            dia = "Ø" + L.num("library", f"/tools/{ti}/diameter_mm")
        else:
            ins = t.get("insert") or {}
            dia = ins.get("iso") or (("r" + L.num("library", f"/tools/{ti}/insert/nose_radius_mm")) if "nose_radius_mm" in ins else "—")
            if ins.get("iso"):
                L.labels.append(ins["iso"])
        length = L.num("draft", f"/setup/machine_sim/tools/{tno}/length_mm") if "length_mm" in e else "—"
        src = t["source"]
        trows.append([f"T{int(tno):02d}", t["id"], _tr(t.get("name", ""), lang), KIND[t["kind"]][LANGS.index(lang)], dia, length,
                      _tr(f"{src['kind']} · {src['ref']}", lang), hdcell(tno, "H"), hdcell(tno, "D")])
        L.labels += [t["id"], f"T{int(tno):02d}"]
    table(TXT["tool_cols"][LANGS.index(lang)], trows)
    doc.add_paragraph(_x("hd_note", lang) + ((" " if lang == "en" else "") + _x("hd_lathe", lang) if lathe and
                                            any(v["D"] for v in hd.values()) else ""))
    # 4. 程序单
    doc.add_heading(_x("progs", lang), level=1)
    prow = []
    lower_bound = False
    for pi, p in enumerate(progs):
        cnt = {k: sum(1 for c in p["checks"] if c["level"] == k) for k in LEVEL}
        text = (p.get("release") or {}).get("text") or ""
        lines = len(text.splitlines()) if text else 0
        tb = f"/programs/{pi}/time"
        lb = (p.get("time") or {}).get("time_model", "lower_bound") == "lower_bound"   # 没有加速度：只是下限，写“≥”（ADR-0161）
        ge = "≥ " if lb else ""
        prow.append([f"O{p.get('number', pi + 1)}", _tr(p.get("title", ""), lang), lines or "—",
                     ge + L.num("result", tb + "/cut_s"), ge + L.num("result", tb + "/rapid_s"), L.num("result", tb + "/tool_s"),
                     ge + L.num("result", tb + "/total_s"), cnt["error"], cnt["warn"], cnt["unknown"]])
        lower_bound = lower_bound or lb
        L.labels.append(f"O{p.get('number', pi + 1)}")
    table(TXT["prog_cols"][LANGS.index(lang)], prow)
    _identity(doc, progs, setup, L, lang, table)
    _zero_section(doc, progs, L, lang, table)
    if lower_bound:
        doc.add_paragraph(_x("time_lb", lang))
    sep = "；" if lang == "zh" else "; "
    doc.add_paragraph(_x("first", lang) + ("" if rel and rel["verified"] else sep + _x("not_verified", lang)))
    # 5. 检查与说明
    doc.add_heading(_x("checks", lang), level=1)
    seen = set()
    for p in progs:
        for c in sorted(p["checks"], key=lambda c: LEVEL.get(c["level"], 3)):
            if c["level"] not in LEVEL or c["text"] in seen:
                continue
            seen.add(c["text"])
            doc.add_paragraph(f"[{c['level']}] " + _tr(c["text"], lang), style="List Bullet")
            L.labels.append(c["text"])
    if not seen:
        doc.add_paragraph(_x("none", lang))
    doc.add_heading(_x("notes", lang), level=1)
    for n in draft["notes"] or [_x("none", lang)]:
        doc.add_paragraph(_tr(n, lang), style="List Bullet")
        L.labels.append(n)
    _inspection(doc, setup, L, lang, table)
    doc.add_heading(_x("sign", lang), level=1)
    table(TXT["sign_cols"][LANGS.index(lang)], [["", "", ""]])
    full = [(f"O{p['release'].get('number', p.get('number'))}", p["release"]["sha256"]) for p in progs
            if p.get("release") and p["release"].get("sha256")]
    if full:
        doc.add_heading(_x("hash_full", lang), level=2)
        for n, h in full:
            doc.add_paragraph(f"{n}  {h}")
            L.labels.append(h)
    doc.save(out)
    ledger = {"generated": datetime.now(UTC).isoformat(timespec="seconds"), "lang": lang, "job": job_key(result),
              "draft_fingerprint": fingerprint(draft), "numbers": L.entries, "labels": L.labels}
    lp = out.with_suffix(".ledger.json")
    lp.write_text(json.dumps(ledger, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return {"docx": out, "ledger": lp, "ops": len(rows), "programs": len(prow)}


def _drafter(draft, lang) -> str:
    """“起草”栏：真实起草者；用了 AI 而响应号在 AI 记录里找不到时注明“AI 记录缺失”（ADR-0163 第 3 节）"""
    from assist import cam_process as CP

    by = _tr(draft.get("by") or "起草者没记录（旧文档）", lang)
    ai = draft.get("ai")
    if ai is not None and not (ai.get("log") and CP.ai_log_has(ai["log"], ai.get("response_id", ""))):
        by += _x("log_missing", lang)
    return by


def _src_cell(row, lang) -> str:
    src = row.get("src") or {}
    return " · ".join(f"{k} {SRC[src[k]][LANGS.index(lang)]}" for k in ("vc", "f", "fz", "ap", "stepover")
                      if k in row["params"] and src.get(k) in SRC)


def _shade(cell, fill=AI_FILL):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _ai_section(doc, draft, lang, table):
    """AI 写的理由与说明单列一栏、底色区分、限长（ADR-0163 第 4 节）；出卡时按同一套规矩再过一遍（人可能改过理由）"""
    from assist import cam_process as CP

    lim = CP.TEXT_RULES
    rows = []
    for row in draft["card"]:
        if row.get("reason_by") != "ai":
            continue
        t, _ = CP.ai_text(row.get("reason"), lim["max_reason_chars"], row["title"])
        if t:
            rows.append([_tr(row["title"], lang), t])
    ex, _ = CP.ai_text(draft.get("explanation"), lim["max_explanation_chars"], "总说明")
    if ex and draft.get("ai") is not None:
        rows.append([_x("ai_all", lang), ex])
    if not rows:
        return
    doc.add_heading(_x("ai_text", lang), level=1)
    doc.add_paragraph(_x("ai_note", lang))
    t = table(TXT["ai_cols"][LANGS.index(lang)], rows)
    for r in t.rows:
        for c in r.cells:
            _shade(c)


def _cert_section(doc, draft, L, lang, table):
    rows = []
    for i, row in enumerate(draft["card"]):
        c = row.get("cert")
        if not c:
            continue
        b = c["cert"]["bound"]
        base = f"/card/{i}/cert/cert"
        side = ("≤ " if b["side"] == "upper" else "≥ ")
        fp = c["cert"]["fingerprint"]["calib_sha256"][:12]
        L.labels.append(fp)
        ok = _x("pass", lang) if c["status"] == "pass" else (("未知：" if lang == "zh" else "unknown: ") + "；".join(_tr(w, lang) for w in c["why"]))
        rows.append([_tr(row["title"], lang), f"{b['outcome']} {side}{L.num('draft', base + '/bound/value')} {b['unit']}",
                     L.num("draft", base + "/alpha"), c["cert"]["method"], L.num("draft", base + "/fingerprint/n"), fp, ok])
    if not rows:
        return
    doc.add_heading(_x("cert", lang), level=1)
    doc.add_paragraph(_x("cert_note", lang))
    table(TXT["cert_cols"][LANGS.index(lang)], rows)


def _stock(progs, L, lang) -> str:
    """毛坯尺寸（ADR-0163 第 5 节）：各次装夹的毛坯一样就印一个，不一样逐个印；读不出写“未知”"""
    seen = []
    for p in progs:
        ri = p.get("replay_in") or {}
        t = PS.stock_text(ri.get("stock"), ri.get("kind"))
        if t and t not in seen:
            seen.append(t)
            L.labels.append(t)
    return ("；" if lang == "zh" else "; ").join(_tr(t, lang) for t in seen) if seen else _x("stock_unknown", lang)


def _zero_section(doc, progs, L, lang, table):
    """工件零点（ADR-0163 第 5 节）：每个程序一行——坐标系号（从程序读）、零点在毛坯上的位置、work_offset_mm（整机仿真用的）"""
    rows = []
    for pi, p in enumerate(progs):
        ri = p.get("replay_in") or {}
        text = (p.get("release") or {}).get("text") or p.get("gcode") or ""
        wcs = PS.work_coords(text)
        pos = PS.zero_text(ri.get("stock"), ri.get("kind"))
        off = (((ri.get("machine") or {}).get("cfg")) or {}).get("work_offset_mm")
        offt = ("[" + ", ".join(f"{float(v):g}" for v in off) + "]") if off else _x("not_given", lang)
        rows.append([f"O{p.get('number', pi + 1)}", " ".join(wcs) or _x("no_wcs", lang), _tr(pos, lang) if pos else _x("not_given", lang), offt])
        L.labels += [*wcs, offt] + ([pos] if pos else [])
    doc.add_heading(_x("zero", lang), level=2)
    table(TXT["zero_cols"][LANGS.index(lang)], rows)


def _inspection(doc, setup, L, lang, table):
    """检验计划（ADR-0163 第 5 节）：setup["inspection"] = [{feature, tolerance, gauge?, frequency?}]；
    特性、公差由起草列出，量具、频次人填（空着就空着，不代填）；没有 → “未知：没有检验计划”"""
    doc.add_heading(_x("insp", lang), level=1)
    rows = []
    for i, c in enumerate(setup.get("inspection") or []):
        if not isinstance(c, dict) or not c.get("feature"):
            continue
        rows.append([i + 1, _tr(c["feature"], lang), str(c.get("tolerance") or "—"), _tr(c.get("gauge") or "", lang),
                     _tr(c.get("frequency") or "", lang)])
        L.labels += [str(v) for v in (c["feature"], c.get("tolerance"), c.get("gauge"), c.get("frequency")) if v]
    if not rows:
        doc.add_paragraph(_x("insp_none", lang))
        return
    doc.add_paragraph(_x("insp_note", lang))
    table(TXT["insp_cols"][LANGS.index(lang)], rows)


def _cam_version() -> str:
    from analysis.cam import postproc

    return postproc.cam_version()


def _identity(doc, progs, setup, L, lang, table):
    """程序单：每个程序一行——程序号、文件名、SHA-256 前 16 位、仿真指纹（ADR-0163 第 5 节）"""
    from analysis import cam

    rows = []
    for p in progs:
        rel = p.get("release")
        if not rel or not rel.get("sha256"):
            continue
        fn = cam.program_filename(setup.get("item"), p)
        n = f"O{rel.get('number', p.get('number'))}"
        rows.append([n, fn, rel["sha256"][:16], rel.get("fingerprint") or "—"])
        L.labels += [n, fn, rel["sha256"][:16], str(rel.get("fingerprint") or "")]
    if not rows:
        return
    doc.add_heading(_x("ident", lang), level=2)
    doc.add_paragraph(_x("ident_note", lang))
    table(TXT["ident_cols"][LANGS.index(lang)], rows)


def _figures(doc, draft, data, lib, L, lang, out):
    """零件图、装夹图、刀具图插进工艺卡；图上的数记进出处账"""
    import tempfile

    from docx.shared import Cm

    from assist import cam_figures as CF
    from assist.fea_report import fmt

    def num(sp):                               # 图上的数：照样记账，标明印在图里（in: figure）
        s = L.num(*sp)
        L.entries[-1]["in"] = "figure"
        return s

    def derived(v, formula):
        s = fmt(v)
        L.entries.append({"text": s, "source": "derived", "pointer": "/figures", "kind": "formula", "formula": formula, "in": "figure"})
        return s

    setup = draft["setup"]
    views = (draft.get("figures") or {}).get("part_views")
    progs = data["programs"]
    doc.add_heading(_x("figs", lang), level=1)
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        doc.add_heading(_x("fig_part", lang), level=2)
        if setup["mode"] == "turn" and data.get("profile"):
            doc.add_picture(str(CF.turn_part_png(data["profile"], setup.get("grooves"), setup.get("threads"), td / "part.png", num)),
                            width=Cm(17))
            doc.add_paragraph(_x("turn_note", lang))
        elif views:
            doc.add_picture(str(CF.part_views_png(views, td / "part.png", derived)), width=Cm(15))
            doc.add_paragraph(_x("part_note", lang))
        else:
            doc.add_paragraph(_x("no_model", lang))
        doc.add_heading(_x("fig_setup", lang), level=2)
        fixtures = (setup.get("machine_sim") or {}).get("fixtures") or []
        for pi, p in enumerate(progs):
            ri = p.get("replay_in") or {}
            st = ri.get("stock")
            if not st:
                continue
            f = td / f"setup{pi}.png"
            if ri.get("kind") == "turn":
                CF.turn_setup_png(st, p.get("target") or [], p.get("clamp"), f, num, derived, f"/programs/{pi}")
            else:
                CF.mill_setup_png(st, fixtures, views, f, num, derived, f"/programs/{pi}/replay_in/stock")
            doc.add_paragraph(f"O{p.get('number', pi + 1)} {_tr(p.get('title', ''), lang)}")
            L.labels.append(f"O{p.get('number', pi + 1)}")
            doc.add_picture(str(f), width=Cm(15 if ri.get("kind") == "turn" else 12))
        doc.add_paragraph(_x("setup_note", lang))
        doc.add_heading(_x("fig_tools", lang), level=2)
        mtools = (setup.get("machine_sim") or {}).get("tools") or {}
        items = []
        for tno in sorted(mtools, key=int):
            e = mtools[tno]
            t = TL.get(lib, e["tool"])
            items.append({"tno": int(tno), "tool": t, "ti": lib["tools"].index(t), "length": e.get("length_mm"),
                          "lptr": f"/setup/machine_sim/tools/{tno}/length_mm"})
            L.labels.append(f"T{int(tno):02d} {t['id']}")
        if items:
            def miss(tno, what):
                return f"T{tno:02d}：没写{what}" if lang == "zh" else f"T{tno:02d}: no {MISS_EN.get(what, what)} given"
            png, notes = CF.tools_png(items, td / "tools.png", num, missing_text=miss)
            doc.add_picture(str(png), width=Cm(min(17, 4.3 * min(4, len(items)))))
            doc.add_paragraph(_x("tools_note", lang))
            for n in notes:
                doc.add_paragraph(n, style="List Bullet")
                L.labels.append(n)
        else:
            doc.add_paragraph(_x("none", lang))


MISS_EN = {"刃长": "flute length", "伸出长": "stick-out", "刃宽": "insert width", "刀尖圆弧": "nose radius"}


def _op_diameter(setup, op_id):
    """车削工序的转速按哪个直径算：粗、精车按最大直径，槽按槽底，螺纹按大径，镗孔按内孔最大直径"""
    k = op_id.rstrip("0123456789")
    n = int(op_id[len(k):] or 1)
    if k in ("rough", "finish"):
        return max(float(d) for d, _ in setup["segments"])
    if k == "groove":
        return float(setup["grooves"][n - 1]["d"])
    if k == "thread":
        return float(setup["threads"][n - 1]["d"])
    if k == "bore":
        return max(float(d) for d, _ in setup["bore"]["segments"])
    if k == "drill":
        return float(setup["bore"].get("drill_d") or 0) or None
    return None

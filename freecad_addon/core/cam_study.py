"""问渠CAM 窗口背后的逻辑（ADR-0104 产品化第 2 步）：不需要界面，可测。

- 车削件：输入文字（“直径×长度”各段、槽、螺纹、内孔）→ analysis.cam.run 的 turn 设置；
- 夹具模板：车床卡爪、铣床平口钳 → 整机仿真的 fixtures（工件坐标）；
- 起草（规则 / AI）、计算（先过免费 / 专业两档的门）、保存正式程序与工艺卡；
- 结果整理成界面要显示的检查清单与摘要。
"""

from __future__ import annotations

import re
from pathlib import Path

from analysis import cam
from analysis.cam import machines
from analysis.cam import tools as TL
from assist import cam_edition, cam_process

LEVEL_ORDER = {"error": 0, "warn": 1, "unknown": 2}
NUM = r"[-+]?\d+(?:\.\d+)?"


class StudyError(ValueError):
    pass


# ---------------- 输入 ----------------

def _nums(line: str) -> list[float]:
    return [float(x) for x in re.findall(NUM, line)]


def parse_segments(text: str) -> list[list[float]]:
    """“30x40, 40x60” 或一行一段 → [[直径, 长度], …]（从左到右）"""
    out = []
    for piece in re.split(r"[,，;；\n]+", text or ""):
        if not piece.strip():
            continue
        v = _nums(piece)
        if len(v) != 2:
            raise StudyError(f"“{piece.strip()}”要写成 直径x长度")
        out.append(v)
    if not out:
        raise StudyError("至少要一段 直径x长度")
    return out


def parse_rows(text: str, n: int, what: str) -> list[list[float]]:
    rows = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        v = _nums(line)
        if len(v) != n:
            raise StudyError(f"{what}每行要 {n} 个数：“{line.strip()}”")
        rows.append(v)
    return rows


def turn_part(*, item: str, segments: str, chamfer: float = 0.0, grooves: str = "", threads: str = "", bore: str = "",
              machine: str = "EX-LATHE", kienzle: str | None = None) -> dict:
    """车削件文字输入 → turn 设置（不含切削参数）。
    grooves：每行“槽右边 z, 槽宽, 槽底直径”；threads：每行“z 起, z 止, 大径, 螺距”；bore：“直径x深度, …”（从孔口往里）"""
    part = {"mode": "turn", "machine": machine, "item": item, "segments": parse_segments(segments), "chamfer_mm": float(chamfer)}
    if kienzle:
        part["kienzle"] = kienzle
    g = parse_rows(grooves, 3, "槽")
    if g:
        part["grooves"] = [{"z": z, "width": w, "d": d} for z, w, d in g]
    t = parse_rows(threads, 4, "螺纹")
    if t:
        part["threads"] = [{"z_start": a, "z_end": b, "d": d, "pitch": p} for a, b, d, p in t]
    if (bore or "").strip():
        part["bore"] = {"segments": parse_segments(bore)}
    return part


def lathe_jaws(part: dict, jaw_len: float, jaw_d: float) -> list[dict]:
    """三爪卡盘的卡爪按圆柱算：夹住毛坯左端 jaw_len，外径 jaw_d；坐标同每次装夹（Z0 在右端面，毛坯左端在 −(全长 + 端面余量)）"""
    total = float(part["profile"][-1][0]) if part.get("profile") else sum(L for _, L in part["segments"])
    e = float(part.get("face_allow_mm", 1.0))
    z_left = -(total + e)
    return [{"id": "jaws", "name": "卡爪", "cylinder_mm": {"p0": [0, 0, z_left - 40.0], "p1": [0, 0, z_left + jaw_len], "r": jaw_d / 2}}]


def vise_jaws(stock: dict, grip: float, jaw_h: float = 40.0, jaw_t: float = 20.0,
              parallel_h: float | None = None, body_h: float | None = None) -> list[dict]:
    """平口钳两块钳口夹在毛坯 Y 向两侧，夹持高度 grip（从毛坯底面量），钳口高 jaw_h、厚 jaw_t；工件坐标（毛坯顶面 Z0）。
    ADR-0178：给了垫铁高 parallel_h 就在毛坯底下沿两侧钳口各放一条垫铁（宽取钳口厚，不超过毛坯宽的 1/3，中间留空让刀穿出）；
    给了钳体高 body_h 就在垫铁（没有垫铁就是毛坯）底下放钳体方块。钳口标 vise，垫铁和钳体标 support：
    整机仿真据此判断毛坯底下有没有建模（cam.run 在刀具低于毛坯底面又没建支撑时报未知）"""
    x0, y0, x1, y1 = stock["box"]
    zb = -float(stock["height"])
    top = zb + grip
    out = [{"id": "jaw1", "name": "钳口", "vise": True, "box_mm": [x0 - 10, y0 - jaw_t, top - jaw_h, x1 + 10, y0, top]},
           {"id": "jaw2", "name": "钳口", "vise": True, "box_mm": [x0 - 10, y1, top - jaw_h, x1 + 10, y1 + jaw_t, top]}]
    bed = zb
    if parallel_h:
        w = min(jaw_t, (y1 - y0) / 3.0)
        bed = zb - float(parallel_h)
        out += [{"id": "parallel1", "name": "垫铁", "support": True, "box_mm": [x0 - 10, y0, bed, x1 + 10, y0 + w, zb]},
                {"id": "parallel2", "name": "垫铁", "support": True, "box_mm": [x0 - 10, y1 - w, bed, x1 + 10, y1, zb]}]
    if body_h:
        out.append({"id": "vise_body", "name": "钳体", "support": True,
                    "box_mm": [x0 - 10, y0 - jaw_t, bed - float(body_h), x1 + 10, y1 + jaw_t, bed]})
    return out


def iso_group(kienzle: str | None) -> str:
    if not kienzle:
        raise StudyError("先选工件材料（Kienzle 表中的材料行），才知道用刀具样本里哪一组切削参数")
    from analysis.cam import power

    r = power.row(kienzle)
    if r is None or not r.get("iso_group"):
        raise StudyError(f"材料行 {kienzle} 没有 ISO 材料组")
    return r["iso_group"]


# ---------------- 起草、计算、保存 ----------------

def draft(part: dict, *, client=None, tool_library: str | None = None, tool_lengths: dict | None = None, note: str = "",
          ai_log=None, records: list | None = None) -> dict:
    """ai_log：AI 记录文件（用了客户端时追加一条，ADR-0163 第 3 节）；records：企业加工记录（学习型认证复算指纹用）"""
    if client is not None:
        cam_edition.gate(feature="ai")
    lib = TL.load(tool_library) if tool_library else TL.load()
    d = cam_process.draft(part, iso_group(part.get("kienzle")), lib, client, note=note, tool_lengths=tool_lengths,
                          ai_log=ai_log, records=records)
    if tool_library:
        d["setup"].setdefault("machine_sim", {})["tool_library"] = tool_library
    return d


def run(setup: dict) -> dict:
    """先过两档的门，再算（analysis.cam.run）"""
    m = machines.model(setup["machine"])
    cam_edition.gate(setup, machine_model=m)
    r = cam.run(setup)
    if r["status"] != "ok":
        raise StudyError("；".join(r.get("messages") or ["计算失败"]))
    return r


def checks(result: dict) -> list[dict]:
    """各程序的检查合并去重，按严重程度排：[{level, text, program}]"""
    out, seen = [], set()
    for p in result["data"]["programs"]:
        for c in p["checks"]:
            if c["level"] not in LEVEL_ORDER or (c["level"], c["text"]) in seen:
                continue
            seen.add((c["level"], c["text"]))
            out.append({"level": c["level"], "text": c["text"], "program": p.get("title", "")})
    return sorted(out, key=lambda c: LEVEL_ORDER[c["level"]])


def confirm_decision(sample_checks: list[dict], computed_checks: list[dict] | None) -> dict:
    """工序确认的判断（P0-3，纯函数）：样本范围核对 + 最近一次计算的检查（Job.Result 里的 checks）；改好参数、重新计算后才能确认。
    样本范围有错误、或计算结果里有错误 → 不能确认（errors 非空）；
    还没计算过（computed_checks 为 None）→ 可以确认但结论只能是“待确认”，不写“在样本范围内”；
    样本核对全通过、计算也没有错误 → “在样本范围内”。
    计算结果是按整个作业算的，错误没法归到某道工序，所以任何一条错误都挡住确认——改好参数、重新计算后才能确认。"""
    from analysis.cam import tools as TL

    errors = [c["text"] for c in sample_checks if c["level"] == "error"]
    if computed_checks is None:
        return {"errors": errors, "check": "待确认", "needs_calc": not errors,
                "note": "还没计算过：核对结论要计算以后才有，先点“计算”" if not errors else ""}
    cerr = [c["text"] for c in computed_checks if c.get("level") == "error"]
    if cerr:
        errors += [f"最近一次计算有错误：{t}" for t in cerr]
    v = TL.verdict(sample_checks)
    return {"errors": errors, "check": "在样本范围内" if v == "pass" and not errors else "待确认", "needs_calc": False, "note": ""}


def unconfirmed(result: dict) -> list[dict]:
    """各正式程序里还没逐条确认的未知项 [{id, text}]（去重，P0-3）；有这些就不能保存"""
    seen, out = set(), []
    for p in result["data"]["programs"]:
        for u in (p.get("release") or {}).get("unconfirmed") or []:
            if u["id"] not in seen:
                seen.add(u["id"])
                out.append(u)
    return out


def summary(result: dict) -> list[str]:
    d = result["data"]
    pend = len(unconfirmed(result))
    lines = [f"{d['machine']['name']}：{len(d['programs'])} 个程序，合计 {d['total_time_s'] / 60:.1f} min"]
    for p in d["programs"]:
        ms = p.get("machine_sim")
        rel = p.get("release")
        sim_txt = {"pass": "通过", "unknown": "通过（有未知项）", "error": "不通过"}.get(ms["status"]) if ms else "没跑"
        lines.append(f"{p.get('title', '')}：{p['time']['total_s'] / 60:.1f} min，整机仿真{sim_txt}"
                     + (f"，指纹 {ms['fingerprint']}" if ms else "")
                     + ("，没有正式程序" if not rel else f"，程序已算好，还有 {pend} 项未知没确认，不能保存" if pend else "，正式程序已出"))
        tw = p.get("twin")
        if tw:                                   # 双主轴接料（ADR-0106 C4d）
            lines.append(f"副主轴接料：夹 Ø{tw['d']:g} 段 {tw['grip_len']:g} mm，副主轴 {tw['axis']}{tw['grip']:g}；"
                         f"背面工件零点在机床 Z{tw['z0']:g}")
        ch = p.get("channels")
        if ch:                                   # 两个刀架的节拍（ADR-0106 C4c）
            lines.append(f"两个刀架：通道 1 车右端 {ch['right_s']:.1f} s、通道 2 车背面 {ch['back_s']:.1f} s 同时干，交接 {ch['transfer_s']:.1f} s；"
                         f"节拍 {ch['cycle_s']:.1f} s（一个刀架干要 {ch['single_s']:.1f} s）")
        tb = {k: v for k, v in (p.get("turn_b_deg") or {}).items() if abs(v) > 1e-9}
        if tb:                                   # B 轴车削（ADR-0106 C4a）
            bs = "、".join(f"T{k} B{v:g}°" for k, v in sorted(tb.items()))
            lines.append(f"{p.get('title', '')}：B 轴车削 {bs}")
    return lines


def save(result: dict, out_dir, *, draft_doc: dict | None = None, lang: str = "zh", card: bool = True, pdf: bool = True) -> list[Path]:
    """保存正式程序（每次装夹一个 .nc）与工艺卡（Word，可转 PDF）。没有正式程序的不存；工艺卡是专业版功能"""
    pend = unconfirmed(result)
    if pend:                                      # P0-3：未知项没逐条确认完，正式程序不落盘
        raise StudyError(f"还有 {len(pend)} 项未知项没逐条确认，正式程序不保存："
                         + "；".join(f"{u['id']} {u['text']}" for u in pend[:5]) + ("…" if len(pend) > 5 else "")
                         + "——逐条确认（ack_unknowns 写编号）后重新计算")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for p in result["data"]["programs"]:
        rel = p.get("release")
        if not rel:
            continue
        f = out / cam.program_filename((result.get("setup") or {}).get("item"), p)     # 零件号_O号_后处理_哈希前 8 位（ADR-0163 第 5 节）
        f.write_text(rel["text"], encoding="utf-8")
        files.append(f)
    if not files:
        raise StudyError("没有可以保存的正式程序（整机仿真没跑、没通过，或没选数控系统）")
    if card and draft_doc is not None:
        cam_edition.gate(feature="card")
        from assist import cam_card

        name = "工艺卡与程序单.docx" if lang == "zh" else "process-card.docx"
        o = cam_card.build_docx(draft_doc, result, cam_card.file_for(out, name, result), lang=lang)
        files += [o["docx"], o["ledger"]]
        if pdf:
            from assist.fea_report import to_pdf

            p = to_pdf(o["docx"])
            if p:
                files.append(p)
    return files


SETUP_SOURCES = ("human", "history")


def routing(result: dict, operation, *, setup_min=None, setup_source: str | None = None) -> list[dict]:
    """工时导出（ADR-0163 第 5 节，书 33-④）：每次装夹（每个正式程序）一条工序记录，给数字工厂的 routing。
    operation：工厂的工序名（一个，或每次装夹一个的列表）；setup_min：准备时间（分钟，一个或每次装夹一个），
    setup_source：准备时间从哪来——human（人填）/ history（历史值）；没给准备时间就不写，来源记 unknown。
    记录里 minutes 是程序时间（单件，分钟），带 time_model（lower_bound = 没算加减速，只是下限）；费率、成本由工厂算。
    兼容旧格式：工厂只认 operation、minutes 时，等于旧的 [工序, 分钟]。"""
    pend = unconfirmed(result)
    if pend:
        raise StudyError(f"还有 {len(pend)} 项未知项没逐条确认，不导出工时")
    progs = result["data"]["programs"]
    if not progs or any(not p.get("release") for p in progs):
        raise StudyError("有程序没出正式程序，不导出工时（工时要对得上放行的程序文件）")
    n = len(progs)

    def per(v, what):
        vs = list(v) if isinstance(v, (list, tuple)) else [v] * n
        if len(vs) != n:
            raise StudyError(f"{what}要一个，或每次装夹一个（共 {n} 次装夹）")
        return vs

    ops = per(operation, "工序名")
    if any(not str(o or "").strip() for o in ops):
        raise StudyError("工序名不能空（写工厂现有的工序）")
    sms = per(setup_min, "准备时间")
    if any(v is not None for v in sms):
        if setup_source not in SETUP_SOURCES:
            raise StudyError("给了准备时间就要写来源：human（人填）或 history（历史值）")
        if any(v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or not v >= 0) for v in sms):
            raise StudyError("准备时间要是不小于 0 的分钟数")
    setup = result.get("setup") or {}
    mtools = (setup.get("machine_sim") or {}).get("tools") or {}
    from analysis.cam import progsheet as PS

    lathe = result["data"].get("mode") != "mill"
    out = []
    for p, op, sm in zip(progs, ops, sms, strict=True):
        rel, t = p["release"], p.get("time") or {}
        used = sorted(PS.offsets(rel["text"], lathe=lathe))
        rec = {"operation": str(op).strip(), "minutes": round(float(t["total_s"]) / 60.0, 3),
               "machine": result["data"]["machine"]["id"], "program": rel.get("number", p.get("number")),
               "program_s": float(t["total_s"]), "time_model": t.get("time_model", "lower_bound"),
               "file": cam.program_filename(setup.get("item"), p), "sha256": rel["sha256"],
               "tools": [{"t": k, **({"tool": mtools[str(k)]["tool"]} if str(k) in mtools else {})} for k in used],
               "cam_version": rel.get("cam_version"), "fingerprint": rel.get("fingerprint"),
               "setup_source": setup_source if sm is not None else "unknown"}
        if sm is not None:
            rec["setup_min"] = float(sm)
        out.append(rec)
    return out

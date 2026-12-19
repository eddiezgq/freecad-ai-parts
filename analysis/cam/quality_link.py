"""问渠 CAM → 问渠质量的报文（ADR-0265；对方格式见 wenquest-ops docs/integration-api.md 第 4 章）。

只组包、不联网：发送在 freecad_addon/gui 里做。每个函数返回 (报文, 缺项)；缺项不空就不发，缺项逐条说清楚缺什么。

65a 放行程序 `wqo-cam-program/1`（POST /api/integration/v1/programs）。
65b 工序表与特性对应 `wqo-cam-operations/1`（POST /api/integration/v1/operations）。
65c 刀补提议 `wqo-cam-offset/1`（POST /api/integration/v1/offsets，六条检查用 govern.check 原样带上）；
    首件 `first-piece`（POST /api/integration/v1/first-piece：换刀、换程序、换夹具时）。
65d 在机测量结果 `wqo-probe-results/1`（POST /api/integration/v1/probe-results）：读雷尼绍打印宏的输出，按程序里写的气泡号对应。
"""

from __future__ import annotations

import math
import re

from analysis.cam import govern, postproc
from analysis.cam import progsheet as PS

PROGRAM_FORMAT = "wqo-cam-program/1"
MAX_TEXT = 8_000_000          # 对方收的程序正文上限（字符）
OPS_FORMAT = "wqo-cam-operations/1"
MAX_FEAT = 120                # 对方收的特征名长度上限（字符）
MAX_NO = 20                   # 对方收的气泡号长度上限


def _s(v) -> str:
    return str(v).strip() if v is not None else ""


def program_no(rel: dict) -> str:
    """程序号写成机床上看到的样子：O + 至少 4 位（与保存的文件名一致，ADR-0163 第 5 节）。"""
    return f"O{int(rel['number']):04d}"


def _placeholder(p: dict) -> bool:
    """程序号是占位（作业里没指定、企业设置也没给）：_number_checks 记成未知项“程序号没分配”。"""
    return any(c.get("level") == "unknown" and "程序号没分配" in (c.get("text") or "") for c in p.get("checks") or [])


def program(result: dict, k: int, *, operation: str | None = None, note: str | None = None) -> tuple[dict | None, list[str]]:
    """第 k 个程序（从 0 起）的放行报文。

    数全部取自已算好的结果：正式程序正文与 SHA-256、程序号、后处理、问渠 CAM 版本、仿真指纹（ADR-0163 第 5 节），
    零件号与零件图号、版本取自作业设置（setup.item、drawing_no、drawing_rev）。operation：工厂的工序号或名称（可不填）。"""
    setup = result.get("setup") or {}
    progs = (result.get("data") or {}).get("programs") or []
    miss: list[str] = []
    if not 0 <= k < len(progs):
        return None, [f"没有第 {k + 1} 个程序（共 {len(progs)} 个）"]
    p = progs[k]
    rel = p.get("release")
    if not rel or not rel.get("text"):
        return None, ["这个程序没出正式程序（检查有错误或还没设后处理），不能推送"]
    item = _s(setup.get("item"))
    if not item:
        miss.append("零件号空：在作业设置里填零件号（质量服务器按零件号管程序）")
    if _placeholder(p):
        miss.append(f"程序号 {program_no(rel)} 是占位：在作业里指定程序号，或在企业设置里写 program_numbers")
    if rel.get("unconfirmed"):
        miss.append(f"还有 {len(rel['unconfirmed'])} 项未知项没逐条确认（放行前要确认）")
    text = rel["text"]
    sha = postproc.program_sha256(text)
    if rel.get("sha256") and rel["sha256"] != sha:
        miss.append("程序正文和记下的 SHA-256 对不上（程序被改过）：重新计算再推送")
    if len(text) > MAX_TEXT:
        miss.append(f"程序正文 {len(text)} 字符，超过质量服务器收的上限 {MAX_TEXT}")
    if miss:
        return None, miss
    doc = {"format": PROGRAM_FORMAT, "item_code": item, "program_no": program_no(rel), "text": text,
           "program_sha256": sha, "post": _s(rel.get("controller")), "cam_version": _s(rel.get("cam_version")),
           "fingerprint": _s(rel.get("fingerprint"))}
    for key, val in (("operation", operation), ("drawing_no", setup.get("drawing_no")),
                     ("drawing_rev", setup.get("drawing_rev")), ("note", note)):
        if _s(val):
            doc[key] = _s(val)
    return doc, []


def summary(doc: dict, en: bool = False) -> str:
    """发送前给人看的一行（ADR-0265 第 3 节）：零件、程序号、哈希前 16 位、行数。en：英文界面"""
    lines = doc["text"].count("\n")
    return f"{doc['item_code']} {doc['program_no']} {doc['program_sha256'][:16]} · {lines} " + ("lines" if en else "行")


# ---------------------------------------------------------------- 65b 工序表与特性对应

def names(v) -> list[str]:
    """特征名列表：逗号（中英文）或列表；去空、去重，保持顺序。"""
    if v is None:
        return []
    items = v if isinstance(v, (list, tuple)) else str(v).replace("，", ",").replace("、", ",").split(",")
    return list(dict.fromkeys(_s(x) for x in items if _s(x)))


def parse_chars(text: str) -> tuple[dict[str, list[str]], list[str]]:
    """作业里人写的特性对应 → {气泡号: [特征名]}。一行一个：“3: needle_lo, needle_hi”。
    冒号前是图纸特性的气泡号，冒号后是零件上的特征名（与工序里写的特征名一致）。"""
    out: dict[str, list[str]] = {}
    errs: list[str] = []
    for i, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        no, sep, rest = line.replace("：", ":").partition(":")
        no = no.strip()
        if not sep or not no:
            errs.append(f"特性对应第 {i} 行要写成“气泡号: 特征名, 特征名”：{line}")
            continue
        if len(no) > MAX_NO:
            errs.append(f"特性对应第 {i} 行气泡号太长（超过 {MAX_NO} 个字）")
            continue
        if no in out:
            errs.append(f"特性对应里气泡号 {no} 写了两次")
            continue
        out[no] = names(rest)
    return out, errs


def operations(result: dict, plan: list[dict], chars: dict[str, list[str]], *,
               note: str | None = None) -> tuple[dict | None, list[str]]:
    """工序表与特性对应报文（ADR-0265 65b）。

    plan：每个程序（每次装夹）一项 {"operation": 工厂工序号, "name": 工序名（可不填）,
    "steps": [{"tool": 刀号, "content": 工步内容, "features": [特征名]}]}——工步与特征由人在加工树里定，这里不猜；
    chars：{气泡号: [特征名]}，由人指定。机床、程序号取自已算好的结果；每个程序都要能放行（同 65a 的条件）。
    每个工步的刀号必须在这个程序里出现过；对不上就不发。没对上特征的特性照发，质量一侧显示“未对上”。"""
    setup = result.get("setup") or {}
    progs = (result.get("data") or {}).get("programs") or []
    miss: list[str] = []
    if not progs:
        return None, ["还没有程序"]
    if len(plan) != len(progs):
        return None, [f"工序要每个程序一项（共 {len(progs)} 个程序，给了 {len(plan)} 项）"]
    machine = _s(((result.get("data") or {}).get("machine") or {}).get("id"))
    ops, seen, cam_version = [], set(), ""
    for k, (p, op) in enumerate(zip(progs, plan, strict=True)):
        _, pm = program(result, k)
        if pm:
            miss += [f"第 {k + 1} 个程序：{m}" for m in pm]
            continue
        rel = p["release"]
        cam_version = cam_version or _s(rel.get("cam_version"))
        no = _s(op.get("operation"))
        if not no:
            miss.append(f"第 {k + 1} 个程序没写工厂的工序号（在作业的“质量：工序号”里写，每个程序一个）")
            continue
        if no in seen:
            miss.append(f"工序号 {no} 写了两次（每个程序一个工序号）")
            continue
        seen.add(no)
        used = set(PS.offsets(rel["text"], lathe=(result.get("data") or {}).get("mode") != "mill"))
        steps = []
        for j, st in enumerate(op.get("steps") or [], 1):
            t = st.get("tool")
            if not isinstance(t, int) or isinstance(t, bool) or t not in used:
                miss.append(f"工序 {no} 第 {j} 步的刀号 T{t} 不在程序 {program_no(rel)} 里")
                continue
            fs = names(st.get("features"))
            long = [f for f in fs if len(f) > MAX_FEAT]
            if long:
                miss.append(f"工序 {no} 第 {j} 步的特征名太长（超过 {MAX_FEAT} 个字）：{long[0][:30]}…")
            steps.append({"step": f"S{j}", "tool": f"T{t}", "content": _s(st.get("content")), "features": fs})
        ops.append({"operation": no, "name": _s(op.get("name")), "machine": machine, "program_no": program_no(rel),
                    "steps": steps})
    for no, fs in chars.items():
        if not _s(no) or len(_s(no)) > MAX_NO:
            miss.append(f"气泡号 {no!r} 不对（不能空，最多 {MAX_NO} 个字）")
        if any(len(f) > MAX_FEAT for f in names(fs)):
            miss.append(f"特性 {no} 的特征名太长（超过 {MAX_FEAT} 个字）")
    item = _s(setup.get("item"))
    if not item:
        miss.append("零件号空：在作业设置里填零件号（质量服务器按零件号管程序）")
    if miss:
        return None, list(dict.fromkeys(miss))
    doc = {"format": OPS_FORMAT, "item_code": item, "cam_version": cam_version, "operations": ops,
           "characteristics": [{"no": _s(no), "features": names(fs)} for no, fs in chars.items()]}
    for key, val in (("drawing_no", setup.get("drawing_no")), ("drawing_rev", setup.get("drawing_rev")), ("note", note)):
        if _s(val):
            doc[key] = _s(val)
    return doc, []


def tied(doc: dict) -> list[str]:
    """对得上的特性（它的特征有工步在加工）——与对方 cam_rules.map_chars 同一规则：有特征、且有工步加工其中之一。"""
    made = {f for o in doc["operations"] for s in o["steps"] for f in s["features"]}
    return [c["no"] for c in doc["characteristics"] if set(c["features"]) & made]


def ops_summary(doc: dict, en: bool = False) -> str:
    """发送前给人看的一行（ADR-0265 第 3 节）：零件、工序数、工步数、对上几个特性。en：英文界面"""
    n_steps = sum(len(o["steps"]) for o in doc["operations"])
    n_ops, a, b = len(doc["operations"]), len(tied(doc)), len(doc["characteristics"])
    if en:
        return f"{doc['item_code']} operations table: {n_ops} operation(s) · {n_steps} steps · characteristics tied {a} / {b}"
    return f"{doc['item_code']} 工序表 {n_ops} 道工序 · {n_steps} 步 · 特性对上 {a} / {b}"


# ---------------------------------------------------------------- 65c 刀补提议与首件

OFFSET_FORMAT = "wqo-cam-offset/1"
DRAFTERS = ("rule", "ai", "person")
FIRST_PIECE_KINDS = ("tool_change", "program_change", "fixture_change")
MAX_FIELD = 80                # 对方收的零件号、工序号、机床、刀、寄存器、轴、特性的长度上限
STEP_MM = 0.001               # 机床刀补的最小单位：规则起草按它往小取整，不多补


def _usable(prop: dict, ctx: dict) -> bool:
    """依据记录里至少有一条能算偏差（与 govern.check 第 2 条同一条件）：没有时 govern 不往下算 3–6 条。"""
    from analysis.cam import record as RC

    limits = ctx.get("limits") or {}
    for rid in prop.get("basis") or [] if isinstance(prop, dict) else []:
        r = (ctx.get("records") or {}).get(rid)
        if r is None or RC.level(RC.validate(r, max_step_mm=limits.get("max_step_mm"))) == "error":
            continue
        if (RC.get(r, "program.sha256"), RC.get(r, "tool.id"), RC.get(r, "machine.id"), RC.get(r, "tool.edge")) != \
                (ctx.get("program_sha256"), ctx.get("tool_id"), ctx.get("machine_id"), ctx.get("edge")):
            continue
        if govern._meas(r, ctx.get("feature")) is not None:
            return True
    return False


def six_checks(findings: list[dict], computed: bool = True) -> list[dict]:
    """govern.check 的发现 → 对方要的六条 [{no, result, text}]：有错误 = fail，有未知 = unknown，都没有 = pass。
    computed = False（依据里没有能算偏差的记录，govern 没往下算）时，3–6 条照对方规矩写 unknown 并说明没算。"""
    out = []
    for no in range(1, 7):
        fs = [f for f in findings if f["rule"] == no]
        if any(f["level"] == "error" for f in fs):
            res = "fail"
        elif fs:
            res = "unknown"
        elif no >= 3 and not computed:
            out.append({"no": no, "result": "unknown", "text": "没算：依据记录里没有能用的偏差"})
            continue
        else:
            res = "pass"
        out.append({"no": no, "result": res, "text": "；".join(f["text"] for f in fs)[:500] or "通过"})
    return out


def offset(prop: dict, ctx: dict, *, item_code: str, operation: str = "", machine: str = "", tool: str = "",
           characteristic: str = "", reason: str = "") -> tuple[dict | None, list[str]]:
    """刀补提议报文（ADR-0265 65c）。prop 是 cam-record 的补偿提议 {register, axis, delta_mm, basis, by}，by 写真实起草者
    （rule / ai / person）；ctx 同 govern.check。六条检查原样带上：没过也照发，由质量一侧拦（fail 不能批）。
    不发的只有格式本身不对（提议格式、改动量、零件、机床、刀、起草者）。问渠 CAM 不写机床。"""
    miss: list[str] = []
    _, findings = govern.check(prop, ctx)
    miss += [f["text"] for f in findings if f["rule"] == 0]
    d = prop.get("delta_mm") if isinstance(prop, dict) else None
    if not isinstance(d, (int, float)) or isinstance(d, bool) or not math.isfinite(d) or d == 0 or abs(d) >= 100:
        miss.append(f"改动量要是不为 0 的毫米数（绝对值小于 100）：{d!r}")
    by = prop.get("by") if isinstance(prop, dict) else None
    if by not in DRAFTERS:
        miss.append(f"起草者要写 rule、ai 或 person（真实起草者，ADR-0163 第 3 节），不是 {by!r}")
    f = {"item_code": item_code, "operation": operation, "machine": machine or ctx.get("machine_id"),
         "tool": tool or ctx.get("tool_id"), "characteristic": characteristic or ctx.get("feature")}
    for k, what in (("item_code", "零件号"), ("machine", "机床"), ("tool", "刀")):
        if not _s(f[k]):
            miss.append(f"{what}空")
    for k, v in f.items():
        if len(_s(v)) > MAX_FIELD:
            miss.append(f"{k} 太长（超过 {MAX_FIELD} 个字）")
    if miss:
        return None, list(dict.fromkeys(miss))
    doc = {"format": OFFSET_FORMAT, **{k: _s(v) for k, v in f.items()}, "register": _s(prop["register"]),
           "axis": _s(prop["axis"]), "delta_mm": float(d), "basis": [_s(b) for b in prop["basis"]],
           "drafted_by": by, "reason": _s(reason)[:2000], "checks": six_checks(findings, _usable(prop, ctx))}
    return doc, []


def rule_delta(values: list[dict], *, reg_mode: str | None, meas_mode: str | None,
               sign: int = 1) -> tuple[float | None, str]:
    """规则起草改动量：质量服务器给的实测值（GET /measurements 的 values：value、min、max）对公差带中间的平均偏差，
    按寄存器与测得值的直径 / 半径换算成“一次补满”，再按机床最小单位往小取整（不多补）。算不了返回 (None, 原因)。
    sign 是寄存器加大时尺寸怎么变（govern.direction：铣内孔半径补偿为 -1，ADR-0282；判不了方向的不要调本函数）。
    起草出来的提议仍要过六条检查、人批准。"""
    devs = []
    for v in values or []:
        val, lo, hi = v.get("value"), v.get("min"), v.get("max")
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (val, lo, hi)):
            devs.append(val - 0.5 * (lo + hi))
    if not devs:
        return None, "没有带上下极限的实测值：起草不了"
    g = govern.MODE_GAIN.get((reg_mode, meas_mode))
    if g is None:
        return None, "寄存器按直径还是半径、测得值是直径还是半径，没写全：增益换算不了"
    mean = sum(devs) / len(devs)
    full = -mean * g * sign
    step = math.floor(abs(full) / STEP_MM + 1e-9) * STEP_MM
    if step == 0:
        return None, f"{len(devs)} 件平均偏 {mean * 1000:+.1f} μm，不到机床最小单位 {STEP_MM * 1000:g} μm：不用补"
    return math.copysign(round(step, 4), full), f"{len(devs)} 件平均偏 {mean * 1000:+.1f} μm，一次补满 {full * 1000:+.1f} μm"


def first_piece(item_code: str, operation: str, machine: str, kind: str, detail: str = "") -> tuple[dict | None, list[str]]:
    """首件报文（ADR-0265 65c）：换刀、换程序、换夹具后，质量放行首件之前不收这道工序的合格品。"""
    miss = []
    if not _s(item_code):
        miss.append("零件号空")
    if kind not in FIRST_PIECE_KINDS:
        miss.append(f"变更种类只有 {', '.join(FIRST_PIECE_KINDS)}，不是 {kind!r}")
    if miss:
        return None, miss
    return {"item_code": _s(item_code), "operation": _s(operation)[:40], "machine": _s(machine)[:80], "kind": kind,
            "detail": _s(detail)[:500]}, []


def snapshot(doc_ops: dict, programs: list[dict], tools: dict[str, str], fixture: str) -> dict:
    """一次发出去时的状态，供下次比较换没换：{工序号: {sha256, tools{T号: 刀具 id}, fixture}}。
    doc_ops 是 65b 的工序表报文；programs 是同顺序的 65a 程序报文；tools 是 T号 → 刀具 id。"""
    out = {}
    for o, p in zip(doc_ops["operations"], programs, strict=True):
        ts = sorted({s["tool"] for s in o["steps"]})
        out[o["operation"]] = {"sha256": p["program_sha256"], "tools": {t: _s(tools.get(t)) for t in ts},
                               "fixture": _s(fixture)}
    return out


def changes(before: dict, after: dict, en: bool = False) -> list[tuple[str, str, str]]:
    """上次发出的状态和这次比：[(工序号, 种类, 说明)]。头一次发（没有上次）不算换。
    说明随首件发给质量平台，按界面语言写（en：英文）。"""
    out = []
    for no, a in after.items():
        b = before.get(no)
        if not b:
            continue
        moved = [t for t in a["tools"] if t in b["tools"] and a["tools"][t] != b["tools"][t]]
        new = [t for t in a["tools"] if t not in b["tools"]]
        if moved or new:
            added = "added" if en else "新加"
            what = [f"{t} {b['tools'][t] or '?'} → {a['tools'][t] or '?'}" for t in moved] + [f"{added} {t} {a['tools'][t] or ''}".strip() for t in new]
            out.append((no, "tool_change", ("tool change: " + "; ".join(what)) if en else ("换刀：" + "；".join(what))))
        if a["sha256"] != b["sha256"]:
            out.append((no, "program_change", ("program changed: " if en else "程序换了：") + f"{b['sha256'][:16]} → {a['sha256'][:16]}"))
        if a["fixture"] != b["fixture"]:
            empty = "(empty)" if en else "（空）"
            out.append((no, "fixture_change", ("fixture changed: " if en else "夹具换了：") + f"{b['fixture'] or empty} → {a['fixture'] or empty}"))
    return out


# ---------------------------------------------------------------- 65d 在机测量结果

PROBE_FORMAT = "wqo-probe-results/1"
MAX_RAW = 200_000             # 原文 raw 上限（对方 MAX_RAW 以内，留余量）
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)"


def print_plan(text: str) -> list[dict]:
    """正式程序里要打印的测量项，按打印出来的特征号排：[{feature, char, what, axis}]。
    问渠写法（ADR-0265 65d）：测量宏前一行 “(CHAR 气泡号)”，宏带 W1. / W2.；W2. 是新的一件，特征号从 1 起。
    what：SIZE（孔、外圆、槽、凸台的尺寸）/ POSN（单面的位置，axis = X / Y / Z）"""
    out, char = [], None
    for raw in str(text or "").splitlines():
        line = raw.strip()
        mc = re.fullmatch(r"\(CHAR ([0-9A-Za-z.\-]{1,20})\)", line)
        if mc:
            char = mc.group(1)
            continue
        mw = re.match(r"(?:N\d+\s*)?G65\s*P(98\d\d)\b(.*)\bW([12])\.", line)
        if mw and char is not None:
            p, words = int(mw.group(1)), mw.group(2)
            if p == 9811:
                ax = re.search(r"\b([XYZ])" + _NUM, words)
                out.append({"feature": len(out) + 1, "char": char, "what": "POSN", "axis": ax.group(1) if ax else None})
            else:
                out.append({"feature": len(out) + 1, "char": char, "what": "SIZE", "axis": None})
        char = None if not line.startswith("(") else char
    return out


def parse_printout(text: str) -> list[dict]:
    """雷尼绍打印宏 O9730 的输出（《Inspection Plus Programming Manual》H-2000-6222 附录 G 的格式）→ 每件一项：
    {component, features: {特征号: [行]}, raw}。只认 “COMPONENT NO n … FEATURE NO m” 表头下面的行，原文原样留在 raw。"""
    comps: list[dict] = []
    cur = None
    for raw in str(text or "").splitlines():
        m = re.search(r"COMPONENT NO\s*(\d+)\s+FEATURE NO\s*(\d+)", raw)
        if m:
            comp, feat = m.group(1), int(m.group(2))
            if not comps or comps[-1]["component"] != comp:
                comps.append({"component": comp, "features": {}, "raw": []})
            cur = comps[-1]["features"].setdefault(feat, [])
            comps[-1]["raw"].append(raw)
            continue
        if comps:
            comps[-1]["raw"].append(raw)
        if cur is not None and raw.strip() and not set(raw.strip()) <= {"-"}:
            cur.append(raw.strip())
    for c in comps:
        c["raw"] = "\n".join(c["raw"]).strip("\n") + "\n"
    return comps


def _actual(lines: list[str], what: str, axis: str | None) -> float | None:
    for ln in lines:
        if what == "SIZE":
            m = re.match(r"SIZE\s+\S+\s+ACTUAL\s+(" + _NUM + r")", ln)
        else:
            m = re.match(r"POSN\s+" + (axis or "[XYZ]") + _NUM + r"\s+ACTUAL\s+(" + _NUM + r")", ln)
        if m:
            return float(m.group(1))
    return None


def probe_results(result: dict, k: int, comp: dict, *, operation: str = "", lot_no: str = "",
                  measured_at: str = "") -> tuple[dict | None, list[str], list[str]]:
    """一件的测头结果报文（ADR-0265 65d）：第 k 个程序的正式程序定特征号 → 气泡号，打印输出里取实测值（mm）。
    返回 (报文, 缺项, 提示)。缺项不空不发（对不上就不发，不猜）；提示是程序里有、打印里没有的特征（不报，不编）。
    测头不确定度没给就不写 U_mm（质量一侧按极限判并注明）；part_serial 是打印宏的件号（不是零件序列号，ADR-0265 65d）。"""
    setup = result.get("setup") or {}
    progs = (result.get("data") or {}).get("programs") or []
    if not 0 <= k < len(progs) or not (progs[k].get("release") or {}).get("text"):
        return None, ["这个程序没出正式程序"], []
    text = progs[k]["release"]["text"]
    plan = {p["feature"]: p for p in print_plan(text)}
    miss, note, rows = [], [], []
    if not plan:
        miss.append("这个程序里没有要打印的测量项（测头工序选“只测量”并写气泡号）")
    for no, lines in sorted(comp["features"].items()):
        p = plan.get(no)
        if p is None:
            miss.append(f"打印里有特征 {no}，程序里没有：程序和打印对不上，不发")
            continue
        v = _actual(lines, p["what"], p["axis"])
        if v is None:
            miss.append(f"特征 {no}（气泡号 {p['char']}）的打印里找不到实测值")
            continue
        rows.append({"characteristic": p["char"], "value": v, "unit": "mm"})
    note += [f"特征 {n}（气泡号 {p['char']}）打印里没有，不报" for n, p in plan.items() if n not in comp["features"]]
    item = _s(setup.get("item"))
    if not item:
        miss.append("零件号空：在作业设置里填零件号（质量服务器按零件号管程序）")
    if len(comp.get("raw") or "") > MAX_RAW:
        miss.append(f"打印原文超过 {MAX_RAW} 个字")
    if miss or not rows:
        return None, list(dict.fromkeys(miss or ["没有实测值"])), note
    doc = {"format": PROBE_FORMAT, "item_code": item, "operation": _s(operation)[:40],
           "machine": _s(((result.get("data") or {}).get("machine") or {}).get("id"))[:80], "lot_no": _s(lot_no)[:80],
           "part_serial": _s(comp["component"])[:80], "program_sha256": postproc.program_sha256(text),
           "results": rows, "raw": comp["raw"]}
    if _s(measured_at):
        doc["measured_at"] = _s(measured_at)
    return doc, [], note


def probe_summary(doc: dict, en: bool = False) -> str:
    vals = (", " if en else "，").join(f"{r['characteristic']}={r['value']:g}" for r in doc["results"])
    if en:
        return f"{doc['item_code']} op {doc['operation'] or '—'} part {doc['part_serial']} · {vals}"
    return f"{doc['item_code']} 工序 {doc['operation'] or '—'} 件号 {doc['part_serial']} · {vals}"

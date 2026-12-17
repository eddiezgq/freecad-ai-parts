"""问渠 CAM → 问渠质量的报文（ADR-0265；对方格式见 wenquest-ops docs/integration-api.md 第 4 章）。

只组包、不联网：发送在 freecad_addon/gui 里做。每个函数返回 (报文, 缺项)；缺项不空就不发，缺项逐条说清楚缺什么。

65a 放行程序 `wqo-cam-program/1`（POST /api/integration/v1/programs）。
65b 工序表与特性对应 `wqo-cam-operations/1`（POST /api/integration/v1/operations）。
"""

from __future__ import annotations

from analysis.cam import postproc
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


def summary(doc: dict) -> str:
    """发送前给人看的一行（ADR-0265 第 3 节）：零件、程序号、哈希前 16 位、行数。"""
    lines = doc["text"].count("\n")
    return f"{doc['item_code']} {doc['program_no']} {doc['program_sha256'][:16]} · {lines} 行"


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


def ops_summary(doc: dict) -> str:
    """发送前给人看的一行（ADR-0265 第 3 节）：零件、工序数、工步数、对上几个特性。"""
    n_steps = sum(len(o["steps"]) for o in doc["operations"])
    return (f"{doc['item_code']} 工序表 {len(doc['operations'])} 道工序 · {n_steps} 步 · "
            f"特性对上 {len(tied(doc))} / {len(doc['characteristics'])}")

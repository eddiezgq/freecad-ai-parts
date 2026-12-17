"""问渠 CAM → 问渠质量的报文（ADR-0265；对方格式见 wenquest-ops docs/integration-api.md 第 4 章）。

只组包、不联网：发送在 freecad_addon/gui 里做。每个函数返回 (报文, 缺项)；缺项不空就不发，缺项逐条说清楚缺什么。

65a 放行程序 `wqo-cam-program/1`（POST /api/integration/v1/programs）。
"""

from __future__ import annotations

from analysis.cam import postproc

PROGRAM_FORMAT = "wqo-cam-program/1"
MAX_TEXT = 8_000_000          # 对方收的程序正文上限（字符）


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

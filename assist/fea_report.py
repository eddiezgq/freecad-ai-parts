"""有限元报告（ADR-0093 补充十一第 5 步）：事实清单、AI 解释（数字用占位符）、Word / PDF 报告、审核清单、可追溯信息。

报告里的每一个数字都由程序从文件里取：算例、结果、材料库、零件库、STEP 文件指纹、改版记录。程序写一份“出处账”（报告旁的
`*.ledger.json`），每个印出来的数字或带数字的文字都记着来自哪个文件的哪一处；测试把 Word 里的全部数字逐个对回这些文件。
AI 只写解释和建议的文字，数字一律用 `{{键}}` 占位、由程序从事实清单填；AI 的段落里出现数字、说“合格”、在核查没通过时说
“收敛 / 可信”，那一段就退回不用。AI 不判定合格；报告页眉写“草稿，须工程师审核”，编制 / 审核 / 批准三栏只留栏位，不代签。

ADR-0212 F9-4～F9-6：数量改白名单（表达数量的字词一律退回）；关系、核查结论、占位符绑定、安全系数原因逐句与结果文件对照
（`assist.fea_claims`），关系由 AI 交结构化断言、程序判真才写；保留的每句标“已核对 / 须核对”。
"""

from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PROMPT_VERSION = "fea-explain/4"                  # ADR-0212 F9-4～F9-6；F9b：核查说明里的数不照抄、断言键不带花括号；/4 起退回的段落带理由改一次
DEFAULT_MODEL = "claude-sonnet-5-5"
TOOL_NAME = "write_fea_explanation"
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fea_report"
FIXTURES = ROOT / "tests" / "fixtures" / "fea-report"
DRAFT_MARK = "草稿，须工程师审核"
VERDICT = {"pass": "通过", "fail": "不通过", "unknown": "未知", None: "未知"}
LABELS = ("SHA-256",)          # 模板里固定带数字的字样（不是数据）
TYPE_ZH = {"fixed": "固定", "cyl_support": "圆柱面支承", "symmetry": "对称面", "displacement": "强制位移", "elastic_support": "弹性支承",
           "force": "力", "pressure": "压力", "torque": "扭矩", "moment": "力矩", "bearing_load": "轴承载荷", "gravity": "重力",
           "centrifugal": "离心", "remote_load": "远端载荷", "temperature": "温度变化", "face_temperature": "按面温度", "temperature_field": "带入温度场", "mass": "附加质量", "remote_displacement": "远端约束", "bonded": "绑定",
           "contact": "接触", "bolt_preload": "螺栓预紧", "bolt": "螺栓连接", "spring": "弹簧", "bushing": "衬套", "bearing": "轴承", "joint": "关节",
           "static": "静力", "modal": "模态", "buckling": "线性屈曲",
           "harmonic": "谐响应", "random": "随机振动", "response_spectrum": "响应谱", "transient": "瞬态", "creep": "蠕变", "fracture": "断裂", "crack_growth": "裂纹扩展", "collapse": "压溃（带初始缺陷）", "rotor": "转子动力学", "drop": "跌落"}
# 动力学各步在报告里列的主要数值：结果里的键（/ 分层）、名字、单位（细则-F13 PR ⑥）
DYN = {"harmonic": (("peak/frequency_hz", "位移峰值频率", "Hz"), ("peak/u_amp_mm", "最大位移幅值", "mm"), ("stress_peak/vm_amp_max_mpa", "最大应力幅值", "MPa")),
       "random": (("u_rms_max_mm", "位移均方根最大值", "mm"), ("vm_rms_max_mpa", "应力均方根最大值", "MPa"), ("vm_3sigma_mpa", "三倍均方根应力", "MPa")),
       "response_spectrum": (("u_max_mm", "最大位移", "mm"), ("vm_max_mpa", "最大应力", "MPa")),
       "transient": (("u_max_mm", "最大位移", "mm"), ("u_max_time_s", "发生在", "s"), ("vm_max_mpa", "最大应力", "MPa"), ("vm_max_time_s", "应力峰值发生在", "s"),
                     ("peeq_max", "最大等效塑性应变", "")),
       "creep": (("duration_h", "保持时间", "h"), ("u_initial_mm", "刚加载时的最大位移", "mm"), ("u_max_mm", "保持到最后的最大位移", "mm"),
                 ("vm_initial_mpa", "刚加载时的最大应力", "MPa"), ("vm_max_mpa", "保持到最后的最大应力", "MPa"), ("peeq_max", "最大蠕变应变", ""))}
MODEL_ZH = {"neo_hookean": "Neo-Hookean", "mooney_rivlin": "Mooney–Rivlin", "yeoh": "Yeoh", "ogden": "Ogden"}
LAW_ZH = {"norton": "Norton", "time_hardening": "时间硬化"}


def _dig(d, path):
    for k in path.split("/"):
        d = d.get(k) if isinstance(d, dict) else None
    return d


def _dyn_name(s: dict) -> str:
    return "瞬态（完全法）" if s.get("method") == "direct" else TYPE_ZH[s["type"]]


JOINT_ZH = {"fixed": "固定", "revolute": "转动", "cylindrical": "圆柱", "translational": "移动", "spherical": "球铰"}
SOURCE_ZH = {"statement": "原话", "feature": "零件特征", "default": "缺省", "human": "人工"}


# ---------------------------------------------------------------- 指纹、版本


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# 每次都会变的量：计算用时、求解耗时与内存峰值、算前估计（试算量的时间，细则-F3）——不进指纹
_VOLATILE = ("seconds", "elapsed_s", "solve_seconds", "solve_peak_mb", "estimate")


def _round(x: Any) -> Any:
    if hasattr(x, "tolist") and not isinstance(x, (str, bytes)):     # numpy 数组、numpy 标量（平缝机卡点 ⑦：指纹里混进数组就整个保存失败）
        x = x.tolist()
    if isinstance(x, float):
        return float(f"{x:.6g}") if math.isfinite(x) else str(x)
    if isinstance(x, dict):
        return {k: _round(v) for k, v in sorted(x.items()) if k not in _VOLATILE}
    if isinstance(x, list):
        return [_round(v) for v in x]
    return x


def fingerprint(obj: Any) -> str:
    """结果指纹：浮点按 6 位有效数字、去掉计算用时（_VOLATILE）后的 SHA-256。同一算例重算，指纹相同即可复现"""
    s = json.dumps(_round(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def code_version() -> str:
    try:
        rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10,
                             check=False).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True,
                               text=True, timeout=10, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "未知（不在 git 仓库里）"
    return (rev or "未知") + ("（有未提交的改动）" if dirty else "")


def gmsh_version() -> str:
    try:
        import gmsh

        return str(gmsh.__version__)
    except ImportError:
        return "未知"


# ---------------------------------------------------------------- 出处账


def _ptr_get(doc: Any, ptr: str) -> Any:
    cur = doc
    for part in [p.replace("~1", "/").replace("~0", "~") for p in ptr.split("/")[1:]]:
        cur = cur[int(part)] if isinstance(cur, list) else cur[part]
    return cur


def fmt(v: float) -> str:
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return str(v)
    if v == 0:
        return "0"
    s = f"{v:.4g}"
    return s.replace("e-0", "e-").replace("e+0", "e+")


class Ledger:
    """每个印出来的数字（或带数字的文字）都记一笔：印的字样、来自哪个文件的哪一处"""

    def __init__(self, sources: dict[str, Any], lang: str = "zh"):
        self.sources = sources          # 名字 → 文档（study、result、materials、record、input、env、files、library）
        self.entries: list[dict] = []
        self.lang = lang                # 报告语言（ADR-0096 第 3 步）
        self.labels: list[str] = list(LABELS)

    def num(self, src: str, ptr: str, unit: str = "") -> str:
        v = _ptr_get(self.sources[src], ptr)
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            raise TypeError(f"{src}{ptr} 不是数：{v!r}")
        s = fmt(v)
        self.entries.append({"text": s, "source": src, "pointer": ptr, "kind": "number"})
        return s + (f" {unit}" if unit else "")

    def txt(self, src: str, ptr: str, tr: bool = False) -> str:
        """文件里的一段文字。tr：程序生成的说明（核查说明、局限……），英文报告里翻成英文，账上记原文与印出的译文；
        否则是用户写的话或文献出处，原样印（标成原样，整段不翻）"""
        from assist import i18n

        v = _ptr_get(self.sources[src], ptr)
        s = str(v)
        if tr:
            out = i18n.t(s, self.lang)
            if re.search(r"[0-9]", s + out):
                self.entries.append({"text": out, "source": src, "pointer": ptr, "kind": "text",
                                     **({"original": s} if out != s else {})})
            return out
        if re.search(r"[0-9]", s):
            self.entries.append({"text": s, "source": src, "pointer": ptr, "kind": "text"})
        return i18n.raw(s) if s else s

    def label(self, s: str) -> str:
        """模板里固定带数字的字样（英文报告的章节号、网格层号）：记进账的 labels"""
        self.labels.append(s)
        return s

    def vec(self, src: str, ptr: str, unit: str = "") -> str:
        v = _ptr_get(self.sources[src], ptr)
        return "(" + ", ".join(self.num(src, f"{ptr}/{i}") for i in range(len(v))) + ")" + (f" {unit}" if unit else "")

    def ints(self, src: str, ptr: str) -> str:
        v = _ptr_get(self.sources[src], ptr)
        return (", " if self.lang == "en" else "、").join(self.num(src, f"{ptr}/{i}") for i in range(len(v)))


# ---------------------------------------------------------------- 复算按“关键量 + 容差”判一致（ADR-0212 F9-7）

RECHECK_REL_TOL = 1e-3      # 关键量相对差 ≤ 0.1 % 判一致：直接法与迭代法（ITERATIVE SCALING）差 < 1e-4（F2-9 有测试），留十倍余量；
#                             结果指纹按 6 位有效数字算，换求解器、线程数末位一变指纹就变（线索 #38(2)）


def key_values(result: dict) -> dict[str, float]:
    """改版记录里记的关键量：各静力步的最大应力、最大位移、安全系数，各模态步的固有频率（不含网格收敛各层、强度、换算的转速）"""
    return {k: f["value"] for k, f in facts(result).items()
            if ".conv" not in k and not k.endswith(("strength_mpa", "_rpm"))}


def solver_names(result: dict) -> str:
    """各分析步实际用的线性方程求解器（SPOOLES / ITERATIVE SCALING / PARDISO）；结果文件没记的写“未记录”"""
    names = []
    for s in (result.get("data") or {}).get("steps") or []:
        n = s.get("solver") or "未记录"
        if n not in names:
            names.append(n)
    return " / ".join(names) or "未记录"


def recheck(entry: dict, result: dict, tol: float | None = None) -> dict:
    """拿改版记录的一条（entry）对复算结果：关键量逐个比相对差。verdict：pass（都在容差内）、fail（有超出的）、
    unknown（记录里没有关键量，或复算结果缺了某个关键量——缺数据不判一致）"""
    tol = float(tol if tol is not None else entry.get("tolerance_rel", RECHECK_REL_TOL))
    old = entry.get("key_values") or {}
    new = key_values(result)
    rows = []
    for k, a in old.items():
        b = new.get(k)
        if b is None:
            rows.append({"key": k, "recorded": a, "now": None, "rel_diff": None, "verdict": "unknown"})
            continue
        top = max(abs(a), abs(b))
        d = abs(a - b) / top if top else 0.0
        rows.append({"key": k, "recorded": a, "now": b, "rel_diff": d, "verdict": "pass" if d <= tol else "fail"})
    vs = {r["verdict"] for r in rows}
    verdict = "unknown" if not rows or "unknown" in vs and "fail" not in vs else ("fail" if "fail" in vs else "pass")
    return {"verdict": verdict, "tolerance_rel": tol, "items": rows, "solver_then": entry.get("solver", "未记录"),
            "solver_now": solver_names(result), "fingerprint_same": entry.get("result_fingerprint") == fingerprint(result.get("data"))}


# ---------------------------------------------------------------- 事实清单（给 AI 与摘要用）


def facts(result: dict) -> dict[str, dict]:
    """键 → {path, desc, unit}。值都在结果文件里（path 是 JSON Pointer）"""
    out: dict[str, dict] = {}
    d = result["data"]

    def put(key, ptr, desc, unit=""):
        v = _ptr_get(result, ptr)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v is not None:
            out[key] = {"pointer": ptr, "desc": desc, "unit": unit, "value": v}

    for i, s in enumerate(d.get("steps") or []):
        base, sid = f"/data/steps/{i}", s["id"]
        if s["type"] == "static":
            put(f"{sid}.vm_max_mpa", f"{base}/vm_max_mpa", "最大 von Mises 应力（避开约束面）", "MPa")
            put(f"{sid}.u_max_mm", f"{base}/u_max_mm", "最大位移", "mm")
            if "strength_mpa" in s:                       # 橡胶、长期模量法不给强度（细则-F14）
                put(f"{sid}.strength_mpa", f"{base}/strength_mpa", f"材料{s.get('strength_kind', '强度')}", "MPa")
            if s.get("safety_factor") is not None:
                put(f"{sid}.safety_factor", f"{base}/safety_factor", "安全系数")
            for k, it in enumerate(s.get("trust", {}).get("items") or []):
                if it.get("name", "").startswith("网格收敛") and it.get("values"):
                    for j in range(len(it["values"])):
                        put(f"{sid}.conv{k}.level{j}", f"{base}/trust/items/{k}/values/{j}", f"{it['name']}，第 {j + 1} 层网格",
                            "MPa" if "应力" in it["name"] else "mm")
        elif s["type"] == "modal":
            for j, f in enumerate(s.get("freqs") or []):
                put(f"{sid}.f{f['mode']}_hz", f"{base}/freqs/{j}/hz", f"第 {f['mode']} 阶固有频率", "Hz")
                put(f"{sid}.f{f['mode']}_rpm", f"{base}/freqs/{j}/rpm", f"第 {f['mode']} 阶固有频率对应转速", "rpm")
    return out


def fact_lines(result: dict) -> list[str]:
    """给 AI 看的事实：数值项（带键）与结论项（文字，不带键）"""
    d = result["data"]
    lines = [f"整体可信度结论：{VERDICT.get(d.get('trust_verdict'))}"]
    for r in d.get("stage_slip") or []:
        nm = {x["stage"]: x["name"] for x in r["stages"]}
        lines.append(f"接触 {r['pair']}：开始有地方滑的一步：{nm.get(r['first_partial'], '没有')}；整面滑动的一步：{nm.get(r['first_full'], '没有')}")
    for s in d.get("steps") or []:
        lines.append(f"分析步 {s['id']}（{TYPE_ZH.get(s['type'], s['type'])}）")
        if s.get("combination"):
            lines.append(f"  按组合 {s['combination']} 计算")
        if s.get("stage"):
            lines.append(f"  分步加载的第 {s['stage']['index']} 步（共 {s['stage']['of']} 步）：{s['stage']['name']}")
        if s["type"] == "static":
            tr = s.get("trust") or {}
            lines.append(f"  可信度：{VERDICT.get(tr.get('verdict'))}")
            for it in tr.get("items") or []:
                lines.append(f"  核查“{it['name']}”：{VERDICT.get(it['verdict'])}——{it['text']}")
            if s.get("safety_factor") is None:
                lines.append(f"  安全系数：不给（{s.get('safety_factor_withheld', '没有算出')}）")
    for k, f in facts(result).items():
        lines.append(f"  {{{{{k}}}}} = {fmt(f['value'])} {f['unit']}：{f['desc']}")
    lines += [f"局限：{x}" for x in result.get("limitations") or []]
    return lines


# ---------------------------------------------------------------- AI 解释：请求与核对

SYSTEM_PROMPT = """你是结构分析工程师的助手，为一份有限元分析报告写“解释与建议”。你只解释，不判定合格；报告由工程师审核。

规则：
1. 只用下面“事实”里的内容，不要补充事实里没有的结果或结论。
2. 文字里不许出现任何表达数量的字词：阿拉伯数字、汉字数字、英文数词，也包括“三层网格”“前四阶”“一半”“一成”“几倍”“百分之”
   “two”“half”这类说法。要引用数值，就写事实里给出的占位符，例如 {{s1.vm_max_mpa}}，程序会填上数值和单位；没有占位符的数值
   就不要提。说网格层、阶次时写“各层网格”“第一层网格”“各阶”“第一阶”，不写个数，也不写“第 1 层”。
   事实里核查的说明文字本身可能带数或“几”（如“各层相差不超过 0.42%”“至少要有几层单元”），转述时把这些去掉，只写结论
   （“网格收敛（最大位移）核查通过”“把曲面上的网格加密”）。
3. 占位符紧跟它自己的量名：“最大位移为 {{s1.u_max_mm}}”，不要把应力的占位符写在“位移”后面。
4. 不写“合格”“满足要求”“安全”“强度足够”“可以投产”“没有问题”“可作设计依据”一类判定（英文同样不写 complies、compliant、
   acceptable、safe、meets the requirements 一类）。可信度核查没通过或未知时，要如实说明，
   并且不得说结果已收敛、可信、准确、稳定。说某项核查的结论，要与事实里这一项的结论一致。
5. 安全系数没给时，说明没给的原因，照抄事实里的原因，不要另找原因，不要估计。
6. 数值之间的关系（随网格加密增大 / 减小、很接近、高于 / 低于）不写在文字里，放进 claims：每条
   {"rel": "increasing" | "decreasing" | "close" | "greater" | "less", "keys": [占位符的键……], "than": 键（只有 greater / less 要）}。
   程序按结果判真假，真的才由程序写成句子放进报告，假的退回。keys 和 than 写占位符花括号里面的键，不带花括号、不加别的字，
   例如 {"rel": "close", "keys": ["s1.conv3.level0", "s1.conv3.level1", "s1.conv3.level2"]}。
7. 事实里没有的内容——应力出现在哪个结构部位、标准条文、共振或疲劳一类推断、原因推测——只能写成请工程师核对的建议，
   不要当作结论写在解释里。
8. 建议要具体、可操作（例如在哪里改网格、补什么数据、哪个结构细节要人核对），每条一句。
9. 中文，书面、简洁。paragraphs 和 suggestions 都是字符串数组（每段、每条一个字符串），不要写成一整个字符串。
"""
TOOL_INSTRUCTION = "\n必须调用一次工具 {name} 提交。"
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "paragraphs": {"type": "array", "items": {"type": "string"}, "description": "解释，每段一条（数值只用占位符）"},
        "suggestions": {"type": "array", "items": {"type": "string"}, "description": "建议，每条一句（数值只用占位符）"},
        "claims": {"type": "array", "description": "数值之间的关系，由程序判真假后写成句子",
                   "items": {"type": "object", "properties": {
                       "rel": {"type": "string", "enum": ["increasing", "decreasing", "close", "greater", "less"]},
                       "keys": {"type": "array", "items": {"type": "string"}},
                       "than": {"type": "string"}}, "required": ["rel", "keys"]}},
    },
    "required": ["paragraphs", "suggestions"],
}


EN_RULE = "\n10. 本次报告是英文的：解释与建议都用英文写（书面、简洁），代替第 9 条（数组的要求照旧）；占位符照写。\n"


def build_request(result: dict, *, model: str = DEFAULT_MODEL, lang: str = "zh") -> dict:
    """lang = "en" 时加一条“用英文写”（ADR-0096 第 3 步）；中文请求与原来一字不差（录制照旧可用）"""
    user = "事实（程序从结果文件整理）：\n" + "\n".join(fact_lines(result))
    return {"model": model, "prompt_version": PROMPT_VERSION,
            "system": SYSTEM_PROMPT + (EN_RULE if lang == "en" else "") + TOOL_INSTRUCTION.format(name=TOOL_NAME), "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交解释与建议", "input_schema": TOOL_SCHEMA}}


PLACE = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")
# ADR-0212 F9-4：数量改白名单。汉字数字一律算数量，只放过下面这些不表达数量的固定说法（与序数“第一阶、第二层”）
_ZH_DIGIT = r"[零〇一二两三四五六七八九十百千万亿半壹贰叁肆伍陆柒捌玖拾佰仟]"
_ZH_OK = re.compile(r"这一点|一致|一般|一定|一起|一下|一些|一旦|一直|一并|一律|一样|一方面|一体|一侧|一端|一处|一项|一次|一种|一个|一条|一步|"
                    r"一部分|一类|前几阶|进一步|同一|唯一|统一|单一|逐一|之一|另一|万一|十分|两者|两端|两侧|两项|千万|三维|二维|半径|半圆|"
                    r"零件|零部件|四面体|六面体|五面体|三角形|四边形|十字|万向|三通|"
                    r"[一二]阶单元|[一二]次单元|[一二]阶四面体|[一二]次四面体|高阶|低阶|"
                    rf"(?<!前)(?<!后){_ZH_DIGIT}阶(?=(?:固有)?(?:频率|模态|振型))|"
                    rf"第{_ZH_DIGIT}+(?:阶|层|项|步|种|条|类|主应力|组|个分析步)")
_ZH_QTY = re.compile(_ZH_DIGIT + r"|百分|分之|倍|几(?!乎|何)|若干|成以上|成左右")
_EN_WORDS = (r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
             r"eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?|"
             r"half|halves|twice|thrice|double|triple|quadruple|quarters?|percent|per cent|percentage|dozens?|\w+fold|tenfold")
_EN_OK = re.compile(r"\bone of\b|\bno one\b|\bone another\b|\beach one\b|\bany one\b|\bthis one\b|\bdouble[- ]check(?:ed|ing)?\b"
                    r"|\bone[- ]sided\b|\bhalf[- ]space\b", re.IGNORECASE)
_EN_NUM = re.compile(rf"\b(?:{_EN_WORDS})\b", re.IGNORECASE)
_CN_NUM = _ZH_QTY                                   # 旧名，书第 45 章例子引用过
# 判定合格与否是人的事（F9-4 白名单补全）：说“合格”“满足要求”“安全”“强度足够”“可以投产 / 出图”“没有问题”“可作设计依据”都退回；
# 下结论的判别：疑问、条件、交给人判断、禁止语气（不应 / 不宜 / 不能）、“之前 / 以前”的句子不是在下结论
ACCEPT = re.compile(r"合格|满足.{0,6}要求|符合.{0,6}(?:要求|标准|规范)|安全可靠|安全(?!系数|裕度|角度)的?|(?:强度|刚度|承载力?)(?:是)?(?:足够|充足|充分)|"
                    r"足够(?:安全|可靠|结实|牢固)|没有问题|没问题|无问题|可以投入|投入(?:生产|使用)|投产|可以使用|可以放心|可放心|出图|"
                    r"直接(?:按|采用|使用|用于)|(?:可以|可|能)(?:作为|作|当作|当)设计依据|可以接受|"
                    r"approved|acceptable|\bsafe\b|meets? the requirements?|complies|compliant|(?:is|are) adequate|sufficient(?:ly)? (?:strong|stiff)|"
                    r"no problem|\bok\b for|ready for (?:production|use|manufactur)|fit for (?:purpose|use)|good to go|"
                    r"can be used (?:as|for) (?:a |the )?design|release (?:it )?(?:for|to) production", re.IGNORECASE)
ACCEPT_OK = re.compile(r"合格判定|判定合格|是否合格|合格与否")
TRUSTED = re.compile(r"(已收敛|收敛良好|结果(?:是)?(?:可信|可靠|准确|精确|稳定)的?|足够细|足够密|网格足够|"
                     r"可信度(?:核查)?(?:已|均|全部)?通过|核查(?:均|全部)?通过|converged|reliable|"
                     r"(?:results?|values?|stress(?:es)?|displacements?) (?:is|are) (?:accurate|precise|stable|valid)|"
                     r"fine enough|trustworthy|credible|"
                     r"(?:all |every )?(?:the )?(?:trust )?checks? (?:have |has |all )?passed)", re.IGNORECASE)
# “是否在下结论”：疑问、条件、交给人判断、禁止语气、时间在前
_NOT_CONCLUDING = re.compile(r"是否|能否|若|如果|假如|一旦|之前|以前|直到|待|不应|不宜|不能|不得|不要|不可|无法|尚不|由.{0,8}(?:判断|判定|决定|确定|核对|审核)|"
                             r"须.{0,6}(?:人|审核|工程师)|请.{0,6}(?:审核|工程师|核对)|\bwhether\b|\bif\b|\bunless\b|\bbefore\b|\buntil\b|"
                             r"should not|must not|cannot|can't|do not|don't|not be|reviewer|engineer", re.IGNORECASE)


# 说某项核查“没通过”。问渠 CAD 0.3.6 细则 B4（《有限元》书第 49 章线索第 42 条第 1 款）：原来只拦“把没通过说成通过”，
# 不拦反方向（“反力平衡核查未通过”而实际通过，照样放行）
NOT_PASSED = re.compile(r"(未通过|没有通过|没通过|不通过|未能通过|did not pass|didn't pass|not passed|has not passed|have not passed|failed)",
                        re.IGNORECASE)
_COND = re.compile(r"若|如果|一旦|假如|是否|能否|\bif\b|\bunless\b|\bwhether\b|\bshould\b", re.IGNORECASE)
_CHECK_WORD = re.compile(r"核查|可信度|收敛|校核|\bchecks?\b|\bconverg", re.IGNORECASE)
_HEDGE = re.compile(r"不|未|没有|无法|不能|尚未|若|如果|一旦|直到|待|before|until|unless|not|cannot", re.IGNORECASE)
_HEDGE_AFTER = re.compile(r"^\s*(之前|以前|前|为止|之后|以后|后)")  # “核查通过后再……”是时间条件（12-10 录制里的误退）
_CLAUSE = re.compile(r"[，。；;,.!?！？\n]")


def _item_words(name: str) -> list[str]:
    """核查项在文字里可能的叫法：“网格收敛（最大位移）”→ 最大位移 / 位移；英文报告再加英文叫法（max displacement / displacement）"""
    from assist import i18n

    out = [name]
    m = re.match(r"网格收敛（(.+)）", name)
    if m:
        w = m.group(1)
        out = [w, w.removeprefix("最大")]
    en = i18n.t(name)
    m = re.match(r"Mesh convergence \((.+)\)", en)
    out += [m.group(1), m.group(1).removeprefix("max ")] if m else [en, en.lower()]
    return out + [w.replace(" ", "-") for w in out if " " in w]     # “reaction-balance check passed”（12-13 英文录制里查出的误判）


def _context(result: dict) -> tuple[list[str], list[str], list[str]]:
    """（分析步、组合、工况的 id——是名字不是数值；通过的核查项叫法；没通过的核查项叫法）"""
    d = result.get("data") or {}
    ids, ok, bad = [], [], []
    for st in d.get("steps") or []:
        ids += [str(st.get("id", "")), str(st.get("combination") or "")]
        for it in (st.get("trust") or {}).get("items") or []:
            (ok if it.get("verdict") == "pass" else bad).extend(_item_words(it.get("name", "")))
    conv = [it.get("verdict") for st in d.get("steps") or [] for it in (st.get("trust") or {}).get("items") or []
            if it.get("name", "").startswith("网格收敛")]
    if conv and all(v == "pass" for v in conv):          # 网格收敛各项都通过：说“网格收敛核查都通过”是实话（11-17 英文录制里查出的误判）
        ok += ["网格收敛", "mesh convergence", "mesh-convergence", "Mesh convergence", "Mesh-convergence"]
    setup = result.get("setup") or {}
    ids += [str(x.get("id", "")) for x in (setup.get("load_cases") or []) + (setup.get("combinations") or [])]
    return [x for x in ids if x], ok, bad


def check_text(text: str, facts_: dict, all_pass: bool, result: dict | None = None) -> str | None:
    """一段 AI 文字不合规的原因；合规返回 None。
    分析步、组合、工况的 id（如 s1、s_combo1）是名字，不算数字；说某一项“核查通过”而那一项确实通过、或在否定 / 条件句里
    （“不能视为已收敛”“在核查通过之前不使用”）都不算违规——这两条是真实 LLM 录制里查出的误判（11-16）"""
    if not isinstance(text, str) or not text.strip():
        return "空段落"
    for k in PLACE.findall(text):
        if k not in facts_:
            return f"占位符 {{{{{k}}}}} 不在事实清单里"
    bare = PLACE.sub("", text)
    ids, ok_words, bad_words = _context(result or {})
    named = bare
    for x in sorted(ids, key=len, reverse=True):
        named = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(x)}(?![A-Za-z0-9_])", "", named)
    if re.search(r"[0-9０-９]", named):
        return "文字里有数字（数值必须用占位符）"
    m = _ZH_QTY.search(_ZH_OK.sub("", bare))
    if m:
        return f"文字里有汉字写的数量（“{m.group(0)}”）：数值必须用占位符"
    m = _EN_NUM.search(_EN_OK.sub("", bare))
    if m:
        return f"文字里有英文单词写的数量（“{m.group(0)}”）：数值必须用占位符"
    if "{" in bare or "}" in bare:
        return "占位符格式不对"
    for clause in _CLAUSE.split(ACCEPT_OK.sub("", bare)):
        m = ACCEPT.search(clause)
        if m and not _NOT_CONCLUDING.search(clause):
            return f"做了合格判定（“{m.group(0)}”）：AI 不判定合格"
    if not all_pass:
        for clause in _CLAUSE.split(bare):
            m = TRUSTED.search(clause)
            if not m or _HEDGE.search(clause[:m.start()]) or _HEDGE_AFTER.search(clause[m.end():]):
                continue
            if any(w in clause for w in ok_words) and not any(w in clause for w in bad_words):
                continue
            return f"可信度核查没有全部通过，却说“{m.group(0)}”"
    for clause in _CLAUSE.split(bare):
        m = NOT_PASSED.search(clause)
        if not m or _COND.search(clause[:m.start()]):
            continue
        named_ok = [w for w in ok_words if w and w in clause]
        if named_ok and not any(w in clause for w in bad_words if w):
            return f"核查“{named_ok[0]}”实际通过，却说“{m.group(0)}”"
        if all_pass and not named_ok and _CHECK_WORD.search(clause):
            return f"可信度核查全部通过，却说“{m.group(0)}”"
    return None


def _as_list(v: Any) -> list:
    """数组字段：模型偶尔把数组写成一整个 JSON 字符串（2026-12-09 录制里见过，原来被逐字拆成“空段落”）——解析回数组；解析不了当一段"""
    if v is None:
        return []
    if isinstance(v, list):
        return v
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("["):
            try:
                got, _end = json.JSONDecoder().raw_decode(s)
                if isinstance(got, list):
                    return got
            except ValueError:
                pass
        return [v]
    return [v]


def verify_explanation(tool_input: Any, result: dict, lang: str = "zh") -> dict:
    """核对 AI 的解释：逐段核对，不合规的整段退回；结构化断言判真才收（F9-5）；保留下来的每句标“已核对 / 须核对”（F9-6）。
    返回 {"paragraphs", "suggestions", "claims", "marks", "rejected"}；marks = {"paragraphs": [[{sentence, mark, why}…]…], "suggestions": …}"""
    from assist import fea_claims as K

    fx = facts(result)
    all_pass = result["data"].get("trust_verdict") == "pass"
    summ = K.summary(result)
    out: dict[str, Any] = {"paragraphs": [], "suggestions": [], "claims": [], "rejected": [],
                           "marks": {"paragraphs": [], "suggestions": []}}
    if not isinstance(tool_input, dict):
        out["rejected"].append({"part": "全部", "reason": "AI 的输出不是一个对象"})
        return out
    for part in ("paragraphs", "suggestions"):
        for i, t in enumerate(_as_list(tool_input.get(part))):
            name = f"{'解释' if part == 'paragraphs' else '建议'}第 {i + 1} 段"
            why = check_text(t, fx, all_pass, result)
            rows = [] if why else K.audit(str(t)[:1500], summ)
            why = why or K.bad(rows)
            if why:
                out["rejected"].append({"part": name, "reason": why})
            else:
                out[part].append(str(t)[:1500])
                out["marks"][part].append([{"sentence": r["sentence"], "mark": r["mark"], "why": r["why"]} for r in rows])
    for i, c in enumerate(_as_list(tool_input.get("claims"))):
        ok, text = K.assert_claim(c, fx, lang)
        if ok:
            out["claims"].append(text)
        else:
            out["rejected"].append({"part": f"断言第 {i + 1} 条", "reason": text})
    return out


def mark_text(m: dict, lang: str = "zh") -> str:
    """句末的标记：〔已核对〕或〔须核对：位置、推测〕（F9-6）"""
    from assist import i18n

    if m["mark"] == "已核对":
        return i18n.t("〔已核对〕", lang)
    sep = ", " if lang == "en" else "、"
    return i18n.t("〔须核对：{}〕", lang).replace("{}", sep.join(i18n.t(w, lang) for w in m.get("why") or []))


REPAIR_NOTE = {"zh": ("\n\n——\n你上一次提交的（JSON）：\n{prev}\n\n程序核对时退回了下面几段（理由附后）：\n{why}\n\n"
                      "请按理由改写这几段：数值一律用占位符、不写任何数量词；核查结论照事实清单写，没通过的不说通过；"
                      "不下合格与否的判断；断言的键原样出自事实清单。没被退回的照旧保留。重新提交完整的解释与建议。"),
               "en": ("\n\n——\nYour previous submission (JSON):\n{prev}\n\nThe program rejected these parts (reasons attached):\n{why}\n\n"
                      "Rewrite them following the reasons: every number as a placeholder and no number words; state each check exactly as the "
                      "fact list does, never call a failed check passed or converged; no pass/fail or compliance judgement; claim keys copied "
                      "exactly from the fact list. Keep everything that was not rejected. Submit the complete explanation and suggestions again.")}


def repair_request(request: dict, prev: Any, rejected: list[dict], lang: str = "zh") -> dict:
    """第二次请求：原样的系统提示与事实，后面附上一次的输出和退回理由（F9b 第九节 2）"""
    why = "\n".join(f"- {r['part']}：{r['reason']}" for r in rejected)
    return {**request, "user": request["user"] + REPAIR_NOTE[lang].format(prev=json.dumps(prev, ensure_ascii=False, sort_keys=True), why=why)}


def explain(result: dict, client, *, model: str = DEFAULT_MODEL, lang: str = "zh") -> dict:
    request = build_request(result, model=model, lang=lang)
    resp = client.complete(request)
    out = verify_explanation(resp.get("tool_input"), result, lang)
    if resp.get("invalid_json"):                         # 工具参数不是合法 JSON：整份退回，带原文让模型重写
        out["rejected"].insert(0, {"part": "全部", "reason": f"输出不是合法的 JSON（{resp['invalid_json'][:200]}）"})
    first = out["rejected"]
    if first:                                            # 退回的段落带着理由让模型改一次；第二次还不过照旧退回、不给用户看
        resp2 = client.complete(repair_request(request, resp.get("invalid_json") or resp.get("tool_input"), first, lang))
        out = verify_explanation(resp2.get("tool_input"), result, lang)
        if resp2.get("invalid_json"):
            out["rejected"].insert(0, {"part": "全部", "reason": "改过一次的输出仍不是合法的 JSON"})
        resp = {**resp2, "simulated": resp.get("simulated") or resp2.get("simulated"), "first_id": resp.get("id", "")}
    out["first_rejected"] = first
    out["repaired"] = bool(first)
    model = resp.get("model") or model                   # 网关换了另一家时，报告写实际回答的模型（ADR-0096 第 2 步）
    out.update(lang=lang, model=model, response_id=resp.get("id", ""), prompt_version=PROMPT_VERSION, simulated=bool(resp.get("simulated")))
    return out


class FakeClient:
    def __init__(self, tool_input: dict):
        self.tool_input = tool_input

    def complete(self, request: dict) -> dict:
        return {"id": "fake", "tool_input": copy.deepcopy(self.tool_input), "simulated": True}


# ---------------------------------------------------------------- 审核清单


def checklist(study: dict, result: dict) -> list[dict]:
    """每项：项目、程序核查结论（通过 / 不通过 / 未知 / 须人工判断）、依据。参考 NAFEMS 有限元质量管理做法列项"""
    from analysis.common import materials

    d = result["data"]
    statics = [s for s in d.get("steps") or [] if s["type"] == "static"]
    rows = []

    def row(item, verdict, basis, fix=None):
        """没有判“通过”的行必须给改法（F9-9，tests/test_fea_fix_text.py 静态检查）"""
        rows.append({"item": item, "verdict": verdict, "basis": basis, **({"fix": fix} if fix and verdict != "通过" else {})})

    row("几何与简化", "须人工判断", "按 STEP 原样划分网格，程序没有删除圆角、孔、倒角；STEP 与图纸是否一致、是否做过简化，由人核对")
    srcs = [bool((materials._table().get(b.get("material", "")) or {}).get("sources") or b.get("hyperelastic") or b.get("orthotropic") or b.get("layup"))
            for b in study["bodies"]]
    typed = [b["id"] for b in study["bodies"] if any(b.get(k) for k in ("hyperelastic", "creep", "isochronous", "orthotropic", "layup"))]
    if typed:
        row("橡胶、蠕变、长期模量、各向异性材料的参数", "须人工判断", f"实体 {'、'.join(typed)} 的参数由人填写或由试验数据拟合，出处写在“零件与材料”表里，由人核对")
    row("材料", "通过" if all(srcs) else "未知", "各实体的材料都在材料库里、带标准或手册出处" if all(srcs) else "有实体的材料没有出处",
        "换成材料库里带出处的材料，或在材料库里补上标准、手册出处")
    row("支承（是否过约束、是否符合实际安装）", "须人工判断",
        "程序只核对反力平衡；固定面是否过约束、与实际安装是否相符，由人判断")
    basis = (study.get("provenance") or {}).get("basis") or []
    load_ok = all(any(b["target"] == f"/loads/{i}" and b.get("source") in ("statement", "human") for b in basis)
                  for i in range(len(study.get("loads") or [])))
    if not study.get("provenance"):
        row("载荷来源", "须人工判断", "算例没有记依据（人工建的算例），载荷出处由人核对")
    else:
        row("载荷来源", "通过" if load_ok else "须人工判断",
            "每个载荷都有原话引用或人工依据" if load_ok else "有载荷没有原话或人工依据",
            "为该载荷在算例依据里补上原话引用或人工依据")
    row("单位", "通过", "程序内部一律用标准单位（mm、N、MPa、N·m），字段名带单位，单位换算只在入口做")
    for s in statics:
        tr = s.get("trust") or {}
        for it in tr.get("items") or []:
            if it["name"].startswith(("网格收敛", "网格质量", "反力平衡", "载荷加完", "最大应力的位置")):
                row(f"{it['name']}（{s['id']}）", VERDICT.get(it["verdict"]), it["text"], it.get("fix"))
        singular = any("奇异" in (it.get("text") or "") and it["verdict"] != "pass" for it in tr.get("items") or [])
        row(f"奇异点处理（{s['id']}）", "须人工判断" if singular else "通过",
            "疑似奇异点：该处应力不能直接作设计依据，须人判断是改几何（加圆角）、换评定方法还是避开该处"
            if singular else "最大应力处没有发现随网格加密而增大的趋势",
            "把该处倒圆后重算，或改用离开奇异点的应力、热点应力等评定方法")
    row("与手算或经验对照", "须人工判断", "由审核人用手算（材料力学公式）或类似零件的经验对照主要结果")
    if (study.get("provenance") or {}).get("drafted_by") == "ai":
        pv = study["provenance"]
        row("AI 起草的算例", "通过" if pv.get("confirmed_by_human") and pv.get("confirmed_by") else "不通过",
            "AI 起草，已由工程师确认" if pv.get("confirmed_by") else "AI 起草，没有确认人",
            "由工程师逐项核对 AI 起草的算例并签名确认（assist.fea confirm），再算一次")
    return rows


# ---------------------------------------------------------------- 图


def _plot_cycles(d: list[dict], path: Path) -> bool:
    """最危险点的循环分布（细则-F25）：每档应力幅值每遍的次数（对数）、占总损伤的比例"""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return False
    x = [b["sigma_a_mpa"] for b in d]
    w = max(x) / 24 * 0.85
    fig, (left, right) = plt.subplots(1, 2, figsize=(6.4, 2.9), dpi=150)
    left.bar(x, [b["cycles"] for b in d], width=w, color="#2a78d6")
    left.set_yscale("log")
    left.set_ylabel("cycles per repeat")
    right.bar(x, [100 * b["damage_share"] for b in d], width=w, color="#2a78d6")
    right.set_ylabel("share of damage (%)")
    for ax in (left, right):
        ax.set_xlim(0, max(x) + w)
        ax.set_xlabel("elastic stress amplitude (MPa)")
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="#e5e4e0", linewidth=0.6)
        ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True


def _plot(surface: dict, field: str, label: str, path: Path, mark: list | None = None) -> bool:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    except ImportError:
        return False
    P = np.asarray(surface["positions"], float)
    T = np.asarray(surface["triangles"], int)
    v = np.asarray(surface[field], float)
    if v.ndim == 2:                                   # 位移是矢量：画大小
        v = np.linalg.norm(v, axis=1)
    if not len(T):
        return False
    tv = v[T].mean(axis=1)
    fig = plt.figure(figsize=(6.4, 4.8), dpi=150)
    ax = fig.add_subplot(111, projection="3d")
    norm = matplotlib.colors.Normalize(vmin=float(v.min()), vmax=float(v.max()))
    cmap = matplotlib.colormaps["jet"]
    pc = Poly3DCollection(P[T], facecolors=cmap(norm(tv)), edgecolors="none", linewidths=0)
    ax.add_collection3d(pc)
    lo, hi = P.min(axis=0), P.max(axis=0)
    c, r = (lo + hi) / 2, float((hi - lo).max()) / 2 or 1.0
    ax.set_xlim(c[0] - r, c[0] + r)
    ax.set_ylim(c[1] - r, c[1] + r)
    ax.set_zlim(c[2] - r, c[2] + r)
    ax.set_box_aspect((1, 1, 1))
    ax.view_init(elev=25, azim=-60)
    ax.set_xlabel("x (mm)")
    ax.set_ylabel("y (mm)")
    ax.set_zlabel("z (mm)")
    if mark is not None:
        ax.scatter([mark[0]], [mark[1]], [mark[2]], marker="x", s=80, c="k", depthshade=False)
        ax.text(mark[0], mark[1], mark[2], "  max", color="k")
    sm = matplotlib.cm.ScalarMappable(norm=norm, cmap=cmap)
    fig.colorbar(sm, ax=ax, shrink=0.7, label=label)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True


# ---------------------------------------------------------------- Word


def _resolve(p: str, base: Path) -> Path:
    q = Path(p)
    return q if q.is_absolute() else (base / q)


def build(study: dict, result: dict, out: Path, *, number: str | None = None, revision: str = "草稿",
          reason: str = "首次出稿", explanation: dict | None = None, base_dir: Path | None = None,
          study_path: Path | None = None, today: date | None = None, lang: str = "zh",
          design: dict | None = None, topology: dict | None = None) -> dict:
    """出 Word 报告（与出处账、改版记录）。返回 {"docx", "ledger", "record"}。
    design：同一份算例的设计研究 {"research": fea-design/1, "result": 结果}（细则-F17），多出一节“设计方案比较”；只写真算的数。
    topology：这个零件是拓扑优化得来的 {"spec": fea-topology/1, "data": 只含这一个方案的结果, "limitations"}（细则-F21），多出一节“拓扑优化的来历”。
    lang = "en" 出英文报告（ADR-0096 第 3 步）：程序写的文字翻成英文，用户写的话与文献出处原样；数字与结果指纹与中文版完全相同"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    from analysis.common import materials
    from assist import i18n

    if lang not in i18n.LANGS:
        raise ValueError(f"报告语言只能是 {i18n.LANGS}")

    def F(x):
        return i18n.final(x, lang)

    if result.get("status") != "ok":
        raise ValueError("结果不是算成的（status ≠ ok），不出报告：" + "；".join(result.get("messages") or []))
    if fingerprint(result.get("setup")) != fingerprint(study):
        raise ValueError("结果文件不是用这份算例算的（算例与结果里的设置不一致）")
    if design and fingerprint(design["research"]["study"]) != fingerprint(study):
        raise ValueError("设计方案比较不是在这份算例上做的")
    if topology and fingerprint(topology["data"]["designs"][0].get("study")) != fingerprint(study):
        raise ValueError("拓扑优化得到的不是这份算例里的零件")
    base = base_dir or Path.cwd()
    out = Path(out)
    today = today or datetime.now(UTC).date()

    # 改版记录（报告旁的 *.record.json）：同一版次重出就替换那一条
    out.parent.mkdir(parents=True, exist_ok=True)
    rec_path = out.with_suffix(".record.json")
    record = json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.is_file() else {"history": []}
    record["number"] = number or record.get("number") or "未编号（由质量体系分配）"
    files = {"study": sha256_file(study_path) if study_path else fingerprint(study)}
    for i, b in enumerate(study["bodies"]):
        sp = _resolve(b["step_path"], base)
        if not sp.is_file() and study_path:
            sp = _resolve(b["step_path"], Path(study_path).parent)
        files[f"step{i}"] = sha256_file(sp)
    files["result"] = fingerprint(result["data"])
    entry = {"revision": revision, "date": today.isoformat(), "reason": reason, "result_fingerprint": files["result"],
             "study_sha256": files["study"], "key_values": key_values(result), "tolerance_rel": RECHECK_REL_TOL,
             "solver": solver_names(result)}
    record["history"] = [h for h in record["history"] if h["revision"] != revision] + [entry]
    rec_path.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    mats = {}
    for b in study["bodies"]:
        m = materials._table().get(b.get("material", ""))
        if m:
            mats[m["id"]] = m
    env = {"code": code_version(), "gmsh": gmsh_version(), "solver": f"{result.get('solver', {}).get('name', '')} "
                                                                     f"{result.get('solver', {}).get('version', '未知')}",
           "module": f"fea {result.get('module_version', '')}"}
    lib = library_sources(study)
    L = Ledger({"study": study, "result": result, "materials": {"materials": mats}, "record": record,
                "files": files, "env": env, "library": lib, "explain": explanation or {}, "design": design or {}, "topology": topology or {}}, lang)
    fx = facts(result)

    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "Noto Sans CJK SC"
    st.font.size = Pt(10)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")
    for s in doc.sections:
        s.left_margin = s.right_margin = Cm(2)
        hp = s.header.paragraphs[0]
        rev_ptr = f"/history/{len(record['history']) - 1}/revision"
        hp.text = F(f"{DRAFT_MARK}　报告编号 {L.txt('record', '/number', True)}　版次 {L.txt('record', rev_ptr, True)}")
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    def h(text, lvl=1):
        out = F(text)
        if lang == "en" and lvl == 1 and re.match(r"^\d+\. ", out):
            L.label(out)                                       # 英文章节号（中文是“一、二、”）
        doc.add_heading(out, level=lvl)

    def p(text, style=None):
        return doc.add_paragraph(F(text), style=style) if style else doc.add_paragraph(F(text))

    def table(head, rows, widths=None):
        t = doc.add_table(rows=1, cols=len(head))
        t.style = "Table Grid"
        for c, x in zip(t.rows[0].cells, head, strict=True):
            c.text = F(x)
            for r in c.paragraphs[0].runs:
                r.bold = True
        for row in rows:
            cells = t.add_row().cells
            for c, x in zip(cells, row, strict=True):
                c.text = F(x)
        return t

    doc.add_heading(F(f"有限元分析报告：{L.txt('study', '/name')}"), 0)
    last = len(record["history"]) - 1
    table(["项目", "内容"], [
        ["报告编号", L.txt("record", "/number", True)],
        ["版次", L.txt("record", f"/history/{last}/revision", True)],
        ["出稿日期", L.txt("record", f"/history/{last}/date")],
        ["状态", DRAFT_MARK],
        ["编制（签字 / 日期）", ""], ["审核（签字 / 日期）", ""], ["批准（签字 / 日期）", ""],
    ])
    p("编制、审核、批准三栏由人签字，程序不代签。")

    # 一、结论摘要
    h("一、结论摘要")
    d = result["data"]
    p(f"整体可信度结论：{VERDICT.get(d.get('trust_verdict'))}。本报告不作合格判定，由审核人按审核清单判断。")
    for i, s in enumerate(d.get("steps") or []):
        b = f"/data/steps/{i}"
        if s["type"] == "static" and "vm_max_mpa" not in s:      # 大变形没加完（细则-F15 决定 4）：没有应力
            p(f"分析步 {L.txt('result', b + '/id')}，静力（大变形）：只加到全部载荷的 {L.num('result', b + '/nonlinear/load_fraction_reached')}（比值），"
              f"没有给应力；可信度 {VERDICT.get(s['trust']['verdict'])}。")
        elif s["type"] == "collapse":
            what = (f"压溃载荷 {L.num('result', b + '/collapse_factor', '倍')}" if s.get("collapse_factor") is not None else
                    f"加载到 {L.num('result', b + '/collapse_above', '倍')} 仍没有失稳" if s.get("collapse_above") is not None else "没有得出结论")
            p(f"带初始缺陷的压溃（分析步 {L.txt('result', b + '/id')}；倍数是对工作载荷说的）：{what}；"
              f"可信度 {VERDICT.get(s['trust']['verdict'])}。")
        elif s["type"] == "fracture":
            more = f"；载荷还能放大 {L.num('result', b + '/load_margin', '倍')}" if s.get("load_margin") is not None else ""
            p(f"断裂（分析步 {L.txt('result', b + '/id')}，裂纹 {L.txt('result', b + '/crack/id')}）：最大应力强度因子 "
              f"{L.num('result', b + '/k_max_mpa_sqrt_m', 'MPa·√m')}{more}；可信度 {VERDICT.get(s['trust']['verdict'])}。")
        elif s["type"] == "drop":
            p(f"跌落（分析步 {L.txt('result', b + '/id')}）：以 {L.num('result', b + '/impact_speed_m_s', 'm/s')} 撞上不变形的地面，最大撞击力 {L.num('result', b + '/force_max_n', 'N')}，"
              f"最大减速度是重力加速度的 {L.num('result', b + '/deceleration_max_g', '倍')}，最大应力 {L.num('result', b + '/vm_max_mpa', 'MPa')}；可信度 {VERDICT.get(s['trust']['verdict'])}。")
        elif s["type"] == "rotor":
            ex = [k for k, c in enumerate(s["criticals"]) if c["excited"] and c["in_range"]]
            what = "、".join(L.num("result", f"{b}/criticals/{k}/rpm", "rpm") for k in ex)
            top, v = L.num("result", b + "/max_speed_rpm", "rpm"), VERDICT.get(s["trust"]["verdict"])
            if ex:
                p(f"转子动力学（分析步 {L.txt('result', b + '/id')}）：最高算到 {top}，会被不平衡量激起来的临界转速为 {what}；可信度 {v}。")
            else:
                p(f"转子动力学（分析步 {L.txt('result', b + '/id')}）：最高算到 {top}，没有会被不平衡量激起来的临界转速；可信度 {v}。")
        elif s["type"] == "crack_growth":
            what = f"约 {L.num('result', b + '/cycles', '次')}（要求 {L.num('result', b + '/cycles_required', '次')}）" if s.get("cycles") is not None else ""
            p(f"裂纹扩展（分析步 {L.txt('result', b + '/id')}，裂纹 {L.txt('result', b + '/crack/id')}）：{what}{L.txt('result', b + '/end_text', True)}；"
              f"可信度 {VERDICT.get(s['trust']['verdict'])}。")
        elif s["type"] == "static":
            comb = f"（按组合 {L.txt('result', b + '/combination')}）" if s.get("combination") else ""
            if s.get("stage"):
                comb = f"（分步加载第 {L.num('result', b + '/stage/index')} 步：{L.txt('result', b + '/stage/name')}）"
            p(f"分析步 {L.txt('result', b + '/id')}，静力{comb}：最大 von Mises 应力 {L.num('result', b + '/vm_max_mpa', 'MPa')}"
              f"（位置 {L.vec('result', b + '/vm_max_at', 'mm')}），最大位移 {L.num('result', b + '/u_max_mm', 'mm')}；"
              f"可信度 {VERDICT.get(s['trust']['verdict'])}。")
            if s.get("safety_factor") is not None:
                sf, kind_ = L.num("result", b + "/safety_factor"), L.txt("result", b + "/strength_kind", True)
                p(f"安全系数 {sf}（按{kind_} {L.num('result', b + '/strength_mpa', 'MPa')}）。" if "strength_mpa" in s
                  else f"安全系数 {sf}（按{kind_}）。")
            elif s.get("safety_factor_withheld"):
                p(f"安全系数：不给。原因：{L.txt('result', b + '/safety_factor_withheld', True)}")
        elif s["type"] == "modal":
            fr = "；".join(f"第 {L.num('result', f'{b}/freqs/{j}/mode')} 阶 {L.num('result', f'{b}/freqs/{j}/hz', 'Hz')}"
                          f"（{L.num('result', f'{b}/freqs/{j}/rpm', 'rpm')}）" for j in range(len(s.get("freqs") or [])))
            p(f"分析步 {L.txt('result', b + '/id')}，模态：{fr}。")
        elif s["type"] in DYN:                               # 细则-F13 PR ⑥：动力学各步的最大值
            keys = DYN[s["type"]]
            got = [f"{nm} {L.num('result', f'{b}/{k}', u)}" for k, nm, u in keys if _dig(s, k) is not None]
            p(f"分析步 {L.txt('result', b + '/id')}，{_dyn_name(s)}：" + "，".join(got) + f"；可信度 {VERDICT.get(s['trust']['verdict'])}。")

    slips = d.get("stage_slip") or []
    if slips:                                                # 细则-F24：接触在哪一步开始滑
        for i, r in enumerate(slips):
            at = {x["stage"]: f"“{L.txt('result', f'/data/stage_slip/{i}/stages/{k}/name')}”" for k, x in enumerate(r["stages"])}
            a, b = r["first_partial"], r["first_full"]
            say_ = (f"{at[a]}这一步开始有地方滑，" if a and a != b else "") + (f"到{at[b]}这一步整面滑动" if b else "没有整面滑动" if a else "每一步都没有滑")
            p(f"接触 {L.txt('result', f'/data/stage_slip/{i}/pair')}：{say_}。")
        table(["接触对", "步", "滑动占压着部分的比例", "开着的面积比例", "最大滑移（mm）", "法向合力（N）"], [
            [L.txt("result", f"/data/stage_slip/{i}/pair"), L.txt("result", f"/data/stage_slip/{i}/stages/{k}/name"),
             "全部脱开" if x["slide_share"] is None else L.num("result", f"/data/stage_slip/{i}/stages/{k}/slide_share"),
             *(L.num("result", f"/data/stage_slip/{i}/stages/{k}/{q}") for q in ("open_fraction", "max_slip_mm", "normal_force_n"))]
            for i, r in enumerate(slips) for k, x in enumerate(r["stages"])])

    # 二、算例
    h("二、算例")
    pv = study.get("provenance") or {}
    rows = []
    for i, bd in enumerate(study["bodies"]):
        m = mats.get(bd.get("material"))
        mid = bd.get("material")
        if m:
            src = "；".join(L.txt("materials", f"/materials/{_esc(mid)}/sources/{j}") for j in range(len(m.get("sources") or [])))
            mat = (f"{L.txt('materials', f'/materials/{_esc(mid)}/id')}（{L.txt('materials', f'/materials/{_esc(mid)}/name', True)}）；"
                   f"E = {L.num('materials', f'/materials/{_esc(mid)}/elastic_modulus_mpa', 'MPa')}，"
                   f"ν = {L.num('materials', f'/materials/{_esc(mid)}/poisson_ratio')}"
                   + (f"，屈服强度 {L.num('materials', f'/materials/{_esc(mid)}/yield_strength_mpa', 'MPa')}"
                      if "yield_strength_mpa" in m else ""))
        else:
            src, mat = "—", "未给"
        q = f"/bodies/{i}"                                     # 细则-F14：橡胶、蠕变、长期模量的参数写在算例里
        if bd.get("hyperelastic"):
            hy = bd["hyperelastic"]
            vals = [f"{nm} = {L.num('study', f'{q}/hyperelastic/{k}', 'MPa')}" for k, nm in (
                ("c10_mpa", L.label("C10")), ("c01_mpa", L.label("C01")), ("c20_mpa", L.label("C20")), ("c30_mpa", L.label("C30")),
                ("bulk_modulus_mpa", "体积模量")) if k in hy]
            vals += [f"μ = {L.num('study', f'{q}/hyperelastic/ogden/{j}/mu_mpa', 'MPa')}，α = {L.num('study', f'{q}/hyperelastic/ogden/{j}/alpha')}"
                     for j in range(len(hy.get("ogden") or []))]
            mat = f"{L.txt('study', q + '/hyperelastic/name')}：超弹性，{MODEL_ZH[hy['model']]}；" + "，".join(vals)
            src = L.txt("study", q + "/hyperelastic/source")
        for key in ("orthotropic", "layup"):                       # 细则-F15：各向异性、铺层
            if not bd.get(key):
                continue
            one = [(f"{q}/orthotropic/material", bd[key]["material"])] if key == "orthotropic" else \
                [(f"{q}/layup/materials/{_esc(k)}", m_) for k, m_ in bd[key]["materials"].items()]
            say_, src_ = [], []
            for ptr, m_ in one:
                if "library" in m_:
                    say_.append(L.txt("study", ptr + "/library") + "（各向异性材料库）")
                    k_ = next((k for k, v in ((result["data"].get("laminate") or {}).get("materials") or {}).items() if ptr.endswith("/" + _esc(k))), None)
                    src_.append(L.txt("result", f"/data/laminate/materials/{_esc(k_)}/source") if k_ else "各向异性材料库")
                else:
                    say_.append(L.txt("study", ptr + "/name") + "：" + "，".join(f"{L.label(nm)} = {L.num('study', f'{ptr}/{k}', u)}" for k, nm, u in (
                        ("e1_mpa", "E1", "MPa"), ("e2_mpa", "E2", "MPa"), ("nu12", "ν12", ""), ("g12_mpa", "G12", "MPa")) if k in m_))
                    src_.append(L.txt("study", ptr + "/source"))
            mat, src = ("各向异性，" if key == "orthotropic" else "铺层，") + "；".join(say_), "；".join(src_)
        if bd.get("creep"):
            c = q + "/creep"
            mat += (f"；蠕变 {LAW_ZH[bd['creep']['law']]}：A = {L.num('study', c + '/a')}，n = {L.num('study', c + '/n')}"
                    + (f"，m = {L.num('study', c + '/m')}" if "m" in bd["creep"] else "") + f"（应力 MPa、时间 h，{L.num('study', c + '/temperature_c', '℃')}）")
            src += "；" + L.txt("study", c + "/source")
        if bd.get("isochronous"):
            c = q + "/isochronous"
            mat += (f"；长期模量：受力 {L.num('study', c + '/life_h', 'h')}、{L.num('study', c + '/temperature_c', '℃')} 的等时应力—应变曲线，"
                    f"设计寿命 {L.num('study', c + '/design_life_h', 'h')}")
            src += "；" + L.txt("study", c + "/source")
        rows.append([L.txt("study", f"/bodies/{i}/id"), L.txt("study", f"/bodies/{i}/step_path"), mat, src or "—"])
    h("零件与材料", 2)
    table(["实体", "STEP 文件", "材料与性能", "材料数据出处"], rows)
    basis_txt = {"standard_min": "强度为标准的最小保证值", "typical": "强度为典型值（不是保证值，安全系数宜多留余量）"}
    for mid, m in mats.items():                      # 强度依据（细则-F6a：family、basis 见 ADR-0246）
        if m.get("basis") in basis_txt:
            p(f"{L.txt('materials', f'/materials/{_esc(mid)}/id')}：{basis_txt[m['basis']]}")
    if any((mats.get(bd.get("material")) or {}).get("family") == "polymer" and not bd.get("isochronous") for bd in study["bodies"]):
        p(materials.POLYMER_NOTE)

    def basis_of(target):
        for k, bb in enumerate(pv.get("basis") or []):
            if bb["target"] == target:
                q = f"“{L.txt('study', f'/provenance/basis/{k}/quote')}”" if bb.get("quote") else ""
                n = L.txt("study", f"/provenance/basis/{k}/note", True) if bb.get("note") else ""
                src_ = i18n.t(SOURCE_ZH.get(bb.get('source'), bb.get('source')), lang)
                return f"{src_}{(' ' if lang == 'en' and q else '')}{q}{(i18n.t('；', lang) + n) if n else ''}"
        return "—"

    def params(key, i, x):
        ptr = f"/{key}/{i}"
        out_ = []
        for k, unit in (("value_nm", "N·m"), ("value_mpa", "MPa"), ("delta_t_k", "K"), ("temperature_c", "℃")):
            if k in x:
                out_.append(L.num("study", f"{ptr}/{k}", unit))
        for k, unit in (("vector_n", "N"), ("force_n", "N"), ("vector_nm", "N·m"), ("acceleration_m_s2", "m/s²")):
            if k in x:
                out_.append(L.vec("study", f"{ptr}/{k}", unit))
        if x.get("source"):                              # 带入温度场：热分析结果文件（细则-F11）
            out_.append(i18n.t(f"来源 {L.txt('study', ptr + '/source')}", lang))
        if "axis" in x:
            out_.append(i18n.t(f"轴线过 {L.vec('study', ptr + '/axis/origin_mm', 'mm')}、方向 {L.vec('study', ptr + '/axis/dir')}", lang))
        if "dofs" in x:
            out_.append(i18n.t("限制 ", lang) + i18n.t("、", lang).join(
                i18n.t({"radial": "径向", "tangential": "切向", "axial": "轴向"}.get(t, t), lang) for t in x["dofs"]))
        if x.get("case"):
            out_.append(i18n.final(f"工况 {L.txt('study', ptr + '/case')}", lang))
        return i18n.t("；", lang).join(out_) or "—"

    for key, title in (("supports", "支承"), ("loads", "载荷")):
        h(title, 2)
        rows = []
        for i, x in enumerate(study.get(key) or []):
            faces = L.ints("study", f"/{key}/{i}/faces") if x.get("faces") else "—"
            rows.append([TYPE_ZH.get(x["type"], x["type"]), L.txt("study", f"/{key}/{i}/body"), faces, params(key, i, x),
                         basis_of(f"/{key}/{i}")])
        table(["类型", "实体", "面", "参数", "依据"], rows) if rows else p("无。")
    if study.get("reference_temperature_c") is not None:  # 细则-F11 决定 4
        p(f"无应力（参考）温度 {L.num('study', '/reference_temperature_c', '℃')}：温度载荷相对它算。")
    if study.get("connections"):
        h("连接", 2)
        def side(i, c, k):
            return f"{L.txt('study', f'/connections/{i}/{k}/body')} 面 {L.ints('study', f'/connections/{i}/{k}/faces')}"

        def bolt_spec(i, c):
            """细则-F11：螺栓连接的规格与预紧"""
            q = f"/connections/{i}"
            d = L.num("study", q + "/nominal_diameter_mm", "mm")
            cls = L.txt("study", q + "/property_class") if c.get("property_class") else None
            if c.get("preload_n"):
                f0 = L.num("study", q + "/preload_n", "N")
                return f"螺栓连接（d = {d}，{cls} 级，预紧力 {f0}）" if cls else f"螺栓连接（d = {d}，预紧力 {f0}）"
            t, k = L.num("study", q + "/tightening_torque_nm", "N·m"), L.num("study", q + "/torque_coefficient")
            return (f"螺栓连接（d = {d}，{cls} 级，拧紧力矩 {t}，扭矩系数 K = {k}）" if cls
                    else f"螺栓连接（d = {d}，拧紧力矩 {t}，扭矩系数 K = {k}）")
        rows = []
        for i, c in enumerate(study["connections"]):
            if c["type"] == "bolt":
                rows.append([bolt_spec(i, c), f"头部 {side(i, c, 'head')}", f"螺纹 {side(i, c, 'thread')}", basis_of(f"/connections/{i}")])
                continue
            rows.append([TYPE_ZH.get(c["type"], c["type"]) + (f"（{JOINT_ZH.get(c['kind'], c['kind'])}）" if c.get("kind") else ""),
                         side(i, c, "a"), side(i, c, "b") if c.get("b") else "接地",   # 细则-F4：弹簧、衬套、轴承、关节不写 b = 接地
                         basis_of(f"/connections/{i}")])
        table(["类型", "一侧", "另一侧", "依据"], rows)
    if study.get("load_cases"):
        h("工况与组合", 2)
        table(["工况", "名称", "类别"], [[L.txt("study", f"/load_cases/{i}/id"), L.txt("study", f"/load_cases/{i}/name") if c.get("name") else "—", c["kind"]]
                                     for i, c in enumerate(study["load_cases"])])
        table(["组合", "系数", "系数出处"], [
            [L.txt("study", f"/combinations/{i}/id"),
             "；".join(f"{k} × {L.num('study', f'/combinations/{i}/factors/{_esc(k)}')}" for k in c["factors"]),
             L.txt("study", f"/combinations/{i}/basis") if c.get("basis") else "—"] for i, c in enumerate(study.get("combinations") or [])])
    h("分析步", 2)
    table(["分析步", "类型", "说明"], [[L.txt("study", f"/steps/{i}/id"), TYPE_ZH.get(s["type"], s["type"]),
                                   (f"组合 {L.txt('study', f'/steps/{i}/combination')}" if s.get("combination") else "")
                                   + (f"前 {L.num('study', f'/steps/{i}/n_modes')} 阶" if "n_modes" in s else "")
                                   + (f"分 {len(s['stages'])} 步加载，见下表" if s.get("stages") else "")]
                                  for i, s in enumerate(study["steps"])])
    for i, s in enumerate(study["steps"]):
        if not s.get("stages"):
            continue
        h("分步加载", 2)
        p("同一套网格一步接一步算，后一步从前一步的接触状态和滑移接着算。系数是这一步结束时的总量；没写的工况已撤掉。"
          + ("螺栓在第一步之前拧到预紧力，之后锁定。" if any(c["type"] in ("bolt", "bolt_preload") for c in study.get("connections") or []) else ""))
        move = any(x["type"] == "displacement" for x in study.get("supports") or [])
        table(["步", "名称", "各工况的系数", *(["强制位移的系数"] if move else [])], [
            [str(k + 1), L.txt("study", f"/steps/{i}/stages/{k}/name") if x.get("name") else x["id"],
             "；".join(f"{c} × {L.num('study', f'/steps/{i}/stages/{k}/factors/{_esc(c)}')}" for c in x["factors"]) or "没有外载",
             *([L.num("study", f"/steps/{i}/stages/{k}/displacement_factor") if "displacement_factor" in x else "1"] if move else [])]
            for k, x in enumerate(s["stages"])])

    def fatigue_details(fa, fb):
        """变幅与应变寿命（细则-F25）：载荷块、寿命范围、循环分布、提醒"""
        h_ = (study.get("fatigue") or {}).get("history") or {}
        sb = "/fatigue/history"
        if h_.get("blocks"):
            p(f"载荷块，乘在工况 {L.txt('study', sb + '/case')} 上，系数是总量：")
            table(["级", "名称", "最大系数", "最小系数", "每遍次数"], [
                [str(k + 1), L.txt("study", f"{sb}/blocks/{k}/name") if x.get("name") else "—", *(L.num("study", f"{sb}/blocks/{k}/{q}") for q in ("max", "min", "cycles"))]
                for k, x in enumerate(h_["blocks"])])
        elif h_.get("channels"):
            p((f"逐点历程，来自 {L.txt('study', sb + '/source')}。" if h_.get("source") else "逐点历程。") + "各工况同步叠加：")
            table(["工况", "点数", "最大系数", "最小系数"], [[L.txt("study", f"{sb}/channels/{k}/case"), L.num("result", fb + "/history/points") if fa.get("history") else "—",
                                                       *(L.num("study", f"{sb}/channels/{k}/points/{x['points'].index(q(x['points']))}") for q in (max, min))]
                                                      for k, x in enumerate(h_["channels"])])
        if fa.get("loading") == "history" and fa.get("history"):
            tot = fa["history"].get("life_total_cycles")
            p(f"每遍 {L.num('result', fb + '/history/cycles_per_repeat')} 个循环（雨流计数，把历程当作首尾相接反复出现）；"
              f"整个寿命共 {L.num('result', fb + '/history/life_total_cycles') if tot is not None else '无限'} 个循环。")
        life = (fa.get("range") or {}).get("life")
        if life:
            lb, one = fb + "/range/life", "遍" if fa.get("loading") == "history" else "次"
            p(f"寿命按四种公认的做法各算一遍（单位：{one}）。结论按 Neuber 和所选的平均应力修正（{'SWT' if fa['range']['mean_stress'] == 'swt' else 'Morrow'}）；"
              "Glinka 能量法算出的局部应变较小、寿命较长，用来看范围：")
            cell = lambda k: L.num("result", f"{lb}/{k}") if life.get(k) is not None else "无限"
            table(["局部应力应变", "平均应力：Morrow", "平均应力：SWT"], [[n_, cell(f"{k}_morrow"), cell(f"{k}_swt")] for k, n_ in (("neuber", "Neuber（偏保守）"), ("glinka", "Glinka 能量法"))])
        if fa.get("distribution"):
            img = tmp / "fatigue-cycles.png"
            if _plot_cycles(fa["distribution"], img):
                doc.add_picture(str(img), width=Cm(14))
                p("图：最危险点每遍历程的循环分布——左：各档弹性应力幅值的次数（对数坐标）；右：各档占总损伤的比例")
        for k in range(len(fa.get("notes") or [])):
            p(L.txt("result", f"{fb}/notes/{k}", True))

    def mesh_notes(s, b):
        """网格怎么划的（细则-F5）：扫掠六面体 / 不能扫掠的原因、按壁厚细分、局部改直边、没细分的小圆角、坏单元位置"""
        for bid, sw in (s.get("sweep") or {}).items():
            pb = f"{b}/sweep/{_esc(bid)}"
            if sw.get("not_sweepable"):
                p(f"实体 {bid}：选了扫掠六面体，但不能扫掠，用了四面体。原因：{L.txt('result', pb + '/not_sweepable', True)}")
            else:
                p(f"实体 {bid}：扫掠六面体，沿 {L.vec('result', pb + '/direction')} 方向拉伸 {L.num('result', pb + '/length_mm', 'mm')}，"
                  f"分 {L.num('result', pb + '/layers')} 层。")
        q = s.get("mesh_quality") or {}
        qb = f"{b}/mesh_quality"
        if q.get("thin_wall"):
            p(f"按壁厚细分：最薄处约 {L.num('result', qb + '/thin_wall/min_mm', 'mm')}（{L.vec('result', qb + '/thin_wall/at_mm')}），"
              "那里的单元尺寸不超过壁厚的三倍。")
        if q.get("straightened"):
            p(f"升二阶后太扭曲、只把边改直的单元：{L.num('result', qb + '/straightened')} 个，其余单元保持曲边。")
            if q.get("straightened_at"):                    # 细则-F5b 决定 3：位置与界面“网格与坏单元”面板同一张单
                table(["只改直边的单元（形心，mm）"], [[L.vec("result", f"{qb}/straightened_at/{k}")]
                                               for k in range(min(5, len(q["straightened_at"])))])
        if q.get("remeshed"):                               # 细则-F14 决定 5
            p(f"第一次划的网格里有 {L.num('result', qb + '/remeshed/flat_elements')} 个压扁的单元（体积接近 0），已自动重划，这次用的网格里没有。")
        if q.get("coarse_face"):
            p(f"面 {L.num('result', qb + '/coarse_face/face')} 按曲率加密会让网格超限，没有细分：那里的应力只作参考。")
        if q.get("bad_elements"):
            table(["形状很差的单元（形心，mm）", "gamma", "离最大应力点（mm）"], [
                [L.vec("result", f"{qb}/bad_elements/{k}/at_mm"), L.num("result", f"{qb}/bad_elements/{k}/gamma"),
                 L.num("result", f"{qb}/bad_elements/{k}/to_vm_max_mm") if "to_vm_max_mm" in e else "—"]
                for k, e in enumerate(q["bad_elements"][:5])])

    # 三、网格与可信度核查
    def trust_table(s, b):
        table(["核查项", "结论", "原因", "改法"], [[L.txt("result", f"{b}/trust/items/{k}/name", True), VERDICT.get(it["verdict"]),
                                              L.txt("result", f"{b}/trust/items/{k}/text", True),
                                              L.txt("result", f"{b}/trust/items/{k}/fix", True) if it.get("fix") else "—"]
                                             for k, it in enumerate(s["trust"]["items"])])

    h("三、网格与可信度核查")
    for i, s in enumerate(d.get("steps") or []):
        b = f"/data/steps/{i}"
        if s["type"] == "static":
            h(f"分析步 {L.txt('result', b + '/id')}", 2)
            lv = s["trust"].get("levels") or []
            if lv:
                cols = [(k, t) for k, t in (("mesh_size_mm", "整体网格尺寸（mm）"), ("local_h_mm", "核查点局部尺寸（mm）"),
                                            ("elements", "单元数"), ("vm_checked_mpa", "核查点应力（MPa）"),
                                            ("vm_max_mpa", "最大应力（MPa）"), ("u_max_mm", "最大位移（mm）"))
                        if all(k in x for x in lv)]                # 实体与壳、梁（ADR-0095）各层记的项不同：有哪项列哪项
                table(["网格层"] + [t for _k, t in cols], [
                    [f"第{_cn(j)}层" if lang == "zh" else L.label(f"Level {j + 1}")] + [L.num("result", f"{b}/trust/levels/{j}/{k}") for k, _t in cols] for j in range(len(lv))])
            mesh_notes(s, b)
            table(["核查项", "结论", "原因", "改法"], [[L.txt("result", f"{b}/trust/items/{k}/name", True), VERDICT.get(it["verdict"]),
                                                  L.txt("result", f"{b}/trust/items/{k}/text", True),
                                                  L.txt("result", f"{b}/trust/items/{k}/fix", True) if it.get("fix") else "—"]
                                                 for k, it in enumerate(s["trust"]["items"])])
        elif s["type"] == "modal":
            h(f"分析步 {L.txt('result', b + '/id')}", 2)
            p(f"节点 {L.num('result', b + '/nodes')}，单元 {L.num('result', b + '/elements')}。")
            if (s.get("trust") or {}).get("items"):
                trust_table(s, b)
                for j, _n in enumerate(s["trust"].get("notes") or []):   # 支承写法、附加质量、接触冻结、没有陀螺效应
                    p(L.txt("result", f"{b}/trust/notes/{j}", True))
        elif s["type"] in DYN:
            h(f"分析步 {L.txt('result', b + '/id')}", 2)
            p(f"节点 {L.num('result', b + '/nodes')}，单元 {L.num('result', b + '/elements')}。")
            trust_table(s, b)

    def linear_table(s, b):
        """细则-F13 决定 5：应力线性化——每条线的薄膜、薄膜 + 弯曲、峰值（Tresca / von Mises 当量）与按所选分类的判定"""
        h(f"分析步 {L.txt('result', b + '/id')}：应力线性化", 2)
        rows, why = [], []
        for k, r in enumerate(s["linearized"]):
            c = f"{b}/linearized/{k}"
            if r.get("error"):
                rows.append([L.txt("result", c + "/id"), "—", "—", "—", "—", VERDICT["unknown"]])
                why.append((L.txt("result", c + "/id"), L.txt("result", c + "/error", True)))
                continue
            e = max((0, 1), key=lambda j, r=r: r["membrane_bending"][j]["tresca_mpa"])
            f = max((0, 1), key=lambda j, r=r: r["peak"][j]["tresca_mpa"])

            def two(ptr):
                return f"{L.num('result', ptr + '/tresca_mpa')} / {L.num('result', ptr + '/von_mises_mpa')}"
            rows.append([L.txt("result", c + "/id"), L.num("result", c + "/thickness_mm"), two(c + "/membrane"), two(f"{c}/membrane_bending/{e}"),
                         two(f"{c}/peak/{f}"), VERDICT.get(r["assessment"]["verdict"])])
            why.append((L.txt("result", c + "/id"), L.txt("result", c + "/assessment/text", True)))
            for j, _w in enumerate(r.get("warnings") or []):
                why.append((L.txt("result", c + "/id"), L.txt("result", f"{c}/warnings/{j}", True)))
        table(["线性化的线", "壁厚（mm）", "薄膜（MPa，Tresca / von Mises）", "薄膜 + 弯曲（两端取大）", "峰值（两端取大）", "判定"], rows)
        for i_, t_ in why:
            p(f"{i_}：{t_}")
        p("判定用 Tresca 当量，按人所选的应力分类与许用应力：总体薄膜 Pm 不超过 S，薄膜加弯曲不超过一倍半 S，含二次应力不超过三倍 S。"
          "这是压力容器分析设计的通行说法，没有对照标准原文，请按所用规范核对。")

    def nonlinear_notes(s, b):
        """细则-F14：橡胶的伸长比、自动加密各轮，和核查附带的说明"""
        if s.get("rubber"):
            table(["橡胶", "最大伸长比", "最小伸长比", "实际用的体积模量（MPa）"], [
                [L.txt("result", f"{b}/rubber/{k}/id"), L.num("result", f"{b}/rubber/{k}/stretch_max"), L.num("result", f"{b}/rubber/{k}/stretch_min"),
                 L.num("result", f"{b}/rubber/{k}/bulk_modulus_mpa")] for k in range(len(s["rubber"]))])
        for k, _o in enumerate(s.get("ortho") or []):            # 细则-F15 决定 1
            o = f"{b}/ortho/{k}"
            table(["材料方向的应力（MPa）", "最小", "最大", "最大处的位置（mm）"], [
                [nm, L.num("result", f"{o}/{x}_min_mpa"), L.num("result", f"{o}/{x}_max_mpa"), L.vec("result", f"{o}/{x}_max_at")]
                for x, nm in (("s1", "沿 1 方向"), ("s2", "沿 2 方向"), ("s3", "沿 3 方向"), ("t12", "1-2 面剪切"), ("t13", "1-3 面剪切"), ("t23", "2-3 面剪切"))])
        ad = s.get("adaptive")
        if ad:
            table(["加密轮次", "节点数", "误差估计（比值）", "最大应力（MPa）", "最大位移（mm）"], [
                [L.num("result", f"{b}/adaptive/rounds/{k}/{x}") for x in ("round", "nodes", "error_ratio_elsewhere", "vm_max_mpa", "u_max_mm")]
                for k in range(len(ad["rounds"]))])
            p(f"目标误差（比值）{L.num('result', b + '/adaptive/target_error_ratio')}。误差按 Zienkiewicz–Zhu 法估计，不含奇异点附近。")
            for k in range(len(ad.get("hard_spots") or [])):
                p(f"误差降不下去的地方：{L.vec('result', f'{b}/adaptive/hard_spots/{k}/at_mm', 'mm')}，不要读那里的应力。")
        if s.get("rubber") or ad or any(x.get("isochronous") for x in study["bodies"]):
            for j, _n in enumerate(s["trust"].get("notes") or []):
                p(L.txt("result", f"{b}/trust/notes/{j}", True))

    def ply_section(s, b):
        """细则-F15 决定 2：铺层表、各层应力与首层破坏"""
        from analysis.fea.composite import CRITERION_ZH, MODE_ZH

        lam = d.get("laminate") or {}
        if lam:
            q = "/data/laminate"
            p(f"铺层 {L.txt('result', q + '/code')}，共 {L.num('result', q + '/plies')} 层，总厚 {L.num('result', q + '/thickness_mm', 'mm')}；"
              f"等效模量 {L.label('Ex')} = {L.num('result', q + '/ex_mpa', 'MPa')}，{L.label('Ey')} = {L.num('result', q + '/ey_mpa', 'MPa')}，"
              f"{L.label('Gxy')} = {L.num('result', q + '/gxy_mpa', 'MPa')}。")
        pl, key = s["plies"], s["plies"]["criterion"]
        rows = []
        for k, r in enumerate(pl["rows"]):
            c = f"{b}/plies/rows/{k}"
            has = ((r.get("reserve") or {}).get(key) or {}).get("value") is not None
            rows.append([L.num("result", c + "/ply"), L.num("result", c + "/angle_deg"),
                         *(f"{L.num('result', f'{c}/{x}_min_mpa')} … {L.num('result', f'{c}/{x}_max_mpa')}" for x in ("s1", "s2", "t12")),
                         L.num("result", f"{c}/reserve/{key}/value") if has else "—"])
        table(["层（从下到上）", "角度（°）", "沿纤维应力（MPa）", "横向应力（MPa）", "面内剪切（MPa）", f"储备系数（{CRITERION_ZH[key]}）"], rows)
        if pl.get("worst"):
            table(["判据", "最危险的层", "方式", "储备系数", "位置（mm）"], [
                [CRITERION_ZH[c], L.num("result", f"{b}/plies/worst/{c}/ply"), MODE_ZH[w["mode"]], L.num("result", f"{b}/plies/worst/{c}/value"),
                 L.vec("result", f"{b}/plies/worst/{c}/at_mm")] for c, w in pl["worst"].items()])
        p("储备系数：应力同比放大到这么多倍时刚好破坏；小于一就是已经坏了。只判首层破坏，不算分层和孔边、自由边的层间应力。")
        for k, _n in enumerate(lam.get("notes") or []):
            p(L.txt("result", f"/data/laminate/notes/{k}", True))

    def collapse_section(s, b):
        """细则-F15 决定 3：缺陷、各次加载、敏感度、经验折减"""
        h(f"分析步 {L.txt('result', b + '/id')}：带初始缺陷的压溃", 2)
        rows = [["线性屈曲系数（第一阶）", L.num("result", b + "/linear_load_factors/0")], ["初始缺陷幅值", L.num("result", b + "/imperfection_mm", "mm")],
                ["幅值依据", L.txt("result", b + "/imperfection_basis")]]
        for k, nm in (("imperfection_over_thickness", "缺陷与壁厚之比"), ("collapse_factor", "压溃载荷 ÷ 工作载荷"), ("collapse_above", "加完全部载荷仍未失稳的倍数"),
                      ("governing_factor", "判断用的倍数"), ("required_factor", "所需系数")):
            if s.get(k) is not None:
                rows.append([nm, L.num("result", f"{b}/{k}")])
        if s.get("governing_source"):
            rows.append(["判断依据", L.txt("result", b + "/governing_source", True)])
        ns = s.get("nasa_sp8007") or {}
        if ns.get("gamma"):
            rows += [[f"{L.label('NASA SP-8007')} 折减系数", L.num("result", b + "/nasa_sp8007/gamma")],
                     ["按它折减后的倍数", L.num("result", b + "/nasa_sp8007/factor")]]
        if ns.get("note"):
            rows.append([f"{L.label('NASA SP-8007')} 说明", L.txt("result", b + "/nasa_sp8007/note", True)])
        table(["项目", "值"], rows)
        table(["屈曲形状（阶）", "缺陷（mm）", "倍数", "切线刚度最低（比值）", "节点数"], [
            [L.num("result", f"{b}/runs/{k}/mode"), L.num("result", f"{b}/runs/{k}/amplitude_mm"),
             L.num("result", f"{b}/runs/{k}/factor") if r.get("factor") is not None else "—",
             L.num("result", f"{b}/runs/{k}/tangent_ratio") if r.get("tangent_ratio") is not None else "—",
             L.num("result", f"{b}/runs/{k}/nodes")] for k, r in enumerate(s.get("runs") or [])])
        p("切线刚度降到最初的二十分之一以下才认定失稳；没降下来就停的，是求解器没有收敛，判未知。")

    def crack_section(s, b):
        """细则-F16：裂纹、前缘的应力强度因子、失效评定、扩展寿命"""
        name = "断裂" if s["type"] == "fracture" else "裂纹扩展"
        h(f"分析步 {L.txt('result', b + '/id')}：{name}", 2)
        rows = [["裂纹深度 a", L.num("result", b + "/crack/depth_mm", "mm")], ["裂纹半长 c", L.num("result", b + "/crack/half_length_mm", "mm")],
                ["位置", L.vec("result", b + "/crack/center_mm", "mm")], ["裂纹面法向", L.vec("result", b + "/crack/normal")],
                ["尺寸依据", L.txt("result", b + "/crack/size_basis")]]
        for k, nm, u in (("crack/nominal_stress_mpa", "没有裂纹时该处的最大主应力", "MPa"), ("crack/ligament_mm", "前缘到对面的最小距离", "mm"),
                         ("k_max_mpa_sqrt_m", "最大应力强度因子", "MPa·√m"), ("required_factor", "所需系数", ""), ("load_margin", "载荷还能放大的倍数", ""),
                         ("fad/lr", "Lr（载荷 ÷ 塑性极限载荷）", ""), ("fad/kr", "Kr（应力强度因子 ÷ 断裂韧度）", ""), ("fad/lr_max", "Lr 的截止点", ""),
                         ("toughness_mpa_sqrt_m", "断裂韧度", "MPa·√m"), ("fad/needed_toughness_mpa_sqrt_m", "合格所需的最小断裂韧度", "MPa·√m"),
                         ("needed_toughness_floor_mpa_sqrt_m", "只看脆断所需的断裂韧度（下限）", "MPa·√m"), ("min_over_max", "最小载荷 ÷ 最大载荷", ""),
                         ("cycles_required", "要求的循环次数", ""), ("cycles", "算出的循环次数", ""), ("cycles_if_twice_as_deep", "裂纹已经深一倍时剩下的次数", ""),
                         ("inspection_interval_cycles", "建议检查间隔（次）", ""), ("threshold_mpa_sqrt_m", "门槛值", "MPa·√m")):
            if _dig(s, k) is not None:
                rows.append([nm, L.num("result", f"{b}/{k}", u)])
        for k, nm in (("toughness_basis", "断裂韧度的出处"), ("limit_load/basis", "塑性极限载荷的依据"), ("growth_law/id", "扩展数据"),
                      ("growth_law/source", "扩展数据的出处"), ("growth_law/sources/0", "扩展数据的出处")):
            if _dig(s, k) is not None:
                rows.append([nm, L.txt("result", f"{b}/{k}")])
        if s.get("critical_size_mm"):
            rows.append(["临界尺寸（深度、半长）", L.vec("result", b + "/critical_size_mm", "mm")])
        table(["项目", "值"], rows)
        fr = s["front"]
        n = len(fr["s_mm"])
        table(["沿前缘（mm）", "张开 K1", "滑开 K2", "撕开 K3", "总的等效 K"], [
            [L.num("result", f"{b}/front/{c}/{k}") for c in ("s_mm", "k1_mpa_sqrt_m", "k2_mpa_sqrt_m", "k3_mpa_sqrt_m", "k_total_mpa_sqrt_m")] for k in range(0, n, 2)])
        p("应力强度因子的单位是 MPa·√m，由能量积分（J 积分）换算，按平面应变。")
        g = s.get("growth") or []
        if len(g) > 1:
            table(["循环次数", "深度（mm）", "半长（mm）", "总的等效 K"], [
                [L.num("result", f"{b}/growth/{k}/{c}") for c in ("cycles", "depth_mm", "half_length_mm", "k_total")] for k in range(len(g))])
        if s.get("fad"):
            p("失效评定曲线用瑞典辐射安全局报告 SSM 2018:18 的 R6 方法：点落在曲线下面为安全；它同时考虑脆断和塑性垮塌。")
        if (s.get("limit_load") or {}).get("source") == "computed" and not s["limit_load"].get("reached"):
            p("塑性极限载荷没有算到底，用的是已经收敛到的载荷，偏安全。")

    def rotor_section(s, b):
        """细则-F18：临界转速、与工作转速的距离、不平衡响应、稳定性"""
        whirl = {"forward": "正进动", "backward": "反进动", "mixed": "直线晃动"}
        h(f"分析步 {L.txt('result', b + '/id')}：转子动力学", 2)
        table(["临界转速（转/分）", "进动方向", "会不会被不平衡量激起来", "在最高转速以内"], [
            [L.num("result", f"{b}/criticals/{k}/rpm"), whirl[c["whirl"]], "会" if c["excited"] else "不会", "是" if c["in_range"] else "否"]
            for k, c in enumerate(s["criticals"])])
        p("临界转速 = 轴晃动的频率正好等于转速的那个转速，计入了陀螺效应；不是静止时的固有频率。正进动与转动同向，反进动与转动反向。")
        if not s["anisotropic"]:
            p("轴承两个方向的刚度相同：反进动不会被不平衡量激起来，只列出来备查。")
        for k, m in enumerate(s.get("other_modes") or []):
            p(f"{ {'torsion': '扭转', 'axial': '轴向'}[m['kind']] }振型 {L.num('result', f'{b}/other_modes/{k}/hz', 'Hz')}：不随转速变，不算临界转速。")
        mg = s.get("margin")
        if mg:
            rows = [["工作转速（最低、最高，转/分）", L.vec("result", b + "/margin/operating_rpm")]]
            if mg.get("ratio") is not None:
                rows += [["最近的临界转速（转/分）", L.num("result", b + "/margin/nearest_rpm")],
                         ["相距（占临界转速的比值）", L.num("result", b + "/margin/ratio")]]
            if mg.get("required_ratio") is not None:
                rows.append(["要求的距离（比值）", L.num("result", b + "/margin/required_ratio")])
            rows.append(["离临界转速够不够远", VERDICT[mg["verdict"]] + ("" if mg.get("required_ratio") is not None else "（没有填要求，只报距离）")])
            table(["项目", "值"], rows)
        stab = s.get("stability")
        if stab:
            p("到最高转速都稳定：晃动会自己衰减。" if stab["stable_to_max"] else
              f"从 {L.num('result', b + '/stability/threshold_rpm', 'rpm')} 起不稳定：不用外力，晃动也会越来越大，不能在这以上运行。" if stab["threshold_rpm"] else
              "从刚开始转就不稳定：不用外力，晃动也会越来越大。检查轴承的交叉刚度和阻尼。")
        r = s.get("response")
        if r:
            rows = []
            for k, x in enumerate(r["places"]):
                c = f"{b}/response/places/{k}"
                num = lambda path, v, c=c: L.num("result", f"{c}/{path}") if v is not None else "—"
                at, fo = x.get("at_operating_um") or [], x.get("force_at_operating_n") or []
                rows.append(["轴承" if x["where"] == "bearing" else "不平衡量", L.txt("result", c + "/name"), "、".join(num(f"at_operating_um/{j}", v) for j, v in enumerate(at)) or "—",
                             "、".join(num(f"force_at_operating_n/{j}", v) for j, v in enumerate(fo)) or "—",
                             num("peak/amplitude_um", 0) if x.get("peak") else "—", num("peak/rpm", 0) if x.get("peak") else "—"])
            table(["位置", "编号", "工作转速下的振幅（µm）", "工作转速下的轴承力（N）", "最大振幅（µm）", "发生在（转/分）"], rows)
            p("振幅是轨迹椭圆的长半轴（从中心量起）。" + ("" if s["damped"] else "没有填阻尼：正好在临界转速上振幅没有上限，曲线在那附近断开，最大振幅不给。"))

    def dynamic_section(s, b):
        """细则-F13 PR ⑥：谐响应、随机振动、响应谱、瞬态的主要数值与说明"""
        h(f"分析步 {L.txt('result', b + '/id')}：{_dyn_name(s)}", 2)
        rows = [[nm, L.num("result", f"{b}/{k}", u)] for k, nm, u in DYN[s["type"]] if _dig(s, k) is not None]
        for k, nm in (("u_max_at_mm", "最大位移的位置"), ("vm_max_at_mm", "最大应力的位置")):
            if s.get(k):
                rows.append([nm, L.vec("result", f"{b}/{k}", "mm")])
        if s.get("base_force_n"):
            rows.append(["支承反力（合并后的最大值）", L.vec("result", f"{b}/base_force_n", "N")])
        if s.get("damping_ratio") is not None:
            rows.append(["阻尼比", L.num("result", f"{b}/damping_ratio")])
        if s.get("increment_check") and "change_ratio" in s["increment_check"]:
            rows.append(["步长减半后的变化（比值）", L.num("result", f"{b}/increment_check/change_ratio")])
        elif s.get("increment_check"):
            rows += [["步长减半后的最大位移", L.num("result", f"{b}/increment_check/u_max_mm", "mm")],
                     ["步长减半后的最大应力", L.num("result", f"{b}/increment_check/vm_max_mpa", "MPa")]]
        table(["项目", "值"], rows)
        if s["type"] == "response_spectrum" and s.get("modes"):
            table(["阶次", "频率（Hz）", "谱加速度（m/s²）"], [[L.num("result", f"{b}/modes/{j}/mode"), L.num("result", f"{b}/modes/{j}/hz"),
                                                    L.num("result", f"{b}/modes/{j}/accel_m_s2")] for j in range(min(len(s["modes"]), 20))])
            if len(s["modes"]) > 20:
                p("只列前面的阶次，其余见结果文件。")
        for j, _n in enumerate(s.get("notes") or []):
            p(L.txt("result", f"{b}/notes/{j}", True))
        if s["type"] == "creep":
            for j, _n in enumerate(s["trust"].get("notes") or []):
                p(L.txt("result", f"{b}/trust/notes/{j}", True))

    def contact_and_links(s, b):
        """细则-F4 PR ④：接触报告表（每对：状态面积占比、压力、合力、穿透、滑移、间隙）与连接力（局部坐标）"""
        h(f"分析步 {L.txt('result', b + '/id')}：接触与连接", 2)
        pairs = (s.get("contact") or {}).get("pairs") or []
        if pairs:
            rows = []
            for k, pr in enumerate(pairs):
                c = f"{b}/contact/pairs/{k}"

                def frac(key, c=c):
                    return L.num("result", f"{c}/{key}")
                state = (f"开 {frac('open_fraction')}、粘着 {frac('stick_fraction')}、滑动 {frac('slide_fraction')}"
                         if "stick_fraction" in pr else f"开 {frac('open_fraction')}、合 {frac('closed_fraction')}")
                rows.append([L.txt("result", f"{c}/id") if pr.get("id") else str(k + 1), state,
                             L.num("result", f"{c}/max_pressure_mpa"), L.num("result", f"{c}/normal_force_n"),
                             L.num("result", f"{c}/max_penetration_mm"), L.num("result", f"{c}/max_slip_mm"),
                             L.num("result", f"{c}/max_gap_mm") if isinstance(pr.get("max_gap_mm"), (int, float)) else "—"])
            table(["接触对", "状态（占从面面积的比例）", "最大压力（MPa）", "法向合力（N）", "最大穿透（mm）", "最大滑移（mm）",
                   "开着处最大间隙（mm）"], rows)
            if (s.get("contact") or {}).get("stabilized", {}).get("share") is not None:
                p(f"零件只靠接触挂着，加了很软的稳定弹簧：分走总载荷的比例 {L.num('result', b + '/contact/stabilized/share')}"
                  "（超过百分之一时结果判“未知”）。")
        if s.get("links"):
            table(["连接", "类型", "另一侧", "力（N，局部坐标）", "力矩（N·mm，局部坐标）", "相对位移（mm）", "相对转角（rad）"], [
                [L.txt("result", f"{b}/links/{k}/id") if lk.get("id") else str(k + 1), TYPE_ZH.get(lk.get("type"), lk.get("type")),
                 "接地" if lk.get("grounded") else "零件",
                 L.vec("result", f"{b}/links/{k}/force_n"), L.vec("result", f"{b}/links/{k}/moment_nmm"),
                 L.vec("result", f"{b}/links/{k}/relative_translation_mm"),
                 L.vec("result", f"{b}/links/{k}/relative_rotation_rad")] for k, lk in enumerate(s["links"])])
            p("局部坐标：z 沿连接的轴向（弹簧为弹簧方向），x 为参考方向在垂直面上的投影；没给轴向的按全局坐标。"
              "锁住的方向按罚刚度处理，残余相对位移见可信度核查“连接单元”一项。")

    def drop_section(s, b):
        """细则-F20：撞击条件、撞击力、能量"""
        h(f"分析步 {L.txt('result', b + '/id')}：跌落", 2)
        n = lambda k, u="": L.num("result", f"{b}/{k}", u)
        rows = [["跌落高度", n("drop_height_mm", "mm")]] if "drop_height_mm" in s else []
        rows += [["撞击速度", n("impact_speed_m_s", "m/s")], ["朝下的方向", L.vec("result", b + "/down")], ["与地面的摩擦系数", n("friction")],
                 ["最大撞击力", n("force_max_n", "N")], ["发生在", n("force_max_time_s", "s")], ["最大减速度（重力加速度的倍数）", n("deceleration_max_g")],
                 ["接触时间", n("contact_time_s", "s")], ["弹起速度与撞击速度之比", n("rebound_ratio")],
                 ["最大应力", n("vm_max_mpa", "MPa")], ["最大应力的位置", L.vec("result", b + "/vm_max_at_mm", "mm")]]
        if s.get("peeq_max") is not None:
            rows.append(["最大等效塑性应变", n("peeq_max")])
        rows += [["撞击前的动能", n("energy/impact_j", "J")], ["撞后的内能（含塑性耗散）", n("energy/internal_j", "J")], ["撞后的动能", n("energy/kinetic_j", "J")],
                 ["计算时长", n("end_time_s", "s")], ["步长上限", n("max_increment_s", "s")]]
        table(["项目", "值"], rows)
        for k, _x in enumerate(s.get("notes") or []):
            p(L.txt("result", f"{b}/notes/{k}", True))

    def remote_points(s, b):
        """细则-F19：远端点的位移、转角，约束住的方向上的反力（矩）"""
        rows = []
        for k, r in enumerate(s.get("remote_points") or []):
            c = f"{b}/remote_points/{k}"
            rows.append(["、".join(TYPE_ZH.get(u, u) for u in r["use"]), {"rigid": "刚性", "deformable": "柔性"}[r["behavior"]], L.ints("result", f"{c}/faces"),
                         L.vec("result", f"{c}/point_mm"), L.vec("result", f"{c}/displacement_mm"), L.vec("result", f"{c}/rotation_rad"),
                         L.vec("result", f"{c}/force_n") if r["held"] else "—", L.vec("result", f"{c}/moment_nmm") if r["held"] else "—"])
        if rows:
            table(["远端点", "连接方式", "面", "位置（mm）", "位移（mm）", "转角（rad）", "约束反力（N）", "约束反力矩（N·mm）"], rows)
            p("刚性：这些面连成一整块；柔性：面可以变形，只约束它的平均位移和转角。刚性连接的面附近应力不能当设计依据。")

    def temperatures_table(s, b):
        """细则-F11 决定 4、5：各实体的温度范围；有温度表时安全系数按该点温度下的强度"""
        rows = []
        for k, t in enumerate(s.get("temperatures") or []):
            c = f"{b}/temperatures/{k}"
            src = {"uniform": "均匀温升", "faces": "按面温度插值", "field": "热分析温度场"}.get(t.get("source"), "—")
            if t.get("safety_unknown"):
                sf = "未知"
            elif t.get("safety_factor") is not None:
                sf = (f"{L.num('result', c + '/safety_factor')}（{L.num('result', c + '/at_temperature_c', '℃')} 处，"
                      f"{L.num('result', c + '/strength_mpa', 'MPa')}）")
            else:
                sf = "室温性能（材料没有温度表）"
            rows.append([L.txt("result", c + "/id"), src, L.num("result", c + "/t_min_c", "℃"), L.num("result", c + "/t_max_c", "℃"), sf])
        if not rows:
            return
        h(f"分析步 {L.txt('result', b + '/id')}：温度", 2)
        table(["实体", "温度来源", "最低温度", "最高温度", "按该点温度强度的安全系数"], rows)
        p("材料有温度表时，弹性模量、线膨胀系数由求解器按各单元温度插值，强度按各节点温度插值；超出表的温度不外推，判“未知”。")

    def bolts_table(s, b):
        """细则-F11 决定 2：螺栓表（螺栓连接；实体螺栓的预紧截面只有预紧力和最终力）"""
        rows = []
        for k, bt in enumerate(s.get("bolts") or []):
            c = f"{b}/bolts/{k}"
            if bt.get("kind") != "connector":
                rows.append([L.txt("result", f"{c}/id"), L.num("result", f"{c}/preload_n"),
                             L.num("result", f"{c}/force_n") if bt.get("force_n") is not None else "—", "—", "—", "—", "—", "—"])
                continue
            st = bt.get("strength") or {}
            stress = (L.num("result", f"{c}/strength/equivalent_stress_mpa") if "equivalent_stress_mpa" in st
                      else L.num("result", f"{c}/strength/axial_stress_mpa") + "（轴向）")
            util = (L.num("result", f"{c}/strength/utilization") if "utilization" in st
                    else L.num("result", f"{c}/strength/utilization_axial") + "（轴向）" if "utilization_axial" in st else "—")
            rows.append([L.txt("result", f"{c}/id"), L.num("result", f"{c}/preload_n"), L.num("result", f"{c}/force_n"),
                         L.num("result", f"{c}/residual_clamp_n") if "residual_clamp_n" in bt else "—（绑定）",
                         stress, util, VERDICT.get((bt.get("loosening") or {}).get("verdict")), VERDICT.get(st.get("verdict"))])
        if not rows:
            return
        h(f"分析步 {L.txt('result', b + '/id')}：螺栓", 2)
        table(["螺栓", "预紧力（N）", "工作力（N）", "剩余夹紧力（N）", "等效应力（MPa）", "保证应力利用率", "松脱", "强度"], rows)
        p("预紧力按拧紧力矩 F = T /(K·d) 换算或直接给定；工作力是加外载后的螺栓拉力；剩余夹紧力是被连件之间接触的法向合力"
          "（按离哪根螺栓轴最近分给各螺栓，被连件绑定时判不了）。等效应力按拉应力与扭转剪应力的 von Mises 合成，扭转剪应力把整个拧紧力矩"
          f"都算作螺纹扭转，偏保守；保证应力取 {L.label('ISO 898-1')}（Bossard 技术资料 {L.label('F.004')} 转引）。")

    def design_section(research, r):
        """细则-F17：设计方案比较。表里每个数都是真算的；推测值不进报告"""
        h("设计方案比较", 2)
        vs, ms = research["variables"], research["metrics"]
        kinds = {"mass": "重量（kg）", "stress_max": "最大应力（MPa）", "safety_factor": "安全系数", "displacement_max": "最大位移（mm）",
                 "frequency": "频率（Hz）", "buckling_factor": "屈曲系数"}
        roles = {"start": "起步", "explore": "试探", "pick": "推荐", "table": "方案", "final": "完整核查"}
        if vs:
            table(["改的量", "下限", "上限", "单位"], [
                [L.txt("design", f"/research/variables/{i}/label") if v.get("label") else L.txt("design", f"/research/variables/{i}/name"),
                 L.num("design", f"/research/variables/{i}/low"), L.num("design", f"/research/variables/{i}/high"), v["unit"] if v["unit"] != "1" else "—"]
                for i, v in enumerate(vs)])
        for i, c in enumerate(research.get("constraints") or []):
            m = next(m for m in ms if m["id"] == c["metric"])
            p(f"限制：{kinds[m['kind']]}" + (f" ≤ {L.num('design', f'/research/constraints/{i}/max')}" if "max" in c else "")
              + (f" ≥ {L.num('design', f'/research/constraints/{i}/min')}" if "min" in c else ""))
        rows = []
        for k, x in enumerate(r["points"]):
            b = f"/result/points/{k}"
            if not x["ok"]:
                end = L.txt("design", b + "/reason", True)
            elif x["role"] == "final":
                end = f"完整核查：{VERDICT.get(x['verdict'], x['verdict'])}" + ("" if x["feasible"] else "，但超限")
            else:
                end = "算出" if not research.get("constraints") else "满足限制" if x["feasible"] else "超限"
            rows.append([L.num("design", b + "/n"), L.txt("design", b + "/name") if x.get("name") else roles[x["role"]],
                         *[L.num("design", f"{b}/values/{_esc(v['name'])}") for v in vs],
                         *([L.txt("design", b + "/material") if x.get("material") else "—"] if research.get("materials") else []),
                         *[L.num("design", f"{b}/metrics/{_esc(m['id'])}") if x["ok"] else "—" for m in ms], end])
        table(["序号", "来历", *[i18n.raw(v.get("label") or v["name"]) for v in vs], *(["材料"] if research.get("materials") else []),
               *[kinds[m["kind"]] for m in ms], "结论"], rows)
        p("每个方案都重新建了几何、重新算过，表里没有推测值。除标“完整核查”的以外，只算了一种网格，没有做网格收敛。")
        for k in range(len(r["messages"])):
            p(L.txt("design", f"/result/messages/{k}", True))

    def topology_section(spec, data):
        """细则-F21：这个零件从哪来、留了什么、程序查了什么；强度、变形见前面对新实体做的有限元"""
        h("拓扑优化的来历", 2)
        d, b = data["designs"][0], "/data/designs/0"
        if data.get("goal") and "volume_ratios" not in spec:
            p("本零件由原零件去掉多余材料得到：在同样的载荷、约束下，找安全系数够、又最轻的形状。优化只用来找形状，本报告的强度和变形都来自对新零件重新做的有限元。")
        else:
            p("本零件由原零件去掉多余材料得到：在同样的载荷、约束下，给定留下的材料，使刚度最大。优化只用来找形状，本报告的强度和变形都来自对新零件重新做的有限元。")
        N = lambda ptr, unit="": L.num("topology", ptr, unit)
        goal = data.get("goal")
        if goal and "volume_ratios" not in spec:
            rows = [["要求的安全系数，不低于", N("/spec/goal/safety_factor")]]
            if goal.get("displacement_max_mm"):
                rows.append(["要求的最大位移，不超过（mm）", N("/spec/goal/displacement_max_mm")])
            rows += [["原零件自己的安全系数", N("/data/goal/original/safety_factor")], ["程序选定的用料比例", N(b + "/volume_ratio")]]
            for k, t in enumerate(goal["tries"]):
                if t["margin"] is not None:
                    rows.append(["试过的用料比例 / 安全系数", N(f"/data/goal/tries/{k}/ratio") + " / " + N(f"/data/goal/tries/{k}/safety_factor")])
        else:
            rows = [["留下材料的比例", N("/spec/volume_ratios/" + str(spec["volume_ratios"].index(d["volume_ratio"])))]]
        rows += [["最小壁厚（mm）", N("/spec/min_size_mm")],
                ["保留的面（原零件面号）", L.ints("topology", "/data/keep_faces")]]
        m = spec.get("manufacturing") or {}
        if m.get("access"):
            rows.append(["刀具、模具的方向", "、".join(L.txt("topology", f"/spec/manufacturing/access/{k}") for k in range(len(m["access"])))])
        if m.get("uniform_along"):
            rows.append(["等截面方向", L.txt("topology", "/spec/manufacturing/uniform_along")])
        if m.get("symmetry"):
            rows.append(["对称面的法向", "、".join(L.txt("topology", f"/spec/manufacturing/symmetry/{k}/normal") for k in range(len(m["symmetry"])))])
        rows.append(["重量：原零件 / 新零件（kg）", N("/data/original/mass_kg") + " / " + N(b + "/mass_kg")])
        for k in d.get("softer_than_original") or {}:
            rows.append(["应变能是原零件的几倍（越大越软）" if k == "all" else f"工况 {i18n.raw(k)}：应变能是原零件的几倍（越大越软）", N(f"{b}/softer_than_original/{_esc(k)}")])
        cad = d.get("cad") or {}
        models = {"sketch": "草图加拉伸：截面由直线和圆弧组成，可以改尺寸", "surface": "光滑曲面组成的实体"}
        rows.append(["零件模型", models[cad["kind"]] if cad.get("adopted") else "小平面组成的实体"])
        if cad.get("adopted") and cad.get("deviation_max_mm") is not None:
            rows.append(["零件模型与要做的形状最多差（mm）", N(b + "/cad/deviation_max_mm")])
        for k in range(len(d.get("edits") or [])):
            rows.append(["人工加厚（负数是减薄）/ 影响范围（mm）", N(f"/spec/edits/{k}/amount_mm") + " / " + N(f"/spec/edits/{k}/radius_mm")])
        if d.get("thinnest_mm") is not None:
            rows.append(["量到的最薄处（mm）", N(b + "/thinnest_mm")])
        table(["项目", "数值"], rows)
        table(["核查项", "结论", "原因", "改法"], [[L.txt("topology", f"{b}/trust/items/{k}/name", True), VERDICT.get(it["verdict"]), L.txt("topology", f"{b}/trust/items/{k}/text", True),
                                              L.txt("topology", f"{b}/trust/items/{k}/fix", True) if it.get("fix") else "—"] for k, it in enumerate(d["trust"]["items"])])
        for k in range(len(topology.get("limitations") or [])):
            p(L.txt("topology", f"/limitations/{k}", True))

    # 四、结果
    h("四、结果")
    tmp = Path(tempfile.mkdtemp(prefix="fea-report-"))
    for i, s in enumerate(d.get("steps") or []):
        b = f"/data/steps/{i}"
        if s["type"] == "static" and (s.get("shell_layers") or s.get("beam")):
            h(f"分析步 {L.txt('result', b + '/id')}：壳、梁的截面结果", 2)
            if s.get("shell_layers"):                        # 壳：上、中、下表面（细则-F5 决定 6）
                lb = f"{b}/shell_layers"
                table(["壳的表面", "最大 von Mises（MPa）", "位置（mm）"], [
                    [nm, L.num("result", f"{lb}/vm_{k}_max_mpa"), L.vec("result", f"{lb}/vm_{k}_max_at")]
                    for k, nm in (("top", "上表面（法向正侧）"), ("mid", "中面（薄膜）"), ("bottom", "下表面"))])
            if s.get("beam"):                                 # 梁：截面内力（独立 Timoshenko 程序，细则-F5 决定 7）
                bb = f"{b}/beam"
                p(f"梁轴线最大位移 {L.num('result', bb + '/axis_u_max_mm', 'mm')}（CalculiX），独立 Timoshenko 梁程序 "
                  f"{L.num('result', bb + '/review_u_max_mm', 'mm')}；截面转角最大 {L.num('result', bb + '/rotation_max_rad', 'rad')}。")
                table(["截面内力（局部坐标）", "最大值", "位置（mm）"], [
                    [nm, L.num("result", f"{bb}/section_forces_max/{k}/value", u), L.vec("result", f"{bb}/section_forces_max/{k}/at_mm")]
                    for k, nm, u in (("N", "轴力", "N"), ("Vy", "剪力 Vy", "N"), ("Vz", "剪力 Vz", "N"), ("T", "扭矩", "N·mm"),
                                     ("My", "弯矩 My", "N·mm"), ("Mz", "弯矩 Mz", "N·mm"))
                    if s["beam"]["section_forces_max"][k]["at_mm"] is not None])
        if s["type"] == "static" and s.get("plies"):          # 铺层（细则-F15 决定 2）
            h(f"分析步 {L.txt('result', b + '/id')}：铺层", 2)
            ply_section(s, b)
        if s["type"] == "static" and s.get("surface"):
            h(f"分析步 {L.txt('result', b + '/id')}：应力与位移", 2)
            for field, label, cap in (("vm", "von Mises (MPa)", "von Mises 应力云图，× 为评估用的最大应力处"), ("u", "displacement (mm)", "位移云图，× 为最大位移处")):
                img = tmp / f"{s['id']}-{field}.png"
                if _plot(s["surface"], field, label, img, s.get("vm_max_at") if field == "vm" else s.get("u_max_at")):
                    doc.add_picture(str(img), width=Cm(14))
                    p(f"图：{cap}（分析步 {L.txt('result', b + '/id')}，按结果文件的表面数据画）")
            if s.get("support_reactions"):
                table(["支承", "面", "反力（N）", "反力矩（N·mm）"], [
                    [TYPE_ZH.get(r["type"], r["type"]), L.ints("result", f"{b}/support_reactions/{k}/faces"),
                     L.vec("result", f"{b}/support_reactions/{k}/force_n"), L.vec("result", f"{b}/support_reactions/{k}/moment_nmm")]
                    for k, r in enumerate(s["support_reactions"])])
            if s.get("contact", {}).get("pairs") or s.get("links"):
                contact_and_links(s, b)
            remote_points(s, b)
            bolts_table(s, b)
            temperatures_table(s, b)
            sections = [(k, pr) for k, pr in enumerate(s.get("probes") or []) if pr.get("kind") == "section"]
            if sections:                                       # 细则-F11 决定 3：截面合力探针
                table(["截面合力探针", "面形心（mm）", "合力（N）", "对面形心的合力矩（N·mm）"], [
                    [L.txt("result", f"{b}/probes/{k}/id"), L.vec("result", f"{b}/probes/{k}/centroid_mm"),
                     L.vec("result", f"{b}/probes/{k}/force_n"), L.vec("result", f"{b}/probes/{k}/moment_nmm")] for k, _pr in sections])
                p("合力是另一侧（支承、连接或相邻零件）通过这组面作用在所选实体上的力，取面上各节点的节点力之和；固定面上就是支承反力。")
            if s.get("linearized"):
                linear_table(s, b)
            nonlinear_notes(s, b)
        elif s["type"] == "collapse":
            collapse_section(s, b)
        elif s["type"] in ("fracture", "crack_growth"):
            crack_section(s, b)
        elif s["type"] == "rotor":
            rotor_section(s, b)
        elif s["type"] == "drop":
            drop_section(s, b)
        elif s["type"] in DYN:
            dynamic_section(s, b)
            for k, bh in enumerate(s.get("bolt_history") or []):         # 细则-F15 决定 5：预紧力松弛
                c = f"{b}/bolt_history/{k}"
                p(f"螺栓 {L.txt('result', c + '/id')}：拉力从 {L.num('result', c + '/force_n/0', 'N')} 降到 "
                  f"{L.num('result', f'{c}/force_n/' + str(len(bh['force_n']) - 1), 'N')}"
                  + (f"，剩下的比例 {L.num('result', c + '/remaining_ratio')}" if bh.get("remaining_ratio") is not None else "") + "。")
        elif s["type"] == "modal":
            h(f"分析步 {L.txt('result', b + '/id')}：固有频率", 2)
            table(["阶次", "频率（Hz）", "转速（rpm）"], [[L.num("result", f"{b}/freqs/{j}/mode"), L.num("result", f"{b}/freqs/{j}/hz"),
                                                    L.num("result", f"{b}/freqs/{j}/rpm")] for j in range(len(s.get("freqs") or []))])
    if d.get("envelope"):
        h("多组合包络（各组合取最不利值）", 2)
        rows = []
        for k, v in d["envelope"].items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                rows.append([k, L.num("result", f"/data/envelope/{_esc(k)}")])
            elif isinstance(v, str):
                rows.append([k, L.txt("result", f"/data/envelope/{_esc(k)}", True)])
        table(["项目", "值"], rows)
    if d.get("geometry") and (d["geometry"].get("bodies") or d["geometry"].get("between")):   # 细则-F12：几何体检
        geo, gb = d["geometry"], "/data/geometry"
        h("几何", 2)
        rows = [["布尔容差", L.num("result", gb + "/tolerance_mm", "mm")]] if "tolerance_mm" in geo else []
        for k, _note in enumerate(geo.get("prepared") or []):
            rows.append(["几何准备", L.txt("result", f"{gb}/prepared/{k}", True)])
        for bid in geo.get("bodies") or {}:
            c = f"{gb}/bodies/{_esc(bid)}"
            rows.append([f"零件 {L.txt('result', c + '/id')}",
                         (f"实体 {L.num('result', c + '/counts/solids')} 块，窄条面 {L.num('result', c + '/counts/narrow_faces')} 个，"
                          f"短边 {L.num('result', c + '/counts/short_edges')} 条（与单元尺寸 "
                          f"{L.num('result', c + '/mesh_size_mm', 'mm')} 比）")])
        table(["项目", "情况"], rows)
        bt = geo.get("between") or {}
        pairs = [("candidates", k, x) for k, x in enumerate(bt.get("candidates") or [])] + \
                [("gaps", k, x) for k, x in enumerate(bt.get("gaps") or [])]
        if pairs:
            table(["零件 / 面", "零件 / 面", "贴合或缝隙", "距离（mm）", "算例里连上了吗"], [
                [L.txt("result", f"{gb}/between/{key}/{k}/a/body") + " / " + L.ints("result", f"{gb}/between/{key}/{k}/a/faces"),
                 L.txt("result", f"{gb}/between/{key}/{k}/b/body") + " / " + L.ints("result", f"{gb}/between/{key}/{k}/b/faces"),
                 ("贴合（平面）" if x["kind"] == "plane" else "贴合（同轴圆柱）") if key == "candidates" else "缝隙",
                 L.num("result", f"{gb}/between/{key}/{k}/distance_mm"),
                 "连上了" if x.get("connected") else "没连"] for key, k, x in pairs])
    if design:
        design_section(design["research"], design["result"])
    if topology:
        topology_section(topology["spec"], topology["data"])
        p("几何体检在求解前做：一个 STEP 里几块实体重叠、互不相连，零件之间重叠，或有零件没约束也没连到别的零件，都不求解。"
          "贴合：两个零件的面相距不超过布尔容差；缝隙：大于布尔容差、不超过单元尺寸。没连的贴合面、缝隙不参与计算，"
          "要传力就在连接里加绑定或接触。")
    if d.get("fatigue"):                                  # 细则-F11 决定 6：疲劳一节
        fa, fb = d["fatigue"], "/data/fatigue"
        h("疲劳", 2)
        meth = {"stress_life": "应力寿命（S-N、Goodman、Miner）", "strain_life": "应变寿命（Neuber、Coffin–Manson–Basquin，材料记忆）"}
        ld = {"fully_reversed": "正负交替（对称循环）", "pulsating": "零到最大（脉动）", "alternate_cases": "两个工况之间交替", "history": "按载荷块或历程变化（变幅）"}
        var = fa.get("loading") == "history"
        rows = [["方法", meth.get(fa.get("method"), "—")], ["载荷怎么变", ld.get(fa.get("loading"), "—")],
                ["应力来源", L.txt("result", fb + "/source", True)],
                ["载荷历程要重复（遍）" if var else "要求的循环次数", L.num("result", fb + "/cycles_required")],
                ["表面系数（用户填写）", L.num("result", fb + "/factors/surface_factor")],
                ["尺寸系数（用户填写）", L.num("result", fb + "/factors/size_factor")],
                ["缺口支持效应", L.txt("result", fb + "/notch_support", True)],
                ["主方向变化（非比例）的节点", L.num("result", fb + "/nonproportional_nodes")],
                ["做了临界面搜索的节点", L.num("result", fb + "/findley_nodes")]]
        w = fa.get("worst")
        if w:
            rows += [["最危险点（mm）", L.vec("result", fb + "/worst/at")],
                     ["最危险点寿命（遍）" if var else "最危险点寿命（次）", L.num("result", fb + "/worst/life_cycles") if w.get("life_cycles") is not None else "无限"],
                     ["最危险点损伤", L.num("result", fb + "/worst/damage")],
                     ["等效应力幅值（MPa）", L.num("result", fb + "/worst/sigma_a_eq_mpa")]]
        rows.append(["判定", VERDICT.get(fa.get("verdict"), "—")])
        table(["项目", "值"], rows)
        p(L.txt("result", fb + "/text", True))
        fatigue_details(fa, fb)
    shutil.rmtree(tmp, ignore_errors=True)

    # 五、解释与建议
    h("五、解释与建议（AI 起草，须工程师判断）")
    if explanation is None:
        p("没有生成 AI 解释（本次出稿没有调用 AI）。")
    else:
        p("下面的文字由 AI 起草；文字里的数值由程序从结果文件填入，AI 不判定合格。")
        marks = explanation.get("marks") or {}
        if marks:
            p("每句末尾的标记：“已核对”是程序已与结果文件对照过；“须核对”是结果文件里没有的内容（位置、标准、推断、原因等），须工程师判断。")

        def marked(part, k, t):
            ms = (marks.get(part) or [])[k] if k < len(marks.get(part) or []) else None
            if not ms:
                return _fill(t, fx, L)
            sep = " " if lang == "en" else ""
            return sep.join(_fill(m["sentence"], fx, L) + sep + mark_text(m, lang) for m in ms)

        for k, t in enumerate(explanation.get("paragraphs") or []):
            p(marked("paragraphs", k, t))
        if explanation.get("claims"):
            p("程序按结果文件判定为真的关系（AI 提出、程序核对后写成）：")
            for t in explanation["claims"]:
                p(_fill(t, fx, L) + (" " if lang == "en" else "") + mark_text({"mark": "已核对"}, lang), "List Bullet")
        if explanation.get("suggestions"):
            p("建议：")
            for k, t in enumerate(explanation["suggestions"]):
                p(marked("suggestions", k, t), "List Bullet")
        if explanation.get("rejected"):
            p("退回不用的 AI 段落：" + "；".join(f"{r['part']}（{r['reason']}）" for r in explanation["rejected"]))

    # 六、局限
    h("六、局限")
    for k in range(len(result.get("limitations") or [])):
        p(L.txt("result", f"/limitations/{k}", True), "List Bullet")

    # 七、审核清单
    h("七、审核清单")
    p("程序给出能确定核查的项的结论，其余标“须人工判断”；审核人逐项勾选并签字。清单项参考 NAFEMS 的有限元质量管理做法。")
    rows = checklist(study, result)
    table(["项目", "程序结论", "依据", "改法", "审核人勾选", "备注"],
          [[r["item"], r["verdict"], _ltxt(L, r["basis"]), _ltxt(L, r["fix"]) if r.get("fix") else "—", "☐", ""] for r in rows])

    # 八、可追溯信息
    h("八、可追溯信息")
    trace = [["算例文件 SHA-256" if study_path else "算例内容指纹（SHA-256）", L.txt("files", "/study")]]
    for i, _b in enumerate(study["bodies"]):
        trace.append([f"STEP 文件 SHA-256（{L.txt('study', f'/bodies/{i}/step_path')}）", L.txt("files", f"/step{i}")])
    trace += [["结果指纹（SHA-256，同一算例重算应相同）", L.txt("files", "/result")],
              ["求解器", L.txt("env", "/solver")], ["网格程序", "gmsh " + L.txt("env", "/gmsh")],
              ["分析模块", L.txt("env", "/module")], ["本项目代码版本（git 提交）", L.txt("env", "/code", True)],
              ["线性方程求解器", L.txt("record", f"/history/{last}/solver", True)],
              ["复算判据", (f"下表关键量相对差都不超过 {L.num('record', f'/history/{last}/tolerance_rel')} 判为一致"
                           "（结果指纹只证明是同一次计算：换求解器或线程数，末位一变指纹就变）")]]
    if lib:
        for k, x in enumerate(lib):
            trace.append([f"外购件数据出处（{L.txt('library', f'/{k}/model')}）",
                          f"{L.txt('library', f'/{k}/doc')}，第 {L.num('library', f'/{k}/page')} 页（{L.txt('library', f'/{k}/what', True)}）"])
    table(["项目", "内容"], trace)
    kv = record["history"][last].get("key_values") or {}
    if kv:
        h("关键量（复算按容差比）", 2)
        table(["分析步", "关键量", "本版值"], [[*_key_label(k, fx, L), L.num("record", f"/history/{last}/key_values/{_esc(k)}",
                                                                       fx[k]["unit"] if k in fx else "")] for k in kv])
    h("改版记录", 2)
    table(["版次", "日期", "原因", "结果指纹"], [[L.txt("record", f"/history/{k}/revision", True), L.txt("record", f"/history/{k}/date"),
                                         L.txt("record", f"/history/{k}/reason", True), L.txt("record", f"/history/{k}/result_fingerprint")]
                                        for k in range(len(record["history"]))])

    # 九、AI 起草说明
    h("九、AI 起草说明")
    if pv.get("drafted_by") == "ai":
        p(f"算例由 AI 起草，{L.txt('study', '/provenance/confirmed_by') if pv.get('confirmed_by') else '（没有确认人）'} 于 "
          f"{L.txt('study', '/provenance/confirmed_at') if pv.get('confirmed_at') else '（未记时间）'} 确认。"
          + (L.txt("study", "/provenance/note", True) if pv.get("note") else ""))
        table(["位置", "来源", "原话引用", "用到的零件特征", "说明"], [
            [L.txt("study", f"/provenance/basis/{k}/target"), SOURCE_ZH.get(bb.get("source"), bb.get("source", "")),
             L.txt("study", f"/provenance/basis/{k}/quote") if bb.get("quote") else "",
             "；".join(L.txt("study", f"/provenance/basis/{k}/features/{j}", True) for j in range(len(bb.get("features") or []))),
             L.txt("study", f"/provenance/basis/{k}/note", True) if bb.get("note") else ""]
            for k, bb in enumerate(pv.get("basis") or [])])
    else:
        p("算例由人建立。")
    if explanation is not None:
        p(f"解释与建议由 AI 起草（提示词 {L.txt('explain', '/prompt_version')}，模型 {L.txt('explain', '/model')}，"
          f"响应 {L.txt('explain', '/response_id') or '未记录'}）。")

    doc.save(out)
    ledger = {"report": out.name, "lang": lang, "files": files, "entries": L.entries, "labels": L.labels}
    led_path = out.with_suffix(".ledger.json")
    led_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"docx": out, "ledger": led_path, "record": rec_path}


def _key_label(k: str, fx: dict, L: Ledger) -> list[str]:
    """关键量的（分析步, 名称）：数字（阶次）从结果文件取、记账"""
    if k not in fx:
        return ["—", k]
    ptr = fx[k]["pointer"]
    step = re.match(r"(/data/steps/\d+)", ptr).group(1)
    m = re.match(r"(/data/steps/\d+/freqs/\d+)/hz$", ptr)
    name = f"第 {L.num('result', m.group(1) + '/mode')} 阶固有频率" if m else fx[k]["desc"]
    return [L.txt("result", step + "/id"), name]


def _esc(k: str) -> str:
    return str(k).replace("~", "~0").replace("/", "~1")


def _cn(j: int) -> str:
    return "一二三四五六七八九十"[j] if j < 10 else "十" + "一二三四五六七八九"[j - 11]


def _ltxt(L: Ledger, s: str) -> str:
    """清单依据、改法里带数字的文字来自结果（核查说明、改法）：按值在结果里找到出处后记账"""
    if not re.search(r"[0-9]", s):
        return s
    for i, st in enumerate(L.sources["result"]["data"].get("steps") or []):
        for k, it in enumerate((st.get("trust") or {}).get("items") or []):
            for key in ("text", "fix"):
                if it.get(key) == s:
                    return L.txt("result", f"/data/steps/{i}/trust/items/{k}/{key}", True)
    raise ValueError(f"审核清单里有来路不明的数字：{s}")


def _fill(text: str, fx: dict, L: Ledger) -> str:
    def rep(m):
        f = fx[m.group(1)]
        return L.num("result", f["pointer"], f["unit"])
    return PLACE.sub(rep, text)


def library_sources(study: dict) -> list[dict]:
    """算例依据里提到的外购件（特征识别时配上的减速器、轴承……）：其外形直径的规格书与页码"""
    from kb.library import JsonLibrary

    text = json.dumps(study.get("provenance") or {}, ensure_ascii=False)
    out = []
    for c in JsonLibrary(ROOT / "data" / "library").all():
        model = c.get("model") if isinstance(c, dict) else getattr(c, "model", None)
        if not model or model not in text:
            continue
        d = c if isinstance(c, dict) else c.__dict__
        for part in (d.get("envelope") or {}).get("parts") or []:
            dm = part.get("diameter_mm") or {}
            src = dm.get("source") or {}
            if src.get("doc") and src.get("page") is not None:
                out.append({"model": model, "doc": src["doc"], "page": src["page"], "what": f"外形 {part.get('label', '')} 直径"})
                break
    return out


# ---------------------------------------------------------------- PDF


def soffice() -> str | None:
    """LibreOffice 的命令行程序：PATH 里的，或 Windows 默认安装位置（安装后不进 PATH，2026-11-17 写帮助时发现）"""
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if exe:
        return exe
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base and (Path(base) / "LibreOffice" / "program" / "soffice.exe").is_file():
            return str(Path(base) / "LibreOffice" / "program" / "soffice.exe")
    return None


def to_pdf(docx: Path) -> Path | None:
    exe = soffice()
    if not exe:
        return None
    subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", str(docx.parent), str(docx)],
                   check=True, capture_output=True, timeout=300)
    pdf = docx.with_suffix(".pdf")
    return pdf if pdf.is_file() else None


# ---------------------------------------------------------------- 夹具与验收


def load_fixture(name: str) -> tuple[dict, dict]:
    study = json.loads((FIXTURES / f"{name}.study.json").read_text(encoding="utf-8"))
    with gzip.open(FIXTURES / f"{name}.result.json.gz", "rt", encoding="utf-8") as f:
        result = json.load(f)
    return study, result


def fixture_names() -> list[str]:
    return sorted(p.name.removesuffix(".study.json") for p in FIXTURES.glob("*.study.json"))


def evaluate(client, *, model: str | None = None, lang: str = "zh") -> dict:
    """在真实零件的结果上让 AI 写解释：退回的段落数、占位符用了没有"""
    model = model or getattr(client, "model", None) or DEFAULT_MODEL
    rows = []
    for n in fixture_names():
        _s, r = load_fixture(n)
        e = explain(r, client, model=model, lang=lang)
        used = sum(len(PLACE.findall(t)) for t in e["paragraphs"] + e["suggestions"] + e["claims"])
        ms = [m for part in ("paragraphs", "suggestions") for para in e["marks"][part] for m in para]
        rows.append({"id": n, "kept": len(e["paragraphs"]) + len(e["suggestions"]), "rejected": e["rejected"],
                     "first_rejected": len(e["first_rejected"]),
                     "placeholders": used, "simulated": e["simulated"], "claims": len(e["claims"]),
                     "checked": sum(m["mark"] == "已核对" for m in ms), "to_verify": sum(m["mark"] == "须核对" for m in ms)})
    return {"samples": rows, "passed": all(not x["rejected"] and x["kept"] and x["placeholders"] for x in rows)}


# ---------------------------------------------------------------- 命令行


def _client(args):
    """--provider 给了就经模型网关（只用这一家）；没给照旧直连 Claude"""
    from ingest.llm_extract import AnthropicClient, RecordedClient

    if args.record is not None or args.live:
        if args.provider:
            from assist.llm import GatewayClient

            return GatewayClient(args.provider, record_dir=args.record)
        return AnthropicClient(record_dir=args.record) if args.record is not None else AnthropicClient()
    return RecordedClient(args.replay or RECORDINGS_DIR)


def _model(client, args) -> str:
    from assist.fea_draft import provider_model

    return getattr(client, "model", None) or provider_model(args.provider)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fea report", description="有限元报告（ADR-0093 补充十一）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="算（或用已有结果）并出 Word / PDF 报告")
    r.add_argument("study", type=Path)
    r.add_argument("-o", "--out", type=Path, default=None)
    r.add_argument("--result", type=Path, default=None, help="用已算好的结果文件（须是这份算例算的）")
    r.add_argument("--number", default=None, help="报告编号（质量体系分配）")
    r.add_argument("--revision", default="草稿")
    r.add_argument("--reason", default="首次出稿")
    r.add_argument("--explain", action="store_true", help="让 AI 写解释与建议（数字由程序填）")
    r.add_argument("--no-pdf", action="store_true")
    c = sub.add_parser("recheck", help="复算并按改版记录的关键量与容差判一致（ADR-0212 F9-7）")
    c.add_argument("study", type=Path)
    c.add_argument("--record", type=Path, required=True, help="报告旁的 *.record.json")
    c.add_argument("--revision", default=None, help="比哪一版（缺省最后一版）")
    c.add_argument("--result", type=Path, default=None, help="用已算好的结果文件，不重算")
    c.add_argument("--tol", type=float, default=None, help="相对容差（缺省用记录里的）")
    e = sub.add_parser("eval", help="在真实零件结果上核对 AI 解释")
    for p_ in (r, e):
        mode = p_.add_mutually_exclusive_group()
        mode.add_argument("--replay", type=Path, default=None)
        mode.add_argument("--record", type=Path, nargs="?", const=RECORDINGS_DIR, default=None)
        mode.add_argument("--live", action="store_true")
        p_.add_argument("--lang", choices=("zh", "en"), default="zh", help="报告与 AI 解释的语言（ADR-0096 第 3 步）")
        p_.add_argument("--provider", choices=("claude", "deepseek"), default=None,
                        help="经模型网关、只用这一家（ADR-0096 第 2 步）；不给则直连 Claude")
    a = ap.parse_args(argv)
    if a.cmd == "eval":
        c = _client(a)
        res = evaluate(c, model=_model(c, a), lang=a.lang)
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0 if res["passed"] else 1
    if a.cmd == "recheck":
        rec = json.loads(a.record.read_text(encoding="utf-8"))
        hist = [h for h in rec.get("history") or [] if a.revision in (None, h["revision"])]
        if not hist:
            print(f"改版记录里没有版次 {a.revision}", file=sys.stderr)
            return 2
        if a.result:
            res = json.loads(a.result.read_text(encoding="utf-8"))
        else:
            from analysis.fea import run_study

            res = run_study(json.loads(a.study.read_text(encoding="utf-8")))
            if res["status"] != "ok":
                print("没有算出：" + "；".join(res["messages"]), file=sys.stderr)
                return 2
        out = recheck(hist[-1], res, a.tol)
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0 if out["verdict"] == "pass" else 1
    study = json.loads(a.study.read_text(encoding="utf-8"))
    if a.result:
        result = json.loads(a.result.read_text(encoding="utf-8"))
    else:
        from analysis.fea import run_study

        result = run_study(study)
        if result["status"] != "ok":
            print("没有算出：" + "；".join(result["messages"]), file=sys.stderr)
            return 2
        a.study.with_suffix(".result.json").write_text(json.dumps(result, ensure_ascii=False) + "\n", encoding="utf-8")
    expl = None
    if a.explain:
        c = _client(a)
        expl = explain(result, c, model=_model(c, a), lang=a.lang)
    out = a.out or a.study.with_suffix(".docx")
    try:
        got = build(study, result, out, number=a.number, revision=a.revision, reason=a.reason, explanation=expl,
                    study_path=a.study, lang=a.lang)
    except ValueError as ex:
        print(f"没有出报告：{ex}", file=sys.stderr)
        return 2
    print(f"报告：{got['docx']}（出处账 {got['ledger'].name}，改版记录 {got['record'].name}）")
    if not a.no_pdf:
        pdf = to_pdf(Path(got["docx"]))
        print(f"PDF：{pdf}" if pdf else "本机没有 LibreOffice，只出了 Word")
    return 0


if __name__ == "__main__":
    sys.exit(main())

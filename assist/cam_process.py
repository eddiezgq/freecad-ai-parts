"""问渠CAM：AI 起草工艺（ADR-0104 第 2 节“AI 起草”、第 7 节数据规则；C1：车削、2.5 轴铣）。

分工：
- 程序定工序：按零件（阶梯轴的段、槽、螺纹、内孔；铣削的型腔、外轮廓、槽、孔）列出要做的工序，每道工序按几何条件从企业刀具库里筛出能用的刀
  （种类对、尺寸合适：型腔刀径不大于转角圆角的两倍、槽刀不宽于槽、螺纹刀螺距相同、钻头直径等于孔径……）。
- AI 只在候选里挑刀、在刀具样本给的范围里定切削参数、说明理由。
- 程序逐项核对 AI 的回答：不是候选的刀、超出样本范围的参数、样本没给范围的参数，一律不采用，改用规则值并写进 notes。
- 规则值：每道工序取候选里最合适的刀（铣刀取允许的最大直径），参数取样本范围的中间值，切深取样本最大切深与教学缺省值中小的那个；
  样本没有这个材料组的参数时用教学示意值，标“待确认”。
结果是一份可直接交给 `analysis.cam.run` 的设置，加上工艺卡要的工序表（每道工序：刀、参数、理由、核对结论）。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path

from analysis.cam import roughness as RG
from analysis.cam import toolprops as TP
from analysis.cam import tools as TL

PROMPT_VERSION = "cam-process/2"
DEFAULT_MODEL = "claude-sonnet-5-5"
TOOL_NAME = "draft_process"
SYSTEM_PROMPT = (
    "你是数控工艺员，帮人给一个零件起草加工工艺。程序已经列出了工序，并且按几何条件从企业刀具库里筛好了每道工序能用的刀，"
    "每把刀附有刀具样本给的切削参数范围。你只能：给每道工序从候选里挑一把刀；在这把刀的样本范围内定切削速度 vc、进给（车削每转进给 f，"
    "铣削每齿进给 fz）、切深 ap（不超过样本最大切深）；铣型腔还要给切宽占刀径的比例 stepover（不超过样本最大切宽 ÷ 刀径）；说明理由。"
    "不能用候选以外的刀，不能超出样本范围。粗加工偏效率、精加工偏质量；拿不准的写进理由请人核对。"
    "source_kind 填 llm。理由只写依据，不要写“已验证”“可直接上机”之类的话——程序要人核对、首件要空运行试切。"
)
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schema" / "cam-process-response.schema.json"
RESPONSE_SCHEMA = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))      # 契约只在这个文件里（ADR-0163 schema PR #916）
SOURCE_KINDS = ("rule", "llm", "learned", "human")
SRC_KINDS = ("rule", "teach", "ai", "learned", "human")                     # 每个数的出处（ADR-0163 第 2 节）


def _inline(node, defs):
    """把 $ref 展开（模型的工具定义里不带 $defs，各家支持不一）"""
    if isinstance(node, dict):
        if "$ref" in node:
            return _inline(defs[node["$ref"].rsplit("/", 1)[-1]], defs)
        return {k: _inline(v, defs) for k, v in node.items() if k not in ("$schema", "$id", "$defs", "title")}
    if isinstance(node, list):
        return [_inline(v, defs) for v in node]
    return node


TOOL_SCHEMA = _inline(RESPONSE_SCHEMA, RESPONSE_SCHEMA["$defs"])
# 教学示意值（同 analysis.cam.DEFAULT_CUT；样本没有该材料组时才用，标“待确认”）
TEACH = {"rough": {"vc": 120.0, "f": 0.3, "ap": 2.5}, "finish": {"vc": 150.0, "f": 0.15},
         "groove": {"vc": 80.0, "f": 0.05}, "thread": {"vc": 60.0}, "drill": {"vc": 20.0, "f": 0.12},
         "bore": {"vc": 100.0, "f": 0.15, "ap": 1.0}, "pocket": {"vc": 100.0, "fz": 0.04, "ap": 5.0, "stepover": 0.45},
         "contour": {"vc": 100.0, "fz": 0.04, "ap": 5.0}, "slot": {"vc": 25.0, "fz": 0.03, "ap": 1.0},
         "holes": {"vc": 20.0, "f": 0.12}, "face_groove": {"vc": 80.0, "f": 0.04}, "part": {"vc": 80.0, "f": 0.05},
         "cbore": {"vc": 100.0, "fz": 0.03, "ap": 2.0}, "csink": {"vc": 60.0, "f": 0.05}, "tap": {"vc": 10.0},
         "face": {"vc": 120.0, "fz": 0.08, "ap": 1.0}, "chamfer": {"vc": 80.0, "fz": 0.03},
         "adaptive": {"vc": 100.0, "fz": 0.04, "ap": 10.0, "stepover": 0.2},
         "rest": {"vc": 100.0, "fz": 0.03, "ap": 4.0, "stepover": 0.4}, "thread_mill": {"vc": 80.0, "fz": 0.03},
         "helix": {"vc": 100.0, "fz": 0.03, "ap": 1.0},
         "surface": {"vc": 120.0, "fz": 0.03, "ap": 1.0}, "waterline": {"vc": 120.0, "fz": 0.03, "ap": 1.0},
         "spot": {"vc": 20.0, "f": 0.05}, "ream": {"vc": 10.0, "f": 0.2}, "fine_bore": {"vc": 100.0, "f": 0.08},   # 点钻、铰孔、精镗孔 ADR-0288
         "back_bore": {"vc": 100.0, "f": 0.08},   # 背镗同精镗（ADR-0293）
         "thread_ext": {"vc": 80.0, "fz": 0.03}}  # 铣外螺纹同铣螺纹（ADR-0294）
FEED = {"rough": "f", "finish": "f", "groove": "f", "thread": None, "drill": "f", "bore": "f",
        "pocket": "fz", "contour": "fz", "slot": "fz", "holes": "f", "face_groove": "f", "part": "f",
        "cbore": "fz", "csink": "f", "tap": None, "face": "fz", "chamfer": "fz", "adaptive": "fz", "rest": "fz", "thread_mill": "fz", "helix": "fz", "surface": "fz", "waterline": "fz",
        "spot": "f", "ream": "f", "fine_bore": "f", "back_bore": "f", "thread_ext": "fz"}
HAS_AP = {"rough", "bore", "pocket", "contour", "slot", "cbore", "face", "adaptive", "rest", "helix", "surface", "waterline"}
TEACH_Z = {"pocket": 4, "contour": 4, "slot": 2, "face": 4, "cbore": 4, "chamfer": 2, "adaptive": 4, "rest": 4, "thread_mill": 3, "thread_ext": 3, "helix": 4, "surface": 2, "waterline": 2}   # 刀具库没写刃数时的教学示意值（标“待确认”）


class ProcessError(ValueError):
    pass


# ---------------- 工序与候选刀 ----------------

def _cands(lib, kinds, ok=lambda t: True, internal=False):
    """候选刀：种类对、条件对；内孔工序只要内孔刀（internal，镗刀种类本身算），外圆工序不要内孔刀（ADR-0113）"""
    def side_ok(t):
        inner = bool(t.get("internal")) or t["kind"] == "bore"
        return inner == internal
    return [t for t in lib["tools"] if t["kind"] in kinds and ok(t) and side_ok(t)]


def _rough_shape(t) -> bool:
    """粗车用刀尖角大的刀片：ISO 代号第一个字母 C（80°）、W（80°）、S（90°）；没写代号的（自建、示例）不限"""
    iso = (t.get("insert") or {}).get("iso") or ""
    return not iso or iso[0] in "CWS"


def operations(part: dict, lib: dict) -> list[dict]:
    """part：analysis.cam.run 的 turn 或 mill 设置（不含切削参数）。→ [{id, kind, title, cands: [刀具], geom}]"""
    ops = []
    if part["mode"] == "turn":
        ops += [{"id": "rough", "kind": "rough", "title": "粗车外圆", "cands": _cands(lib, {"turn"}, _rough_shape) or _cands(lib, {"turn"})},
                {"id": "finish", "kind": "finish", "title": "精车外圆", "cands": _cands(lib, {"turn"}),
                 "ra_um": part.get("finish_ra_um")}]
        for i, g in enumerate(part.get("grooves") or [], 1):
            w = float(g["width"])
            ops.append({"id": f"groove{i}", "kind": "groove", "title": f"切槽 宽 {w:g}", "geom": {"width": w},
                        "cands": _cands(lib, {"groove"}, lambda t, w=w: (t.get("insert") or {}).get("width_mm", 1e9) <= w + 1e-9
                                        and not t.get("face_groove"))})      # 端面槽刀不配外圆槽（ADR-0162 T5）
        for i, th in enumerate(part.get("threads") or [], 1):
            p = float(th["pitch"])
            inner = bool(th.get("internal"))
            d1 = float(th["d"]) - 1.0825 * p                     # 内螺纹小径：刀要进得去
            ops.append({"id": f"thread{i}", "kind": "thread", "title": (f"车内螺纹 M{float(th['d']):g}×{p:g}" if inner else f"车螺纹 M{float(th['d']):g}×{p:g}"),
                        "geom": {"pitch": p},
                        "cands": _cands(lib, {"thread_turn"}, lambda t, p=p, d1=d1, inner=inner: abs(t.get("pitch_mm", -1) - p) < 1e-9
                                        and (not inner or t.get("min_bore_mm", 0) <= d1 + 1e-9), internal=inner)
                        # 刀具库里的螺纹刀都没分内外（ADR-0113 以前的库）：照旧按螺距挑，算的时候不报内外
                        or (_cands(lib, {"thread_turn"}, lambda t, p=p: abs(t.get("pitch_mm", -1) - p) < 1e-9)
                            if inner and not any(t.get("internal") for t in lib["tools"] if t["kind"] == "thread_turn") else [])})
        for i, fg in enumerate(part.get("face_grooves") or [], 1):
            w = (float(fg["d_out"]) - float(fg["d_in"])) / 2
            fcands = _cands(lib, {"groove"}, lambda t, w=w: (t.get("insert") or {}).get("width_mm", 1e9) <= w + 1e-9
                            and TP.is_face_groove(t))                       # 只挑端面槽刀；没有就未知，不退而用外圆切槽刀（ADR-0162 T5）
            fit = [t for t in fcands if TP.first_cut(float(fg["d_in"]), float(fg["d_out"]), (t.get("insert") or {}).get("width_mm", 0.0),
                                                     t["face_groove"]["first_cut_d_mm"])[0] is not None]
            ops.append({"id": f"face_groove{i}", "kind": "face_groove", "title": f"端面槽 宽 {w:g}", "geom": {"width": w},
                        "cands": fit or fcands, "optional_tool": True})
        if part.get("parting"):
            ops.append({"id": "part", "kind": "part", "title": "切断", "cands": _cands(lib, {"groove"}, lambda t: not t.get("face_groove")),
                        "depth": _groove_depths(part).get("part")})
        b = part.get("bore")
        if b:
            dmin = min(float(d) for d, _ in b["segments"])
            ops.append({"id": "drill", "kind": "drill", "title": "钻孔", "geom": {"max_d": dmin},
                        "cands": _cands(lib, {"drill"}, lambda t, dmin=dmin: t.get("diameter_mm", 1e9) <= dmin - 1.0)})
            ops.append({"id": "bore", "kind": "bore", "title": "镗孔",
                        "cands": _cands(lib, {"bore", "turn"}, lambda t, dmin=dmin: t.get("min_bore_mm", 0) <= dmin + 1e-9, internal=True)})
    elif part["mode"] == "mill":
        for i, f in enumerate(part.get("features") or [], 1):
            k = f["type"]
            if k == "pocket":
                x0, y0, x1, y1 = f["rect"]
                half = min(x1 - x0, y1 - y0) / 2
                cr = float(f.get("corner_r", 0))
                lim = min(half, 2 * cr) if cr > 0 else half
                cands = _cands(lib, {"flat_endmill", "bull_endmill"}, lambda t, lim=lim: t.get("diameter_mm", 1e9) <= lim + 1e-9)
                short = False
                if not cands and cr > 0:
                    # 刀具库里没有刀径 ≤ 2×转角圆角的刀（16-④）：不再直接报“没有能用的刀”，退到放得进型腔的刀里取最小的，
                    # 转角清不到的事在起草说明里讲清楚（待确认）
                    cands = _cands(lib, {"flat_endmill", "bull_endmill"}, lambda t, half=half: t.get("diameter_mm", 1e9) <= half + 1e-9)
                    short = bool(cands)
                ops.append({"id": f"f{i}", "kind": "pocket", "title": "铣型腔",
                            "geom": {"max_d": lim, "feature": i - 1, **({"corner_r": cr} if cr > 0 else {})},
                            "corner_short": short, "cands": cands})
            elif k == "contour":
                ops.append({"id": f"f{i}", "kind": "contour", "title": "铣外轮廓", "geom": {"feature": i - 1},
                            "cands": _cands(lib, {"flat_endmill", "bull_endmill"}, lambda t: "diameter_mm" in t)})
            elif k == "slot":
                w = float(f["width"])
                ops.append({"id": f"f{i}", "kind": "slot", "title": f"铣槽 宽 {w:g}", "geom": {"width": w, "feature": i - 1},
                            "cands": _cands(lib, {"flat_endmill"}, lambda t, w=w: abs(t.get("diameter_mm", -1) - w) < 1e-9)})
            elif k == "holes":
                d = float(f["d"])
                dep = float(f.get("depth") or 0.0)
                same = _cands(lib, {"drill"}, lambda t, d=d: abs(t.get("diameter_mm", -1) - d) < 1e-9)
                # 刃长够孔深的才要（没写刃长的不筛）；都不够就留着，算的时候报
                deep = [t for t in same if t.get("flute_length_mm", 1e9) >= dep - 1e-9]
                ops.append({"id": f"f{i}", "kind": "holes", "title": f"钻孔 Ø{d:g}", "geom": {"d": d, "feature": i - 1, "depth": dep},
                            "cands": deep or same})
            else:
                raise ProcessError(f"第 {i} 个特征类型 {k!r} 不认识")
    else:
        raise ProcessError("AI 起草工艺只做车削（turn）和铣削（mill）")
    return ops


def _mid(rng):
    if not rng:
        return None
    lo, hi = rng.get("min"), rng.get("max")
    if lo is None or hi is None:
        return lo if hi is None else hi
    return round((lo + hi) / 2, 4)


def _nose(t):
    return (t.get("insert") or {}).get("nose_radius_mm", 0.0)


def corner_left_mm(r_tool: float, rho: float) -> float:
    """半径 r 的平底刀清 90° 凹转角（圆角半径 ρ）后，转角平分线上还剩的料厚 (r − ρ)(√2 − 1)（书命题 16.4.3）；r ≤ ρ 清得到，为 0"""
    return max(0.0, (r_tool - rho) * (math.sqrt(2.0) - 1.0))


def rest_cleanup(rough: dict, rho: float | None, ends: list[dict]) -> dict:
    """残料清角选刀（16-①④）：按型腔竖直转角的最小圆角 ρ 选，不是“小一号”。
    - 开粗刀半径 ≤ ρ：转角已清到，不加残料清角（need=False）；
    - 否则取刀具库里比开粗刀小、半径 ≤ ρ 的最大一把（最后一把，中间刀不选）；
    - 库里没有半径 ≤ ρ 的刀：取比开粗刀小的最小一把，写明每角还剩多少，状态待确认（unknown=True）；
    - ρ 没读出来（None）：保留“小一号”的老办法，写明转角圆角没读出来，待确认。
    → {"need", "tool", "left_mm", "unknown", "note"}"""
    d0 = float(rough["diameter_mm"])
    smaller = [t for t in ends if t.get("diameter_mm", 1e9) < d0 - 1e-9]
    if rho is None:
        t = max(smaller, key=lambda x: x["diameter_mm"]) if smaller else None
        return {"need": True, "tool": t, "left_mm": None, "unknown": True,
                "note": "残料清角：没读出型腔转角的圆角半径，按“小一号的刀”选，清到哪里待确认" if t
                else f"残料清角：刀具库里没有比 Ø{d0:g} 小的平底立铣刀"}
    if d0 / 2 <= rho + 1e-9:
        return {"need": False, "tool": None, "left_mm": 0.0, "unknown": False,
                "note": f"残料清角：开粗刀 Ø{d0:g} 的半径不大于转角圆角 R{rho:g}，转角已清到，不加残料清角"}
    fit = [t for t in smaller if t["diameter_mm"] / 2 <= rho + 1e-9]
    if fit:
        t = max(fit, key=lambda x: x["diameter_mm"])
        return {"need": True, "tool": t, "left_mm": 0.0, "unknown": False, "note": ""}
    if not smaller:
        left = corner_left_mm(d0 / 2, rho)
        return {"need": True, "tool": None, "left_mm": left, "unknown": True,
                "note": f"残料清角：刀具库里没有比 Ø{d0:g} 小的平底立铣刀，转角 R{rho:g} 清不到，每角还剩 {left:.3f} mm，待确认"}
    t = min(smaller, key=lambda x: x["diameter_mm"])
    left = corner_left_mm(t["diameter_mm"] / 2, rho)
    return {"need": True, "tool": t, "left_mm": left, "unknown": True,
            "note": f"残料清角：转角 R{rho:g} 清不到（刀具库里没有半径 ≤ {rho:g} 的平底立铣刀），取最小的 Ø{t['diameter_mm']:g}，"
                    f"每角还剩 {left:.3f} mm（按 90° 转角），待确认"}


def _rule_pick(op):
    """铣刀、钻头取允许的最大直径；粗车取刀尖圆角 ≤ 0.8 里最大的（刀尖强），精车取最小的（表面好、让刀小）"""
    c = op["cands"]
    if not c:
        return None
    if op["kind"] == "pocket" and op.get("corner_short"):          # 转角清不到：取最小的（每角剩料最少）
        return min(c, key=lambda t: (t.get("diameter_mm", 0), t.get("flute_length_mm", 0.0), t["id"]))
    if op["kind"] in ("pocket", "contour", "drill"):
        dmax = max(t.get("diameter_mm", 0) for t in c)
        return min((t for t in c if t.get("diameter_mm", 0) == dmax), key=lambda t: (t.get("flute_length_mm", 0.0), t["id"]))
    if op["kind"] == "holes":                          # 同一直径挑刃长最短的（刚性好；刃长不够的已经筛掉）
        return min(c, key=lambda t: (t.get("flute_length_mm", 0.0), t["id"]))
    if op["kind"] == "rough":
        # 先挑样本最大切深大的（粗车断屑槽），再取刀尖圆弧 ≤ 0.8 里最大的（通用粗车；太大的车端面过中心要多走 2r，小车床 X 负向行程不够）
        def ap_max(t):
            return max([c_.get("ap_max_mm", 0.0) for c_ in t.get("cutting") or [] if c_.get("iso_group") == op.get("iso")] or [0.0])
        return max(c, key=lambda t: (ap_max(t), _nose(t) <= 0.8 + 1e-9, _nose(t) if _nose(t) <= 0.8 + 1e-9 else -_nose(t)))
    if op["kind"] == "finish":
        return min(c, key=_nose)
    if op["kind"] in ("groove", "face_groove", "part"):
        # 切槽：不超过槽宽里最宽的（走刀次数少）；切断：最窄的（省料、切削力小）。全圆弧刀片（RE = 刃宽/2）槽底是圆的，
        # 有别的就不挑；同宽取刀尖圆弧最小的（槽底清角）
        def w(t):
            return (t.get("insert") or {}).get("width_mm", 0.0)
        sq = [t for t in c if not (w(t) > 0 and abs(2 * _nose(t) - w(t)) < 1e-9)] or c
        if op["kind"] == "part":
            # 切断（ADR-0119）：先挑能配上切深够的同家刀杆的，再挑切断专用的
            dep = op.get("depth")
            if dep is not None:
                sq = [t for t in sq if _groove_holder(t, dep) is not None] or sq
            sq = [t for t in sq if (t.get("insert") or {}).get("cutoff_only")] or sq
        else:
            # 切槽：切断专用的刀片槽底切不平，有别的就不挑（ADR-0119）
            sq = [t for t in sq if not (t.get("insert") or {}).get("cutoff_only")] or sq
        best = (min if op["kind"] == "part" else max)(w(t) for t in sq)
        return min((t for t in sq if w(t) == best), key=lambda t: (_nose(t), t["id"]))
    return c[0]


def _op_of(op) -> str | None:
    """这道工序用样本的哪种工况（ADR-0162 T1）：铣槽 slot、面铣 face、型腔 / 外轮廓等 side；车削、钻孔不分"""
    return TL.operation_for(op.get("kind"))


def _entry(op, tool, iso):
    return TL.cutting_for(tool, iso, _op_of(op)) if tool else None


def _no_entry_text(op, tool, iso) -> str:
    """样本里找不到这道工序要的条目时怎么说：铣槽没有铣槽条目（有别的工况的）不借用，写明"""
    o = _op_of(op)
    have = TL.other_operations(tool, iso)
    if o and tool.get("kind") in TL.MILL_CUT_KINDS and have:
        return (f"刀 {tool['id']} 的样本没给{TL.OP_NAME.get(o, o)}参数（只有{'、'.join(TL.OP_NAME.get(h, h) for h in have)}的），"
                f"不借用别的工况的点，用教学示意值，待确认")
    return f"刀 {tool['id']} 的样本没有 {iso} 组的参数，用教学示意值，待确认"


def _rule_params(op, tool, iso):
    """规则值：样本中间值；切深取样本最大与教学缺省的小者、不低于样本下限（T3）；样本没有这个材料组 / 这个工况时用教学示意值（unknown）"""
    teach = dict(TEACH[op["kind"]])
    c = _entry(op, tool, iso)
    if c is None:
        return teach, "unknown"
    out = {"vc": _mid(c.get("vc_m_min"))}
    fk = FEED[op["kind"]]
    if fk:
        out[fk] = _mid(c.get("fz_mm" if fk == "fz" else "f_mm_rev"))
        if out[fk] is None:
            out[fk] = teach[fk]
    if op["kind"] in HAS_AP:
        ap_t = teach["ap"]
        out["ap"] = min(ap_t, c["ap_max_mm"]) if "ap_max_mm" in c else ap_t
        if "ap_min_mm" in c and out["ap"] < c["ap_min_mm"]:
            out["ap"] = c["ap_min_mm"]                   # 断屑槽的切深下限：规则值不低于它（起草不给断不了屑的切深）
    if op["kind"] in ("pocket", "adaptive", "rest"):
        d = tool["diameter_mm"]
        out["stepover"] = min(teach["stepover"], c["ae_max_mm"] / d) if "ae_max_mm" in c else teach["stepover"]
    return out, "pass"


def nominal_ae(op, part, tool, params):
    """这道工序的名义切宽 mm（切屑变薄补偿用）；算不出就是 None（不补偿，也不假装补偿过）。
    铣槽：槽宽 = 刀径；型腔：stepover × 刀径；外轮廓：同 analysis.cam 的算法（离毛坯边的距离，不超过刀径）"""
    d = tool.get("diameter_mm")
    if not d:
        return None
    if op["kind"] == "slot":
        return float(d)
    if op["kind"] == "pocket" and params.get("stepover"):
        return float(params["stepover"]) * float(d)
    if op["kind"] == "contour":
        try:
            f = part["features"][op["geom"]["feature"]]
            x0, y0, x1, y1 = (float(v) for v in f["rect"])
            b = [float(v) for v in part["stock"]["box"]]
            return max(0.1, min(float(d), x0 - b[0], y0 - b[1], b[2] - x1, b[3] - y1))
        except (KeyError, TypeError, ValueError, IndexError):
            return None
    return None


def thin_chip(op, tool, iso, params, ae):
    """切屑变薄补偿（ADR-0162 T2、书推论 32.3.3）：样本参数是在参考切宽 ref_ae_mm 下给的；实际 a_e 更窄时
    f_z = f_z0·hex(ref_ae)/hex(a_e)（a_e < D/2），上限仍是样本的 f_z 上限；a_e 比参考切宽宽时只提醒。
    → (补偿后的参数, 说明[])；样本没给 ref_ae_mm、a_e 算不出、或不是每齿进给的工序：原样返回，缺的写成未知"""
    p = dict(params)
    notes = []
    c = _entry(op, tool, iso)
    if "fz" not in p or c is None or ae is None or not tool.get("diameter_mm"):
        return p, notes
    d = float(tool["diameter_mm"])
    ref = c.get("ref_ae_mm")
    if ref is None:
        if ae / d < 0.5 - 1e-9:
            notes.append(f"{op['title']}：样本没给参考切宽 ref_ae_mm，切屑变薄没补偿（a_e 约 {ae:g} mm，最大切屑厚度只有 f_z 的 "
                         f"{TL.hex_factor(ae, d):.0%}），待确认")
        return p, notes
    if ae > ref + 1e-9:
        notes.append(f"{op['title']}：a_e {ae:g} mm 比样本给这组参数时的参考切宽 {ref:g} mm 宽，参数是按更窄的切宽给的，切屑比样本本意厚，待确认")
        return p, notes
    new = TL.thin_chip_fz(p["fz"], ref, ae, d)
    cap = (c.get("fz_mm") or {}).get("max")
    if new <= p["fz"] * (1 + 1e-9):
        return p, notes
    capped = cap is not None and new > cap + 1e-12
    if capped:
        new = cap
    new = round(new, 5)
    if new > p["fz"]:
        notes.append(f"{op['title']}：a_e {ae:g} mm 比样本参考切宽 {ref:g} mm 窄，按切屑变薄把 f_z {p['fz']:g} → {new:g}"
                     + ("（到样本 f_z 上限为止）" if capped else ""))
        p["fz"] = new
    elif capped:
        notes.append(f"{op['title']}：a_e {ae:g} mm 比样本参考切宽 {ref:g} mm 窄，切屑变薄要补偿，但 f_z {p['fz']:g} 已是样本上限，"
                     "没法再加，最大切屑厚度比样本本意薄")
    return p, notes


def _part_stock_d(part):
    """车削毛坯直径（同 analysis.cam.turn_context：stock_d_mm，没给按最大直径 + 4 取整）；读不出 → None"""
    if part.get("stock_d_mm"):
        return float(part["stock_d_mm"])
    ds = [float(d) for d, _L in part.get("segments") or []] + [float(d) for _t, d in part.get("profile") or []]
    return float(math.ceil(max(ds) + 4)) if ds else None


def _fit_power(part, tool, iso, p):
    """粗车参数按机床主轴降到 80% 以内（Kienzle，ADR-0059；M49 P1 包 C，书 F.4.3 第 1、2 条）：
    先看扭矩（毛坯直径上 M = F_c·d/2000）：扭矩受限时降 v_c 没用，先降 f、再降 a_p，都不低于样本下限；
    再看功率：先降 vc、再降 f。机床没写效率按 η = 1 算（只保证不必然超额定，实际还要按实机效率核）。够不着就照原样，算的时候报出来"""
    from analysis.cam import machines
    from analysis.cam import power as PW

    r = PW.row(part.get("kienzle")) if part.get("kienzle") else None
    try:
        m = machines.get(part["machine"])
    except Exception:  # noqa: BLE001
        return p, []
    c = TL.cutting_for(tool, iso) or {}
    if r is None or "power_kw" not in m or not c.get("vc_m_min") or not c.get("f_mm_rev"):
        return p, []
    k11, mc = float(r["kc11_mpa"]), float(r["mc"])
    eff = m.get("eff", 1.0)
    kr = float((tool.get("insert") or {}).get("cutting_edge_angle_deg") or 90.0)
    q, notes = dict(p), []
    d = _part_stock_d(part)
    if m.get("torque_nm") and d:
        tlim = 0.8 * float(m["torque_nm"]) * eff                  # 允许的切削扭矩 N·m

        def torque(x):
            return PW.turning_force_n(k11, mc, x["ap"], x["f"], kr) * d / 2000.0

        if torque(q) > tlim:
            s = PW.turning_force_n(k11, mc, 1.0, 1.0, kr)          # F_c = s · a_p · f^(1−m_c)
            q["f"] = max(c["f_mm_rev"]["min"], math.floor((tlim * 2000.0 / d / (s * q["ap"])) ** (1 / (1 - mc)) * 1000) / 1000)
            if torque(q) > tlim:
                ap_min = float((c.get("ap_mm") or {}).get("min") or 0.0)
                q["ap"] = max(ap_min, math.floor(tlim * 2000.0 / d / (s * q["f"] ** (1 - mc)) * 100) / 100)
            notes.append(f"粗车：Ø{d:g} 上按 {m['name']} 主轴最大扭矩 {m['torque_nm']:g} N·m 的 80% 把 f {p['f']:g} → {q['f']:g}、"
                         f"ap {p['ap']:g} → {q['ap']:g}（扭矩受限，降 vc 没用；不低于样本下限）")
    lim = 0.8 * m["power_kw"] * eff                            # 允许的切削功率
    if PW.turning_kw(k11, mc, q["ap"], q["f"], q["vc"], kr) > lim:
        q0 = dict(q)
        s = PW.turning_kw(k11, mc, 1.0, 1.0, 1.0, kr)            # P = s · a_p · f^(1−m_c) · v_c
        q["vc"] = round(max(c["vc_m_min"]["min"], lim / (s * q["ap"] * q["f"] ** (1 - mc))), 1)
        if PW.turning_kw(k11, mc, q["ap"], q["f"], q["vc"], kr) > lim:
            q["f"] = round(max(c["f_mm_rev"]["min"], (lim / (s * q["ap"] * q["vc"])) ** (1 / (1 - mc))), 3)
        notes.append(f"粗车：按 {m['name']} 主电机 {m['power_kw']:g} kW 的 80% 把 vc {q0['vc']:g} → {q['vc']:g}、"
                     f"f {q0['f']:g} → {q['f']:g}（不低于样本下限）")
    if notes and "eff" not in m:
        notes.append(f"粗车：{m['name']} 的机床文件没写传动效率，上面按效率 1 算，实际还要按实机效率核")
    return (q, notes) if notes else (p, [])


def _bad(op, k, v, rule_v, why):
    return f"{op['title']}：AI 给的 {k}={v!r} 不采用（{why}），用规则值 {rule_v:g}"


def _check(op, tool, iso, p):
    """AI 给的参数逐项核对；返回 (采用的参数, notes)。
    先查是不是有限的正数（TOOL_SCHEMA 写的是 number，模型回答经 JSON 解析可能是字符串、布尔、NaN），不是就不采用、用规则值并写明。
    样本范围按这道工序的工况取（铣槽用铣槽条目）；切深低于样本下限（断屑槽断不了屑）同样不采用；
    速度与进给同时偏高（寿命）只提醒、不换值"""
    rule, _ = _rule_params(op, tool, iso)
    fk = FEED[op["kind"]]
    keep, notes = {}, []
    o = _op_of(op)
    items = {"vc": p.get("vc")}
    if fk:
        items[fk] = p.get(fk)
    if op["kind"] in HAS_AP:
        items["ap"] = p.get("ap")
    for k, v in items.items():
        if v is None:
            keep[k] = rule[k]
            continue
        if not TL.positive_number(v):
            keep[k] = rule[k]
            notes.append(_bad(op, k, v, rule[k], "不是大于 0 的有限数"))
            continue
        res = TL.check_cutting(tool, iso, operation=o, **{k: float(v)})
        lower = [i for i in res if i.get("item") == "切深下限"]
        res = [i for i in res if i.get("item") != "切深下限"]
        verdict = TL.verdict(res)
        if verdict == "pass":
            keep[k] = float(v)
            for i in lower:
                notes.append(f"{op['title']}：{i['text']}，待确认")
        else:
            keep[k] = rule[k]
            why = next((i["text"] for i in res if i["level"] != "pass"), "样本没给范围")
            notes.append(f"{op['title']}：AI 给的 {k}={v:g} 不采用（{why}），用规则值 {rule[k]:g}")
    if op["kind"] == "pocket":
        so = p.get("stepover")
        c = _entry(op, tool, iso) or {}
        cap = c["ae_max_mm"] / tool["diameter_mm"] if "ae_max_mm" in c else None
        if so is not None and not TL.positive_number(so):
            keep["stepover"] = rule["stepover"]
            notes.append(_bad(op, "stepover", so, rule["stepover"], "不是大于 0 的有限数"))
        elif so is None or cap is None or not (0 < so <= cap + 1e-12):
            keep["stepover"] = rule["stepover"]
            if so is not None:
                notes.append(f"{op['title']}：AI 给的 stepover={so:g} 不采用（样本最大切宽 ÷ 刀径 = {cap if cap is None else round(cap, 4)}），"
                             f"用 {rule['stepover']:g}")
        else:
            keep["stepover"] = float(so)
    return keep, notes


def combo_notes(op, tool, iso, params) -> list[str]:
    """速度与进给的组合核对（车刀）：同时偏高提醒寿命；不换值，写进起草说明"""
    c = _entry(op, tool, iso)
    if c is None or "vc" not in params or "f" not in params:
        return []
    it = TL.combo_item(tool, c, params["vc"], params["f"])
    return [f"{op['title']}：{it['text']}，待确认"] if it else []


def finish_by_ra(op, tool, iso, params, ra_um):
    """精车进给按表面粗糙度（书 F.32.3 第 6 条、式 32.5.1）：理论 Ra（刀尖圆弧）不超过 ra_um 的最大进给 × 0.8 余量，
    进给取它与样本范围里小的那个；样本下限都做不到这个 Ra 时，进给取样本下限并写明达不到（待确认）。
    → (参数, notes, 未核对的说明, 达不到)；没有 Ra 要求时写“没按 Ra 核对”（unchecked），不静默"""
    p = dict(params)
    if ra_um is None:
        re = (tool.get("insert") or {}).get("nose_radius_mm")
        txt = f"{op['title']}：没给表面粗糙度要求（finish_ra_um），进给没按 Ra 核对"
        if re and p.get("f") and p["f"] <= 2 * re:
            txt += f"（f {p['f']:g} 在刀尖圆弧 {re:g} 上的理论 Ra 约 {RG.ra_um(p['f'], re):.2f} μm）"
        return p, [], [txt], False
    if not TL.positive_number(ra_um):
        return p, [f"{op['title']}：表面粗糙度要求 {ra_um!r} 不是大于 0 的有限数，没按 Ra 核对进给，待确认"], [], False
    re = _nose(tool)
    if not re or re <= 0:
        return p, [f"{op['title']}：刀 {tool['id']} 没写刀尖圆弧，Ra {ra_um:g} μm 没法核对，待确认"], [], False
    fmax = round(RG.MARGIN * RG.f_for_ra(float(ra_um), re), 4)
    c = _entry(op, tool, iso) or {}
    fmin = (c.get("f_mm_rev") or {}).get("min")
    if p["f"] <= fmax + 1e-12:
        return p, [], [], False
    if fmin is not None and fmax < fmin - 1e-12:
        p["f"] = fmin
        return p, [(f"{op['title']}：Ra {ra_um:g} μm 要求进给 ≤ {fmax:g} mm/r（刀尖圆弧 {re:g}，含 0.8 余量），低于样本下限 {fmin:g}；"
                    f"进给只能取样本下限 {fmin:g}，达不到这个粗糙度，待确认（换刀尖圆弧更大的刀片）")], [], True
    old = p["f"]
    p["f"] = fmax
    return p, [f"{op['title']}：Ra {ra_um:g} μm 要求进给 ≤ {fmax:g} mm/r（刀尖圆弧 {re:g}，理论 Ra 的闭式 × 0.8 余量），f {old:g} → {fmax:g}"], [], False


def _ai_ops(ti, notes):
    """模型回答的整体结构：按 TOOL_SCHEMA 查 ops 是数组、每项是带字符串 id 的对象；
    同一道工序回答两次只采用第一次，后面的写进 notes（不悄悄覆盖）。结构不对返回 {}（整份按规则起草）"""
    if not isinstance(ti, dict):
        notes.append("AI 回答格式不对（不是对象），整份按规则起草")
        return {}
    raw = ti.get("ops")
    if not isinstance(raw, list):
        notes.append(f"AI 回答格式不对（ops 应是数组，收到 {type(raw).__name__}），整份按规则起草")
        return {}
    ai = {}
    for n, o in enumerate(raw, 1):
        if not isinstance(o, dict) or not isinstance(o.get("id"), str):
            notes.append(f"AI 回答的第 {n} 项格式不对（要是带 id 的对象），不采用")
            continue
        if o["id"] in ai:
            notes.append(f"AI 回答里工序 {o['id']} 出现了不止一次，只采用第一次的回答，第 {n} 项不采用")
            continue
        extra = sorted(set(o) - set(TOOL_SCHEMA["properties"]["ops"]["items"]["properties"]))
        if extra:
            notes.append(f"AI 回答里工序 {o['id']} 有不认识的项 {', '.join(map(str, extra))}，不采用这些项")
        ai[o["id"]] = o
    return ai


# ---------------- AI 文字上卡的规矩（ADR-0163 第 4 节） ----------------

TEXT_RULES = json.loads((Path(__file__).resolve().parent / "cam_text_rules.json").read_text(encoding="utf-8"))


def _sentences(text: str) -> list[str]:
    out = []
    for part in re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]*", text):
        out += [x for x in re.split(r"(?<=\.)\s+", part) if x]
    return out


def ai_text(text, limit: int, what: str) -> tuple[str, list[str]]:
    """AI 写的一段文字 → (上卡的文字, notes)。删去含禁用说法的句子（写明原因），超长截断并注明（不静默丢）。
    已截断过的文字再过一遍不变（工艺卡出卡时再查一次）"""
    if not isinstance(text, str) or not text.strip():
        return "", []
    notes = []
    mark = TEXT_RULES["truncated"]
    body = text.removesuffix(mark)
    keep = []
    for s in _sentences(body):
        low = s.lower()
        hit = next((p for p in TEXT_RULES["phrases"]["zh"] if p in s), None) or \
            next((p for p in TEXT_RULES["phrases"]["en"] if p in low), None)
        if hit:
            notes.append(f"{what}：AI 写的一句话含保证或免核对一类的说法，已删去（程序要人核对，首件要空运行、试切；原文在 AI 记录里）")
        else:
            keep.append(s)
    out = "".join(keep).strip()
    if len(out) > limit or text.endswith(mark):
        out = out[:limit] + mark
    return out, notes


# ---------------- 起草者、认证、出处（ADR-0163 第 1、2 节） ----------------

def _validator(part: str):
    from jsonschema import Draft202012Validator

    sch = {**RESPONSE_SCHEMA["$defs"][part], "$defs": RESPONSE_SCHEMA["$defs"]} if part else RESPONSE_SCHEMA
    return Draft202012Validator(sch)


def _finite(x) -> bool:
    if isinstance(x, bool):
        return True
    if isinstance(x, (int, float)):
        return math.isfinite(x)
    if isinstance(x, dict):
        return all(_finite(v) for v in x.values())
    if isinstance(x, list):
        return all(_finite(v) for v in x)
    return True


def source_of(ti, resp, notes) -> tuple[str, dict | None]:
    """起草者类型与模型信息。没报类型当 llm（cam-process/1 的客户端），报错了也当 llm，都写 notes"""
    sk = ti.get("source_kind") if isinstance(ti, dict) else None
    if sk is None and isinstance(resp, dict):
        sk = resp.get("source_kind")
    if sk is None:
        notes.append("客户端没报来源类型，按大模型（llm）记")
        sk = "llm"
    elif sk not in SOURCE_KINDS:
        notes.append(f"客户端报的来源类型 {sk!r} 不认识（rule / llm / learned / human），按大模型（llm）记")
        sk = "llm"
    model = ti.get("model") if isinstance(ti, dict) else None
    if model is not None:
        from jsonschema import Draft202012Validator

        errs = list(Draft202012Validator(RESPONSE_SCHEMA["properties"]["model"]).iter_errors(model))
        if errs:
            notes.append(f"回答里的模型信息格式不对（{errs[0].message}），不采用")
            model = None
    return sk, model


def drafter(sk: str, model: dict | None, resp: dict) -> str:
    """工艺卡“起草”栏：真实起草者。学习型不写提示词，大模型写提示词版本与响应号"""
    if sk == "learned":
        m = model or {}
        h = (m.get("sha256") or "")[:8]
        return f"学习型推荐（{m.get('name', '没报名字')}{' ' + m['version'] if m.get('version') else ''}{'，模型 ' + h if h else '，没报模型哈希'}）"
    if sk == "rule":
        return "规则（起草客户端）"
    if sk == "human":
        return f"人工起草（{(model or {}).get('name') or '没报姓名'}）"
    name = (model or {}).get("name") or resp.get("model", "")
    return (f"AI（{resp.get('provider', '模拟' if resp.get('simulated') else '')} {name}，"
            f"提示词 {PROMPT_VERSION}，响应 {resp.get('id', '')}）")


RANGE_PARAM = {"vc_m_min": "vc", "f_mm_rev": "f", "fz_mm": "fz", "fz_mm_tooth": "fz", "ap_mm": "ap", "stepover": "stepover"}


def cert_check(cert, *, part: dict, tool: dict, params: dict, records: list | None, model_sha: str | None) -> dict:
    """一条认证 → {"cert": 原样, "status": pass | unknown, "why": [...]}。不合格的认证在调用前已丢弃。
    pass 只说“认证在本作业适用”；参数照样逐项核对（认证不免核对）"""
    why = []
    dom = cert.get("domain") or {}
    if "material" in dom and dom["material"] != part.get("kienzle"):
        why.append(f"认证的材料是 {dom['material']}，本零件是 {part.get('kienzle') or '没写'}")
    grade = ((tool.get("insert") or {}).get("grade") or tool.get("grade"))
    if "tool_grade" in dom and dom["tool_grade"] != grade:
        why.append(f"认证的刀片牌号是 {dom['tool_grade']}，本刀是 {grade or '没写'}")
    if "machine" in dom and dom["machine"] != part.get("machine"):
        why.append(f"认证的机床是 {dom['machine']}，本作业是 {part.get('machine') or '没写'}")
    for k, (lo, hi) in (dom.get("ranges") or {}).items():
        pk = RANGE_PARAM.get(k)
        if pk is None:
            why.append(f"认证适用范围里的 {k} 认不出")
        elif pk not in params:
            why.append(f"认证适用范围有 {k}，本工序没有这个参数")
        elif not (lo <= params[pk] <= hi):
            why.append(f"{pk} = {params[pk]:g} 在认证范围 {lo:g}–{hi:g} 以外")
    fp = cert["fingerprint"]
    if model_sha is not None and fp["model_sha256"] != model_sha:
        why.append("认证里的模型哈希与回答报的模型哈希不同")
    if records is None:
        why.append("没给企业的加工记录集，标定指纹复算不了")
    else:
        from analysis.cam import record as RC

        if len(records) != fp["n"] or RC.set_digest(records) != fp["calib_sha256"]:
            why.append(f"标定指纹在企业加工记录集（{len(records)} 条）里复算不出")
    return {"cert": cert, "status": "unknown" if why else "pass", "why": why}


def rule_src(op, tool, iso) -> dict:
    """规则值每个数的出处：样本给的 rule，教学示意值 teach"""
    params, status = _rule_params(op, tool, iso)
    if status != "pass":
        return {k: "teach" for k in params}
    c = _entry(op, tool, iso) or {}
    teach = TEACH[op["kind"]]
    out = {"vc": "rule"}
    fk = FEED[op["kind"]]
    if fk:
        out[fk] = "rule" if _mid(c.get("fz_mm" if fk == "fz" else "f_mm_rev")) is not None else "teach"
    if "ap" in params:
        out["ap"] = "rule" if params["ap"] in (c.get("ap_max_mm"), c.get("ap_min_mm")) and params["ap"] != teach.get("ap") else "teach"
    if "stepover" in params:
        out["stepover"] = "rule" if "ae_max_mm" in c and params["stepover"] != teach.get("stepover") else "teach"
    return out


# ---------------- AI 请求与回答的记录（ADR-0163 第 3 节） ----------------

def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def ai_log_append(path, request: dict, resp: dict, source_kind: str, *, now=None) -> str:
    """追加一条到 <作业名>.cam-ai.jsonl（只追加；每条带上一条的哈希）；返回这一条的 SHA-256。企业数据，不进仓库"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    prev = None
    if path.exists():
        lines = [x for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if lines:
            prev = hashlib.sha256(lines[-1].encode("utf-8")).hexdigest()
    entry = {"time": (now or datetime.now(UTC)).isoformat(timespec="seconds"), "prompt_version": PROMPT_VERSION,
             "request": request, "request_sha256": _sha(request), "response": resp,
             "provider": resp.get("provider", "模拟" if resp.get("simulated") else ""), "model": resp.get("model", ""),
             "response_id": resp.get("id", ""), "source_kind": source_kind, "prev_sha256": prev}
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True, default=str)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def ai_log_has(path, response_id: str) -> bool:
    """工艺卡“起草”栏的响应号能不能在 AI 记录里找到"""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, TypeError):
        return False
    for x in lines:
        try:
            if json.loads(x).get("response_id") == response_id:
                return True
        except ValueError:
            continue
    return False


# ---------------- 起草 ----------------

def build_request(part, ops, iso, *, model=DEFAULT_MODEL, note=""):
    def rng(c, k):
        r = c.get(k)
        return f"{r.get('min', '')}–{r.get('max', '')}" if r else "—"

    lines = []
    for op in ops:
        lines.append(f"工序 {op['id']}：{op['title']}")
        for t in op["cands"]:
            c = _entry(op, t, iso)
            spec = (f"vc {rng(c, 'vc_m_min')} m/min，f {rng(c, 'f_mm_rev')} mm/r，fz {rng(c, 'fz_mm')} mm，"
                    f"ap {c.get('ap_min_mm', '—')}–{c.get('ap_max_mm', '—')} mm，ae ≤ {c.get('ae_max_mm', '—')} mm"
                    + (f"（样本参考切宽 {c['ref_ae_mm']:g} mm）" if "ref_ae_mm" in c else "")) if c else (
                f"样本没给{TL.OP_NAME.get(_op_of(op), '')}参数，不借用别的工况的点" if _op_of(op) == "slot" and TL.other_operations(t, iso)
                else f"样本没有 {iso} 组参数")
            dia = f" Ø{t['diameter_mm']:g}" if "diameter_mm" in t else ""
            lines.append(f"  - 刀 {t['id']}（{t.get('name', t['kind'])}{dia}）：{spec}")
        if not op["cands"]:
            lines.append("  - （刀具库里没有能用的刀）")
    user = (f"零件：{part.get('item') or '零件'}，加工方式 {part['mode']}，材料组 ISO {iso}"
            + (f"（{part.get('kienzle')}）" if part.get("kienzle") else "") + "\n\n" + "\n".join(lines)
            + (f"\n\n使用者说明：{note.strip()}" if note.strip() else ""))
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM_PROMPT, "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交工艺草稿", "input_schema": TOOL_SCHEMA}}


class FakeClient:
    """测试用：返回给定的工具输入（模拟 LLM）"""

    def __init__(self, tool_input: dict):
        self.tool_input = tool_input

    def complete(self, request: dict) -> dict:
        self.request = request
        return {"id": "fake", "tool_input": copy.deepcopy(self.tool_input), "simulated": True}


def draft(part: dict, iso: str, lib: dict | None = None, client=None, *, note: str = "", model: str = DEFAULT_MODEL,
          tool_lengths: dict | None = None, ai_log=None, records: list | None = None) -> dict:
    """→ {"setup": 交给 analysis.cam.run 的设置, "card": [工序表], "notes": [...], "by", "source_kind", "explanation", "ai"}

    ai_log：AI 记录文件（<作业名>.cam-ai.jsonl）；用了客户端就追加一条（ADR-0163 第 3 节）。没给路径时 notes 写明、卡上写“AI 记录缺失”。
    records：企业的 cam-record/1 记录集（学习型认证的标定指纹在这里复算；没给 → 认证未知）。"""
    lib = lib or TL.load()
    ops = operations(part, lib)
    for op in ops:                                     # 有这个材料组样本参数的刀优先（厂商库里同一类刀片按断屑槽分材料组）
        has = [t for t in op["cands"] if _entry(op, t, iso) is not None]
        op["cands"] = has or op["cands"]
        op["iso"] = iso
    missing = [op["title"] for op in ops if not op["cands"] and not op.get("optional_tool")]
    if missing:
        raise ProcessError("刀具库里没有能用的刀：" + "、".join(missing) + "——先在刀具库里加刀")
    by_op = {}
    notes: list[str] = []
    unchecked: list[str] = []
    ai = {}
    by = "规则（没有用 AI）"
    sk = "rule"
    explanation = "每道工序取候选里最合适的刀，参数取刀具样本范围的中间值"
    ai_info = None
    mdl = None
    take_cert = False
    if client is not None:
        model = getattr(client, "model", None) or model
        request = build_request(part, ops, iso, model=model, note=note)
        resp = client.complete(request)
        resp = resp if isinstance(resp, dict) else {}
        ti = resp.get("tool_input")
        sk, mdl = source_of(ti, resp, notes)
        ai = _ai_ops(ti, notes)
        explanation = ti.get("explanation", "") if isinstance(ti, dict) else ""
        if not isinstance(explanation, str):
            notes.append("AI 回答的说明不是文字，不采用")
            explanation = ""
        explanation, n0 = ai_text(explanation, TEXT_RULES["max_explanation_chars"], "总说明")
        notes += n0
        by = drafter(sk, mdl, resp)
        take_cert = True
        if sk == "learned" and not (mdl or {}).get("sha256"):
            notes.append("学习型推荐没报模型文件哈希：认证一律不收（参数照逐项核对）")
            take_cert = False
        ai_info = {"request_sha256": _sha(request), "response_id": resp.get("id", ""), "source_kind": sk, "log": None, "log_sha256": None}
        if ai_log is not None:
            ai_info["log"] = str(ai_log)
            ai_info["log_sha256"] = ai_log_append(ai_log, request, resp, sk)
        else:
            notes.append("AI 记录没写（没给记录文件）：工艺卡“起草”栏会标“AI 记录缺失”")
        for k in set(ai) - {op["id"] for op in ops}:
            notes.append(f"AI 回答里的工序 {k} 不存在，不采用")
    ai_src = {"llm": "ai", "learned": "learned", "human": "human", "rule": "rule"}.get(sk, "ai")
    for op in ops:
        if not op["cands"]:                            # 刀具库里没有端面槽刀（ADR-0162 T5）：未知，不退而用外圆切槽刀
            notes.append(f"{op['title']}：刀具库里没有端面槽刀（刀具要写 face_groove 和第一刀直径范围），端面槽不用外圆切槽刀，用教学示意值，待确认")
            by_op[op["id"]] = {"op": op, "tool": None, "params": dict(TEACH[op["kind"]]), "status": "unknown", "reason": "",
                               "src": {k: "teach" for k in TEACH[op["kind"]]}, "cert": None}
            continue
        a = ai.get(op["id"])
        cand = {t["id"]: t for t in op["cands"]}
        tool, reason = None, ""
        if a is not None:
            tool = cand.get(a.get("tool")) if isinstance(a.get("tool"), str) else None
            if tool is None:
                # 刀不采用：这道工序 AI 给的参数和理由是对那把刀说的，一并不采用（第 35 章③）
                notes.append(f"{op['title']}：AI 选的刀 {a.get('tool')} 不在候选里（{', '.join(cand)}），按规则选；"
                             "AI 给的参数和理由也不采用")
                a = None
            else:
                reason, n1 = ai_text(a.get("reason"), TEXT_RULES["max_reason_chars"], op["title"])
                notes += n1
        elif client is not None:
            notes.append(f"{op['title']}：AI 没给，按规则起草")
        tool = tool or _rule_pick(op)
        params, status = _rule_params(op, tool, iso)
        if a is not None and status == "pass":
            params, n2 = _check(op, tool, iso, a)
            notes += n2
        elif status == "unknown":
            notes.append(f"{op['title']}：{_no_entry_text(op, tool, iso)}")
        if status == "pass":
            params, n4 = thin_chip(op, tool, iso, params, nominal_ae(op, part, tool, params))    # 切屑变薄补偿（T2）
            notes += n4
            if op["kind"] == "finish":                                                           # 精车进给按 Ra（32-⑥）
                params, n5, u5, unreachable = finish_by_ra(op, tool, iso, params, op.get("ra_um"))
                notes += n5
                unchecked += u5
                if unreachable:
                    status = "unknown"
            if part["mode"] == "turn":
                notes += combo_notes(op, tool, iso, params)                                     # 速度与进给的组合（32-③）
        if op["kind"] == "pocket" and op.get("corner_short") and tool.get("diameter_mm"):
            cr = op["geom"]["corner_r"]
            left = corner_left_mm(tool["diameter_mm"] / 2, cr)
            notes.append(f"{op['title']}：转角圆角 R{cr:g}，刀具库里没有刀径 ≤ {2 * cr:g} 的平底立铣刀；取放得进去的最小一把 Ø{tool['diameter_mm']:g}，"
                         f"每个转角还剩 {left:.3f} mm（按 90° 转角、(R − ρ)(√2 − 1)），待确认")
            status = "unknown"
        if op["kind"] == "rough" and part["mode"] == "turn" and status == "pass":   # AI 给的参数与规则值一样过功率这一关（P0-3）
            params, n3 = _fit_power(part, tool, iso, params)
            if a is not None and n3:
                n3 = [f"{op['title']}：AI 给的参数功率超了，已按功率下调——" + n3[0], *n3[1:]]
            notes += n3
        rs = rule_src(op, tool, iso)                                   # 每个数的出处：AI 给的数原样采用了才算 AI 的，其余是程序定的
        src = {k: (ai_src if a is not None and TL.positive_number(a.get(k)) and float(a[k]) == v else rs.get(k, "rule"))
               for k, v in params.items()}
        cert = None
        if a is not None and "cert" in a:
            errs = list(_validator("cert").iter_errors(a["cert"])) if take_cert else []
            if take_cert and (errs or not _finite(a["cert"])):
                e0 = errs[0] if errs else None
                where = "/".join(map(str, e0.absolute_path)) if e0 is not None else ""
                notes.append(f"{op['title']}：认证格式不对（{where + ' ' if where else ''}{e0.message if e0 else '有非有限数'}），整个不收，参数照逐项核对")
            elif take_cert:
                cert = cert_check(a["cert"], part=part, tool=tool, params=params, records=records,
                                  model_sha=(mdl or {}).get("sha256"))
                if cert["status"] != "pass":
                    notes.append(f"{op['title']}：认证判未知——" + "；".join(cert["why"]))
        by_op[op["id"]] = {"op": op, "tool": tool, "params": params, "status": status, "reason": reason, "src": src, "cert": cert}
    setup = _setup(part, by_op, tool_lengths or {}, notes)
    card = [{"id": v["op"]["id"], "title": v["op"]["title"], "tool": v["tool"]["id"] if v["tool"] else "",
             "tool_name": v["tool"].get("name", "") if v["tool"] else "",
             "params": v["params"], "status": v["status"], "reason": v["reason"], "src": v["src"],
             **({"reason_by": "ai"} if v["reason"] else {}),
             **({"cert": v["cert"]} if v["cert"] else {})} for v in by_op.values()]
    from analysis import cam as _cam

    try:                                               # 装夹草稿（ADR-0188，书 31 章⑤）：和刀具一样只是草稿，人确认（apply_fixture）才写进作业
        fixture = _cam.fixture_draft(setup)
    except (_cam.SetupError, ValueError) as exc:
        fixture = {"kind": None, "status": "unknown", "text": [f"装夹草稿起草不了：{exc}"]}
    if fixture["status"] != "draft":                   # 起草不了的写进说明；起草好的在 fixture 里给人确认
        notes += [f"装夹草稿：{t}" for t in fixture["text"]]
    return {"setup": setup, "card": card, "notes": notes, "unchecked": unchecked, "by": by, "source_kind": sk,
            "explanation": explanation, "iso_group": iso, "ai": ai_info, "fixture": fixture}


def _groove_holder(tool, depth):
    """厂商样本的切槽、切断刀片配同一家、能装这个系列、切深够的切槽刀杆（ADR-0118、0119）；配不上返回 None"""
    from analysis.cam import holders as HD

    ins = tool.get("insert") or {}
    src = tool.get("source") or {}
    if tool.get("kind") != "groove" or tool.get("internal") or not ins.get("width_mm") or src.get("kind") != "catalog":
        return None
    return HD.pick_groove(float(ins["width_mm"]), depth, ref=src.get("ref"), code=ins.get("iso"), edges=ins.get("edges"))


def turn_holder(tool, bore_d=None, depth=None) -> dict | None:
    """车刀没写刀杆：按刀片代号从刀杆库配一把——外圆车刀配外圆刀杆（ADR-0112）；内孔刀（镗刀种类或 internal）给了孔径就配镗杆（ADR-0114）；
    外圆切槽刀（厂商样本的）给了槽深就按刃宽和槽深配同一家的切槽刀杆（ADR-0118）。外螺纹刀、铣刀不配"""
    from analysis.cam import holders as HD

    h0 = tool.get("holder") or {}
    if tool.get("face_groove"):                                   # 端面槽刀不配外圆切槽刀杆（ADR-0162 T5）
        return None
    if h0.get("iso5608") or h0.get("iso6261") or h0.get("vendor_code") or h0.get("profile_mm"):
        return None
    inner = bool(tool.get("internal")) or tool.get("kind") == "bore"
    iso = (tool.get("insert") or {}).get("iso") or ""
    if inner and tool.get("kind") == "thread_turn" and bore_d:   # 内螺纹刀片配螺纹镗杆（ADR-0115）
        h = HD.pick_thread_bar(iso, float(bore_d))
    elif inner and tool.get("kind") in ("bore", "turn") and bore_d:
        h = HD.pick(iso, bore_d=float(bore_d))
    elif not inner and tool.get("kind") == "turn":
        h = HD.pick(iso)
    elif (not inner and tool.get("kind") == "groove" and (tool.get("insert") or {}).get("width_mm") and depth is not None
          and (tool.get("source") or {}).get("kind") == "catalog"):
        # 不知道槽深（如 FreeCAD 面板里按刀号配）不配：配错了槽深不够的刀杆反而报错；刀座各家不通用，只配同一家样本的刀杆
        h = _groove_holder(tool, depth)
    else:
        return None
    return HD.as_tool_holder(h) if h else None


def _groove_depths(part) -> dict:
    """槽深、切断深度（配切槽刀杆用，ADR-0118）；零件设置有毛病算不出来时不给（计算时会报出来）"""
    from analysis import cam as C
    from analysis.cam import machines

    if not (part.get("grooves") or part.get("parting")):
        return {}
    try:
        return C.groove_depths(part, machines.get(part["machine"]))
    except Exception:  # noqa: BLE001
        return {}


def _setup(part, by_op, lengths, notes):
    s = copy.deepcopy(part)
    s.pop("finish_ra_um", None)                        # 起草的输入，不是计算设置
    ms = s.setdefault("machine_sim", {})
    mtools = ms.setdefault("tools", {})

    def T(n, tool, bore_d=None, depth=None):
        e = {"tool": tool["id"]}
        if tool["id"] in lengths:
            e["length_mm"] = float(lengths[tool["id"]])
        hd = turn_holder(tool, bore_d, depth)
        if hd:
            e["holder"] = hd
            notes.append(f"T{n}（{tool['id']}）没写刀杆，按刀片配 {hd.get('iso5608') or hd.get('iso6261') or hd.get('vendor_code')}"
                         "（刀杆库，起草配的，ADR-0112）")
        elif bore_d and not (tool.get("holder") or {}) and (tool.get("insert") or {}).get("iso"):
            notes.append(f"T{n}（{tool['id']}）：刀杆库里没有能进 Ø{float(bore_d):g} 孔的镗杆，镗杆没配（ADR-0114）")
        elif depth is not None and tool.get("kind") == "groove" and not (tool.get("holder") or {}) and not tool.get("internal"):

            w = (tool.get("insert") or {}).get("width_mm")
            ref = (tool.get("source") or {}).get("ref")
            if w and ref and _groove_holder(tool, None) is not None:   # 有装得上的刀杆，只是槽深都不够
                notes.append(f"T{n}（{tool['id']}）：刀杆库里装得上刃宽 {float(w):g} 的切槽刀杆最大槽深都不到 {depth:.3f} mm，刀杆没配（ADR-0118）")
        mtools[str(n)] = e

    if part["mode"] == "turn":
        gdepth = _groove_depths(part)
        r, f = by_op["rough"], by_op["finish"]
        s["cut"] = {"rough": {k: r["params"][k] for k in ("vc", "f", "ap")}, "finish": {k: f["params"][k] for k in ("vc", "f")}}
        T(1, r["tool"])
        T(2, f["tool"])
        for i, g in enumerate(s.get("grooves") or [], 1):
            v = by_op[f"groove{i}"]
            g["cut"] = {k: v["params"][k] for k in ("vc", "f")}
            g["tool_w"] = float((v["tool"].get("insert") or {}).get("width_mm", g["width"]))
            T(3, v["tool"], depth=gdepth.get("groove"))
        for i, th in enumerate(s.get("threads") or [], 1):
            v = by_op[f"thread{i}"]
            th["cut"] = {"vc": v["params"]["vc"]}
            T(7 if th.get("internal") else 4, v["tool"],
              float(th["d"]) - 1.0825 * float(th["pitch"]) if th.get("internal") else None)   # 内螺纹：镗杆要进得了小径
        for i, fg in enumerate(s.get("face_grooves") or [], 1):
            v = by_op[f"face_groove{i}"]
            fg["cut"] = {k: v["params"][k] for k in ("vc", "f")}
            if v["tool"] is None:                      # 没有端面槽刀：不配刀（整机仿真里 T9 报没对应刀具库）
                continue
            fg["tool_w"] = float((v["tool"].get("insert") or {}).get("width_mm", (fg["d_out"] - fg["d_in"]) / 2))
            fg["first_cut_d_mm"] = dict(v["tool"]["face_groove"]["first_cut_d_mm"])     # 第一刀放进范围与槽的交集（T5）
            T(9, v["tool"])
        if s.get("parting"):
            v = by_op["part"]
            s["parting"]["cut"] = {k: v["params"][k] for k in ("vc", "f")}
            s["parting"].setdefault("tool_w", float((v["tool"].get("insert") or {}).get("width_mm", 3.0)))
            T(8, v["tool"], depth=gdepth.get("part"))
        if s.get("bore"):
            d, b = by_op["drill"], by_op["bore"]
            s["bore"]["drill_d"] = float(d["tool"]["diameter_mm"])
            s["bore"]["drill_cut"] = {"vc": d["params"]["vc"], "f": d["params"]["f"]}   # 不写 peck：深孔按 3 倍径规则啄钻（书 9 章⑤）
            s["bore"]["cut"] = {"vc": b["params"]["vc"], "f": b["params"]["f"], "ap": b["params"]["ap"], "f_finish": b["params"]["f"]}
            T(5, d["tool"])
            T(6, b["tool"], s["bore"]["drill_d"])                # 镗刀先伸进钻出来的孔：镗杆最小孔径不大于钻头直径
    else:
        for i, f in enumerate(s["features"], 1):
            v = by_op[f"f{i}"]
            t = v["tool"]
            f["tool_d"] = float(t["diameter_mm"])
            p = v["params"]
            if f["type"] == "holes":
                f["cut"] = {"vc": p["vc"], "f": p["f"]}
                if t.get("tip_angle_deg") and not f.get("tip_angle_deg"):      # 顶角随选中的钻头（ADR-0174：全径深要加钻尖长度）
                    f["tip_angle_deg"] = float(t["tip_angle_deg"])
            else:
                z = t.get("flutes")
                if z is None:
                    z = TEACH_Z[f["type"]]
                    notes.append(f"{v['op']['title']}：刀 {t['id']} 没写刃数，按教学示意值 {z} 刃算进给，待确认")
                c = {"vc": p["vc"], "fz": p["fz"], "z": int(z), "ap": p["ap"]}
                if f["type"] == "pocket":
                    c["stepover"] = p["stepover"]
                    if TP.entry_for(t) == "helix":     # 刀不能过中心或没写：型腔螺旋下刀（ADR-0162 T4）
                        f["entry"] = "helix"
                        notes.append(f"{v['op']['title']}：刀 {t['id']} 不能过中心，型腔用螺旋下刀" if t.get("center_cutting") is False
                                     else f"{v['op']['title']}：刀 {t['id']} 没写能否过中心（center_cutting），按不能过中心处理，型腔用螺旋下刀，待确认")
                ent = _entry(v["op"], t, v["op"].get("iso")) if v["status"] == "pass" else None
                for src, dst in (("ap_max_mm", "ap_max"), ("ae_max_mm", "ae_max"), ("ref_ae_mm", "ref_ae")):
                    if ent and src in ent:                      # 样本的切深、切宽上限与参考切宽：analysis.cam 的 mill 模式逐段核对（ADR-0162 T2）
                        c[dst] = ent[src]
                if ent and "ap_max_mm" in ent and t.get("flute_length_mm"):
                    c["flute_len"] = float(t["flute_length_mm"])      # 窄切宽放宽切深时刃长封顶（ADR-0176）
                f["cut"] = c
            T(i, t)
    return s


def as_json(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, indent=1)

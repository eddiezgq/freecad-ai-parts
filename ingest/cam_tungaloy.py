"""问渠CAM 刀具库：泰珂洛（Tungaloy）ISO-EcoTurn 车刀片样本 → cam-tool/1（ADR-0106 Q4b 第三批）。

按 ADR-0040 只收公开样本里的参数，不转存样本文档、图片。样本 PDF 放 data/raw/cam/tungaloy/（不入 git），
在 data/sources.yaml 的 tungaloy 下登记网址与 SHA-256。本模块只读 PDF 的文字（pdftotext -layout），不调用 AI、不联网。

- 尺寸表：每行“代号（带断屑槽） … RE IC S D1”，收 RE（刀尖圆弧）、IC（内切圆）。行里没印尺寸的代号不收。
  *NMA 平面刀片（代号不带断屑槽）按样本的“无断屑槽”条件。
  PDF 页码与样本印的页码相同。
- 标准切削条件（第 58、59 页）：按断屑槽、材质给 ap、f、vc。每个代号有哪些材质，样本用符号标，文字抽不出来，
  所以按断屑槽取同一材料组各材质的合集：ap 上限取大，f、vc 取最小到最大。
  切深下限 ap_min_mm（ADR-0162 T3）取这些材质样本 ap 范围下端的最小值（断屑槽在更浅的切深断不了屑）。
  P：取“中碳钢、合金钢”一栏；M：三栏全范围（样本子标题照印为碳钢）；K：灰铸铁一栏；S：钛合金、镍基合金两栏全范围。
- 不写刀具材料（同一断屑槽有硬质合金也有金属陶瓷）、不写主偏角和刀杆（取决于刀杆，样本没有刀杆表）。

刀杆（ADR-0112，综合样本 2020–2021 C 部分“外圆车削”）：表头 H B LF LH HF WF RE 的行收进 cam-holder/1——
代号（R/L 拆成两把）、能装的刀片（“CN/GN**1204” → 前两位 CN、GN，尺寸位 1204）、h、b、l1、刀头长 LH、刀尖高 HF、刀尖偏距 WF、标准刀尖圆弧 RE。
代号不合 ISO 5608 写法（缺长度字母或刀片位）的行不收；页码按样本印的 C 页。

螺纹刀片（综合样本 2023–2024 E 部分 TungThread，ISO 米制 60°）：外螺纹右手刀片（代号 ..ER..ISO，含 -B、-M），收 IC、RE、螺距（表里螺距一栏，
与代号里的螺距位核对）、牙型角 60°；切削速度照 E067 TungThread 表，按材料组取各材质、各硬度行的合集（不收 CBN 牌号 BX330，这些刀片没有），
每转进给 = 螺距。内螺纹右手刀片（..IR..ISO）按 ADR-0113 标 internal（最小孔径看刀杆，刀片表里没有，不写）；左手刀片不收。

内孔镗杆（ADR-0114，综合样本 2020–2021 D 部分“内孔车削”）：表头 DMIN DCONMS WF LF LH 的行收进 cam-holder/1（use = internal）——
ISO 6261 代号（R/L 拆开）、杆径 DCONMS、最小孔径 DMIN、刀尖到杆轴线 WF、全长 LF、刀头长 LH、能装的刀片、标准刀尖圆弧 RE；
刀片尺寸位带字母的（如 09T3）、代号里的杆径与 DCONMS 对不上的不收；页码按样本印的 D 页。

螺纹镗杆（ADR-0115，E 部分）：表头带 DMIN DCONMS WF LF LH 的页里“代号 DMIN DCONMS WF LF LH … nnIR…”的行，代号是厂家写法（vendor_code，R/L 拆开），
按螺纹刀片尺寸位（行尾 nnIR 的 nn）配。

整体硬质合金钻头（ADR-0106 Q4b 第九批）：钻削样本 2023–2024（J 部分）SolidDrill DSW-DE3 / DE5 / DI5 / DI8 的尺寸表（J044–J047：DC、柄径 DCONMS、
有效长 LU、刃长 LCF、全长 OAL，顶角 140°）；切削条件照 SolidDrill DSW/DSM 样本的“标准切削条件”（外冷 DE、内冷 DI 两张表，按直径段 ø3–6、6–10、10–12/16）：
P 取碳钢（C > 0.3，C45）一行，M 不锈钢，K 灰铸铁，N 铝合金，S 钛合金与耐热合金两行的合集，H 高硬钢（~40HRC）。
直径正好在段界（6、10）的取相邻两段的合集。刃数样本没印，不写。

命令：python -m ingest.cam_tungaloy data/raw/cam/tungaloy --out analysis/cam/libraries/tungaloy.json \
      --holders-out analysis/cam/libraries/tungaloy-holders.json
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SOURCE = "tungaloy"
PDF = "TR426-C_IsoEcoTurn_Apr.2026-0423.pdf"
COND_PAGES = (58, 59)
# 材质 → 材料组（第 58 页都是 P；第 59 页 M、K、S 按材质分）
GRADE_GROUP = {"T9205": "P", "T9215": "P", "T9225": "P", "NS9530": "P", "GT9530": "P", "AT9530": "P",
               "T6215": "M", "T6225": "M", "AH6225": "M", "AH6235": "M", "T515": "K", "AH8015": "S"}
ROW = re.compile(r"\b([A-Z]{4}\d{6}[A-Z]?-[A-Z0-9]+|[A-Z]{3}A\d{6}[A-Z]?)(?![-A-Z0-9])[^\n]*?\s(\d+(?:\.\d+)?) +(\d+(?:\.\d+)?) +(\d+(?:\.\d+)?) +(\d+(?:\.\d+)?) *$",
                 re.MULTILINE)
_R = r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)"
COND = re.compile(r"(?:^|\s)([A-Z]{2,3}|无断屑槽)\s+([A-Z]{1,2}\d{3,4})\s+" + _R + r"\s+" + _R + r"\s+" + _R
                  + r"(?:\s+(?:" + _R + r"|-))?(?:\s+(?:" + _R + r"|-))?\s*$", re.MULTILINE)


HOLDER_PDF = "GC_2020-2021_CN_C_Ex.Turning.pdf"
_N = r"(\d+(?:\.\d+)?)"
HOLDER_ROW = re.compile(r"\b([A-Z]{4})(R/L|R|L|N)(\d{4}[A-Z]\d{2}(?:\d{2})?[A-Z]?(?:-[A-Z0-9]+)?)\s+" + r"\s+".join([_N] * 7)
                        + r"\s+([A-Z]{2}(?:/[A-Z]{2})*)\*\*(\d{4})")
HOLDER_HEAD = re.compile(r"\bH\s+B\s+LF\s+LH\s+HF\s+WF\s+RE")


THREAD_PDF = "GC_2023-2024_CN_E_ThreadingTool.pdf"
THREAD_ROW = re.compile(r"(?:^|\s)(\d{1,2})\s+(\d+(?:\.\d+)?)\s+R\s+((\d{1,2})ER(\d{2,3})ISO(?:-[A-Z]+)?)(?![-A-Z0-9])[^\n]*?\s"
                        r"(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)", re.MULTILINE)
IR_CODE = re.compile(r"\b((\d{1,2})IR(\d{2,3})ISO(?:-[A-Z]+)?)(?![-A-Z0-9])[^\n]*?\s(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+"
                     r"(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)")
ROW_HEAD = re.compile(r"(?:^|\s)(\d{1,2})\s+(\d+(?:\.\d+)?)\s+R\s")
# E067 TungThread 切削速度（m/min）：各材料组取各材质、各硬度行的合集（BX330 是 CBN，ISO 米制刀片表里没有，不算）
THREAD_VC = {"P": (60.0, 200.0), "M": (50.0, 130.0), "K": (50.0, 150.0), "N": (100.0, 500.0), "S": (10.0, 80.0), "H": (10.0, 30.0)}
THREAD_VC_PAGE = "E067"


BAR_PDF = "GC_2020-2021_CN_D_Int.Turning.pdf"
BAR_HEAD = re.compile(r"DMIN\s+DCONMS\s+WF\s+LF\s+LH")
BAR_ROW = re.compile(r"\b([A-Z]\d{2}[A-Z])-([A-Z]{4})(R/L|R|L)(\d{2}(?:\d{2})?(?:-[A-Z0-9]+)?)\s+" + r"\s+".join([_N] * 5)
                     + r"[^\n]*?\s(\d+(?:\.\d+)?)\s+([A-Z]{2}(?:/[A-Z]{2})*)\*\*(\d{4})")


TBAR_ROW = re.compile(r"\b([A-Z]{2,5})(R/L|R|L)(\d{3,4}[A-Z]\d{2}[A-Z0-9-]*)\s+" + r"\s+".join([_N] * 5) + r"[^\n]*?\s(\d{2})I[RL]")


DRILL_PDF = "GC_2023-2024_CN_Drilling-1.pdf"
DSW_PDF = "SolidDrill_DSW-DSM.pdf"
DRILL_ROW = re.compile(r"\b(DSW\d{3}-\d{3}-\d{2}D([EI])(\d))\s+(\d+(?:\.\d+)?)\s+\S+\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+"
                       r"(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)")
# DSW 标准切削条件（SolidDrill DSW/DSM 样本）：{冷却: {材料组: [(直径段下, 上, vc 下, vc 上, f 下, f 上), …]}}；S 是钛合金、耐热合金两行合集
_DSW = {
    "E": {"P": [(3, 6, 40, 90, 0.15, 0.3), (6, 10, 50, 120, 0.15, 0.35), (10, 12, 60, 130, 0.2, 0.4)],
          "M": [(3, 6, 20, 40, 0.05, 0.2), (6, 10, 30, 50, 0.1, 0.25), (10, 12, 30, 60, 0.1, 0.3)],
          "K": [(3, 6, 40, 90, 0.15, 0.3), (6, 10, 50, 95, 0.2, 0.4), (10, 12, 50, 100, 0.2, 0.5)],
          "N": [(3, 6, 40, 90, 0.15, 0.3), (6, 10, 50, 100, 0.2, 0.4), (10, 12, 50, 100, 0.2, 0.5)],
          "S": [(3, 6, 10, 40, 0.03, 0.2), (6, 10, 10, 40, 0.05, 0.25), (10, 12, 10, 40, 0.07, 0.4)],
          "H": [(3, 6, 20, 40, 0.05, 0.15), (6, 10, 20, 40, 0.05, 0.15), (10, 12, 20, 40, 0.05, 0.2)]},
    "I": {"P": [(3, 6, 50, 130, 0.15, 0.3), (6, 10, 70, 160, 0.15, 0.35), (10, 12, 80, 170, 0.2, 0.4)],
          "M": [(3, 6, 25, 75, 0.05, 0.2), (6, 10, 50, 100, 0.1, 0.25), (10, 12, 50, 120, 0.1, 0.3)],
          "K": [(3, 6, 80, 140, 0.15, 0.3), (6, 10, 100, 160, 0.2, 0.4), (10, 12, 100, 180, 0.2, 0.5)],
          "N": [(3, 6, 60, 200, 0.15, 0.3), (6, 10, 60, 200, 0.2, 0.4), (10, 12, 60, 200, 0.2, 0.5)],
          "S": [(3, 6, 10, 60, 0.03, 0.2), (6, 10, 10, 80, 0.05, 0.25), (10, 12, 10, 80, 0.07, 0.4)],
          "H": [(3, 6, 20, 50, 0.05, 0.15), (6, 10, 30, 60, 0.05, 0.15), (10, 12, 30, 60, 0.05, 0.2)]},
}


class TungaloyError(ValueError):
    pass


def page_text(pdf: Path, page: int) -> str:
    return subprocess.run(["pdftotext", "-layout", "-f", str(page), "-l", str(page), str(pdf), "-"],
                          check=True, capture_output=True, text=True).stdout


def page_count(pdf: Path) -> int:
    out = subprocess.run(["pdfinfo", str(pdf)], check=True, capture_output=True, text=True).stdout
    return int(re.search(r"Pages:\s+(\d+)", out).group(1))


def dims_rows(text: str) -> list[dict]:
    """尺寸表的行 → [{code, re, ic, s, d1}]（RE IC S D1 四列都印了才收）"""
    return [{"code": c, "re": float(a), "ic": float(b), "s": float(s), "d1": float(d)} for c, a, b, s, d in ROW.findall(text)]


def cond_rows(text: str) -> list[dict]:
    """标准切削条件的行 → [{breaker, grade, ap, f, vc: [(lo, hi) | None, …]}]（vc 按样本各栏，从左到右；“-” 记 None）"""
    out = []
    for m in COND.finditer(text):
        g = m.groups()
        vcs = [(float(g[6]), float(g[7]))]
        for i in (8, 10):
            vcs.append((float(g[i]), float(g[i + 1])) if g[i] is not None else None)
        out.append({"breaker": g[0], "grade": g[1], "ap": (float(g[2]), float(g[3])), "f": (float(g[4]), float(g[5])), "vc": vcs})
    return out


def _cols(group: str, vcs: list) -> list:
    if group == "P":
        return [vcs[1]]                       # 中碳钢、合金钢
    if group == "K":
        return [vcs[0]]                       # 灰铸铁
    return [v for v in vcs if v is not None]  # M：三栏全范围；S：钛合金、镍基合金


def cutting_table(rows: list[dict]) -> dict[str, dict[str, dict]]:
    """断屑槽 → 材料组 → 各材质都适用的范围 {vc, f, ap_max, ap_min, grades}。
    同一断屑槽、同一材料组样本按材质分行给条件；刀具库一把刀片不分材质，所以取各材质的**交集**——任选一种材质都在样本范围内
    （书 32 章④：原来取合集，TM 的 P 组中点 260 超过 T9225 的上限）。交集为空的材料组不收。"""
    per: dict = {}
    for r in rows:
        grp = GRADE_GROUP.get(r["grade"])
        if grp is None:
            raise TungaloyError(f"不认识的材质 {r['grade']}（断屑槽 {r['breaker']}）")
        cols = [c for c in _cols(grp, r["vc"]) if c is not None]
        if not cols:
            continue
        g = per.setdefault((r["breaker"], grp), {}).setdefault(r["grade"], {"vc": [1e9, 0.0], "f": [1e9, 0.0], "ap": [1e9, 0.0]})
        g["vc"] = [min(g["vc"][0], *(c[0] for c in cols)), max(g["vc"][1], *(c[1] for c in cols))]   # 同一材质各材料栏取合集
        g["f"] = [min(g["f"][0], r["f"][0]), max(g["f"][1], r["f"][1])]
        g["ap"] = [min(g["ap"][0], r["ap"][0]), max(g["ap"][1], r["ap"][1])]
    out: dict = {}
    for (brk, grp), gs in per.items():
        vc = [max(g["vc"][0] for g in gs.values()), min(g["vc"][1] for g in gs.values())]
        f = [max(g["f"][0] for g in gs.values()), min(g["f"][1] for g in gs.values())]
        ap_max = min(g["ap"][1] for g in gs.values())
        ap_min = max(g["ap"][0] for g in gs.values())
        if vc[0] > vc[1] or f[0] > f[1] or ap_max <= 0:
            continue
        out.setdefault(brk, {})[grp] = {"vc": vc, "f": f, "ap_max": ap_max, "ap_min": ap_min, "grades": sorted(gs)}
    return out


def build(raw: Path) -> dict:
    pdf = raw / PDF
    if not pdf.exists():
        raise TungaloyError(f"没有样本 {pdf}")
    conds = []
    for p in COND_PAGES:
        conds += cond_rows(page_text(pdf, p))
    table = cutting_table(conds)
    if not table:
        raise TungaloyError("标准切削条件读不出来")
    tools, seen = [], set()
    for page in range(1, page_count(pdf) + 1):
        if page in COND_PAGES:
            continue
        for r in dims_rows(page_text(pdf, page)):
            if r["code"] in seen:
                continue
            seen.add(r["code"])
            breaker = r["code"].split("-", 1)[1] if "-" in r["code"] else "无断屑槽"   # *NMA：平面刀片，样本按“无断屑槽”给条件
            t = {"id": "TG-" + r["code"], "name": f"泰珂洛 {r['code']} 车刀片", "kind": "turn",
                 "insert": {"iso": r["code"], "nose_radius_mm": r["re"], "inscribed_circle_mm": r["ic"]}}
            src = f"尺寸 {page}"
            cut = table.get(breaker)
            if cut:
                t["cutting"] = [{"iso_group": g, "vc_m_min": {"min": e["vc"][0], "max": e["vc"][1]},
                                 "f_mm_rev": {"min": e["f"][0], "max": e["f"][1]}, "ap_max_mm": e["ap_max"],
                                 **({"ap_min_mm": e["ap_min"]} if 0 < e["ap_min"] <= e["ap_max"] else {})}
                                for g, e in sorted(cut.items(), key=lambda kv: "PMKS".index(kv[0]))]
                src += f"；切削条件 58–59（断屑槽 {breaker} 各材质的交集：" + "；".join(f"{g} 组 {'、'.join(e['grades'])}" for g, e in sorted(cut.items(), key=lambda kv: "PMKS".index(kv[0]))) + "，任选一种都在样本范围内）"
            t["source"] = {"kind": "catalog", "ref": SOURCE, "page": src}
            tools.append(t)
    if not tools:
        raise TungaloyError("尺寸表读不出来")
    if (raw / THREAD_PDF).exists():
        tools += build_threads(raw)
    tools += build_drills(raw)
    return {"format": "cam-tool/1", "name": "泰珂洛 车刀片、螺纹刀片、整体钻头（样本参数）", "tools": tools}


def holder_rows(text: str) -> list[dict]:
    """外圆刀杆表的行（这一页要有 H B LF LH HF WF RE 表头）→ [{code, hands, h, b, lf, lh, hf, wf, re, codes, size}]"""
    if not HOLDER_HEAD.search(text):
        return []
    out = []
    for m in HOLDER_ROW.finditer(text):
        g = m.groups()
        h, b, lf, lh, hf, wf, re_ = (float(v) for v in g[3:10])
        hands = ["R", "L"] if g[1] == "R/L" else [g[1]]
        out.append({"base": g[0], "rest": g[2], "hands": hands, "h": h, "b": b, "lf": lf, "lh": lh, "hf": hf, "wf": wf, "re": re_,
                    "codes": g[10].split("/"), "size": g[11]})
    return out


def bar_rows(text: str) -> list[dict]:
    """镗杆表的行（这一页要有 DMIN DCONMS WF LF LH 表头）→ [{head, style, hands, rest, dmin, dcon, wf, lf, lh, re, codes, size}]"""
    if not BAR_HEAD.search(text):
        return []
    out = []
    for m in BAR_ROW.finditer(text):
        g = m.groups()
        out.append({"head": g[0], "style": g[1], "hands": ["R", "L"] if g[2] == "R/L" else [g[2]], "rest": g[3],
                    "dmin": float(g[4]), "dcon": float(g[5]), "wf": float(g[6]), "lf": float(g[7]), "lh": float(g[8]),
                    "re": float(g[9]), "codes": g[10].split("/"), "size": g[11]})
    return out


def build_bars(raw: Path) -> list[dict]:
    from analysis.cam import holders as HD

    pdf = raw / BAR_PDF
    if not pdf.exists():
        return []
    out, seen = [], set()
    for page in range(1, page_count(pdf) + 1):
        for r in bar_rows(page_text(pdf, page)):
            for hand in r["hands"]:
                code = f"{r['head']}-{r['style']}{hand}{r['rest']}"
                if code in seen:
                    continue
                seen.add(code)
                try:
                    p = HD.parse6261(code)
                except HD.HolderError:
                    continue
                if p["bar_d_mm"] != r["dcon"]:
                    continue                                     # 代号里的杆径与表对不上：不收
                out.append({"id": "TG-" + code, "name": f"泰珂洛 {code} 内孔镗杆", "iso6261": code, "use": "internal",
                            "insert": {"codes": r["codes"], "size": r["size"]}, "f_mm": r["wf"], "l1_mm": r["lf"],
                            "head_mm": r["lh"], "bar_d_mm": r["dcon"], "min_bore_mm": r["dmin"], "nose_radius_mm": r["re"],
                            "source": {"kind": "catalog", "ref": SOURCE, "page": f"D{page:03d}"}})
    return out


def thread_bar_rows(text: str) -> list[dict]:
    if "DMIN" not in text:
        return []
    out = []
    for m in TBAR_ROW.finditer(text):
        g = m.groups()
        out.append({"head": g[0], "hands": ["R", "L"] if g[1] == "R/L" else [g[1]], "rest": g[2], "dmin": float(g[3]),
                    "dcon": float(g[4]), "wf": float(g[5]), "lf": float(g[6]), "lh": float(g[7]), "ts": g[8]})
    return out


def build_thread_bars(raw: Path) -> list[dict]:
    pdf = raw / THREAD_PDF
    if not pdf.exists():
        return []
    out, seen = [], set()
    for page in range(1, page_count(pdf) + 1):
        for r in thread_bar_rows(page_text(pdf, page)):
            for hand in r["hands"]:
                code = f"{r['head']}{hand}{r['rest']}"
                if code in seen:
                    continue
                seen.add(code)
                out.append({"id": "TG-" + code, "name": f"泰珂洛 {code} 螺纹镗杆", "vendor_code": code, "use": "internal",
                            "insert": {"thread_size": r["ts"]}, "f_mm": r["wf"], "l1_mm": r["lf"], "head_mm": r["lh"],
                            "bar_d_mm": r["dcon"], "min_bore_mm": r["dmin"], "source": {"kind": "catalog", "ref": SOURCE, "page": f"E{page:03d}"}})
    return out


def drill_rows(text: str) -> list[dict]:
    return [{"code": g[0], "cool": g[1], "ld": int(g[2]), "dc": float(g[3]), "dcon": float(g[4]), "lu": float(g[5]), "lcf": float(g[6]),
             "oal": float(g[7])} for g in DRILL_ROW.findall(text)]


def drill_cutting(cool: str, dc: float) -> list[dict]:
    """DSW 切削条件：按冷却方式和直径段；直径正好在段界的取相邻两段合集"""
    out = []
    for g, rows in _DSW[cool].items():
        hit = [r for r in rows if r[0] - 1e-9 <= dc <= r[1] + 1e-9]
        if not hit:
            continue
        out.append({"iso_group": g, "vc_m_min": {"min": float(min(r[2] for r in hit)), "max": float(max(r[3] for r in hit))},
                    "f_mm_rev": {"min": min(r[4] for r in hit), "max": max(r[5] for r in hit)}})
    return out


def build_drills(raw: Path) -> list[dict]:
    pdf = raw / DRILL_PDF
    if not pdf.exists() or not (raw / DSW_PDF).exists():
        return []
    out, seen = [], set()
    for page in range(1, page_count(pdf) + 1):
        for r in drill_rows(page_text(pdf, page)):
            if r["code"] in seen:
                continue
            seen.add(r["code"])
            cool = "外冷" if r["cool"] == "E" else "内冷"
            out.append({"id": "TG-" + r["code"], "name": f"泰珂洛 {r['code']} 整体硬质合金钻头（{cool}，L/D = {r['ld']}）", "kind": "drill",
                        "diameter_mm": r["dc"], "tip_angle_deg": 140, "flute_length_mm": r["lcf"], "overall_length_mm": r["oal"],
                        "shank_diameter_mm": r["dcon"], "tool_material": "carbide", "cutting": drill_cutting(r["cool"], r["dc"]),
                        "source": {"kind": "catalog", "ref": SOURCE,
                                   "page": f"尺寸 J{page - 8:03d}（钻削样本 2023–2024）；切削条件 SolidDrill DSW/DSM 样本“标准切削条件”（{cool}）"}})
    return out


def build_holders(raw: Path) -> dict:
    from analysis.cam import holders as HD

    pdf = raw / HOLDER_PDF
    if not pdf.exists():
        raise TungaloyError(f"没有样本 {pdf}")
    out, seen, skipped = [], set(), []
    for page in range(1, page_count(pdf) + 1):
        for r in holder_rows(page_text(pdf, page)):
            for hand in r["hands"]:
                code = f"{r['base']}{hand}{r['rest']}"
                if code in seen:
                    continue
                try:
                    p = HD.parse(code)
                except HD.HolderError:
                    continue                                     # 代号不合 ISO 5608 写法（缺长度字母等），不收
                seen.add(code)
                if (p["h_mm"], p["b_mm"], p["l1_mm"]) != (r["h"], r["b"], r["lf"]):
                    skipped.append(f"{code}（代号 {p['h_mm']:g}×{p['b_mm']:g}×{p['l1_mm']:g}，表 {r['h']:g}×{r['b']:g}×{r['lf']:g}，C{page:03d}）")
                    continue                                     # 代号与表对不上：哪个对说不准，不收
                out.append({"id": "TG-" + code, "name": f"泰珂洛 {code} 外圆车刀杆", "iso5608": code, "use": "external",
                            "insert": {"codes": r["codes"], "size": r["size"]}, "f_mm": r["wf"], "h_mm": r["h"], "b_mm": r["b"],
                            "l1_mm": r["lf"], "h1_mm": r["hf"], "head_mm": r["lh"], "nose_radius_mm": r["re"],
                            "source": {"kind": "catalog", "ref": SOURCE, "page": f"C{page:03d}"}})
    if not out:
        raise TungaloyError("刀杆表读不出来")
    if skipped:
        print("代号与表对不上、没收：" + "；".join(skipped), file=sys.stderr)
    out += build_bars(raw) + build_thread_bars(raw)
    return {"format": "cam-holder/1", "name": "泰珂洛 外圆车刀杆、内孔镗杆（样本参数）", "holders": out}


def _pitch_code(d: str) -> float:
    """代号里的螺距位：两位按 0.1 mm（15 → 1.5），三位按 0.01 mm（175 → 1.75）"""
    return int(d) / (10.0 if len(d) == 2 else 100.0)


def thread_rows(text: str) -> list[dict]:
    out = []
    for m in THREAD_ROW.finditer(text):
        g = m.groups()
        pitch = float(g[1])
        if abs(pitch - _pitch_code(g[4])) > 1e-9:
            raise TungaloyError(f"{g[2]}：螺距栏 {pitch:g} 与代号 {g[4]} 对不上")
        out.append({"code": g[2], "pitch": pitch, "ic": float(g[5]), "re": float(g[8])})
    return out


def ir_rows(text: str) -> list[dict]:
    """内螺纹右手刀片：行首“尺寸 螺距 R”，同一行里的 ..IR..ISO 代号和后面的 IC PDX PDY RE（IC 印“-”的小刀片不收）"""
    out = []
    for line in text.splitlines():
        h = ROW_HEAD.search(line)
        if not h:
            continue
        for m in IR_CODE.finditer(line, h.end()):
            g = m.groups()
            pitch = float(h.group(2))
            if abs(pitch - _pitch_code(g[2])) > 1e-9:
                raise TungaloyError(f"{g[0]}：螺距栏 {pitch:g} 与代号 {g[2]} 对不上")
            out.append({"code": g[0], "pitch": pitch, "ic": float(g[3]), "re": float(g[6])})
    return out


def build_threads(raw: Path) -> list[dict]:
    pdf = raw / THREAD_PDF
    if not pdf.exists():
        raise TungaloyError(f"没有样本 {pdf}")
    tools, seen = [], set()
    for page in range(1, page_count(pdf) + 1):
        txt = page_text(pdf, page)
        for r in [*thread_rows(txt), *({**x, "internal": True} for x in ir_rows(txt))]:
            if r["code"] in seen:
                continue
            seen.add(r["code"])
            p = r["pitch"]
            inner = r.get("internal", False)
            tools.append({"id": "TG-" + r["code"], "name": f"泰珂洛 {r['code']} {'内' if inner else '外'}螺纹刀片（ISO 米制 60°，螺距 {p:g}）",
                          "kind": "thread_turn", **({"internal": True} if inner else {}), "pitch_mm": p, "thread_angle_deg": 60,
                          "insert": {"iso": r["code"], "nose_radius_mm": r["re"], "inscribed_circle_mm": r["ic"]},
                          "cutting": [{"iso_group": g, "vc_m_min": {"min": lo, "max": hi}, "f_mm_rev": {"min": p, "max": p}}
                                      for g, (lo, hi) in THREAD_VC.items()],
                          "source": {"kind": "catalog", "ref": SOURCE,
                                     "page": f"尺寸 E{page:03d}；切削速度 {THREAD_VC_PAGE}（各材质合集，具体材质按样本另选；每转进给 = 螺距）"}})
    if not tools:
        raise TungaloyError("螺纹刀片表读不出来")
    return tools


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="泰珂洛 ISO-EcoTurn 样本 → 问渠CAM 刀具库")
    ap.add_argument("raw", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--holders-out", type=Path)
    a = ap.parse_args(argv)
    if a.holders_out:
        hl = build_holders(a.raw)
        a.holders_out.write_text(json.dumps(hl, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{len(hl['holders'])} 把刀杆 → {a.holders_out}", file=sys.stderr)
    lib = build(a.raw)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(lib, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(lib['tools'])} 把刀 → {a.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

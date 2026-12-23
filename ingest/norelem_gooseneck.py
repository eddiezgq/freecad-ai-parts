"""诺瑞勒 2022 年产品目录第 1 册（ADR-0040、ADR-0260 S9）：M8 鹅颈压板 04088（窄）、04090（DIN 6316 宽）→ fixture_element 组件。

来源与规矩同 ingest/norelem_straps.py：由 Claude（经张国庆授权，ADR-0040）对照原页图像逐行录，独立子代理对照原图复核；
每行记页码和该行原文（各列按表头次序），代码只解析这些原文，不对 PDF 做自动文字抽取。不联网、不调用 AI。

收了哪些：只收 M8 规格（小零件用，装自研小孔距过渡板）：04088-08005、-08010（第 427 页），04090-08（高碳钢）、-208（铝合金）（第 428 页）。

目录怎么读：
- 04088 图：L 总长，L1 总宽，L2 鼻宽，E 板厚，H 总高，A 从鼻端到长孔左半圆圆心，B 是两个半圆圆心的间距，D 长孔宽（+1/0），
  L4 是鼻底面高出板顶面多少，所以鼻底面（压零件的面）比板底面高 E + L4；L3 是鼻底伸进零件上方的长度；
- 04090 图：L 总长，B2 总宽，B3 鼻端宽，A 板厚，H 总高（最大），H1 是压零件的面比板底面高多少（鼻底有 8° 斜角，H1 量到斜面高的一头还是低的
  一头图上看不准，说明里写明），E1 从鼻端到长孔左端外缘，E2 长孔外缘全长，B1 长孔宽；
- 两种长孔的中点离鼻端：04088 是 A + B/2，04090 是 E1 + E2/2。

怎么写进元件：同 04080（长孔取中点当安装孔，压紧点取鼻端端面，是约定）；外形高取 H，元件原点在板底面。
- 04088 表头写 Clamping force kN：写进 clamping_force_n，工况目录没写（没给拧紧力矩），条件里照实写明；
- 04090 表头只写 F kN，没说是什么力，同 04080 不写；
- 没写 clamp_height_range_mm：能压多高看脚端另配的支承，目录没给，所以拼装搜索现在不直接用这几件，搜索用的是自研压板族；
- 04088 目录没有 for screw 列：长孔宽 D 8,2，订货号中段 08，按 M8 用。

没收：钩形压板 04370 M8（第 475 页）——柱身 Ø20 要沉进底板的深孔里，孔系底板和过渡板上都没有这种孔，装不上。

命令：python -m ingest.norelem_gooseneck --out data/library/fixture_element
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from engine.fixture import elements as E
from ingest.assemble import component_id

VENDOR = "norelem Normelemente GmbH & Co. KG"
ROOT = Path(__file__).resolve().parents[1]
DOC = "src-norelem-catalogue-2022-b1"
REVIEW = "对照目录原页图像逐行核对：Claude（经张国庆授权，ADR-0040）（2026-12-22）"
SERIES = {
    "04088": {"page": 427, "title": "04088 Clamp straps gooseneck narrow, steel",
              "mat": "Material: Carbon steel. Version: Tempered and black oxidised."},
    "04090": {"page": 428, "title": "04090 Clamp straps gooseneck DIN 6316 wide, steel or aluminium",
              "mat": "Material: Carbon steel or EN AW-7022. Version: Steel painted. Aluminium bright."},
}
# 04088 各列：Order No., A, B, D, E, E1, H, L, L1, L2, L3, L4, Clamping force kN
ROWS_04088 = ["04088-08005 28 32 8,2 7,5 2,5 18,5 67 20 6 12,5 4 8,77", "04088-08010 28 50 8,2 10,5 2,5 21,5 85 20 6 12,5 4 8,77"]
# 04090 各列：Order No.(high carbon steel), Order No.(aluminium), L, B1, B2, B3, H max., H1, A, C, E1, E2, E3, R1, F kN, for screw
ROWS_04090 = ["04090-08 04090-208 80 9 25 12 24 11 12 9 25 25 17 14 8,77 M8"]


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def parse_04088(quote: str) -> dict:
    order, *v = quote.split()
    return {"order": order, **dict(zip(("A", "B", "D", "E", "E1", "H", "L", "L1", "L2", "L3", "L4", "F"), map(_f, v), strict=True))}


def parse_04090(quote: str) -> dict:
    steel, alu, *v, screw = quote.split()
    return {"steel": steel, "alu": alu, "screw": screw,
            **dict(zip(("L", "B1", "B2", "B3", "H", "H1", "A", "C", "E1", "E2", "E3", "R1", "F"), map(_f, v), strict=True))}


def _src(page: int, quote: str) -> dict:
    return {"doc": DOC, "page": page, "note": f"{REVIEW}，目录第 {page} 页原文“{quote}”"}


def _pv(value, page: int, quote: str, condition: str | None = None) -> dict:
    out = {"value": value, "source": _src(page, quote), "method": "manual", "confidence": 1.0, "reviewed": True}
    return out | ({"condition": condition} if condition else {})


def _computed(value, formula: str, page: int | None = None, quote: str = "", condition: str | None = None) -> dict:
    src: dict = {"formula": formula}
    if page is not None:
        src |= {"doc": DOC, "page": page, "note": f"{REVIEW}，用到目录第 {page} 页原文“{quote}”的各列"}
    out = {"value": value, "source": src, "method": "computed", "confidence": 1.0, "reviewed": False}
    return out | ({"condition": condition} if condition else {})


def _strap(order: str, series: str, quote: str, mat: tuple[str, str], length: tuple, width: tuple, height: tuple, reach: float,
           reach_formula: str, span: tuple[float, float], thread_why: str, note: str, extra: dict) -> dict:
    s = SERIES[series]
    pg = s["page"]
    x = round(length[0] / 2 - reach, 6)                     # 螺栓轴线离元件中心（+x 指向鼻端）
    return {
        "id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
        "status": "active", "license": "params-only",
        "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_gooseneck.py）；{s['title']}；{note}；"
                 "一颗 M8 螺栓（另配）穿过长孔拧进孔网，螺栓取在长孔中点；压紧点取鼻端端面（约定）；脚端要另配支承，目录没给压紧高度范围、拧紧力矩、质量"),
        "params": {
            "element_kind": _pv("clamp_strap", pg, s["title"], "压板"),
            "layer": _computed("holding", "按种类定（ADR-0177 第 2 条）：压紧件，夹持层"),
            "material": _pv(mat[0], pg, s["mat"], mat[1]),
            "thread": _pv("M8", pg, quote, thread_why),
            "length_mm": _pv(length[0], pg, quote, length[1]),
            "width_mm": _pv(width[0], pg, quote, width[1]),
            "height_mm": _pv(height[0], pg, quote, height[1]),
            "clamp_reach_mm": _computed(reach, f"clamp_reach_mm = {reach_formula}（螺栓轴线取长孔中点，压紧点取鼻端端面）", pg, quote,
                                        f"螺栓在长孔里可停在离鼻端 {span[0]:g} 到 {span[1]:g} mm 之间"),
            **extra},
        "ports": [{"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
                   "frame": {"origin_mm": [x, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                   "spec": {"role": _computed("mount", "压板底面，一颗螺栓穿过长孔拧进孔网"),
                            "positions_mm": [[0.0, 0.0]],
                            "mount_kind": _computed("screw", "螺栓穿过长孔拧进孔网的螺纹孔，没有定位孔（ADR-0207 的单螺钉装法）"),
                            "thread": _pv("M8", pg, quote, thread_why)}}],
        "envelope": E._envelope(length[0], width[0], height[0])}


def build() -> list[dict]:
    out = []
    for q in ROWS_04088:
        r = parse_04088(q)
        out.append(_strap(
            r["order"], "04088", q, ("steel", "碳钢，调质发黑"), (r["L"], "L（总长）"), (r["L1"], "L1（总宽）"), (r["H"], "H（总高，鼻子顶）"),
            r["A"] + r["B"] / 2, "A + B/2", (r["A"], r["A"] + r["B"]), "目录没有 for screw 列：长孔宽 D 8,2、订货号中段 08，按 M8 用",
            (f"鼻宽 L2 = {r['L2']:g}、鼻底伸出 L3 = {r['L3']:g}、板厚 E = {r['E']:g}、鼻底面比板底面高 E + L4 = {r['E'] + r['L4']:g}、长孔宽 D = {r['D']:g}"
             "（元件格式里没有这几个参数名，写在这里）"),
            {"clamping_force_n": _pv(round(r["F"] * 1000, 6), 427, q, "表头 Clamping force kN；目录没写工况（拧紧力矩、螺栓位置）")}))
    for q in ROWS_04090:
        r = parse_04090(q)
        for order, mat in ((r["steel"], ("steel", "高碳钢（Order No. high carbon steel 列）")),
                           (r["alu"], ("aluminum_alloy", "铝合金 EN AW-7022（Order No. aluminium 列）"))):
            out.append(_strap(
                order, "04090", q, mat, (r["L"], "L（总长）"), (r["B2"], "B2（总宽）"), (r["H"], "H max.（总高，鼻子顶）"),
                r["E1"] + r["E2"] / 2, "E1 + E2/2", (r["E1"] + r["B1"] / 2, r["E1"] + r["E2"] - r["B1"] / 2), "for screw 列 M8",
                (f"鼻端宽 B3 = {r['B3']:g}、板厚 A = {r['A']:g}、压零件的面比板底面高 H1 = {r['H1']:g}（鼻底有 8° 斜角，H1 量到哪一头图上看不准）、"
                 f"长孔宽 B1 = {r['B1']:g}（元件格式里没有这几个参数名，写在这里）；表里的 F kN 没说是什么力，不写"), {}))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "data" / "library" / "fixture_element"))
    out = Path(ap.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    comps = build()
    for c in comps:
        (out / f"{c['id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"写了 {len(comps)} 个元件到 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

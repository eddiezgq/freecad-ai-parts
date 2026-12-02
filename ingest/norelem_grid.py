"""孔系底板：诺瑞勒 01126 灰铸铁孔系底板 → fixture_element 组件（ADR-0164 第 1b 步，ADR-0040）。

来源：诺瑞勒（norelem）官网产品页上的数据表 01126（2 页，英文），按登记网址下载一次，放 data/raw/norelem/（不入 git）；
SHA-256 登记在 data/sources.yaml 的 norelem 下。诺瑞勒在官网版本说明（Impressum）里按德国著作权法 §44b(3) 保留了
文本与数据挖掘，所以本表是人对照数据表原页逐行录入的（ROWS 每行记页码和原文），不建自动抽取任务、不进 real-data 流水线；
测试只核对表内算术、组件合 schema、与零件库文件一致，不对 PDF 做自动文字抽取。不联网、不调用 AI。

数据表怎么读（第 1 页图）：
- 孔距 50 ±0.02 mm（Note 原文）；孔网的定位孔 D 公差带 F7（详图 X），螺纹 D1。
- 图上 NL × 50 mm、NB × 50 mm 是首末孔的中心距，所以孔数 = NL + 1、NB + 1；每行都核对 N1（孔总数）= (NL+1)(NB+1)。
  N1 对不上的两种（900 × 450：N1 = 158，网格算出 162）不收：数据表没画出少的 4 个孔在哪里，收进来会让程序以为那里有孔。
- 孔网在图上对称，数据表没注孔网到边的距离；按居中生成（与第 1a 步的生成器一致），备注里写明。
- 两个找正孔 D2、L6 是底板对机床工作台用的，不进端口；固定孔由用户按机床加工（Note 原文），不写。
- 数据表不给质量，不写质量。

命令：python -m ingest.norelem_grid --out data/library/fixture_element
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from engine.fixture import elements as E
from ingest.assemble import component_id

VENDOR = "norelem Normelemente GmbH & Co. KG"
DOC = "src-norelem-01126-baseplates-grid"
ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "norelem" / "01126-Datasheet-22508-en.pdf"
REVIEW = "对照数据表原页逐行录入：Claude（经张国庆授权，ADR-0040）（2026-12-01）"
PITCH_QUOTE = "Grid spacing 50 ±0.02 mm."
TITLE_QUOTE = "01126 Baseplates, grey cast iron, with grid holes"
MATERIAL_QUOTE = "Material: GJL 300."
FIT_QUOTE = "详图“X”：孔网定位孔 D 注 F7，螺纹 D1"
GRID_NOTE = "孔网按居中生成：数据表图上孔网对称，未注孔网到边的距离"

# 每行：(页码, 数据表原文，订货号, L, B, H, D, D1, N1, NL, NB)；原文是该行各列按表头次序（L B H L6 D D1 D2 N1 NL NB）
ROWS = [
    (1, "01126-21240060 600 400 50 500 12 M12 30 96 11 7", "01126-21240060", 600, 400, 50, 12, "M12", 96, 11, 7),
    (1, "01126-21250060 600 500 50 500 12 M12 30 120 11 9", "01126-21250060", 600, 500, 50, 12, "M12", 120, 11, 9),
    (1, "01126-21260060 600 600 50 500 12 M12 30 144 11 11", "01126-21260060", 600, 600, 50, 12, "M12", 144, 11, 11),
    (1, "01126-21240080 800 400 50 700 12 M12 30 128 15 7", "01126-21240080", 800, 400, 50, 12, "M12", 128, 15, 7),
    (1, "01126-21245090 900 450 50 800 12 M12 30 158 17 8", "01126-21245090", 900, 450, 50, 12, "M12", 158, 17, 8),
    (1, "01126-21250100 1000 500 50 900 12 M12 30 200 19 9", "01126-21250100", 1000, 500, 50, 12, "M12", 200, 19, 9),
    (1, "01126-21260120 1200 600 50 1100 12 M12 30 288 23 11", "01126-21260120", 1200, 600, 50, 12, "M12", 288, 23, 11),
    (1, "01126-21640060 600 400 50 500 16 M16 30 96 11 7", "01126-21640060", 600, 400, 50, 16, "M16", 96, 11, 7),
    (1, "01126-21650060 600 500 50 500 16 M16 30 120 11 9", "01126-21650060", 600, 500, 50, 16, "M16", 120, 11, 9),
    (1, "01126-21660060 600 600 50 500 16 M16 30 144 11 11", "01126-21660060", 600, 600, 50, 16, "M16", 144, 11, 11),
    (2, "01126-21640080 800 400 50 700 16 M16 30 128 15 7", "01126-21640080", 800, 400, 50, 16, "M16", 128, 15, 7),
    (2, "01126-21645090 900 450 50 800 16 M16 16 158 17 8", "01126-21645090", 900, 450, 50, 16, "M16", 158, 17, 8),
    (2, "01126-21650100 1000 500 50 900 16 M16 30 200 19 9", "01126-21650100", 1000, 500, 50, 16, "M16", 200, 19, 9),
    (2, "01126-21660120 1200 600 50 1100 16 M16 30 288 23 11", "01126-21660120", 1200, 600, 50, 16, "M16", 288, 23, 11),
]


def _pv(value, page: int, quote: str, *, condition: str | None = None) -> dict:
    out = {"value": value, "source": {"doc": DOC, "page": page, "note": f"{REVIEW}，数据表第 {page} 页原文“{quote}”"},
           "method": "manual", "confidence": 1.0, "reviewed": True}
    if condition:
        out["condition"] = condition
    return out


def _count(n: int, page: int, quote: str, name: str) -> dict:
    return {"value": n + 1, "method": "computed", "confidence": 1.0, "reviewed": True,
            "source": {"formula": f"{name} + 1 = {n + 1}（{name} = {n}，数据表第 {page} 页“{quote}”；"
                                  f"图上 {name} × 50 mm 为首末孔中心距）；{GRID_NOTE}"}}


def skipped() -> dict[str, str]:
    """不收的订货号 → 原因"""
    out = {}
    for *_head, order, _L, _B, _H, _D, _D1, N1, NL, NB in ROWS:
        if N1 != (NL + 1) * (NB + 1):
            out[order] = (f"孔总数 N1 = {N1}，按 NL、NB 算出 {(NL + 1) * (NB + 1)}；数据表没画出少的孔在哪里，不收")
    return out


def component(row) -> dict:
    page, quote, order, L, B, H, D, D1, _N1, NL, NB = row
    hs = E.HoleSystem(50.0, 50.0, float(D), D1, "F7", None, f"诺瑞勒数据表 {DOC}")
    comp = E.element("base_plate", system=hs, length_mm=L, width_mm=B, height_mm=H, material="cast_iron")
    nx, ny, *_ = E.grid_layout(L, B, hs)
    if (nx, ny) != (NL + 1, NB + 1):          # 居中生成的孔数必须与数据表一致
        raise ValueError(f"{order}：生成器算出 {nx} × {ny} 孔，数据表是 {NL + 1} × {NB + 1}")
    comp["id"] = component_id("fixture_element", VENDOR, order)
    comp.update(vendor=VENDOR, model=order, license="params-only", status="active",
                note=f"参数取自厂商公开数据表 {DOC}（ADR-0040），对照原页逐行录入（ingest/norelem_grid.py）；"
                     f"{GRID_NOTE}；数据表不给质量；找正孔 D2、L6 不进端口")
    comp["params"].update(
        element_kind=_pv("base_plate", 1, TITLE_QUOTE), material=_pv("cast_iron", 1, MATERIAL_QUOTE),
        length_mm=_pv(float(L), page, quote, condition="L"), width_mm=_pv(float(B), page, quote, condition="B"),
        height_mm=_pv(float(H), page, quote, condition="H（±0.02，图）"))
    spec = comp["ports"][0]["spec"]
    spec.update(pitch_x_mm=_pv(50.0, 1, PITCH_QUOTE), pitch_y_mm=_pv(50.0, 1, PITCH_QUOTE),
                count_x=_count(NL, page, quote, "NL"), count_y=_count(NB, page, quote, "NB"),
                locating_bore_diameter_mm=_pv(float(D), page, quote, condition="D"),
                thread=_pv(D1, page, quote, condition="D1"), locating_fit=_pv("F7", 1, FIT_QUOTE))
    return comp


def build() -> tuple[list[dict], dict[str, str]]:
    skip = skipped()
    return [component(r) for r in ROWS if r[2] not in skip], skip


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "data" / "library" / "fixture_element"))
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    comps, skip = build()
    for c in comps:
        (out / f"{c['id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                            encoding="utf-8")
    print(f"写了 {len(comps)} 个元件到 {out}")
    for order, why in skip.items():
        print(f"没收 {order}：{why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

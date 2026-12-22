"""诺瑞勒 2022 年产品目录第 1 册（ADR-0040、ADR-0260 S8）：02390 偏心支承（定高支承柱，rest_pad）→ fixture_element 组件。

来源与规矩同 ingest/norelem_cat2022.py：由 Claude（经张国庆授权，ADR-0040）对照原页图像逐行录，独立子代理对照原图复核；
每行记该行原文（各列按表头次序），代码只解析这些原文，不对 PDF 做自动文字抽取。不联网、不调用 AI。

收了哪些（第 160 页）：M8 六档、M12 九档、M16 八档，用一颗 DIN 912 内六角螺钉从上面穿过沉孔拧进诺瑞勒 01126 孔系底板的 M12、M16 螺纹孔。
M8 六档装自研小孔距过渡板（ADR-0260 S9）；M10 一组配不上库里的底板，不收。

目录怎么读（第 160 页图）：圆柱，直径 B，高 A ± 0,01（两端面 Ra 0,8）；沉孔的轴线偏离圆柱轴线 E；D 是沉孔底面到下端面的高度。
- 安装孔在偏心 E 处，所以同一个孔位转个方向，支承面中心绕孔转：落点够得着的范围是 B/2 + E（比不偏心的大 E）。
- 工作面取整个上端面的圆（直径 B）。沉孔在工作面上开了口，孔口直径目录没标（只写配 DIN 912 螺钉），倒角也没标：不写数，说明里写明。
- 种类取 rest_pad：直接碰零件、上面不再叠元件（02040 定位支脚同一种用法）。
- 没标、所以没写的：承载、质量、螺钉长度（D 决定要多长，螺钉另配）。

命令：python -m ingest.norelem_supports --out data/library/fixture_element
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
PAGE = 160
REVIEW = "对照目录原页图像逐行核对：Claude（经张国庆授权，ADR-0040）（2026-12-21）"
TITLE = "02390 Eccentric supports"
MAT = "Material: Special steel alloy. Version: Tempered, black oxidised. Contact faces ground."
H_TOL = 0.01
# 每行原文各列按表头次序：Order No., A, B, C（hole for DIN 912 cap screw）, D, E
ROWS_M8 = [                                                    # 装小孔距过渡板（ADR-0260 S9，2026-12-22 录）
    "02390-08016 16 25 M8 7 3,5", "02390-08020 20 25 M8 7 3,5", "02390-08025 25 25 M8 7 3,5", "02390-08032 32 25 M8 7 3,5",
    "02390-08040 40 25 M8 7 3,5", "02390-08050 50 25 M8 7 3,5",
]
ROWS = [
    "02390-12020 20 40 M12 7 7", "02390-12025 25 40 M12 12 7", "02390-12032 32 40 M12 12 7", "02390-12040 40 40 M12 12 7",
    "02390-12050 50 40 M12 12 7", "02390-12063 63 40 M12 12 7", "02390-12080 80 40 M12 22 7", "02390-12100 100 40 M12 22 7",
    "02390-12125 125 40 M12 22 7",
    "02390-16025 25 50 M16 8 10", "02390-16032 32 50 M16 15 10", "02390-16040 40 50 M16 15 10", "02390-16050 50 50 M16 15 10",
    "02390-16063 63 50 M16 15 10", "02390-16080 80 50 M16 35 10", "02390-16100 100 50 M16 35 10", "02390-16125 125 50 M16 35 10",
]


def _src(quote: str) -> dict:
    return {"doc": DOC, "page": PAGE, "note": f"{REVIEW}，目录第 {PAGE} 页原文“{quote}”"}


def _pv(value, quote: str, condition: str | None = None) -> dict:
    out = {"value": value, "source": _src(quote), "method": "manual", "confidence": 1.0, "reviewed": True}
    return out | ({"condition": condition} if condition else {})


def _computed(value, formula: str) -> dict:
    return {"value": value, "source": {"formula": formula}, "method": "computed", "confidence": 1.0, "reviewed": False}


def parse(quote: str) -> dict:
    order, a, b, c, d, e = quote.split()
    return {"order": order, "A": float(a), "B": float(b), "C": c, "D": float(d), "E": float(e.replace(",", "."))}


def support(quote: str) -> dict:
    r = parse(quote)
    A, B, ecc = r["A"], r["B"], r["E"]
    return {
        "id": component_id("fixture_element", VENDOR, r["order"]), "category": "fixture_element", "vendor": VENDOR, "model": r["order"],
        "status": "active", "license": "params-only",
        "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_supports.py）；{TITLE}；"
                 f"一颗 DIN 912 {r['C']} 螺钉从上面穿过沉孔拧进孔系底板（沉孔底面离下端面 D = {r['D']:g} mm，螺钉另配、长度目录没写）；"
                 f"安装孔偏离圆柱轴线 E = {ecc:g} mm，转方向能让支承面挪位；沉孔在工作面上开口，孔口直径、倒角目录没标；目录不给承载、质量"),
        "params": {
            "element_kind": _pv("rest_pad", TITLE, "定高支承：顶面直接碰零件，上面不再叠元件"),
            "layer": _computed("contact", "按种类定（ADR-0177 第 2 条）：支承钉直接碰零件，接触层"),
            "material": _pv("steel", MAT, "本体"),
            "length_mm": _pv(B, quote, "B（圆柱直径）"),
            "width_mm": _pv(B, quote, "B（圆柱直径）"),
            "height_mm": {"nominal": A, "tol_upper": H_TOL, "tol_lower": -H_TOL, "source": _src(quote + "”；图：“A ±0,01"),
                          "method": "manual", "confidence": 1.0, "reviewed": True, "condition": "A：下端面到上端面"},
            "contact_diameter_mm": _pv(B, quote, "B：上端面整圆；倒角和沉孔口没标，没扣"),
            "contact_shape": _pv("flat", MAT),
        },
        "ports": [{"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
                   "frame": {"origin_mm": [ecc, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                   "spec": {"role": _computed("mount", "下端面压在孔系底板顶面上；安装孔偏离圆柱轴线 E"),
                            "positions_mm": [[0.0, 0.0]],
                            "mount_kind": _computed("screw", "一颗螺钉穿过沉孔拧进孔网，没有定位孔"),
                            "thread": _pv(r["C"], quote, "C（螺钉螺纹）")}}],
        "envelope": E._envelope(B, B, A),
    }


def build_m8() -> list[dict]:
    """M8 几件（ADR-0260 S9），核对日期 2026-12-22"""
    return [json.loads(json.dumps(support(q), ensure_ascii=False).replace(REVIEW, REVIEW.replace("2026-12-21", "2026-12-22"))) for q in ROWS_M8]


def build() -> list[dict]:
    return [support(q) for q in ROWS]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "data" / "library" / "fixture_element"))
    out = Path(ap.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    comps = build() + build_m8()
    for c in comps:
        (out / f"{c['id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"写了 {len(comps)} 个元件到 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""诺瑞勒 2022 年目录 S4 补砖（ADR-0260）：V 形块与盘套类定心销 → fixture_element 组件。

来源：诺瑞勒公开发行的 2022 年产品目录第 1、2 册（data/raw/norelem/，不入 git，SHA-256 登记在 data/sources.yaml 的 norelem 下）。
目录印的页码与 PDF 页码相同。诺瑞勒按德国著作权法 §44b(3) 保留了文本与数据挖掘，所以下面的录入表由 Claude（经张国庆授权，ADR-0040）
对照目录原页图像逐行核对；每行记页码和该行原文（各列按表头次序），代码只解析这些原文，测试不对 PDF 做自动文字抽取。不联网、不调用 AI。

【收了哪些】只有圆柱定心销，4 件，压装进库里诺瑞勒 01126 孔系底板的 Ø12 定位孔（F7，孔距 50 mm）：
- 03120 Positioning pins cylindrical, ground（第 1 册第 296 页）：D2 = 12 的两个规格 03120-12（头 D1 18）、03120-121（头 D1 20）。
  头 D1 g6 是定心用的圆柱面（插进盘套零件的中心孔），L1 是头高，L2 是压进板里的销柄长，L3 是头顶倒角（15°）。
- 03108 Locating pins with ball-end Form B / Form D（第 1 册第 293 页）：A = 16 的 03108-16（B 型，圆头）、03108-162（D 型，菱形）。
  A g6 是头部定位段，B n6 是压进板里的销柄（= 12），D 是销柄长，E 是头长（球形头在内），◎ Ø0,01 A 是头对销柄的同轴度；
  D 型 K 是菱形销圆弧带的宽度（图：头部俯视菱形，K 标在下方圆弧带上）。
  只收工具钢款（订货号 03108-…）；不锈钢款（03108-5…，1.4305）尺寸相同，但 schema 的 material 枚举没有不锈钢，这批不收。

【没收什么，为什么】（V 形块一件没收）
- 01640 / 01660 V 形块（第 1 册第 84 页）：按长度锯切供货的毛坯型材，没有任何安装孔，目录也没写怎么固定，装不到孔系底板上。
- 03160 定心 V 形板（第 320 页）、03180 定心 V 形板（第 342 页）：安装槽宽 7–11 mm（M6–M10 螺钉）、槽距 20–32 mm，配不上 50 mm 孔距的 M12 孔；
  03180 没有安装孔，靠夹在两块板之间用。
- 33090 棱柱座（第 2 册第 1087 页）：2×M8、孔距 30 mm，配垫块 33092 装在测量夹具板上，配不上 50 mm 孔系。
- 04211-09 链式压板用棱柱（第 1 册第 449 页）：是斜面支座，不是 V 形块，靠 T 形螺母固定在机床台面。
- 02210-02 / -021 丝杠支承的棱柱头（第 148 页）、02387-03 棱柱头（第 158 页）、04410-04 棱柱（第 501 页）：都是 Ø10–Ø14 销杆插进别的元件的插头，
  单独不是元件；02385 千斤顶（M12、M16 外螺纹）配 02387-03 倒是能拼成可调 V 形支承，但 02385 表里 A min.、B max. 两列
  没说清是“本体高 / 行程”还是“最低 / 最高总高”，目录也没给 V 口宽，不录（见报告，等人定）。
- 03157 胀心轴（第 312–315 页）：法兰上 3 或 6 个小螺钉（M2–M6）分布圆安装，不是 50 mm 孔系；03110 / 03112 / 03114 定心销是配诺瑞勒自己的
  01148、01263、01265 的中心孔用的，不是 01126；03105 / 03106 可拆定位销、03130 未磨销的头部是毛坯尺寸，D1 不写公差，不收。
- 03151 胀紧销（第 298 页）：装在机床 T 形槽里，不是孔系。

【写了什么、没写什么】
- 头部定位段直径写 pin_diameter_mm（名义值 + g6 上下偏差，按 ISO 286-2 查，ingest/iso286.py）；外形取头径 × 头高；
  height_mm 是板面以上的头高（03120 是 L1；03108 是 E，含球形头）。有效定位长度要扣掉导入倒角 L3（03120）或球形头，目录没给 03108 的有效长，不写。
- 压入板里的销柄是 Ø12；03120 的 D2 公差带 p6、03108 的 B 是 n6。ISO 286 表（iso286.py）收 n6、不收 p6，p6 的上下偏差不写（不估）。
  mount 端口只记名义孔径和公差带名。
- 目录没给：质量、允许载荷、压入力、有效定位长（03108）。03108 D 型 K 写成 pin_land_width_mm（菱形销圆弧带宽）。
- 03108 球形头 C（−0,01/−0,05）和 H、J、F、G（头上的 M5 螺纹孔）不写：F9 不用，也没有对应的字段。

命令：python -m ingest.norelem_vblocks --out data/library/fixture_element
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from engine.fixture import elements as E
from ingest import iso286
from ingest.assemble import component_id

VENDOR = "norelem Normelemente GmbH & Co. KG"
ROOT = Path(__file__).resolve().parents[1]
DOC = "src-norelem-catalogue-2022-b1"
REVIEW = "对照目录原页图像逐行核对：Claude（经张国庆授权，ADR-0040）（2026-12-15）"
TITLES = {"03120": "03120 Positioning pins cylindrical, ground", "03108": "03108 Locating pins with ball-end"}
QUOTES = {
    "03120_mat": "Material: Tool steel. Version: Hardened and ground.",
    "03120_fit": "第 296 页图：D1 注 g6，D2 注 p6，“◎ 0,02 A”（D1 对 D2 的同轴度），L3 为头顶 15° 倒角",
    "03108_mat": "Material: Tool steel or 1.4305 stainless steel. Version: Steel hardened and ground.",
    "03108_fit": "第 293 页图：A 注 g6，B 注 n6，“◎ Ø0,01 A”，D 为销柄长、E 为头长（含球形头）",
}

# 每行：(页码, 该行原文)；原文各列按表头次序
# 03120：Order No. D1 D2 L1 L2 L3
ROWS_03120 = [
    (296, "03120-12 18 12 8 12 3"),
    (296, "03120-121 20 12 8 14 3"),
]
# 03108 B 型：Order-No.-tool-steel Order-No.-stainless-steel A B C D E F G H J
ROWS_03108_B = [(293, "03108-16 03108-516 16 12 16 12 16 4 M5 10 R4")]
# 03108 D 型（菱形）：…同上 K
ROWS_03108_D = [(293, "03108-162 03108-5162 16 12 16 12 16 4 M5 10 R4 4,3")]


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def _pv(value, page: int, quote: str, condition: str | None = None) -> dict:
    out = {"value": value, "source": {"doc": DOC, "page": page, "note": f"{REVIEW}，目录第 {page} 页原文“{quote}”"},
           "method": "manual", "confidence": 1.0, "reviewed": True}
    if condition:
        out["condition"] = condition
    return out


def _computed(value, formula: str) -> dict:
    return {"value": value, "source": {"formula": formula}, "method": "computed", "confidence": 1.0, "reviewed": False}


def _tol(nominal: float, fit: str, page: int, quote: str, what: str, fitquote: str) -> dict:
    """名义值 + 公差带名 → 上下偏差（ISO 286-2 查表）；表里没有该公差带（如 p6）时只写名义值。"""
    dev = iso286.deviations(fit, nominal)
    src = {"doc": DOC, "page": page,
           "note": f"{REVIEW}，目录第 {page} 页原文“{quote}”；{what} 公差带 {fit}（{fitquote}）"}
    if dev is None:
        return {"value": nominal, "source": src, "method": "manual", "confidence": 1.0, "reviewed": True,
                "condition": f"{fit}（本仓库的 ISO 286 表没有该公差带，上下偏差不写）"}
    return {"nominal": nominal, "tol_upper": round(dev[0] / 1000, 6), "tol_lower": round(dev[1] / 1000, 6),
            "source": {**src, "note": src["note"] + "，上下偏差按 ISO 286-2 查"},
            "method": "manual", "confidence": 1.0, "reviewed": True}


def _press_port(d2: float, fit: str, page: int, quote: str, fitquote: str, how: str) -> dict:
    return {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _computed("mount", how),
                     "positions_mm": [[0.0, 0.0]],
                     "mount_kind": _computed("pin", how),
                     "locating_bore_diameter_mm": _tol(d2, fit, page, quote, "销柄", fitquote),
                     "locating_fit": _pv(fit, page, fitquote)}}


def _base(order: str, fam: str, page: int, quote: str, kind: str, D: float, H: float, note: str) -> dict:
    return {"id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
            "status": "active", "license": "params-only",
            "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_vblocks.py）；{TITLES[fam]}；"
                     f"{note}；目录不给质量、允许载荷、压入力"),
            "params": {"element_kind": _pv(kind, page, TITLES[fam]),
                       "layer": _computed("contact", "按种类定（ADR-0177 第 2 条）：定心销直接碰零件，接触层"),
                       "length_mm": _pv(D, page, quote, "外形 = 头径"), "width_mm": _pv(D, page, quote, "外形 = 头径")},
            "ports": [], "envelope": E._envelope(D, D, H)}


def parse_03120(quote: str) -> dict:
    order, d1, d2, l1, l2, l3 = quote.split()
    return {"order": order, "D1": _f(d1), "D2": _f(d2), "L1": _f(l1), "L2": _f(l2), "L3": _f(l3)}


def pin_03120(page: int, quote: str) -> dict:
    r = parse_03120(quote)
    c = _base(r["order"], "03120", page, quote, "locating_pin_round", r["D1"], r["L1"],
              f"头 D1 {r['D1']:g}（g6）插进零件的中心孔定心，销柄 D2 {r['D2']:g}（p6）压装进孔系底板的 Ø12 定位孔，"
              f"销柄长 L2 {r['L2']:g}，头顶倒角 L3 {r['L3']:g}")
    p = c["params"]
    p.update(material=_pv("steel", 296, QUOTES["03120_mat"]),
             pin_diameter_mm=_tol(r["D1"], "g6", page, quote, "头 D1", QUOTES["03120_fit"]),
             height_mm=_pv(r["L1"], page, quote, "L1（板面以上的头高；有效定位长度要扣头顶倒角 L3）"),
             coaxiality_mm=_pv(0.02, page, QUOTES["03120_fit"], "D1 对 D2 的同轴度（“◎ 0,02 A”）"))
    c["ports"] = [_press_port(r["D2"], "p6", page, quote, QUOTES["03120_fit"], "销柄压装进孔系底板的定位孔（p6）")]
    return c


def parse_03108(quote: str, diamond: bool) -> dict:
    cells = quote.split()
    k = _f(cells.pop()) if diamond else None
    order, stainless, a, b, c, d, e, f, g, h, j = cells[0], cells[1], *cells[2:]
    return {"order": order, "stainless": stainless, "A": _f(a), "B": _f(b), "C": _f(c), "D": _f(d), "E": _f(e), "F": _f(f),
            "G": g, "H": _f(h), "J": j, "K": k}


def pin_03108(page: int, quote: str, diamond: bool) -> dict:
    r = parse_03108(quote, diamond)
    form = "D（菱形）" if diamond else "B（圆）"
    c = _base(r["order"], "03108", page, quote, "locating_pin_diamond" if diamond else "locating_pin_round", r["A"], r["E"],
              f"{form}球形头定位销，工具钢款；头 A {r['A']:g}（g6），销柄 B {r['B']:g}（n6）压装进孔系底板的 Ø12 定位孔，销柄长 D {r['D']:g}，"
              f"头长 E {r['E']:g}（含球形头）；同尺寸不锈钢款 {r['stainless']} 这批没收（material 枚举没有不锈钢）")
    p = c["params"]
    p.update(material=_pv("steel", 293, QUOTES["03108_mat"], "工具钢款"),
             pin_diameter_mm=_tol(r["A"], "g6", page, quote, "头 A", QUOTES["03108_fit"]),
             height_mm=_pv(r["E"], page, quote, "E（板面以上的头长，含球形头）"),
             coaxiality_mm=_pv(0.01, page, QUOTES["03108_fit"], "头对销柄 B 的同轴度（“◎ Ø0,01 A”）"))
    if diamond:
        p["pin_land_width_mm"] = _pv(r["K"], page, quote, "K（菱形销圆弧带宽度）")
    c["ports"] = [_press_port(r["B"], "n6", page, quote, QUOTES["03108_fit"], "销柄压装进孔系底板的定位孔（n6）")]
    return c


def build() -> list[dict]:
    return ([pin_03120(*r) for r in ROWS_03120] + [pin_03108(*r, diamond=False) for r in ROWS_03108_B]
            + [pin_03108(*r, diamond=True) for r in ROWS_03108_D])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "data" / "library" / "fixture_element"))
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    comps = build()
    for c in comps:
        (out / f"{c['id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"写了 {len(comps)} 个元件到 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""诺瑞勒 2022 年产品目录第 1 册 04000 夹紧装置：压板（clamp_strap，ADR-0260 S4 补砖）→ fixture_element 组件。

来源：诺瑞勒公开发行的 2022 年产品目录第 1 册（THE BIG GREEN BOOK 2022, Book 1），登记为 src-norelem-catalogue-2022-b1
（data/sources.yaml，terms_checked: true）。目录印的页码与 PDF 页码相同。做法同 ingest/norelem_cat2022.py：
下面的录入表由 Claude（经张国庆授权，ADR-0040）对照目录原页图像逐行核对，每行记页码和该行原文（各列按表头次序），
代码只解析这些原文，测试不对 PDF 做自动文字抽取。不联网、不调用 AI。

收了哪些（只收目录“for screw”列写了 M12 的，库里诺瑞勒 01126 孔系底板的螺纹孔是 M12，孔距 50）：
- 04080 直压板 DIN 6314（第 425 页）：-12、-14（高碳钢）、-212、-214（铝合金）；
- 04070 阶梯脚压板（第 424 页）：-12（高碳钢）、-212（铝合金），目录注“只配阶梯支承块 02270 用”。
共 6 件。

没收的和原因（都已看过页）：
- 第 421 页只是 04000 大类的封面图，没有技术说明、没有总览表；
- 04080、04070 的 M12 以外的规格（“for screw”不含 M12）；M16/M18 的槽宽 18 虽然物理上穿得过 M12，但目录没把它配给 M12，不收；
- 04081 带扁球压板（第 426 页，M12 规格 04081-12）：压紧点在球头（离鼻端 L1 是目录写明的），但 H、K、D 这几个尺寸文字没有说明
  （球头伸出多少、K 是哪一段），球头与压板底面的关系定不了，不收；
- 04010 开槽脚、04030 铰接脚、04050 螺纹脚压板（第 422–423 页）：表里没有“for screw”列，目录没说配哪个螺栓，
  而且各自要另配支承（02130 支承钉、02150 可调支承）的槽、孔，不收；
- 配套件：07420 球面垫圈（DIN 6319，第 1132–1133 页）的表里没有螺纹列（M 几要靠 DIN 6319 查，目录没写），
  且元件格式里还没有垫圈孔径、球面半径这些参数，不录；02150 可调支承（第 141 页）的 H3 min/max 目录文字没有定义，
  02270 阶梯支承块（第 150 页）要成对用、目录没说哪档配哪号压板，都不录。

目录怎么读（第 424、425 页图）：
- L 总长，A 厚（04070 的鼻端厚 0,6 A、阶梯在脚端），B2 总宽，B3 鼻端宽，B1 长孔宽；
- 04080（DIN 6314 直压板）图上 E1 量到长孔左半圆的圆心、E2 是两个半圆圆心的间距：螺栓轴线可停在离鼻端 E1 到 E1 + E2 之间；
- 04070 图上 E1 量到长孔左端外缘、E2 是长孔外缘全长：螺栓轴线可停在离鼻端 E1 + B1/2 到 E1 + E2 − B1/2 之间；
- 两种写法的长孔中点都离鼻端 E1 + E2/2。

怎么写进元件（长孔让螺栓位置在一段里可调，元件格式只有一个固定的安装孔，所以取长孔中点，是约定，不是目录给的数）：
- 外形长、宽、高取 L、B2、A（04070 取最厚处 A，偏保守）；元件中心在板长的中点，+x 指向鼻端；
- 安装孔（螺栓轴线）在长孔中点：离元件中心 L/2 − (E1 + E2/2)，放在端口坐标系原点的偏移里；一颗 M12 螺栓（目录“for screw”列
  M12/M14，按 M12 用）穿过长孔拧进孔网，螺栓不随压板供货，另配；mount_kind = screw（只比螺纹，不用定位孔）；
- clamp_reach_mm = E1 + E2/2：螺栓轴线到压板鼻端端面的距离。**压紧点取在鼻端端面**是约定：目录没说压在鼻端哪里（图上的 F 箭头
  只表示载荷方向），实际压在鼻端内侧，拼装把鼻端端面放进压紧区域，等于要求鼻端整个盖在零件面上。
  螺栓在长孔里挪动时，螺栓到鼻端的真实距离在一段里变（04080 是 E1 到 E1 + E2，04070 是 E1 + B1/2 到 E1 + E2 − B1/2），
  段的两端写在各件 clamp_reach_mm 的 condition 里，拼装不会去挪；
- 目录没写：clamp_height_range_mm（能压的高度范围）——压板水平搁在零件上、脚端搁在另配的支承上（04080 配支承钉或可调支承，
  04070 配阶梯支承块），能压多高只看另配支承的高度，压板本身的尺寸里没有这个数，不写；因此拼装搜索现在不会用这些压板
  （种类功能表要这个参数），要等“压板 + 支承”的组合件入库或人给出支承高度；
- clamping_force_n、clamping_force_torque_table：表里的 F（kN）目录没说是夹紧力、许用载荷还是螺栓预紧力，没有拧紧力矩
  对应的夹紧力，都不写；max_tightening_torque_nm 目录没给；质量、允许载荷目录没给；
- 长孔宽 B1、鼻端宽 B3、E1、E2 元件格式里还没有参数名，只写在 note 里。

命令：python -m ingest.norelem_straps --out data/library/fixture_element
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
REVIEW = "对照目录原页图像逐行核对：Claude（经张国庆授权，ADR-0040）（2026-12-15）"

# 各系列的页码、标题、材料说明、图注（原文）
SERIES = {
    "04080": {"page": 425, "title": "04080 Clamp straps DIN 6314 straight, steel or aluminium",
              "mat": "Material: Carbon steel or EN AW-7022. Version: Steel painted. Aluminium bright.",
              "note": "Note: When using spherical washers use the wide series 07420 Form G.",
              "e1": "图：E1 量到长孔左半圆的圆心，E2 是两个半圆圆心的间距"},
    "04070": {"page": 424, "title": "04070 Clamp straps stepped-heel, steel or aluminium",
              "mat": "Material: Carbon steel or EN AW-7022. Version: Steel painted. Aluminium bright.",
              "note": "Note: Use only with step blocks 02270. When using spherical washers 07420 use Form G.",
              "e1": "图：E1 量到长孔左端外缘，E2 是长孔外缘全长"},
}

# 每行：(系列, 页码, 该行原文)；原文各列按表头次序：
# Order No.(high carbon steel) Order No.(aluminium) L A B1 B2 B3 E1 E2 F(kN) for-screw
ROWS = [
    ("04080", 425, "04080-12 04080-212 100 20 14 40 14 28 26 20,2 M12/M14"),
    ("04080", 425, "04080-14 04080-214 125 20 14 40 14 28 36 20,2 M12/M14"),
    ("04070", 424, "04070-12 04070-212 100 20 14 40 14 21 40 20,2 M12/M14"),
]


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def _src(page: int, quote: str, extra: str = "") -> dict:
    return {"doc": DOC, "page": page, "note": f"{REVIEW}，目录第 {page} 页原文“{quote}”{extra}"}


def _pv(value, page: int, quote: str, condition: str | None = None) -> dict:
    out = {"value": value, "source": _src(page, quote), "method": "manual", "confidence": 1.0, "reviewed": True}
    if condition:
        out["condition"] = condition
    return out


def _computed(value, formula: str, page: int | None = None, quote: str | None = None, condition: str | None = None) -> dict:
    src: dict = {"formula": formula}
    if page is not None:
        src.update({"doc": DOC, "page": page, "note": f"{REVIEW}，用到目录第 {page} 页原文“{quote}”的各列"})
    out = {"value": value, "source": src, "method": "computed", "confidence": 1.0, "reviewed": False}
    if condition:
        out["condition"] = condition
    return out


def parse_row(quote: str) -> dict:
    """一行原文 → 各列（尺寸已换成 float）。两个订货号：高碳钢、铝合金"""
    o_steel, o_alu, L, A, b1, b2, b3, e1, e2, f, screw = quote.split()
    return {"steel": o_steel, "alu": o_alu, "L": _f(L), "A": _f(A), "B1": _f(b1), "B2": _f(b2), "B3": _f(b3),
            "E1": _f(e1), "E2": _f(e2), "F": f, "screw": screw}


def stud_from_nose_mm(r: dict) -> float:
    """长孔中点离鼻端的距离 = E1 + E2/2（04080、04070 两种量法都一样，见模块说明）"""
    return r["E1"] + r["E2"] / 2


def strap(series: str, page: int, quote: str, version: str) -> dict:
    r = parse_row(quote)
    s = SERIES[series]
    if "M12" not in r["screw"].split("/"):
        raise ValueError(f"{r['steel']}：for screw 是 {r['screw']}，不配 M12，这批不收")
    order = r["steel"] if version == "steel" else r["alu"]
    L, A, B2 = r["L"], r["A"], r["B2"]
    reach = stud_from_nose_mm(r)
    x_stud = round(L / 2 - reach, 6)                       # 螺栓轴线离元件中心（+x 指向鼻端）
    if series == "04080":
        lo, hi = r["E1"], r["E1"] + r["E2"]
    else:
        lo, hi = r["E1"] + r["B1"] / 2, r["E1"] + r["E2"] - r["B1"] / 2
    range_txt = (f"螺栓在长孔里可停在离鼻端 {lo:g} 到 {hi:g} mm 之间（{s['e1']}），取长孔中点 E1 + E2/2 = {reach:g} mm 为约定的安装位置；"
                 f"螺栓挪到两端时，螺栓到鼻端的距离在 {lo:g}–{hi:g} mm 内变")
    mat = "steel" if version == "steel" else "aluminum_alloy"
    mat_txt = "高碳钢（Order No. high carbon steel 列）" if version == "steel" else "铝合金 EN AW-7022（Order No. aluminium 列）"
    c = {"id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
         "status": "active", "license": "params-only",
         "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_straps.py）；{s['title']}；"
                  f"外形长 L、宽 B2、厚 A；长孔宽 B1 = {r['B1']:g}、鼻端宽 B3 = {r['B3']:g}、E1 = {r['E1']:g}、E2 = {r['E2']:g}（元件格式里没有这几个参数名，写在这里）；"
                  f"一颗 {r['screw']} 螺栓（按 M12 用，不随压板供货、另配）穿过长孔拧进孔网，螺栓在长孔中点；"
                  f"压紧点取鼻端端面（约定，目录没说压在鼻端哪里）；脚端要另配支承，目录没给压紧高度范围、夹紧力（表里的 F kN 没说是什么力）、质量"),
         "params": {
             "element_kind": _pv("clamp_strap", page, s["title"], "压板"),
             "layer": _computed("holding", "按种类定（ADR-0177 第 2 条）：压紧件，夹持层"),
             "material": _pv(mat, page, s["mat"], mat_txt),
             "thread": _pv("M12", page, quote, "for screw 列写 M12/M14，按 M12 用（孔网螺纹 M12）；螺栓另配"),
             "length_mm": _pv(L, page, quote, "L（总长）"),
             "width_mm": _pv(B2, page, quote, "B2（总宽）"),
             "height_mm": _pv(A, page, quote, "A（厚；04070 脚端最厚处）"
                              if series == "04070" else "A（厚）"),
             "clamp_reach_mm": _computed(
                 reach, f"clamp_reach_mm = E1 + E2/2（螺栓轴线取长孔中点，压紧点取鼻端端面）；螺栓轴线离元件中心 L/2 − (E1 + E2/2) = {x_stud:g} mm（端口坐标系原点偏移）", page, quote,
                 f"螺栓轴线到压板鼻端端面的距离；{range_txt}"),
         },
         "ports": [{"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
                    "frame": {"origin_mm": [x_stud, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                    "spec": {"role": _computed("mount", "压板底面，一颗螺栓穿过长孔拧进孔网"),
                             "positions_mm": [[0.0, 0.0]],
                             "mount_kind": _computed("screw", "螺栓穿过长孔拧进孔网的螺纹孔，没有定位孔（ADR-0207 的单螺钉装法）"),
                             "thread": _pv("M12", page, quote, "for screw 列 M12/M14，按 M12 用")}}],
         "envelope": E._envelope(L, B2, A)}
    return c


def build() -> list[dict]:
    out = []
    for series, page, quote in ROWS:
        out += [strap(series, page, quote, "steel"), strap(series, page, quote, "alu")]
    return out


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

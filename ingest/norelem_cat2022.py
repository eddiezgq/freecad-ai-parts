"""诺瑞勒 2022 年产品目录（M1b，ADR-0205、ADR-0207、ADR-0040）：定位支脚 02040（外螺纹型，支承钉 rest_pad）、可调挡块 03083（挡块 stop）→ fixture_element 组件。

来源：诺瑞勒公开发行的 2022 年产品目录第 1 册（THE BIG GREEN BOOK 2022, Book 1），张国庆 2026-12-08 发来，放 data/raw/norelem/
（不入 git），SHA-256 登记在 data/sources.yaml 的 norelem 下。目录印的页码与 PDF 页码相同。
诺瑞勒按德国著作权法 §44b(3) 保留了文本与数据挖掘，所以下面的录入表由 Claude（经张国庆授权，ADR-0040）对照目录原页图像
逐行核对；每行记页码和该行原文（各列按表头次序），代码只解析这些原文，测试不对 PDF 做自动文字抽取。不联网、不调用 AI。

收了哪些（只收能拧进孔系底板 M12、M16 螺纹孔的，与库里诺瑞勒 01126 孔系底板配套）：
- 02040 定位支脚，外螺纹型 A（平面，Ra 0.8）、B（凸面）、C（齿面）、K（硬质合金齿面）、L（POM 嵌件）的 M12、M16 规格（A 型另收 M8 两档，装自研小孔距过渡板，ADR-0260 S9），
  第 130–131 页。M6–M10 配不上库里的底板，这批不收。
- D、E、F 型是内螺纹（第 130 页图上 G 在本体里，深 T），要另配双头螺柱才能装到孔系上，这批不收。

目录怎么读（第 130 页图）：
- H 是六角台肩底面（压在底板顶面上）到工作面的高度：A 型注 H±0,01，B、C、K、L 型注 H±0,1。
- B 是外螺纹长（拧进底板），G 是螺纹；E 是六角对角宽、SW 是六角对边宽；D1 是工作面直径（A、L 型平面，C、K 型齿面）。
- 外形长、宽取 E（六角外接圆，偏保守）；高取 H（板面以上）。外螺纹在板面以下，不进外形。
- 接触面：A 型写平面 flat、直径 D1（F9 按平面算接触刚度）；B 型目录只说凸面（convex），没说是球面、也没给半径，
  contact_shape 不写（拼装时只认中心一点，F9 判 unknown）；C、K 型齿面、L 型 POM 嵌件不是 F9 会算的平面或球面，
  contact_shape 不写，只写工作面直径 D1（拼装时接触点落在这个圆里）。
- 外螺纹长 B 元件格式里还没有字段，没写（拧进深度暂不核，见 STATUS 待议）。
- 面内位置只靠螺纹间隙，目录没给螺纹公差带，元件面内位置误差判 unknown（ADR-0205 第 3 条）。

命令：python -m ingest.norelem_cat2022 --out data/library/fixture_element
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
REVIEW = "对照目录原页图像逐行核对：Claude（经张国庆授权，ADR-0040）（2026-12-09）"
QUOTES = {
    "title": "02040 Positioning feet",
    "note": "Note: Positioning feet are used as supports, stops and thrust pads for fixtures and general machine and appliance construction.",
    "mat": "Material: Steel. Version: Case-hardened and black oxidised.",
    "forms": {
        "A": "Form A: External thread and flat face",
        "B": "Form B: External thread and convex face",
        "C": "Form C: External thread and serrated face",
        "K": "Form K: External thread and carbide serrated face",
        "L": "Form L: External thread and POM insert",
    },
    "H": {"A": "图：A 型 H±0,01，工作面 0,8（Ra）", "B": "图：B 型 H±0,1", "C": "图：C 型 H±0,1", "K": "图：K 型 H±0,1",
          "L": "图：L 型 H±0,1，工作面 0,8（Ra）"},
}
H_TOL = {"A": 0.01, "B": 0.1, "C": 0.1, "K": 0.1, "L": 0.1}

# 每行：(页码, 该行原文)；原文各列按表头次序
# A、C、K、L 型：Order No. Form B D1 G H E SW Tightening-torque-max.-Nm
# B 型（没有 D1）：Order No. Form B G H E SW Tightening-torque-max.-Nm
ROWS_02040_M8 = [                                              # M8 两档：装小孔距过渡板（ADR-0260 S9，2026-12-22 录）
    (130, "02040-1081 A 10 17 M8 8 19,4 17 18"), (130, "02040-1101 A 10 17 M8 10 19,4 17 18"),
]
ROWS_02040 = [
    (130, "02040-110 A 14 22 M12 10 25,2 22 60"),
    (130, "02040-115 A 14 22 M12 15 25,2 22 60"),
    (130, "02040-1151 A 19 30 M16 15 33 30 140"),
    (130, "02040-1201 A 19 30 M16 20 33 30 140"),
    (131, "02040-210 B 14 M12 10 25,2 22 60"),
    (131, "02040-215 B 14 M12 15 25,2 22 60"),
    (131, "02040-2151 B 19 M16 15 33 30 140"),
    (131, "02040-2201 B 19 M16 20 33 30 140"),
    (131, "02040-310 C 14 22 M12 10 25,2 22 60"),
    (131, "02040-315 C 14 22 M12 15 25,2 22 60"),
    (131, "02040-3151 C 19 30 M16 15 33 30 140"),
    (131, "02040-3201 C 19 30 M16 20 33 30 140"),
    (131, "02040-710 K 14 22 M12 10 25,2 22 60"),
    (131, "02040-715 K 14 22 M12 15 25,2 22 60"),
    (131, "02040-7151 K 19 30 M16 15 33 30 140"),
    (131, "02040-7201 K 19 30 M16 20 33 30 140"),
    (131, "02040-810 L 14 22 M12 10 25,2 22 60"),
    (131, "02040-815 L 14 22 M12 15 25,2 22 60"),
    (131, "02040-8151 L 19 30 M16 15 33 30 140"),
    (131, "02040-8201 L 19 30 M16 20 33 30 140"),
]


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def _src(page: int, quote: str) -> dict:
    return {"doc": DOC, "page": page, "note": f"{REVIEW}，目录第 {page} 页原文“{quote}”"}


def _pv(value, page: int, quote: str, condition: str | None = None) -> dict:
    out = {"value": value, "source": _src(page, quote), "method": "manual", "confidence": 1.0, "reviewed": True}
    if condition:
        out["condition"] = condition
    return out


def _computed(value, formula: str) -> dict:
    return {"value": value, "source": {"formula": formula}, "method": "computed", "confidence": 1.0, "reviewed": False}


def parse_02040(quote: str) -> dict:
    """一行原文 → 各列（数值已换成 float）"""
    cells = quote.split()
    if cells[1] == "B":
        order, form, b, g, h, e, sw, t = cells
        d1 = None
    else:
        order, form, b, d1, g, h, e, sw, t = cells
    return {"order": order, "form": form, "B": _f(b), "D1": None if d1 is None else _f(d1), "G": g, "H": _f(h),
            "E": _f(e), "SW": _f(sw), "torque": _f(t)}


def foot_02040(page: int, quote: str) -> dict:
    r = parse_02040(quote)
    form, order = r["form"], r["order"]
    if form not in H_TOL:
        raise ValueError(f"{order}：{form} 型不是外螺纹型，这批不收")
    H, Ec = r["H"], r["E"]
    tol = H_TOL[form]
    c = {"id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
         "status": "active", "license": "params-only",
         "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_cat2022.py）；"
                  f"{QUOTES['forms'][form]}；外螺纹 {r['G']} 长 {r['B']:g} mm 拧进孔系底板的螺纹孔，六角台肩压在板面上（ADR-0205）；"
                  f"外形长、宽取六角对角 E（对边 SW {r['SW']:g}）；目录不给质量、允许载荷"),
         "params": {
             "element_kind": _pv("rest_pad", 130, QUOTES["note"],
                                 "定位支脚当支承、挡块用（ADR-0205：顶面是工作面、不能再往上叠）"),
             "layer": _computed("contact", "按种类定（ADR-0177 第 2 条）：支承钉直接碰零件，接触层"),
             "material": _pv("steel", 130, QUOTES["mat"], "本体" + {"K": "；工作面是硬质合金齿", "L": "；工作面是 POM 嵌件"}.get(form, "")),
             "thread": _pv(r["G"], page, quote, "G（外螺纹）"),
             "length_mm": _pv(Ec, page, quote, "外形 = E（六角对角）"),
             "width_mm": _pv(Ec, page, quote, "外形 = E（六角对角）"),
             "height_mm": {"nominal": H, "tol_upper": tol, "tol_lower": -tol,
                           "source": {"doc": DOC, "page": page,
                                      "note": f"{REVIEW}，目录第 {page} 页原文“{quote}”；H 公差见第 130 页{QUOTES['H'][form]}"},
                           "method": "manual", "confidence": 1.0, "reviewed": True,
                           "condition": "H：六角台肩底面（压在底板顶面上）到工作面；外螺纹在板面以下，不算"},
             "max_tightening_torque_nm": _pv(r["torque"], page, quote, "Tightening torque max. Nm"),
         },
         "ports": [{"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
                    "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                    "spec": {"role": _computed("mount", "外螺纹拧进孔网螺纹孔的那一面（台肩底面）"),
                             "positions_mm": [[0.0, 0.0]],
                             "mount_kind": _computed("thread", "外螺纹拧进孔网的螺纹孔，没有定位孔（ADR-0205）"),
                             "thread": _pv(r["G"], page, quote, "G（外螺纹）")}}],
         "envelope": E._envelope(Ec, Ec, H)}
    p = c["params"]
    if r["D1"] is not None:
        p["contact_diameter_mm"] = _pv(r["D1"], page, quote, "D1（工作面直径）" + (
            "" if form == "A" else "；不是平面接触（齿面或 POM 嵌件），contact_shape 不写，F9 不按平面算"))
    if form == "A":
        p["contact_shape"] = _pv("flat", 130, QUOTES["forms"]["A"])
    return c


# 03083 可调挡块（M1b 第 2 批，ADR-0207），第 213 页。各列按表头次序：Order No. A B C D E F G(hole for DIN 912 cap screw) H J K
# 图（第 213 页）：六角本体用一颗 DIN 912 内六角螺钉穿过中心孔 G 拧进孔网；顶丝（螺纹 A、全长 K）穿过本体、端头顶住零件，
# 用螺母锁紧；D、C、B 是三个顶丝孔中心离本体底面的高度（三个孔开在不同的六角面上），E 本体高，F 对边宽，J 对角宽。
# 只收 G = M12、M16 两件（配库里诺瑞勒 M12、M16 孔系底板）；M8 的 03083-08032 配不上，不收。
ROWS_03083 = [
    (213, "03083-12050 M12 50 40 32 60 36 M12 12 41,6 100"),
    (213, "03083-16063 M16 63 50 40 80 46 M16 16 53,1 100"),
]
QUOTES_03083 = {
    "title": "03083 Stops adjustable",
    "mat": "Material: Body and set screw carbon steel.",
    "note": "Note: The adjustable stops have three tapped holes to accept the set screws.",
}


def parse_03083(quote: str) -> dict:
    order, a, b, c, d, e, f, g, h, j, k = quote.split()
    return {"order": order, "A": a, "B": _f(b), "C": _f(c), "D": _f(d), "E": _f(e), "F": _f(f), "G": g, "H": _f(h),
            "J": _f(j), "K": _f(k)}


def stop_03083(page: int, quote: str) -> dict:
    r = parse_03083(quote)
    order, J, E_ = r["order"], r["J"], r["E"]
    c = {"id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
         "status": "active", "license": "params-only",
         "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_cat2022.py）；"
                  f"{QUOTES_03083['title']}；六角本体用一颗 DIN 912 {r['G']} 内六角螺钉压在孔系底板上（ADR-0207，螺钉不随货、另配），"
                  f"顶丝 {r['A']} 长 {r['K']:g} mm 穿过本体、端头顶住零件，伸出量由引擎按 ADR-0207 第 3 条的设计规则限定；"
                  f"外形长、宽取六角对角 J（对边 F {r['F']:g}）；目录不给质量、允许载荷、伸出量范围"),
         "params": {
             "element_kind": _pv("stop", page, QUOTES_03083["title"], "可调挡块：接触点是顶丝端头（ADR-0207）"),
             "layer": _computed("contact", "按种类定（ADR-0177 第 2 条）：挡块直接碰零件，接触层"),
             "material": _pv("steel", page, QUOTES_03083["mat"], "本体和顶丝"),
             "length_mm": _pv(J, page, quote, "外形 = J（六角对角）"),
             "width_mm": _pv(J, page, quote, "外形 = J（六角对角）"),
             "height_mm": _pv(E_, page, quote, "E（本体高）"),
             "body_height_mm": _pv(E_, page, quote, "E（本体高）"),
             "body_across_flats_mm": _pv(r["F"], page, quote, "F（六角对边宽）"),
             "stop_screw_thread": _pv(r["A"], page, quote, "A（顶丝螺纹）"),
             "stop_screw_length_mm": _pv(r["K"], page, quote, "K（顶丝全长）"),
             "stop_screw_heights_mm": _pv([r["D"], r["C"], r["B"]], page, quote,
                                          "D、C、B（三个顶丝孔中心离本体底面的高度；三孔在不同的六角面上，"
                                          + QUOTES_03083["note"] + "）"),
         },
         "ports": [{"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
                    "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                    "spec": {"role": _computed("mount", "本体底面，压在孔系底板顶面上"),
                             "positions_mm": [[0.0, 0.0]],
                             "mount_kind": _computed("screw", "一颗 DIN 912 螺钉穿过本体中心孔拧进孔网，没有定位孔（ADR-0207）"),
                             "thread": _pv(r["G"], page, quote, "G（hole for DIN 912 cap screw）")}}],
         "envelope": E._envelope(J, J, E_)}
    return c


def build_m8() -> list[dict]:
    """M8 几件（ADR-0260 S9），核对日期 2026-12-22"""
    return [json.loads(json.dumps(foot_02040(*r), ensure_ascii=False).replace(REVIEW, REVIEW.replace("2026-12-09", "2026-12-22"))) for r in ROWS_02040_M8]


def build() -> list[dict]:
    return [foot_02040(*r) for r in ROWS_02040] + [stop_03083(*r) for r in ROWS_03083]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "data" / "library" / "fixture_element"))
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    comps = build() + build_m8()
    for c in comps:
        (out / f"{c['id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"写了 {len(comps)} 个元件到 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

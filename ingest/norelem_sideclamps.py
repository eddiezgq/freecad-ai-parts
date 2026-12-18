"""诺瑞勒 2022 年产品目录第 1 册（ADR-0040、ADR-0260 S4 补砖）：侧压器 04460（side_clamp）→ fixture_element 组件。

来源与规矩同 ingest/norelem_cat2022.py：目录第 1 册（data/raw/norelem/，不入 git，SHA-256 登记在 data/sources.yaml 的 norelem 下），
由 Claude（经张国庆授权，ADR-0040）对照原页图像逐行核对；每行记页码和该行原文（各列按表头次序），代码只解析这些原文，
测试不对 PDF 做自动文字抽取。不联网、不调用 AI。

收了哪些（第 524 页，04460 侧压器，A 型平钳口 / B 型棱形钳口）：
- 只收 D = M12、M16 两档（04460-114/-214、04460-118/-218，共 4 件）：用一颗 D 规格的螺钉穿过本体孔 D1，
  拧进诺瑞勒 01126 孔系底板的 M12 或 M16 螺纹孔（第 524 页底部安装图：螺钉穿过本体拧进下面的工作台）。
  M8 档（04460-110/-210）配不上库里的底板，不收。
- 目录没写螺钉随不随货，也没写螺钉长度，这里只记螺纹，螺钉另配。
- 04461（带支承侧压器）、04462（T 形槽压紧器）不在这批：04461 要另配可调支承，04462 是装在机床 T 形槽里的，装不到孔系上。

目录怎么读（第 524 页图）：
- B 是俯视宽，L 是俯视长（沿推的方向），H 是本体高（底面到钳口顶），L1 是螺钉轴线到钳口前端的距离，
  S1 是钳口行程（拧球头推紧螺钉，钳口向前推进 S1）。夹紧力 N 是表里直接印的“Clamping force N”，同表另有“拧紧力矩 max. Nm”一列。
- 外形：长取 L、宽取 B、高取 H；端口在螺钉轴线上；包络是以螺钉轴线为中心的长方体，长取 2·max(L1, L−L1)（包络格式只有居中的方块，
  取偏保守的值），宽 B，高 H。

目录没写、所以没写的字段（不估、不推）：
- push_face_height_range_mm（推压面高度范围）：图只标了本体高 H、底座厚 H2、H1（螺栓头到底座顶），没标钳口推压面的上下沿，
  推压面下沿图上读不准，不写；
- push_face_width_mm（推压面宽）：目录没标钳口宽（B 是整个本体宽，钳口宽图上读不出来），不写；
- push_reach_range_mm（可用行程范围）、push_open_reach_mm（松开后退让位置）：目录只给钳口行程 S1，没给钳口初始位置相对外形的距离，
  也没说在哪一段行程里能达到标称夹紧力，不写；S1 本身目前没有对应的参数名，也没写（见报告：要加的名字）；
- 夹紧力对应的拧紧力矩：表里的“夹紧力”和“拧紧力矩 max.”是两列，没写夹紧力是在最大拧紧力矩下取得的，所以夹紧力的工况只写“目录列 Clamping force N”，
  不写 when 条件；
- 质量、钳口硬度、螺钉长度：目录不给。
缺了推压面几个参数的 side_clamp 拼装搜索会跳过（assemble.py：侧压器缺什么，没用），这是照实记的结果，不是错误。

命令：python -m ingest.norelem_sideclamps --out data/library/fixture_element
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
QUOTES = {
    "title": "04460 Side clamps",
    "mat": "Material: Steel. Version: Case-hardened and black oxidised.",
    "note": ("Note: Tightening the ball-end thrust screw moves the jaw plates forwards. The workpiece is pushed against the fixed stop "
             "and simultaneously forced down onto the seating face."),
    "forms": {"A": "Form A: with flat jaw", "B": "Form B: with prism jaw"},
}
PAGE = 524

# 每行：(页码, 该行原文)；原文各列按表头次序：
# Order No. Form A, Order No. Form B, Slot width, B, D, D1, H, H1, H2, L, L1, S1 (travel), Clamping force N, Tightening torque max. Nm
# 只收 D = M12、M16（M8 的 04460-110/-210 配不上库里的孔系底板，不收）
ROWS_04460 = [
    (524, "04460-114 04460-214 14 48 M12 12,5 37 30 11 72 40 4 15000 9"),
    (524, "04460-118 04460-218 18 68 M16 16,5 47 35 13 86 41 7 21500 20"),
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


def parse_04460(quote: str) -> dict:
    a, b, slot, bw, d, d1, h, h1, h2, ln, l1, s1, f, t = quote.split()
    return {"order_A": a, "order_B": b, "slot": _f(slot), "B": _f(bw), "D": d, "D1": _f(d1), "H": _f(h), "H1": _f(h1),
            "H2": _f(h2), "L": _f(ln), "L1": _f(l1), "S1": _f(s1), "F": _f(f), "T": _f(t)}


def side_clamp(page: int, quote: str, form: str) -> dict:
    r = parse_04460(quote)
    order = r["order_A"] if form == "A" else r["order_B"]
    L, B, H, L1 = r["L"], r["B"], r["H"], r["L1"]
    env_len = 2 * max(L1, L - L1)
    return {
        "id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
        "status": "active", "license": "params-only",
        "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_sideclamps.py）；"
                 f"{QUOTES['title']}，{QUOTES['forms'][form]}；用一颗 {r['D']} 螺钉穿过本体孔 D1 = {r['D1']:g} mm 拧进孔系底板的 {r['D']} 螺纹孔"
                 f"（螺钉目录没写随不随货、没写长度，另配）；外形长 L、宽 B、高 H，端口在螺钉轴线上，包络取以螺钉轴线为中心、"
                 f"长 2·max(L1, L−L1) = {env_len:g} mm 的方块（偏保守）；钳口行程 S1 = {r['S1']:g} mm（暂无对应参数名，没写）；"
                 f"推压面高度范围、推压面宽、可用行程、松开退让位置目录没标，没写，所以侧压器拼装搜索暂不用这个元件"),
        "params": {
            "element_kind": _pv("side_clamp", page, QUOTES["title"], "只夹紧、不定位；钳口沿俯视长度方向推"),
            "layer": _computed("holding", "按种类定：压紧件是夹持层（ADR-0177 第 2 条）"),
            "material": _pv("steel", page, QUOTES["mat"], "本体"),
            "length_mm": _pv(L, page, quote, "L（俯视长，沿推的方向）"),
            "width_mm": _pv(B, page, quote, "B（俯视宽）"),
            "height_mm": _pv(H, page, quote, "H（本体高：底面到钳口顶）"),
            "clamping_force_n": _pv(r["F"], page, quote, "目录列 Clamping force N；目录没写对应的拧紧力矩"),
            "max_tightening_torque_nm": _pv(r["T"], page, quote, "Tightening torque max. Nm（列名；目录没写是哪颗螺钉）"),
        },
        "ports": [{"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
                   "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                   "spec": {"role": _computed("mount", "本体底面，压在孔系底板顶面上"),
                            "positions_mm": [[0.0, 0.0]],
                            "mount_kind": _computed("screw", "一颗螺钉穿过本体孔拧进孔网，没有定位孔"),
                            "thread": _pv(r["D"], page, quote, "D（螺钉螺纹）")}}],
        "envelope": E._envelope(env_len, B, H),
    }


def build() -> list[dict]:
    return [side_clamp(p, q, f) for p, q in ROWS_04460 for f in ("A", "B")]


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

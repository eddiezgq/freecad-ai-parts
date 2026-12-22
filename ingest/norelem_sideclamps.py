"""诺瑞勒 2022 年产品目录第 1 册（ADR-0040、ADR-0260 S4 补砖）：侧压器 04460、04515（side_clamp）→ fixture_element 组件。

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

第 536 页的 04515（凸轮侧压器，ADR-0260 S7）：只收 M12 一档（04515-121；M8、M10 配不上库里的底板）。中间一颗 D 螺钉连本体拧进底板，
拧六角凸轮（SW）钳口向前推、带下压。图上标全了拼装要的推压参数：
- 推压面高度：钳口顶离底面 H1、钳口高 H2，所以推压面是 [H1 − H2, H1]。这是钳口收回时的位置；钳口绕销转着往前推，
  推出后推压面会略转、略降，目录没标转动中心，照收回位置写，条件里写明；
- 推压面宽 B；中间有 B1 宽的让位缺口，实际是两边各 (B − B1)/2 宽的两条在推；
- 行程：L1 是螺钉轴线到收回时钳口前端，S 是行程。外形前沿就取收回的钳口前端，可用行程 [0, S]，松开后退到 0；
- 夹紧力、拧紧力矩两列都有，目录没写夹紧力是在最大拧紧力矩下、哪一段行程里取得的，工况照实写。
- 外形高取 H（六角头顶），比钳口顶高；包络以螺钉轴线为中心，长取 2·max(L1, L − L2)（L2 是本体前端到轴线）。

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

PAGE_04515 = 536
QUOTES_04515 = {"title": "04515 Side clamps with cam", "mat": "Material: Carbon steel. Version: Black oxidised."}
# 每行原文各列按表头次序：Order No., B, B1, D, H, H1, H2, H3, H4, L, L1, L2, SW, SW1, Travel S, Clamping force kN, Tightening torque max. Nm
ROWS_04515 = ["04515-121 46 14 M12 35 30 12 11 17 62 39,5 37,5 27 10 5,5 7 70"]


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


def cam_side_clamp(quote: str) -> dict:
    """04515 凸轮侧压器（第 536 页）"""
    c = quote.split()
    order, d = c[0], c[3]
    B, B1, H, H1, H2, _h3, _h4, L, L1, L2, _sw, _sw1, S, F, T = (_f(x) for x in (*c[1:3], *c[4:]))
    page, env_len = PAGE_04515, 2 * max(L1, L - L2)
    return {
        "id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
        "status": "active", "license": "params-only",
        "note": (f"参数取自厂商公开产品目录 {DOC}（ADR-0040），对照原页图像逐行核对（ingest/norelem_sideclamps.py）；{QUOTES_04515['title']}；"
                 f"中间一颗 {d} 螺钉连本体拧进孔系底板，拧六角凸轮推钳口；外形前沿取收回时的钳口前端，端口在螺钉轴线上，"
                 f"包络以螺钉轴线为中心、长 2·max(L1, L−L2) = {env_len:g} mm（偏保守）；钳口中间有 {B1:g} mm 宽的让位缺口，两边两条在推"),
        "params": {
            "element_kind": _pv("side_clamp", page, QUOTES_04515["title"], "只夹紧、不定位；钳口沿俯视长度方向推，带下压"),
            "layer": _computed("holding", "按种类定：压紧件是夹持层（ADR-0177 第 2 条）"),
            "material": _pv("steel", page, QUOTES_04515["mat"], "本体"),
            "length_mm": _pv(env_len, page, quote, "2·max(L1, L − L2)：以螺钉轴线为中心，前沿是收回时的钳口前端"),
            "width_mm": _pv(B, page, quote, "B（俯视宽）"),
            "height_mm": _pv(H, page, quote, "H（底面到六角头顶）"),
            "clamping_force_n": _pv(F * 1000, page, quote, "目录列 Clamping force kN；目录没写对应的拧紧力矩和行程位置"),
            "max_tightening_torque_nm": _pv(T, page, quote, "Tightening torque max. Nm（拧六角凸轮）"),
            "push_face_height_range_mm": _pv([H1 - H2, H1], page, quote, "[H1 − H2, H1]：钳口收回时；推出时钳口绕销转，会略降，目录没标降多少"),
            "push_face_width_mm": _pv(B, page, quote, f"B；中间 B1 = {B1:g} mm 是让位缺口，两边两条在推"),
            "push_reach_range_mm": _pv([0.0, S], page, quote, "[0, S]：从收回时的钳口前端（外形前沿）量；目录没写哪一段行程里能到标称夹紧力"),
            "push_open_reach_mm": _pv(0.0, page, quote, "收回时钳口前端就是外形前沿（L1）"),
        },
        "ports": [{"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
                   "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                   "spec": {"role": _computed("mount", "本体底面，压在孔系底板顶面上"),
                            "positions_mm": [[0.0, 0.0]],
                            "mount_kind": _computed("screw", "中间一颗螺钉拧进孔网，没有定位孔"),
                            "thread": _pv(d, page, quote, "D（螺钉螺纹）")}}],
        "envelope": E._envelope(env_len, B, H),
    }


def build() -> list[dict]:
    return [side_clamp(p, q, f) for p, q in ROWS_04460 for f in ("A", "B")] + [cam_side_clamp(q) for q in ROWS_04515]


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

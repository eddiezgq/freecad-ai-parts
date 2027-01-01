"""HAINBUCH 手拧弹簧夹头座 MANOK plus 65、胀套心轴 MANDO T211（0–4 号）→ fixture_element 组件（ADR-0260 S39）。

来源：官网公开的 MANOK plus 使用说明书第 3 节、MANDO T211 技术数据表，只录参数（ADR-0040）。读的是网页取回的文字，图没有看到，reviewed 一律写 false。
径向力是绕一圈的总和，最大力矩时的值；上下限见规则表 scheme-chuck 的 round_low、round_high。
心轴的座高 = 总长 − 前段长（五个规格都在 97–102 mm，和座的实际高对得上）；底座外径取最小的法兰 Ø140。
没写：重量按法兰变，没录；夹头、胀套是附件，按直径挑，不单独入库。

命令：python -m ingest.hainbuch --out data/library/fixture_element
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.fixture import elements as E

VENDOR = "HAINBUCH GmbH Spannende Technik"
# 号：(孔径范围, 径向力 kN, 夹持长 AG, 力矩 BC, 拉杆头高 HZ, 挡环外径 AZ, 前段长 H, 总长 I)
MANDO = {0: ((20.0, 28.0), 42.0, 22.0, 10.0, 7.5, 65.0, 40.0, 140.0), 1: ((26.0, 38.0), 42.0, 26.0, 20.0, 11.0, 69.0, 51.0, 150.0), 2: ((36.0, 54.0), 85.0, 43.0, 25.0, 10.0, 93.0, 71.0, 170.0),
         3: ((50.0, 80.0), 105.0, 49.0, 55.0, 11.0, 96.0, 78.0, 180.0), 4: ((69.0, 120.0), 150.0, 59.0, 55.0, 16.0, 100.0, 98.0, 195.0)}


def _pv(value, doc: str, quote: str, condition: str | None = None) -> dict:
    d = {"value": value, "method": "manual", "confidence": 0.9, "reviewed": False, "source": {"doc": doc, "note": f"数据表：{quote}"}}
    return d | ({"condition": condition} if condition else {})


def _comp(cid: str, model: str, params: dict, size, note: str) -> dict:
    layer = {"value": "holding", "method": "computed", "confidence": 1.0, "reviewed": False, "source": {"formula": "按种类定：压紧件是夹持层（ADR-0177 第 2 条）"}}
    return {"id": f"fixture_element.hainbuch.{cid}", "category": "fixture_element", "vendor": VENDOR, "model": model, "license": "params-only", "status": "active",
            "params": {"element_kind": params.pop("element_kind"), "layer": layer, **params}, "ports": [], "envelope": E._envelope(*size), "note": note}


def manok() -> dict:
    p = lambda v, q, c=None: _pv(v, "src-hainbuch-manok-plus", q, c)
    return _comp("manok-plus-65", "MANOK plus 65", {
        "element_kind": p("chuck", "Manual stationary chuck MANOK plus, size 65", "弹簧夹头座：定中心和夹紧是同一件"),
        "clamping_force_n": p(105000.0, "Size 65：Max radial clamping force 105 kN", "绕一圈的总和，扳手力矩 90 N·m 时"),
        "max_tightening_torque_nm": p(90.0, "Size 65：Max actuating torque 90 Nm"),
        "grip_external_range_mm": p([3.0, 65.0], "Size 65：Clamping range 3–65 mm", "换夹头，每 0.5 mm 一档"),
        "length_mm": p(184.0, "Size 65：184 x 184 x 120 mm"), "width_mm": p(184.0, "Size 65：184 x 184 x 120 mm"), "height_mm": p(120.0, "Size 65：184 x 184 x 120 mm"),
    }, (184.0, 184.0, 120.0), "参数取自厂商公开说明书；固定在机床工作台上的螺钉没有录")


def mando(n: int) -> dict:
    rng, kn, ag, t, hz, az, h, total = MANDO[n]
    p = lambda v, q, c=None: _pv(v, "src-hainbuch-mando-t211", q, c)
    return _comp(f"mando-t211-{n}", f"MANDO T211 - {n}", {
        "element_kind": p("chuck", f"Mandrel MANDO T211, size {n}", "胀套心轴：定中心和夹紧是同一件"),
        "clamping_force_n": p(kn * 1000, f"Size {n}：Max radial clamping force {kn:g} kN", f"绕一圈的总和，扳手力矩 {t:g} N·m 时"),
        "max_tightening_torque_nm": p(t, f"Size {n}：Max actuating torque BC {t:g} Nm"),
        "grip_internal_range_mm": p(list(rng), f"Size {n}：Clamping range A {rng[0]:g}–{rng[1]:g} mm", "换胀套"),
        "grip_length_mm": p(ag, f"Size {n}：Max clamping length AG {ag:g}"), "mandrel_protrusion_mm": p(h, f"Size {n}：Length H {h:g}"),
        "draw_bolt_head_height_mm": p(hz, f"Size {n}：Draw bolt head height HZ {hz:g}"), "stop_diameter_mm": p(az, f"Size {n}：End-stop outer Ø AZ {az:g}"),
        "length_mm": p(140.0, "Outer Ø AW 140（最小的法兰）"), "width_mm": p(140.0, "Outer Ø AW 140（最小的法兰）"),
        "height_mm": p(total - h, f"Size {n}：Total length I {total:g} − Length H {h:g}", "从法兰背面到挡环安装面，两个数相减"),
    }, (140.0, 140.0, total), "参数取自厂商公开数据表；法兰、固定在机床工作台上的螺钉没有录")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    out = ap.parse_args().out
    for c in (manok(), *map(mando, MANDO)):
        (out / f"{c['id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

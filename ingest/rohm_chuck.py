"""Röhm 三爪卡盘 → fixture_element 组件：DURO-M（盘丝，ADR-0260 S27）、DURO-T（齿条，夹紧力大，S38），各 200 / 250 / 315。

来源：Röhm 官网公开的车床卡盘目录（PG3 Lathe chucks，2024-07-09 版，英文）：力矩、总夹紧力、软顶爪外形、夹持范围；同一家的旧版目录（EDITION 8）里
ZS 型的卡盘高、爪高，两份的力矩、夹紧力、通孔一致。读的是网页取回的文字，图没有看到，所以 reviewed 一律写 false。
总夹紧力是三个爪径向力的总和（目录注明按 DIN 6350，卡盘完好、涂 F80 油脂）。
DURO-T 的数都取自旧版目录：盘高那一栏只标字母 D，按重量反算是盘高（Ø206 × 81 的实心钢盘 21.2 kg，目录 18.6 kg，差的是通孔和爪槽；另两个规格一样对得上）；爪宽取不带台阶的软顶爪 AB。
没写：基爪和顶爪的连接尺寸、重量、定心精度。

命令：python -m ingest.rohm_chuck --out data/library/fixture_element
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.fixture import elements as E

VENDOR, DOC, OLD = "Röhm GmbH", "src-rohm-lathe-chucks", "src-rohm-lathe-chucks-ed8"
# 规格：(卡盘高, 爪高, 通孔, 力矩 N·m, 总夹紧力 kN, 软顶爪 长 高 宽, 外夹范围, 内撑范围)
SIZES = {200: (73.5, 32.5, 55.0, 140.0, 55.0, (79.5, 42.5, 30.0), (4.0, 200.0), (44.0, 186.0)), 250: (82.0, 40.0, 76.0, 150.0, 63.0, (95.3, 52.5, 36.0), (5.0, 250.0), (59.0, 236.0)),
         315: (95.0, 46.0, 103.0, 180.0, 69.0, (109.5, 57.5, 42.0), (6.0, 315.0), (96.0, 305.0))}


# 齿条卡盘：(盘高 D, 外径 A1, 力矩, 总夹紧力 kN, 软顶爪 AB 宽, 外夹范围, 内撑范围)
BAR = {200: (81.0, 206.0, 155.0, 114.0, 22.0, (7.0, 207.0), (71.0, 214.0)), 250: (92.0, 256.0, 190.0, 185.0, 30.4, (8.0, 253.0), (99.0, 261.0)),
       315: (111.0, 322.0, 210.0, 240.0, 34.3, (12.0, 323.0), (102.0, 319.0))}


def _pv(value, quote: str, condition: str | None = None, doc: str = DOC) -> dict:
    d = {"value": value, "method": "manual", "confidence": 0.9, "reviewed": False, "source": {"doc": doc, "note": f"目录表格：{quote}"}}
    return d | ({"condition": condition} if condition else {})


def build(size: int) -> dict:
    H, _jh, _bore, t, kn, (_jl, _h, jw), ext, inn = SIZES[size]
    return {
        "id": f"fixture_element.roehm-gmbh.duro-m-{size}", "category": "fixture_element", "vendor": VENDOR, "model": f"DURO-M {size}", "license": "params-only", "status": "active",
        "params": {
            "element_kind": _pv("chuck", "Geared scroll chuck DURO-M, 3-jaw", "三个爪一起动：定中心和夹紧是同一件"),
            "layer": {"value": "holding", "method": "computed", "confidence": 1.0, "reviewed": False, "source": {"formula": "按种类定：压紧件是夹持层（ADR-0177 第 2 条）"}},
            "clamping_force_n": _pv(kn * 1000, f"Size {size}：Total clamping force {kn:g} kN", f"三个爪径向力的总和，扳手力矩 {t:g} N·m 时"),
            "max_tightening_torque_nm": _pv(t, f"Size {size}：Torque {t:g} Nm"),
            "grip_external_range_mm": _pv(list(ext), f"Size {size}：A1–A4", "换爪、反装爪合起来的范围"),
            "grip_internal_range_mm": _pv(list(inn), f"Size {size}：J1–J2", "换爪、反装爪合起来的范围"),
            "length_mm": _pv(float(size), f"A outer diameter {size}"), "width_mm": _pv(float(size), f"A outer diameter {size}"), "height_mm": _pv(H, f"Size {size}：D chuck height {H:g}", "不含爪", OLD),
            "jaw_width_mm": _pv(jw, f"Size {size}：Reversible top jaw UB width {jw:g}", "顶爪的宽"),
            "material": _pv("steel", "DURO-M steel"),
        },
        "ports": [], "envelope": E._envelope(float(size), float(size), H),
        "note": "参数取自厂商公开目录；装在机床工作台上用的过渡盘、压板没有录",
    }


def build_bar(size: int) -> dict:
    H, od, t, kn, jw, ext, inn = BAR[size]
    p = lambda v, q, c=None: _pv(v, q, c, OLD)
    return {
        "id": f"fixture_element.roehm-gmbh.duro-t-{size}", "category": "fixture_element", "vendor": VENDOR, "model": f"DURO-T {size}", "license": "params-only", "status": "active",
        "params": {
            "element_kind": p("chuck", "Key bar chuck DURO-T, 3-jaw", "三个爪一起动：定中心和夹紧是同一件"),
            "layer": {"value": "holding", "method": "computed", "confidence": 1.0, "reviewed": False, "source": {"formula": "按种类定：压紧件是夹持层（ADR-0177 第 2 条）"}},
            "clamping_force_n": p(kn * 1000, f"Size {size}：Max total clamping force {kn:g} kN", f"三个爪径向力的总和，扳手力矩 {t:g} N·m 时"),
            "max_tightening_torque_nm": p(t, f"Size {size}：Max torque on key {t:g} Nm"),
            "grip_external_range_mm": p(list(ext), f"Size {size}：A1–A4", "换爪、反装爪合起来的范围"),
            "grip_internal_range_mm": p(list(inn), f"Size {size}：J1–J3", "换爪、反装爪合起来的范围"),
            "length_mm": p(od, f"Size {size}：A1 {od:g}", "外径"), "width_mm": p(od, f"Size {size}：A1 {od:g}", "外径"), "height_mm": p(H, f"Size {size}：D {H:g}", "不含爪；目录只标字母 D，按重量反算是盘高"),
            "jaw_width_mm": p(jw, f"Size {size}：Unstepped soft top jaw AB width {jw:g}", "软顶爪的宽"),
        },
        "ports": [], "envelope": E._envelope(od, od, H),
        "note": "参数取自厂商公开目录；装在机床工作台上用的过渡盘、压板没有录",
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    out = Path(ap.parse_args().out)
    for c in [*map(build, SIZES), *map(build_bar, BAR)]:
        p = out / f"{c['id']}.json"
        p.write_text(json.dumps(c, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(p)


if __name__ == "__main__":
    main()

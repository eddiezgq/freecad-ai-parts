"""Kurt DX6 六英寸机用平口钳 → fixture_element 组件（ADR-0260 S26）。

来源：Kurt 官网公开的使用说明书 Kurt-DX6_Manual_2024-05-30.pdf（英文）：力矩—夹紧力表和图 3、图 4 的尺寸表；商品页的力矩—夹紧力表与说明书一致，
图 4 的字母对照经销商公开样本（KURT_DX6_Catalog.pdf）里同名的尺寸表。读的是网页取回的文字，图没有看到，所以 reviewed 一律写 false。

尺寸对应（图 4）：A 2.875 = 钳身导轨面离底面（经销商规格 BED HEIGHT 2.875"），H 1.735 = 钳口高（JAW DEPTH 1.735"），B 6.000 = 钳口宽，
AA 9.080 = 最大开口（JAW OPENING 9.08"），C 16.862 = 总长，I 7.391 = 总宽。A + H = 4.61" = OVERALL HEIGHT，对得上。
没写：四个 0.531" 安装孔的孔位（说明书图 5 的字母对应哪一段看不出来，照实不录）、重量、定位精度。

命令：python -m ingest.kurt_vise --out data/library/fixture_element
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.fixture import elements as E

VENDOR, DOC = "Kurt Manufacturing Company", "src-kurt-dx6-manual"
INCH = 25.4
FORCE_LBF = ((10, 500), (20, 1450), (30, 2450), (40, 3450), (50, 4400), (60, 5400), (70, 6350), (80, 7350))        # (ft·lbf, lbf)
LBF_N, FTLB_NM = 4.4482216152605, 1.3558179483314


def _pv(value, quote: str, condition: str | None = None, method: str = "manual") -> dict:
    d = {"value": value, "method": method, "confidence": 0.9, "reviewed": False, "source": {"doc": DOC, "note": f"说明书原文“{quote}”，英制换算"}}
    return d | ({"condition": condition} if condition else {})


def build() -> dict:
    mm = lambda q: round(q * INCH, 2)
    bed, jaw, L, W = mm(2.875), mm(1.735), mm(16.862), mm(7.391)
    top = round(bed + jaw, 2)
    t, f = FORCE_LBF[-1]
    return {
        "id": "fixture_element.kurt-manufacturing-company.dx6", "category": "fixture_element", "vendor": VENDOR, "model": "DX6", "license": "params-only", "status": "active",
        "params": {
            "element_kind": _pv("vise", "DX6 CROSSOVER ANGLOCK VISE", "固定钳口定位、活动钳口夹紧；一件管两件事"),
            "layer": {"value": "holding", "method": "computed", "confidence": 1.0, "reviewed": False, "source": {"formula": "按种类定：压紧件是夹持层（ADR-0177 第 2 条）"}},
            "jaw_width_mm": _pv(mm(6.0), "B 6.000"),
            "jaw_opening_range_mm": _pv([0.0, mm(9.08)], "AA 9.080", "标准钳口装在里面的位置；换位置能开得更大，没录"),
            "push_face_height_range_mm": _pv([bed, top], "A 2.875；H 1.735", "钳口面在高度方向的范围，从钳身底面量起：下端就是导轨面"),
            "clamping_force_n": _pv(round(f * LBF_N), "80 / 7,350", f"手柄力矩 {t} ft·lbf = {t * FTLB_NM:.1f} N·m；各档力矩对应的夹紧力见 scheme-vise 的 force"),
            "max_tightening_torque_nm": _pv(round(t * FTLB_NM, 1), "TORQUE FT-LBS 80"),
            "length_mm": _pv(L, "C 16.862"), "width_mm": _pv(W, "I 7.391"), "height_mm": _pv(top, "A 2.875；H 1.735", "钳口顶"),
            "material": _pv("steel", "80,000 psi ductile iron body, hardened vise bed & jaw plates", "钳口板；钳身是球墨铸铁"),
        },
        "ports": [], "envelope": E._envelope(L, W, top),
        "note": "参数取自厂商公开说明书（英制换算）；四个 1/2 英寸安装孔的孔位没录，装在机床工作台或底板上照说明书图 5",
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    c = build()
    p = Path(ap.parse_args().out) / f"{c['id']}.json"
    p.write_text(json.dumps(c, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(p)


if __name__ == "__main__":
    main()

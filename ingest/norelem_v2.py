"""诺瑞勒第 2 批（A3 PR ③，ADR-0177、ADR-0040）：钻套、定位销、T 形螺栓 → fixture_element 组件。

来源：诺瑞勒官网产品页上的英文数据表。2026-12-05 起诺瑞勒官网对脚本返回浏览器验证页，不绕过；数据表由张国庆用浏览器
从产品页下载后发来，放 data/raw/norelem/（不入 git），SHA-256 登记在 data/sources.yaml 的 norelem 下。
诺瑞勒按德国著作权法 §44b(3) 保留了文本与数据挖掘，所以下面的录入表由 Claude（经张国庆授权，ADR-0040）对照数据表原页图像
逐行核对；每行记页码和该行原文（各列按表头次序），代码只解析这些原文，测试不对 PDF 做自动文字抽取。不联网、不调用 AI。

收了哪些：
- 08900 圆柱钻套 DIN 179 A 型（压装）：内孔 D1 为 3–20 mm 的整数（常用钻头直径），全部长度；其余 0.1 mm 一档的没收，要时再录。
- 08920 快换（可换）钻套 DIN 173-1 L 型：内孔 D1 为 3–20 mm 的整数，全部长度。图上写的是“Form L
  exchangeable bush”，所以归可换钻套（renewable）。
- 07040 T 形螺栓 DIN 787：全部，只有 07040-1080 的 E1/E2、K 在表里是“-”，外形缺，不收。
- 02020 定位销 DIN 6321 B 型（圆柱）、C 型（削边）：全部；A 型是支承钉，不是定位销，这批不收。
- 05120 水平快速夹钳：数据表给了 F（kN），但没说是夹紧力还是保持力，安装孔的位置也没有完整标注，生成不了安装端口，这批不收。

数据表怎么读：
- 08900（第 1 页图）：D1 注 F7，D2 注 n6；“↗ ØT A”是外圆对内孔的跳动 T，跳动不小于同轴度，按同轴度上限记（偏保守）。
- 08920（第 1 页图）：D1 注 F7，D2 注 m6；T1 同上；D3 为肩部直径，L2 为肩部厚度。
- 07040（第 1 页）：M6–M12 调质到 10.9 级，M14–M36 到 8.8 级；表里 Slot width 是适配的 T 形槽宽；K 为头高，E1/E2 为头的长宽，L 为螺杆长。
- 02020（第 2 页图）：D1 注 g6、D2 注 n6（压装），◎ØT A 是 D1 对 D2 的同轴度；C 型的 B 是削边后的圆弧带宽；H 为销头高。
公差带的上下偏差按 ISO 286-2 查（ingest/iso286.py），不是数据表上的数。

命令：python -m ingest.norelem_v2 --out data/library/fixture_element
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
RAW = ROOT / "data" / "raw" / "norelem"
REVIEW = "对照数据表原页图像逐行核对：Claude（经张国庆授权，ADR-0040）（2026-12-05）"
DOCS = {
    "08900": ("src-norelem-08900-a-drill-bushes-din179", "08900-A-Datasheet-4367-Drill-bushes-cylindrical-DIN-179-Form-A-en.pdf"),
    "08920": ("src-norelem-08920-l-push-in-drill-bushes-din173", "08920-L-Datasheet-4379-Push-in-drill-bushes-DIN-173-part-1-Form-L-en.pdf"),
    "07040": ("src-norelem-07040-t-slot-bolts-din787", "07040-Datasheet-3966-T-slot-bolts-DIN-787-en.pdf"),
    "02020": ("src-norelem-02020-locating-pins-din6321", "02020-Datasheet-2276-Locating-pins-and-rest-pads-DIN-6321-en.pdf"),
}
TITLES = {"08900": "08900_A Drill bushes cylindrical, DIN 179, Form A", "08920": "08920_L Push-in drill bushes, DIN 173, part 1, Form L",
          "07040": "07040 T-slot bolts DIN 787", "02020": "02020 Locating pins and rest pads DIN 6321"}
QUOTES = {
    "08900_fit": "第 1 页图：D1 注 F7，D2 注 n6，“↗ ØT A”",
    "08900_mat": "Material: Special low carbon steel",
    "08920_fit": "第 1 页图：D1 注 F7，D2 注 m6，“↗ ØT1 A”，肩部直径 D3、肩部厚 L2",
    "08920_mat": "Material: Special steel",
    "07040_class": "Version: M6-M12 tempered to 10.9, black. M14-M36 tempered to 8.8, black.",
    "07040_mat": "Material: Carbon steel.",
    "02020_fit": "第 2 页图：D1 注 g6，D2 注 n6，“◎ ØT A”；C 型削边宽 B",
    "02020_mat": "Material: Tool steel.",
}

# 每行：(页码, 该行原文)；原文各列按表头次序
# 08900：Order No. Form D1 D2 L1 Product-type R T
ROWS_08900 = [
    (2, '08900-A0300X08 A 3 6 8 short 1 0,01'),
    (2, '08900-A0300X12 A 3 6 12 medium 1 0,01'),
    (2, '08900-A0300X16 A 3 6 16 long 1 0,01'),
    (3, '08900-A0400X08 A 4 7 8 short 1 0,01'),
    (3, '08900-A0400X12 A 4 7 12 medium 1 0,01'),
    (3, '08900-A0400X16 A 4 7 16 long 1 0,01'),
    (3, '08900-A0500X08 A 5 8 8 short 1 0,01'),
    (3, '08900-A0500X12 A 5 8 12 medium 1 0,01'),
    (3, '08900-A0500X16 A 5 8 16 long 1 0,01'),
    (3, '08900-A0600X10 A 6 10 10 short 1,5 0,02'),
    (3, '08900-A0600X16 A 6 10 16 medium 1,5 0,02'),
    (3, '08900-A0600X20 A 6 10 20 long 1,5 0,02'),
    (4, '08900-A0700X10 A 7 12 10 short 1,5 0,02'),
    (4, '08900-A0700X16 A 7 12 16 medium 1,5 0,02'),
    (4, '08900-A0700X20 A 7 12 20 long 1,5 0,02'),
    (4, '08900-A0800X10 A 8 12 10 short 1,5 0,02'),
    (4, '08900-A0800X16 A 8 12 16 medium 1,5 0,02'),
    (4, '08900-A0800X20 A 8 12 20 long 1,5 0,02'),
    (5, '08900-A0900X12 A 9 15 12 short 2 0,02'),
    (5, '08900-A0900X20 A 9 15 20 medium 2 0,02'),
    (5, '08900-A0900X25 A 9 15 25 long 2 0,02'),
    (5, '08900-A1000X12 A 10 15 12 short 2 0,02'),
    (5, '08900-A1000X20 A 10 15 20 medium 2 0,02'),
    (5, '08900-A1000X25 A 10 15 25 long 2 0,02'),
    (6, '08900-A1100X12 A 11 18 12 short 2 0,02'),
    (6, '08900-A1100X20 A 11 18 20 medium 2 0,02'),
    (6, '08900-A1100X25 A 11 18 25 long 2 0,02'),
    (6, '08900-A1200X12 A 12 18 12 short 2 0,02'),
    (6, '08900-A1200X20 A 12 18 20 medium 2 0,02'),
    (6, '08900-A1200X25 A 12 18 25 long 2 0,02'),
    (7, '08900-A1300X16 A 13 22 16 short 2 0,02'),
    (7, '08900-A1300X28 A 13 22 28 medium 2 0,02'),
    (7, '08900-A1300X36 A 13 22 36 long 2 0,02'),
    (7, '08900-A1400X16 A 14 22 16 short 2 0,02'),
    (7, '08900-A1400X28 A 14 22 28 medium 2 0,02'),
    (7, '08900-A1400X36 A 14 22 36 long 2 0,02'),
    (8, '08900-A1500X16 A 15 22 16 short 2 0,02'),
    (8, '08900-A1500X28 A 15 22 28 medium 2 0,02'),
    (8, '08900-A1500X36 A 15 22 36 long 2 0,02'),
    (8, '08900-A1600X16 A 16 26 16 short 2 0,02'),
    (8, '08900-A1600X28 A 16 26 28 medium 2 0,02'),
    (8, '08900-A1600X36 A 16 26 36 long 2 0,02'),
    (8, '08900-A1700X16 A 17 26 16 short 2 0,02'),
    (8, '08900-A1700X28 A 17 26 28 medium 2 0,02'),
    (8, '08900-A1700X36 A 17 26 36 long 2 0,02'),
    (8, '08900-A1800X16 A 18 26 16 short 2 0,02'),
    (8, '08900-A1800X28 A 18 26 28 medium 2 0,02'),
    (8, '08900-A1800X36 A 18 26 36 long 2 0,02'),
    (8, '08900-A1900X20 A 19 30 20 short 3 0,02'),
    (8, '08900-A1900X36 A 19 30 36 medium 3 0,02'),
    (8, '08900-A1900X45 A 19 30 45 long 3 0,02'),
    (8, '08900-A2000X20 A 20 30 20 short 3 0,02'),
    (8, '08900-A2000X36 A 20 30 36 medium 3 0,02'),
    (8, '08900-A2000X45 A 20 30 45 long 3 0,02'),
]

# 08920：Order No. Form D1 D2 L1 Product-type D3 D4 D6 L2 L6 L7 M T1 T2 R1 R2 E1 E2
ROWS_08920 = [
    (2, '08920-L0300X10 L 3 8 10 short 15 - 2,5 8 3 - 4,25 0,02 0,005 1,5 7 11,5 15'),
    (2, '08920-L0300X16 L 3 8 16 medium 15 D1+0,5 2,5 8 3 6 4,25 0,02 0,005 1,5 7 11,5 15'),
    (2, '08920-L0400X10 L 4 8 10 short 15 - 2,5 8 3 - 4,25 0,02 0,005 1,5 7 11,5 15'),
    (2, '08920-L0400X16 L 4 8 16 medium 15 D1+0,5 2,5 8 3 6 4,25 0,02 0,005 1,5 7 11,5 15'),
    (2, '08920-L0500X12 L 5 10 12 short 18 - 2,5 8 3 - 4,25 0,02 0,005 2 7 13 17'),
    (2, '08920-L0500X20 L 5 10 20 medium 18 D1+0,5 2,5 8 3 8 4,25 0,02 0,005 2 7 13 17'),
    (2, '08920-L0500X25 L 5 10 25 long 18 D1+0,5 2,5 8 3 13 4,25 0,02 0,005 2 7 13 17'),
    (3, '08920-L0600X12 L 6 10 12 short 18 - 2,5 8 3 - 4,25 0,02 0,005 2 7 13 17'),
    (3, '08920-L0600X20 L 6 10 20 medium 18 D1+0,5 2,5 8 3 8 4,25 0,02 0,005 2 7 13 17'),
    (3, '08920-L0600X25 L 6 10 25 long 18 D1+0,5 2,5 8 3 13 4,25 0,02 0,005 2 7 13 17'),
    (3, '08920-L0700X12 L 7 12 12 short 22 - 3 10 4 - 6 0,02 0,005 2 8,5 16,5 20'),
    (3, '08920-L0700X20 L 7 12 20 medium 22 D1+0,5 3 10 4 8 6 0,02 0,005 2 8,5 16,5 20'),
    (3, '08920-L0700X25 L 7 12 25 long 22 D1+0,5 3 10 4 13 6 0,02 0,005 2 8,5 16,5 20'),
    (4, '08920-L0800X12 L 8,0 12 12 short 22 - 3 10 4 - 6 0,02 0,005 2 8,5 16,5 20'),
    (4, '08920-L0800X20 L 8,0 12 20 medium 22 D1+0,5 3 10 4 8 6 0,02 0,005 2 8,5 16,5 20'),
    (4, '08920-L0800X25 L 8,0 12 25 long 22 D1+0,5 3 10 4 13 6 0,02 0,005 2 8,5 16,5 20'),
    (4, '08920-L0900X16 L 9 15 16 short 26 - 3 10 4 - 6 0,02 0,005 2 8,5 18 22'),
    (4, '08920-L0900X28 L 9 15 28 medium 26 D1+0,5 3 10 4 12 6 0,02 0,005 2 8,5 18 22'),
    (4, '08920-L0900X36 L 9 15 36 long 26 D1+0,5 3 10 4 20 6 0,02 0,005 2 8,5 18 22'),
    (5, '08920-L1000X16 L 10 15 16 short 26 - 3 10 4 - 6 0,02 0,005 2 8,5 18 22'),
    (5, '08920-L1000X28 L 10 15 28 medium 26 D1+0,5 3 10 4 12 6 0,02 0,005 2 8,5 18 22'),
    (5, '08920-L1000X36 L 10 15 36 long 26 D1+0,5 3 10 4 20 6 0,02 0,005 2 8,5 18 22'),
    (5, '08920-L1100X16 L 11 18 16 short 30 - 3 10 4 - 6 0,02 0,005 2 8,5 20 24'),
    (5, '08920-L1100X28 L 11 18 28 medium 30 D1+0,5 3 10 4 12 6 0,02 0,005 2 8,5 20 24'),
    (5, '08920-L1100X36 L 11 18 36 long 30 D1+0,5 3 10 4 20 6 0,02 0,005 2 8,5 20 24'),
    (6, '08920-L1200X16 L 12 18 16 short 30 - 3 10 4 - 6 0,02 0,005 2 8,5 20 24'),
    (6, '08920-L1200X28 L 12 18 28 medium 30 D1+0,5 3 10 4 12 6 0,02 0,005 2 8,5 20 24'),
    (6, '08920-L1200X36 L 12 18 36 long 30 D1+0,5 3 10 4 20 6 0,02 0,005 2 8,5 20 24'),
    (6, '08920-L1300X20 L 13 22 20 short 34 - 5 12 5,5 - 7 0,02 0,005 3 10,5 23,5 28'),
    (6, '08920-L1300X36 L 13 22 36 medium 34 D1+0,5 5 12 5,5 16 7 0,02 0,005 3 10,5 23,5 28'),
    (6, '08920-L1300X45 L 13 22 45 long 34 D1+0,5 5 12 5,5 25 7 0,02 0,005 3 10,5 23,5 28'),
    (6, '08920-L1400X20 L 14 22 20 short 34 - 5 12 5,5 - 7 0,02 0,005 3 10,5 23,5 28'),
    (6, '08920-L1400X36 L 14 22 36 medium 34 D1+0,5 5 12 5,5 16 7 0,02 0,005 3 10,5 23,5 28'),
    (6, '08920-L1400X45 L 14 22 45 long 34 D1+0,5 5 12 5,5 25 7 0,02 0,005 3 10,5 23,5 28'),
    (7, '08920-L1500X20 L 15 22 20 short 34 - 5 12 5,5 - 7 0,02 0,005 3 10,5 23,5 28'),
    (7, '08920-L1500X36 L 15 22 36 medium 34 D1+0,5 5 12 5,5 16 7 0,02 0,005 3 10,5 23,5 28'),
    (7, '08920-L1500X45 L 15 22 45 long 34 D1+0,5 5 12 5,5 25 7 0,02 0,005 3 10,5 23,5 28'),
    (7, '08920-L1600X20 L 16 26 20 short 39 - 5 12 5,5 - 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1600X36 L 16 26 36 medium 39 D1+1,0 5 12 5,5 16 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1600X45 L 16 26 45 long 39 D1+1,0 5 12 5,5 25 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1700X20 L 17 26 20 short 39 - 5 12 5,5 - 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1700X36 L 17 26 36 medium 39 D1+1,0 5 12 5,5 16 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1700X45 L 17 26 45 long 39 D1+1,0 5 12 5,5 25 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1800X20 L 18 26 20 short 39 - 5 12 5,5 - 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1800X36 L 18 26 36 medium 39 D1+1,0 5 12 5,5 16 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1800X45 L 18 26 45 long 39 D1+1,0 5 12 5,5 25 7 0,02 0,005 3 10,5 26 31'),
    (7, '08920-L1900X25 L 19 30 25 short 46 - 5 12 5,5 - 7 0,02 0,005 3 10,5 29,5 35'),
    (7, '08920-L1900X45 L 19 30 45 medium 46 D1+1,0 5 12 5,5 20 7 0,02 0,005 3 10,5 29,5 35'),
    (7, '08920-L1900X56 L 19 30 56 long 46 D1+1,0 5 12 5,5 31 7 0,02 0,005 3 10,5 29,5 35'),
    (7, '08920-L2000X25 L 20 30 25 short 46 - 5 12 5,5 - 7 0,02 0,005 3 10,5 29,5 35'),
    (7, '08920-L2000X45 L 20 30 45 medium 46 D1+1,0 5 12 5,5 20 7 0,02 0,005 3 10,5 29,5 35'),
    (7, '08920-L2000X56 L 20 30 56 long 46 D1+1,0 5 12 5,5 31 7 0,02 0,005 3 10,5 29,5 35'),
]

# 07040：Order No. Slot-width D1 L A(两格) B E1/E2 K；07040-1080 的 E1/E2、K 是“-”，不收
ROWS_07040 = [
    (2, '07040-0625 6 M6 25 5,7 -0,3/-0,5 15 10 4'),
    (2, '07040-0640 6 M6 40 5,7 -0,3/-0,5 28 10 4'),
    (2, '07040-0663 6 M6 63 5,7 -0,3/-0,5 40 10 4'),
    (2, '07040-0832 8 M8 32 7,7 -0,3/-0,5 22 13 6'),
    (2, '07040-0850 8 M8 50 7,7 -0,3/-0,5 35 13 6'),
    (2, '07040-0880 8 M8 80 7,7 -0,3/-0,5 50 13 6'),
    (2, '07040-1040 10 M10 40 9,7 -0,3/-0,5 30 15 6'),
    (2, '07040-1063 10 M10 63 9,7 -0,3/-0,5 45 15 6'),
    (2, '07040-10100 10 M10 100 9,7 -0,3/-0,5 60 15 6'),
    (2, '07040-1250 12 M12 50 11,7 -0,3/-0,6 35 18 7'),
    (2, '07040-1263 12 M12 63 11,7 -0,3/-0,6 40 18 7'),
    (2, '07040-1280 12 M12 80 11,7 -0,3/-0,6 55 18 7'),
    (2, '07040-12100 12 M12 100 11,7 -0,3/-0,6 65 18 7'),
    (2, '07040-12125 12 M12 125 11,7 -0,3/-0,6 75 18 7'),
    (2, '07040-12160 12 M12 160 11,7 -0,3/-0,6 100 18 7'),
    (2, '07040-12200 12 M12 200 11,7 -0,3/-0,6 120 18 7'),
    (2, '07040-1450 14 M12 50 13,7 -0,3/-0,6 35 22 8'),
    (2, '07040-1463 14 M12 63 13,7 -0,3/-0,6 45 22 8'),
    (2, '07040-1480 14 M12 80 13,7 -0,3/-0,6 55 22 8'),
    (2, '07040-14100 14 M12 100 13,7 -0,3/-0,6 65 22 8'),
    (2, '07040-14125 14 M12 125 13,7 -0,3/-0,6 75 22 8'),
    (2, '07040-14160 14 M12 160 13,7 -0,3/-0,6 100 22 8'),
    (2, '07040-14200 14 M12 200 13,7 -0,3/-0,6 120 22 8'),
    (2, '07040-16631 16 M14 63 15,7 -0,3/-0,6 45 25 9'),
    (2, '07040-16801 16 M14 80 15,7 -0,3/-0,6 55 25 9'),
    (2, '07040-161001 16 M14 100 15,7 -0,3/-0,6 65 25 9'),
    (2, '07040-161251 16 M14 125 15,7 -0,3/-0,6 75 25 9'),
    (2, '07040-161601 16 M14 160 15,7 -0,3/-0,6 100 25 9'),
    (2, '07040-162501 16 M14 250 15,7 -0,3/-0,6 150 25 9'),
    (2, '07040-1663 16 M16 63 15,7 -0,3/-0,6 45 25 9'),
    (2, '07040-1680 16 M16 80 15,7 -0,3/-0,6 55 25 9'),
    (2, '07040-16100 16 M16 100 15,7 -0,3/-0,6 65 25 9'),
    (2, '07040-16125 16 M16 125 15,7 -0,3/-0,6 85 25 9'),
    (2, '07040-16160 16 M16 160 15,7 -0,3/-0,6 100 25 9'),
    (2, '07040-16200 16 M16 200 15,7 -0,3/-0,6 125 25 9'),
    (2, '07040-16250 16 M16 250 15,7 -0,3/-0,6 150 25 9'),
    (2, '07040-1863 18 M16 63 17,7 -0,3/-0,6 45 28 10'),
    (2, '07040-1880 18 M16 80 17,7 -0,3/-0,6 55 28 10'),
    (2, '07040-18100 18 M16 100 17,7 -0,3/-0,6 65 28 10'),
    (2, '07040-18125 18 M16 125 17,7 -0,3/-0,6 85 28 10'),
    (2, '07040-18160 18 M16 160 17,7 -0,3/-0,6 100 28 10'),
    (2, '07040-18200 18 M16 200 17,7 -0,3/-0,6 125 28 10'),
    (2, '07040-18250 18 M16 250 17,7 -0,3/-0,6 150 28 10'),
    (2, '07040-2080 20 M20 80 19,7 -0,3/-0,6 55 32 12'),
    (2, '07040-20100 20 M20 100 19,7 -0,3/-0,6 65 32 12'),
    (2, '07040-20125 20 M20 125 19,7 -0,3/-0,6 85 32 12'),
    (2, '07040-20160 20 M20 160 19,7 -0,3/-0,6 110 32 12'),
    (2, '07040-20200 20 M20 200 19,7 -0,3/-0,6 125 32 12'),
    (2, '07040-20250 20 M20 250 19,7 -0,3/-0,6 150 32 12'),
    (2, '07040-20315 20 M20 315 19,7 -0,3/-0,6 190 32 12'),
    (2, '07040-2280 22 M20 80 21,7 -0,3/-0,6 55 35 14'),
    (2, '07040-22100 22 M20 100 21,7 -0,3/-0,6 65 35 14'),
    (2, '07040-22125 22 M20 125 21,7 -0,3/-0,6 85 35 14'),
    (2, '07040-22160 22 M20 160 21,7 -0,3/-0,6 110 35 14'),
    (2, '07040-22200 22 M20 200 21,7 -0,3/-0,6 125 35 14'),
    (2, '07040-22250 22 M20 250 21,7 -0,3/-0,6 150 35 14'),
    (2, '07040-22315 22 M20 315 21,7 -0,3/-0,6 190 35 14'),
    (2, '07040-24100 24 M24 100 23,7 -0,3/-0,6 70 40 16'),
    (2, '07040-24125 24 M24 125 23,7 -0,3/-0,6 85 40 16'),
    (2, '07040-24160 24 M24 160 23,7 -0,3/-0,6 110 40 16'),
    (2, '07040-24200 24 M24 200 23,7 -0,3/-0,6 125 40 16'),
    (2, '07040-24250 24 M24 250 23,7 -0,3/-0,6 150 40 16'),
    (2, '07040-24315 24 M24 315 23,7 -0,3/-0,6 190 40 16'),
    (2, '07040-24400 24 M24 400 23,7 -0,3/-0,6 240 40 16'),
    (3, '07040-28100 28 M24 100 27,7 -0,3/-0,6 70 44 18'),
    (3, '07040-28125 28 M24 125 27,7 -0,3/-0,6 85 44 18'),
    (3, '07040-28160 28 M24 160 27,7 -0,3/-0,6 110 44 18'),
    (3, '07040-28200 28 M24 200 27,7 -0,3/-0,6 125 44 18'),
    (3, '07040-28250 28 M24 250 27,7 -0,3/-0,6 150 44 18'),
    (3, '07040-28315 28 M24 315 27,7 -0,3/-0,6 190 44 18'),
    (3, '07040-28400 28 M24 400 27,7 -0,3/-0,6 240 44 18'),
    (3, '07040-36125 36 M30 125 35,6 -0,4/-0,7 80 54 22'),
    (3, '07040-36160 36 M30 160 35,6 -0,4/-0,7 110 54 22'),
    (3, '07040-36200 36 M30 200 35,6 -0,4/-0,7 135 54 22'),
    (3, '07040-36250 36 M30 250 35,6 -0,4/-0,7 150 54 22'),
    (3, '07040-36315 36 M30 315 35,6 -0,4/-0,7 200 54 22'),
    (3, '07040-36500 36 M30 500 35,6 -0,4/-0,7 300 54 22'),
    (3, '07040-42160 42 M36 160 41,6 -0,4/-0,7 100 65 26'),
    (3, '07040-42250 42 M36 250 41,6 -0,4/-0,7 175 65 26'),
    (3, '07040-42400 42 M36 400 41,6 -0,4/-0,7 250 65 26'),
]

# 02020：Order No. Form Version(若干词) B D1 D2 H H1 H2 H3 T；A 型（支承钉）不收
ROWS_02020 = [
    (2, '02020-106 A without centre bore - 6 4 5 6 1,2 - 0,02'),
    (2, '02020-110 A without centre bore - 10 6 6 9 1,6 - 0,02'),
    (2, '02020-116 A without centre bore - 16 8 8 12 2 - 0,04'),
    (2, '02020-125 A without centre bore - 25 12 10 18 2,5 - 0,04'),
    (2, '02020-206 B short version - 6 4 7 6 1,2 4 0,02'),
    (2, '02020-208 B short version - 8 6 10 9 1,6 6 0,02'),
    (2, '02020-210 B short version - 10 6 10 9 1,6 6 0,02'),
    (2, '02020-212 B short version - 12 6 10 9 1,6 6 0,02'),
    (2, '02020-216 B short version - 16 8 13 12 2 8 0,04'),
    (2, '02020-220 B short version - 20 12 15 18 2 9 0,04'),
    (2, '02020-225 B short version - 25 12 15 18 2,5 9 0,04'),
    (2, '02020-306 B long - 6 4 12 6 1,2 4 0,02'),
    (2, '02020-308 B long - 8 6 16 9 1,6 6 0,02'),
    (2, '02020-310 B long - 10 6 18 9 1,6 6 0,02'),
    (2, '02020-312 B long - 12 6 18 9 1,6 6 0,02'),
    (2, '02020-316 B long - 16 8 22 12 2 8 0,04'),
    (2, '02020-320 B long - 20 12 25 18 2 9 0,04'),
    (2, '02020-325 B long - 25 12 25 18 2,5 9 0,04'),
    (2, '02020-410 C short version 2,5 10 6 10 9 1,6 6 0,02'),
    (2, '02020-412 C short version 2,5 12 6 10 9 1,6 6 0,02'),
    (2, '02020-416 C short version 3,5 16 8 13 12 2 8 0,04'),
    (2, '02020-420 C short version 5 20 12 15 18 2 9 0,04'),
    (2, '02020-425 C short version 5 25 12 15 18 2,5 9 0,04'),
    (2, '02020-406 C short version 1 6 4 7 6 1,2 4 0,02'),
    (2, '02020-408 C short version 1,6 8 6 10 9 1,6 6 0,02'),
    (2, '02020-510 C long 2,5 10 6 18 9 1,6 6 0,02'),
    (2, '02020-512 C long 2,5 12 6 18 9 1,6 6 0,02'),
    (2, '02020-516 C long 3,5 16 8 22 12 2 8 0,04'),
    (2, '02020-520 C long 5 20 12 25 18 2 9 0,04'),
    (2, '02020-525 C long 5 25 12 25 18 2,5 9 0,04'),
    (2, '02020-506 C long 1 6 4 12 6 1,2 4 0,02'),
    (2, '02020-508 C long 1,6 8 6 16 9 1,6 6 0,02'),
]


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def _pv(value, fam: str, page: int, quote: str, condition: str | None = None) -> dict:
    out = {"value": value, "source": {"doc": DOCS[fam][0], "page": page, "note": f"{REVIEW}，数据表第 {page} 页原文“{quote}”"},
           "method": "manual", "confidence": 1.0, "reviewed": True}
    if condition:
        out["condition"] = condition
    return out


def _tol(nominal: float, fit: str, fam: str, page: int, quote: str, what: str) -> dict:
    """名义值（数据表）+ 公差带（数据表图）→ 上下偏差（ISO 286-2 查表）。查不到（超出表的范围）时只写名义值。"""
    dev = iso286.deviations(fit, nominal)
    pv = {"nominal": nominal, "source": {"doc": DOCS[fam][0], "page": page,
                                         "note": f"{REVIEW}，数据表第 {page} 页原文“{quote}”；{what} 公差带 {fit}"
                                                 f"（{QUOTES[fam + ('_fit')]}），上下偏差按 ISO 286-2 查"},
          "method": "manual", "confidence": 1.0, "reviewed": True}
    if dev is None:
        return {**{k: v for k, v in pv.items() if k != "nominal"}, "value": nominal,
                "condition": f"{fit}（本仓库的 ISO 286 表只收大于 3 至 80 mm，偏差没写）"}
    pv["tol_upper"], pv["tol_lower"] = round(dev[0] / 1000, 6), round(dev[1] / 1000, 6)
    return pv


def _base(fam: str, order: str, kind: str, layer: str, L: float, W: float, H: float, note: str) -> dict:
    c = {"id": component_id("fixture_element", VENDOR, order), "category": "fixture_element", "vendor": VENDOR, "model": order,
         "status": "active", "license": "params-only",
         "note": f"参数取自厂商公开数据表 {DOCS[fam][0]}（ADR-0040），对照原页图像逐行核对（ingest/norelem_v2.py）；{note}",
         "params": {"element_kind": {"value": kind, "source": {"doc": DOCS[fam][0], "page": 1,
                                                               "note": f"{REVIEW}，数据表第 1 页标题“{TITLES[fam]}”"},
                                     "method": "manual", "confidence": 1.0, "reviewed": True},
                    "layer": {"value": layer, "source": {"formula": "按种类定（ADR-0177 第 2 条）"}, "method": "computed",
                              "confidence": 1.0, "reviewed": False}},
         "ports": [], "envelope": E._envelope(L, W, H)}
    return c


def _press_port(D: float, fit: str, fam: str, page: int, quote: str, what: str, how: str) -> dict:
    """压装（或装进衬套）的安装面：一个孔，孔径 = 外圆名义值，配合按数据表的公差带。"""
    return {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": {"value": "mount", "source": {"formula": how}, "method": "computed", "confidence": 1.0, "reviewed": False},
                     "positions_mm": [[0.0, 0.0]],
                     "mount_kind": {"value": "pin", "source": {"formula": how}, "method": "computed", "confidence": 1.0,
                                    "reviewed": False},
                     "locating_bore_diameter_mm": _tol(D, fit, fam, page, quote, what),
                     "locating_fit": _pv(fit, fam, 1, QUOTES[fam + "_fit"])}}


def bush_179(page: int, quote: str) -> dict:
    order, _form, d1, d2, l1, kind_txt, _r, t = quote.split()
    D1, D2, L1, T = _f(d1), _f(d2), _f(l1), _f(t)
    c = _base("08900", order, "drill_bushing_press_fit", "contact", D2, D2, L1, f"{kind_txt}；外圆 D2 按 n6 压装进钻模板")
    c["ports"] = [_press_port(D2, "n6", "08900", page, quote, "外圆 D2", "外圆压装进钻模板（n6）")]
    p = c["params"]
    p.update(material=_pv("steel", "08900", 1, QUOTES["08900_mat"]),
             bushing_bore_diameter_mm=_tol(D1, "F7", "08900", page, quote, "内孔 D1"),
             bushing_bore_fit=_pv("F7", "08900", 1, QUOTES["08900_fit"]),
             bushing_outer_diameter_mm=_tol(D2, "n6", "08900", page, quote, "外圆 D2"),
             bushing_outer_fit=_pv("n6", "08900", 1, QUOTES["08900_fit"]),
             bushing_length_mm=_pv(L1, "08900", page, quote, "L1"),
             length_mm=_pv(D2, "08900", page, quote, "外形 = D2"), width_mm=_pv(D2, "08900", page, quote, "外形 = D2"),
             height_mm=_pv(L1, "08900", page, quote, "外形 = L1"),
             coaxiality_mm=_pv(T, "08900", page, quote, "数据表图注外圆对内孔的跳动 T（“↗ ØT A”）；跳动不小于同轴度，按同轴度上限记"))
    return c


def bush_173(page: int, quote: str) -> dict:
    cells = quote.split()
    order, _form, d1, d2, l1, kind_txt, d3, _d4, _d6, l2 = cells[:10]
    t1 = cells[13]
    D1, D2, L1, D3, L2, T1 = _f(d1), _f(d2), _f(l1), _f(d3), _f(l2), _f(t1)
    c = _base("08920", order, "drill_bushing_renewable", "contact", D3, D3, L1 + L2,
              f"{kind_txt}；外圆 D2 按 m6 装进衬套（另购），用钻套螺钉或压板锁住（另购）")
    c["ports"] = [_press_port(D2, "m6", "08920", page, quote, "外圆 D2", "外圆装进衬套（m6）")]
    p = c["params"]
    p.update(material=_pv("steel", "08920", 1, QUOTES["08920_mat"]),
             bushing_bore_diameter_mm=_tol(D1, "F7", "08920", page, quote, "内孔 D1"),
             bushing_bore_fit=_pv("F7", "08920", 1, QUOTES["08920_fit"]),
             bushing_outer_diameter_mm=_tol(D2, "m6", "08920", page, quote, "外圆 D2"),
             bushing_outer_fit=_pv("m6", "08920", 1, QUOTES["08920_fit"]),
             bushing_length_mm=_pv(L1, "08920", page, quote, "L1"),
             bushing_head_diameter_mm=_pv(D3, "08920", page, quote, "D3"),
             bushing_head_thickness_mm=_pv(L2, "08920", page, quote, "L2"),
             length_mm=_pv(D3, "08920", page, quote, "外形 = D3"), width_mm=_pv(D3, "08920", page, quote, "外形 = D3"),
             height_mm=_pv(L1 + L2, "08920", page, quote, "外形 = L1 + L2"),
             coaxiality_mm=_pv(T1, "08920", page, quote, "数据表图注外圆对内孔的跳动 T1（“↗ ØT1 A”）；跳动不小于同轴度，按同轴度上限记"))
    return c


def t_bolt(page: int, quote: str) -> dict:
    order, slot, thread, l, _a1, _a2, _b, e, k = quote.split()
    W, L, E12, K = _f(slot), _f(l), _f(e), _f(k)
    size = int(thread[1:])
    cls = "10.9" if size <= 12 else "8.8"
    c = _base("07040", order, "t_slot_bolt", "machine_interface", E12, E12, L + K, "头装进 T 形槽，端口原点在螺栓轴线、头的底面")
    p = c["params"]
    p.update(material=_pv("steel", "07040", 1, QUOTES["07040_mat"]),
             thread=_pv(thread, "07040", page, quote, "D1"), strength_class=_pv(cls, "07040", 1, QUOTES["07040_class"]),
             t_slot_width_mm=_pv(W, "07040", page, quote, "Slot width"),
             length_mm=_pv(E12, "07040", page, quote, "外形 = E1/E2"), width_mm=_pv(E12, "07040", page, quote, "外形 = E1/E2"),
             height_mm=_pv(L + K, "07040", page, quote, "外形 = L + K"))
    c["ports"] = [{"id": "slot", "type": "mechanical.t_slot", "dir": "bidir", "motion": "stationary",
                   "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
                   "spec": {"role": {"value": "bolt", "source": {"formula": "T 形螺栓装进槽的那一面"}, "method": "computed",
                                     "confidence": 1.0, "reviewed": False},
                            "slot_width_mm": _pv(W, "07040", page, quote, "Slot width"),
                            "thread": _pv(thread, "07040", page, quote, "D1"), "positions_mm": [[0.0, 0.0]]}}]
    return c


def pin_6321(page: int, quote: str) -> dict | None:
    cells = quote.split()
    order, form = cells[0], cells[1]
    if form == "A":
        return None
    b, d1, d2, h, _h1, _h2, _h3, t = cells[-8:]
    D1, D2, H, T = _f(d1), _f(d2), _f(h), _f(t)
    version = " ".join(cells[2:-8])
    kind = "locating_pin_round" if form == "B" else "locating_pin_diamond"
    c = _base("02020", order, kind, "contact", D1, D1, H, f"{form} 型 {version}；销柄 D2 按 n6 压装")
    p = c["params"]
    p.update(material=_pv("steel", "02020", 1, QUOTES["02020_mat"]),
             pin_diameter_mm=_tol(D1, "g6", "02020", page, quote, "销 D1"),
             length_mm=_pv(D1, "02020", page, quote, "外形 = D1"), width_mm=_pv(D1, "02020", page, quote, "外形 = D1"),
             height_mm=_pv(H, "02020", page, quote,
                           "H（板面以上；有效定位长度是 H − H3，H3 是导入锥；外形不含压进板里的销柄 H1）"),
             coaxiality_mm=_pv(T, "02020", page, quote, "D1 对 D2 的同轴度（“◎ ØT A”）"))
    if form == "C":
        p["pin_land_width_mm"] = _pv(_f(b), "02020", page, quote, "B")
    c["ports"] = [_press_port(D2, "n6", "02020", page, quote, "销柄 D2", "销柄压装进安装孔（n6）")]
    return c


def build() -> list[dict]:
    out = [bush_179(*r) for r in ROWS_08900] + [bush_173(*r) for r in ROWS_08920] + [t_bolt(*r) for r in ROWS_07040]
    out += [c for c in (pin_6321(*r) for r in ROWS_02020) if c is not None]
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

"""内置机床、刀具、后处理的英文名（wenquest-cad 细则-智能尺寸与英文界面 第二节）→ assist/i18n/names_en.json。

数据文件里的名字不动，英文界面显示时查这张表。按“整个名字”查，不按片段套：用户自己起的名字不会被翻一半。
加了新刀、新机床：在 RULES 里补一种写法，再跑一遍 `python scripts/cam_names_en.py`（没补，tests/test_cam_names_en.py 会红）。
厂商用官方英文名：泰珂洛 Tungaloy、京瓷 Kyocera、株洲钻石 ZCC-CT、华中数控 Huazhong CNC。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAM = ROOT / "analysis" / "cam"
OUT = ROOT / "assist" / "i18n" / "names_en.json"
CJK = re.compile("[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")

M = r"([A-Za-z].*?) "                                 # 厂商和型号
MACHINE = {"立式加工中心": "vertical machining center", "高速立式加工中心": "high-speed vertical machining center",
           "小型立式加工中心": "compact vertical machining center", "五轴加工中心": "5-axis machining center", "数控车床": "CNC lathe",
           "钻攻中心": "drill/tap center", "钻铣中心": "drill/mill center", "Y 轴车铣中心": "Y-axis turning center"}
INSERT = {"外圆切槽刀片": "external grooving insert", "切断刀片": "parting insert", "切槽兼切断刀片": "grooving and parting insert"}
MILL = {"平底立铣刀": "solid carbide square end mill", "不等螺旋角平底立铣刀": "solid carbide variable-helix square end mill",
        "球头立铣刀": "solid carbide ball end mill"}
FOR = {"铝合金": "aluminium", "铸铁": "cast iron"}


def _alt(d: dict) -> str:
    return "(" + "|".join(sorted(map(re.escape, d), key=len, reverse=True)) + ")"


def _edges(s: str) -> str:
    return {"两刃": "2 edges", "单刃": "1 edge"}[s]


# (整个名字的写法, 英文)
RULES: list[tuple[str, object]] = [
    # 刀具库
    (r"泰珂洛 (\S+) 内孔镗杆", r"Tungaloy \1 boring bar"),
    (r"泰珂洛 (\S+) 外圆车刀杆", r"Tungaloy \1 external turning holder"),
    (r"泰珂洛 (\S+) 螺纹镗杆", r"Tungaloy \1 internal threading bar"),
    (r"泰珂洛 (\S+) 车刀片", r"Tungaloy \1 turning insert"),
    (r"泰珂洛 (\S+) (内|外)螺纹刀片（ISO 米制 60°，螺距 ([\d.]+)）",
     lambda m: f"Tungaloy {m[1]} {'internal' if m[2] == '内' else 'external'} threading insert (ISO metric 60°, pitch {m[3]})"),
    (r"泰珂洛 (\S+) 整体硬质合金钻头（(内|外)冷，L/D = (\d+)）",
     lambda m: f"Tungaloy {m[1]} solid carbide drill ({'through-tool' if m[2] == '内' else 'external'} coolant, L/D = {m[3]})"),
    (r"京瓷 (\S+) " + _alt(INSERT) + r"（刃宽 ([\d.]+)(?:，(两刃|单刃))?(，全圆弧)?(?:，([\d.]+)° 导角)?）",
     lambda m: f"Kyocera {m[1]} {INSERT[m[2]]} (width {m[3]}" + (f", {_edges(m[4])}" if m[4] else "") + (", full radius" if m[5] else "")
     + (f", {m[6]}° lead angle" if m[6] else "") + ")"),
    (r"京瓷 (\S+) 切断刀杆（刃宽 ([\d.–]+)，最大切深 ([\d.]+)）", r"Kyocera \1 parting holder (width \2, max. depth of cut \3)"),
    (r"京瓷 (\S+) 外圆切槽刀杆（刃宽 ([\d.–]+)，最大槽深 ([\d.]+)）", r"Kyocera \1 external grooving holder (width \2, max. groove depth \3)"),
    (r"株洲钻石 (\S+) 整体硬质合金" + _alt(MILL) + r"(（订货）)?", lambda m: f"ZCC-CT {m[1]} {MILL[m[2]]}" + (" (made to order)" if m[3] else "")),
    (r"株洲钻石 (\S+) 整体硬质合金(直槽|螺旋槽)丝锥（(铝合金|铸铁)）",
     lambda m: f"ZCC-CT {m[1]} solid carbide {'straight' if m[2] == '直槽' else 'spiral'}-flute tap (for {FOR[m[3]]})"),
    (r"株洲钻石 (\S+) 整体硬质合金螺纹铣刀（(\S+)）", r"ZCC-CT \1 solid carbide thread mill (\2)"),
    (r"株洲钻石 立铣刀、丝锥、螺纹铣刀（样本参数）", "ZCC-CT end mills, taps, thread mills (catalogue data)"),
    (r"泰珂洛 外圆车刀杆、内孔镗杆（样本参数）", "Tungaloy external turning holders, boring bars (catalogue data)"),
    (r"泰珂洛 车刀片、螺纹刀片、整体钻头（样本参数）", "Tungaloy turning inserts, threading inserts, solid drills (catalogue data)"),
    (r"京瓷 切槽刀杆 KGM、切断刀杆 KGD（样本参数）", "Kyocera KGM grooving holders, KGD parting holders (catalogue data)"),
    (r"京瓷 切槽刀片 GMM / GMG、切断刀片 GDM / GDMS（样本参数）", "Kyocera GMM / GMG grooving inserts, GDM / GDMS parting inserts (catalogue data)"),
    (r"镗杆材料：弹性模量与 L/d 上限（公开手册表）", "Boring bar materials: Young's modulus and L/d limit (public handbook table)"),
    # 示例刀具
    (r"示例刀具库（虚构）", "Example tool library (fictional)"),
    (r"(\S+) mm 端面槽刀（虚构）", r"\1 mm face grooving tool (fictional)"),
    (r"(Ø\S+) (三|四)刃平底立铣刀(（虚构）)?", lambda m: f"{m[1]} {'3' if m[2] == '三' else '4'}-flute square end mill" + (" (fictional)" if m[3] else "")),
    (r"(\S+)° 倒角刀 (Ø\S+?)（虚构）", r"\2 \1° chamfer mill (fictional)"),
    (r"(M\S+) 机用丝锥（虚构）", r"\1 machine tap (fictional)"),
    (r"(Ø\S+) 触发式测头（示例）", r"\1 touch-trigger probe (example)"),
    (r"(Ø\S+) 麻花钻（虚构）", r"\1 twist drill (fictional)"),
    (r"单齿螺纹铣刀 (Ø\S+) (\d+)°（虚构）", r"\1 single-tooth thread mill, \2° (fictional)"),
    (r"外圆精车刀 (\S+?)（虚构）", r"External finishing tool \1 (fictional)"),
    (r"镗刀 最小孔径 (\S+?)（虚构）", r"Boring tool, min. bore \1 (fictional)"),
    # 机床
    (r"示例 B 轴车铣中心（虚构）", "Example B-axis mill-turn center (fictional)"),
    (r"示例双主轴双刀架车铣中心（虚构）", "Example twin-spindle, twin-turret mill-turn center (fictional)"),
    (r"示例双主轴车铣中心（虚构）", "Example twin-spindle mill-turn center (fictional)"),
    (r"示例车铣中心 C/Y 轴动力刀（虚构）", "Example mill-turn center, C/Y axis and live tools (fictional)"),
    (r"示例摆头式五轴加工中心 BC（虚构）", "Example BC swivel-head 5-axis machining center (fictional)"),
    (r"示例摇篮式五轴加工中心 AC（虚构）", "Example AC trunnion 5-axis machining center (fictional)"),
    (r"示例数控车床（虚构）", "Example CNC lathe (fictional)"),
    (r"示例立式加工中心（虚构）", "Example vertical machining center (fictional)"),
    (r"示例四轴立式加工中心 A 轴转台（虚构）", "Example 4-axis vertical machining center, A-axis rotary table (fictional)"),
    (r"示例走心机（虚构）", "Example Swiss-type lathe (fictional)"),
    (r"DMG MORI (CLX \d+ V1)（固定刀具）数控车床", r"DMG MORI \1 CNC lathe (fixed tools)"),
    (r"Okuma LB3000 EX II（L，无尾座 T 规格）数控车床", "Okuma LB3000 EX II CNC lathe (L, T specification without tailstock)"),
    (r"Okuma GENOS L250（T，无尾座）数控车床", "Okuma GENOS L250 CNC lathe (T, no tailstock)"),
    (M + _alt(MACHINE) + r"(?:（(BT\d+)）)?", lambda m: f"{m[1]} {MACHINE[m[2]]}" + (f" ({m[3]})" if m[3] else "")),
    # 机床部件（整机仿真里的名字）
    *[(zh, en) for zh, en in {
        "B 轴头": "B-axis head", "上刀架": "Upper turret", "下刀架": "Lower turret", "主轴头": "Spindle head", "主轴滑枕": "Spindle ram",
        "主轴端": "Spindle nose", "主轴箱": "Headstock", "刀塔": "Turret", "副主轴卡盘": "Sub-spindle chuck", "卡盘": "Chuck", "右支架": "Right support",
        "左支架": "Left support", "回转工作台": "Rotary table", "工作台": "Table", "床身": "Bed", "摆头": "Swivel head", "摇篮": "Trunnion",
        "滑座": "Saddle", "立柱": "Column", "尾座": "Tailstock", "转台本体": "Rotary table body", "转台面板": "Rotary table faceplate"}.items()],
    # 数控系统
    (r"华中数控 HNC-8", "Huazhong CNC HNC-8"),
    (r"SINUMERIK 828D / 840D sl（英文注释）", "SINUMERIK 828D / 840D sl (English comments)"),
    (r"HEIDENHAIN TNC 640 / 620 / 530（对话格式）", "HEIDENHAIN TNC 640 / 620 / 530 (Klartext)"),
]


def names() -> list[str]:
    """内置数据里所有带中文的名字"""
    out: set[str] = set()
    files = [CAM / "tools_example.json"]
    for d in ("libraries", "machines", "posts"):
        files += sorted((CAM / d).glob("*.json"))
    for f in files:
        todo = [json.loads(f.read_text(encoding="utf-8"))]
        while todo:
            x = todo.pop()
            if isinstance(x, dict):
                if isinstance(x.get("name"), str) and CJK.search(x["name"]):
                    out.add(x["name"])
                todo += x.values()
            elif isinstance(x, list):
                todo += x
    return sorted(out)


def english(name: str) -> str | None:
    """英文名；没有合适的写法、或翻完还有中文 → None"""
    for pat, rep in RULES:
        m = re.fullmatch(pat, name)
        if m:
            s = rep(m) if callable(rep) else m.expand(rep)
            return None if CJK.search(s) else s
    return None


def table() -> dict[str, str]:
    out = {n: english(n) for n in names()}
    miss = [n for n, e in out.items() if not e]
    if miss:
        raise SystemExit(f"{len(miss)} 个名字没有英文，在 RULES 里补：" + "；".join(miss[:10]))
    return out


if __name__ == "__main__":
    t = table()
    OUT.write_text(json.dumps(t, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    print(f"{len(t)} 个名字 → {OUT.relative_to(ROOT)}")

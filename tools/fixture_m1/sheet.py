"""送件的资料页（ADR-0260 S17c）：一个零件一页，拿到车间能照着备料、打孔、装。

    PYTHONPATH=. python3 -m tools.fixture_m1.sheet <零件.step> <编号> <输出目录>

做成的：结论、装配图、元件清单（要做的、要买的、标准件分开）、装配步骤、底板开孔图和开孔表、中文说明（AI 写、程序核过的才放）。
做不成的：卡在哪、差多少、库里要补什么、试过哪些路。
内容都从送件结果（intake.json、auto.json）来，这里不判任何东西。
"""

from __future__ import annotations

import base64
import html
import io
import json
import math
import re
import sys
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import clampcode as C
from engine.fixture import crush as CR
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import matrices as M
from tools.fixture_m1 import crush as KR
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import typical_cases as TC

KIND = {"part_file": "零件文件", "part_size": "零件太大", "part_crushed": "压板会把零件压坏", "no_locating": "定不了位", "no_support_place": "支承没有落脚处", "no_clamp_place": "压板压不到",
        "missing_element": "库里缺件", "missing_data": "缺数据", "hold_short": "夹不住", "other_check": "别的检查没过", "time_limit": "到时间没搜完"}
VERDICT = {"passed": "做成了", "unsuited": "不适合压板夹具", "crushed": "夹得住，但会压坏", "failed": "做不成", "timeout": "还没有结论", "rejected": "收不了"}
OUTCOME = {"passed": "改成了", "failed": "没改成", "timeout": "到时间停下", "not_tried": "没轮到试"}
ROUTE = {"same_part": "库里有同一个零件，直接用它的方案", "reuse": "拿旧方案改成的", "template": "直接套模板做成的", "scratch": "从头搜出来的", "shelf": "先用架上现成的做成的", "none": "零件没读进来"}


def limits(given: Mapping | None) -> list[str]:
    """这份资料没有管到的；送件人给了切削力、加工面的，照实换说法"""
    g = given or {}
    return ["主切削力用的是送件人给的；径向、轴向力的比例、摩擦、拧紧力矩、安全系数仍是教学用的示意值。" if "cutting_force_n" in g
            else "切削载荷是教学用的示意值，不是这个零件真实的切削力；换真实工艺要重算。",
            f"载荷放在送件人给的加工面 F{g['machined_face']} 上；刀具会不会碰到夹具没有查。" if "machined_face" in g
            else "模型里没有工序，不知道这一刀加工哪个面，压板可能正压在要加工的面上（送件时写明加工面才会查）；刀具会不会碰到夹具没有查。",
            "没有算零件变形对加工精度的影响、平面上压点附近的压痕、装板螺钉受力。支承钉的允许载荷目录没给。"]


def unchecked(auto: Mapping | None) -> list[str]:
    """这一族方案另外没算的"""
    sch = (((auto or {}).get("runs") or {}).get("real") or {}).get("scheme") or {}
    k = str(sch.get("family")).split("-")[0]
    if str(sch.get("template") or sch.get("family")) in ("chuck-C", "chuck-M"):
        return ["夹紧力按说明书的力矩—夹紧力上下限折算（最少 0.58 倍，最多 1.25 倍）；夹头、胀套的变形，座子在工作台上固定得牢不牢没有算。"]
    hollow = [n + "。" for n in (((auto or {}).get("runs") or {}).get("real") or {}).get("notes", []) if "是空心的" in n]
    return {"pins": ["两个销按“间隙配合、无摩擦、不会断”算进夹得住；销和销座的剪切、弯曲没有算。"],
            "bore": ["销按“间隙配合、无摩擦、不会断”算进夹得住；销和销座的剪切、弯曲没有算。"],
            "axle": ["轴的弯曲没有算。", *hollow],
            "cradle": ["轴的弯曲没有算。半圆座、压瓦按配镗后间隙 0.05 mm 算压痕；没配镗、间隙大了压痕会深。", *hollow],
            "chuck": ["夹紧力按目录的新卡盘数据上下各放宽四分之一；软爪的变形、爪和基爪的连接没有算。"],
            "clasp": ["压在圆弧上的力按左右各偏 30° 的两条线、沿轴向三处算；轴的弯曲由有限元一起算。上盖按梁核过；下半座、螺柱拧进下半座的螺纹没有核。", *hollow],
            "arbor": ["垫圈按悬臂的环核过；心轴的剪切、法兰的弯曲没有核。零件绕孔转动只靠压紧的摩擦，算的时候当垫圈自己不转；垫圈要是跟着转，止转的力会小一截。"],
            "bolt": ["横向力靠零件和凸台之间的摩擦，加上定位的销、止口（力有上限），螺钉头下的摩擦没算进去；孔口的压应力、凸台的弯曲核过，借来的孔是光孔还是螺纹孔、螺纹多大，是按孔径猜的，要人看图确认。"],
            "pocket": ["窝壁按“只顶、不摩擦”算，壁厚按悬臂核过，拐角、开口处没有另核；窝和零件四周有间隙，切削时零件会先挪到靠住一边。压板压在顶面上的地方这次铣不到，要挪开压板再铣一次。"],
            "soft": ["夹紧力按说明书的新钳数据上下各放宽四分之一；软钳口的变形、凹槽铣得准不准没有算。"],
            "vise": ["夹紧力按说明书的新钳数据上下各放宽四分之一；钳口贴不贴得实、活动钳口会不会上翘没有算。"]}.get(k, [])


def higher(auto: Mapping | None) -> list[str]:
    """切削载荷没放在零件最高处的（最高处不是平面）：写明放在多高"""
    it = (((auto or {}).get("runs") or {}).get("real") or {}).get("items") or {}
    return [m for _, m in (it.get("夹得住") or {}).get("findings", []) if m.startswith("切削载荷放的高度")]


def press_gaps(auto: Mapping | None) -> list[tuple[str, float]]:
    """每处往下压的压紧点，离最近的底面支承平面上多远（ADR-0260 S19，只列数不判）：[(名称, mm)]"""
    rows = ((((auto or {}).get("runs") or {}).get("real") or {}).get("system") or {}).get("rows", [])
    sup = [r["point"] for r in rows if r["role"] == "support" and r["normal"][2] > 0.99]
    return [(r["name"], round(min(math.dist(r["point"][:2], s[:2]) for s in sup), 1)) for r in rows if r["role"] == "clamp" and r["normal"][2] < -0.99] if sup else []


def torque(run: Mapping, c: Mapping) -> str:
    """每种压板该拧多少。上限向下取整、下限向上取整到 1 N·m；取整后没有余地的写明"""
    if c["status"] != "pass" or "torque_low" not in c:
        return ""
    s = next(iter((run.get("straps") or {}).values()), {})
    if s.get("vise") or s.get("chuck"):                    # 平口钳、卡盘：夹紧力的几成先换成手柄力矩
        full = s.get("max") or s.get("rated") or s["torque"]
        to = (lambda q: q * s["torque"]) if s.get("chuck") else lambda q: CR.vise_torque(q, s["torque"])
        a = to(c["torque_low"])
        if "max" not in s:                                 # 平口钳的平钳口：不低于最大夹紧力的四成；软爪、软钳口按需要选的力矩，没有这一条
            a = max(a, CR.vise_torque(float(CR.table()["params"]["torque_min_share"]["value"]) * CR.vise_force(full) / CR.vise_force(s["torque"]), s["torque"]))
        lo, hi = math.ceil(a - 1e-9), math.floor(to(c["torque_high"]) + 1e-9)
        return "<p><b>手柄拧紧力矩按这张表：</b></p>" + _table(("夹紧件", "最大", "这个零件拧到"), [("卡盘扳手" if s.get("chuck") else "平口钳手柄", f"{full:g} N·m", f"{lo}–{hi} N·m" if lo <= hi else f"{hi} N·m，要用定力矩扳手")])
    straps, least = run.get("straps") or {}, float(CR.table()["params"]["torque_min_share"]["value"])
    rows = []
    for t, rated in sorted({(s["torque"], s.get("rated") or s["torque"]) for s in straps.values()}):
        who = "、".join(dict.fromkeys(r["name"].rsplit("-", 1)[0] if straps[r["element"]].get("bolts") else r["name"] for r in (run.get("system") or {}).get("rows", []) if r["role"] == "clamp" and (s := straps.get(r.get("element"))) and (s["torque"], s.get("rated") or s["torque"]) == (t, rated)))
        a, b = max(t * c["torque_low"], least * rated), t * c["torque_high"]            # 再松容易松脱：不低于额定的四成
        lo, hi = math.ceil(a - 1e-9), math.floor(b + 1e-9)
        rows.append((who or "压板", f"{rated:g} N·m", f"{lo}–{hi} N·m" if lo <= hi else f"{min(a, b):.1f}–{b:.1f} N·m，要用定力矩扳手"))
    return "<p><b>拧紧力矩按这张表，不要按额定的：</b></p>" + _table(("压板", "额定", "这个零件拧到"), rows) if c["torque_high"] < 1 or CR.slack(straps) < 1 else "<p>可以拧到额定力矩。</p>"


def base_condition(auto: Mapping | None) -> str:
    """直接模板的前提（各模板规则表的 condition）；别的方案没有"""
    sch = (((auto or {}).get("runs") or {}).get("real") or {}).get("scheme") or {}
    return next((e["condition"] for e in M.template_entries() if e["id"] == sch.get("family")), "")


def friendly(cid: str) -> str:
    """元件编号 → 车间看得懂的名字；认不出的照原编号"""
    if m := re.search(r"\.css-(m\d+)-(\d+)x(\d+)x(\d+)-a([\d.]+)-z([\d.]+)", cid):
        return f"系列压板 {m[1].upper()}，长 {m[2]}、宽 {m[3]}、厚 {m[4]}，伸出调到 {float(m[5]):g}、撑高 {float(m[6]):g}"
    if m := re.search(r"\.csh-(m\d+)-(\d+)x(\d+)x(\d+)", cid):
        return f"定做压板 {m[1].upper()}，长 {m[2]}、宽 {m[3]}、厚 {m[4]}"
    if m := re.search(r"\.hb-(m\d+)-(\d+)x(\d+)x(\d+)", cid):
        return f"平顶垫块 {m[1].upper()}，{m[2]} × {m[3]}，高 {m[4]}"
    if m := re.search(r"\.dbp-m\d+-(\d+)x(\d+)x(\d+)", cid):
        return f"按零件开孔的底板 {m[1]} × {m[2]} × {m[3]}"
    if m := re.match(r"ISO(\d+)-(M\d+)x([\d.]+)-([\d.]+)", cid):
        return f"{'沉头' if m[1] == '10642' else '圆柱头'}内六角螺钉 {m[2]} × {m[3]}（ISO {m[1]}，{m[4]} 级）"
    if m := re.match(r"PIN-D([\d.]+)$", cid):
        return f"圆柱销 Ø{m[1]}（带内螺纹）"
    if cid.startswith("MADE-PIN-PLATE"):
        return "定位板（带定位销、支承垫）"
    if cid.startswith("MADE-DISC-PLATE"):
        return "盘套定位板 " + cid.removeprefix("MADE-DISC-PLATE-")
    if m := re.search(r"\.(vbf?)-(m\d+)-v(\d+)-([\d.]+)x([\d.]+)x([\d.]+)", cid):
        return f"V 形块 {m[2].upper()}，V 口宽 {m[3]}，{m[4]} × {m[5]} × {m[6]}"
    if m := re.search(r"\.hs-(m\d+)-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"半圆座 {m[1].upper()}，托 Ø{m[2]} 外圆，{m[3]} × {m[4]}，高 {m[5]}"
    if m := re.search(r"\.fs-(m\d+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"仿形座 {m[1].upper()}，外包 {m[2]} × {m[3]}，高 {m[4]}，窝照零件铣"
    if m := re.search(r"\.cb-(m\d+)-s(\d+)-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"抱紧座下半 {m[1].upper()}，抱 Ø{m[3]}，{m[4]} × {m[5]}，高 {m[6]}（两根 M{m[2]} 螺柱）"
    if m := re.search(r"\.cc-(m\d+)-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"抱紧座上盖 {m[1].upper()}，扣 Ø{m[2]}，{m[3]} × {m[4]}，高 {m[5]}"
    if m := re.search(r"\.ab-(\d)m(\d+)-d([\d.]+)-od([\d.]+)x([\d.]+?)-", cid):
        return f"带法兰的心轴 Ø{m[3]}，法兰 Ø{m[4]} × {m[5]}，穿 {m[1]} 根 M{m[2]} 螺柱"
    if m := re.search(r"\.ew-(\d)m(\d+)-d([\d.]+)x([\d.]+?)-", cid):
        return f"端面垫圈 Ø{m[3]} × {m[4]}，{m[1]} 个 M{m[2]} 孔"
    if m := re.search(r"\.sf-(\d)d(\d+)x([\d.]+)-r([\d.]+)-b([\d.]+)x([\d.]+?)-c(\d+)a\d+-", cid):
        return f"扶正架：{m[1]} 根立柱 Ø{m[2]} × {m[3]}，扶正板 Ø{2 * float(m[4]):g} × {m[6]}、孔 Ø{m[5]}" + f"，剖成两半，M{m[7]} 抱紧"
    if m := re.search(r"\.bs-(m\d+)-d([\d.]+)x([\d.]+)-(\d)(m\d+)-p([\d.]+)x([\d.]+?)-", cid):
        return f"锁紧座 Ø{m[2]} × {m[3]}，{m[4]} 个凸台 Ø{m[6]}、顶高 {m[7]}，中间攻 {m[5].upper()}"
    if m := re.search(r"\.ls([wu]?)-(m\d+)(?:p([\d.]+))?x([\d.]+?)-", cid):
        return f"内六角螺钉 {m[2].upper()}{f'×{m[3]}' if m[3] else ''}，长{'' if m[1] == 'u' else '不小于'} {m[4]}" + ("，加平垫圈" if m[1] == "w" else "")
    if m := re.search(r"\.sd-(m\d+)-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"压瓦，扣 Ø{m[2]} 外圆，{m[3]} × {m[4]}，高 {m[5]}（配 {m[1].upper()} 压板）"
    if m := re.search(r"\.pp-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"平行垫铁 长 {m[1]}、厚 {m[2]}、高 {m[3]}"
    if m := re.search(r"\.sjc-([io])([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"三爪软爪，{'车' if m[1] == 'i' else '镗'}到 Ø{m[2]}，径向长 {m[3]}、宽 {m[4]}、高 {m[5]}（三个一副）"
    if m := re.search(r"\.sjv-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"软钳口，长 {m[1]}、厚 {m[2]}、高 {m[3]}，照零件铣凹槽（两块一副）"
    if m := re.search(r"\.roehm-[^.]*\.duro-([mt])-(\d+)$", cid):
        return f"三爪卡盘 Röhm DURO-{m[1].upper()} {m[2]}"
    if m := re.search(r"\.hainbuch\.(manok-plus|mando-t211)-(\d+)$", cid):
        return f"弹簧夹头座 HAINBUCH MANOK plus {m[2]}" if m[1] == "manok-plus" else f"胀套心轴 HAINBUCH MANDO T211，{m[2]} 号"
    if m := re.search(r"\.clh-o([\d.]+)-d([\d.]+?)-", cid):
        return f"光面夹头 Ø{round(2 * float(m[1])) / 2:g} 一档，配自制挡块（顶面离夹头端面 {m[2]}）"
    if m := re.search(r"\.mdk-i([\d.]+)-([\d.]+)x([\d.]+?)-", cid):
        return f"胀套（孔 Ø{m[1]}），配自制挡环 Ø{m[2]}、厚 {m[3]}"
    if m := re.search(r"\.kurt-[^.]*\.(\w+)$", cid):
        return f"6 英寸平口钳 Kurt {m[1].upper()}"
    if m := re.search(r"\.rb-(m\d+)-(\d+)x(\d+)x(\d+)", cid):
        return f"等高垫块 {m[1].upper()}，{m[2]} × {m[3]}，高 {m[4]}"
    if m := re.search(r"\.ap-(m\d+)-(m\d+)-(\d+)x(\d+)x(\d+)", cid):
        return f"小孔距过渡板 {m[1].upper()} 转 {m[2].upper()}，{m[3]} × {m[4]} × {m[5]}"
    if m := re.search(r"\.vu-(m\d+)-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+)", cid):
        return f"竖放 V 形块 {m[1].upper()}，靠 Ø{m[2]} 外圆，{m[3]} × {m[4]}，高 {m[5]}"
    if m := re.search(r"\.ld-(m\d+)-d([\d.]+)-od([\d.]+)x([\d.]+?)-", cid):
        return f"带凸台的定位盘 {m[1].upper()}，止口 Ø{m[2]}，外径 {m[3]}，高 {m[4]}"
    if m := re.search(r"\.rp-(m\d+)-d([\d.]+)x([\d.]+?)-", cid):
        return f"定高支承柱 {m[1].upper()}，Ø{m[2]}，高 {m[3]}"
    if m := re.search(r"\.ps-(m\d+)-([cr])([\d.]+)-od([\d.]+)x([\d.]+?)-", cid):
        return f"{'圆柱' if m[2] == 'c' else '菱形'}销座 {m[1].upper()}，销 Ø{m[3]}，座 Ø{m[4]}，高 {m[5]}"
    if m := re.search(r"\.sp-(m\d+)-d([\d.]+)x([\d.]+?)-", cid):
        return f"侧定位柱 {m[1].upper()}，Ø{m[2]}，高 {m[3]}"
    if m := re.search(r"\.pf-(m\d+)-d([\d.]+)x([\d.]+?)-", cid):
        return f"加长压脚 Ø{m[2]}，长 {m[3]}（配 {m[1].upper()} 压板）"
    if m := re.search(r"\.np-(m\d+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        return f"托板带三销 {m[2]} × {m[3]} × {m[4]}（{m[1].upper()} 螺钉）"
    if m := re.search(r"\.rr-(m\d+)-(\d+)x(\d+)x(\d+)", cid):
        return f"窄等高支承 {m[1].upper()}，{m[2]} × {m[3]}，高 {m[4]}"
    if cid.startswith("MADE-CENTER-PIN"):
        return "定心销 Ø" + cid.rsplit("-D", 1)[-1]
    if m := re.search(r"norelem[^.]*\.(\S+)$", cid):
        return f"{'标准孔系底板' if m[1].startswith('01126-') else '支承钉' if m[1].startswith('02040-') else '可调挡块' if m[1].startswith('03083-') else '目录件'} norelem {m[1]}"
    return cid.split(".", 2)[-1]


def plain(step: str) -> str:
    """装配步骤里的长编号换成名字"""
    step = re.sub(r"(在底板|底板)孔 (\[?\(.*?\)\]?)(?=[，。；\s]|$)", lambda m: f"{m[1]}第 " + "、".join(f"({int(a) + 1}, {int(b) + 1})" for a, b in re.findall(r"\((\d+), (\d+)\)", m[2])) + " 孔", step)
    step = re.sub(r"(压板|支承钉)\d*(?=（)", r"\g<0>", re.sub(r"(?<![\w.])((?:css|csh|vbf?|hb|rb|rp|ps|sp|pf|np)-m\d+-[\w.x-]+)", lambda m: friendly("fixture_element.fap-design." + m[1]), step)) if "fixture_element" not in step else step
    step = re.sub(r"(?<![\w.])dbp-m\d+-[\w.x-]+", lambda m: friendly("." + m[0]), step)
    return re.sub(r"(压板|支承钉|支承块?|底板|挡块)?\s*(fixture_element\.\S+?)(?=[，。；、）\s]|$)", lambda m: " " + friendly(m[2]) + " " if m[2].count(".") >= 2 else m[0], step).replace("  ", " ").replace("小孔距过渡板 小孔距过渡板", "小孔距过渡板").replace("，。", "。").replace(" ，", "，").replace(" 。", "。").strip()


def _said(run: Mapping, short: str) -> str:
    """生成这块自研压板的那句话（规格、力矩、后端怎么垫都写在里面）"""
    return next((m for it in (run.get("items") or {}).values() for _, m in it.get("findings", []) if "按自研压板族生成" in m and f"生成 {short}（" in m), "")


def screws(run: Mapping) -> list[tuple[str, int, str]]:
    """清单里没有的螺柱、螺母、螺钉（清单只有压板、垫块、V 形块、挡块本身）：(名称, 件数, 说明)。规格从方案记录取，取不到就写明要人查"""
    out: dict[tuple[str, str], int] = {}

    def add(name: str, n: int, why: str) -> None:
        out[(name, why)] = out.get((name, why), 0) + n
    for cid, n in ((b["id"], b["count"] or 0) for b in run.get("bom_lines") or []):      # 这张表里有压板后端的垫块，拼装清单里没有
        short = cid.split(".", 2)[-1]
        d = m[1].upper() if (m := re.match(r"(?:css|csh|hb|rb|rr|vbf?|hs|vu|ld|np|pf|cb|cc|fs|(?:ab|ew)(?=-\dm))-\d?(m\d+)-", short)) else None
        if short.startswith(("css-", "csh-")):
            msg = _said(run, short)
            s = (run.get("straps") or {}).get(cid)
            nm = (s or {}).get("torque") or ((t := re.search(r"[，,] ?T ([\d.]+) N·m", msg)) and float(t[1]))
            c = run.get("crush") or {}
            torque = f"额定 {(s or {}).get('rated') or nm:g} N·m，这个零件要少拧，照“会不会把零件压坏”那张表" if nm and (c.get("torque_high", 1) < 1 or (s or {}).get("rated")) else f"拧紧 {nm:g} N·m" if nm else "拧紧力矩没读出来，要人查"
            if s:
                size = next(b for k, ss in F.STRAP_SERIES.items() for b in ss if F.series_body(k, b) == s["body"])
                add(f"双头螺柱 {d} × {s['stud']:g}（DIN 6379）", n, "压紧用，" + torque)
                add(f"六角螺母 {d}（ISO 4032，不低于 8 级）", n, "配螺柱，不加垫圈")
                add(f"调高螺钉 M{s['heel']}，长不小于 {size.t + F.HEEL_P_MAX_MM[s['heel']] + s['heel']:g}（8.8 级）", n, f"拧在压板后端，伸出 {s['p']:.4g} mm 后锁紧")
            elif m := re.search(r"(M\d+)×([\d.]+) (内六角圆柱头螺钉|双头螺柱)（(ISO|DIN) (\d+)", msg):
                add(f"{m[3]} {m[1]} × {m[2]}（{m[4]} {m[5]}）", n, "压紧用，" + torque)
                if m[3] == "双头螺柱":
                    add(f"六角螺母 {d}（ISO 4032，不低于 8 级）", n, "配螺柱")
            else:
                add(f"{d} 压紧螺钉：规格没读出来，要人查", n, short)
        elif short.startswith(("cc-", "ew-")):                # 抱紧座的上盖（ADR-0260 S35）两根螺柱；端面垫圈一根或三根
            k = 2 if short.startswith("cc-") else int(short[3])
            nm = (run.get("straps") or {})[cid]["torque"]
            add(f"双头螺柱 {d}（DIN 6379，8.8 级），长度照实际叠厚配", k * n, ("拧在下半座上" if k == 2 else "拧进底板") + f"，拧紧 {nm:g} N·m 以内，照“会不会把零件压坏”那张表")
            add(f"六角螺母 {d}（ISO 4032，不低于 8 级）", k * n, "配螺柱")
        elif m := re.match(r"ls([wu]?)-(m\d+)(?:p([\d.]+))?x([\d.]+?)-", short):      # 穿过零件的孔锁紧（ADR-0260 S41）
            up = m[1] == "u"
            add(f"内六角圆柱头螺钉 {m[2].upper()}{f'×{m[3]}' if m[3] else ''}，长{'' if up else '不小于'} {m[4]}（ISO 4762，8.8 级）", n, f"{'从锁紧座背面拧进零件的螺纹孔' if up else '穿过零件自己的孔拧进锁紧座'}，拧紧 {(run.get('straps') or {})[cid]['torque']:g} N·m 以内，照“会不会把零件压坏”那张表")
            if m[1] == "w":
                add(f"平垫圈 {m[2].upper()}（ISO 7089，200 HV）", n, "垫在螺钉头下")
        elif m := re.match(r"sf-(\d)d(\d+)x", short):        # 扶正架（ADR-0260 S42）
            w = next(x for x in M.bolt_table()["posts"] if x["d_mm"] == int(m[2]))
            add(f"双头螺柱 M{w['foot_d_mm']}（8.8 级）", int(m[1]) * n, "立柱拧进锁紧座")
            c = re.search(r"x([\d.]+?)-c(\d+)a\d+-", short)
            add(f"内六角圆柱头螺钉 M{w['top_d_mm']} × {F.screw_length(w['top_d_mm'], float(c[1]) - F.SHCS_HEAD_MM[w['top_d_mm']][1] - 0.5 + 1.2 * w['top_d_mm']):g}（ISO 4762，8.8 级）", int(m[1]) * n, "扶正板装在立柱顶上，最后拧紧")
            add(f"内六角圆柱头螺钉 M{c[2]}（ISO 4762，8.8 级）", 2 * n, "把扶正板的两半拉拢、抱紧零件，力矩照装夹步骤")
        elif m := re.match(r"bs-m(\d+)-d[\d.]+x([\d.]+)-", short):
            k = int(m[1])
            holes = next((len(p["holes"]) for p in (run.get("scheme") or {}).get("pieces", []) if p["id"] == cid and p.get("holes")), 2)
            add(f"内六角圆柱头螺钉 M{k} × {F.screw_length(k, float(m[2]) - F.SHCS_HEAD_MM[k][1] - 0.5 + F.ENGAGE_BASE * k):g}（ISO 4762，8.8 级）", holes * n, "装锁紧座")
        elif short.startswith("fs-"):                         # 仿形座（ADR-0260 S36）：头沉进窝底
            k = int(d[1:])
            holes = next((len(p["holes"]) for p in (run.get("scheme") or {}).get("pieces", []) if p["id"] == cid and p.get("holes")), 2)
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, 3.0 + F.ENGAGE_BASE * k):g}（ISO 4762，8.8 级）", holes * n, "装仿形座，头沉到离底板 3 mm 处")
        elif short.startswith("cb-"):
            k = int(d[1:])
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, EP.seat_flange(k) - F.SHCS_HEAD_MM[k][1] - 0.5 + F.ENGAGE_BASE * k):g}（ISO 4762，8.8 级）", 2 * n, "装下半座，每块两颗")
        elif m := re.match(r"ab-(\d)m(\d+)-d([\d.]+)-od([\d.]+)x([\d.]+?)-", short):
            k, base = int(m[2]), float(m[5])
            base = EP.seat_flange(k) if "-f" in short else base
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, base - F.SHCS_HEAD_MM[k][1] - 0.5 + F.ENGAGE_BASE * k):g}（ISO 4762，8.8 级）", 2 * n, "把心轴的法兰装在底板上，两颗")
        elif short.startswith(("hb-", "rb-")):               # 族 riser_block_grid R1：沉孔底离底面 d，旋合 1.0d
            k = int(d[1:])
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, 2.0 * k):g}（ISO 4762，8.8 级）", 2 * n, "装后端垫块，每块两颗")
        elif short.startswith("rr-") and "挡块下的等高支承" in json.dumps((run.get("scheme") or {}).get("pieces", []), ensure_ascii=False):
            k = int(d[1:])
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, 2.0 * k):g}（ISO 4762，8.8 级）", 2 * n, "装垫挡块的等高支承，每块两颗")
        elif short.startswith("np-"):                        # 族 nest_plate R1：头沉进 12 mm 厚的板
            k = int(d[1:])
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, EP.NEST_T_MM - F.SHCS_HEAD_MM[k][1] - 0.5 + F.ENGAGE_BASE * k):g}（ISO 4762，8.8 级）", 4 * n, "装托板，每块四颗")
            add(f"圆柱销 Ø{EP.NEST_PIN_MM:g}", 3 * n, "压进托板，零件外形靠在上面")
        elif short.startswith("pf-"):
            add(f"{d} 螺钉：长度照压板厚度配", n, "把加长压脚固定在压板鼻端，每个一颗；压板鼻端要配钻孔")
        elif short.startswith("vu-"):
            k = int(d[1:])
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, 2.0 * k):g}（ISO 4762，8.8 级）", 2 * n, "装竖放 V 形块，每块两颗")
        elif short.startswith("ld-"):                       # 族 locating_disc_step R1：头下的厚度 = 全高 − 沉孔深
            k, hh = int(d[1:]), float(re.search(r"-od[\d.]+x([\d.]+?)-", short)[1])
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, hh - F.SHCS_HEAD_MM[k][1] - 0.5 + k):g}（ISO 4762，8.8 级）", 3 * n, "装定位盘，每个三颗")
        elif short.startswith("hs-"):                       # 族 half_seat R4：头沉进凸缘
            k = int(d[1:])
            tf = EP.seat_flange(k)
            add(f"内六角圆柱头螺钉 {d} × {F.screw_length(k, tf - F.SHCS_HEAD_MM[k][1] - 0.5 + F.ENGAGE_BASE * k):g}（ISO 4762，8.8 级）", 2 * n, "装半圆座，每块两颗")
        elif ".roehm-" in cid:
            add("装卡盘的过渡盘或压板、螺栓", n, "把卡盘平放装在机床工作台上；卡盘背面的安装孔照厂家目录，尺寸没录")
        elif ".kurt-" in cid:
            add("1/2 英寸 T 形槽螺栓、螺母", 4 * n, "把平口钳装在机床工作台上，长度按工作台的 T 形槽定；孔位照平口钳说明书图 5")
        elif short.startswith(("vb-", "vbf-")):
            add(f"内六角圆柱头螺钉 {d}（ISO 4762，8.8 级），长度按 V 形块沉孔底的厚度定", 2 * n, "装 V 形块，每块两颗")
        elif m := re.search(r"\.?03083-(\d\d)", short):
            add(f"内六角圆柱头螺钉 M{int(m[1])}（DIN 912），长度照样本定", n, "压住可调挡块，每个一颗，不随挡块供货")
    return [(a, n, b) for (a, b), n in out.items()]


def rear(run: Mapping, step: str) -> str:
    """压板那一步补一句后端怎么垫（开孔底板的记录里已经写了的不重复）"""
    cid = next((c for c in ((run.get("assembly") or {}).get("bom") or {}) if c.split(".", 2)[-1].startswith(("css-", "csh-")) and c.split(".", 2)[-1] in step), None)
    if cid is None or "后端垫块装好" in step:
        return ""
    if s := (run.get("straps") or {}).get(cid):
        up = f"调高螺钉伸出 {s['p']:.4g} mm，"
        if s["landing"] == "block":
            return f" 先在压板后端下面装 {friendly(s['block'])}（两颗螺钉{'顺着压板排在后面' if s['block'].endswith('-r') else '装在压板两侧的孔里'}），{up}顶在块顶。"
        if s["landing"] == "pad":
            return f" 先在压板后端下面的孔里拧上高 {s['hr']:g} 的支承钉，{up}顶在钉面上。"
        return f" 后端{up}直接顶在底板上。"
    m = re.search(r"后端 (.+?)；M\d+×", _said(run, cid.split(".", 2)[-1]))
    return f" 先装压板后端下面的{plain(m[1])}。" if m else " 压板后端怎么垫没读出来，要人查。"


def in_order(steps) -> list[str]:
    """零件要先放上再压紧：记录里放零件那步写在最后，挪到第一处压紧之前"""
    steps = list(steps)
    put = next((i for i, s in enumerate(steps) if s.startswith("零件转")), None)
    first = next((i for i, s in enumerate(steps) if s.startswith("压紧")), None)
    if put is not None and first is not None and first < put:
        steps.insert(first, steps.pop(put))
    return steps


def merge_gaps(gaps) -> list[str]:
    """同一句话在几处压板各说一遍的，并成一句写明几处"""
    seen: dict[str, int] = {}
    for g in gaps:
        k = re.sub(r"压紧 (F\d+)@\([^)]*\)", r"压紧 \1", g)
        seen[k] = seen.get(k, 0) + 1
    return [k + (f"（{n} 处一样）" if n > 1 else "") for k, n in seen.items()]


def _img(p: Path | None, alt: str, width: int = 1500) -> str:
    if p is None:
        return ""
    from PIL import Image
    im = Image.open(p).convert("RGB")
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=86)
    return f'<img alt="{html.escape(alt)}" src="data:image/jpeg;base64,{base64.b64encode(b.getvalue()).decode()}">'


def _table(head, rows) -> str:
    e = html.escape
    return ('<div class="scroll"><table><thead><tr>' + "".join(f"<th>{e(str(h))}</th>" for h in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table></div>")


CSS = """
:root{--ink:#1d252c;--mut:#5c6a75;--line:#d8dee3;--bg:#fff;--soft:#f4f6f8;--ok:#1f6f43;--bad:#a33a22;--wait:#8a5a00}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.7 "Noto Sans SC","PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 20px 64px}h1{font-size:28px;line-height:1.3;margin:0 0 6px}h2{font-size:20px;margin:36px 0 10px;border-top:1px solid var(--line);padding-top:24px}
h3{font-size:16px;margin:18px 0 6px}p{margin:0 0 10px;max-width:44em}.mut{color:var(--mut)}.v{font-weight:700}.passed{color:var(--ok)}.failed,.rejected,.unsuited,.crushed{color:var(--bad)}.timeout{color:var(--wait)}
.nums{display:flex;flex-wrap:wrap;gap:12px 36px;margin:18px 0 0;padding:0}.nums div{min-width:120px}.nums b{display:block;font-size:22px;line-height:1.3}.nums span{color:var(--mut);font-size:14px}
img{max-width:100%;height:auto;display:block;margin:8px 0}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:15px}th,td{text-align:left;padding:8px 14px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--mut);font-weight:600;white-space:nowrap}
ol{padding-left:1.6em;max-width:50em}li{margin:0 0 8px}ul{padding-left:1.3em}
@media print{main{max-width:none;padding:0}h2{break-after:avoid}img,tr{break-inside:avoid}}
"""


def build(rec: Mapping, case: Mapping | None, auto: Mapping | None, pics: Mapping[str, Path | None], text: list | None = None, title: str | None = None) -> str:
    e, title = html.escape, title or rec["id"]
    o = [f"<h1>{e(title)}：夹具资料</h1>"]
    dims = rec["part"].get("bbox_mm")
    o.append(f'<p class="mut">{e(rec["part"]["step"])}' + (f"，外形 {' × '.join(f'{x:.0f}' for x in dims)} mm" if dims else "") + f'，{rec["date"]}</p>')
    word = VERDICT[rec["verdict"]]
    if rec["verdict"] == "passed":
        ck = case["checks"]
        o.append(f'<p><span class="v passed">{word}：{e(ck["夹得住_结论"] or "")}。</span>{e(ROUTE[rec["route"]])}'
                 + (f"（{e(next(s['id'] for s in rec['sources'] if s['outcome'] == 'passed'))}）" if rec["route"] == "reuse" else "") + "。还没有经人确认。</p>")
        if c := base_condition(auto):
            o.append(f"<p><b>用这套以前先确认：</b>{e(c)}。</p>")
        for g in rec.get("gaps", []):
            o.append(f'<p><b>现在还装不出来：</b>{e(plain(g["text"]))}。库里要补：{e(g["need"])}。</p>')
        o.append('<div class="nums">' + "".join(f"<div><b>{e(str(a))}</b><span>{e(b)}</span></div>" for a, b in (
            (f"{ck['夹得住_s']:.2f} 倍", f"切削载荷能放大到；要求 {ck['夹得住_要求']:.2f} 倍"), (f"{case['contact_matrix']['by_role'].get('压紧', 0)} 处", "压紧"),
            (f"{sum(b['count'] or 0 for b in case['bricks'])} 件", "元件和标准件"), (f"{rec['seconds']['合计']:.0f} 秒", "从送件到出资料前"))) + "</div>")
    else:
        o.append(f'<p><span class="v {rec["verdict"]}">{word}。</span>' + ("这不等于做不成，给更长时间可能有结果。" if rec["verdict"] == "timeout" else "这类薄片一般用激光或冲压下料，不用压板夹具。各条路都试过，没有一套过关。" if rec["verdict"] == "unsuited" else "") + "</p>")
        o.append("<h2>卡在哪</h2>" + _table(("哪一类", "具体", "库里要补什么"), [(KIND[g["kind"]], plain(g["text"]), g.get("need", "不是补件能解决的")) for g in rec["gaps"]]))
    if rec.get("given"):
        o.append(f"<p>送件时给了：{'；'.join(('要加工的面 F' + str(v)) if k == 'machined_face' else '底面是毛坯' if k == 'raw_base' else f'主切削力 {v:g} N' for k, v in rec['given'].items())}。</p>")
    if p := pics.get("assembly"):
        o.append("<h2>装配图</h2>" + _img(p, f"{title}的夹具装配图") + ("" if rec["verdict"] == "passed" else '<p class="mut">这是最接近成功的一套，没有过关，不能用。</p>'))
    if text:
        ok = rec["verdict"] == "passed"
        o.append("<h2>" + ("为什么这样装夹" if ok else "大白话说一遍") + "</h2>" + "".join(f"<h3>{e(s['title'])}</h3><p>{e(''.join(x['text'] for x in s['sentences']))}</p>" for s in text)
                 + '<p class="mut">AI 写的，' + ("数和结论由程序代入并逐句核对" if ok else "只许讲程序查出的原因，程序核过") + "。</p>")
    if x := rec.get("shelf"):
        o.append(f"<h2>架上拿什么，要新做什么</h2><p>要新做 {x['n']} 样" + (f"，底板上打 {x['holes']} 个孔" if x["holes"] else "") + "。</p>"
                 + (("<h3>架上拿</h3>" + _table(("常备件", "件数"), [(shelf_name(k), n) for k, n in x["take"].items()])) if x["take"] else "")
                 + (("<h3>要新做</h3>" + _table(("什么", "件数", "为什么"), [(shelf_name(m["what"]), f"1 副，共 {m['count']} 件" if m["what"].endswith("（一副）") else m["count"], m["why"]) for m in x["make"]])) if x["make"] else "<p>什么都不用新做。</p>"))
        if p := x.get("plate"):
            turn = "，整套转 180°" if p["spot"][0] else ""
            o.append(f"<h3>用底板 {e(p['plate'])}{'（新做，' + ' × '.join(f'{v:g}' for v in p['size_mm']) + ' mm）' if p['new'] else ''}</h3><p>夹具中心放在离板中心 x {p['spot'][1]:g}、y {p['spot'][2]:g} mm 处{turn}；用现成的孔 {p['same']} 个，添 {len(p['add'])} 个：</p>"
                     + (_table(("x，板中心起算", "y", "孔口定位孔", "装什么"), [(f"{h[0]:g}", f"{h[1]:g}", "—" if h[2] is None else f"Ø{h[2]:g}", h[3]) for h in p["add"]]) if p["add"] else "")
                     + (f"<p>现有的 {len(p['bore'])} 个孔要加孔口定位孔：</p>" + _table(("x，板中心起算", "y", "孔口定位孔", "装什么"), [(f"{h[0]:g}", f"{h[1]:g}", f"Ø{h[2]:g}", h[3]) for h in p["bore"]]) if p.get("bore") else ""))
    if rec["verdict"] == "passed":
        o.append("<h2>备料</h2>" + ("<p>这是整套的清单。用架上的底板，就不用再做清单里那块底板。</p>" if (rec.get("shelf") or {}).get("plate") else ""))
        groups = (("要自己做的", "自研"), ("目录件", "目录"), ("标准件，另购", "标准件"), ("其他", "其他"))
        for name, k in groups:
            rows = [(friendly(b["id"]), b["count"], b["id"].split(".", 2)[-1] if b["id"].startswith("fixture_element.") else b["id"]) for b in case["bricks"] if b["kind"] == k]
            if rows:
                o.append(f"<h3>{name}</h3>" + _table(("名称", "件数", "编号"), rows))
        run = auto["runs"]["real"]
        if sc := screws(run):
            o.append("<h3>螺柱、螺母、装块螺钉，另购</h3>" + _table(("名称", "件数", "说明"), sc))
        o.append("<h2>装配步骤</h2><ol>" + "".join(f"<li>{e(plain(s) + rear(run, s))}</li>" for s in in_order((run.get("assembly") or {}).get("steps", []))) + "</ol>")
        if c := (run.get("crush") or {}):
            o.append(f"<h2>会不会把零件压坏</h2><p>{e(KR.say(c))}。</p>" + torque(run, c))
        if gp := press_gaps(auto):
            o.append("<h2>压板离支承多远</h2><p>" + ("每块压板都压在支承的正上方，力直接传到底板。" if max(v for _, v in gp) < 1.0 else "平面上量，压紧点到最近的底面支承。离得远，零件在压板下面会受弯" + ("，上面已经查过。" if run.get("crush") else "，这里没有算。")) + "</p>"
                     + _table(("压紧处", "离最近的支承"), [(plain(re.sub(r"^压紧 (F\d+)@.*$", r"压紧 \1", n)), f"{v:g} mm") for n, v in gp]))
        if d := case.get("drill"):
            L, W, H = d["size_mm"]
            own = "用架上的底板时，孔照上面那张表打；下面是给这个零件单做一块底板时的开孔。" if (rec.get("shelf") or {}).get("plate") else ""
            o.append(f"<h2>底板开孔</h2><p>{own}底板 {L:g} × {W:g} × {H:g} mm，{len(d['holes'])} 个孔，尺寸从左下角量起。" + (f"还缺：{e(d['missing'])}。" if d.get("missing") else "") + "</p>" + _img(pics.get("holes"), "底板开孔图")
                     + _table(("孔号", "x", "y", "螺纹", "螺纹深", "孔口定位孔", "装什么"), [(h["no"], f"{h['x_mm']:g}", f"{h['y_mm']:g}", h["thread"], f"{h['depth_mm']:g}", "—" if h["bore_mm"] is None else f"Ø{h['bore_mm']:g}", h["use"]) for h in d["holes"]]))
        if case.get("gaps"):
            o.append("<h2>用之前要人核的</h2><ul>" + "".join(f"<li>{e(plain(g))}</li>" for g in merge_gaps(g for g in case["gaps"] if "按自研压板族生成" not in g)) + "</ul>")
    if rec["sources"]:
        o.append("<h2>找过的旧方案</h2>" + _table(("旧方案", "拓扑相似度", "结果", "用时"), [(s["id"], f"{s['similarity']:.2f}", OUTCOME[s["outcome"]] + (f"：{s['stage']}" if s.get("stage") else "") + (f"（{s['before']}）" if s.get("before") else ""),
                 f"{s['seconds']:.0f} 秒" if s.get("seconds") is not None else "—") for s in rec["sources"]]))
    if rec.get("cases"):
        name = lambda c: "、".join(I.TEMPLATES[f] for f in c["works"]) or "没有行得通的"
        o.append("<h2>最像的案例</h2><p>按夹具用得上的特征比，不按外形比；只用来排先试哪种夹法，能不能用另外校核。</p>" + _table(("案例", "像在哪", "差在哪", "它行得通的夹法"),
                 [(c["id"], "、".join(c.get("like", [])) or "—", "、".join(c.get("unlike", [])) or "—", name(c)) for c in rec["cases"]]))
    if rec.get("templates"):
        o.append("<h2>套过的模板</h2>" + _table(("模板", "结果", "用时"), [(I.TEMPLATES[t["family"]] + ("（不做销）" if t.get("no_pins") else ""), {"passed": f"套上了，{t.get('s_star', 0):.2f} 倍" + (f"，力矩范围 {t['torque'][0]:.0%}–{t['torque'][1]:.0%}" if t.get("torque") else "") + (("，用这套（新做最少）" if "new" in t else "，用这套（范围最宽）") if t.get("chosen") else ""), "failed": "套不上：" + "；".join(t.get("why", [])),
                 "timeout": "到时间停下", "not_tried": "没轮到试"}[t["outcome"]], f"{t['seconds']:.0f} 秒" if "seconds" in t else "—") for t in rec["templates"]]))
    if sc := rec.get("scratch"):
        o.append(f"<p>从头搜：{ {'passed': '成了', 'failed': '没成', 'timeout': '到时间停下'}[sc['outcome']] }，{sc['seconds']:.0f} 秒。</p>")
    o.append("<h2>这份资料没有管到的</h2><ul>" + "".join(f"<li>{x}</li>" for x in [*limits(rec.get("given")), *higher(auto), *unchecked(auto)]) + "</ul>")
    return f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}：夹具资料</title><style>{CSS}</style></head><body><main>' + "\n".join(o) + "</main></body></html>\n"


BODY = (("css-", "压板"), ("hb-", "平顶垫块"), ("sp-", "定位柱"), ("rp-", "支承柱"), ("seat-", "销座"), ("pp-", "平行垫铁"), ("pin-c", "圆柱销 Ø"), ("pin-r", "菱形销 Ø"), ("spigot-", "定心轴头"), ("hs-", "半圆座"),
        ("sd-", "压瓦"), ("pf-", "加长压脚"), ("np-", "托板"), ("kurt-", "平口钳"), ("roehm-", "三爪卡盘"), ("manok-", "弹簧夹头座"), ("mando-", "胀套心轴"), ("clh-", "夹头"), ("mdk-", "胀套"), ("dbp-", "底板"), ("rb-", "等高支承"), ("screw-", "内六角螺钉"), ("washer-", "平垫圈"), ("bs-", "锁紧座"), ("sf-", "扶正架"))


def shelf_name(b: str) -> str:
    """架子单子上的叫法：中文名加型号（ADR-0260 S30）"""
    for k, n in BODY:
        if b.startswith(k):
            return n + b[len(k):] if n.endswith("Ø") else f"{n} {b.split('.')[-1] if k in ('kurt-', 'roehm-') else b}"
    return ("支承钉、挡块（诺瑞勒）" + b.split(".")[-1]) if b.startswith("norelem-") else b


def _views(p: Path) -> Path:
    """装配图只留立体图、俯视图和图例，右边给开发看的那段字不要"""
    from PIL import Image
    im = Image.open(p).convert("RGB")
    a, b, leg = im.crop((0, 75, 1030, 885)), im.crop((1036, 64, 1590, 486)), im.crop((0, 895, 1600, 960))
    w = Image.new("RGB", (1600, 880), "white")
    w.paste(a, (0, 0))
    w.paste(b, (1040, 0))
    w.paste(leg, (0, 815))
    q = p.with_name(p.stem + "_views.png")
    w.save(q)
    return q


def case_of(rec: Mapping, auto: Mapping, geom: Mapping) -> dict:
    """送件结果的案例链（同七个案例的格式，给出图、AI 说明用）"""
    code = C.code(geom)
    near = [{"part": s["id"], "similarity": s["similarity"]} for s in rec["sources"]]
    fam = {"parts": [{"part": rec["id"], "code": code["text"], "class": code["shape_class"], "preferred": code["preferred"], "labels": None, "nearest": [(n["part"], n["similarity"]) for n in near]}], "groups": []}
    return TC.case(code["shape_name"], rec["id"], fam, dict(auto))


def make(step: str, rid: str, out: Path, home: Path = I.HOME, text: list | None = None, title: str | None = None, provider: str | None = None) -> Path:
    """provider：让 AI 写说明（assist/fixture_explain.py，逐句核对，没过核对就不放）"""
    from tools.fixture_m1 import render_case as RC
    d = home / rid
    rec = json.loads((d / "intake.json").read_text(encoding="utf-8"))
    auto = case = None
    pics: dict[str, Path | None] = {}
    if rec.get("result"):
        auto = json.loads((ROOT / rec["result"]).read_text(encoding="utf-8"))
        geom = json.loads((ROOT / auto["geometry"]).read_text(encoding="utf-8"))
        run = (auto["runs"].get("real") or {})
        if (run.get("assembly") or {}).get("status") == "ok":
            case = case_of(rec, auto, geom)
            I._write(d / "case.json", case)
            RC.NAME.setdefault(rid, title or rid)
            pics["assembly"] = _views(RC.render(rid, Path(step).parent, out, auto, case))
            if rec["verdict"] == "passed":
                pics["holes"] = RC.hole_drawing(rid, out, case)
    if provider and text is None and (case or rec["verdict"] != "passed"):
        from assist import fixture_intake_explain as IE
        from assist.llm import GatewayClient
        c = GatewayClient(provider)
        text = IE.explain(rec, case, c, model=c.model)["sections"]
    p = out / f"{rid}.html"
    out.mkdir(parents=True, exist_ok=True)
    p.write_text(build(rec, case, auto, pics, text, title), encoding="utf-8")
    return p


if __name__ == "__main__":
    print(make(sys.argv[1], sys.argv[2], Path(sys.argv[3])))

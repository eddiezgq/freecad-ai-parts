"""B1c 第 4 步 a：与问渠精度分析逐项对照、工序表、缺数据清单（ADR-0164 第 13.2.2 节“B1c-4 分方案”第 1 条）。不用 FreeCAD。

    python tools/process_hsg/build_b1c4.py <问渠仓库目录>     → examples/process/wqls_hsg_compare.json、wqls_hsg_sheet.json、
                                                               wqls_hsg_sheet.md、wqls_hsg_missing.json
    python tools/process_hsg/build_b1c4.py                    → 用对照记录里存的问渠摘录重算（测试用这个）

只读 B1c-1–3 的记录（工序数据、wqls_hsg_f7.json、wqls_hsg_chain.json）与零件要求，不重算定位误差和余量。问渠精度分析只摘录
`budgets` 与 `g51_record.scheme_III`，连同问渠提交号存进对照记录。
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.process.check import content_sha256
from engine.process.locating import LOCATING_CLASSES

EX = ROOT / "examples" / "process"
PLAN, F7, CHAIN = EX / "wqls_hsg_plan.json", EX / "wqls_hsg_f7.json", EX / "wqls_hsg_chain.json"
COMPARE, SHEET, SHEET_MD, MISSING = (EX / "wqls_hsg_compare.json", EX / "wqls_hsg_sheet.json", EX / "wqls_hsg_sheet.md",
                                     EX / "wqls_hsg_missing.json")
WQ_FILE = "docs/设计/WQ-LS/G5/精度分析.json"

# 问渠预算名 → 本仓库特性（问渠特性号见零件要求出处）；测试核对两边公差相同
BUDGET_CHAR = {
    "压脚杆孔对针杆孔平行度 0.03/100": "u:C11",
    "针杆孔对旋梭轴孔 位置度 Ø0.05": "p:C1",
    "针杆孔对上轴孔 B 位置度 Ø0.05": "p:C2",
    "送布摆轴两孔同轴度 Ø0.04": "p:C32",
    "抬牙摆轴两孔同轴度 Ø0.03": "p:C35",
    "上轴前、后轴承孔同轴度 Ø0.02": "p:C7",
    "上轴中间轴套孔对公共轴线同轴度 Ø0.03": "p:C8",
    "下轴两孔同轴度 Ø0.02": "p:C12",
    "齿轮中心距 31.058 ± 0.015": "p:C16",
    "上轴中心高 262 ± 0.05（对 A）": "p:C9",
    "上轴对下轴平行度 0.03/300": "p:C18",
}
LOCATING, EXCLUDED, MACHINE, MIXED = "locating", "excluded", "machine", "mixed"
ITEM_CLASS_TEXT = {LOCATING: "定位误差（B1c-2 算的）", EXCLUDED: "对定误差（夹具、导向元件对机床）、夹紧变形（B1c-2 规定不算）",
                   MACHINE: "机床、刀具、热漂移、分度、切削力变形（B4 精度预算、F9 算）", MIXED: "一项里混了两类（见备注）"}
# 问渠误差项按名称归类，测试把全部 51 项的归类逐项钉住。先查混合项，再查不算的、定位的，其余是机床刀具
_MIXED = {  # 名称片段 → 备注
    "支承钉顶面对托盘": "对定为主（夹具对托盘的高度），也管住 4 个支承钉的等高——等高是 F7 要的数据，问渠这个 0.005 可作出处，要问渠确认",
    "导向套对主轴": "机床定位重复性 + 导向套对主轴（对定），两件事写在一项里",
}
_EXCLUDED_WORDS = ("夹紧变形", "导向套（预紧轴承，零间隙）轴线对主轴", "导向套轴线对主轴")
_LOCATING_WORDS = ("塞规", "测头", "支承钉贴合")
ASK_GROUP = {"问渠": "问渠（工艺、设计数据）", "铸造厂": "铸造厂", "program": "程序限制（本仓库）", "later": "本仓库后续步骤",
             "none": "不算缺数据"}
# B1c-2 “只有文字说明”的特性逐条分：(组, 说明)
TEXT_TRIAGE = {
    "u:C7": ("none", "螺纹孔，文字完整，螺纹规查"), "l:C13": ("none", "螺钉过孔与锪平，文字完整"),
    "l:C14": ("none", "螺纹孔，文字完整"), "l:C16": ("none", "过孔，按未注公差，文字完整"),
    "p:C25": ("none", "合箱装配要求，文字完整"), "p:C26": ("none", "配对编号，文字完整"),
    "p:C27": ("none", "螺纹孔，文字完整"), "p:C42": ("none", "螺纹孔，文字完整"),
    "p:C40": ("later", "数据在问渠 P27 里已完整，要改格式后结构化（B1c-4c、ADR-0197）"),
    "p:C24": ("问渠", "针板座哪几个面给针板孔基准检具定位没写，结构化不了"),
    "p:C41": ("问渠", "“位置 ± 0.1”没写对什么基准，结构化不了"),
}


def item_class(name: str) -> tuple[str, str]:
    for k, note in _MIXED.items():
        if k in name and ("X 轴" in name or k == "支承钉顶面对托盘"):
            return MIXED, note
    if any(w in name for w in _EXCLUDED_WORDS) or "导向套对主轴" in name:
        return EXCLUDED, ""
    if "弹性变形" in name:
        return MACHINE, "切削力引起的弹性变形，不是夹紧变形，F9 / B4 算"
    if any(w in name for w in _LOCATING_WORDS):
        return LOCATING, ""
    return MACHINE, ""


def wq_commit(wq: Path) -> str:
    return subprocess.run(["git", "-C", str(wq), "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def extract(doc: dict) -> dict:
    """问渠精度分析里本步用到的部分：11 项预算、合箱方案 III。"""
    return {"budgets": doc["budgets"], "scheme_III": doc["g51_record"]["scheme_III"]}


def _rss(xs) -> float:
    return math.sqrt(sum(x * x for x in xs))


def _tol(c: dict) -> float | None:
    if "tolerance_mm" in c:
        return float(c["tolerance_mm"])
    if "upper_mm" in c and "lower_mm" in c:
        return float(c["upper_mm"]) - float(c["lower_mm"])
    return None


# ---------------------------------------------------------------- 对照
def _ours(r: dict) -> dict:
    return {k: r[k] for k in ("op", "step", "class", "class_text", "status", "delta_mm", "rss_mm", "lower_mm", "ratio", "tol_mm")
            if k in r}


def compare(ext: dict, f7: dict, reqs: dict) -> list[dict]:
    rows_by_char = {r["char"]: r for r in f7["rows"]}
    chars = {f"{w}:{c['id']}": c for w, d in reqs.items() for c in d["characteristics"]}
    out = []
    for name, b in ext["budgets"].items():
        cref = BUDGET_CHAR.get(name)
        row = {"budget": name, "char": cref}
        items = []
        for it in b["items"]:
            cls, note = item_class(it["name"])
            items.append({"name": it["name"], "kind": it["kind"], "range_mm": it["range"], "class": cls,
                          "class_text": ITEM_CLASS_TEXT[cls], **({"note": note} if note else {})})
        row["wq"] = {"T_mm": b["T"], "sys_mm": b["sys"], "rand_mm": b["rand"], "total_mm": b["total"], "share": b["share"],
                     "items": items}
        loc = [it for it in items if it["class"] == LOCATING]
        row["wq_locating_rss_mm"] = round(_rss(it["range_mm"] for it in loc), 6) if loc else 0.0
        if cref is None or cref not in chars:
            row["note"] = "本仓库零件要求里没有对应特性"
            out.append(row)
            continue
        row["tol_mm"] = _tol(chars[cref])
        r = rows_by_char.get(cref)
        if r is None:
            row["note"] = "本仓库 F7 没有这一行（特性没有挂到工步）"
            out.append(row)
            continue
        row["ours"] = _ours(r)
        row["note"] = _why(row, r, loc)
        out.append(row)
    for cref, r in sorted(rows_by_char.items()):      # 本仓库靠定位算（或算出下限）、问渠没做预算的
        if r["class"] in LOCATING_CLASSES and cref not in BUDGET_CHAR.values():
            lo = r.get("lower_mm")
            out.append({"budget": None, "char": cref, "ours": _ours(r),
                        "note": "本仓库按定位算了这一条，问渠没做这一项的预算" +
                                (f"；定位误差下限 {lo:g}，已占公差 {lo / r['tol_mm']:.0%}" if lo and r.get("tol_mm") else "")})
    return out


def _why(row: dict, r: dict, loc: list[dict]) -> str:
    cls = r["class"]
    if cls == "same_setup":
        return ("本仓库：同一次装夹，定位误差 0；问渠这一项" +
                ("也没有定位误差项，都是定位以外的项（机床、刀具、热漂移、对定、变形，B4 再算）" if not loc
                 else "却列了定位误差项，要看"))
    if cls == "measured":
        d, s = r.get("delta_mm"), r.get("rss_mm")
        w = row["wq_locating_rss_mm"]
        q = "；判不了是因为待定项 " + "、".join(r.get("op_questions", []) + r.get("questions", [])) if r["status"] == "unknown" else ""
        return (f"两边算同样的测点误差项，方法相同：问渠先把两测点外推系数平方和合成一个系数（hypot(1−k, k)），本仓库逐项平方和，"
                f"对独立随机项是同一个公式。本仓库从问渠输出的两项（只留 4 位小数）算得平方和 {w:.5f}，本仓库概率法 {s:.5f}，"
                f"差 {abs(s - w) * 1000:.2f} μm 来自问渠输出的取整；判定本仓库用极值法 {d:.5f}（两测点系数取绝对值相加）" + q)
    if cls == "coincident" and r.get("lower_mm") is not None:
        flat = next((it for it in loc if "平面度" in it["name"]), None)
        terms = [t for t in r.get("terms", []) if "平面度" in t.get("name", "")]
        ours_flat = f"按零件要求平面度公差、各支承独立（{terms[0]['name']}）" if terms else "按零件要求平面度公差、各支承独立"
        mixed = next((it for it in row["wq"]["items"] if it["class"] == MIXED), None)
        return ((f"问渠把“{flat['name']}”估为 {flat['range_mm']:g}；" if flat else "") + f"本仓库{ours_flat}，下限已 "
                f"{r['lower_mm']:g}（占 {r['lower_mm'] / r['tol_mm']:.0%}）——差在平面度取值。"
                + (f"问渠另有“{mixed['name']}”{mixed['range_mm']:g}，含 4 个支承钉等高，可作 F7 等高数据（要问渠确认）；" if mixed else "")
                + "本仓库还缺支承位置（工序数据只写了 4 个支承钉），判不了")
    return f"本仓库分类：{r.get('class_text', cls)}"


def scheme_iii(ext: dict, f7: dict) -> dict:
    s = ext["scheme_III"]
    links = s.get("links", [])
    tot = sum(x["half"] for x in links)
    r = next((x for x in f7["rows"] if x["char"] == "p:C24"), None)
    st = s.get("statistical_half")
    return {"char": "p:C24", "wq": s, "wq_links_sum_half_mm": round(tot, 6),
            "ours": {k: r[k] for k in ("op", "step", "class", "status")} if r else None,
            "note": ("合件 C24 在本仓库零件要求里只有文字（针板座哪几个面给检具定位问渠没写），F7 判不适用。问渠方案 III 四项半宽相加 "
                     f"{tot:.3f}，Ø 带约 {2 * tot:.3f}，占 Ø0.1 的 {2 * tot / 0.1:.0%}"
                     + (f"；问渠的概率法 ±{st:g}（{2 * st / 0.1:.0%}）" if st else "")
                     + "。这是整个找正预算的占比，不能拿去和定位误差的 1/3 判据比。第一项“找正检棒在针杆孔里的间隙”按 Ø12 算，"
                       "待定项 Q9 指出上针杆孔已改 Ø10——问渠补上基准、定了 Q9 后，B1c-4c 结构化再算")}


# ---------------------------------------------------------------- 工序表
METHOD_TEXT = {"adjustable_support": "可调支承", "point_supports": "支承钉", "plane": "平面", "expanding_mandrel": "涨套",
               "round_pin": "圆柱销", "diamond_pin": "削边销", "expanding_pin": "涨销", "diamond_expanding_pin": "削边涨销",
               "v_block": "V 形块", "centers": "顶尖", "probed": "在机测量", "aligned": "找正"}
KIND_TEXT = {"heat_treatment": "热处理", "inspection": "检验", "assembly": "装配", "machining": "机加工"}
STATUS_TEXT = {"pass": "通过", "warn": "提醒", "fail": "不通过", "unknown": "判不了", "not_applicable": "不适用"}


def sheet(plan: dict, f7: dict, chain: dict) -> list[dict]:
    f7_by: dict = {}
    for r in f7["rows"]:
        f7_by.setdefault((r["op"], r["setup"]), []).append(r)
    allow: dict = {}
    for r in chain["sections"]["allowance"]:
        allow.setdefault(r.get("op"), []).append(r)
    rows = []
    for op in plan["operations"]:
        if not op.get("setups"):
            rows.append({"op": op["seq"], "workpiece": op["workpiece"], "name": op["name"], "kind": op["kind"],
                         "content": op.get("content", "")})
            continue
        for s in op["setups"]:
            locs = [{"id": loc["id"], "method": loc["method"], "features": loc["features"],
                     "rough": loc.get("surface_state") == "as_cast"} for loc in s["locating"]]   # B1c-1 已核对铸面写得对不对
            made, dims, no_tol = [], [], []
            for st in s["steps"]:
                for p in st.get("produces", []):
                    made.append(f"{p['feature']}（{p['state']}）")
                for d in st.get("process_dims", []):
                    if "upper_mm" in d:
                        dims.append(f"{d['id']} {d['nominal_mm']:g}（{d['upper_mm']:+g}/{d['lower_mm']:+g}）")
                    else:
                        no_tol.append(f"{d['id']} {d['nominal_mm']:g}")
            f7rows = []
            for r in f7_by.get((op["seq"], s["id"]), []):
                x = {"char": r["char"], "step": r["step"], "class": r["class"], "status": r["status"]}
                if r.get("ratio") is not None:
                    x["ratio"] = r["ratio"]
                if r.get("lower_mm") is not None and r.get("tol_mm"):
                    x["lower_ratio"] = round(r["lower_mm"] / r["tol_mm"], 4)
                f7rows.append(x)
            steps = {st["id"] for st in s["steps"]}
            counts: dict[str, int] = {}
            for r in allow.get(op["seq"], []):
                if r.get("step") in steps:
                    counts[r["status"]] = counts.get(r["status"], 0) + 1
            rows.append({"op": op["seq"], "workpiece": op["workpiece"], "name": op["name"], "workstation": op.get("workstation", ""),
                         "fixture": op.get("fixture", ""), "setup": s["id"], "locating": locs,
                         "clamping": [{"method": c["method"], "at": c.get("at", [])} for c in s.get("clamping", [])],
                         "aux_supports": [a.get("points_mm", a.get("at", [])) for a in s.get("aux_supports", [])],
                         "produces": made, "toleranced_dims": dims, "dims_without_tol": no_tol, "realizes": f7rows,
                         "allowance": counts})
    return rows


def _short(f: str) -> str:
    return f.split(":", 1)[1]


def sheet_md(rows: list[dict]) -> str:
    lines = ["# 机壳工序表（B1c 汇总，ADR-0164 第 13.2.2 节）", "",
             ("由 `tools/process_hsg/build_b1c4.py` 从 B1c-1–3 的记录生成，不要手改。要素名照零件要求（u 上件、l 下件、p 合件）。"
              "定位误差占比 = 极值法 ΔD / 公差，判不了的写下限占比；“粗”表示这次装夹用铸面定位。"), "",
             "| 工序 | 件 | 名称 | 设备 / 夹具 | 装夹 | 定位 | 夹紧 / 辅助支承 | 有公差的工序尺寸 | 做出的要求（定位误差） | 余量 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if "setup" not in r:
            lines.append(f"| {r['op']} | {r['workpiece']} | {r['name']}（{KIND_TEXT.get(r['kind'], r['kind'])}） | — | — | — | — | — | — | — |")
            continue
        loc = "；".join(f"{METHOD_TEXT.get(x['method'], x['method'])} {'、'.join(map(_short, x['features']))}"
                       f"{'（粗）' if x['rough'] else ''}" for x in r["locating"])
        cl = "；".join(f"{c['method']}" for c in r["clamping"]) or "—"
        if r["aux_supports"]:
            cl += f"；辅助支承 {sum(len(a) for a in r['aux_supports'])} 处"
        dims = f"{len(r['toleranced_dims'])} 条" + (f"，另 {len(r['dims_without_tol'])} 条没写公差" if r["dims_without_tol"] else "")
        shown = [x for x in r["realizes"] if x["class"] not in ("unrelated", "text")]

        def one(x):
            if x.get("ratio") is not None:
                return f"{x['char']} {x['ratio']:.0%} {STATUS_TEXT[x['status']]}"
            if x.get("lower_ratio") is not None:
                return f"{x['char']} {STATUS_TEXT[x['status']]}（下限 {x['lower_ratio']:.0%}）"
            return f"{x['char']} {STATUS_TEXT[x['status']]}"
        rz = "；".join(one(x) for x in shown)
        n_other = len(r["realizes"]) - len(shown)
        rz = "；".join(t for t in (rz, f"另 {n_other} 条与定位无关或只有文字" if n_other else "") if t) or "—"
        al = "、".join(f"{STATUS_TEXT[k]} {v}" for k, v in sorted(r["allowance"].items())) or "—"
        lines.append(f"| {r['op']} | {r['workpiece']} | {r['name']} | {r['workstation']} / {r['fixture'] or '—'} | {r['setup']} | "
                     f"{loc} | {cl} | {dims} | {rz} | {al} |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 缺数据清单
def missing(plan: dict, reqs: dict, f7: dict, chain: dict, ext: dict) -> list[dict]:
    out: list[dict] = []
    for q in plan.get("open_questions", []):
        out.append({"group": "问渠" if "问渠" in q.get("ask", "") else q.get("ask", ""), "what": f"工序数据待定项 {q['id']}：{q['text']}",
                    "from": "B1c-1", "affects": q.get("refs", []) + [f"工序 {o}" for o in q.get("operations", [])]})
    by_text: dict[str, dict] = {}            # 零件要求待定项：原文相同的合成一条
    for w, d in sorted(reqs.items()):
        for q in d.get("open_questions", []):
            ask = q.get("ask", "")
            g = "铸造厂" if "铸造厂" in ask else "问渠" if "问渠" in ask else ask
            x = by_text.setdefault(q["text"], {"group": g, "what": q["text"], "from": "B1a", "ids": [], "affects": []})
            x["ids"].append(f"零件要求 {w} {q['id']}")
            x["affects"] += [f"{w}:{c}" for c in q.get("characteristics", [])]
    for x in by_text.values():
        x["what"] = f"{'、'.join(x.pop('ids'))}：{x['what']}"
        out.append(x)
    seen: dict[str, dict] = {}
    for r in f7["rows"]:
        if r["class"] == "text":            # 只有文字的逐条分
            g, why = TEXT_TRIAGE.get(r["char"], ("问渠", "只有文字说明"))
            out.append({"group": g, "what": f"{r['char']} 只有文字说明：{why}", "from": "B1c-2", "affects": [r["char"]]})
            continue
        for m in r.get("missing", []):
            what = f"工序 {r['op']} 装夹 {r['setup']} {m}" if m.startswith("定位") else m
            grp = "program" if "本步算不了" in m else "问渠"
            x = seen.setdefault(what, {"group": grp, "what": what, "from": "B1c-2", "affects": []})
            x["affects"].append(r["char"])
            if "支承等高" in m and any(it.get("class") == MIXED and "托盘" in it["name"]
                                    for b in ext["budgets"].values() for it in [{"name": i["name"], "class": item_class(i["name"])[0]}
                                                                                 for i in b["items"]]):
                x["related"] = ["问渠精度分析 262 预算“夹具支承钉顶面对托盘的高度，标定后 0.005”含 4 个支承钉等高，问渠确认后可作这项数据"]
    for m in chain.get("missing", []):
        seen.setdefault(m["what"], {"group": "问渠", "what": m["what"], "from": "B1c-3", "affects": []})["affects"] += m["rows"]
    grouped: dict[tuple, dict] = {}       # “要素：缺什么”同一件事合成一条，列出各要素
    for x in seen.values():
        head, sep, rest = x["what"].partition("：")
        key = (x["from"], rest) if sep and ":" in head else (x["from"], x["what"])
        g = grouped.setdefault(key, {"group": x["group"], "what": key[1], "from": x["from"], "features": [], "affects": []})
        if sep and ":" in head:
            g["features"].append(head)
        g["affects"] += [a for a in x["affects"] if a not in g["affects"]]
        if x.get("related"):
            g["related"] = x["related"]
    for g in grouped.values():
        q5 = "零件要求 p Q5（毛坯余量等级跟铸造厂签，没定之前铸出尺寸没有）"
        if "毛坯孔径" in g["what"]:
            g["related"] = ["工序数据待定项 Q7（上件前孔、中孔铸出孔径）", q5]
        elif "毛坯尺寸" in g["what"]:
            g["related"] = [q5]
    out += list(grouped.values())
    cov = chain["sections"]["coverage"]
    fails = [r["item"] for r in cov if r["status"] == "fail"]
    warns = [r["item"] for r in cov if r["status"] == "warn"]
    if fails:
        out.append({"group": "问渠", "what": "整件要求（未注公差、铸件公差）工艺规程和零件要求都没写在哪道检验查", "from": "B1c-3（覆盖）",
                    "affects": fails})
    if warns:
        out.append({"group": "问渠", "what": "粗糙度在工艺规程里没有检验项（零件要求写了首件粗糙度仪）", "from": "B1c-3（覆盖）",
                    "affects": warns})
    for r in chain["sections"]["allowance"]:
        if r.get("data", {}).get("z_min_known_mm") is not None and r["data"]["z_min_known_mm"] <= 1e-6:
            out.append({"group": "问渠", "what": f"{r['item']}：按极值法（各环独立）已知各环最小余量 {r['data']['z_min_known_mm']:g}，"
                        "请确认相关工序尺寸公差的含义（如是否两刀共有的定心误差）", "from": "B1c-3（余量）", "affects": r["data"].get("dims", [])})
    for t in chain.get("not_checked", []):
        if t.startswith("零件要求"):        # 零件要求的待定项上面已列
            continue
        g = "program" if "程序" in t else "铸造厂" if "铸造厂" in t or "毛坯余量" in t else "later"
        out.append({"group": g, "what": t, "from": "B1c-3（没查的项）", "affects": []})
    for x in out:
        x["group_text"] = ASK_GROUP.get(x["group"], x["group"])
    return out


# ---------------------------------------------------------------- 生成
def build(ext: dict, wq_ref: str) -> dict[str, object]:
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    reqs = {w["id"]: json.loads((ROOT / w["requirements"]["path"]).read_text(encoding="utf-8")) for w in plan["workpieces"]}
    f7 = json.loads(F7.read_text(encoding="utf-8"))
    chain = json.loads(CHAIN.read_text(encoding="utf-8"))
    src = {"plan_content_sha256": content_sha256(plan), "f7_content_sha256": content_sha256(f7),
           "chain_content_sha256": content_sha256(chain)}
    rows = sheet(plan, f7, chain)
    return {
        "compare": {"what": "与问渠精度分析逐项对照（ADR-0164 第 13.2.2 节 B1c-4a）", "wenquest": wq_ref, **src,
                    "rule": "问渠：sys 直接相加、rand 平方和开方、合计 = sys + rand；本仓库 F7 只算定位误差，极值法判、概率法参考。"
                            "两边不是同一个量，只并列、说差在哪，不判谁对",
                    "extract": ext, "rows": compare(ext, f7, reqs), "scheme_III": scheme_iii(ext, f7)},
        "sheet": {"what": "机壳工序表（B1c 汇总）", **src, "rows": rows},
        "sheet_md": sheet_md(rows),
        "missing": {"what": "机壳缺数据清单（B1a、B1c-1–3 合并）", **src, "items": missing(plan, reqs, f7, chain, ext)},
    }


def write(out: dict) -> None:
    COMPARE.write_text(json.dumps(out["compare"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    SHEET.write_text(json.dumps(out["sheet"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    SHEET_MD.write_text(out["sheet_md"], encoding="utf-8")
    MISSING.write_text(json.dumps(out["missing"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> None:
    if len(sys.argv) > 1:
        wq = Path(sys.argv[1])
        ext = extract(json.loads((wq / WQ_FILE).read_text(encoding="utf-8")))
        ref = f"问渠 {wq_commit(wq)} {WQ_FILE}"
    else:
        old = json.loads(COMPARE.read_text(encoding="utf-8"))
        ext, ref = old["extract"], old["wenquest"]
    out = build(ext, ref)
    write(out)
    for r in out["compare"]["rows"]:
        print(r["budget"], r["char"], r.get("ours", {}).get("class"), r.get("wq_locating_rss_mm"), "|", r.get("note", ""))
    print(out["compare"]["scheme_III"]["note"])
    print(len(out["missing"]["items"]), "条缺数据")


if __name__ == "__main__":
    main()

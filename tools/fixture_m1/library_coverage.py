"""库的覆盖矩阵和补库清单（ADR-0260 S6b）：从语料结果（examples/fixtures/auto/，不重跑搜索）汇出
- 覆盖矩阵：行是方案族（定位方式），列是元件族（element_kind）；格记语料里用这个方案族的零件用了这族几件、几个零件用到；
  另记库里这族有几种目录件规格、语料里生成了几种自研件。
- 补库清单：各零件报出的“库里没有、缺参数、要做、够不着”按缺口类归并，每类写影响了哪些零件、补件建议（目录件 / 自研族 /
  不是库的事），沿用 ADR-0218 补件决策的分法；厂商目录系列总表（data/catalog_index/，S7）里能补这类缺口的系列、页码一并列出。
    PYTHONPATH=. python3 -m tools.fixture_m1.library_coverage   → examples/fixtures/auto/library_coverage.json
只汇总、不判任何东西。
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from ingest import catalog_index as CI

ROOT = Path(__file__).resolve().parents[2]
AUTO = ROOT / "examples/fixtures/auto"
LIB = "real"

MODE = {"plane+2holes": "一面两销", "3-2-1": "3-2-1", "hole+face": "孔加端面", "short-cylinder+face": "短圆柱加端面",
        "two-v-blocks": "V 形块", "v-block": "V 形块"}
KIND = {"clamp_strap": "压板", "rest_pad": "支承钉 / 支承垫", "support_block": "支承块 / 等高垫块", "stop": "挡块",
        "locating_plate": "定位板", "locating_pin_round": "圆柱定位销", "locating_pin_diamond": "菱形销", "v_block": "V 形块",
        "side_clamp": "侧压器", "adjustable_support": "可调支承", "hydraulic_swing_clamp": "液压转角缸", "toggle_clamp": "快速夹钳",
        "base_plate": "孔系底板", "hydraulic_pull_clamp": "液压拉缸"}

# 缺口类：(正则, 类名, 元件族, 补件建议)。建议分三种：目录件（补录哪类规格）、自研族（按族公式生成）、不是库的事（工序数据、CAM）
GAPS = [
    (r"缺推压面高度范围|侧推件|能从这一侧推", "侧推件不能用", "侧压器 / 可调挡块",
     "目录件：补一种推压面高度范围、推压面宽、可用行程、松开位置都标了的侧压器（核过条款的厂商目录）；04460 目录没标，不编"),
    (r"(许用拧紧力矩|夹紧力)的工况没写成能核的格式", "拧紧力矩工况只有文字", "压板 / 螺钉",
     "数据格式：把螺钉等级、润滑、垫圈这些工况拆成能核的字段（F8 才判得了）；数本身已有出处，不用补录"),
    (r"自研压板族也生成不了|螺柱伸出底板最长|按所用二手表最长", "压板太高，螺钉、螺柱不够长", "压板 / 螺柱",
     "目录件：补更长规格的双头螺柱、螺钉系列（同一本目录一次录全）"),
    (r"支承钉缺允许载荷", "支承钉没给允许载荷", "支承钉 / 支承垫", "目录件：补标了允许载荷、工作面更大的支承钉或支承垫；02040 目录没给，不编"),
    (r"压板.*没有一种够得着|没有压紧件的压紧高度够得着|库存压板够不着", "库存压板够不着", "压板",
     "自研族：按需要的高度、伸出量生成压板（已自动生成的记“要做”）"),
    (r"支承全部改成定位(支承)?板上的支承垫", "支承垫做在定位板上", "定位板",
     "不是库的事：一面两销本来就要做定位板，支承点又常和销孔挤在一处、站不下现成支承柱，支承垫顺带做在板上，不多一件（ADR-0260 S8）"),
    (r"^(?!.*支承全部改成).*(支承落不到支承点上|叠不到)", "支承高度叠不出来", "支承块 / 等高垫块 / 可调支承",
     "目录件或自研族：补能叠出所需高度的支承块、等高垫块规格，或可调支承（按缺的高度段补）"),
    (r"^(?!.*支承全部改成).*放不到螺孔正下方", "支承放不到螺孔正下方", "支承", "目录件：补底面带螺孔、能偏置安装的支承或转接板"),
    (r"定位销 L\S*.{0,12}要对上|放不下 \d+ 个落在孔距", "定位点落不到孔网上", "定位销 / 定位板", "自研族：按零件孔位做定位板（一面两销定位板族），或换基准"),
    (r"缺 拉紧|拉紧 F\d+ 的夹紧力|拉紧件的夹紧力没给", "拉紧件夹紧力没数", "液压拉缸", "目录件：选定拉缸型号（带额定拉力的目录系列）"),
    (r"主基准面不是零件最低的面", "主基准下面还有零件", "—", "不是库的事：引擎这一版不拼（要把定位抬高，待做）"),
    (r"能够到的元件柱都和零件干涉|拼不上|拼不出", "拼不出", "—", "看具体原因：多是零件形状挡住，换定位方案或补矮型元件"),
    (r"刀具扫掠区没查|刀具沿刀路扫过|刀具通道没查", "刀具扫掠没查", "—", "不是库的事：接问渠CAM 的刀路"),
    (r"缺摩擦系数或切削力工况|缺材料、接触刚度或切削力", "工况缺数", "—", "不是库的事：工序数据给切削力、材料"),
]
SKIP = re.compile(r"有限元没算|F\d+ 没算：缺材料、接触刚度|没有[算查]（前面的步骤没走到）|夹具没拼出来，装不装得上判不了|压紧没拼（夹紧部位用不了或没给）|拼出来的夹具没有压紧件|^用了示意值|^F3：安全系数 K =|压紧点离底板面|"
                  r"^F3：夹(得住|不住)")   # 不做有限元（Eddie 2026-12-14）；中间说明、F3 结论、前面没拼出来连带的不算缺口（原因另有一条）


DESIGNED = [(r"\.cs[hs]-", "clamp_strap"), (r"\.(r[br]|hb)-", "support_block"), (r"\.dbp-", "base_plate"), (r"\.(vbf?|hs)-", "v_block"), (r"\.(sd|pp)-", "spacer"), (r"\.sj[cv]-", "multi_clamp_block"), (r"^MADE-PIN-PLATE", "locating_plate"),
            (r"^MADE-DISC-PLATE", "locating_plate"), (r"^MADE-CENTER-PIN", "locating_pin_round"),
            (r"液压浮动辅助支承", "adjustable_support"), (r"液压拉缸", "hydraulic_pull_clamp")]


def _kind(cid: str, rc: dict) -> str | None:
    """清单里一件的元件族：目录件按元件数据的 element_kind，自研件、待选目录件按 id 的前缀"""
    if cid in rc:
        return (rc[cid]["params"].get("element_kind") or {}).get("value")
    return next((k for rx, k in DESIGNED if re.search(rx, cid)), None)


def _pieces(run: dict, rc: dict) -> list[tuple[str, str, int]]:
    """一个方案用的元件 (kind, id, 件数)：按清单（两条路——拼装、模板放件——都有）；孔系底板不算（每个方案一块）"""
    out = []
    for b in run.get("bom_lines") or []:
        k = _kind(b["id"], rc)
        if k and k != "base_plate":
            out.append((k, b["id"], int(b.get("count") or 1)))
    return out


def main() -> None:
    from tools.fixture_m1 import run_job as J
    _plates, rc = J.real_library()
    lib_models = Counter(c["params"]["element_kind"]["value"] for c in rc.values()
                         if "element_kind" in c.get("params", {}))
    cells: dict = defaultdict(lambda: {"pieces": 0, "parts": set()})
    made: dict = defaultdict(set)
    modes: dict = defaultdict(set)
    gaps: dict = defaultdict(lambda: {"parts": set(), "examples": []})
    for p in sorted(AUTO.glob("*_auto.json")):
        part = p.name[:-10]
        rec = json.loads(p.read_text(encoding="utf-8"))
        run = (rec.get("runs") or {}).get(LIB)
        if not run:
            continue
        mode = MODE.get((rec.get("skeleton") or {}).get("mode"), (rec.get("skeleton") or {}).get("mode") or "—")
        modes[mode].add(part)
        for kind, cid, n in _pieces(run, rc):
            cells[(mode, kind)]["pieces"] += n
            cells[(mode, kind)]["parts"].add(part)
            if cid not in rc:
                made[kind].add(re.sub(r"-[0-9a-f]{6,}$", "", cid))
        for v in (run.get("items") or {}).values():
            for st, msg in v["findings"]:
                if st not in ("fail", "unknown", "warn") or SKIP.search(msg):
                    continue
                hit = False
                for rx, name, fam, sug in GAPS:          # 一句里写了几个原因的，各类都记（同一零件同一类只记一次）
                    if re.search(rx, msg):
                        hit = True
                        g = gaps[name]
                        g.update(family=fam, suggestion=sug)
                        if part not in g["parts"] and len(g["examples"]) < 2:
                            g["examples"].append(f"{part}：{msg[:160]}")
                        g["parts"].add(part)
                if not hit and st in ("fail", "unknown"):     # 没归上类的判不了、不通过照列，不丢
                    g = gaps["未归类"]
                    g.update(family="—", suggestion="没归上类：要人看，必要时加一类")
                    if part not in g["parts"] and len(g["examples"]) < 6:
                        g["examples"].append(f"{part}：{msg[:160]}")
                    g["parts"].add(part)
    kinds = sorted({k for _, k in cells}, key=lambda k: -sum(v["pieces"] for (m, kk), v in cells.items() if kk == k))
    matrix = [{"mode": m, "parts": len(modes[m]),
               "cells": {KIND.get(k, k): {"pieces": cells[(m, k)]["pieces"], "parts": len(cells[(m, k)]["parts"])}
                         for k in kinds if (m, k) in cells}}
              for m in sorted(modes, key=lambda m: -len(modes[m]))]
    families = [{"family": KIND.get(k, k), "kind": k, "catalog_models": lib_models.get(k, 0), "designed_in_corpus": len(made.get(k, ())),
                 "used_pieces": sum(v["pieces"] for (m, kk), v in cells.items() if kk == k)} for k in kinds]
    order = {name: i for i, (_, name, _, _) in enumerate(GAPS)} | {"未归类": len(GAPS)}
    gap_list = [{"gap": n, "family": g["family"], "parts": sorted(g["parts"]), "count": len(g["parts"]),
                 "suggestion": g["suggestion"], "examples": g["examples"]}
                for n, g in sorted(gaps.items(), key=lambda kv: (order[kv[0]], -len(kv[1]["parts"])))]
    entries, lib = CI.load(), CI.in_library()
    for g in gap_list:
        g["catalog"] = CI.for_gap(g["gap"], entries, lib)
    out = {"format": "fixture-library-coverage/1", "library": LIB,
           "note": "ADR-0260 S6b：覆盖矩阵（方案族 × 元件族）和补库清单，从语料结果汇出；有限元、示意值说明不算缺口",
           "matrix": matrix, "families": families, "gaps": gap_list}
    (AUTO / "library_coverage.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for r in matrix:
        print(r["mode"], r["parts"], {k: v["pieces"] for k, v in r["cells"].items()})
    for f in families:
        print(f)
    for g in gap_list:
        print(g["count"], g["gap"], "→", g["suggestion"][:60], "；目录里：", [c["series"] for c in g["catalog"]["candidates"]])


if __name__ == "__main__":
    main()

"""AI 的几何准备建议（细则-F12 决定 7，提示词 fea-geom/1）：AI 读几何体检单和工程师原话，逐条说做不做、为什么、对结果有什么影响；
程序逐条核对，核对不过的不采用并说明原因；人在“几何准备”面板上确认后才写进算例。

- 体检单由 `analysis.fea.geomsurvey.survey` 生成（确定性）：每条带编号 G1、G2……，以及采纳时写进算例的那一段；
- AI 只能对体检单里的编号表态，不能自己写几何处理；凡影响“能不能用”的判断（真对称、真等厚、去掉的面有没有载荷、
  依赖的拆装配有没有采纳、互相冲突的处理）都由 `geomsurvey.apply` 核对；
- 没有表态的条目列为“漏项”，不替 AI 补，由人在面板上定；
- 不动起草的提示词 fea-draft/6（免得重录全部起草样例）。

LLM 客户端沿用 `ingest.llm_extract` / `assist.llm`（真实调用、录制、回放）；测试只用假客户端与录制回放。
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from pathlib import Path
from typing import Any

from analysis.fea import geomsurvey

PROMPT_VERSION = "fea-geom/1"
DEFAULT_MODEL = "claude-sonnet-5-5"
TOOL_NAME = "suggest_geometry_prep"
ROOT = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fea_geom"
SAMPLES = ROOT / "tests" / "fixtures" / "fea-geom" / "samples.json"
CHOICES = ("bonded", "contact")

SYSTEM_PROMPT = """你是机械工程师的助手。程序对要做有限元分析的几何做了体检，列出了能处理的地方（G1、G2……）。
请结合工程师的原话，对每一条说做不做、为什么、对结果有什么影响。你只提议，程序会逐条核对，工程师确认后才写进算例。

各类条目的处理与要点：
- assembly（一个 STEP 里几块实体）：采纳 = 拆成几个零件、各选材料。must_split 为真的不拆算不了；几块都贴合的，
  原话说是不同零件（装配、不同材料、要看零件之间的接触）就拆，说是一个整体（铸件、焊成一体）就不拆。
  看各块体积：比别的块小几个数量级的薄片、碎块多半是建模留下的，原话说的是一个零件时不拆。
- contact（两个零件贴合的面）：采纳时 choice 写 bonded（绑定，粘死）或 contact（接触，可分开、可滑动）。
  原话说焊接、粘接、过盈、螺栓拧紧当整体 → bonded；说可以转动、滑动、分开、只是靠着、要看接触压力 → contact；没说 → bonded。
  只按原话对这一对面说的定：不要自己推测零件会转动或滑动（例如轴装在孔里，原话没说能转就按 bonded）。
- gap（零件之间的小缝隙）：采纳 = 跨缝隙粘上（choice 同上）；原话说两件本来就不接触、要留着缝 → 不采纳。
- narrow_face（窄条面）：采纳 = 合并碎面，让网格好划；面上有载荷的程序已挡住。
- small_feature（小圆角、小孔）：采纳 = 只为划网格去掉。原话关心的应力恰好在这个特征上或旁边（例如“看孔边 / 圆角根部的应力”
  而它就是那个圆角）→ 不采纳；离关心处远 → 采纳。去掉的特征若落在最大应力附近，程序会把应力结论判为未知。
- thin_wall（等厚薄壁）：采纳 = 抽中面按壳算，网格少很多。原话要看整体变形、刚度、频率 → 可采纳；要看厚度方向的应力、
  焊缝、孔边、局部集中 → 不采纳。
- member（等截面直杆）：采纳 = 抽梁。原话要看整体挠度、内力 → 可采纳；要看局部应力、连接处 → 不采纳。
  同一零件 thin_wall 与 member 只能选一个，细长杆看整体优先 member。
  原话要看局部应力（焊缝、孔边、圆角、连接处、厚度方向）时，thin_wall 与 member 都写 false，这一条优先。
- symmetry（对称面，quarter 为真的是两个面、切四分之一）：采纳 = 切成一半 / 四分之一算。只有原话明确说载荷与支承
  也对称、并且是静力时才采纳；原话说只一侧受力、偏载、要算模态 / 屈曲，或没说载荷是否对称 → 不采纳。
  对称切割最多选一条，能切四分之一就选四分之一那条；本版不能与连接、抽中面、抽梁同时采纳。
- overlap、或写了 blocked（挡住的原因）的条目：apply 写 false，在 reason 里说要怎么办。

规则：
1. 体检单里每一条都要表态一次（item 写编号，apply 写 true / false），不要写体检单里没有的编号。
2. 有 needs 的条目，要先采纳它依赖的那条（拆装配）；依赖的那条不采纳，这条也写 false。
3. reason 一两句，说依据（引用原话里的词）；effect 一句，说对结果的影响（网格、计算量、哪些结果不能看）。
4. 不要编数：只用体检单里的数和原话里的数。"""

TOOL_INSTRUCTION = "\n必须调用一次工具 {name} 提交建议。"
LANG_NOTE = {"zh": "", "en": "\nreason 与 effect 用英文写。"}

TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "string", "description": "体检单编号，如 G3"},
                    "apply": {"type": "boolean"},
                    "choice": {"type": "string", "enum": list(CHOICES), "description": "contact、gap 采纳时：bonded 或 contact"},
                    "reason": {"type": "string"},
                    "effect": {"type": "string"},
                },
                "required": ["item", "apply", "reason"],
            },
        },
    },
    "required": ["suggestions"],
}

KIND_ZH = {"overlap": "重叠", "assembly": "拆装配", "contact": "候选连接（贴合）", "gap": "缝隙", "narrow_face": "窄条面",
           "small_feature": "小特征", "thin_wall": "等厚薄壁（可抽中面）", "member": "等截面直杆（可抽梁）", "symmetry": "对称面"}
REPAIR_NOTE = ("\n\n——\n你上一次提交的建议（JSON）：\n{prev}\n\n程序核对时退回了下面几条（理由附后）：\n{why}\n\n"
               "请改正后重新提交全部建议。")


def _num(x: float) -> str:
    return f"{float(x):.6g}"


def item_text(it: dict) -> str:
    """体检单一条 → 给 AI 看的一行（数都来自体检单）"""
    d = it["detail"]
    k = it["kind"]
    if k == "overlap":
        s = f"重叠 {_num(d['volume_mm3'])} mm³（" + ("实体 " + "、".join(map(str, d["solids"])) if "solids" in d
                                                    else "零件 " + "、".join(d["bodies"])) + "）"
    elif k == "assembly":
        vols = "、".join(f"{i} {_num(v)}" for i, v in zip(d["new_ids"], d.get("volumes_mm3") or [], strict=False))
        s = (f"STEP 里有 {d['solids']} 块实体，按贴合分成 {d['groups']} 组（组与组之间不相连）；拆成 {'、'.join(d['new_ids'])}"
             + (f"（体积 mm³：{vols}）" if vols else "") + f"；must_split={'true' if d['must_split'] else 'false'}")
    elif k in ("contact", "gap"):
        s = (f"零件 {d['a']['body']} 面 {d['a']['faces'][0]} 与零件 {d['b']['body']} 面 {d['b']['faces'][0]}"
             f"（{'平面' if d['surface'] == 'plane' else '同轴圆柱面'}）相距 {_num(d['distance_mm'])} mm，重合比例 {_num(d['overlap_share'])}")
    elif k == "narrow_face":
        s = (f"{len(d['faces'])} 个窄条面（面 {'、'.join(map(str, d['faces']))}），最窄 {_num(d['width_min_mm'])} mm"
             f"（单元尺寸 {_num(d['mesh_size_mm'])} mm）" + (f"；其中面 {'、'.join(map(str, d['loaded_faces']))} 上有载荷" if d["loaded_faces"] else ""))
    elif k == "small_feature":
        size = f"半径 {_num(d['radius_mm'])} mm" if "radius_mm" in d else f"平均宽 {_num(d['width_mm'])} mm"
        s = f"面 {d['face']}：{'小孔' if d['what'] == 'hole' else '圆角'}，{size}（单元尺寸 {_num(d['mesh_size_mm'])} mm）"
    elif k == "thin_wall":
        s = f"壁厚 {_num(d['thickness_mm'])} mm"
    elif k == "member":
        sec = d["section"]
        dims = "、".join(f"{kk} {_num(v)}" for kk, v in sec.items() if kk.endswith("_mm"))
        s = f"截面 {sec['shape']}（{dims}），长 {_num(d['length_mm'])} mm"
    elif k == "symmetry":
        pls = d.get("planes") or [d["plane"]]
        s = "；".join(f"过 {[_num(v) for v in p['point_mm']]}、法向 {[_num(v) for v in p['normal']]}" for p in pls)
        s = ("quarter=true，两个面：" if d.get("quarter") else "一个面：") + s
    else:
        s = json.dumps(d, ensure_ascii=False, sort_keys=True)
    where = f"，位置 {[_num(v) for v in it['where_mm']]}" if it.get("where_mm") else ""
    extra = ""
    if it.get("needs"):
        extra += f"；needs={','.join(it['needs'])}"
    if it.get("blocked"):
        extra += f"；blocked：{it['blocked']}"
    return f"{it['id']} {k}（{KIND_ZH.get(k, k)}）零件 {it['body']}：{s}{where}{extra}"


def build_request(statement: str, survey: dict, *, model: str = DEFAULT_MODEL, lang: str = "zh") -> dict:
    lines = "\n".join(item_text(x) for x in survey["items"]) or "（体检单是空的：几何没有要处理的地方）"
    user = f"工程师原话：\n{(statement or '（没有原话）').strip()}\n\n几何体检单：\n{lines}"
    return {"model": model, "prompt_version": PROMPT_VERSION,
            "system": SYSTEM_PROMPT + LANG_NOTE.get(lang, "") + TOOL_INSTRUCTION.format(name=TOOL_NAME), "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交几何准备建议", "input_schema": TOOL_SCHEMA}}


class FakeClient:
    """测试用：返回给定的工具输入（模拟 LLM，不是录制）"""

    def __init__(self, tool_input: dict):
        self.tool_input = tool_input

    def complete(self, request: dict) -> dict:
        return {"id": "fake", "tool_input": copy.deepcopy(self.tool_input), "simulated": True}


def default_choice(survey: dict) -> dict[str, Any]:
    """没有 AI 时面板的缺省勾选（程序规则，不看原话）：必须拆的装配拆开、贴合面与缝隙绑定、窄条面合并、没挡住的小特征去掉；
    抽中面、抽梁、对称切割要看工程师想看什么，缺省不勾"""
    out: dict[str, Any] = {}
    split = set()
    for it in survey["items"]:
        if it["blocked"] or it["action"] is None:
            continue
        if it["kind"] == "assembly":
            out[it["id"]] = True
            split.add(it["id"])
    for it in survey["items"]:
        if it["blocked"] or it["action"] is None or it["kind"] == "assembly":
            continue
        if any(n not in split for n in it.get("needs") or []):
            continue
        if it["kind"] in ("contact", "gap"):
            out[it["id"]] = "bonded"
        elif it["kind"] in ("narrow_face", "small_feature"):
            out[it["id"]] = True
    return out


def verify(tool_input: Any, survey: dict, study: dict | None = None, *, response_id: str = "", model: str = "") -> dict:
    """逐条核对 AI 的建议（纯函数，不联网）。返回 {chosen, suggestions, rejected, missed, study?, note}。
    rejected 每条带 fixable：写错的（编号不存在、重复、choice 不对、依赖没采纳、冲突）可以带理由让 AI 改一次"""
    by = {x["id"]: x for x in survey["items"]}
    rows = (tool_input or {}).get("suggestions") if isinstance(tool_input, dict) else None
    rejected: list[dict] = []
    if not isinstance(rows, list):
        rows = []
        rejected.append({"item": None, "reason": "没有 suggestions 列表", "fixable": True})
    seen: dict[str, dict] = {}
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("item"), str) or not isinstance(r.get("apply"), bool):
            rejected.append({"item": None, "reason": f"写法不对：{json.dumps(r, ensure_ascii=False)[:120]}", "fixable": True})
            continue
        k = r["item"]
        if k not in by:
            rejected.append({"item": k, "reason": "体检单里没有这一条", "fixable": True})
            continue
        if k in seen:
            rejected.append({"item": k, "reason": "同一条表态了两次", "fixable": True})
            continue
        it = by[k]
        if r["apply"] and it["kind"] in ("contact", "gap") and r.get("choice") not in CHOICES:
            rejected.append({"item": k, "reason": "采纳连接要写 choice：bonded 或 contact", "fixable": True})
            continue
        if r["apply"] and (it["blocked"] or it["action"] is None):
            rejected.append({"item": k, "reason": f"这一条不能采纳：{it['blocked'] or '没有可做的处理'}", "fixable": True})
            continue
        seen[k] = r
    chosen = {k: (r.get("choice") if by[k]["kind"] in ("contact", "gap") else True) for k, r in seen.items() if r["apply"]}
    base = study or {"format": "fea-study/1", "bodies": [], "supports": [], "steps": []}
    new, refused = geomsurvey.apply(base, survey, chosen)
    for msg in refused:
        k = msg.split("：", 1)[0]
        rejected.append({"item": k, "reason": msg.split("：", 1)[1] if "：" in msg else msg, "fixable": True})
        chosen.pop(k, None)
    adopted = [{"item": k, "apply": seen[k]["apply"], **({"choice": chosen[k]} if isinstance(chosen.get(k), str) else {}),
                "reason": str(seen[k].get("reason") or ""), "effect": str(seen[k].get("effect") or "")}
               for k in seen if k not in {r["item"] for r in rejected}]
    missed = [x["id"] for x in survey["items"] if x["id"] not in seen]
    out = {"chosen": chosen, "suggestions": adopted, "rejected": rejected, "missed": missed,
           "note": f"AI 几何准备建议（提示词 {PROMPT_VERSION}，模型 {model or '未记录'}，响应 {response_id or '未记录'}）；"
                   "程序逐条核对，工程师确认后才写进算例"}
    if study is not None:
        out["study"] = new
    return out


def repair_request(request: dict, prev: Any, rejected: list[dict]) -> dict:
    why = "\n".join(f"- {r['item'] or '整体'}：{r['reason']}" for r in rejected)
    return {**request, "user": request["user"] + REPAIR_NOTE.format(prev=json.dumps(prev, ensure_ascii=False, sort_keys=True), why=why)}


def suggest(statement: str, survey: dict, client, *, study: dict | None = None, model: str = DEFAULT_MODEL, lang: str = "zh") -> dict:
    """一次建议：请求、核对；有写错的带理由让 AI 改一次，第二次还不过照旧退回"""
    t0 = time.perf_counter()
    request = build_request(statement, survey, model=model, lang=lang)
    resp = client.complete(request)
    model = resp.get("model") or model
    out = verify(resp.get("tool_input"), survey, study, response_id=resp.get("id", ""), model=model)
    first = {"chosen": out["chosen"], "rejected": out["rejected"], "missed": out["missed"]}
    fixable = [r for r in out["rejected"] if r.get("fixable")] + [{"item": m, "reason": "没有表态"} for m in out["missed"]]
    repair = None
    if fixable:
        resp2 = client.complete(repair_request(request, resp.get("tool_input"), fixable))
        model = resp2.get("model") or model
        out = verify(resp2.get("tool_input"), survey, study, response_id=resp2.get("id", ""), model=model)
        repair = {"first_rejected": fixable, "first_response_id": resp.get("id", ""), "response_id": resp2.get("id", "")}
        out["note"] += f"；第一次有 {len(fixable)} 条写错或漏表态，带理由让 AI 改过一次"
        resp = {**resp2, "simulated": resp.get("simulated") or resp2.get("simulated")}
    out["first"] = first
    out["repair"] = repair
    out["simulated"] = bool(resp.get("simulated"))
    out["provider"] = resp.get("provider") or ("claude" if str(model).startswith("claude") else None)
    out["elapsed_s"] = round(time.perf_counter() - t0, 2)
    return out


# ---------------------------------------------------------------- 评测


def _factor(survey: dict, chosen: dict) -> int:
    by = {x["id"]: x for x in survey["items"]}
    for k in chosen:
        if by[k]["kind"] == "symmetry":
            return 4 if by[k]["detail"].get("quarter") else 2
    return 1


def score(result: dict, survey: dict, answer: dict) -> dict:
    """与人工标注比。answer：{"items": {编号: true | false | "bonded" | "contact"}, "symmetry": 1 | 2 | 4（可缺）}。
    标注里没写的条目两可、不计分；对称切割按切成几分之一计一项（哪几个面都行）。errors = 判错的项 + 漏表态的项"""
    ch = result["chosen"]
    by = {x["id"]: x for x in survey["items"]}
    wrong, missing, right = [], [], 0
    decided = {r["item"] for r in result["suggestions"]} | set(ch)
    for k, want in (answer.get("items") or {}).items():
        if by[k]["kind"] == "symmetry":
            continue
        if k not in decided:
            missing.append(k)
            continue
        got = ch.get(k, False)
        if (want is False and got) or (want is True and got is not True and not isinstance(got, str)) or \
                (isinstance(want, str) and got != want):
            wrong.append(k)
        else:
            right += 1
    n = len([k for k in answer.get("items") or {} if by[k]["kind"] != "symmetry"])
    if "symmetry" in answer:
        n += 1
        if _factor(survey, ch) == answer["symmetry"]:
            right += 1
        else:
            wrong.append("symmetry")
    return {"expected": n, "right": right, "wrong": wrong, "missing": missing, "errors": len(wrong) + len(missing)}


def evaluate(client, samples_path: Path = SAMPLES, *, model: str | None = None) -> dict:
    """跑全部样例打分。门槛与起草相同：错误率单侧 95 % 上界 ≤ 10 %、没有漏项"""
    from assist.fea_draft import upper_bound

    model = model or getattr(client, "model", None) or DEFAULT_MODEL
    samples = json.loads(samples_path.read_text(encoding="utf-8"))["samples"]
    rows = []
    for s in samples:
        r = suggest(s["statement"], s["survey"], client, model=model)
        sc = score(r, s["survey"], s["answer"])
        sc1 = sc
        if r.get("repair"):                              # 第一次就对的（不算改过一次）
            ids = [x["id"] for x in s["survey"]["items"]]
            f = r["first"]
            sc1 = score({"chosen": f["chosen"], "suggestions": [{"item": k} for k in ids if k not in f["missed"]]}, s["survey"], s["answer"])
        rows.append({"id": s["id"], "holdout": bool(s.get("holdout")), **sc, "first_errors": sc1["errors"], "repaired": bool(r.get("repair")),
                     "rejected": len(r["rejected"]), "elapsed_s": r["elapsed_s"], "simulated": r["simulated"]})
    n = sum(x["expected"] for x in rows) or 1
    errors = sum(x["errors"] for x in rows)
    ub = upper_bound(errors, n)
    first = sum(x["first_errors"] for x in rows)
    held = [x for x in rows if x["holdout"]]          # 改过提示词之后才写的样例（没拿来调提示词）：单列，只报告
    h_n, h_err = sum(x["expected"] for x in held), sum(x["errors"] for x in held)
    return {"samples": rows, "n_samples": len(rows), "items": n, "errors": errors, "error_rate": errors / n,
            "error_upper_95": ub, "first_pass": {"errors": first, "error_upper_95": upper_bound(first, n),
                                                 "repaired": sum(x["repaired"] for x in rows)},
            "holdout": {"samples": len(held), "items": h_n, "errors": h_err,
                        "error_upper_95": upper_bound(h_err, h_n) if held else None},
            "passed": ub <= 0.10 and all(not x["missing"] for x in rows)}


# ---------------------------------------------------------------- 命令行


def _client(args):
    from ingest.llm_extract import RecordedClient

    if args.record is not None or args.live:
        from assist.llm import GatewayClient

        return GatewayClient(args.provider or "claude", record_dir=args.record)
    c = RecordedClient(args.replay or RECORDINGS_DIR)
    from assist.fea_draft import provider_model

    c.model = provider_model(args.provider)
    return c


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fea_geom", description="AI 几何准备建议（细则-F12，fea-geom/1）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("eval", help="在样例上打分")
    mode = e.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path, default=None)
    mode.add_argument("--record", type=Path, nargs="?", const=RECORDINGS_DIR, default=None)
    mode.add_argument("--live", action="store_true")
    e.add_argument("--provider", choices=("claude", "deepseek"), default=None)
    a = ap.parse_args(argv)
    client = _client(a)
    r = evaluate(client, model=getattr(client, "model", None))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0 if r["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

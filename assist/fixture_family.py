"""AI 给新零件归族、选方案模板（ADR-0260 S6c 第 1 件）：程序先把零件算成“卡片”，AI 读卡片从现有方案族模板里挑一个
（也可说都不合适），写理由和风险；程序核这个模板的定位方式在零件可用的定位方式里，不在就把原因交回 AI 改一次。
AI 只提议，判定全在程序；模板拼不拼得出、夹不夹得住照旧由自动出方案（tools/fixture_m1/auto_plan）算。

验收（“留一”）：语料 20 个零件逐个问，卡片里只放别的零件（不含它自己），零件名换成代号、去掉装夹码里的大类结论
（“→ 箱体”这种），看 AI 第一次挑的模板与确定性流程（装夹码大类 → 模板）一样的比例，和“最相似零件的模板”这个基线比。

模型走现有网关（assist/llm.py）：国内部署用已备案模型（DeepSeek），国外用 Claude。测试只回放录制；真实运行用手动工作流
fixture-ai-eval.yml（task = family），录制推到新分支。

命令：python -m assist.fixture_family --all [--record --provider deepseek] [-o result.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

PROMPT_VERSION = "fixture-family/1"
DEFAULT_MODEL = "claude-sonnet-5-5"
ROOT = Path(__file__).resolve().parents[1]
AUTO = ROOT / "examples" / "fixtures" / "auto"
RULES = ROOT / "schema" / "rules" / "scheme-families.json"
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fixture_family"
NEAREST = 5
MODE = {"plane+2holes": "一面两销", "3-2-1": "3-2-1（底面三点、侧面两点、端面一点）", "hole+face": "孔加端面",
        "short-cylinder+face": "短圆柱加端面", "v-block": "V 形块"}

SYSTEM = ("你是机床夹具设计工程师。给你一个零件的“卡片”：外形和拓扑的统计、程序算出的可用定位方式、和库里最相似的几个零件"
          "（它们用的方案族模板、跑没跑通），以及方案族模板表。请从模板表里挑一个最适合这个零件的模板，写理由和风险；"
          "都不合适就选 none 并说明要什么样的新模板。只能挑模板表里的 id；模板的定位方式必须在零件的可用定位方式里。"
          "你的选择只是提议，能不能用由程序拼装、校核决定。")
TOOL = {"name": "propose_template", "description": "提交一个方案族模板的选择",
        "input_schema": {"type": "object", "properties": {
            "template": {"type": "string", "description": "模板表里的 id，或 none"},
            "reasons": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 5,
                        "description": "为什么选它（引用卡片里的事实）"},
            "risks": {"type": "array", "items": {"type": "string"}, "maxItems": 5, "description": "这样定位、压紧要注意什么"},
            "new_template": {"type": "string", "description": "选 none 时：要什么样的新模板"}},
            "required": ["template", "reasons"]}}


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def templates() -> list[dict]:
    return _read(RULES)["entries"]


def truth(part: str) -> str | None:
    """确定性流程给这个零件的模板：装夹码大类对应的模板（模板表的 classes）"""
    cls = _read(AUTO / f"{part}_auto.json")["code"]["shape_class"]
    return next((t["id"] for t in templates() if cls in t.get("classes", [])), None)


def _strip_class(text: str) -> str:
    """装夹码理由里去掉结论（“→ 箱体”）：留一验收不给答案"""
    return re.sub(r"\s*→.*$", "", text)


def card(part: str, fam: Mapping | None = None) -> dict:
    """零件卡片（不含零件名、大类结论；最相似的零件只从别的零件里取）"""
    fam = fam or _read(AUTO / "part_families.json")
    rec = _read(AUTO / f"{part}_auto.json")
    g = _read(ROOT / rec["geometry"])
    names = fam["names"]
    i = names.index(part)
    sims = sorted(((fam["similarity"][i][j], n) for j, n in enumerate(names) if n != part), reverse=True)[:NEAREST]
    near = []
    for s, n in sims:
        r = _read(AUTO / f"{n}_auto.json")
        hold = ((r.get("runs") or {}).get("real") or {}).get("items", {}).get("夹得住", {})
        near.append({"similarity": round(s, 3), "template": truth(n), "mode": (r.get("skeleton") or {}).get("mode"),
                     "assembled": ((r.get("runs") or {}).get("real") or {}).get("items", {}).get("装得上", {}).get("status"),
                     "hold": hold.get("label")})
    faces: dict[str, int] = {}
    for f in g["faces"]:
        faces[f["surface"]] = faces.get(f["surface"], 0) + 1
    edges: dict[str, int] = {}
    for e in g.get("edges", []):
        edges[e["kind"]] = edges.get(e["kind"], 0) + 1
    lo, hi = g["bbox_mm"]
    code = rec["code"]
    return {"part": part, "bbox_mm": [round(hi[k] - lo[k], 1) for k in range(3)], "faces": faces, "edges": edges,
            "shape": [_strip_class(w) for w in code.get("why", [])], "modes": list(code.get("modes", [])),
            "opposite_pairs": code.get("opposite_pairs"), "nearest": near}


def _card_text(c: Mapping) -> str:
    near = "\n".join(f"  - 相似度 {n['similarity']}：模板 {n['template']}（{MODE.get(n['mode'], n['mode'])}），"
                     f"装得上 {n['assembled'] or '—'}，夹得住 {n['hold'] or '—'}" for n in c["nearest"])
    return (f"外包尺寸（mm）：{' × '.join(f'{v:g}' for v in c['bbox_mm'])}\n"
            f"面：{json.dumps(c['faces'], ensure_ascii=False)}；边（凹 concave、凸 convex、相切 smooth）：{json.dumps(c['edges'], ensure_ascii=False)}\n"
            f"外形判据：{'；'.join(c['shape'])}\n"
            f"可用定位方式：{'、'.join(MODE.get(m, m) for m in c['modes'])}；对夹方向 {c['opposite_pairs']}\n"
            f"拓扑指纹最相似的 {len(c['nearest'])} 个零件：\n{near}")


def _templates_text() -> str:
    return "\n".join(f"- {t['id']}：{t['name']}；定位方式 {MODE.get(t['mode'], t['mode'])}；{t.get('note', '')}" for t in templates())


def request(c: Mapping, history: list[dict], *, model: str = DEFAULT_MODEL) -> dict:
    user = f"零件卡片：\n{_card_text(c)}\n\n方案族模板表：\n{_templates_text()}"
    for k, h in enumerate(history, 1):
        user += f"\n\n第 {k} 轮你选了 {h['template']}。程序核对：{h['feedback']}\n请改一次。"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM, "user": user, "tool": TOOL}


def verify(tool_input: Mapping, c: Mapping) -> tuple[bool, str]:
    """程序核对 AI 的选择：模板在表里、它的定位方式在零件的可用定位方式里；none 也算一个合法回答（交人建新模板）"""
    t = (tool_input or {}).get("template")
    if t == "none":
        return True, "选 none：交人看要不要建新模板"
    tm = next((x for x in templates() if x["id"] == t), None)
    if tm is None:
        return False, f"模板 {t!r} 不在模板表里"
    if tm["mode"] not in c["modes"]:
        return False, f"模板 {t} 的定位方式“{MODE.get(tm['mode'], tm['mode'])}”不在这个零件的可用定位方式里（{'、'.join(MODE.get(m, m) for m in c['modes'])}）"
    return True, "模板在表里，定位方式可用"


def baseline(c: Mapping) -> str | None:
    """基线：最相似零件里第一个模板的定位方式可用的那个零件的模板"""
    modes = {t["id"]: t["mode"] for t in templates()}
    return next((n["template"] for n in c["nearest"] if n["template"] and modes.get(n["template"]) in c["modes"]), None)


def propose(part: str, client, *, model: str = DEFAULT_MODEL, fam: Mapping | None = None) -> dict:
    """问一次，核不过把原因交回改一次。返回每轮的选择、核对、理由，和确定性答案、基线"""
    c = card(part, fam)
    rounds, history = [], []
    for _ in range(2):
        r = client.complete(request(c, history, model=model))
        ti = r.get("tool_input") or {}
        ok, why = verify(ti, c)
        rounds.append({"provider": r.get("provider"), "model": r.get("model"), "template": ti.get("template"),
                       "reasons": ti.get("reasons", []), "risks": ti.get("risks", []), "new_template": ti.get("new_template"),
                       "verified": ok, "feedback": why})
        if ok:
            break
        history.append({"template": ti.get("template"), "feedback": why})
    want = truth(part)
    return {"part": part, "truth": want, "baseline": baseline(c), "rounds": rounds,
            "first": rounds[0]["template"], "final": rounds[-1]["template"] if rounds[-1]["verified"] else None,
            "first_ok": rounds[0]["template"] == want, "final_ok": rounds[-1]["verified"] and rounds[-1]["template"] == want,
            "baseline_ok": baseline(c) == want}


def score(results: list[dict]) -> dict:
    n = len(results)
    k = lambda key: sum(1 for r in results if r.get(key))
    return {"parts": n, "ai_first": k("first_ok"), "ai_after_revision": k("final_ok"), "baseline": k("baseline_ok")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fixture_family", description="AI 给零件归族、选方案模板（ADR-0260 S6c）")
    ap.add_argument("part", nargs="?")
    ap.add_argument("--all", action="store_true", help="语料 20 个零件逐个留一")
    ap.add_argument("-o", "--out", type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--record", action="store_true")
    ap.add_argument("--provider", choices=("claude", "deepseek"))
    ap.add_argument("--model", help="回放时请求里写的模型名（录制按请求哈希存；默认 Claude 的）")
    a = ap.parse_args(argv)
    if a.record:
        from assist.llm import GatewayClient

        client = GatewayClient(a.provider, record_dir=RECORDINGS_DIR)
        model = client.model
    else:
        from ingest.llm_extract import RecordedClient

        client, model = RecordedClient(Path(a.replay or RECORDINGS_DIR)), a.model or DEFAULT_MODEL
    fam = _read(AUTO / "part_families.json")
    parts = fam["names"] if a.all else [a.part]
    if not all(parts):
        ap.error("给一个零件名（如 wqls_l），或用 --all")
    results = []
    for p in parts:
        try:
            r = propose(p, client, model=model, fam=fam)
        except Exception as exc:  # noqa: BLE001  网关出错、回答被截断、模型没调工具：这个零件记为没答，接着做下一个
            r = {"part": p, "truth": truth(p), "error": str(exc)[:300]}
        results.append(r)
        print(f"{p}: 应为 {r.get('truth')}；AI 第一次 {r.get('first')}，改后 {r.get('final')}；基线 {r.get('baseline')}"
              + (f"；出错 {r['error']}" if "error" in r else ""), file=sys.stderr)
    s = score(results)
    print(f"留一 {s['parts']} 个零件：AI 第一次选对 {s['ai_first']}，改一次后 {s['ai_after_revision']}；最相似零件基线 {s['baseline']}",
          file=sys.stderr)
    if a.out:
        a.out.write_text(json.dumps({"score": s, "results": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0 if s["ai_after_revision"] >= s["baseline"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

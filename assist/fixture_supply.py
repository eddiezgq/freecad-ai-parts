"""AI 给补库清单出补件建议（ADR-0260 S6c 第 3 件）：补库清单（examples/fixtures/auto/library_coverage.json）里每一类
元件库的缺口，AI 从程序列出的选项里挑——库里已有的目录系列（诺瑞勒 2022 目录，条款已核）补规格、按某个自研元件族生成、
“目录里有、库里没录”的系列（厂商目录系列总表 data/catalog_index/，S7）、
或“目录里另找系列”（总表里也没有合适的，交人查；AI 不许自己报型号）——写理由和要补什么。

程序核对（纯函数）：选的选项要在列表里、元件种类要对得上这类缺口；“要补什么”里不许出现缺口原文和所选选项
里都没有的数字（型号、尺寸一律不许 AI 编）。核不过整篇改一次。AI 的建议只是提议：录入照旧对照目录原页逐行核、来源 terms_checked 才入库。

模型走现有网关（assist/llm.py）：国内部署用已备案模型（DeepSeek），国外用 Claude。测试只回放录制；真实运行用手动工作流
fixture-ai-eval.yml（task = supply），录制推到新分支。

命令：python -m assist.fixture_supply [--record --provider deepseek] [-o result.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path

from ingest import catalog_index as CI

PROMPT_VERSION = "fixture-supply/2"
DEFAULT_MODEL = "claude-sonnet-5-5"
ROOT = Path(__file__).resolve().parents[1]
COVERAGE = ROOT / "examples" / "fixtures" / "auto" / "library_coverage.json"
FAMILIES = ROOT / "schema" / "rules" / "fixture-families.json"
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fixture_supply"
KIND = {"clamp_strap": "压板", "rest_pad": "支承钉", "support_block": "支承块 / 等高垫块", "stop": "挡块", "side_clamp": "侧压器",
        "locating_pin_round": "圆柱定位销", "locating_pin_diamond": "菱形销", "v_block": "V 形块", "locating_plate": "定位板",
        "adjustable_support": "可调支承", "hydraulic_pull_clamp": "液压拉缸", "stud": "螺柱、螺钉"}
GAP_KINDS = {"侧推件不能用": {"side_clamp", "stop"}, "拧紧力矩工况只有文字": {"clamp_strap", "stud"},
             "压板太高，螺钉、螺柱不够长": {"stud", "clamp_strap"}, "库存压板够不着": {"clamp_strap"},
             "支承高度叠不出来": {"support_block", "rest_pad", "adjustable_support"}, "支承放不到螺孔正下方": {"support_block", "rest_pad", "adjustable_support"},
             "定位点落不到孔网上": {"locating_plate", "locating_pin_round", "locating_pin_diamond"},
             "拉紧件夹紧力没数": {"hydraulic_pull_clamp"}, "拼不出": set(KIND)}
SKIP = re.compile(r"不是库的事|没归上类")

SYSTEM = ("你是夹具元件库的管理员。给你补库清单里的一类缺口（哪些零件、原话），和一张补件选项表（库里已有的目录系列、"
          "目录里有但库里没录的系列、能按公式生成的自研元件族、“目录里另找系列”交人查）。请挑一到两个选项，写理由和要补什么。目录里有现成、能直接装上孔系底板、参数标得全的，优先于自研；规则：只能挑表里的选项 id；"
          "不许自己报型号、尺寸或任何缺口原话和所选选项里没有的数字；都不合适才选“目录里另找系列”并说清要找什么样的元件。")
TOOL = {"name": "propose_supply", "description": "提交这一类缺口的补件建议",
        "input_schema": {"type": "object", "properties": {
            "choices": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 2, "description": "选项 id"},
            "reasons": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4},
            "what_to_add": {"type": "string", "description": "要补什么（规格范围用缺口原话里的数，没有就用文字说）"}},
            "required": ["choices", "reasons", "what_to_add"]}}


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def options(rc: Mapping | None = None) -> list[dict]:
    """补件选项：库里已有的目录系列（按元件种类和型号前五位归并）、自研元件族、每种元件“目录里另找系列”"""
    if rc is None:                                        # 直接读元件库文件（同 run_job.real_library；不引引擎，工作流里没装 numpy）
        rc = {}
        for f in sorted((ROOT / "data" / "library" / "fixture_element").glob("*.json")):
            d = _read(f)
            rc[d["id"]] = d
    ser: dict = defaultdict(list)
    for c in rc.values():
        k = (c["params"].get("element_kind") or {}).get("value")
        m = re.match(r"(\d{5})", c.get("model", ""))
        if k in KIND and m:
            ser[(k, m[1])].append(c["model"])
    dup = {s for (_k, s) in ser if sum(1 for (_x, t) in ser if t == s) > 1}
    out = [{"id": f"catalog:{s}" + (f"/{k}" if s in dup else ""), "kind": k, "text": f"诺瑞勒 2022 目录系列 {s}（{KIND[k]}，库里已录 {len(v)} 种规格）：补这个系列的其他规格"}
           for (k, s), v in sorted(ser.items())]
    for f in _read(FAMILIES)["families"]:
        k = f.get("kind")
        if k in KIND:
            out.append({"id": f"family:{f['id']}", "kind": k, "text": f"自研元件族 {f['id']}（{KIND[k]}）：按族公式生成，要加工"})
    out += [{"id": f"find:{k}", "kind": k, "text": f"目录里另找系列（{v}）：交人查已核条款的厂商目录"} for k, v in KIND.items()]
    return out


def for_gap(gap: Mapping, opts: list[dict]) -> list[dict]:
    """这类缺口的选项表：通用选项加上总表里能补它、库里没录的系列（种类归到这类缺口要的元件里，同种类优先）"""
    kinds = GAP_KINDS.get(gap["gap"], set(KIND))
    alias = {"wedge_clamp": "side_clamp", "spacer": "support_block" if "support_block" in kinds else "clamp_strap"}
    out = list(opts)
    for c in (gap.get("catalog") or {}).get("candidates", []):
        if not c["in_library"]:
            k = alias.get(c["element_kind"], c["element_kind"])
            out.append({"id": f"index:{c['series']}", "kind": k if k in kinds else min(kinds), "text": CI.describe(c)})
    return out


def request(gap: Mapping, opts: list[dict], history: list[dict], *, model: str = DEFAULT_MODEL) -> dict:
    ex = "\n".join(f"- {e}" for e in gap.get("examples", []))
    table = "\n".join(f"- {o['id']}：{o['text']}" for o in opts)
    user = (f"缺口：{gap['gap']}（{gap['count']} 个零件；涉及元件：{gap['family']}）\n原话举例：\n{ex}\n"
            f"程序给的初步建议：{gap['suggestion']}\n\n补件选项表：\n{table}")
    for k, h in enumerate(history, 1):
        user += f"\n\n第 {k} 稿被退回：\n" + "\n".join(f"- {x}" for x in h["bad"]) + "\n请改一次。"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM, "user": user, "tool": TOOL}


def verify(tool_input: Mapping, gap: Mapping, opts: list[dict]) -> list[str]:
    """退回的原因（空 = 通过）"""
    bad, by = [], {o["id"]: o for o in opts}
    kinds = GAP_KINDS.get(gap["gap"], set(KIND))
    for c in (tool_input or {}).get("choices") or []:
        if c not in by:
            bad.append(f"选项 {c!r} 不在表里")
        elif by[c]["kind"] not in kinds:
            bad.append(f"选项 {c} 是{KIND[by[c]['kind']]}，与这类缺口要的元件（{'、'.join(KIND[k] for k in sorted(kinds))}）对不上")
    if not (tool_input or {}).get("choices"):
        bad.append("没有挑选项")
    src = " ".join([*gap.get("examples", []), gap.get("gap", ""), *(by[c]["text"] for c in (tool_input or {}).get("choices") or [] if c in by)])
    for n in re.findall(r"\d+(?:\.\d+)?", (tool_input or {}).get("what_to_add", "")):
        if not re.search(rf"(?<![\d.]){re.escape(n)}(?![\d.])", src):
            bad.append(f"“要补什么”里写了缺口原话和所选选项里都没有的数 {n}（型号、尺寸不许编）")
            break
    return bad


def propose(gap: Mapping, client, opts: list[dict], *, model: str = DEFAULT_MODEL) -> dict:
    opts = for_gap(gap, opts)
    rounds, history = [], []
    for _ in range(2):
        r = client.complete(request(gap, opts, history, model=model))
        ti = r.get("tool_input") or {}
        bad = verify(ti, gap, opts)
        rounds.append({"provider": r.get("provider"), "model": r.get("model"), **{k: ti.get(k) for k in ("choices", "reasons", "what_to_add")},
                       "bad": bad})
        if not bad:
            break
        history.append({"bad": bad})
    last = rounds[-1]
    return {"gap": gap["gap"], "accepted": not last["bad"], "rounds": rounds,
            "advice": None if last["bad"] else {k: last[k] for k in ("choices", "reasons", "what_to_add")}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fixture_supply", description="AI 给补库清单出补件建议（ADR-0260 S6c）")
    ap.add_argument("-o", "--out", type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--record", action="store_true")
    ap.add_argument("--provider", choices=("claude", "deepseek"))
    ap.add_argument("--model", help="回放时请求里写的模型名（默认 Claude 的）")
    a = ap.parse_args(argv)
    if a.record:
        from assist.llm import GatewayClient

        client = GatewayClient(a.provider, record_dir=RECORDINGS_DIR)
        model = client.model
    else:
        from ingest.llm_extract import RecordedClient

        client, model = RecordedClient(Path(a.replay or RECORDINGS_DIR)), a.model or DEFAULT_MODEL
    opts = options()
    gaps = [g for g in _read(COVERAGE)["gaps"] if not SKIP.search(g["suggestion"])]
    results = []
    for g in gaps:
        try:
            r = propose(g, client, opts, model=model)
        except Exception as exc:  # noqa: BLE001  网关出错、回答被截断、模型没调工具：这一类记为没建议
            r = {"gap": g["gap"], "accepted": False, "error": str(exc)[:300]}
        results.append(r)
        adv = r.get("advice") or {}
        print(f"{g['gap']}：{'通过核对' if r.get('accepted') else '没通过核对'}；{'、'.join(adv.get('choices', []))}"
              + (f"；出错 {r['error']}" if "error" in r else ""), file=sys.stderr)
    ok = sum(1 for r in results if r.get("accepted"))
    print(f"{len(results)} 类库缺口：{ok} 类建议通过核对", file=sys.stderr)
    if a.out:
        a.out.write_text(json.dumps({"accepted": ok, "results": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

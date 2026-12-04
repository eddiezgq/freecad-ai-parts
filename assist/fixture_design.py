"""AI 出装夹候选（ADR-0164 第 5、5a 节）：零件平面清单 → AI 提 1–3 个候选（基准面、定位点、压紧面）→ 程序校核
（engine/fixture/plan.py）→ 没有一个过的，把原因交回 AI 改一次 → 再校核。AI 的输出只是候选，判定全在程序；
最后由工程师在面板里选、改、确认。

模型走现有网关（assist/llm.py）：国内部署用已备案模型（DeepSeek），国外用 Claude。测试只回放录制；真实运行用手动工作流
fixture-ai-eval.yml，录制推到新分支。挪动范围、边缘余量等由人或企业给（examples/fixtures/stock.json 的 settings），不让 AI 给。

命令：python -m assist.fixture_design examples/fixtures/box-a.json [--record --provider claude] [-o result.json]
      python -m assist.fixture_design --all [--record --provider deepseek]   # 5 个测试零件，打印第一个候选直接过的比例
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path

from engine.fixture import elements as E
from engine.fixture import plan as P
from engine.fixture.assemble import Box
from engine.workholding.faces import Face

PROMPT_VERSION = "fixture-candidates/1"
DEFAULT_MODEL = "claude-sonnet-5-5"
ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "examples" / "fixtures"
PARTS = ("box-a", "box-b", "box-c", "plate-d", "plate-e")
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fixture_design"

_PT = {"type": "object", "properties": {
    "name": {"type": "string", "description": "点名，如 A1、A2、A3、B1、B2、C1"},
    "face": {"type": "string", "description": "所在面的编号（照清单）"},
    "point": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
              "description": "零件坐标下的位置（mm），必须在该面上"}},
    "required": ["name", "face", "point"]}
TOOL = {"name": "propose_fixturing", "description": "提交 1–3 个装夹候选（每个：三个基准面、6 个定位点、压紧面和压紧点数）",
        "input_schema": {"type": "object", "properties": {"candidates": {"type": "array", "minItems": 1, "maxItems": 3, "items": {
            "type": "object", "properties": {
                "name": {"type": "string"},
                "datums": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3,
                           "description": "第一、第二、第三基准面的编号"},
                "points": {"type": "array", "items": _PT, "minItems": 6, "maxItems": 6},
                "clamp_face": {"type": "string", "description": "压紧哪个面（与第一基准面相对的面）"},
                "clamp_count": {"type": "integer", "minimum": 1, "maximum": 4},
                "reason": {"type": "string", "description": "为什么这样选（中文，简短）"}},
            "required": ["datums", "points", "clamp_face", "clamp_count", "reason"]}}},
            "required": ["candidates"]}}

SYSTEM = """你在帮工艺工程师给一个箱体或板类零件设计孔系组合夹具的装夹方案（加工中心上加工）。程序会逐项校核你的候选，你只提候选。
1. 按六点定位（3-2-1）：第一基准面放 3 个支承点，第二基准面 2 个，第三基准面 1 个；三个基准面互相垂直。
2. 常用规则：最大、最平整的面作第一基准；已经加工过的面优先作基准；不要把定位点放在这次要加工的面上，也不要在要加工的面上压紧。
3. 第一基准面朝下放在底板上（程序会把零件转过去），压紧面必须是与第一基准面相对的那个面（从上往下压），不能是要加工的面。
4. 点要尽量分散：第一基准面上 3 点围成的三角形尽量大；第二基准面 2 点尽量远；点离面的边要留余量（清单里写了要留多少）。
5. 点的位置用零件坐标（mm），必须正好在所说的面上（坐标要满足那个面的平面方程，并在轮廓里）。
6. 给 1–3 个不同的候选，第一个放你认为最好的。
必须调用一次工具 propose_fixturing。"""


# ---------------------------------------------------------------- 读零件与元件库
def load_part(path: Path) -> P.PartDef:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    boxes = [Box(tuple(map(float, b[:3])), tuple(map(float, b[3:]))) for b in d["boxes"]]
    if d["faces"] == "auto":
        if len(boxes) != 1 or boxes[0].lo != (0.0, 0.0, 0.0):
            raise ValueError("faces = auto 只用于一个从原点起的长方体")
        faces = P.box_faces(*boxes[0].hi)
    else:
        faces = [Face.make(f["id"], f["origin"], f["normal"], f["outline"]) for f in d["faces"]]
    return P.PartDef(d["name"], boxes, faces, tuple(d.get("machined", ())), d.get("mass_kg"))


def load_stock(path: Path = CASES / "stock.json"):
    """测试元件库 → (底板, 库存, 元件, 设置)"""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    s = d["system"]
    hs = E.HoleSystem(s["pitch_x_mm"], s["pitch_y_mm"], s["bore_mm"], s.get("thread"))
    plates = [E.element("base_plate", system=hs, length_mm=p["length_mm"], width_mm=p["width_mm"], height_mm=p["height_mm"],
                        material=p.get("material", "steel")) for p in d["plates"]]
    comps, stock = {}, {}
    for e in d["elements"]:
        L, W, H = e["dims"]
        opts = dict(e.get("options", {}))
        for k in ("height_range_mm", "clamp_height_range_mm"):
            if k in opts:
                opts[k] = tuple(opts[k])
        c = E.element(e["kind"], system=hs, length_mm=L, width_mm=W, height_mm=H, **opts)
        comps[c["id"]] = c
        stock[c["id"]] = int(e["count"])
    st = d.get("settings", {})
    settings = P.Settings(slide_mm=float(st.get("slide_mm", 0.0)), edge_margin_mm=st.get("edge_margin_mm"),
                          clamp_margin_mm=st.get("clamp_margin_mm"), pressure_mpa=dict(st.get("pressure_mpa", {})),
                          clamp_actuation=st.get("clamp_actuation"), work_supports=int(st.get("work_supports", 0)))
    return plates, stock, comps, settings


# ---------------------------------------------------------------- 请求
def _faces_text(part: P.PartDef) -> str:
    rows = []
    for f in part.faces:
        rows.append({"id": f.id, "outward_normal": list(f.normal), "outline_mm": [list(q) for q in f.outline],
                     "machined_this_setup": f.id in part.machined})
    return json.dumps(rows, ensure_ascii=False)


def _given(v, unit: str) -> str:
    return f"{v:g} {unit}" if v is not None else "（没给）"


def request(part: P.PartDef, settings: P.Settings, history: list[dict], *, model: str = DEFAULT_MODEL,
            pitch_mm: tuple[float, float] | None = None) -> dict:
    grid = f"孔距 {pitch_mm[0]:g} × {pitch_mm[1]:g} mm 的" if pitch_mm else ""
    user = (f"零件：{part.name}；质量 {_given(part.mass_kg, 'kg')}。\n"
            f"这次装夹要加工的面：{'、'.join(part.machined) or '无'}。\n"
            f"零件的平面清单（零件坐标，mm；outward_normal 是外法向）：\n{_faces_text(part)}\n"
            f"定位点离面边至少留 {_given(settings.edge_margin_mm, 'mm')}；"
            f"定位点可在面内挪动 {_given(settings.slide_mm, 'mm')}，以便对上{grid}底板的孔位。"
            f"每个候选的压紧点 1–{P.MAX_CLAMPS} 个。")
    for k, h in enumerate(history, 1):
        user += (f"\n\n第 {k} 轮你给的候选：{json.dumps(h['candidates'], ensure_ascii=False)}\n"
                 f"程序校核结果：\n" + "\n".join(f"- {c}" for c in h["feedback"]) + "\n请改一次：修正上面的问题，再给 1–3 个候选。")
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM, "user": user, "tool": TOOL}


# ---------------------------------------------------------------- 流程
def _evaluate_all(tool_input: Mapping, part, plates, stock, comps, settings) -> list[dict]:
    out = []
    for k, d in enumerate((tool_input or {}).get("candidates") or [], 1):
        try:
            cand = P.candidate_from_tool(d)
        except ValueError as exc:
            out.append({"candidate": d, "passed": False, "table": {"结构": "fail"}, "feedback": [f"结构：{exc}"]})
            continue
        ev = P.evaluate(cand, part, plates, stock, comps, settings)
        a = ev.assembly
        out.append({"candidate": d, "passed": ev.passed, "table": ev.table(), "feedback": ev.feedback,
                    "bom": a.bom if a and a.status == "ok" else None, "steps": a.steps if a and a.status == "ok" else None,
                    "name": cand.name or f"候选 {k}"})
    return out


def _pitch(plates) -> tuple[float, float] | None:
    from engine.fixture.assemble import plate_info

    try:
        p = plate_info(plates[0])
        return (p.px, p.py)
    except (IndexError, KeyError, TypeError):
        return None


def design(part: P.PartDef, client, plates, stock, comps, settings: P.Settings, *, model: str = DEFAULT_MODEL) -> dict:
    """第一轮：AI 出候选、程序校核；没有一个过的，把原因交回 AI 改一次。返回每轮的候选与校核结果"""
    rounds, history = [], []
    pitch = _pitch(plates)
    for _ in range(2):
        r = client.complete(request(part, settings, history, model=model, pitch_mm=pitch))
        evals = _evaluate_all(r.get("tool_input"), part, plates, stock, comps, settings)
        rounds.append({"provider": r.get("provider"), "model": r.get("model"), "candidates": evals})
        if any(e["passed"] for e in evals):
            break
        history.append({"candidates": [e["candidate"] for e in evals],
                        "feedback": [f"{e.get('name', '候选')}：{x}" for e in evals for x in e["feedback"]] or ["没有给出候选"]})
    first = rounds[0]["candidates"]
    return {"part": part.name, "rounds": rounds,
            "first_candidate_passed": bool(first) and first[0]["passed"],
            "passed_after_revision": any(e["passed"] for rd in rounds for e in rd["candidates"])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fixture_design", description="AI 出装夹候选、程序校核（ADR-0164 第 5 步）")
    ap.add_argument("part", type=Path, nargs="?")
    ap.add_argument("--all", action="store_true", help="5 个测试零件")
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
    plates, stock, comps, settings = load_stock()
    paths = [CASES / f"{p}.json" for p in PARTS] if a.all else [a.part]
    if not all(paths):
        ap.error("给一个零件文件，或用 --all")
    results = []
    for path in paths:
        part = load_part(path)
        try:
            res = design(part, client, plates, stock, comps, settings, model=model)
        except Exception as exc:  # noqa: BLE001  网关出错、回答被截断、模型没调工具：这个零件记为没过，接着做下一个
            res = {"part": part.name, "rounds": [], "first_candidate_passed": False, "passed_after_revision": False,
                   "error": str(exc)}
        results.append(res)
        if a.out:                                       # 每做完一个零件就写一次，中途出错也留下已做的
            a.out.write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        if "error" in res:
            print(f"{res['part']}：出错，记为没过：{res['error']}", file=sys.stderr)
            continue
        first = res["rounds"][0]["candidates"]
        print(f"{res['part']}：第一个候选{'直接过' if res['first_candidate_passed'] else '没过'}；"
              f"{'改一次后有候选过' if res['passed_after_revision'] else '改一次后仍没有候选过'}（共 {len(res['rounds'])} 轮）",
              file=sys.stderr)
        for e in first[:1]:
            for f in e["feedback"]:
                print(f"  {f}", file=sys.stderr)
    n = len(results)
    k1 = sum(r["first_candidate_passed"] for r in results)
    k2 = sum(r["passed_after_revision"] for r in results)
    print(f"第一个候选直接过校核：{k1}/{n}；改一次后有候选过：{k2}/{n}", file=sys.stderr)
    return 0 if k2 == n else 1


if __name__ == "__main__":
    raise SystemExit(main())

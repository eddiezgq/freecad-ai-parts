"""新零件送进来，自动走完全程（ADR-0260 S17）。

    python -m tools.fixture_m1.intake <零件.step> [--name 编号] [--face 要加工的面] [--force 主切削力N] [--material 材料编号] [--source 零件从哪来] [--pages 资料页目录] [--explain claude|deepseek]

依次做：读零件 → 认族、找旧方案 → 改同族的旧方案，不成自动从头搜，再不成试不同族的（走法和时限在 schema/rules/fixture-intake.json）→ 校核（原来的程序，标准不变）
→ 写结果；做成的方案自动存进方案库，做不成的写清卡在哪、库里要补什么，也存。
每一步在子进程里跑，到时间就停；停下的写“到时间没搜完”，不写成做不成。

结果在 examples/fixtures/intake/<编号>/：geometry.json、auto.json（自动方案）、intake.json（送件结果，fixture-intake-record/1）；
方案记录在 examples/fixtures/schemes/<编号>.json。旧方案套用过几次、成了几次，由送件结果数（usage）。
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import math
import multiprocessing as mp
import os
import re
import signal
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import casebase as CB
from engine.fixture import clampcode as C
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import gapcause as G
from engine.fixture import matrices as M
from engine.fixture import reuse as RU
from engine.fixture import shelf as SH
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import crush as KR
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import reuse_plan as RP
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

RULES = ROOT / "schema/rules/fixture-intake.json"
HOME = ROOT / "examples/fixtures/intake"
CARDS = ROOT / "examples/fixtures/casebase/cards.json"
FORMAT = "fixture-intake-record/1"
MODE = {"plane+2holes": "一面两销", "3-2-1": "三个平面（3-2-1）", "v-block": "V 形块", "short-cylinder+face": "短圆柱加端面", "hole+face": "孔加端面"}


def rules() -> dict:
    return json.loads(RULES.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 到时间就停
def _child(fn, args, path: str) -> None:
    os.setsid()                                                # 自成一组：到时间连它起的子进程一起停
    try:
        out = {"value": fn(*args)}
    except Exception as e:      # 子进程里出错照样带回来，由父进程写明  # noqa: BLE001
        out = {"error": f"{type(e).__name__}：{e}", "trace": traceback.format_exc()[-3000:]}
    Path(path).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")


def timed(limit_s: float, fn, *args) -> dict:
    """在子进程里跑 fn，最多 limit_s 秒。返回 {value | error | timeout, seconds}"""
    t0 = time.perf_counter()
    if limit_s <= 0:
        return {"timeout": True, "seconds": 0.0}
    with tempfile.TemporaryDirectory() as d:
        p = str(Path(d) / "out.json")
        q = mp.get_context("fork").Process(target=_child, args=(fn, args, p))
        q.start()
        q.join(limit_s)
        if q.is_alive():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(q.pid, signal.SIGKILL)
            q.join()
            return {"timeout": True, "seconds": round(time.perf_counter() - t0, 1)}
        got = json.loads(Path(p).read_text(encoding="utf-8")) if Path(p).exists() else {"error": f"子进程没给结果就退出了（退出码 {q.exitcode}）"}
    return got | {"seconds": round(time.perf_counter() - t0, 1)}


# ---------------------------------------------------------------- 读零件
def _read(step: str, note: str) -> dict:
    from OCP.TopAbs import TopAbs_SOLID

    from tools.fixture_m1 import extract_part_occ as X
    n = len(X._items(X.load_step(step), TopAbs_SOLID))
    return {"solids": n} | ({"geometry": X.extract(step, note)} if n == 1 else {})


def size_gap(dims) -> str | None:
    """最小的两边也放不进最大的底板，就没有放法"""
    a, b, _ = sorted(dims)
    L, W = max(F.DRILL_LENGTHS), max(F.DRILL_WIDTHS)
    return None if a <= W and b <= L else f"外形 {' × '.join(f'{x:.0f}' for x in dims)} mm，最小的一面 {b:.0f} × {a:.0f}，超过现有最大的底板 {L} × {W}"


# ---------------------------------------------------------------- 库里的往事
def past(home: Path = HOME) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(home.glob("*/intake.json"))]


def usage(records) -> dict[str, dict]:
    """每个旧方案被套用几次、成了几次（到时间停下的算试过，另记）"""
    out: dict[str, dict] = {}
    for r in records:
        for s in r["sources"]:
            if s["outcome"] == "not_tried":
                continue
            u = out.setdefault(s["id"], {"tried": 0, "passed": 0, "timeout": 0})
            u["tried"] += 1
            if s["outcome"] in u:
                u[s["outcome"]] += 1
    return dict(sorted(out.items()))


def dead_ends(geom: dict, records, family: float) -> dict[str, str]:
    """以前送过的同族零件（包括这个零件自己）上没改成的旧方案 → 当时卡在哪。到时间停下的、程序出错的不算；带了送件人给的工况的不算"""
    from engine.fixture import partfamily as PF
    fp, out = RU.fingerprint(geom), {}
    for r in records:
        gp = r["part"].get("geometry")
        bad = [s for s in r["sources"] if s["outcome"] == "failed" and s.get("tries")]
        if r.get("given") or not bad or not gp or not (ROOT / gp).exists():
            continue
        if PF.similarity(fp, RU.fingerprint(json.loads((ROOT / gp).read_text(encoding="utf-8")))) < family:
            continue
        for s in bad:
            last = (s.get("tries") or [{}])[-1]
            out[s["id"]] = f"在同族零件 {r['id']} 上没改成" + (f"：最后一档“{last['stage']}”" + (f"夹得住 {last['s']:.3g} 倍" if last.get("s") else "没拼出来") if last.get("stage") else "")
    return out


# ---------------------------------------------------------------- 走哪条路
def _adapt(gpath: str, rec: dict) -> dict:
    rp, rc = J.real_library()
    return RP.adapt(gpath, rec, AU.settings(), rp, rc)


def _scratch(gpath: str) -> dict:
    cfg = AU.settings()
    rp, rc = J.real_library()
    return AU.one(gpath, {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}, rp, rc, more=True)


def _finish(auto: dict, g: dict) -> dict:
    from tools.fixture_m1 import board as BD
    return BD.finish(auto, g, J.real_library()[0])

AUX_NEED = "能调高、能锁紧的辅助支承，带额定承载和外形数据"


def lacking(auto: dict) -> dict:
    """要靠库里没有的辅助支承才夹得住的（ADR-0260 S19 起不算过关）：写明，也进补库清单"""
    run = (auto.get("runs") or {}).get("real") or {}
    dep = (run.get("drill") or {}).get("depends") or (DR.depends(run) or f"这个结论要靠 {floats(run)} 个辅助支承顶在压板正下方：没有它们，夹得住的结论不成立" if floats(run) else None)
    return {"gaps": [{"kind": "missing_element", "text": dep, "need": AUX_NEED}]} if dep else {}


def floats(run: dict) -> int:
    """这套方案靠几个辅助支承：压板正下方不许靠浮动支承承力（规则表 scheme-flat4），有就不算过关"""
    return DR.run_aux(run) if run.get("items") else 0


def _ok(auto: dict | None, g: dict) -> tuple[bool, dict]:
    """过没过关：和改旧方案同一把尺——拼出来、夹得住过关、别的项没有不通过、开孔表没有问题；再加一条：不靠辅助支承（ADR-0260 S19）"""
    run = ((auto or {}).get("runs") or {}).get("real") or {}
    x = SB.summary(run, g)
    return bool(x["assembled"] and x["clamps"] and SB.passed(x) and not x["other_fails"] and not (run.get("drill") or {}).get("bad") and not floats(run)), x


def _required(auto: dict | None) -> float | None:
    run = ((auto or {}).get("runs") or {}).get("real") or {}
    return next((v for it in (run.get("items") or {}).values() for _, m in it.get("findings", []) if (v := RP._required(m)) is not None), None)


TEMPLATES = {"endcyl": "端面加圆柱", **{k: v[1] for k, v in AU.DIRECT.items()}}      # 直接套的模板族，按先后（ADR-0260 S20–S22）


def by_template(rec: dict) -> bool:
    """这个旧方案是不是用能直接套的模板做成的：照它做只要几十秒"""
    return (rec["scheme"].get("template") or "").startswith(tuple(f"{k}-" for k in TEMPLATES))


def wants_flat(rec: dict) -> bool:
    """这个旧方案要不要底面先加工平（三个以上的支承，或者整面托着）"""
    t = rec["scheme"].get("template") or ""
    return t.startswith("flat4-") or t.startswith("site-") and bool(M.scheme_family(t).get("flat_base"))


@contextlib.contextmanager
def solid(step: str, material: str | None):
    """套模板时给它零件的真实实体（ADR-0260 S24）"""
    was, AU.FIRM = AU.FIRM, KR.firm(step, material)
    try:
        yield
    finally:
        AU.FIRM = was


def _template(gpath: str, family: str) -> dict:
    """只套一族模板，不搜"""
    cfg = AU.settings()
    rp, rc = J.real_library()
    cfg = {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}
    return AU.endcyl_runs(AU.blank(gpath), cfg, rp, rc) if family == "endcyl" else AU.direct_runs(family, AU.blank(gpath), cfg, rp, rc, always=True)


def fit(auto: dict, g: dict, family: str) -> dict:
    """套模板的结果：{outcome, s_star?, why?}"""
    ok, x = _ok(auto, g)
    run = ((auto or {}).get("runs") or {}).get("real") or {}
    s = {"s_star": round(max(x["s"], 0.0), 4)} if x["s"] is not None else {}
    face = AU.GIVEN.get("machined_face")
    if face is not None and x["assembled"] and (ok or run.get("rotation")) and (ok or face_up(auto, g, face) is not True) and (bad := face_bad(auto, g, face)):       # 压板压着要加工的面，或者这个面没朝上（载荷放不上去，夹得住就没算）：换别的路再试
        ok, why = False, [f"要加工的面 F{face} {bad}"]
    elif x["assembled"]:
        need = _required(auto)
        why = [f"夹得住只有 {x['s']:.3g} 倍" + (f"，要求 {need:.3g} 倍" if need else "") if x["s"] is not None and not SB.passed(x) else "别的检查没过"]
    else:
        why = [re.sub(r"^端面 ?\+[^：]*：", "", w) for w in auto["auto"].get(f"{family}_why") or []] or ["没套上，程序没报出原因：要人看"]
    return {"outcome": "passed", **s} if ok else {"outcome": "failed", **s, "why": list(dict.fromkeys(why))[:4]}


def crusher(step: str, material: str | None, rec: dict | None = None):
    """查压不压得坏的函数（ADR-0260 S23）：crush(自动方案, 几何, 最多几秒) → fixture-crush 的结果。rec：已有的方案记录，不给就从自动方案取"""
    def crush(auto: dict, g: dict, cap: float) -> dict:
        sr = rec or RP.record_of(auto, "x", "x")
        got = timed(min(cap, KR.CR.table()["params"]["time_limit_s"]["value"]), KR.check, sr, auto["runs"]["real"], g, step, material)
        if "value" in got:
            return got["value"]
        why = f"算了 {got['seconds']:.0f} 秒没算完，到时间停下" if got.get("timeout") else f"程序出错：{got['error']}"
        return {"status": "unknown", "by": "fem", "why": why, "seconds": got["seconds"]}
    return crush


def solve(gpath: str, g: dict, recs, table: dict, old: dict[str, str], left, say=print, crush=None, scratch: bool = True, cards=()) -> dict:
    """次序照 fixture-intake.json 的 route.order：同族里用模板做成的旧方案 → 直接套模板 → 同族别的旧方案 → 从头搜 → 不同族的旧方案。
    crush：查压不压得坏（crusher），会压坏、没有结论的不算过关，接着试下一条路；不给就不查。scratch：从头搜不搜。
    cards：案例卡（ADR-0260 S28）。给了就先找像的案例，模板按它们投票的先后试；头一套力矩范围宽裕就用，勉强的接着试案例里行得通的别的族，取范围最宽的。
    不给就照固定次序，头一个成了就用。
    left()：离总时限还有几秒。返回 {sources, route, verdict, auto, templates?, cases?, scratch?, gaps?, code}"""
    lim, fam = {k: v["value"] for k, v in table["limits_s"].items()}, table["route"]["family_similarity"]["value"]
    code = C.code(g)
    hits = RU.rank(code, g, recs, k=table["route"]["max_sources"]["value"])
    hits.sort(key=lambda h: h.record["id"] in old)             # 同族零件上没改成过的排最后，其余先后不变
    src = [{"id": h.record["id"], "similarity": h.similarity, "size_ratio": h.size_ratio, "family": h.similarity >= fam, "outcome": "not_tried",
            **({"before": old[h.record["id"]]} if h.record["id"] in old else {})} for h in hits]
    out = {"code": code, "sources": src, "verdict": "failed", "route": "scratch", "auto": None}
    spent, best = 0.0, None
    hurt: list[tuple[dict, dict]] = []                          # 夹得住，但会压坏或没有结论的 [(方案, 结果)]
    face, missed = AU.GIVEN.get("machined_face"), []              # missed：夹得住，但要加工的面加工不到的 [(方案, 原因)]

    def unreachable(auto: dict) -> str | None:
        why = None if face is None else face_bad(auto, g, face)
        if why:
            missed.append((auto, why))
        return why

    def harm(auto: dict) -> str | None:
        """查压不压得坏，结果写进方案；不过返回一句原因"""
        if crush is None:
            return None
        c = crush(auto, g, max(left(), 1.0))
        auto["runs"]["real"]["crush"] = c
        say("    " + KR.say(c))
        if c["status"] == "pass":
            return None
        hurt.append((auto, c))
        return KR.say(c)

    def reuse(pick) -> dict | None:
        """逐个改旧方案（pick 挑哪些），改成了返回结果"""
        nonlocal spent, best
        for k, (h, s) in enumerate(zip(hits, src, strict=True)):
            if s["outcome"] != "not_tried" or not pick(s, h.record):
                continue
            if AU.GIVEN.get("raw_base") and wants_flat(h.record):
                continue                                       # 底面是毛坯：要求底面先加工平的旧方案不改，记“没轮到试”
            cap = min(lim["family_source"] if s["family"] else lim["other_source"], lim["reuse"] - spent, left())
            if cap <= 0:
                break
            got = timed(cap, _adapt, gpath, h.record)
            spent += got["seconds"]
            s["seconds"] = got["seconds"]
            if got.get("timeout"):
                s["outcome"] = "timeout"
            elif "error" in got:
                s |= {"outcome": "failed", "stage": f"程序出错：{got['error']}"}
            else:
                a = got["value"]
                n = floats(((a["out"] or {}).get("runs") or {}).get("real") or {}) if a["ok"] else 0
                if n:
                    a = a | {"ok": False, "stage": f"夹得住要靠 {n} 个辅助支承，不算过关"}
                m = unreachable(a["out"]) if a["ok"] else None
                if m:
                    a = a | {"ok": False, "stage": f"夹得住，但要加工的面 F{face} {m}"}
                h_ = harm(a["out"]) if a["ok"] else None
                if h_:
                    a = a | {"ok": False, "stage": f"夹得住，但{h_}"}
                s |= {"outcome": "passed" if a["ok"] else "failed", "tries": a["tries"], **({"stage": a["stage"]} if a["ok"] or n or m or h_ else {})}
                src[k] = s
                if a["ok"]:
                    say(f"  改旧方案 {s['id']} 成了：{a['stage']}，{got['seconds']:.0f} 秒")
                    return out | {"route": "reuse", "verdict": "passed", "auto": a["out"]}
                best = a.get("out") or best
            say(f"  改旧方案 {s['id']} {'到时间停下' if s['outcome'] == 'timeout' else '没成'}，{got['seconds']:.0f} 秒")
        return None
    if win := reuse(lambda s, r: s["family"] and by_template(r)):
        return win
    used: dict[str, float] = {}
    fits, order, hope, won = [], list(TEMPLATES), set(), []
    if cards:
        near = CB.nearest(CB.features(g), cards, int(table["cases"]["nearest"]["value"]))
        picks = CB.vote(near, cards, order)
        order, hope = [p.family for p in picks], {p.family for p in picks if p.yes}
        out["cases"] = [{"id": n.id, "distance": n.distance, "works": [f for f, m in n.card["methods"].items() if m["outcome"] == "passed"],
                         **({"like": list(n.like)} if n.like else {}), **({"unlike": list(n.unlike)} if n.unlike else {})} for n in near]
        say("  最像的案例：" + "；".join(f"{n.id}（{'、'.join(TEMPLATES[f] for f in c['works']) or '没有行得通的'}）" for n, c in zip(near[:3], out["cases"], strict=False)))
    for k in order:
        if won and k not in hope:                              # 已经有一套勉强的：只再试像的案例里行得通的族
            continue
        name = TEMPLATES[k]
        # 每族能用的时间和固定次序时一样：只扣固定次序里排在它前面的族用掉的。慢的族提前试，不许把别的族的时间吃光（ADR-0260 S28）
        before = list(TEMPLATES)[: list(TEMPLATES).index(k)]
        cap = min(lim["template"] - sum(used.get(b, 0.0) for b in before), left())
        if cap <= 0:
            fits.append({"family": k, "outcome": "not_tried"})
            continue
        got = timed(cap, _template, gpath, k)
        used[k] = got["seconds"]
        f = {"outcome": "timeout"} if got.get("timeout") else {"outcome": "failed", "why": [f"程序出错：{got['error']}"]} if "error" in got else fit(got["value"], g, k)
        if f["outcome"] == "passed" and (h_ := harm(got["value"])):
            f = f | {"outcome": "failed", "why": [f"夹得住，但{h_}"]}
        c = ((got.get("value") or {}).get("runs") or {}).get("real", {}).get("crush") or {}
        if f["outcome"] == "passed" and c.get("torque_low") and c.get("torque_high"):
            f = f | {"torque": [c["torque_low"], c["torque_high"]]}
        fits.append({"family": k, **f, "seconds": got["seconds"]})
        say(f"  套模板“{name}” { {'passed': '成了', 'failed': '套不上', 'timeout': '到时间停下'}[f['outcome']] }，{got['seconds']:.0f} 秒" + (f"：{f['why'][0]}" if f.get("why") else ""))
        out["templates"] = fits
        if f["outcome"] == "passed":
            w = CB.width(f.get("torque"), 0.0 if c.get("share_of") else KR.CR.table()["params"]["torque_min_share"]["value"])
            won.append((w, len(fits) - 1, got["value"]))
            if not cards or crush is None or w >= table["cases"]["wide_torque"]["value"]:
                break
            say(f"    力矩范围窄（上限是下限的 {w:.2f} 倍），接着试别的族")
            continue
        if a := got.get("value"):
            ok, x = _ok(a, g)
            if ok:                                             # 夹得住却没算套上：会压坏，或者加工面加工不到
                unreachable(a)
            elif x["assembled"] and (x["s"] or 0.0) > (_ok(best, g)[1]["s"] or 0.0):
                best = a                                       # 最接近成功的一套留着，到时间停下时说得清差多少
    if won:
        _, i, auto = max(won, key=lambda q: (q[0], -q[1]))       # 一样宽取先试的
        if len(won) > 1:
            fits[i]["chosen"] = True
        return out | {"route": "template", "verdict": "passed", "auto": auto}
    if win := reuse(lambda s, r: s["family"]):
        return win
    got = timed(min(lim["scratch"], left()), _scratch, gpath) if scratch else {"value": None, "seconds": 0.0}
    auto = got.get("value")
    ok, x = _ok(auto, g)
    if ok and (unreachable(auto) or harm(auto)):
        ok = False
    out["scratch"] = {"outcome": "timeout" if got.get("timeout") else "passed" if ok else "failed", "seconds": got["seconds"]}
    say(f"  从头搜 {'到时间停下' if got.get('timeout') else '成了' if ok else '没成'}，{got['seconds']:.0f} 秒")
    if ok:
        return out | {"verdict": "passed", "auto": auto}
    if win := reuse(lambda s, r: not s["family"]):
        return win
    if not scratch:                                            # 只补查旧结果时用：从头搜的那套已经查过
        return out | ({"auto": hurt[-1][0]} if hurt else {})
    if got.get("timeout"):
        _, x = _ok(best, g)
        run = ((best or {}).get("runs") or {}).get("real")
        more = lacking(best)["gaps"] if run and floats(run) and SB.passed(x) else G.causes(run, s=x["s"], required=_required(best)) if run else []
        return out | {"verdict": "timeout", "auto": best, "gaps": [*more, {"kind": "time_limit", "text": f"从头搜到 {got['seconds']:.0f} 秒停下，没搜完：不等于做不成"}]}
    if "error" in got:                                         # 程序坏了不是零件做不成：没有结论
        return out | {"verdict": "timeout", "gaps": [{"kind": "other_check", "text": f"程序出错，要修，不等于做不成：{got['error']}"}]}
    flat = lambda i: next(wants_flat(h.record) for h in hits if h.record["id"] == i)
    rest = [f"旧方案 {s['id']}" for s in src if (s["outcome"] in ("timeout", "not_tried") or s.get("stage", "").startswith("程序出错")) and not (AU.GIVEN.get("raw_base") and flat(s["id"]))]
    rest += [f"模板“{TEMPLATES[f['family']]}”" for f in fits if f["outcome"] in ("timeout", "not_tried") or f.get("why", [""])[0].startswith("程序出错")]      # 从头搜试完了没成，但旧方案有没试完的：不能说做不成
    dark = next((c for _, c in hurt if c["status"] == "unknown"), None)
    if dark:
        rest.insert(0, "压不压得坏")
    if missed:
        auto, why = missed[-1]
        gaps = [{"kind": "other_check", "text": f"夹具拼出来了、夹得住，但要加工的面 F{face} {why}"}]
        return out | {"auto": auto, "gaps": gaps} | ({"verdict": "timeout", "gaps": [*gaps, {"kind": "time_limit", "text": f"{'、'.join(rest)} 到时间停下、没轮到试或程序出错：不等于做不成"}]} if rest else {})
    if hurt:
        auto, c = min(hurt, key=lambda q: (q[1]["status"] == "fail", q[1].get("yield_need_mpa", 0.0)))      # 没有结论的先报；都会压坏，报要求材料最不硬的那套
        gaps = [{"kind": "part_crushed", "text": f"夹具拼出来了、夹得住，但{KR.say(c)}"}]
        if rest:
            return out | {"auto": auto, "crush": c, "verdict": "timeout", "gaps": [*gaps, {"kind": "time_limit", "text": f"{'、'.join(rest)} 没有结论、没轮到试或程序出错：不等于做不成"}]}
        return out | {"auto": auto, "crush": c, "verdict": "crushed", "gaps": gaps}
    drill = ((auto["runs"].get("real") or {}).get("drill") or {}).get("bad") or []
    said = [*(auto["auto"].get("endcyl_why") and [G.ENDS + w for w in auto["auto"]["endcyl_why"]] or []), (auto.get("stuck") or "").split("；" + G.ENDS)[0], *([] if auto["auto"]["ok"] else auto["auto"]["why"]), *(f"底板开孔：{b}" for b in drill)]
    if floats(auto["runs"].get("real") or {}) and SB.passed(x):     # 只差辅助支承：说清差的是这个，别的话是连带的
        gaps = [*lacking(auto)["gaps"], *({"kind": "no_support_place", "text": f"改成四点等高支承、压板正对支承也不行：{w}"} for w in auto["auto"].get("flat4_why", [])[:2])]
    else:
        gaps = G.causes(auto["runs"].get("real"), said=said, s=x["s"], required=_required(auto))
    if gaps[0]["kind"] == "no_locating":                       # 定不了位的写明零件上认出了什么、为什么用不上
        gaps[0]["text"] = f"能用的定位方式只认出：{'、'.join(MODE.get(m, m) for m in code['modes']) or '一种都没有'}。{'；'.join(code['why'][-2:])}。" + gaps[0]["text"]
    if rest:
        return out | {"auto": auto, "verdict": "timeout", "gaps": [*gaps, {"kind": "time_limit", "text": f"从头搜没成；{'、'.join(rest)} 到时间停下、没轮到试或程序出错：不等于做不成"}]}
    return out | {"auto": auto, "gaps": gaps}


def unsuited(g: dict, table: dict) -> bool:
    """薄片（最薄的方向不到规则表里的数）又一个圆孔都没有：不适合压板夹具（ADR-0260 S22）。圆孔：同一条轴线、同一半径的内圆柱面凑得够整圈；长圆孔、圆角不算。
    几何文件是旧格式（没有各面范围）、分不清是不是整圈的，按有孔算"""
    if min(b - a for a, b in zip(*g["bbox_mm"], strict=True)) >= table["unsuited"]["thin_max_mm"]:
        return False
    by: dict[tuple, list] = {}
    for f in g["faces"]:
        if f["surface"] == "cylinder" and f.get("inner") is not False:
            if "bbox_mm" not in f:
                return False
            k = max(range(3), key=lambda q: abs(f["axis_dir"][q]))
            t = f["axis_point"][k] / f["axis_dir"][k]
            by.setdefault((k, *(round(p - t * d, 2) + 0.0 for p, d in zip(f["axis_point"], f["axis_dir"], strict=True)), round(f["radius_mm"], 3)), []).append((f["area_mm2"], [abs(b - a) for a, b in zip(*f["bbox_mm"], strict=True)][k]))
    return not any(sum(a for a, _ in w) >= 0.75 * 2 * math.pi * key[-1] * max(h for _, h in w) for key, w in by.items())


def face_up(auto: dict, g: dict, face: int) -> bool | None:
    """送件人要加工的面在这套夹具里是不是朝上"""
    m, f = ((auto or {}).get("runs") or {}).get("real", {}).get("rotation"), g["faces"][face]
    return None if m is None or "normal" not in f else sum(a * b for a, b in zip(m[2], f["normal"], strict=True)) > 1 - 1e-6


def pressed(sr: dict, g: dict, face: int) -> int:
    """几块压板压在要加工的面上：压在这个面上，或者压点顺着面的法向看正好在这个面的轮廓里（压在它上面更高的地方，刀也下不来）"""
    f = g["faces"][face]
    u = RU._drop(f["normal"])
    poly = [[q[k] for k in u] for q in f["outline"]]
    return sum(1 for c in sr["scheme"].get("contacts", []) if c["role"] == "clamp" and (c.get("face") == face or RU._in_poly([c["point_mm"][k] for k in u], poly)))


def face_bad(auto: dict, g: dict, face: int, sr: dict | None = None) -> str | None:
    """要加工的面加工得到吗；加工不到说原因"""
    if face_up(auto, g, face) is not True:
        return "没朝上，加工不到：现在的程序不会按加工面挑放法"
    n = pressed(sr or RP.record_of(auto, "x", "x"), g, face)
    return f"被 {n} 块压板压着，加工不全：现在的程序不会让开加工面" if n else None


def keep(p: Path, sr: dict, home: Path) -> bool:
    """写进方案库。不动的：语料里的（不是送件来的）、人确认过或现场用过的；已经过关的不被没过关的盖掉。返回写了没有"""
    if p.exists():
        old = json.loads(p.read_text(encoding="utf-8"))
        if not old["source"]["result"].startswith(_rel(home)) or RU.trust(old) > 0:
            return False
        good = lambda r: (r["result"].get("hold", {}).get("status") == "pass") + (r["result"].get("crush", {}).get("status") == "pass")
        known = old["result"].get("crush", {}).get("status") == "fail" and sr["result"].get("crush", {}).get("status") == "unknown"
        if good(old) > good(sr) or known:                     # 已经知道会压坏的，不被“没有结论”盖掉：盖掉就又能当样板了
            return False
    _write(p, sr)
    return True


# ---------------------------------------------------------------- 全程
def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else p.as_posix()


def _write(p: Path, d, indent: int | None = 1) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=indent) + "\n", encoding="utf-8")


def ident(name: str) -> str:
    s = re.sub(r"[^a-z0-9_.-]+", "_", name.lower()).strip("_.-")
    if not s:
        raise ValueError(f"“{name}”做不成编号：用 --name 给一个字母、数字的名字")
    return s


SHELF = ROOT / "examples/fixtures/kit/shelf.json"              # S29 算出的起点，不改
SHELF_NOW = SHELF.with_name("shelf-now.json")                  # 现在的架子：送件做成了记回这里
BY_HAND = ("vise", "chuck", "soft")                            # 平口钳、卡盘、软钳口：不要底板


def shelf_solve(gpath: str, g: dict, pid: str, shelf: dict, left, say, crush, cards=(), table: dict | None = None) -> dict:
    """新零件先用现成的（ADR-0260 S30）：柱和支承只用系列高度。先试不要底板的几族，再试像的案例里行得通的族，都不成再试剩下的族。
    头一套什么都不用新做的就停，否则过关的几套里挑新做最少的。
    “压在厚实处”靠做销、做托板成了的，再试一次不做销的摆法。返回同 solve，外加 shelf（拿什么、添哪几个孔、新做什么）；一套都不成的 auto 是 None"""
    from tools.fixture_m1 import kit as TK
    table, p = table or rules(), TK.params()
    lim, od = table["limits_s"]["template"]["value"], p["pin_od_max_mm"]
    out: dict = {"code": C.code(g), "sources": [], "verdict": "failed", "route": "shelf", "auto": None}
    order = [f for f in TEMPLATES if f not in BY_HAND]
    near = CB.nearest(CB.features(g), cards, int(table["cases"]["nearest"]["value"])) if cards else []
    picks = CB.vote(near, cards, order) if cards else []
    hope = [q.family for q in picks if q.yes]
    if near:
        out["cases"] = [{"id": n.id, "distance": n.distance, "works": [f for f, m in n.card["methods"].items() if m["outcome"] == "passed"],
                         **({"like": list(n.like)} if n.like else {}), **({"unlike": list(n.unlike)} if n.unlike else {})} for n in near]
    fits, won, used = [], [], 0.0                              # used：除手工夹的三族，合计用了多久（同 S28，各族共用一份时间）
    for group in (BY_HAND, hope, [q.family for q in picks if not q.yes] or [f for f in order if f not in hope]):
        if won and group is not hope:                           # 已经有过关的：没有案例行得通的族不再试
            break
        todo = [(k, False) for k in group]
        while todo:
            k, bare = todo.pop(0)
            cap, mark = min(table["limits_s"]["by_hand"]["value"] if k in BY_HAND else lim - used, left()), {"family": k, **({"no_pins": True} if bare else {})}
            if cap <= 0:
                fits.append({**mark, "outcome": "not_tried"})
                continue
            with EP.kit_only(), AU.no_pins() if bare else contextlib.nullcontext():
                got = timed(cap, _template, gpath, k)
            used += 0 if k in BY_HAND else got["seconds"]
            f = {"outcome": "timeout"} if got.get("timeout") else {"outcome": "failed", "why": [f"程序出错：{got['error']}"]} if "error" in got else fit(got["value"], g, k)
            if f["outcome"] == "passed":
                auto = got["value"]
                c = auto["runs"]["real"]["crush"] = crush(auto, g, max(left(), 1.0))
                if c["status"] != "pass":
                    f |= {"outcome": "failed", "why": [f"夹得住，但{KR.say(c)}"]}
                else:
                    q = TK.fixture(auto["runs"]["real"], g)
                    x = SH.need(pid, auto["runs"]["real"]["assembly"]["bom"], q, shelf, od, p["shared_plates_mm"], p["pin_std_mm"])
                    if c.get("torque_low") and c.get("torque_high"):
                        f |= {"torque": [c["torque_low"], c["torque_high"]]}
                    f |= {"new": x["n"], "holes": x["holes"]}
                    won.append((SH.key(x, f["s_star"]), len(fits), auto, x, q))
                    if k == "site" and not bare and x["n"] and any(m["what"].startswith(("pin-", "np-", "spigot-")) for m in x["make"]):
                        todo.append((k, True))
            fits.append({**mark, **f, "seconds": got["seconds"]})
            say(f"  只用现成的，“{TEMPLATES[k]}”{'（不做销）' if bare else ''} { {'passed': '成了', 'failed': '套不上', 'timeout': '到时间停下'}[f['outcome']] }，{got['seconds']:.0f} 秒"
                + (f"：新做 {f['new']} 样，板上添 {f['holes']} 个孔" if "new" in f else f"：{f['why'][0]}" if f.get("why") else ""))
            if won and won[-1][0][0] == 0:
                break
        if won and min(w[0][0] for w in won) == 0:
            break
    out["templates"] = fits
    if won:
        _, i, auto, x, q = min(won, key=lambda w: (w[0], w[1]))
        if len(won) > 1:
            fits[i]["chosen"] = True
        out |= {"verdict": "passed", "auto": auto, "shelf": x, "fixture": q, "crush": auto["runs"]["real"]["crush"]}
    return out


def shelf_need(auto: dict, g: dict, pid: str, shelf: dict) -> tuple[dict, dict | None]:
    """一套现成的方案（不管怎么来的）从架上拿什么、要新做什么"""
    from tools.fixture_m1 import kit as TK
    p, run = TK.params(), auto["runs"]["real"]
    q = TK.fixture(run, g)
    return SH.need(pid, run["assembly"]["bom"], q, shelf, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"]), q


def shelf_now(p: Path | None) -> dict | None:
    """现在的架子；还没有这个文件的，从 S29 算出的起"""
    return None if p is None else json.loads((p if p.exists() else SHELF).read_text(encoding="utf-8"))


def case_cards(p: Path | None) -> list[dict]:
    """案例卡；没有就是空的（照固定次序走）"""
    return json.loads(p.read_text(encoding="utf-8"))["cards"] if p and p.exists() else []


def intake(step: str, *, name: str | None = None, source: str | None = None, face: int | None = None, force: float | None = None, raw_base: bool = False, material: str | None = None,
           home: Path = HOME, store: Path = RP.STORE, table: dict | None = None, say=print, cases: Path | None = CARDS, shelf: Path | None = None) -> dict:
    if force is not None and not (force > 0 and force < float("inf")):
        raise ValueError(f"主切削力要大于 0，给的是 {force:g}")
    if face is not None and face < 0:
        raise ValueError(f"面号从 0 起，给的是 {face}")
    if material is not None:
        from analysis.common import materials
        materials.get(material)                                # 编号不对早点说
    begin = t0 = time.perf_counter()
    table = table or rules()
    total = table["limits_s"]["total"]["value"]
    left = lambda: total - (time.perf_counter() - t0)
    rid, step = ident(name or Path(step).stem), str(step)
    from tools.fixture_m1.extract_part_occ import sha256_file
    k = 1 + max([0, *(int(m[1] or 1) for q in home.glob(f"{rid}*") if (m := re.fullmatch(re.escape(rid) + r"(?:\.(\d+))?", q.name)))])
    sid = rid if k == 1 else f"{rid}.{k}"                      # 同一个编号再送：另记一条，不覆盖以前的
    d, sha = home / sid, sha256_file(step)
    part = {"name": rid, "step": Path(step).name, "step_sha256": sha, **({"source": source} if source else {}), **({"material": material} if material else {})}
    given = {k: v for k, v in (("machined_face", face), ("cutting_force_n", force), ("raw_base", raw_base or None)) if v is not None}
    rec = {"format": FORMAT, "id": sid, "date": datetime.datetime.now(datetime.UTC).date().isoformat(), "part": part, **({"given": given} if given else {}),
           "sources": [], "route": "none", "verdict": "rejected", "seconds": {}, "rules": RP.rules() | {"fixture-intake": table["version"]}}

    def done(auto=None) -> dict:
        rec["seconds"]["合计"] = round(time.perf_counter() - begin, 1)
        if auto is not None:
            _write(d / "auto.json", auto)
            rec["result"] = _rel(d / "auto.json")
        _write(d / "intake.json", rec)
        say(f"{rid}：{ {'passed': '做成了', 'failed': '做不成', 'timeout': '还没有结论', 'unsuited': '不适合压板夹具', 'crushed': '夹得住，但会压坏', 'rejected': '零件收不了'}[rec['verdict']] }，{rec['seconds']['合计']:.0f} 秒")
        return rec
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(store.glob("*.json"))]
    if any(r["id"] == rid and r["source"].get("step_sha256") != sha for r in recs):
        raise ValueError(f"编号 {rid} 库里已经有另一个零件用了：用 --name 换一个")
    say(f"{rid}：读零件")
    got = timed(min(600, left()), _read, step, source or f"送件 {Path(step).name}")
    rec["seconds"]["读零件"] = got["seconds"]
    v = got.get("value") or {}
    if v.get("solids") != 1:
        why = "读零件超时" if got.get("timeout") else f"读不了：{got['error']}" if "error" in got else f"文件里有 {v['solids']} 个实体，一次只收一个零件"
        rec["gaps"] = [{"kind": "part_file", "text": why}]
        return done()
    g = v["geometry"]
    dims = [round(b - a, 4) for a, b in zip(*g["bbox_mm"], strict=True)]
    if why := size_gap(dims):
        rec["gaps"] = [{"kind": "part_size", "text": why}]
        return done()
    if face is not None and (face >= len(g["faces"]) or g["faces"][face]["surface"] != "plane"):
        raise ValueError(f"面 {face} 不是这个零件的平面（共 {len(g['faces'])} 个面，从 0 起）")
    _write(d / "geometry.json", g, None)
    gpath = _rel(d / "geometry.json")
    part |= {"geometry": gpath, "bbox_mm": dims, "shape_class": C.code(g)["shape_class"]}
    same = next((r for r in recs if r["source"].get("step_sha256") == sha and r["result"].get("hold", {}).get("status") == "pass" and not r["result"].get("aux")
                 and ((c := r["result"].get("crush") or {}).get("status") == "pass") and (c["by"] == "geometry" or c["material"] == (material or KR.CR.table()["default_material"]["id"]))), None)
    if same and not given:
        say(f"  库里有同一个零件：{same['id']}")
        rec |= {"route": "same_part", "verdict": "passed", "scheme": same["id"], "illustrative": same["result"]["hold"]["illustrative"], "result": same["source"]["result"], "crush": same["result"]["crush"]}
        if (old := ROOT / same["source"]["result"]).exists():
            rec |= lacking(was := json.loads(old.read_text(encoding="utf-8")))
            if (sh := shelf_now(shelf)) is not None:
                rec["shelf"], q = shelf_need(was, g, sid, sh)
                _write(shelf, SH.use(sh, sid, rec["shelf"], q))
        return done()
    with AU.given(**given) if given else contextlib.nullcontext(), solid(step, material):
        cards, sh, r = [c for c in case_cards(cases) if c.get("step_sha256") != sha], shelf_now(shelf), None
        if sh is not None:
            r = shelf_solve(gpath, g, sid, sh, left, say, crusher(step, material), cards, table)
            if not r["auto"]:
                say("  只用系列尺寸没有一套过关，退回原来的走法")
                rec["shelf_tried"], r, t0 = r["templates"], None, time.perf_counter()      # 退回以后时间从头算：先用现成的不能耽误原来能做成的
        r = r or solve(gpath, g, [x for x in recs if x["source"].get("step_sha256") != sha], table, dead_ends(g, past(home), table["route"]["family_similarity"]["value"]), left, say, crusher(step, material),
                       cards=cards)
    rec |= {k: r[k] for k in ("sources", "cases", "templates", "route", "verdict", "scratch", "gaps", "crush") if r.get(k) is not None}
    if rec.get("gaps"):
        rec["gaps"] = G.by_shape(rec["gaps"], g)
    if not r["auto"]:
        return done()
    auto = _finish(r["auto"], g)
    if rec["verdict"] != "passed" and (x := SB.summary(auto["runs"].get("real") or {}, g))["assembled"] and SB.passed(x) and "crush" not in auto["runs"]["real"]:
        auto["runs"]["real"]["crush"] = {"status": "unknown", "by": "geometry", "why": "这套别的地方没过关（比如要靠辅助支承才夹得住），没有查压不压得坏"}       # 进库也不能让人当成查过的
    sr = RP.record_of(auto | {"part": rid}, rid, _rel(d / "auto.json"))
    if rec["verdict"] == "passed" and face is not None and (why := face_bad(auto, g, face, sr)):
        rec |= {"verdict": "failed", "gaps": [{"kind": "other_check", "text": f"夹具拼出来了、夹得住，但要加工的面 F{face} {why}"}]}
    if rec["verdict"] == "failed" and not given and unsuited(g, table):
        rec["verdict"] = "unsuited"
    if rec["verdict"] == "passed" and sh is not None:
        x, q = (r["shelf"], r["fixture"]) if "shelf" in r else shelf_need(auto, g, sid, sh)
        rec["shelf"] = x
        if not given:                                          # 做完上架：孔、新板、新做的常备件后面接着用
            _write(shelf, SH.use(sh, sid, x, q))
        say(f"  架上拿 {len(x['take'])} 种，新做 {x['n']} 样" + (f"，用底板 {x['plate']['plate']}，添 {x['holes']} 个孔" if x.get("plate") else ""))
    if rec["verdict"] == "passed":
        rec["illustrative"] = sr["result"]["hold"]["illustrative"]
        if c := auto["runs"]["real"].get("crush"):
            rec["crush"] = c
        rec |= lacking(auto)
        sr["trust"] = {"level": "illustrative"}
    if not given:                                              # 给了工况的只对这次有效，不进库
        if sr["scheme"].get("mode"):                          # 连定位方式都没有的，没有方案可存，卡在哪已写在送件记录里
            keep(store / f"{rid}.json", sr, home)
        if rec["verdict"] == "passed":
            rec["scheme"] = rid
    return done(auto)


def main() -> int:
    ap = argparse.ArgumentParser(description="新零件自动出夹具方案")
    ap.add_argument("step", nargs="+")
    ap.add_argument("--name")
    ap.add_argument("--source")
    ap.add_argument("--face", type=int)
    ap.add_argument("--force", type=float)
    ap.add_argument("--material", help="零件材料，材料库的编号，如 45-QT、Q235、6061-T6；不给按 Q235 查压不压得坏")
    ap.add_argument("--raw-base", action="store_true", help="底面是毛坯、没加工平：不用四点等高支承")
    ap.add_argument("--pages", type=Path, default=Path("fixture-sheets"), help="资料页放哪（默认 ./fixture-sheets）")
    ap.add_argument("--shelf", type=Path, nargs="?", const=SHELF_NOW, help="先用架上现成的（常备件、共用底板），做成了把孔和新做的常备件记回架子；不写路径用 examples/fixtures/kit/shelf-now.json（没有就从 shelf.json 起）")
    ap.add_argument("--no-cases", action="store_true", help="不找案例，模板照固定次序试（盲测对照用）")
    ap.add_argument("--explain", choices=("claude", "deepseek"), help="资料页里加 AI 写的说明（要密钥；国内部署用 deepseek）")
    a = ap.parse_args()
    if a.name and len(a.step) > 1:
        ap.error("--name 一次只能给一个零件")
    bad = 0
    for s in a.step:
        try:
            r = intake(s, name=a.name, source=a.source, face=a.face, force=a.force, raw_base=a.raw_base, material=a.material, cases=None if a.no_cases else CARDS, shelf=a.shelf)
        except (ValueError, OSError, LookupError) as e:                      # 一个零件的问题不耽误后面的
            print(f"{s}：{e}", file=sys.stderr)
            bad += 1
            continue
        for g in r.get("gaps", []):
            print("   ", g["kind"], g["text"], *([f"→ 补：{g['need']}"] if g.get("need") else []))
        from tools.fixture_m1 import sheet as SH
        print("    资料页", SH.make(s, r["id"], a.pages, provider=a.explain))
        bad += r["verdict"] != "passed"
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

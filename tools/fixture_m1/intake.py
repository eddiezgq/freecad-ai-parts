"""新零件送进来，自动走完全程（ADR-0260 S17）。

    python -m tools.fixture_m1.intake <零件.step> [--name 编号] [--face 要加工的面] [--force 主切削力N] [--source 零件从哪来]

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
import multiprocessing as mp
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import clampcode as C
from engine.fixture import family as F
from engine.fixture import gapcause as G
from engine.fixture import reuse as RU
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import reuse_plan as RP
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

RULES = ROOT / "schema/rules/fixture-intake.json"
HOME = ROOT / "examples/fixtures/intake"
FORMAT = "fixture-intake-record/1"
MODE = {"plane+2holes": "一面两销", "3-2-1": "三个平面（3-2-1）", "v-block": "V 形块", "short-cylinder+face": "短圆柱加端面", "hole+face": "孔加端面"}


def rules() -> dict:
    return json.loads(RULES.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 到时间就停
def _child(fn, args, path: str) -> None:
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
            q.terminate()
            q.join(5)
            if q.is_alive():
                q.kill()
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


def dead_ends(geom: dict, records, family: float, self_id: str = "") -> dict[str, str]:
    """以前送过的同族零件上没改成的旧方案 → 当时卡在哪。到时间停下的不算"""
    from engine.fixture import partfamily as PF
    fp, out = RU.fingerprint(geom), {}
    for r in records:
        gp = r["part"].get("geometry")
        bad = [s for s in r["sources"] if s["outcome"] == "failed"]
        if r["id"] == self_id or not bad or not gp or not (ROOT / gp).exists():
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


def _ok(auto: dict | None, g: dict) -> tuple[bool, dict]:
    """过没过关：和改旧方案同一把尺——拼出来、夹得住过关、别的项没有不通过、开孔表没有问题"""
    run = ((auto or {}).get("runs") or {}).get("real") or {}
    x = SB.summary(run, g)
    return bool(x["assembled"] and x["clamps"] and SB.passed(x) and not x["other_fails"] and not (run.get("drill") or {}).get("bad")), x


def _required(auto: dict | None) -> float | None:
    run = ((auto or {}).get("runs") or {}).get("real") or {}
    return next((v for it in (run.get("items") or {}).values() for _, m in it.get("findings", []) if (v := RP._required(m)) is not None), None)


def solve(gpath: str, g: dict, recs, table: dict, old: dict[str, str], left, say=print) -> dict:
    """同族的旧方案先改，不成从头搜，再不成试不同族的（fixture-intake.json 的 route.order）。left()：离总时限还有几秒。返回 {sources, route, verdict, auto, scratch?, gaps?, code}"""
    lim, fam = {k: v["value"] for k, v in table["limits_s"].items()}, table["route"]["family_similarity"]["value"]
    code = C.code(g)
    hits = RU.rank(code, g, recs, k=table["route"]["max_sources"]["value"])
    hits.sort(key=lambda h: h.record["id"] in old)             # 同族零件上没改成过的排最后，其余先后不变
    src = [{"id": h.record["id"], "similarity": h.similarity, "size_ratio": h.size_ratio, "family": h.similarity >= fam, "outcome": "not_tried",
            **({"before": old[h.record["id"]]} if h.record["id"] in old else {})} for h in hits]
    out = {"code": code, "sources": src, "verdict": "failed", "route": "scratch", "auto": None}
    spent, best = 0.0, None

    def reuse(pick) -> dict | None:
        """逐个改旧方案（pick 挑哪些），改成了返回结果"""
        nonlocal spent, best
        for k, (h, s) in enumerate(zip(hits, src, strict=True)):
            if not pick(s):
                continue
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
                s |= {"outcome": "passed" if a["ok"] else "failed", "tries": a["tries"], **({"stage": a["stage"]} if a["ok"] else {})}
                src[k] = s
                if a["ok"]:
                    say(f"  改旧方案 {s['id']} 成了：{a['stage']}，{got['seconds']:.0f} 秒")
                    return out | {"route": "reuse", "verdict": "passed", "auto": a["out"]}
                best = a.get("out") or best
            say(f"  改旧方案 {s['id']} {'到时间停下' if s['outcome'] == 'timeout' else '没成'}，{got['seconds']:.0f} 秒")
        return None
    if win := reuse(lambda s: s["family"]):
        return win
    got = timed(min(lim["scratch"], left()), _scratch, gpath)
    auto = got.get("value")
    ok, x = _ok(auto, g)
    out["scratch"] = {"outcome": "timeout" if got.get("timeout") else "passed" if ok else "failed", "seconds": got["seconds"]}
    say(f"  从头搜 {'到时间停下' if got.get('timeout') else '成了' if ok else '没成'}，{got['seconds']:.0f} 秒")
    if ok:
        return out | {"verdict": "passed", "auto": auto}
    if win := reuse(lambda s: not s["family"]):
        return win
    if got.get("timeout"):
        _, x = _ok(best, g)
        run = ((best or {}).get("runs") or {}).get("real")
        more = G.causes(run, s=x["s"], required=_required(best)) if run else []
        return out | {"verdict": "timeout", "auto": best, "gaps": [*more, {"kind": "time_limit", "text": f"从头搜到 {got['seconds']:.0f} 秒停下，没搜完：不等于做不成"}]}
    if "error" in got:
        return out | {"gaps": [{"kind": "other_check", "text": f"程序出错，要修：{got['error']}"}]}
    said = [auto.get("stuck"), *([] if auto["auto"]["ok"] else auto["auto"]["why"])]
    gaps = G.causes(auto["runs"].get("real"), said=said, s=x["s"], required=_required(auto))
    if gaps[0]["kind"] == "no_locating":                       # 定不了位的写明零件上认出了什么、为什么用不上
        gaps[0]["text"] = f"能用的定位方式只认出：{'、'.join(MODE.get(m, m) for m in code['modes']) or '一种都没有'}。{'；'.join(code['why'][-2:])}。" + gaps[0]["text"]
    return out | {"auto": auto, "gaps": gaps}


def face_up(auto: dict, g: dict, face: int) -> bool | None:
    """送件人要加工的面在这套夹具里是不是朝上"""
    m, f = ((auto or {}).get("runs") or {}).get("real", {}).get("rotation"), g["faces"][face]
    return None if m is None or "normal" not in f else sum(a * b for a, b in zip(m[2], f["normal"], strict=True)) > 1 - 1e-6


# ---------------------------------------------------------------- 全程
def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else p.as_posix()


def _write(p: Path, d) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def ident(name: str) -> str:
    s = re.sub(r"[^a-z0-9_.-]+", "_", name.lower()).strip("_.-")
    if not s:
        raise ValueError(f"“{name}”做不成编号：用 --name 给一个字母、数字的名字")
    return s


def intake(step: str, *, name: str | None = None, source: str | None = None, face: int | None = None, force: float | None = None,
           home: Path = HOME, store: Path = RP.STORE, table: dict | None = None, say=print) -> dict:
    t0, table = time.perf_counter(), table or rules()
    total = table["limits_s"]["total"]["value"]
    left = lambda: total - (time.perf_counter() - t0)
    rid, step = ident(name or Path(step).stem), str(step)
    from tools.fixture_m1.extract_part_occ import sha256_file
    d, sha = home / rid, sha256_file(step)
    part = {"name": rid, "step": Path(step).name, "step_sha256": sha, **({"source": source} if source else {})}
    given = {k: v for k, v in (("machined_face", face), ("cutting_force_n", force)) if v is not None}
    rec = {"format": FORMAT, "id": rid, "date": datetime.datetime.now(datetime.UTC).date().isoformat(), "part": part, **({"given": given} if given else {}),
           "sources": [], "route": "none", "verdict": "rejected", "seconds": {}, "rules": RP.rules() | {"fixture-intake": table["version"]}}

    def done(auto=None) -> dict:
        rec["seconds"]["合计"] = round(time.perf_counter() - t0, 1)
        if auto is not None:
            _write(d / "auto.json", auto)
            rec["result"] = _rel(d / "auto.json")
        _write(d / "intake.json", rec)
        say(f"{rid}：{ {'passed': '做成了', 'failed': '做不成', 'timeout': '到时间没搜完', 'rejected': '零件收不了'}[rec['verdict']] }，{rec['seconds']['合计']:.0f} 秒")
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
    _write(d / "geometry.json", g)
    gpath = _rel(d / "geometry.json")
    part |= {"geometry": gpath, "bbox_mm": dims, "shape_class": C.code(g)["shape_class"]}
    same = next((r for r in recs if r["source"].get("step_sha256") == sha and r["result"].get("hold", {}).get("status") == "pass"), None)
    if same and not given:
        say(f"  库里有同一个零件：{same['id']}")
        rec |= {"route": "same_part", "verdict": "passed", "scheme": same["id"], "illustrative": same["result"]["hold"]["illustrative"], "result": same["source"]["result"]}
        return done()
    with AU.given(machined_face=face, cutting_force_n=force) if given else contextlib.nullcontext():
        r = solve(gpath, g, [x for x in recs if x["id"] != rid], table, dead_ends(g, past(home), table["route"]["family_similarity"]["value"], rid), left, say)
    rec |= {k: r[k] for k in ("sources", "route", "verdict", "scratch", "gaps") if r.get(k) is not None}
    auto = _finish(r["auto"], g) if r["auto"] else None
    if rec["verdict"] == "passed" and face is not None and face_up(auto, g, face) is not True:
        rec |= {"verdict": "failed", "gaps": [{"kind": "other_check", "text": f"夹具拼出来了、夹得住，但要加工的面 F{face} 没朝上，加工不到：现在的程序不会按加工面挑放法"}]}
    if auto:
        sr = RP.record_of(auto | {"part": rid}, rid, _rel(d / "auto.json"))
        if rec["verdict"] == "passed":
            sr["trust"] = {"level": "illustrative"}
            rec |= {"scheme": rid, "illustrative": sr["result"]["hold"]["illustrative"]}
        if (sr["result"].get("hold") or {}).get("status") != "pass" or rec["verdict"] == "passed":      # 没过关的也存，记卡在哪；过关但加工面没朝上的不存成“过关”
            _write(store / f"{rid}.json", sr)
    return done(auto)


def main() -> int:
    ap = argparse.ArgumentParser(description="新零件自动出夹具方案")
    ap.add_argument("step", nargs="+")
    ap.add_argument("--name")
    ap.add_argument("--source")
    ap.add_argument("--face", type=int)
    ap.add_argument("--force", type=float)
    a = ap.parse_args()
    if a.name and len(a.step) > 1:
        ap.error("--name 一次只能给一个零件")
    bad = 0
    for s in a.step:
        r = intake(s, name=a.name, source=a.source, face=a.face, force=a.force)
        for g in r.get("gaps", []):
            print("   ", g["kind"], g["text"], *([f"→ 补：{g['need']}"] if g.get("need") else []))
        bad += r["verdict"] != "passed"
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

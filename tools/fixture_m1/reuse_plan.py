"""方案族：存旧方案、找最像的、搬到新零件上改（ADR-0260 S15b）。

    python -m tools.fixture_m1.reuse_plan --store                    从语料的自动方案写方案记录（examples/fixtures/schemes/）
    python -m tools.fixture_m1.reuse_plan <零件几何.json> [...]       新零件：找旧方案来改，结果写到 --out 目录
    python -m tools.fixture_m1.reuse_plan --scratch <几何.json> ...   同样的零件从头搜，供比较

改的次序：
1. 照旧位置：旧基准面、旧底板、旧的那一档（压板几块、力多大、支承怎么放），压紧点限在旧位置附近一格孔距内；
2. 不过关就放开位置：照旧搭法（位置放开，其余照旧），每一步摆不下就减到 CLAMPS_MIN 块试；再换底板（按零件开孔的换大一两档，标准底板先换别的规格，再改用按零件开孔的）；
3. 拼得出但没过关：差得不多先加长压板后端（同 S5 第十步），再在这块底板上逐块加压板，最多加到 CLAMPS_MAX 块。
都不行就是“改不成”，由调用者从头搜。每一档都走和从头搜一样的全部校核，结论的标准一样。轴、盘套本来就按模板直接放件，
没有一档档试的过程，旧方案只用来定模板。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import clampcode as C
from engine.fixture import family as F
from engine.fixture import reuse as RU
from engine.fixture import scheme as S
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import board as BD
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

STORE = ROOT / "examples/fixtures/schemes"
VARIANTS = ROOT / "examples/fixtures/variants"
AUTO = "examples/fixtures/auto"
TABLES = ("fixture-families", "scheme-families", "illustrative-cutting", "contact-wrench", "clamp-friction")
NEAR_MM = 25.0                     # 离旧位置多远以内（按零件开孔的底板候选格距；标准底板取它的孔距）
BIGGER = 2                         # 换大底板最多几档
CLAMPS_MIN, CLAMPS_MAX = 2, 6      # 压板最少、最多几块（和从头搜一样）


def _load(p) -> dict:
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def rules() -> dict:
    return {t: _load(f"schema/rules/{t}.json")["version"] for t in TABLES}


def record_of(auto: dict, rid: str, result: str, **src) -> dict:
    g = _load(auto["geometry"])
    run = auto["runs"].get("real") or {}
    sm = SB.summary(run, g)
    f3 = next((m for _, m in (run.get("items", {}).get("夹得住") or {}).get("findings", []) if m.startswith("F3：夹")), "")
    pl = None
    if d := run.get("drill"):
        pl = {"size_mm": d["size_mm"], "thread": d["holes"][0]["thread"]}
    return RU.record(rid, auto, g, rules(), result=result, small=SB.is_small(g, AU.load_table()), s_star=sm["s"], required=_required(f3),
                     aux=DR.run_aux(run) if sm["assembled"] else 0, plate=pl, cover=sm["cover"], **src)


def _required(msg: str) -> float | None:
    m = re.search(r"要求不小于 ([\d.]+)", msg)
    return float(m[1]) if m else None


def store(parts) -> list[dict]:
    STORE.mkdir(parents=True, exist_ok=True)
    out = []
    for p in parts:
        r = record_of(_load(f"{AUTO}/{p}_auto.json"), p.lower(), f"{AUTO}/{p}_auto.json")
        (STORE / f"{p}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        out.append(r)
    return out


def records() -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(STORE.glob("*.json"))]


# ---------------------------------------------------------------- 底板
def _plates(rec: dict, geom: dict, real_plates) -> tuple[dict | None, list[list[dict]], float]:
    """旧底板、换底板时依次试的几组（标准底板都不行，最后改用按零件开孔的）、离旧位置多远算附近"""
    pl = rec["scheme"]["plate"]
    if pl["drilled"]:
        ref = next(r for r in DR.refs(real_plates) if f"M{F._plate_thread(r)[2]}" == pl["thread"])
        L, W, _ = pl["size_mm"]
        up = sorted(((a, b) for a in F.DRILL_LENGTHS for b in F.DRILL_WIDTHS if a >= b and a >= L and b >= W and (a, b) != (L, W)),
                    key=lambda s: (s[0] * s[1], s[0]))
        return F.drilled_plate(int(L), int(W), ref).comp, [[F.drilled_plate(*s, ref).comp] for s in up[:BIGGER]], NEAR_MM
    base = SB.base_plate(real_plates)
    pool = [*real_plates, *(SB.adapters(base) if base is not None else [])]
    old = next((p for p in pool if p["id"] == pl["id"]), None)
    if old is None:
        return None, [], NEAR_MM
    from engine.fixture import assemble as A
    same = [p for p in pool if p["id"] != old["id"] and (p in real_plates) == (old in real_plates) and AU._thread(p) == AU._thread(old)]
    own = [p for p in DR.first_plates(geom, real_plates) if AU._thread(p) == AU._thread(old)][:1]
    return old, [x for x in (same, own) if x], max(NEAR_MM, A.plate_info(old).px, A.plate_info(old).py)


# ---------------------------------------------------------------- 改
def _verdict(out: dict, g: dict, rec: dict) -> dict:
    run = out["runs"].get("real") or {}
    x = SB.summary(run, g)
    x["aux"] = DR.run_aux(run) if x["assembled"] else 0
    x["assembled"] = x["assembled"] and x["clamps"] > 0      # 只有定位、压板一块都放不下：按没拼出来算，接着放开位置、换底板
    x["ok"] = bool(x["assembled"] and x["other_fails"] == 0 and SB.passed(x) and x["aux"] <= rec["result"].get("aux", 0) and not (run.get("drill") or {}).get("bad"))
    return x


def adapt(gpath: str, rec: dict, cfg: dict, real_plates, real_comps) -> dict:
    """一个旧方案搬到新零件上：{ok, stage, tries[], out}"""
    t0 = time.perf_counter()
    g, old = _load(gpath), _load(rec["source"]["geometry"])
    small = SB.is_small(g, AU.load_table())
    only = {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}
    res = {"from": rec["id"], "tries": [], "ok": False, "stage": None, "out": None}
    best = basis = None
    prefix = ""                                              # 见下面三遍：改哪一遍，写进档名

    def go(name: str, plates, kw) -> dict:
        nonlocal best
        t, name = time.perf_counter(), prefix + name
        if ends:
            out = AU.flat4_runs(AU.blank(gpath), only, real_plates, real_comps, always=True) if ends.startswith("flat4-") else AU.pins_runs(AU.blank(gpath), only, real_plates, real_comps, always=True) if ends.startswith("pins-") else AU.endcyl_runs(AU.blank(gpath), only, real_plates, real_comps, ends)
        else:
            out = AU._one(gpath, only, plates, real_comps, True, True, small, fixed=kw, datums=basis, mode=rec["scheme"]["mode"])
        v = _verdict(out, g, rec)
        stuck = ((out["runs"].get("real") or {}).get("assembly") or {}).get("stuck") or {}
        res["tries"].append({"stage": name, "seconds": round(time.perf_counter() - t, 2), **{k: v[k] for k in ("assembled", "label", "s", "aux", "clamps", "cover", "ok")},
                             **({"stuck": [f"{a}：{b}" for a, b in stuck.items()][:4]} if not v["assembled"] else {})})
        if v["ok"]:
            res.update(ok=True, stage=name, out=out)
        elif v["assembled"] and (best is None or (v["s"] or 0) > best[0]):
            best = (v["s"] or 0, out)
        return v

    def adding(where: str, v: dict, n: int, on, kw) -> dict:
        """一块一块加压板，到过关或到上限"""
        while v["assembled"] and not v["ok"] and n < CLAMPS_MAX:
            n += 1
            nxt = go(f"{where}加到 {n} 块压板", on, {**kw, "clamp_count": n})
            v = nxt if nxt["assembled"] else v
        return v

    def change() -> str | None:
        nonlocal basis
        mv = RU.move(rec, old, g)
        basis = mv.datums if len(mv.datums) == len(rec["scheme"].get("datums", [])) else None
        res["moved"] = {"rotation": [list(r) for r in mv.match.rotation], "datums": mv.datums, "near": [[i, list(p)] for i, p in mv.near], "notes": mv.notes}
        plate, more, r = _plates(rec, g, real_plates)
        if plate is None:
            return f"旧底板 {rec['scheme']['plate']['id']} 库里没有"
        kw = {**(rec["scheme"].get("steps") or {}), "stronger": True}
        n = len(mv.near)
        v, on = None, [plate]
        if n and not any("没搬" in x for x in mv.notes):
            v = go("照旧位置", on, {**kw, "clamp_count": n, "near": tuple((i, p, r) for i, p in mv.near)})
        n = kw.get("clamp_count") or n
        for name, ps in (("照旧搭法", [plate]), *(("换底板", p) for p in more)):
            if v and (v["ok"] or v["assembled"] and name != "照旧搭法"):      # 旧位置上拼出来了但没过关的，也放开位置试一次
                break
            on, v = ps, go(name, ps, {**kw, "clamp_count": n})
            if not v["assembled"] and n > CLAMPS_MIN:                 # 摆不下这么多：减到最少的块数
                v = go(f"{name}，减到 {CLAMPS_MIN} 块压板", ps, {**kw, "clamp_count": CLAMPS_MIN})
                if v["assembled"]:
                    n = CLAMPS_MIN
        v = adding("", v, n, on, kw)
        own = next((p for p in more if F.is_drilled(p[0])), None)
        if own is not None and own is not on and v["assembled"] and not v["ok"]:      # 标准底板拼上了但没过关：换按零件开孔的底板（和从头出方案同一个次序，ADR-0260 S16）
            n = CLAMPS_MIN                                         # 换了底板，旧方案的块数不作数：从最少的加起
            v = go(f"换按零件开孔的底板，{n} 块压板", own, {**kw, "clamp_count": n})
            adding("换按零件开孔的底板，", v, n, own, kw)
        return None
    tpl = rec["scheme"].get("template") in S.FAMILIES and rec["scheme"]["mode"] in ("v-block", "hole+face")

    ends = t if (t := rec["scheme"].get("template") or "").startswith(("endcyl-", "flat4-", "pins-")) else None      # 端面加圆柱、四点等高支承、一面两销的模板（ADR-0260 S18、S19、S21）

    def walk() -> None:
        if ends:
            go("照模板放件", real_plates, None)
        elif not tpl:
            if why := change():
                res["why"] = why
        elif not go("照模板放件", real_plates, None)["ok"] and (own := DR.first_plates(g, real_plates)):
            go("照模板放在按零件开孔的底板上", own, None)
    # 压板先只用旧方案里有的规格（换型不用换压板），不行放开到整个系列，再不行按需求定做（ADR-0260 S16）
    had = frozenset(F.strap_body(k).rsplit(".", 1)[-1] for k in rec["scheme"].get("bom") or {} if ".css-" in k)
    for kind, prefix in ((had, ""), (True, "放开压板规格，"), (False, "定做压板，")) if AU.SERIES is True else ((AU.SERIES, ""),):
        if kind == frozenset():
            continue
        with AU.straps(kind):
            walk()
        if res["ok"] or "why" in res:
            break
    if res["out"] is None and best is not None:
        res["out"] = best[1]
    if res["out"] is not None:
        res["bom"] = same_parts(rec, res["out"]["runs"]["real"])
    res["seconds"] = round(time.perf_counter() - t0, 3)
    return res


def _fam(cid: str) -> str:
    """自研件按族（编号去掉尺寸），目录件按系列（型号第一段）"""
    if m := re.match(r"MADE(-[A-Z]+(?=-))+", cid):            # 另做的件：MADE-DISC-PLATE-62x62x8-D38.4 → MADE-DISC-PLATE
        return m[0]
    return cid.split(".", 2)[-1].split("-")[0]                # 编号里的尺寸带小数点，只按前两个点分


def same_parts(rec: dict, run: dict) -> dict:
    """和旧方案比元件：完全一样的几件、同族换规格的几件、旧方案没有的几件（底板单列：plate_same 是同一块能直接用；按零件开孔的底板外形一样也要重新打孔，记 plate_redrill）"""
    old, new = ({}, {})
    for src, to in ((rec["scheme"]["bom"], old), (run["assembly"]["bom"], new)):      # 系列压板只看外形：调到不同的高低、伸出还是同一件（ADR-0260 S16）
        for k, v in src.items():
            to[F.strap_body(k)] = to.get(F.strap_body(k), 0) + v
    op, np_ = rec["scheme"]["plate"]["id"], run["assembly"]["plate"]
    old.pop(op, None)
    new.pop(np_, None)
    same = {k: min(v, old.get(k, 0)) for k, v in new.items() if old.get(k)}
    rest_o: dict[str, int] = {}
    for k, v in old.items():
        rest_o[_fam(k)] = rest_o.get(_fam(k), 0) + v - same.get(k, 0)
    resized = other = 0
    for k, v in new.items():
        left = v - same.get(k, 0)
        got = min(left, rest_o.get(_fam(k), 0))
        rest_o[_fam(k)] = rest_o.get(_fam(k), 0) - got
        resized += got
        other += left - got
    return {"plate_same": op == np_ and not rec["scheme"]["plate"]["drilled"], "plate_redrill": op == np_ and rec["scheme"]["plate"]["drilled"], "same": sum(same.values()), "resized": resized, "new": other, "dropped": sum(rest_o.values())}


def plan(gpath: str, cfg: dict, real_plates, real_comps, recs: list[dict], skip=()) -> dict:
    """新零件：找前三个最像的逐个改，第一个改成的就用"""
    t0 = time.perf_counter()
    g = _load(gpath)
    code = C.code(g)
    hits = RU.rank(code, g, recs, skip=skip)
    out = {"part": Path(gpath).stem.replace("_geometry", ""), "geometry": gpath, "shape_class": code["shape_class"],
           "hits": [{"id": h.record["id"], "similarity": h.similarity, "size_ratio": h.size_ratio, "why": h.why} for h in hits], "tried": []}
    win = None
    for h in hits:
        a = adapt(gpath, h.record, cfg, real_plates, real_comps)
        out["tried"].append({k: v for k, v in a.items() if k != "out"})
        if a["ok"]:
            win = a
            break
    out |= {"ok": win is not None, "stage": win and win["stage"], "from": win and win["from"], "seconds": round(time.perf_counter() - t0, 3)}
    return out | ({"auto": BD.finish(win["out"], g, real_plates)} if win else {})


def report(results: Path) -> dict:
    """用 --out 的结果更新 variants/reuse.json：每个变型件找到谁、走到哪一档、沿用几件。从头搜的对照是 S15 时跑的，压板规则已经不同，另存 scratch_s15、不再拿来比快慢"""
    p = ROOT / "examples/fixtures/variants/reuse.json"
    d, recs = json.loads(p.read_text(encoding="utf-8")), {r["id"]: r for r in records()}
    for v in d["variants"]:
        if not v["made"]:
            continue
        r = json.loads((results / f"{v['id']}.json").read_text(encoding="utf-8"))
        t = next((x for x in r["tried"] if x["ok"]), next((x for x in r["tried"] if x["from"] == v["from"]), r["tried"][0]))
        v.update(found=r["hits"][0]["id"], similarity=r["hits"][0]["similarity"], runner_up=r["hits"][1]["similarity"] if len(r["hits"]) > 1 else None)
        v["reuse"] = {"ok": r["ok"], "from": t["from"], "stage": r["stage"], "seconds": round(r["seconds"], 1),
                      "tries": [{k: x[k] for k in ("stage", "seconds", "assembled", "label", "s", "aux", "clamps", "stuck") if x.get(k) is not None and x.get(k) != []} for x in t["tries"]]}
        if r["ok"]:
            v["reuse"]["parts"] = same_parts(recs[t["from"]], r["auto"]["runs"]["real"])
        if "scratch" in v:
            v["scratch_s15"] = v.pop("scratch")
    d["note"] = ("变型件不是真实产品；倍数按示意切削载荷、最差受力点算。用时是本机一次跑的，只看量级（两路同时跑时偏慢）。改旧方案是 ADR-0260 S16 换系列压板后重跑的；"
                 "从头搜的对照（scratch_s15）和留一（leave_one_out）是 S15b 时跑的，压板规则不同，没重跑。")
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", action="store_true")
    ap.add_argument("--scratch", action="store_true")
    ap.add_argument("--report", type=Path, help="用这个目录里的 --out 结果更新 variants/reuse.json")
    ap.add_argument("--out", default="/tmp/reuse")
    ap.add_argument("paths", nargs="*")
    a = ap.parse_args()
    if a.store:
        for r in store(a.paths or [Path(p).stem.replace("_geometry", "") for p in AU.corpus()]):
            print(r["id"], r["scheme"]["mode"], r["result"])
        return 0
    if a.report:
        for v in report(a.report)["variants"]:
            if v["made"]:
                print(v["id"], v["found"], v["reuse"]["ok"], v["reuse"]["stage"], v["reuse"]["tries"][-1].get("s"), v["reuse"].get("parts"))
        return 0
    cfg = AU.settings()
    rp, rc = J.real_library()
    recs = records()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    for p in a.paths:
        if a.scratch:
            t0 = time.perf_counter()
            r = AU.one(p, {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}, rp, rc, more=True)
            x = SB.summary(r["runs"].get("real"), _load(p))
            r = {"part": r["part"], "seconds": round(time.perf_counter() - t0, 3), "summary": x | {"aux": DR.run_aux(r["runs"]["real"]) if x["assembled"] else None}, "auto": r}
            print("从头搜", r["part"], r["seconds"], r["summary"], flush=True)
        else:
            r = plan(p, cfg, rp, rc, recs)
            print("改旧方案", r["part"], r["ok"], r["from"], r["stage"], r["seconds"], json.dumps([t["tries"] for t in r["tried"]], ensure_ascii=False)[:900], flush=True)
        (Path(a.out) / f"{r['part']}{'-scratch' if a.scratch else ''}.json").write_text(json.dumps(r, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

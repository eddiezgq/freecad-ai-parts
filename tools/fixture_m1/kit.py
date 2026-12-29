"""只用常备件重套一遍，算最少备哪些、底板怎么共用（ADR-0260 S29）。

    python -m tools.fixture_m1.kit run <零件编号>=<零件.step> …     # 逐件重套，写 examples/fixtures/kit/parts/<编号>.json，已有的跳过
    python -m tools.fixture_m1.kit                                  # 汇总，写 examples/fixtures/kit/{kit.json,README.md}

过关的标准和送件一样。以前过关的族先套；都不行了再试别的族。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import groupplate as GP
from engine.fixture import kit as K
from engine.fixture import shelf as SH
from tools.fixture_m1 import group_plate as TG
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import methods as ME

HOME = ROOT / "examples/fixtures/kit"


def params() -> dict:
    p = json.loads((ROOT / "schema/rules/fixture-kit.json").read_text(encoding="utf-8"))["params"]
    return {k: v["value"] for k, v in p.items()}


def fixture(run: dict, g: dict) -> dict | None:
    """并底板要用的：孔、占地、调高螺钉的脚。平口钳、卡盘直接上机床，没有底板"""
    if not run.get("drill"):
        return None
    f = GP.as_fixture("x", run["drill"], TG.footprint(run, g), TG.feet(run))
    return {"thread": run["drill"]["holes"][0]["thread"], "size_mm": run["drill"]["size_mm"], "holes": [[h.x, h.y, h.bore, h.use] for h in f.holes],
            "box": [round(v, 3) for v in f.box], "feet": [[round(v, 3) for v in q] for q in f.feet]}


def row(gpath: str, step: str, f: str, g: dict, note=None) -> dict:
    """套一族，过关的记下实物清单、螺柱、并底板要用的孔和占地；note(run) 给的几项也记上"""
    r, auto = ME.one(gpath, step, f)
    r.pop("elements", None)
    if r["outcome"] == "passed":
        run = auto["runs"]["real"]
        r["bom"] = dict(sorted(run["assembly"]["bom"].items()))
        st = {}
        for cid, s in (run.get("straps") or {}).items():             # 螺柱不在清单里，从压板的调定状态取
            if (th := re.search(r"[.]cs[a-z]*-(m[0-9]+)-", cid)) and s.get("stud"):
                k = f"stud-{th[1]}x{s['stud']:g}"
                st[k] = st.get(k, 0) + r["bom"].get(cid, 0)
        if st:
            r["studs"] = dict(sorted(st.items()))
        if fx := fixture(run, g):
            r["plate"] = fx
        if note:
            r.update(note(run))
    return r


def rerun(pid: str, step: str) -> dict:
    d = json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))
    g = json.loads((ROOT / d["geometry"]).read_text(encoding="utf-8"))
    was = [m["family"] for m in d["methods"] if m["outcome"] == "passed"]
    rows = []
    with I.solid(step, None), EP.kit_only():
        for again in (False, True):
            for f in I.TEMPLATES:
                if (f in was) is again or again and any(r["outcome"] == "passed" for r in rows):
                    continue
                rows.append(row(d["geometry"], step, f, g))
    return {"format": "fixture-kit-part/1", "id": pid, "geometry": d["geometry"], "before": was, "methods": rows}


def options(d: dict, od: float) -> list[dict]:
    """一个零件过关的几种做法，元件换成实物"""
    out = []
    for m in d["methods"]:
        if m["outcome"] == "passed":
            need = K.split(m["bom"], od)
            out.append({"family": m["family"], "s_star": m["s_star"], "need": need, "studs": m.get("studs", {}), **({"plate": m["plate"]} if m.get("plate") else {})})
    return out


def before(od: float) -> dict[str, list[dict]]:
    """系列化以前：矩阵里过关的做法用了哪些实物（矩阵没有记件数，都按 1 件）。只算按系列高度重套过的那批，后来进矩阵的不算"""
    out, done = {}, {p.stem for p in (HOME / "parts").glob("*.json")}
    for p in sorted(ME.HOME.glob("*.json")):
        if p.stem not in done:
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        w = [K.split(dict.fromkeys(m["elements"], 1), od) for m in d["methods"] if m["outcome"] == "passed"]
        if w:
            out[d["id"]] = w
    return out


def curve(ways: dict[str, list[list[str]]]) -> list[dict]:
    """备 1、2、3……种时最多夹几件，直到全夹得住"""
    top, out = len(K.covered(ways, {t for w in ways.values() for s in w for t in s})), []
    for n in range(1, 200):
        r = K.cover(ways, n)
        out.append({"n": n, "parts": len(r["parts"]), "optimal": r["optimal"], "best": r["best"], "kit": r["kit"]})
        if len(r["parts"]) == top:
            break
    return out


def shared(opts: dict[str, list[dict]], kit: list[str]) -> dict:
    """每个零件只从用得着 kit 这些常备件的做法里挑，取一套带底板的（夹得住倍数最大的），孔并到共用底板上。只用平口钳、卡盘的零件不要底板"""
    by: dict[str, list] = {}
    used: dict[str, str] = {}
    opts = {p: [o for o in os_ if set(o["need"][K.STOCK]) <= set(kit)] for p, os_ in opts.items()}
    for pid, os_ in opts.items():
        ps = [o for o in os_ if o.get("plate")]
        if len(ps) == len(os_) and ps:                            # 能上平口钳、卡盘的不占底板
            o = max(ps, key=lambda o: o["s_star"])
            q = o["plate"]
            used[pid] = o["family"]
            by.setdefault(q["thread"], []).append(GP.Fixture(pid, tuple(GP.Hole(*h) for h in q["holes"]), tuple(q["box"]), tuple(map(tuple, q["feet"]))))
    out: dict = {"no_plate": sorted(p for p, os_ in opts.items() if any(not o.get("plate") for o in os_)), "family": used, "plates": []}
    for th, fs in sorted(by.items(), key=lambda kv: int(kv[0][1:])):
        d, left = float(th[1:]), fs
        for size in params()["shared_plates_mm"][th]:
            got, bad = K.plates(left, tuple(map(float, size)), d)
            for sh in got:
                wrong = GP.problems(sh, [f for f in left if f.id in sh.spots])
                if wrong:
                    raise ValueError(f"{th} 共用底板没查过：{wrong[:3]}")
                out["plates"].append({"thread": th, "size_mm": [*sh.size, F.DRILL_T_MM], "parts": sorted(sh.spots), "holes": [[h[0], h[1], h[2], h[3]] for h in sh.holes],
                                      "spots": {k: [s.turn, s.dx, s.dy] for k, s in sorted(sh.spots.items())}})
            left = [f for f in left if f.id in bad]
            if not left:
                break
        if left:
            raise ValueError(f"{th}：{[f.id for f in left]} 最大一档底板也放不下")
    return out


def summary() -> dict:
    od = params()["pin_od_max_mm"]
    ds = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((HOME / "parts").glob("*.json"))]
    opts = {d["id"]: o for d in ds if (o := options(d, od))}
    ways = {p: [sorted(o["need"][K.STOCK]) for o in os_] for p, os_ in opts.items()}
    old = before(od)
    kinds = lambda xs, c: sorted({t for w in xs.values() for o in w for t in o[c]})
    new = {p: [o["need"] for o in os_] for p, os_ in opts.items()}
    lst = {p["id"] for p in json.loads((ROOT / "examples/fixtures/blind-s28/list.json").read_text(encoding="utf-8"))["parts"]}
    seen, unseen = {p: w for p, w in ways.items() if p not in lst}, {p: w for p, w in ways.items() if p in lst}
    cv = curve(ways)
    past = curve(seen)
    was = {p: [sorted(o[K.STOCK]) for o in os_] for p, os_ in old.items() if p in ways}      # 同一批零件，系列化以前最少要备几种
    least = K.cover(was, len({t for w in was.values() for s in w for t in s}))
    best = {p: min((o for o in os_ if set(o["need"][K.STOCK]) <= set(cv[-1]["kit"])), key=lambda o: (len(o["need"][K.PART]), len(o["need"][K.BLANK]), -o["s_star"])) for p, os_ in opts.items()}
    work = {"none": sorted(p for p, o in best.items() if not o["need"][K.PART] and not o["need"][K.BLANK]), "blank_only": sorted(p for p, o in best.items() if not o["need"][K.PART] and o["need"][K.BLANK]),
            "part": sorted(p for p, o in best.items() if o["need"][K.PART])}
    studs = sorted({t for p, os_ in opts.items() for o in os_ if set(o["need"][K.STOCK]) <= set(cv[-1]["kit"]) for t in o["studs"]})
    return {"format": "fixture-kit/1", "work": work, "studs": studs, "parts": len(ds), "passed": len(opts), "lost": {d["id"]: {"before": d["before"], "why": {m["family"]: (m.get("why") or [m["outcome"]])[0] for m in d["methods"] if m["family"] in d["before"]}} for d in ds if d["id"] not in opts},
            "types": {"before": {c: len(kinds(old, c)) for c in (K.STOCK, K.BLANK, K.PART)}, "after": {c: len(kinds(new, c)) for c in (K.STOCK, K.BLANK, K.PART)}},
            "least_before": {"parts": len(least["parts"]), "n": len(least["kit"]), "optimal": least["optimal"]}, "curve": cv, "unseen": {"kit": past[-1]["kit"], "from": len(seen), "parts": len(unseen), "covered": K.covered(unseen, past[-1]["kit"])},
            "stock_kit": {t: max((o["need"][K.STOCK].get(t, 0) for os_ in opts.values() for o in os_ if set(o["need"][K.STOCK]) <= set(cv[-1]["kit"])), default=0) for t in cv[-1]["kit"]},
            "shared": shared(opts, cv[-1]["kit"])}


def shelf(d: dict) -> dict:
    """S30 的架子：37 种常备件各备几件、几块底板各打了哪些孔、谁的调高螺钉踩在哪"""
    out = {"format": SH.FORMAT, "kit": dict(sorted(d["stock_kit"].items())), "plates": []}
    n: dict[str, int] = {}
    for p in d["shared"]["plates"]:
        n[p["thread"]] = n.get(p["thread"], 0) + 1
        feet = []
        for i in p["parts"]:
            x = json.loads((HOME / "parts" / f"{i}.json").read_text(encoding="utf-8"))
            q = next(m["plate"] for m in x["methods"] if m["family"] == d["shared"]["family"][i])
            s = GP.Spot(i, *p["spots"][i])
            feet += [[*(round(v, 3) for v in s.at(a, b)), r] for a, b, r in q["feet"]]
        out["plates"].append({"id": f"{p['thread']}-{n[p['thread']]}", "thread": p["thread"], "size_mm": p["size_mm"][:2], "parts": p["parts"], "holes": p["holes"], "feet": feet})
    return out


def markdown(d: dict) -> str:
    c, sh, w = d["curve"], d["shared"], d["work"]
    o = ["# 常备件", "", f"{d['parts']} 个以前夹得住的零件，自研的柱和支承只许用系列高度，重套以后还有 {d['passed']} 件过关（载荷是示意值）。由 `python -m tools.fixture_m1.kit` 生成。", "",
         "## 最少备哪些", "", f"备 {c[-1]['n']} 种就能夹这 {d['passed']} 件；系列化以前，同一批零件最少要 {d['least_before']['n']} 种。只在试过的做法里最少。另要螺柱 {len(d['studs'])} 种，螺母、螺钉没有数。", "",
         "| 备几种 | 能夹几件 |", "|---|---|", *[f"| {x['n']} | {x['parts']} |" for x in c], "", "| 常备件 | 一套夹具最多用几件 |", "|---|---|", *[f"| {k} | {n} |" for k, n in d["stock_kit"].items()], "",
         "螺柱：" + "、".join(d["studs"]), "", "## 常备件以外还要做什么", "", f"什么都不用另做：{len(w['none'])} 件；只要在坯料上加工（底板打孔、软钳口铣形）：{len(w['blank_only'])} 件；还要做销、半圆座这类专用件：{len(w['part'])} 件。", "",
         "## 共用底板", "", f"{sum(len(p['parts']) for p in sh['plates'])} 件要底板，排在 {len(sh['plates'])} 块上；另外 {len(sh['no_plate'])} 件能上平口钳或卡盘。", "", "| 底板 | 孔数 | 能夹的零件 |", "|---|---|---|",
         *[f"| {p['thread']}，{' × '.join(f'{x:g}' for x in p['size_mm'])} | {len(p['holes'])} | {'、'.join(p['parts'])} |" for p in sh["plates"]], "",
         "## 没见过的零件", "", f"只看前三批和语料的 {d['unseen']['from']} 件挑出 {len(d['unseen']['kit'])} 种，第四批里以前夹得住的 {d['unseen']['parts']} 件能夹 {len(d['unseen']['covered'])} 件。"]
    return "\n".join(o) + "\n"


def main() -> int:
    if sys.argv[1:2] == ["run"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            out = HOME / "parts" / f"{pid}.json"
            if out.exists():
                continue
            r = rerun(pid, step)
            I._write(out, r)
            print(pid, r["before"], "→", {m["family"]: (m["outcome"], m.get("s_star"), *(m.get("why") or [])[:1]) for m in r["methods"]}, f"{sum(m['seconds'] for m in r['methods']):.0f}s", flush=True)
        return 0
    d = summary()
    I._write(HOME / "kit.json", d)
    I._write(HOME / "shelf.json", shelf(d))
    (HOME / "README.md").write_text(markdown(d), encoding="utf-8")
    print({k: d[k] for k in ("parts", "passed", "types")}, [(c["n"], c["parts"]) for c in d["curve"]], len(d["shared"]["plates"]), len(d["unseen"]["covered"]), "/", d["unseen"]["parts"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

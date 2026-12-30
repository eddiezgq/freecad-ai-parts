"""程序自己选路（ADR-0260 S34）：现成夹具 → 标准底板 → 底板打孔 → 加工艺耳 → 专用件，头一条走得通的就是推荐。

    python -m tools.fixture_m1.route std <零件编号>=<零件.step> …     # 不改零件，在标准孔系底板上重试，写 examples/fixtures/route/std/<编号>.json，已有的跳过
    python -m tools.fixture_m1.route lug <零件编号>=<零件.step> …     # 前三条都不通的零件加工艺耳，写 examples/fixtures/route/lug/
    python -m tools.fixture_m1.route one <零件编号>=<零件.step> …     # 一个新零件从头选路：先试像的案例走的路，走通了再把更便宜的几条试完
    python -m tools.fixture_m1.route                                  # 给每件选路，写 examples/fixtures/route/{route.json,README.md}

第 1、3、5 条用的是以前算过的结果（案例库、常备件重套），第 4 条用 S33 的结果，都不重算。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import casebase as CB
from engine.fixture import endparts as EP
from engine.fixture import kit as K
from engine.fixture import route as RT
from engine.fixture import shelf as SH
from tools.fixture_m1 import grow as G
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import kit as TK
from tools.fixture_m1 import methods as ME
from tools.fixture_m1 import redesign as RD

HOME = ROOT / "examples/fixtures/route"
TOP = "顶面上有压板，铣顶面要避开"
PLATE = "标准孔系底板 {}（孔距 50）"


def std(pid: str, step: str, gp: str | None = None) -> dict:
    """不改零件，放到标准孔系底板上夹：孔全在格上、夹得住、压不坏才算。压板挡不挡顶面只记下来：板上打孔的做法一样会挡，不能只拿来否这一条"""
    p, t0, q, tried = RD.rules(), time.perf_counter(), RD.Part(step), []
    gp = gp or json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))["geometry"]
    g, out = json.loads((ROOT / gp).read_text(encoding="utf-8")), {"format": "fixture-route-std/1", "id": pid, "verdict": "failed"}
    for th in p["plate_lug_mm"]:
        if th == "M12" and max(b - a for a, b in zip(q.lo, q.hi, strict=True)) > p["m12_max_mm"]:
            continue
        keep: dict = {}
        with I.solid(step, None), EP.kit_only(), EP.quick(), I.AU.no_pins(), EP.grid_plate(p["plate_pitch_mm"], float(th[1:])):
            m = TK.row(gp, step, "site", g, lambda run, keep=keep: keep.update(run=run) or {})
        row = {"thread": th} | m
        if m["outcome"] == "passed":
            row["off_grid"], row["access"] = RD._off(m, p["plate_pitch_mm"]), RD.reach_check(q, {"boxes": []}, keep["run"], p, g)
            if not row["off_grid"]:
                return out | {"verdict": "passed", "method": row, "tried": tried, "seconds": round(time.perf_counter() - t0, 1)}
            row |= {"outcome": "孔不在格上"}
        tried.append(row)
    return out | {"tried": tried, "seconds": round(time.perf_counter() - t0, 1)}


def lug(pid: str, step: str) -> dict:
    """前三条都不通的零件：加工艺耳，放到标准底板上（S33 的做法，一样的尺子）"""
    RD.HOME = HOME
    return RD.plated(pid, step, False)


def _load(p: Path) -> dict | None:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def option(pid: str, m: dict, p: dict, route: str | None = None, notes: tuple[str, ...] = (), label: str = "") -> RT.Option:
    """一套过关的做法 → 选路要的几项：常备件、要专做的、打几个孔。架子当空的算，只看是不是照这个零件专做的"""
    x = SH.need(pid, m["bom"], m.get("plate"), {"kit": {}, "plates": []}, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"])
    kit = {k["what"]: k["count"] for k in x["make"] if k["why"] in RT.SHELF and not k["what"].startswith("底板 ")} | (m.get("studs") or {})
    make = tuple((k["what"], k["count"], k["why"]) for k in x["make"] if k["why"] not in RT.SHELF)
    if route in ("plate", "lug"):
        kit[PLATE.format(m["plate"]["thread"])] = 1
        return RT.Option(route if not make else "special", label or m["family"], m["s_star"], kit, make, 0, notes)
    return RT.Option(RT.kind(m["family"], make), m["family"], m["s_star"], kit, make, x["holes"], notes)


def _say(m: dict | None) -> str:
    return (m.get("why") or [{"timeout": "到时间没算完", "crushed": "会压坏", "error": "程序出错"}.get(m["outcome"], m["outcome"])])[0] if m else "没有算过"


def options(pid: str, card: dict, p: dict) -> tuple[list[RT.Option], dict[str, str]]:
    """一个零件走得通的做法，和每条路没成的原话"""
    ms = {m["family"]: m for m in card["methods"]}
    out, why = [], {}
    for f in ("vise", "chuck"):
        if ms.get(f, {}).get("outcome") == "passed" and not any(x["family"] == f for x in G.ways(pid)):
            out.append(RT.Option("ready", f, ms[f]["s_star"], notes=("没有记下实物清单",)))
    why["ready"] = "；".join(f"{I.TEMPLATES[f]}：{_say(ms.get(f))}" for f in ("vise", "chuck") if ms.get(f, {}).get("outcome") != "passed")
    s = _load(HOME / "std" / f"{pid}.json")
    if s and s["verdict"] == "passed":
        m = s["method"]
        out.append(option(pid, m, p, "plate", () if m["access"]["status"] == "pass" else (TOP,)))
    elif s:
        why["plate"] = "孔全落到格上以后：" + _say(s["tried"][-1])
    else:
        why["plate"] = "随便在哪打孔都压不住，落到格上只会更难，没有再试" if ms.get("site", {}).get("outcome") != "passed" else "没有算过"
    got = [option(pid, m, p) for m in G.ways(pid)]
    out += got
    special = min((o for o in got if o.route == "special"), key=lambda o: len(o.make), default=None)
    why["adapt"] = ("现成的件夹不住，至少要专做：" + "、".join(w for w, _, _ in special.make)) if special else "十族夹法都没有成的"
    lost = [m for m in card["methods"] if m["outcome"] == "passed" and m["family"] not in ("vise", "chuck")]
    if not got and lost:                                                 # 柱高不受系列限制时成过
        out.append(RT.Option("special", lost[0]["family"], lost[0]["s_star"], make=(("系列以外高度的柱、支承", 1, "专用件"),)))
        why["adapt"] = "换成系列高度的柱以后没成"
    t = _load(HOME / "lug" / f"{pid}.json") or _load(RD.HOME / "parts" / f"{pid}-plate.json")
    if t and t["verdict"] == "passed" and t["chosen"]["added"] <= 1:
        out.append(_lug_option(pid, t, p))
    elif t:
        why["lug"] = _lug_why(t)
    elif h := _load(RD.HOME / "parts" / f"{pid}-heads.json"):
        why["lug"] = "小轴：两头的方头比轴自己还重" if h["verdict"] == "passed" else "两头加方头也夹不住"
    why["special"] = "专用件的做法也没有成的"
    return out, why


def cards() -> dict[str, dict]:
    return {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted(ME.HOME.glob("*.json"))}


def one(pid: str, step: str, say=print) -> dict:
    """一个新零件从头选路。先试像的案例走的路；有一条走通了，再把比它便宜的几条试完，推荐还是按便宜的在前"""
    p, t0, known = TK.params(), time.perf_counter(), _load(HOME / "route.json")
    got = I.timed(600, I._read, step, f"选路 {pid}")
    g = got["value"]["geometry"]
    gp = HOME / "new" / f"{pid}-geometry.json"
    I._write(gp, g, None)
    gp, routes = I._rel(gp), {r["id"]: r["route"] for r in (known or {"rows": []})["rows"] if r["route"]}
    fs = [c for c in json.loads((ME.HOME.parent / "cards.json").read_text(encoding="utf-8"))["cards"] if c["id"] in routes and c["id"] != pid]
    near = CB.nearest(CB.features(g), fs, CB.K)
    order = RT.guess([(n.id, n.distance) for n in near], {c["id"]: routes[c["id"]] for c in fs}, list(RT.ROUTES))
    say(f"最像的案例：{'、'.join(n.id for n in near[:3])}；先试“{RT.ROUTES[order[0]]}”")
    os_, why, done = [], {}, set()

    def family(f: str) -> dict:
        with I.solid(step, None), EP.kit_only(), EP.quick():
            return TK.row(gp, step, f, g)

    def ready() -> None:
        ms = [family(f) for f in ("vise", "chuck")]
        os_.extend(option(pid, m, p) for m in ms if m["outcome"] == "passed")
        why["ready"] = "；".join(f"{I.TEMPLATES[m['family']]}：{_say(m)}" for m in ms if m["outcome"] != "passed")

    def plate() -> None:
        s = std(pid, step, gp)
        if s["verdict"] == "passed":
            os_.append(option(pid, s["method"], p, "plate", () if s["method"]["access"]["status"] == "pass" else (TOP,)))
        else:
            why["plate"] = "孔全落到格上以后：" + _say(s["tried"][-1])

    def adapt() -> None:                                                   # 一次把改一改、专用件两条都试了
        for v in CB.vote(near, fs, [f for f in I.TEMPLATES if f not in ("vise", "chuck")]):
            m = family(v.family)
            if m["outcome"] == "passed":
                os_.append(option(pid, m, p))
                if os_[-1].route == "adapt":
                    break
        sp = [o for o in os_ if o.route == "special"]
        why["adapt"] = "现成的件夹不住，至少要专做：" + "、".join(w for w, _, _ in min(sp, key=lambda o: len(o.make)).make) if sp else "十族夹法都没有成的"

    def lugs() -> None:
        t = lug(pid, step)
        if t["verdict"] == "passed" and t["chosen"]["added"] <= 1:
            os_.append(_lug_option(pid, t, p))
        else:
            why["lug"] = _lug_why(t)
    run = {"ready": ready, "plate": plate, "adapt": adapt, "lug": lugs, "special": adapt}
    for r in [*order, *RT.ROUTES]:
        b = RT.pick(os_)
        if b and list(RT.ROUTES).index(r) >= list(RT.ROUTES).index(b.route) or run[r] in done:
            continue
        done.add(run[r])
        run[r]()
        say(f"  {RT.ROUTES[r]}：" + ("走得通" if any(o.route == r for o in os_) else why.get(r, "没成")))
    b = RT.pick(os_)
    return {"format": "fixture-route-one/1", "id": pid, "near": [n.id for n in near], "guess": order[0], **_told(b, os_), "skipped": RT.explain(b, why), "seconds": round(time.perf_counter() - t0, 1)}


def _told(b: RT.Option | None, os_: list[RT.Option]) -> dict:
    if b is None:
        return {"route": None}
    return {"route": b.route, "family": b.family, "s_star": b.s_star, "holes": b.holes, "make": [list(m) for m in b.make], "kit": dict(b.kit), "notes": list(b.notes),
            "also": sorted({o.route for o in os_} - {b.route}, key=list(RT.ROUTES).index)}


def _lug_option(pid: str, t: dict, p: dict) -> RT.Option:
    return option(pid, t["method"], p, "lug", (f"料多 {t['chosen']['added']:.0%}", f"{len(t['chosen']['boxes'])} 只工艺耳，厚 {t['chosen']['thick_mm']:g} mm"), "工艺耳")


def _lug_why(t: dict) -> str:
    return f"做得成，可是加的料是零件自己的 {t['chosen']['added']:.1f} 倍" if t["verdict"] == "passed" else RD.why_not(t)


def least(rows: list[dict], ways: dict[str, list[list[str]]]) -> dict:
    """按推荐的路，最少备多少种常备件（不含螺柱）"""
    n = len({t for w in ways.values() for s in w for t in s})
    got = K.cover(ways, n)
    curve = [{"n": k, "parts": len(K.cover(ways, k)["parts"])} for k in (5, 10, 15, 20, 25, 30) if k < len(got["kit"])]
    return {"parts": len(ways), "n": len(got["kit"]), "optimal": got["optimal"], "kit": got["kit"], "curve": curve}


def guesses(route: dict[str, str], k: int = CB.K) -> dict:
    """去掉自己、只看别的案例，头一次就猜对几件；对照是总猜最多的那条路（也不看自己）"""
    fs = {c["id"]: c["features"] for c in json.loads((ME.HOME.parent / "cards.json").read_text(encoding="utf-8"))["cards"]}
    ids, rows = [i for i in route if i in fs], []
    from collections import Counter
    for i in ids:
        rest = {j: r for j, r in route.items() if j != i and j in fs}
        c = Counter(rest.values())
        order = sorted(c, key=lambda r: (-c[r], r))
        near = sorted((CB.distance(fs[i], fs[j]), j) for j in rest)[:k]
        g = RT.guess([(j, d) for d, j in near], rest, list(RT.ROUTES))
        rows.append({"id": i, "route": route[i], "guess": g[0], "tries": g.index(route[i]) + 1 if route[i] in g else None, "common": order[0]})
    return {"parts": len(rows), "first": sum(r["guess"] == r["route"] for r in rows), "common_first": sum(r["common"] == r["route"] for r in rows), "rows": rows}


def build() -> dict:
    p, rows, ways, specials = TK.params(), [], {}, set()
    for i, c in cards().items():
        os_, why = options(i, c, p)
        b = RT.pick(os_)
        r = {"id": i} | _told(b, os_)
        if b:
            same = [o for o in os_ if o.route == b.route and len(o.make) == len(b.make)]
            if b.route != "special":
                ways[i] = [[t for t in o.kit if not t.startswith("stud-")] for o in same if o.kit] or [[]]
            specials |= {m[0] for m in b.make} if b.route == "special" else set()
        rows.append(r | {"skipped": RT.explain(b, why)})
    n = {k: sum(r["route"] == k for r in rows) for k in RT.ROUTES} | {"none": sum(r["route"] is None for r in rows)}
    return {"format": "fixture-route/1", "parts": len(rows), "routes": n, "nothing_made": sum(n[k] for k in RT.NOTHING_MADE), "guess": guesses({r["id"]: r["route"] for r in rows if r["route"]}),
            "least": least(rows, ways), "special_kinds": len(specials), "rows": rows}


def markdown(d: dict) -> str:
    n, out = d["routes"], ["# 每个零件走哪条路", "", f"{d['parts']} 个零件，由 `python -m tools.fixture_m1.route` 生成。便宜的路在前，头一条走得通的就是推荐（ADR-0260 S34）。载荷是示意值。", "", "| 路 | 件数 |", "|---|---|"]
    out += [f"| {v} | {n[k]} |" for k, v in RT.ROUTES.items()] + [f"| 都不行 | {n['none']} |", ""]
    e = d["least"]
    out += [f"除去专用件，其余 {e['parts']} 件最少备 {e['n']} 种常备件（螺柱另算）。只备最值的 10 种，能夹 {next(c['parts'] for c in e['curve'] if c['n'] == 10)} 件。", ""]
    for k, v in [*RT.ROUTES.items(), (None, "都不行")]:
        out += [f"## {v}", "", "| 零件 | 做法 | 夹得住几倍 | 要做什么 | 前面的路为什么不行 |", "|---|---|---|---|---|"]
        for r in (r for r in d["rows"] if r["route"] == k):
            do = "、".join([w for w, *_ in r.get("make", [])] + ([f"板上打 {r['holes']} 个孔"] if r.get("holes") else []) + r.get("notes", [])) or "不用"
            out.append(f"| {r['id']} | {I.TEMPLATES.get(r['family'], r['family']) if k else '—'} | {r['s_star'] if k else '—'} | {do if k else '—'} | " + "；".join(f"{RT.ROUTES[x['route']]}（{x['why']}）" for x in r["skipped"]).replace("|", "/") + " |")
        out.append("")
    return "\n".join(out)


def main() -> int:
    if sys.argv[1:2] == ["lug"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            f = HOME / "lug" / f"{pid}.json"
            if not f.exists():
                I._write(f, r := lug(pid, step))
                print(pid, r["verdict"], r.get("chosen", {}).get("added"), RD.why_not(r) if r["verdict"] != "passed" else r["method"]["s_star"], r["seconds"], flush=True)
        return 0
    if sys.argv[1:2] == ["std"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            f = HOME / "std" / f"{pid}.json"
            if f.exists():
                continue
            r = std(pid, step)
            I._write(f, r)
            m = r.get("method") or r["tried"][-1]
            print(pid, r["verdict"], m["thread"], m["outcome"], m.get("s_star"), (m.get("why") or [""])[0][:60], r["seconds"], flush=True)
        return 0
    if sys.argv[1:2] == ["one"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            I._write(HOME / "new" / f"{pid}.json", r := one(pid, step))
            print(f"{pid}：{RT.ROUTES.get(r['route'], '没有路')}，{r['seconds']:g} 秒")
        return 0
    d = build()
    I._write(HOME / "route.json", d)
    (HOME / "README.md").write_text(markdown(d), encoding="utf-8")
    print({k: v for k, v in d.items() if k not in ("rows", "guess", "least")}, {k: v for k, v in d["guess"].items() if k != "rows"}, {k: v for k, v in d["least"].items() if k != "kit"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

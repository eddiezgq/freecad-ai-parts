"""库自己长（ADR-0260 S31）：过关的零件按先后重放，比三种做法——S30 的做法、孔位落在格点上、再加补货单。

    python -m tools.fixture_m1.grow run 零件=STEP…     # 补跑每件的几种摆法，写 examples/fixtures/kit/grow/零件.json
    python -m tools.fixture_m1.grow                    # 重放，写 examples/fixtures/kit/grow.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from engine.fixture import endparts as EP
from engine.fixture import restock as RS
from engine.fixture import shelf as SH
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import kit as TK
from tools.fixture_m1 import methods as ME

ROOT = Path(__file__).resolve().parents[2]
HOME = TK.HOME / "grow"
BATCHES = ("blind-s25", "blind-s26", "blind-s27", "blind-s28", "blind-s30")


def runs(pid: str, step: str) -> dict:
    """一件的几种摆法。plain：S30 的做法（柱、支承只用系列高度；“压在厚实处”再试一次不做销的）；grid：孔位落在格点上"""
    d = json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))
    g = json.loads((ROOT / d["geometry"]).read_text(encoding="utf-8"))
    p = TK.HOME / "parts" / f"{pid}.json"
    if p.exists():
        plain = json.loads(p.read_text(encoding="utf-8"))["methods"]
    else:
        plain = TK.rerun(pid, step)["methods"]
    out = {"format": "fixture-kit-grow-part/1", "id": pid, "geometry": d["geometry"], "plain": [] if p.exists() else plain, "grid": []}
    site = next((m for m in plain if m["family"] == "site" and m["outcome"] == "passed"), None)
    if site is None:
        return out
    with I.solid(step, None), EP.kit_only():
        if any(b.split("fap-design.")[-1].startswith(("pn", "np-", "pin", "spigot")) for b in site["bom"]):
            with I.AU.no_pins():
                out["plain"].append({**TK.row(d["geometry"], step, "site", g), "no_pins": True})
        with EP.on_grid():
            first = TK.row(d["geometry"], step, "site", g)
            out["grid"].append(first)
            if first["outcome"] != "passed" or any("销座" in h[3] or "托板" in h[3] for h in first.get("plate", {}).get("holes", [])):
                with I.AU.no_pins():
                    out["grid"].append({**TK.row(d["geometry"], step, "site", g), "no_pins": True})
    return out


def order() -> list[tuple[str, list[str]]]:
    """[(批, 零件)]：语料零件先，再按五批盲测的次序；没过关的不算"""
    ok = {p.stem for p in (TK.HOME / "parts").glob("*.json")} | {p.stem for p in HOME.glob("*.json")}
    lists = [(b, [p["id"] for p in json.loads((ROOT / f"examples/fixtures/{b}/list.json").read_text(encoding="utf-8"))["parts"]]) for b in BATCHES]
    later = {i for _b, ids in lists for i in ids}
    return [("start", sorted(ok - later)), *((b, [i for i in ids if i in ok]) for b, ids in lists)]


def ways(pid: str) -> tuple[list[dict], list[dict]]:
    """(S30 的做法有哪几套, 落在格点上的有哪几套)，只要过关的"""
    a, b = TK.HOME / "parts" / f"{pid}.json", HOME / f"{pid}.json"
    x = json.loads(b.read_text(encoding="utf-8")) if b.exists() else {"plain": [], "grid": []}
    plain = [*(json.loads(a.read_text(encoding="utf-8"))["methods"] if a.exists() else []), *x["plain"]]
    return ([m for m in plain if m["outcome"] == "passed"], [m for m in x["grid"] if m["outcome"] == "passed"])


def replay(parts: list[tuple[str, list[str]]], pick, buy: bool) -> dict:
    """从空架子起，一件一件来：每件挑新做最少的那套，做完上架。buy：每批做完补一次货，只看已经做过的。
    pick(零件) → 有哪几套可挑"""
    p = TK.params()
    shelf: dict = {"format": SH.FORMAT, "kit": {}, "plates": []}
    used, rows, bought = [], [], []
    series = {"sp": p["side_post_heights_mm"], "rp": p["rest_post_heights_mm"], "hb": list(TK.F.FLAT_HEIGHTS), "pin": p["pin_std_mm"]}
    for b, ids in parts:
        for i in ids:
            opts = [(SH.need(i, m["bom"], m.get("plate"), shelf, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"]), m) for m in pick(i)]
            x, m = min(opts, key=lambda o: SH.key(o[0], o[1]["s_star"]))
            shelf = SH.use(shelf, i, x, m.get("plate"))
            used.append(SH.wants(m["bom"], p["pin_od_max_mm"], p["pin_std_mm"])[TK.K.STOCK])
            rows.append({"batch": b, "id": i, "family": m["family"], "n": x["n"], "holes": x["holes"], "plate": x.get("plate", {}).get("plate"), "new_plate": bool(x.get("plate", {}).get("new")), "make": x["make"]})
        if buy:
            todo = RS.order(used, shelf, series, p["restock_ahead"], p["restock_near"], p["restock_min_use"])
            shelf = RS.stocked(shelf, todo)
            bought += [{"after": b, **r} for r in todo]
    for r in bought:                                               # 补进来的，后面哪几件用上了
        n = next(k for k, q in enumerate(parts) if q[0] == r["after"]) + 1
        after = {i for _b, ids in parts[n:] for i in ids}
        r["used_by"] = [q["id"] for q, u in zip(rows, used, strict=True) if q["id"] in after and r["what"] in u]
    five = [r for r in rows if r["batch"] != "start"]
    return {"rows": rows, "bought": bought, "shelf": shelf, "sum": {"parts": len(five), "new": sum(r["n"] for r in five), "holes": sum(r["holes"] for r in five), "new_plates": sum(r["new_plate"] for r in five),
            "nothing_new": sum(r["n"] == 0 for r in five), "no_plate": sum(r["plate"] is None for r in five), "bought": len(bought), "bought_used": sum(bool(r["used_by"]) for r in bought),
            "by_batch": {b: [sum(r["n"] for r in rows if r["batch"] == b), sum(r["holes"] for r in rows if r["batch"] == b)] for b, _ in parts}}}


def summary() -> dict:
    parts, w = order(), {}
    parts = [(b, [i for i in ids if any(w.setdefault(i, ways(i)))]) for b, ids in parts]
    s30 = lambda i: w[i][0]
    grid = lambda i: [*w[i][1], *w[i][0]]
    return {"format": "fixture-kit-grow/1", "s30": replay(parts, s30, False), "grid": replay(parts, grid, False), "both": replay(parts, grid, True)}


def main() -> int:
    if sys.argv[1:2] == ["run"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            out = HOME / f"{pid}.json"
            if out.exists():
                continue
            r = runs(pid, step)
            I._write(out, r)
            say = lambda ms: [(m["family"], m["outcome"], m.get("s_star"), len(m.get("plate", {}).get("holes", [])), round(m["seconds"])) for m in ms]
            print(pid, "plain", say(r["plain"]), "grid", say(r["grid"]), flush=True)
        return 0
    d = summary()
    I._write(TK.HOME / "grow.json", d)
    for k in ("s30", "grid", "both"):
        print(k, d[k]["sum"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""库自己长（ADR-0260 S31）：过关的零件按先后重放，比三种做法——S30 的做法、按现有底板重选点、再加补货单。

    python -m tools.fixture_m1.grow plain 零件=STEP…       # S30 的做法补齐，写 examples/fixtures/kit/grow/plain/
    python -m tools.fixture_m1.grow arm fit|both 零件=STEP…  # 一件一件按当时的底板重选点，写 grow/fit/、grow/both/
    python -m tools.fixture_m1.grow                        # 重放三种做法，写 examples/fixtures/kit/grow.json
"""

from __future__ import annotations

import contextlib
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


def _pinned(m: dict) -> bool:
    """靠照零件孔做的销、照外形做的托板定位"""
    return any(b.split("fap-design.")[-1].startswith(("ps-", "np-")) for b in m.get("bom", {}))


def plain(pid: str, step: str) -> dict:
    """S30 的做法补齐：第五批没有按系列高度重套过的补上；“压在厚实处”靠销成了的，再试一次不做销的"""
    d = json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))
    g, p = json.loads((ROOT / d["geometry"]).read_text(encoding="utf-8")), TK.HOME / "parts" / f"{pid}.json"
    was = json.loads(p.read_text(encoding="utf-8"))["methods"] if p.exists() else []
    with EP.quick():
        new = [] if p.exists() else TK.rerun(pid, step)["methods"]
    site = next((m for m in [*was, *new] if m["family"] == "site" and m["outcome"] == "passed"), None)
    if site and _pinned(site):
        with I.solid(step, None), EP.kit_only(), EP.quick(), I.AU.no_pins():
            new.append({**TK.row(d["geometry"], step, "site", g), "no_pins": True})
    return {"format": "fixture-kit-grow-part/1", "id": pid, "geometry": d["geometry"], "methods": new}


def fitted(pid: str, step: str, plates: list) -> list[dict]:
    """“压在厚实处”按现在的底板重选点：孔落在格点上，先凑现成的孔"""
    d = json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))
    g, out = json.loads((ROOT / d["geometry"]).read_text(encoding="utf-8")), []
    with I.solid(step, None), EP.kit_only(), EP.quick(0.8), EP.on_grid(plates):
        for bare in (False, True):
            if bare and out[0]["outcome"] == "passed" and not _pinned(out[0]):
                break
            with I.AU.no_pins() if bare else contextlib.nullcontext():
                out.append({**TK.row(d["geometry"], step, "site", g), **({"no_pins": True} if bare else {})})
    return out


def order() -> list[tuple[str, list[str]]]:
    """[(批, 零件)]：语料零件先，再按五批盲测的次序；没过关的不算"""
    ok = {p.stem for p in (TK.HOME / "parts").glob("*.json")} | {p.stem for p in (HOME / "plain").glob("*.json")}
    lists = [(b, [p["id"] for p in json.loads((ROOT / f"examples/fixtures/{b}/list.json").read_text(encoding="utf-8"))["parts"]]) for b in BATCHES]
    later = {i for _b, ids in lists for i in ids}
    got = [("start", sorted(ok - later)), *((b, [i for i in ids if i in ok]) for b, ids in lists)]
    return [(b, [i for i in ids if ways(i)]) for b, ids in got]


def ways(pid: str) -> list[dict]:
    """S30 的做法有哪几套过关"""
    out = []
    for p in (TK.HOME / "parts" / f"{pid}.json", HOME / "plain" / f"{pid}.json"):
        out += json.loads(p.read_text(encoding="utf-8"))["methods"] if p.exists() else []
    return [m for m in out if m["outcome"] == "passed"]


def replay(arm: str, steps: dict[str, str] | None = None, say=lambda *a: None) -> dict:
    """从空架子起，一件一件来：每件挑新做最少的那套，做完上架。
    s30：S30 的做法；fit：再按现在的底板重选一次点；both：同 fit，每批做完补一次货，只看已经做过的。
    重选点的结果存在 grow/做法/零件.json，有就直接用；没有又没给零件文件就报错"""
    p = TK.params()
    need = lambda i, m, shelf: SH.need(i, m["bom"], m.get("plate"), shelf, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"])
    shelf: dict = {"format": SH.FORMAT, "kit": {}, "plates": []}
    used, rows, bought = [], [], []
    series = {"sp": p["side_post_heights_mm"], "rp": p["rest_post_heights_mm"], "hb": list(TK.F.FLAT_HEIGHTS), "pin": p["pin_std_mm"]}
    parts = order()
    for b, ids in parts:
        for i in ids:
            ms = ways(i)
            opts = [(need(i, m, shelf), m) for m in ms]
            if arm != "s30" and min(x["n"] + x["holes"] for x, _m in opts) and any(m["family"] == "site" for m in ms):
                f = HOME / arm / f"{i}.json"
                if not f.exists():
                    if steps is None:
                        raise FileNotFoundError(f)
                    I._write(f, {"format": "fixture-kit-grow-part/1", "id": i, "geometry": json.loads((ME.HOME / f"{i}.json").read_text(encoding="utf-8"))["geometry"], "methods": fitted(i, steps[i], shelf["plates"])})
                opts += [(need(i, m, shelf), {**m, "fitted": True}) for m in json.loads(f.read_text(encoding="utf-8"))["methods"] if m["outcome"] == "passed"]
            x, m = min(opts, key=lambda o: SH.key(o[0], o[1]["s_star"]))
            shelf = SH.use(shelf, i, x, m.get("plate"))
            used.append(SH.wants(m["bom"], p["pin_od_max_mm"], p["pin_std_mm"])[TK.K.STOCK])
            rows.append({"batch": b, "id": i, "family": m["family"], **({"fitted": True} if m.get("fitted") else {}), "n": x["n"], "holes": x["holes"], "plate": x.get("plate", {}).get("plate"), "new_plate": bool(x.get("plate", {}).get("new")), "make": x["make"]})
            say(arm, b, i, [(o["family"], bool(o.get("fitted")), y["n"], y["holes"]) for y, o in opts], "→", m["family"], bool(m.get("fitted")), x["n"], x["holes"])
        if arm == "both":
            todo = RS.order(used, shelf, series, p["restock_ahead"], p["restock_near"], p["restock_min_use"])
            shelf = RS.stocked(shelf, todo)
            bought += [{"after": b, **r} for r in todo]
            say("补货", b, [(r["what"], r["count"], r["expect"]) for r in todo])
    for r in bought:                                               # 补进来的，后面哪几件用上了
        after = {i for _b, ids in parts[next(k for k, q in enumerate(parts) if q[0] == r["after"]) + 1:] for i in ids}
        r["used_by"] = [q["id"] for q, u in zip(rows, used, strict=True) if q["id"] in after and r["what"] in u]
    five = [r for r in rows if r["batch"] != "start"]
    return {"rows": rows, "bought": bought, "shelf": shelf, "sum": {"parts": len(five), "new": sum(r["n"] for r in five), "holes": sum(r["holes"] for r in five), "new_plates": sum(r["new_plate"] for r in five),
            "nothing_new": sum(r["n"] == 0 for r in five), "no_plate": sum(r["plate"] is None for r in five), "bought": len(bought), "bought_used": sum(bool(r["used_by"]) for r in bought),
            "by_batch": {b: [sum(r["n"] for r in rows if r["batch"] == b), sum(r["holes"] for r in rows if r["batch"] == b)] for b, _ in parts}}}


def main() -> int:
    say = lambda *a: print(*a, flush=True)
    if sys.argv[1:2] == ["plain"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            out = HOME / "plain" / f"{pid}.json"
            if not out.exists():
                r = plain(pid, step)
                if r["methods"]:
                    I._write(out, r)
                say(pid, [(m["family"], m["outcome"], m.get("s_star"), round(m["seconds"])) for m in r["methods"]])
        return 0
    if sys.argv[1:2] == ["arm"]:
        say(replay(sys.argv[2], dict(a.split("=", 1) for a in sys.argv[3:]), say)["sum"])
        return 0
    d = {"format": "fixture-kit-grow/1", **{k: replay(k) for k in ("s30", "fit", "both")}}
    I._write(TK.HOME / "grow.json", d)
    for k in ("s30", "fit", "both"):
        say(k, d[k]["sum"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

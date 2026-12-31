"""零件 × 夹法矩阵（ADR-0260 S28）：每个零件把各族模板全套一遍，不是头一个成了就停。没过的也记原因。

    python -m tools.fixture_m1.methods <零件编号>=<零件.step> …        # 写 examples/fixtures/casebase/methods/<编号>.json，已有的跳过

过关的标准和送件一样：夹得住、压不坏都过。这里只记事实，不排先后；排先后在 engine/fixture/casebase.py。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import chuck as CH
from tools.fixture_m1 import intake as I

HOME = ROOT / "examples/fixtures/casebase/methods"
CAP_S = 420.0                     # 一族最多套这么久；送件时各族合起来也只有 600 秒


def geometry_of(pid: str, step: str) -> str:
    """零件几何：送过件的用送件时读的，别的用语料里的；都没有各面范围（旧格式）就重读一遍，存在矩阵旁边"""
    from tools.fixture_m1.part_families import corpus
    old = {n: g for n, g, _ in corpus()}
    for p in (I.HOME / pid / "geometry.json", ROOT / old[pid] if pid in old else None):
        if p and p.exists() and all("bbox_mm" in f for f in json.loads(p.read_text(encoding="utf-8"))["faces"] if f["surface"] == "cylinder"):
            return I._rel(p)
    out = HOME.parent / "geometry" / f"{pid}.json"
    if not out.exists():
        got = I.timed(600, I._read, step, f"案例库重读 {pid}")
        if "geometry" not in (got.get("value") or {}):
            raise ValueError(f"{pid}：读不出单个实体")
        I._write(out, got["value"]["geometry"], None)
    return I._rel(out)


def pieces(auto: dict) -> dict:
    """用了几件：总件数、其中要自己做的"""
    bom = ((auto["runs"].get("real") or {}).get("assembly") or {}).get("bom") or {}
    return {"pieces": sum(bom.values()), "made": sum(n for k, n in bom.items() if ".fap-design." in k or not k.startswith("fixture_element.")), "elements": sorted(bom)}


def one(gpath: str, step: str, family: str, cap: float = CAP_S) -> tuple[dict, dict | None]:
    """套一族：(结果, 自动方案)。三爪卡盘夹得住、却会把零件压坏的，换扇形爪再算一次（ADR-0260 S38）"""
    r, auto = _one(gpath, step, family, cap)
    if family == "chuck" and r["outcome"] == "crushed" and not CH.FULL:
        with CH.full_grip():
            again, auto2 = _one(gpath, step, family, cap)
        if again["outcome"] == "passed":
            return again | {"seconds": round(r["seconds"] + again["seconds"], 1)}, auto2
    return r, auto


def _one(gpath: str, step: str, family: str, cap: float) -> tuple[dict, dict | None]:
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    got = I.timed(cap, I._template, gpath, family)
    r: dict = {"family": family, "seconds": got["seconds"]}
    if got.get("timeout"):
        return r | {"outcome": "timeout"}, None
    if "error" in got:
        return r | {"outcome": "error", "why": [got["error"]]}, None
    auto = got["value"]
    r |= I.fit(auto, g, family)
    if r["outcome"] != "passed":
        return r, auto
    c = I.crusher(step, None)(auto, g, float("inf"))
    auto["runs"]["real"]["crush"] = c
    r["seconds"] = round(r["seconds"] + c.get("seconds", 0.0), 1)
    r["torque"] = [c.get("torque_low"), c.get("torque_high")]
    if c["status"] != "pass":
        r |= {"outcome": "crushed" if c["status"] == "fail" else "unknown", "why": [I.KR.say(c)]}
    return r | pieces(auto), auto


def main() -> int:
    for a in sys.argv[1:]:
        pid, _, step = a.partition("=")
        out = HOME / f"{pid}.json"
        if out.exists():
            continue
        gpath = geometry_of(pid, step)
        rows = []
        with I.solid(step, None):
            for f in I.TEMPLATES:
                rows.append(one(gpath, step, f)[0])
        I._write(out, {"format": "fixture-methods/1", "id": pid, "geometry": gpath, "methods": rows})
        print(pid, {r["family"]: (r["outcome"][:4], r.get("s_star"), r.get("torque")) for r in rows if r.get("s_star") or r["outcome"] == "passed"}, f"{sum(r['seconds'] for r in rows):.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

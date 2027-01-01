"""常备件（ADR-0260 S29）：元件编号 → 实物；只备 N 种时最多能夹几个零件；几个零件的孔并到几块底板上。

纯函数：不联网、不调 AI、不读写文件（规则在 schema/rules/fixture-kit.json，由调用方给）。
- **按实物数**：压板编号里带着调节位置，压板体相同就是同一种；销座和销是两件，座按外径、高度算；
- **三类**：stock 常备件（反复用）、blank 坯料（按零件加工）、part 专用件（跟着零件做）；
- **覆盖**：每个零件有几种过关的做法，一种做法要的常备件全在备的里面才算能夹。用 CP-SAT 求精确解；
- **底板共用**：成组底板（groupplate）的规则，先放大的、挑新打孔最少的位置；结果交给 groupplate.problems 从头再查。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence

import numpy as np

from engine.fixture import family as F
from engine.fixture import groupplate as GP

PRE = "fixture_element.fap-design."
STOCK, BLANK, PART = "stock", "blank", "part"
TIME_S = 60.0                # 求解器的确定性时间上限
_KIND = {"css": STOCK, "hb": STOCK, "sp": STOCK, "rp": STOCK, "pp": STOCK, "dbp": BLANK, "sjv": BLANK, "sjc": BLANK}


def bodies(cid: str, pin_od_max: float) -> list[tuple[str, str]]:
    """一个元件编号是哪几样实物：[(类, 实物名)]。库里的目录件是常备件；认不出的自研件按专用件算（只会少算常备件的本事）"""
    if not cid.startswith(PRE):
        return [(STOCK if cid.startswith("fixture_element.") else PART, cid.split(".", 1)[-1])]
    s = cid[len(PRE):]
    k = s.split("-")[0]
    if k == "css":
        return [(STOCK, F.strap_body(cid).rsplit(".", 1)[-1])]
    if k == "ps":
        m = re.match(r"ps-(m\d+)-([cr])([\d.]+)-od([\d.]+)x([\d.]+?)-[0-9a-f]{8}$", s)
        pin = f"pin-{m[2]}{m[3]}"
        if float(m[3]) > pin_od_max:
            return [(PART, f"spigot-{m[1]}-{m[3]}")]
        return [(STOCK, f"seat-{m[1]}-od{m[4]}x{m[5]}"), (PART, pin)]
    if k in ("ls", "lsw", "lsu"):                                   # 穿过零件的孔锁紧的螺钉、平垫圈（ADR-0260 S41）：标准件
        m = re.match(r"ls[wu]?-(m\d+(?:p[\d.]+)?)x([\d.]+?)-[0-9a-f]{8}$", s)
        return [(STOCK, f"screw-{m[1]}x{m[2]}"), *([(STOCK, f"washer-{m[1]}")] if k == "lsw" else [])]
    if k == "dbp":
        return [(BLANK, s)]
    if k in _KIND:
        return [(_KIND[k], re.sub(r"-[0-9a-f]{8}$", "", s))]
    return [(PART, s)]


def split(bom: Mapping[str, int], pin_od_max: float) -> dict[str, dict[str, int]]:
    """元件清单 → {类: {实物: 件数}}"""
    out: dict[str, dict[str, int]] = {STOCK: {}, BLANK: {}, PART: {}}
    for cid, n in bom.items():
        for c, b in bodies(cid, pin_od_max):
            out[c][b] = out[c].get(b, 0) + n
    return {c: dict(sorted(v.items())) for c, v in out.items()}


# ---------------------------------------------------------------- 备 N 种能夹几件
def cover(ways: Mapping[str, Sequence[Sequence[str]]], n: int, must: Sequence[str] = ()) -> dict:
    """ways：零件 → 几种做法，每种做法要的常备件；n：最多备几种；must：一定要备的。
    返回 {parts: 能夹的零件, kit: 备哪些, best: 上界, optimal}。能夹的零件最多，其次备的种数最少"""
    from ortools.sat.python import cp_model
    types = sorted({t for w in ways.values() for s in w for t in s} | set(must))
    m = cp_model.CpModel()
    y = {t: m.NewBoolVar(t) for t in types}
    x = {}
    for p, w in ways.items():
        vs = []
        for i, s in enumerate(w):
            v = m.NewBoolVar(f"{p}/{i}")
            for t in set(s):
                m.AddImplication(v, y[t])
            vs.append(v)
        x[p] = m.NewBoolVar(p)
        m.Add(sum(vs) >= x[p])
    for t in must:
        m.Add(y[t] == 1)
    m.Add(sum(y.values()) <= n)
    m.Maximize((len(types) + 1) * sum(x.values()) - sum(y.values()))
    s = cp_model.CpSolver()
    s.parameters.max_deterministic_time, s.parameters.num_workers, s.parameters.random_seed = TIME_S, 1, 0
    st = s.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError(f"没解出来：一定要备的有 {len(set(must))} 种，只许备 {n} 种")
    kit = [t for t in types if s.Value(y[t])]
    return {"parts": covered(ways, kit), "kit": kit, "best": min(len(ways), math.floor((s.BestObjectiveBound() + len(types)) / (len(types) + 1))), "optimal": st == cp_model.OPTIMAL}


def covered(ways: Mapping[str, Sequence[Sequence[str]]], kit: Sequence[str]) -> list[str]:
    """备了这些，能夹哪些零件"""
    have = set(kit)
    return sorted(p for p, w in ways.items() if any(set(s) <= have for s in w))


# ---------------------------------------------------------------- 底板共用
def _best(f: GP.Fixture, sh: GP.Shared, step: float, turns: Sequence[int]) -> tuple[int, float, GP.Spot] | None:
    """这套夹具放哪儿新打的孔最少（同 groupplate.best_spot 的规则，整批一起算）。返回 (新孔数, 挪多远, 位置)"""
    H = np.array([h[:2] for h in sh.holes], float).reshape(-1, 2)
    bore = np.array([math.nan if h[2] is None else h[2] for h in sh.holes], float)
    G = np.array([(h.x, h.y) for h in f.holes], float)
    gb = np.array([math.nan if h.bore is None else h.bore for h in f.holes], float)
    d, hx, hy, best = sh.d, sh.size[0] / 2, sh.size[1] / 2, None
    for turn in turns:
        ax, bx, ay, by = GP._span(f, turn, sh.size)
        if ax > bx + 1e-6 or ay > by + 1e-6:
            continue
        g = G * (-1.0 if turn == 180 else 1.0)
        xs, ys = np.arange(ax, bx + 1e-6, step), np.arange(ay, by + 1e-6, step)
        c = np.array([(a, b) for a in xs for b in ys], float).reshape(-1, 2)
        if len(H):
            c = np.vstack([(H[:, None] - g[None]).reshape(-1, 2), c])
        c = np.round(c, 3)
        c = c[(c[:, 0] >= ax - 1e-6) & (c[:, 0] <= bx + 1e-6) & (c[:, 1] >= ay - 1e-6) & (c[:, 1] <= by + 1e-6)]
        for part in np.array_split(c, max(1, len(c) // 4000)):
            P = part[:, None] + g[None]                                              # 候选 × 孔 × 2
            ok = (np.abs(P[..., 0]) <= hx - 2 * d + 1e-6).all(1) & (np.abs(P[..., 1]) <= hy - 2 * d + 1e-6).all(1)
            new = np.full(len(part), len(g))
            if len(H):
                D = np.hypot(P[:, :, None, 0] - H[None, None, :, 0], P[:, :, None, 1] - H[None, None, :, 1])
                same = D <= GP.SAME_MM
                ok &= (same | (D >= 2 * d - 1e-6)).all((1, 2))
                clash = same & ~np.isnan(gb)[None, :, None] & ~np.isnan(bore)[None, None, :] & (gb[None, :, None] != bore[None, None, :])
                ok &= ~clash.any((1, 2))
                new = len(g) - same.any(2).sum(1)
            for x, y, r in sh.feet:                                                  # 别的零件的脚不许踩这套的孔
                ok &= (np.hypot(P[..., 0] - x, P[..., 1] - y) >= r - 1e-6).all(1)
            if len(H):
                for x, y, r in f.feet:                                               # 这套的脚不许踩板上的孔
                    s = -1.0 if turn == 180 else 1.0
                    ok &= (np.hypot(part[:, None, 0] + s * x - H[None, :, 0], part[:, None, 1] + s * y - H[None, :, 1]) >= r - 1e-6).all(1)
            if ok.any():
                far = np.hypot(part[:, 0], part[:, 1])
                k = min(np.flatnonzero(ok), key=lambda i: (new[i], round(far[i], 3), part[i][0], part[i][1]))
                got = (int(new[k]), round(float(far[k]), 3), GP.Spot(f.id, turn, float(part[k][0]), float(part[k][1])))
                if best is None or got[:2] < best[:2]:
                    best = got
    return best


def plates(fixtures: Sequence[GP.Fixture], size: tuple[float, float], d: float, step: float = 5.0) -> tuple[list[GP.Shared], list[str]]:
    """把这些夹具的孔并到尽量少的同一档底板上：占地大的先放，每套放到新打孔最少的那块板上；先都不转，哪块都放不下才许转 180°（转了加工程序要跟着转、操作的人要换边），再不行才起一块新的。
    不保证块数最少。返回 (底板, 单独一块也放不下的)"""
    area = lambda f: (f.box[2] - f.box[0]) * (f.box[3] - f.box[1])
    out, bad = [], []
    for f in sorted(fixtures, key=lambda f: (-area(f), f.id)):
        got = None
        for turns in ((0,), (180,)):
            got = got or min(((b[0], b[1], k, b[2]) for k, sh in enumerate(out) if (b := _best(f, sh, step, turns)) is not None), default=None)
        if got is None:
            sh = GP.Shared(tuple(size), d)
            b = _best(f, sh, step, (0,))
            if b is None:
                bad.append(f.id)
                continue
            out.append(sh)
            got = (b[0], b[1], len(out) - 1, b[2])
        GP._add(out[got[2]], f, got[3])
    return out, bad


__all__ = ["BLANK", "PART", "STOCK", "bodies", "cover", "covered", "plates", "split"]

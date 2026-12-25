"""装夹码与分族（ADR-0256 T2）。纯函数：只读规则表 schema/rules/clamp-code.json（判据、档位、骨架）和零件几何、
T1 的识别结果；不联网、不调 AI。

装夹码四项：外形大类（按规则表的顺序判，先中先定）、定位方式（T1 装夹候选的种类，按表里的顺序写代号）、
可对夹方向数（大平面候选里法向相反的平行平面对数）、尺寸档（有向外包最长边）。装夹码相同为一族；
方案骨架按首选定位方式查表（零件有的、在该大类首选顺序里最靠前的那种）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache
from pathlib import Path

from engine.fixture import topology as T

ROOT = Path(__file__).resolve().parents[2]
AXIS_COS = 0.99          # 轴线“沿”有向外包某条边：夹角不超过约 8°（最优有向外包按三角网格求，与零件的真轴差零点几度）；
                         # 数值容差、不是分类判据，所以留在代码里（判据都在规则表）


@cache
def table() -> dict:
    return json.loads((ROOT / "schema" / "rules" / "clamp-code.json").read_text(encoding="utf-8"))


def _p(tab: Mapping, k: str) -> float:
    return float(tab["params"][k]["value"])


def _along(d, a) -> bool:
    return abs(sum(x * y for x, y in zip(d, a))) >= AXIS_COS


def measures(geom: Mapping, rec: Mapping | None = None) -> dict:
    """判大类用到的量：有向外包三边、边长比、实心度、平均壁厚（2V / A）"""
    if "obb" not in geom:
        raise ValueError("零件几何没有有向外包（obb）：用 extract_part_occ.py --edges 补")
    L, M, S = geom["obb"]["size_mm"]
    area = sum(f["area_mm2"] for f in geom["faces"])
    vol = float(geom["volume_mm3"])
    t = 2 * vol / area if area > 0 else 0.0
    return {"L": L, "M": M, "S": S, "lm": L / M, "sm": S / M, "fill": vol / (L * M * S), "t_mean_mm": t, "ts": t / S}


def _round_groups(rec: Mapping) -> list[dict]:
    return [f for f in rec["features"] if f["kind"] in ("hole", "boss")]


def shape_class(geom: Mapping, rec: Mapping, tab: Mapping | None = None) -> tuple[str, list[str]]:
    """返回 (大类 id, 判的理由)"""
    tab = tab or table()
    m = measures(geom, rec)
    ax = geom["obb"]["axes"]
    L, M, S = m["L"], m["M"], m["S"]
    eq = _p(tab, "equal_tol")
    rounds = _round_groups(rec)
    why = [f"有向外包 {L:.1f} × {M:.1f} × {S:.1f} mm，实心度 {m['fill']:.2f}，平均壁厚 {m['t_mean_mm']:.1f} mm（最短边的 {m['ts']:.2f}）"]
    for c in tab["shape_classes"]:
        r = c["rule"]
        if r == "shaft":
            if abs(M - S) <= eq * M and L >= _p(tab, "shaft_ld") * M and any(
                    f["kind"] == "boss" and _along(f["axis_dir"], ax[0]) and max(f["diameters_mm"]) >= _p(tab, "shaft_d_frac") * S
                    for f in rounds):
                return c["id"], why + [f"两条短边相等、长径比 {L / M:.2f}，有沿长边的外圆 → {c['name']}"]
        elif r == "disc":
            for k, (a, b, h) in enumerate(((L, M, S), (M, S, L), (L, S, M))):
                axis = ax[(2, 0, 1)[k]]
                if abs(a - b) <= eq * a and h <= _p(tab, "disc_ld") * a and any(_along(f["axis_dir"], axis) for f in rounds) \
                        and _round_sides(geom, axis, a, h, _p(tab, "disc_side_frac")):
                    return c["id"], why + [f"两条边相等（{a:.1f}、{b:.1f}），第三条边 {h:.1f}，有沿它的孔或外圆，侧面不是整块平面 → {c['name']}"]
        elif r == "fork":
            if m["lm"] >= _p(tab, "fork_lm") and m["fill"] >= _p(tab, "fork_fill") and _two_ends(geom, rounds, ax, _p(tab, "fork_end_frac")):
                return c["id"], why + [f"细长（{m['lm']:.2f} 倍）、实心，两头各有轴线平行的孔或外圆 → {c['name']}"]
        elif r == "plate":
            if m["sm"] <= _p(tab, "plate_sm") or (m["sm"] <= _p(tab, "plate_sm_solid") and m["ts"] > _p(tab, "box_ts")):      # 实心厚板放宽（ADR-0260 S15）
                return c["id"], why + [f"最短边是中边的 {m['sm']:.2f} → {c['name']}"]
        elif r == "sheet":
            if m["ts"] <= _p(tab, "sheet_ts"):
                return c["id"], why + [f"平均壁厚只有最短边的 {m['ts']:.3f} → {c['name']}"]
        elif r == "box":
            if m["ts"] <= _p(tab, "box_ts"):
                return c["id"], why + [f"平均壁厚是最短边的 {m['ts']:.2f}（中空）→ {c['name']}"]
        elif r == "otherwise":
            return c["id"], why + [f"以上都不是 → {c['name']}"]
    raise ValueError("规则表的外形大类最后一项要是 otherwise")


def _round_sides(geom: Mapping, axis, a: float, h: float, frac: float) -> bool:
    """侧面不是整块大平面：法向垂直于轴线的平面，没有一块面积超过 frac × 边长 × 轴向长（方板、方块的四个侧面会超过）"""
    lim = frac * a * h
    return not any(f["surface"] == "plane" and abs(sum(x * y for x, y in zip(f["normal"], axis))) < 1 - AXIS_COS
                   and f["area_mm2"] > lim for f in geom["faces"])


def _two_ends(geom: Mapping, rounds, ax, frac: float) -> bool:
    """长度方向两头各有一个孔或外圆，轴线互相平行（都沿同一方向）"""
    c = geom["obb"]["center"]
    L = geom["obb"]["size_mm"][0]
    u = ax[0]
    pos = []
    for f in rounds:
        t = sum((f["axis_point"][i] - c[i]) * u[i] for i in range(3))
        if abs(sum(f["axis_dir"][i] * u[i] for i in range(3))) < 1 - AXIS_COS:    # 轴线垂直于长边，才是杆两头的孔
            pos.append((t, f["axis_dir"]))
    lo = [d for t, d in pos if t <= -L / 2 + frac * L]
    hi = [d for t, d in pos if t >= L / 2 - frac * L]
    return any(abs(sum(a[i] * b[i] for i in range(3))) >= AXIS_COS for a in lo for b in hi)


def opposite_pairs(rec: Mapping) -> int:
    """可对夹方向数：大平面候选（topology 只列面积够大的前 TOP_N 个平面组）里法向相反、互相平行的平面对，按方向数；
    数的是候选，不是零件上所有平面；斜面多的零件可以超过 3"""
    feats = {f["id"]: f for f in rec["features"]}
    ns = [feats[c["plane"]]["normal"] for c in rec["clamp_candidates"] if c["kind"] == "plane"]
    dirs = []
    for a in ns:
        for b in ns:
            if sum(x * y for x, y in zip(a, b)) <= -(1 - T.ANG_TOL) and not any(abs(sum(x * y for x, y in zip(a, d))) >= 1 - T.ANG_TOL for d in dirs):
                dirs.append(a)
    return len(dirs)


def code(geom: Mapping, rec: Mapping | None = None, tab: Mapping | None = None) -> dict:
    """零件的装夹码、族、首选定位方式、方案骨架"""
    tab = tab or table()
    rec = rec or T.recognize(geom)
    cls, why = shape_class(geom, rec, tab)
    names = {c["id"]: c["name"] for c in tab["shape_classes"]}
    have = {c["kind"] for c in rec["clamp_candidates"]}
    modes = [m for m in tab["locating_modes"] if m["candidate"] in have]
    pairs = opposite_pairs(rec)
    L = geom["obb"]["size_mm"][0]
    bins = tab["size_bins_mm"]
    k = next((i for i, b in enumerate(bins) if L <= b), len(bins))
    size = f"≤{bins[k]:g}" if k < len(bins) else f">{bins[-1]:g}"
    pref = next((m for m in tab["preferred_modes"][cls] if m in have), None)
    skel = next((s for s in tab["skeletons"] if s["mode"] == pref), None)
    if pref is None:                                 # 首选顺序里的定位方式一种都没有：判不了怎么装，交人定（T3 报“没有现成定位方式”）
        why = why + [f"{names[cls]}的首选定位方式（{'、'.join(tab['preferred_modes'][cls])}）一种都没认出来，没有方案骨架"]
    key = f"{cls}-{''.join(m['code'] for m in modes) or '0'}-{pairs}-{k}"
    return {"family": key, "shape_class": cls, "shape_name": names[cls], "why": why,
            "modes": [m["candidate"] for m in modes], "opposite_pairs": pairs, "size_bin": size, "max_edge_mm": round(L, 3),
            "preferred": pref, "skeleton": skel,
            "text": f"{names[cls]}｜{'、'.join(m['name'] for m in modes) or '无现成定位方式'}｜对夹方向 {pairs}｜最长边 {size} mm"}


def families(parts: Mapping[str, Mapping]) -> dict[str, list[str]]:
    """{零件名: 装夹码结果} → {族: [零件名]}"""
    out: dict[str, list[str]] = {}
    for name, c in parts.items():
        out.setdefault(c["family"], []).append(name)
    return {k: sorted(v) for k, v in sorted(out.items())}


def same_family_rank(a: Mapping, b: Mapping) -> int:
    """两个零件的装夹码接近程度（相似零件排序用，越小越近）：大类不同 2，大类同但首选定位方式不同 1，都同 0"""
    if a["shape_class"] != b["shape_class"]:
        return 2
    return 0 if a["preferred"] is not None and a["preferred"] == b["preferred"] else 1


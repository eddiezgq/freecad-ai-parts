"""压板下面两个支承之间零件会弯多少的估算（ADR-0260 S12）：
    PYTHONPATH=. python3 tools/fixture_m1/bend_estimate.py <STEP 目录> <零件> …
把压紧面那一条（只取压紧面的进深范围，零件其余部分不算进来）当成搁在两个支承上的变截面简支梁，各压板按可能的最大压力往下压，
算弯曲加剪切挠度和最大弯曲应力。截面从 STEP 剖分上切。只是估算，不进结论：没算扭转、接触压陷、第三个支承和零件其余部分的帮忙。
写 examples/fixtures/cases/<零件>/bend.json；没有开孔底板或算不了支承受力的零件跳过。"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.fixture_m1 import small_bricks as SB

E_MPA, NU, KAPPA = 206000.0, 0.3, 1.2      # 45 钢取整的常用值；矩形截面剪切系数
NX, NS = 120, 80


def section(tris: np.ndarray, x0: float, lo: float, hi: float) -> tuple[float, float, float]:
    """x = x0 处截面在横向 [lo, hi] 一条里的 (面积, 绕水平形心轴的惯性矩, 形心到最外纤维)。tris：(n, 3, 3)，列为沿梁、横向、高"""
    d = tris[:, :, 0] - x0
    hit = tris[(d.min(1) < 0) & (d.max(1) > 0)]
    segs = []
    for t in hit:
        p = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            u, v = t[a][0] - x0, t[b][0] - x0
            if (u < 0) != (v < 0):
                w = u / (u - v)
                p.append(t[a][1:] + w * (t[b][1:] - t[a][1:]))
        if len(p) == 2:
            segs.append(p)
    if not segs:
        return 0.0, 0.0, 0.0
    s = np.asarray(segs)
    dy, spans = (hi - lo) / NS, []
    for k in range(NS):
        y = lo + (k + 0.5) * dy
        c = s[(s[:, 0, 0] > y) != (s[:, 1, 0] > y)]
        z = np.sort(c[:, 0, 1] + (y - c[:, 0, 0]) * (c[:, 1, 1] - c[:, 0, 1]) / (c[:, 1, 0] - c[:, 0, 0]))
        spans += [(z[i], z[i + 1]) for i in range(0, len(z) - 1, 2)]
    if not spans:
        return 0.0, 0.0, 0.0
    a = np.asarray(spans)
    A = float(((a[:, 1] - a[:, 0]) * dy).sum())
    if A <= 0:
        return 0.0, 0.0, 0.0
    zc = float(((a[:, 1] ** 2 - a[:, 0] ** 2) / 2 * dy).sum()) / A
    inertia = float((((a[:, 1] - zc) ** 3 - (a[:, 0] - zc) ** 3) / 3 * dy).sum())
    return A, inertia, float(max(a[:, 1].max() - zc, zc - a[:, 0].min()))


def beam(L: float, loads: list[tuple[float, float]], prop) -> dict:
    """变截面简支梁：loads = [(位置, 力)]，prop(x) = (A, I, c)。返回最大挠度、最大弯曲应力和各自的位置"""
    n = NX
    x = (np.arange(n) + 0.5) * L / n
    pr = np.array([prop(v) for v in x])
    if (pr[:, 1] <= 0).any():
        raise ValueError("有的截面在压紧面那一条里是空的，当不了梁")
    r1 = sum(f * (L - p) / L for p, f in loads)
    m = r1 * x - sum(f * np.clip(x - p, 0, None) for p, f in loads)
    v = r1 - sum(f * (x > p) for p, f in loads)
    G, best = E_MPA / (2 * (1 + NU)), (0.0, 0.0)
    for q in np.linspace(0, L, 41)[1:-1]:                         # 单位力法
        mu, vu = np.where(x < q, x * (L - q) / L, q * (L - x) / L), np.where(x < q, (L - q) / L, -q / L)
        w = float((m * mu / (E_MPA * pr[:, 1]) + KAPPA * v * vu / (G * pr[:, 0])).sum() * L / n)
        best = max(best, (w, float(q)))
    sg = m * pr[:, 2] / pr[:, 1]
    k = int(np.argmax(sg))
    return {"deflection_mm": best[0], "at_mm": best[1], "stress_mpa": float(sg[k]), "stress_at_mm": float(x[k])}


def estimate(part: str, stepdir: Path) -> dict | None:
    import tools.fixture_m1.render_topology as RT
    rec = json.loads((ROOT / f"examples/fixtures/auto/{part}_auto.json").read_text(encoding="utf-8"))
    run = rec["runs"]["real"]
    pads = (run.get("drill") or {}).get("pad_loads")
    if not pads:
        return None
    g = json.loads((ROOT / rec["geometry"]).read_text(encoding="utf-8"))
    step = stepdir / g["step"]
    if hashlib.sha256(step.read_bytes()).hexdigest() != g["step_sha256"]:
        raise ValueError(f"{step} 与 {rec['geometry']} 指纹对不上")
    go = SB.placed(run, g)
    T, _ = RT.face_tris(str(step), 0.2)
    T = np.array([[go(p) for p in t] for t in T])
    top = [c for c in run["assembly"]["columns"] if c["press"] and c["press_dir"][2] < -0.5]
    con = {c["target"]: c["contact"] for c in run["assembly"]["columns"] if c["contact"]}
    a, b = (np.array(con[p["name"]][:2]) for p in sorted(pads, key=lambda p: -p["force_n"])[:2])      # 扛得最多的两个就是压板下面的两个
    L = float(np.linalg.norm(b - a))
    e = (b - a) / L
    t = np.array([-e[1], e[0]])
    P = np.stack([(T[..., :2] - a) @ e, (T[..., :2] - a) @ t, T[..., 2]], axis=-1)
    faces = [np.array([go(p)[:2] for p in f["outline"]]) for f in g["faces"] if f"F{f['index']}" in run["clamp_faces"]]
    s = np.concatenate([(q - a) @ t for q in faces])
    lo, hi = float(s.min()), float(s.max())
    fm = sum(p["force_n"] for p in pads) / len(top)               # 各压板最大压力的平均（伸出量不同时略有差别）
    loads = [(float((np.array(c["press"][:2]) - a) @ e), fm) for c in top]
    inside = [(x, f) for x, f in loads if 0 < x < L]
    r = beam(L, inside, lambda x: section(P, x, lo, hi))
    msg = next((m for _, m in run["items"]["夹得住"]["findings"] if m.startswith("F3：夹得住")), "")
    got = re.search(r"放大到 ([\d.]+) 倍（要求不小于 ([\d.]+) 倍", msg)
    cut, tail = None, ""
    if got and float(got[1]) > 1.05 * float(got[2]):              # 有富余：示意载荷全是切削力，s* 与夹紧力成正比（同 scheme_stronger）
        cut = float(got[2]) / float(got[1])
        cut = np.ceil(cut * 100) / 100                             # 往上取整到 1%，降完仍不小于要求
        tn = next((float(m[1]) for x in run["items"].values() for _, s in x["findings"] if (m := re.search(r"T ([\d.]+) N·m；", s))), None)
        tail = (f"。夹紧力有富余（示意载荷下 {got[1]} 倍，要 {float(got[2]):.3g} 倍）：拧紧力矩"
                + (f"从 {tn:g} 降到约 {tn * cut:.0f} N·m " if tn else f"降到现在的 {cut * 100:.0f}%") + f"仍够 {float(got[2]):.3g} 倍，"
                f"弯曲随着降到约 {r['deflection_mm'] * cut:.2f} mm、{r['stress_mpa'] * cut:.0f} MPa，支承钉受力和压强也降到 {cut * 100:.0f}%")
    return {"span_mm": round(L, 1), "band_mm": round(hi - lo, 1), "loads": len(inside), "force_each_n": round(fm),
            "pads_n": [p["force_n"] for p in pads], "pads_mpa": [p["mpa"] for p in pads], "torque_ratio": None if cut is None else round(float(cut), 3),
            **{k: round(v, 4 if k == "deflection_mm" else 1) for k, v in r.items()},
            "text": (f"压板下面两个支承相距 {L:.0f} mm，中间没有支承。估算：把压紧面那一条（{hi - lo:.0f} mm 宽）当简支梁，{len(inside)} 块压板各按最大压力约 "
                     f"{fm / 1000:.0f} kN 压，零件往下弯约 {r['deflection_mm']:.3f} mm，弯曲应力约 {r['stress_mpa']:.0f} MPa。只是估算，没算扭转和零件其余部分的帮忙，不当校核用；零件材料没给，按 45 钢算，换成铝弯得约大三倍" + tail)}


def main() -> None:
    for part in sys.argv[2:]:
        r = estimate(part, Path(sys.argv[1]))
        p = ROOT / f"examples/fixtures/cases/{part}/bend.json"
        if r is None:
            p.unlink(missing_ok=True)                              # 方案变了、不再适用的旧估算不留着
            print(part, "没有支承受力，跳过")
            continue
        p.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(part, r["text"])


if __name__ == "__main__":
    main()

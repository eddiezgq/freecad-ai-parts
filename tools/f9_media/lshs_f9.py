"""A4b 验收：散热器 LS-HS（薄壁多筋）装在夹具上的零件变形（ADR-0164 第 12 节十一之 2、5；ADR-0184）。要本机 CalculiX。

    FAP_CCX=… python tools/f9_media/lshs_f9.py [网格尺寸 …]     # 写 examples/f9/ls_hs_f9.json、.md 和表面结果 .npz

零件：`examples/enterprise-lockstitch/models/LS-HS.step`（120 × 80 × 36，底板厚 6，8 片筋厚 2、高 30），6061-T6。
示例工序（只作 A4b 验收，不是定下的工艺）：
- 定位 3-2-1：底面 A1–A3 三个支承（Ø10 平头、45 钢块 40 × 40 × 50），前面 B1、B2，左面 C1；
  接触刚度按 Boussinesq 只算零件一边（`engine.workholding.stiffness`），与支承块 EA/L 串联；摩擦系数 0.15（钢对铝、干，示例值）。
- 夹紧：四个压板压在底板上沿（面 3、11），各 1500 N 向下；两个侧推把零件推向侧面定位点：后面（面 12）−y、右面（面 14）−x 各 500 N。
  没有侧推时侧面定位点几乎不受力，接触状态定不下来（接触迭代报 no_converge 并点名）。
- 切削：侧铣第 3 片筋的一侧（面 21，y = 24），切削力作用在筋顶中部，(0, −50, −30) N（示例值）。
- 加工要求（示例公差）：筋侧面 0.05 mm（让刀直接变成筋厚误差）；筋顶面高度 0.05 mm（顶面是另一道工步，侧铣的切削力不作用在它上面：
  顶面只算回弹，让刀当缺）。
定位误差（F7）这一工序没算（夹具一侧还没设计），按缺数据处理：缺的按 0 算，变形已超公差就判不通过，否则判不了。
手算对照：一片筋当悬臂（高 30、厚 2、长 120 全长均分受力），50 N 端部挠度 F L³ /(3 E I) ≈ 0.0815 mm。筋两端是自由的（不连侧面），
力只作用在中部一小片：受力处局部更软，有限元的让刀应比它大、同一量级。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np

from analysis.fea import fixture_deform as FD
from engine.workholding import stiffness as K

STEP = ROOT / "examples" / "enterprise-lockstitch" / "models" / "LS-HS.step"
OUT = ROOT / "examples" / "f9"
E_AL, NU_AL = 68900.0, 0.33                    # 6061-T6，与材料库一致（analysis/common/materials）
E_ST = 210000.0
MU = 0.15
CLAMP = 1500.0
SIDE = 500.0
CUT = [0.0, -50.0, -30.0]
TOL = 0.05


def springs() -> list[dict]:
    kn = K.series(K.flat_normal(10, E_AL, NU_AL), K.bar(E_ST, 40 * 40, 50))
    kt = K.flat_tangential(10, E_AL, NU_AL)

    def sp(name, face, p, d, r):
        return {"type": "point_spring", "body": "b", "faces": [face], "name": name, "point_mm": p, "direction": d, "radius_mm": r,
                "normal_stiffness_n_per_mm": kn, "tangential_stiffness_n_per_mm": kt}
    return [sp("A1", 13, [15, 10, 0], [0, 0, 1], 5), sp("A2", 13, [105, 10, 0], [0, 0, 1], 5), sp("A3", 13, [60, 70, 0], [0, 0, 1], 5),
            sp("B1", 2, [20, 0, 3], [0, 1, 0], 2.5), sp("B2", 2, [100, 0, 3], [0, 1, 0], 2.5), sp("C1", 1, [0, 40, 3], [1, 0, 0], 2.5)]


def loads() -> list[dict]:
    cl = [{"type": "patch_force", "body": "b", "faces": [f], "name": n, "point_mm": p, "radius_mm": 1.8, "vector_n": [0, 0, -CLAMP]}
          for n, f, p in (("P1", 3, [30, 2, 6]), ("P2", 3, [90, 2, 6]), ("P3", 11, [30, 78, 6]), ("P4", 11, [90, 78, 6]))]
    cl += [{"type": "patch_force", "body": "b", "faces": [12], "name": "Q1", "point_mm": [60, 80, 3], "radius_mm": 2.5,
            "vector_n": [0, -SIDE, 0]},
           {"type": "patch_force", "body": "b", "faces": [14], "name": "Q2", "point_mm": [120, 40, 3], "radius_mm": 2.5,
            "vector_n": [-SIDE, 0, 0]}]
    return cl + [{"type": "patch_force", "body": "b", "faces": [22], "name": "Fc", "point_mm": [60, 25, 36], "radius_mm": 0.9,
                  "vector_n": CUT}]


def study(size: float) -> dict:
    return {"format": "fea-study/1", "name": "LS-HS 夹具变形", "bodies": [{"id": "b", "step_path": str(STEP), "material": "6061-T6"}],
            "supports": springs(), "loads": loads(), "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": size},
            "time_limit_s": 3000}


MACHINED = [{"name": "筋侧面（面 21）", "faces": [21], "normal": [0, -1, 0], "tol_mm": TOL},
            {"name": "筋顶面（面 16–37 中的 8 个顶面）", "faces": [16, 19, 22, 25, 28, 31, 34, 37], "normal": [0, 0, 1], "tol_mm": TOL,
             "cut_applies": False}]


def run(sizes: list[float], ccx: str) -> dict:
    mu = {n: MU for n in ("A1", "A2", "A3", "B1", "B2", "C1")}
    return FD.evaluate(study(sizes[0]), ccx, MACHINED, mu=mu, clamp_loads={"P1", "P2", "P3", "P4", "Q1", "Q2"},
                    locating_mm={}, mesh_sizes=sizes if len(sizes) > 1 else None, keep_surfaces=True)


def main() -> None:
    sizes = [float(x) for x in sys.argv[1:]] or [8.0, 6.0, 4.5]
    ccx = os.environ.get("FAP_CCX") or "ccx"
    r = run(sizes, ccx)
    OUT.mkdir(parents=True, exist_ok=True)
    surf = r.pop("surfaces", None)
    if surf:
        np.savez_compressed(OUT / "ls_hs_f9_surface.npz", **{f"{k}_{f}": np.asarray(v[f]) for k, v in surf.items()
                                                                 for f in ("positions", "triangles", "face_of_triangle", "u")})
    doc = {"part": "LS-HS", "step": str(STEP.relative_to(ROOT)), "material": "6061-T6", "mesh_sizes_mm": sizes,
           "cut_force_n": CUT, "clamp_force_n": CLAMP, "side_force_n": SIDE, "mu": MU, "result": r}
    (OUT / "ls_hs_f9.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1, default=_j), encoding="utf-8")
    (OUT / "ls_hs_f9.md").write_text(markdown(doc), encoding="utf-8")
    print(markdown(doc))


def _j(o):
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, np.floating | np.integer):
        return o.item()
    raise TypeError(type(o))


WORD = {"pass": "通过", "warn": "提醒", "fail": "不通过", "unknown": "判不了"}


def markdown(doc: dict) -> str:
    r = doc["result"]
    L = ["# 散热器 LS-HS 装夹变形（F9，A4b 验收）", "",
         (f"零件 `{doc['step']}`，{doc['material']}；网格 {', '.join(f'{h:g}' for h in doc['mesh_sizes_mm'])} mm；"
          f"四个压板各 {doc['clamp_force_n']:g} N，两个侧推各 {doc['side_force_n']:g} N；切削力 {doc['cut_force_n']} N；摩擦系数 {doc['mu']}。"), "",
         "| 网格 mm | 只夹紧 | 全部载荷 | 离开的点 | 在滑的点 |", "|---|---|---|---|---|"]
    for lv in r["levels"]:
        L.append(f"| {lv['mesh_size_mm']} | {lv['clamp'].get('status')} | {lv['full'].get('status')} | "
                 f"{', '.join(lv['full'].get('removed') or []) or '—'} | {', '.join(lv['full'].get('sliding') or []) or '—'} |")
    L += ["", "| 加工面 | 公差 mm | 让刀 mm（各层） | 回弹 mm（各层） | 判定 |", "|---|---|---|---|---|"]
    for m in r["machined"]:
        f = m["findings"][0]
        L.append(f"| {m['name']} | {m['tol_mm']} | {', '.join(f'{x:.4f}' for x in m['levels_cutting_mm']) if m.get('cut_applies', True) else '—（另一道工步）'} | "
                 f"{', '.join(f'{x:.4f}' for x in m['levels_springback_mm'])} | {WORD.get(f['status'], f['status'])}：{f['message']} |")
    L.append("")
    for m in r["machined"]:
        if m["why_not_trusted"]:
            L.append(f"- {m['name']}：变形只作估计——{m['why_not_trusted']}")
        for k, c in m["convergence"].items():
            if k == "cut" and not m.get("cut_applies", True):
                continue
            L.append(f"- {m['name']} {('让刀' if k == 'cut' else '回弹')}：{c['text']}")
    for n in r.get("notes", []):
        L.append(f"- {n}")
    L += ["", "定位误差（F7）这道示例工序没算（夹具一侧没设计），按缺数据处理。示例公差、切削力、摩擦系数都是示例值。"]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()

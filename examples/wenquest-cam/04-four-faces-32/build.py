"""问渠CAM 例子 4：3+2 定位铣四个斜面（ADR-0106 C2a、ADR-0188 书 17 章③）。不用 FreeCAD，可直接用普通 python 跑：

    python examples/wenquest-cam/04-four-faces-32/build.py [--save]

80 × 80 × 30 的块，顶面四条边各倒一个 30° 斜面（斜面宽 10，外缘比顶面低 10·tan30° ≈ 5.77）；Ø10 平底刀，每个斜面一个倾斜面装夹，
平面坐标里两层往复面铣（离面 2.5、0）。示例摇篮式五轴 EX-5AX-AC（虚构）上算去料、整机仿真，出两种程序：
倾斜面指令（FANUC G68.2）和预转程序（tilt_output = machine：先转回转轴，再写机床各轴位置）；两份程序的切削刀路一致。
同时给出装夹方向建议（零件哪面朝上、回转轴转多少）。--save：设置、两份程序、结果摘要存进本目录。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HALF, TOP, W, ANG, R_TOOL = 40.0, 30.0, 10.0, 30.0, 5.0     # 半宽、顶面半宽、斜面宽（水平）、斜面角、刀半径


def frames() -> list[dict]:
    """四个斜面的工作平面：原点在顶面边的中点，Z = 斜面法向，X 沿边（逆时针），平面 Y 朝零件里（往上）"""
    s, c = math.sin(math.radians(ANG)), math.cos(math.radians(ANG))
    out = []
    for k in range(4):
        th = math.radians(90.0 * k)
        ox, oy = math.cos(th), math.sin(th)                    # 朝外的水平方向
        out.append({"origin": [round(TOP * ox, 9), round(TOP * oy, 9), 0.0], "x": [round(-oy, 12), round(ox, 12), 0.0],
                    "z": [round(s * ox, 12), round(s * oy, 12), round(c, 12)]})
    return out


def face_moves(f: float = 800.0) -> list[dict]:
    """一个斜面的平面坐标刀路：平面 Y（往外为负）−14、−8、−2 三刀覆盖斜面（宽 W / cos30° ≈ 11.5）加刀半径；两层 2.5、0；沿平面 X 往复"""
    mv, safe = [], 10.0
    for zl in (2.5, 0.0):
        for k, y in enumerate((-14.0, -8.0, -2.0)):
            x0, x1 = (-HALF - 2 * R_TOOL, HALF + 2 * R_TOOL)[:: 1 if k % 2 == 0 else -1]
            if k == 0:
                mv += [{"t": "rapid", "x": x0, "y": y, "z": safe}, {"t": "feed", "x": x0, "y": y, "z": zl, "f": f / 2}]
            else:
                mv.append({"t": "feed", "x": x0, "y": y, "z": zl, "f": f})
            mv.append({"t": "feed", "x": x1, "y": y, "z": zl, "f": f})
        mv.append({"t": "rapid", "x": mv[-1]["x"], "y": mv[-1]["y"], "z": safe})
    return mv


def program() -> dict:
    names = ("+X", "+Y", "-X", "-Y")
    return {"number": 7201, "title": "四斜面块（3+2）", "title_en": "FOUR-FACE BLOCK 3+2",
            "ops": [{"tool": {"n": 1, "d": 2 * R_TOOL, "kind": "endmill"}, "spindle": {"rpm": 5000}, "safe": 10.0,
                     "title": f"斜面 {n}", "frame": fr, "moves": face_moves()} for n, fr in zip(names, frames())]}


def setup(tilt_output: str = "plane") -> dict:
    return {"mode": "program", "machine": "EX-5AX-AC", "program": program(), "post": "fanuc", "tilt_output": tilt_output,
            "stock": {"box": [-HALF, -HALF, HALF, HALF], "height": 30},
            "machine_sim": {"work_offset_mm": [0, 0, 100], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}


def removed_exact() -> float:
    """四个斜面去掉的体积：每条边一个三角柱（截面 ½·W·W·tan30°，长 2·HALF），四个角上两柱重叠的部分各减一次——
    角上重叠是两个斜面下方都切掉的四棱锥：底 W × W、高 W·tan30°，体积 ⅓·W²·W·tan30°"""
    t = math.tan(math.radians(ANG))
    return 4 * (0.5 * W * W * t * 2 * HALF) - 4 * (W * W * W * t / 3)


def main(argv=None) -> int:
    from analysis import cam

    ap = argparse.ArgumentParser(description="问渠CAM 例子 4：3+2 四斜面")
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args(argv)
    summary = {"removed_exact_mm3": round(removed_exact(), 1)}
    for to, name in (("plane", "O7201_fanuc_g68.nc"), ("machine", "O7201_fanuc_prerotated.nc")):
        st = setup(to)
        r = cam.run(st)
        p = r["data"]["programs"][0]
        if p["release"] is None:
            print("\n".join(f"{c['level']}: {c['text']}" for c in p["checks"]), file=sys.stderr)
            return 1
        summary[to] = {"machine_sim": p["machine_sim"]["status"], "removed_mm3": p["sim"]["removed_mm3"],
                       "cut_s": round(p["time"]["cut_s"], 1)}
        summary["orientations"] = [{k: o[k] for k in ("up", "turn_deg", "unreachable", "tilt_max_deg", "tilt_sum_deg")}
                                   for o in p.get("orientations") or []]
        if a.save:
            (HERE / name).write_text(p["release"]["text"], encoding="utf-8")
            if to == "plane":
                (HERE / "setup.json").write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if a.save:
        (HERE / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

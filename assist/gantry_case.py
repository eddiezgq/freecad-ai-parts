"""龙门取放机器人（案例 B）一条命令从需求跑到结果（ADR-0115 44.5.5 第三步）。

需求原话 → AI 出构型并初筛（回放录制，或真实调用）→ 选件与节拍多体动力学 → 三维装配、按真实质量复核选件、门架有限元 → 报告与 BOM。
每步实测用时写进 `out/timing.json`（连同本机核数、内存），报告第 5 节用它。和案例 A 的 `assist.robot_case` 同一种用时格式。

    python -m assist.gantry_case examples/robots/sewing-loader --replay tests/recordings/robot_design
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from assist.robot_case import run as _run

STEPS = ("构型（AI 提、代码初筛）", "选件与节拍多体动力学（代码）", "三维装配、复核选件与门架有限元（代码）", "报告与 BOM（代码）")


def case_settings(case_dir: Path) -> dict:
    """案例目录的 gantry.json：人定的布置与构型（candidate：[轮, 构型]、chosen_by、x_support：one_side / both_sides）；没有就空"""
    import json

    p = Path(case_dir) / "gantry.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def design_argv(case_dir: Path, replay: Path | None, provider: str | None) -> list[str]:
    """第一步 assist.robot_design 的参数；案例的 gantry.json 有人选的构型就带上（ADR-0115 44.5.7）"""
    design = [str(case_dir / "requirement.txt"), "--screen-only", "-o", str(case_dir / "out" / "concept-result.json")]
    g = case_settings(case_dir)
    if g.get("candidate"):
        design += ["--candidate", ".".join(str(x) for x in g["candidate"])] + (["--chosen-by", g["chosen_by"]] if g.get("chosen_by") else [])
    return design + (["--replay", str(replay)] if replay else (["--provider", provider] if provider else []))


def _xs(case_dir: Path) -> list[str]:
    x = case_settings(case_dir).get("x_support")
    return ["--x-support", x] if x else []


def plan(case_dir: Path, replay: Path | None, provider: str | None) -> list[tuple[str, str, Callable[[], int]]]:
    from assist import gantry_build, gantry_cad, gantry_report, robot_design

    o = case_dir / "out"
    cr, br = o / "concept-result.json", o / "build-result.json"
    design = design_argv(case_dir, replay, provider)
    who = "AI（回放录制）+ 代码" if replay else "AI（真实调用）+ 代码"
    return [
        (STEPS[0], who, lambda: robot_design.main(design)),
        (STEPS[1], "代码", lambda: gantry_build.main([str(cr), "-o", str(br)] + _xs(case_dir))),
        (STEPS[2], "代码", lambda: _judged(gantry_cad.main([str(cr), str(br), "-o", str(o)]), o)),
        (STEPS[3], "代码", lambda: gantry_report.main([str(o)])),
    ]


def _judged(rc: int, o: Path) -> int:
    """门架有限元算完、判不通过是结论，不是没算完：照样往下出报告（报告开头写不通过、差多少）；算不了才停"""
    import json

    p = o / "cad-result.json"
    if rc and p.exists():
        res = json.loads(p.read_text(encoding="utf-8"))
        if res.get("status") == "fail" and res.get("judge") and res.get("frame_fea"):
            return 0
    return rc


def run(case_dir: str | Path, *, replay: str | Path | None = None, provider: str | None = None) -> dict:
    """依次跑各步；某步失败就停在那一步（如实写进 timing.json）。跑完再出一次报告，让用时表带上“报告与 BOM”这一步。"""
    from assist import gantry_report

    case_dir = Path(case_dir)
    (case_dir / "out").mkdir(exist_ok=True)
    t = _run(case_dir, steps=plan(case_dir, Path(replay) if replay else None, provider),
             ai=f"回放 {replay}" if replay else f"真实调用（{provider or '缺省'}）")
    if t["status"] == "pass":
        import json

        o = case_dir / "out"
        res = json.loads((o / "cad-result.json").read_text(encoding="utf-8"))
        t["verdict"] = res.get("status")                          # 整机结论（timing 的 status 只说各步跑没跑完）
        if t["verdict"] == "fail":
            for s in t["steps"]:
                if s["step"] == STEPS[2]:
                    s["note"] = "算完，判不通过"
        (o / "timing.json").write_text(json.dumps(t, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        gantry_report.write(o)
    return t


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m assist.gantry_case", description="龙门取放机器人：从需求跑到结果（ADR-0115 44.5.5）")
    ap.add_argument("case_dir", type=Path, help="案例目录（含 requirement.txt；结果写到 out/）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path, help="回放录制目录（不调用真实 AI）")
    mode.add_argument("--provider", choices=("claude", "deepseek"), help="真实调用的 AI；密钥从环境变量读")
    a = ap.parse_args(argv)
    t = run(a.case_dir, replay=a.replay, provider=a.provider)
    for s in t["steps"]:
        print(f"{s['step']}：{s['seconds']:.1f} s" + ("" if not s["exit_code"] else f"（失败，退出码 {s['exit_code']}）"), file=sys.stderr)
    if t.get("verdict"):
        print(f"整机结论：{ {'pass': '通过', 'fail': '不通过', 'unknown': '待确认'}.get(t['verdict'], t['verdict']) }", file=sys.stderr)
    return 0 if t["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())

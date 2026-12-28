"""验证题的变异测试（ADR-0212 F9-8；做法来自《有限元》书第 52 章 ex52_2_mutation.py）。

不改源码：用验证手册对应的标准题测试，在运行时注入一处错误（变异），看哪些题由通过变为失败。
  求解器输入（tools/mutation/ccx_mutant.py 改写 .inp）：E101、E105、NU25、HYPER105、CREEP105、PLY5、RHO103、LOAD102；
  后处理、数据、核查（tools/mutation/mutplugin.py 在测试进程里打补丁）：VMSHEAR、DATAE105、TRUSTTOL、CRACKOPEN、GYRO0、ROTORGUARD。
另跑一次不变异的（BASE）。结果写 docs/verification/mutation.json：每个变异下每道题通过与否、每道题抓住了哪些变异。
验证手册（assist/fea_verification_cases.json）每题的 catches 就从这里来（--write-catalog）。

用法：python tools/fea_mutation.py [--only E105,LOAD102] [--workers 2] [--write-catalog]
一次全跑约是验证题全跑的 9 倍时间；已跑过的变异按 work 目录里的结果续跑。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MUT_DIR = ROOT / "tools" / "mutation"
CATALOG = ROOT / "assist" / "fea_verification_cases.json"
OUT = ROOT / "docs" / "verification" / "mutation.json"
MUTANTS = {
    "E101": ("求解器输入", "弹性模量 +1 %", "solver input", "Young's modulus +1 %"),
    "E105": ("求解器输入", "弹性模量 +5 %", "solver input", "Young's modulus +5 %"),
    "NU25": ("求解器输入", "泊松比改为 0.25", "solver input", "Poisson's ratio set to 0.25"),
    "HYPER105": ("求解器输入", "超弹性刚度参数 +5 %", "solver input", "hyperelastic stiffness constants +5 %"),
    "CREEP105": ("求解器输入", "蠕变系数 A +5 %", "solver input", "creep coefficient A +5 %"),
    "PLY5": ("求解器输入", "纤维方向转 5°", "solver input", "fibre direction turned by 5 degrees"),
    "RHO103": ("求解器输入", "密度 +3 %", "solver input", "density +3 %"),
    "LOAD102": ("求解器输入", "集中力与分布载荷 +2 %", "solver input", "concentrated and distributed loads +2 %"),
    "VMSHEAR": ("后处理", "von Mises 剪应力项系数 3 写成 1", "post-processing", "von Mises shear term coefficient 3 written as 1"),
    "DATAE105": ("数据", "材料库的弹性模量 +5 %（求解与参考值同源时会同时错）", "data",
                 "Young's modulus in the material library +5 % (wrong in both solution and reference if both read it)"),
    "TRUSTTOL": ("核查", "网格收敛核查容差放宽 10 倍", "checks", "mesh-convergence tolerance loosened tenfold"),
    "CRACKOPEN": ("核查", "裂纹闭合核查失效：受压的裂纹也当成张开", "checks", "crack closure check disabled: a crack in compression is treated as open"),
    "GYRO0": ("后处理", "转子的陀螺项漏算（把静止时的固有频率当临界转速）", "post-processing", "gyroscopic terms left out (natural frequencies at rest taken as critical speeds)"),
    "ROTORGUARD": ("核查", "转子的前提核查失灵（轴承刚度没给、不是回转体，都照样判通过）", "checks", "rotor preconditions not checked (missing bearing stiffness and non-round rotors still pass)"),
    "LINKK105": ("求解器输入", "弹簧单元的刚度 +5 %（弹簧、衬套、弹性支承）", "solver input", "spring element stiffness +5 % (springs, bushings, elastic supports)"),
    "RIGIDSOFT": ("求解器输入", "远端点的刚性连接当成柔性写", "solver input", "rigid remote coupling written as deformable"),
    "INERTIA0": ("求解器输入", "附加质量的转动惯量漏写", "solver input", "rotary inertia of added masses left out"),
    "VELO105": ("求解器输入", "起步速度、撞击速度 +5 %", "solver input", "starting and impact velocity +5 %"),
    "DROPGUARD": ("核查", "跌落的能量、冲量、离开地面三项核查失灵", "checks", "drop checks for energy, impulse and leaving the floor disabled"),
    "STIFFGUARD": ("核查", "连接件过硬的算前检查失灵", "checks", "overly stiff connectors not flagged before solving"),
}


def run(mut: str, tests: list[str], work: Path, workers: int) -> dict:
    res = work / f"{mut}.json"
    if res.exists():
        return json.loads(res.read_text())
    xml = work / f"{mut}.xml"
    ccx = os.environ.get("CCX_REAL") or shutil.which("ccx")
    if not ccx:
        sys.exit("找不到 CalculiX（ccx）：设置 CCX_REAL")
    env = dict(os.environ, CCX_REAL=ccx, MUT="" if mut == "BASE" else mut,
               PYTHONPATH=os.pathsep.join([str(MUT_DIR), str(ROOT), os.environ.get("PYTHONPATH", "")]),
               FAP_CCX=str(MUT_DIR / "ccx_mutant.py"))
    env.pop("FAP_VERIFICATION_OUT", None)
    t0 = time.time()
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "mutplugin", f"--junitxml={xml}", *tests]
    if workers > 1:
        cmd[3:3] = ["-n", str(workers)]
    subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=6 * 3600, check=False)
    status = {}
    for tc in ET.parse(xml).getroot().iter("testcase"):
        mod = tc.get("classname").split(".")[-1]
        name = tc.get("name")
        bad = tc.find("failure") is not None or tc.find("error") is not None
        skip = tc.find("skipped") is not None
        key = f"tests/{mod}.py::{name}"
        prev = status.get(key)
        st = "skip" if skip else ("fail" if bad else "pass")
        status[key] = "fail" if "fail" in (prev, st) else st      # 参数化的题：任一参数失败算失败
        base = key.split("[")[0]
        if base != key:
            pb = status.get(base)
            status[base] = "fail" if "fail" in (pb, st) else (pb if pb == "pass" else st)
    r = {"seconds": round(time.time() - t0), "status": status}
    res.write_text(json.dumps(r, ensure_ascii=False))
    print(mut, f"{r['seconds']} s", sum(v == "fail" for v in status.values()), "道失败", flush=True)
    return r


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", default="", help="只跑这些变异（逗号分隔；BASE 总会跑）")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--work", type=Path, default=ROOT / ".mutation-work")
    ap.add_argument("--write-catalog", action="store_true", help="把每题抓住的变异写进验证手册清单的 catches")
    a = ap.parse_args(argv)
    a.work.mkdir(parents=True, exist_ok=True)
    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    tests = [c["test"] for c in cat["cases"]]
    muts = ["BASE"] + [m for m in MUTANTS if not a.only or m in a.only.split(",")]
    runs = {m: run(m, tests, a.work, a.workers) for m in muts}

    def st(m, t):
        s = runs[m]["status"]
        return s.get(t) or s.get(t.split("[")[0]) or "missing"

    status = {m: {c["id"]: st(m, c["test"]) for c in cat["cases"]} for m in muts}
    catches = {c["id"]: [m for m in muts[1:] if status["BASE"][c["id"]] == "pass" and status[m][c["id"]] == "fail"]
               for c in cat["cases"]}
    from analysis.common.solvers import ccx_version, find_ccx

    out = {"about": "验证题的变异测试（ADR-0212 F9-8，tools/fea_mutation.py）：BASE 不变异；其余每个变异下各题通过（pass）、失败（fail）、跳过（skip）。"
                    "某题“抓住”一个变异 = BASE 通过、该变异下失败。",
           "ccx": ccx_version(find_ccx() or "") if find_ccx() else "unknown",
           "mutants": {m: {"kind": {"zh": v[0], "en": v[2]}, "what": {"zh": v[1], "en": v[3]}} for m, v in MUTANTS.items() if m in muts},
           "seconds": {m: runs[m]["seconds"] for m in muts}, "status": status, "catches": catches,
           "killed": {m: sorted(i for i, cs in catches.items() if m in cs) for m in muts[1:]}}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for m in muts[1:]:
        print(f"{m:9s} 抓住它的题：{len(out['killed'][m])}")
    if a.write_catalog:
        cat["mutants"] = {m: {"zh": f"{v[0]}：{v[1]}", "en": f"{v[2]}: {v[3]}"} for m, v in MUTANTS.items()}
        for c in cat["cases"]:
            c["catches"] = catches[c["id"]]
        CATALOG.write_text(json.dumps(cat, ensure_ascii=False, indent=1), encoding="utf-8")   # 与原文件同格式（无结尾换行）
    return 0


if __name__ == "__main__":
    sys.exit(main())

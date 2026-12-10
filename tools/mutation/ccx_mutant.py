#!/usr/bin/env python3
"""变异的 CalculiX 包装器（ADR-0212 F9-8；移植自《有限元》书第 52 章 book/ch52/code/ccx_mutant.py）。

问渠有限元通过环境变量 FAP_CCX 找求解器；把它指向本脚本，本脚本按环境变量 MUT 改写输入文件（.inp）里的一处，
再调用真正的 CalculiX（环境变量 CCX_REAL）。模拟“写求解器输入时的一个错误”。
  E101 / E105：*ELASTIC 的弹性模量 × 1.01 / × 1.05；NU25：泊松比改为 0.25；
  RHO103：*DENSITY × 1.03；LOAD102：*CLOAD 与 *DLOAD 的数值 × 1.02（重力、离心改大小、不改方向）。
改写后的数一律按 12 位有效数字写出：CalculiX 的数值字段超过 20 个字符会出错（第 9 章线索第 18 条）——本章第一版用 Python 的
repr 写，十几位小数的数超长，就踩了这个坑。
"""
import os
import re
import subprocess
import sys
from pathlib import Path


def mutate(text: str, mut: str) -> str:
    out, mode = [], None
    for ln in text.splitlines():
        u = ln.strip().upper()
        if u.startswith("*"):
            mode = u.split(",")[0]
            out.append(ln)
            continue
        if mode == "*ELASTIC" and mut in ("E101", "E105", "NU25") and ln.strip():
            f = ln.split(",")
            if mut == "NU25":
                f[1] = "0.25"
            else:
                f[0] = "{:.12g}".format(float(f[0]) * (1.01 if mut == "E101" else 1.05))
            out.append(",".join(f))
            mode = None                                  # 只改第一行（各向同性只有一行）
            continue
        if mode == "*DENSITY" and mut == "RHO103" and ln.strip():
            f = ln.split(",")
            f[0] = "{:.12g}".format(float(f[0]) * 1.03)
            out.append(",".join(f))
            mode = None
            continue
        if mode in ("*CLOAD", "*DLOAD") and mut == "LOAD102" and ln.strip():
            f = ln.split(",")
            # 重力、离心：第 3 个字段是大小，后面是方向（不改方向）；其余载荷：最后一个字段是大小
            k = 2 if mode == "*DLOAD" and len(f) > 2 and f[1].strip().upper() in ("GRAV", "CENTRIF") else len(f) - 1
            try:
                f[k] = "{:.12g}".format(float(f[k]) * 1.02)
            except ValueError:
                pass
            out.append(",".join(f))
            continue
        out.append(ln)
    return "\n".join(out) + "\n"


def main():
    args = sys.argv[1:]
    mut = os.environ.get("MUT", "")
    if "-i" in args:
        job = args[args.index("-i") + 1]
        p = Path(job if job.endswith(".inp") else job + ".inp")
        if p.exists() and mut:
            p.write_text(mutate(p.read_text(errors="replace"), mut))
    sys.exit(subprocess.call([os.environ["CCX_REAL"]] + args))


if __name__ == "__main__":
    main()

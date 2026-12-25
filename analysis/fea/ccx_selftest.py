"""求解器接触自检（细则-F4 决定 1，12-14 查实后改）：同一份小算例（四分之一球压平板，粗网格），用当前的 CalculiX 算一次，
看固定面与压头的反力是否等大反向。本机启动求解器子进程；不联网、不调用 LLM。

为什么不按版本号判：12-14 服务器实测，FreeCAD 0.21.2 Windows 包里的 CalculiX 2.21 与 1.0.2 包里的 2.22 结果一模一样地不平衡，
而 Ubuntu 的 2.21、源码编译的 2.24 都平衡——问题跟着“哪一份编译”走，不跟着版本号走（见 docs/wenquest-fea/调查-CalculiX-2.22-接触.md 补记）。
"""

from __future__ import annotations

import gzip
import os
import re
import subprocess
import tempfile
from pathlib import Path

DECK = Path(__file__).with_name("data") / "ccx_contact_selftest.inp.gz"
TOL = 0.01                      # 两个反力之差 / 较大者
TIME_LIMIT_S = 180
_CACHE: dict[tuple, dict] = {}


def _env(env=None, windows=None) -> dict:
    """Windows 上缺省单线程：多线程解方程偶尔解错（wenquest-cad 细则-对标SW-30 第三节），自检不能自己先算错；其他系统照旧 2"""
    env = dict(os.environ if env is None else env)
    windows = os.name == "nt" if windows is None else windows
    env.setdefault("OMP_NUM_THREADS", "1" if windows else "2")
    return env


def _totals(dat: str) -> dict[str, list[float]]:
    out, name = {}, None
    for line in dat.splitlines():
        m = re.search(r"total force \(fx,fy,fz\) for set (\S+)", line)
        if m:
            name = m.group(1).upper()
            continue
        if name:
            vals = line.split()
            if len(vals) == 3:
                try:
                    out[name] = [float(v) for v in vals]
                except ValueError:
                    pass
                else:
                    name = None
    return out


def contact_selftest(ccx: str) -> dict:
    """{"ok": True / False / None, "fixed_z_n", "indenter_z_n", "mismatch", "note"}；同一个求解器文件只算一次"""
    try:
        st = os.stat(ccx)
        key = (os.path.realpath(ccx), st.st_size, int(st.st_mtime))
    except OSError:
        return {"ok": None, "note": f"找不到求解器 {ccx}"}
    if key in _CACHE:
        return _CACHE[key]
    with tempfile.TemporaryDirectory() as tmp:
        with gzip.open(DECK, "rt") as f:
            Path(tmp, "st.inp").write_text(f.read())
        try:
            r = subprocess.run([ccx, "st"], cwd=tmp, capture_output=True, text=True, timeout=TIME_LIMIT_S, check=False,
                               env=_env())
        except (OSError, subprocess.SubprocessError) as e:
            res = {"ok": None, "note": f"自检算例没算成（{e}）"}
        else:
            dat = Path(tmp, "st.dat")
            tot = _totals(dat.read_text(errors="replace")) if dat.exists() else {}
            if r.returncode != 0 or "FIX" not in tot or "DSP5" not in tot:
                res = {"ok": None, "note": "自检算例没算成（求解器报错或没有输出反力）"}
            else:
                a, b = tot["FIX"][2], tot["DSP5"][2]
                big = max(abs(a), abs(b))
                mis = abs(a + b) / big if big > 0 else 0.0
                res = {"ok": mis <= TOL, "fixed_z_n": round(a, 3), "indenter_z_n": round(b, 3), "mismatch": round(mis, 6)}
    _CACHE[key] = res
    return res

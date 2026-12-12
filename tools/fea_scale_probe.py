"""问渠有限元 F3 查实（细则-F3 第五节第 1 步）：这台机器上的 CalculiX 编进了哪些求解器、各处线程开不开得起来、开了结果可不可复现。

    python tools/fea_scale_probe.py solvers --out probe/solvers.json
    python tools/fea_scale_probe.py repro --config eq --threads 4 --runs 5 --out probe/repro-eq.json

solvers：同一个悬臂模型（二阶四面体，约 3 万节点），*STATIC 分别写 SPOOLES、PASTIX、PARDISO、ITERATIVE SCALING、
  ITERATIVE CHOLESKY，看哪些能算；再用 SPOOLES 在四种线程设置下各算一遍，记 CalculiX 自己打印的“Using up to N cpu(s)”、
  耗时与端部位移。
repro：验证手册的全部题目（assist/fea_verification_cases.json）先单线程算 1 遍当基准，再按 --config 开线程算 --runs 遍，
  每遍记下的每个数和基准逐位比（相对差 0 才算“相同”；另记最大相对差）。配置：
  基准一律按 serial（全单线程、收敛核查各层与附带屈曲顺序算）；
  base（全单线程，各层与屈曲同时算——细则-F3 第 5 条：与 serial 应逐位相同）、eq（只开方程求解 CCX_NPROC_EQUATION_SOLVER）、
  stiff（只开刚度组装 CCX_NPROC_STIFFNESS）、res（只开结果计算 CCX_NPROC_RESULTS）、all（OMP_NUM_THREADS 全开，即 #543 的情形）。
CalculiX 由 analysis.common.solvers.find_ccx 找（环境变量 FAP_CCX 优先）。不联网、不调用 LLM。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

THREAD_VARS = ("OMP_NUM_THREADS", "CCX_NPROC_EQUATION_SOLVER", "CCX_NPROC_STIFFNESS", "CCX_NPROC_RESULTS", "NUMBER_OF_CPUS")
CONFIGS = {"base": {}, "eq": {"CCX_NPROC_EQUATION_SOLVER": None}, "stiff": {"CCX_NPROC_STIFFNESS": None},
           "res": {"CCX_NPROC_RESULTS": None}, "all": {"FAP_CCX_THREADS": None}}
SOLVERS = ("SPOOLES", "PASTIX", "PARDISO", "ITERATIVE SCALING", "ITERATIVE CHOLESKY")


def thread_env(config: str, n: int) -> dict:
    """这个配置下给 CalculiX 的线程环境变量。

    本机实测（CalculiX 2.21）：OMP_NUM_THREADS = 1 时单独设 CCX_NPROC_* 不起作用（被压成 1）；所以开某一处的做法是
    OMP_NUM_THREADS 给 n（ccx_env 取 FAP_CCX_THREADS），不开的几处 CCX_NPROC_* 单独设 1。"""
    if config == "base":
        return {"FAP_CCX_THREADS": "1", **{k: "1" for k in THREAD_VARS[1:4]}}
    if config == "serial":                   # 基准：全单线程，而且收敛核查各层、附带屈曲按顺序算（细则-F3 第 5 条的对照）
        return {"FAP_CCX_THREADS": "1", "FAP_FEA_SERIAL": "1", **{k: "1" for k in THREAD_VARS[1:4]}}
    if config == "all":
        return {"FAP_CCX_THREADS": str(n)}       # 只给 OMP_NUM_THREADS，各处都按它开（#543 的情形）
    env = {"FAP_CCX_THREADS": str(n), **{k: "1" for k in THREAD_VARS[1:4]}}
    for k in CONFIGS[config]:
        env[k] = str(n)
    return env


def machine() -> dict:
    from analysis.common.solvers import ccx_version, find_ccx

    ccx = find_ccx()
    return {"platform": platform.platform(), "cpus": os.cpu_count(), "python": platform.python_version(),
            "ccx": ccx, "ccx_version": ccx_version(ccx) if ccx else None}


# ------------------------------------------------------------------ solvers
def _cantilever_inp(work: Path, size_mm: float) -> Path:
    """用 analysis 的正常流程生成一个悬臂静力算例（200×20×20，45 钢，端部 500 N），留下 job.inp（只用来改 *STATIC 那一行）"""
    import gmsh

    import analysis
    from analysis.common.solvers import find_ccx
    from analysis.fea import study as S

    step = str(work / "bar.step")
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("bar")
    gmsh.model.occ.addBox(0, 0, 0, 200, 20, 20)
    gmsh.model.occ.synchronize()
    gmsh.write(step)
    gmsh.finalize()
    faces = analysis.run("fea", {"analysis": "faces", "step_path": step})["data"]["faces"]
    root = next(f["id"] for f in faces if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6)
    tip = next(f["id"] for f in faces if f["kind"] == "plane" and abs(f["center"][0] - 200) < 1e-6)
    st = {"format": "fea-study/1", "name": "probe", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
          "supports": [{"type": "fixed", "body": "b1", "faces": [root]}],
          "loads": [{"type": "force", "body": "b1", "faces": [tip], "vector_n": [0, 0, -500]}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": size_mm}, "checks": {"convergence": False}}
    kd = work / "keep"
    S.run(st, find_ccx(), keep_dir=str(kd))
    return next(kd.rglob("job.inp"))


def _run_ccx(inp_text: str, env_extra: dict, work: Path, timeout: int = 1800) -> dict:
    from analysis.common.solvers import find_ccx
    from analysis.fea.solve import ccx_env

    d = Path(tempfile.mkdtemp(dir=work))
    (d / "job.inp").write_text(inp_text, encoding="utf-8")
    env = ccx_env(dict(os.environ, **env_extra))
    for k, v in env_extra.items():          # ccx_env 只管 OMP_NUM_THREADS 与 BLAS；这里显式给的以这里为准
        env[k] = v
    t = time.perf_counter()
    r = subprocess.run([find_ccx(), "-i", "job"], cwd=d, capture_output=True, text=True, timeout=timeout, check=False, env=env)
    sec = time.perf_counter() - t
    out = r.stdout + r.stderr
    using = sorted(set(re.findall(r"Using up to \d+ cpu\(s\) for [^\n.]+", out)))
    errs = [x.strip() for x in out.splitlines() if "*ERROR" in x][:5]
    frd = d / "job.frd"
    return {"rc": r.returncode, "seconds": round(sec, 2), "using": using, "errors": errs,
            "frd": frd.is_file() and frd.stat().st_size > 0, "u_max_mm": _umax(frd) if frd.is_file() else None}


def _umax(frd: Path) -> float | None:
    """frd 里位移块的最大合位移（只为比较不同求解器结果是否一致）"""
    best, on = None, False
    for line in frd.read_text(errors="replace").splitlines():
        if line.startswith(" -4  DISP"):
            on = True
            continue
        if on and line.startswith(" -3"):
            break
        if on and line.startswith(" -1"):
            v = [float(line[13 + 12 * i:25 + 12 * i]) for i in range(3)]
            m = (v[0] ** 2 + v[1] ** 2 + v[2] ** 2) ** 0.5
            best = m if best is None else max(best, m)
    return best


def cmd_solvers(a) -> dict:
    work = Path(tempfile.mkdtemp(prefix="fea-probe-"))
    inp = _cantilever_inp(work, a.size).read_text(encoding="utf-8")
    m = re.search(r"\*STATIC[^\n]*", inp, re.IGNORECASE)
    if not m:
        raise SystemExit("job.inp 里没有 *STATIC")
    n = a.threads
    res = {"machine": machine(), "nodes": _nodes(inp), "solvers": {}, "threads": {}}
    one = thread_env("base", 1)
    for s in SOLVERS:
        res["solvers"][s] = _run_ccx(inp.replace(m.group(0), f"*STATIC, SOLVER={s}"), one, work)
        print(s, res["solvers"][s], flush=True)
    sp = inp.replace(m.group(0), "*STATIC, SOLVER=SPOOLES")
    for cfg in CONFIGS:
        res["threads"][cfg] = _run_ccx(sp, thread_env(cfg, n), work)
        print(cfg, res["threads"][cfg], flush=True)
    return res


def _nodes(inp: str) -> int:
    m = re.search(r"\*NODE[^\n]*\n(.*?)\n\*", inp, re.DOTALL | re.IGNORECASE)
    return len(m.group(1).splitlines()) if m else 0


# ------------------------------------------------------------------ repro
def _key(r: dict) -> str:
    return r["case"] + " | " + " / ".join(r["quantity"])


def _one_run(cases, env_extra: dict, work: Path) -> tuple[dict, dict, float]:
    from assist.fea_verification import run_tests

    old = {k: os.environ.get(k) for k in env_extra}
    os.environ.update(env_extra)
    try:
        t = time.perf_counter()
        rows, outcome = run_tests(cases, work)
        sec = time.perf_counter() - t
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    vals = {}
    for r in rows:
        vals[_key(r)] = r.get("computed")
    return vals, outcome, sec


def compare(base: dict, other: dict) -> dict:
    same, diff, worst, missing = 0, [], 0.0, sorted(set(base) ^ set(other))
    for k in sorted(set(base) & set(other)):
        x, y = base[k], other[k]
        if x == y:
            same += 1
            continue
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            rel = abs(x - y) / max(abs(x), 1e-300)
            worst = max(worst, rel)
            diff.append({"key": k, "base": x, "run": y, "rel": rel})
        else:
            diff.append({"key": k, "base": x, "run": y, "rel": None})
    diff.sort(key=lambda d: -(d["rel"] if d["rel"] is not None else 1e9))
    return {"same": same, "different": len(diff), "max_rel": worst, "missing": missing, "worst": diff[:10]}


def cmd_repro(a, save=lambda d: None) -> dict:
    from assist.fea_verification import load_cases

    cases = load_cases()["cases"]
    work = Path(tempfile.mkdtemp(prefix="fea-repro-"))
    out = {"machine": machine(), "config": a.config, "threads": a.threads, "cases": len(cases), "runs": []}
    base, oc, sec = _one_run(cases, thread_env("serial", 1), work)
    out["base"] = {"seconds": round(sec, 1), "values": len(base), "failed": sorted(k for k, v in oc.items() if v == "fail")}
    print("base", out["base"], flush=True)
    save(out)
    if not base:
        raise SystemExit("基准一遍一个数都没记下（依赖没装全？）：不往下比")
    for i in range(a.runs):
        vals, oc, sec = _one_run(cases, thread_env(a.config, a.threads), work)
        c = compare(base, vals)
        c.update(run=i + 1, seconds=round(sec, 1), failed=sorted(k for k, v in oc.items() if v == "fail"))
        out["runs"].append(c)
        print(a.config, i + 1, {k: c[k] for k in ("same", "different", "max_rel", "seconds", "missing", "failed")}, flush=True)
        save(out)                          # 每遍存一次：任务到时限被取消也留下已算的（12-12 两台都在第 4、5 遍被取消）
    out["reproducible"] = all(r["different"] == 0 and not r["missing"] for r in out["runs"])
    out["max_rel"] = max((r["max_rel"] for r in out["runs"]), default=0.0)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("solvers")
    s.add_argument("--threads", type=int, default=os.cpu_count() or 1)
    s.add_argument("--size", type=float, default=2.0, help="网格尺寸 mm（2 mm 约 3 万节点）")
    s.add_argument("--out", required=True)
    r = sub.add_parser("repro")
    r.add_argument("--config", choices=sorted(CONFIGS), required=True)
    r.add_argument("--threads", type=int, default=os.cpu_count() or 1)
    r.add_argument("--runs", type=int, default=5)
    r.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)

    def save(d):
        Path(a.out).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")

    res = cmd_solvers(a) if a.cmd == "solvers" else cmd_repro(a, save)
    save(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

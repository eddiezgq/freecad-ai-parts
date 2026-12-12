"""问渠有限元 F3 标定（细则-F3 第五节第 2 步）：求解器内存峰值与耗时随节点数怎么变，3 层网格并排算能快多少。

    python tools/fea_scale_calib.py --part examples/apps/out/cobot_joint/RJ-201.step --out scale/calib-RJ-201.json

每个零件：
1. 标定：网格尺寸取 包络对角线 / N（N = 15、22、32、46、66、95，节点数超过 --max-nodes 就停），每个尺寸生成一次线性静力
   算例（最长方向一端的面固定、另一端的面加 1000 N 横向力），分别用 SPOOLES、ITERATIVE SCALING、ITERATIVE CHOLESKY 算，
   记节点数、单元数、网格耗时、求解耗时、求解器进程内存峰值（Linux 读 /proc/<pid>/status 的 VmHWM，Windows 用 psutil 的
   peak_wset，都是操作系统记的峰值，不是抽样）、最大位移（三种求解器互相核对）。估计放不下或上一个尺寸已超时的跳过，并记原因。
2. 并排：收敛核查那 3 层（尺寸 h、h/1.6、h/1.6²，h = 对角线 / 30 即缺省网格），先顺序算、再 3 个求解进程同时算（每个单线程），
   比总耗时、内存峰值之和，并逐位比两种算法的位移结果（frd 位移块原文）。
只在单线程下测（细则-F3 第二节第 1 条：CalculiX 内部多线程不开）。不联网、不调用 LLM。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DIVS = (15, 22, 32, 46, 66, 95)
SOLVERS = ("SPOOLES", "ITERATIVE SCALING", "ITERATIVE CHOLESKY")
FORCE_N = 1000.0


class _Got(BaseException):
    """截下 job.inp 后跳出求解流程（BaseException：不被流程里的 except Exception 吞掉）"""


def pick_faces(faces: list[dict], bbox: list[float]) -> tuple[list[int], list[int], int, int]:
    """最长方向 a：两端（面的包络整个落在端面 0.5 mm 以内）的面分别当固定面与加载面；力沿最短方向 b"""
    ext = [bbox[i + 3] - bbox[i] for i in range(3)]
    a = max(range(3), key=lambda i: ext[i])
    b = min(range(3), key=lambda i: ext[i])
    lo = [f["id"] for f in faces if f["bbox"][a + 3] <= bbox[a] + 0.5]
    hi = [f["id"] for f in faces if f["bbox"][a] >= bbox[a + 3] - 0.5]
    if not lo or not hi:                         # 两端是圆头之类：取整个落在两端 5 % 长度以内的面
        band = 0.05 * ext[a]
        lo = lo or [f["id"] for f in faces if f["bbox"][a + 3] <= bbox[a] + band]
        hi = hi or [f["id"] for f in faces if f["bbox"][a] >= bbox[a + 3] - band]
    if not lo or not hi:                         # 还没有（两端都是跨得很长的柱面）：取中心最靠两端的各一个面
        mid = {f["id"]: (f["bbox"][a] + f["bbox"][a + 3]) / 2 for f in faces}
        lo = lo or [min(mid, key=mid.get)]
        hi = hi or [max(mid, key=mid.get)]
    if not lo or not hi:
        raise SystemExit(f"最长方向两端找不到面（a={a}）")
    return lo, hi, a, b


def study_for(step: str, size_mm: float) -> dict:
    import analysis

    d = analysis.run("fea", {"analysis": "faces", "step_path": step})["data"]
    lo, hi, _a, b = pick_faces(d["faces"], d["solid"]["bbox_mm"])
    vec = [0.0, 0.0, 0.0]
    vec[b] = -FORCE_N
    return {"format": "fea-study/1", "name": "calib", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "b1", "faces": lo}],
            "loads": [{"type": "force", "body": "b1", "faces": hi, "vector_n": vec}],
            "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": size_mm, "max_elements": 10 ** 9},
            "checks": {"convergence": False}}


def make_inp(step: str, size_mm: float, dest: Path) -> dict:
    """走正常流程（网格、写 inp、核对 inp），在调 CalculiX 那一刻把 job.inp 截下来；返回节点数、单元数、网格耗时"""
    from analysis.common.solvers import find_ccx
    from analysis.fea import solve as SV
    from analysis.fea import study as S

    orig = SV._ccx

    def grab(ccx, tmp, limit, budget=None):
        src = os.path.join(tmp, "job.inp")
        with open(src, encoding="utf-8") as f:
            if not re.search(r"^\*STATIC", f.read(), re.IGNORECASE | re.MULTILINE):
                return orig(ccx, tmp, limit, budget)        # 流程里先算的辅助步（如约束检查的模态）照常算
        shutil.copy(src, dest)
        raise _Got

    SV._ccx = grab
    t = time.perf_counter()
    try:
        S.run(study_for(step, size_mm), find_ccx())
    except _Got:
        pass
    finally:
        SV._ccx = orig
    sec = time.perf_counter() - t
    if not dest.is_file():
        raise RuntimeError("没截到 job.inp")
    text = dest.read_text(encoding="utf-8")
    return {"nodes": _count(text, "NODE"), "elements": _count(text, "ELEMENT"), "mesh_seconds": round(sec, 1)}


def _count(inp: str, kw: str) -> int:
    n = 0
    for m in re.finditer(rf"^\*{kw}\b[^\n]*\n(.*?)(?=^\*)", inp, re.DOTALL | re.MULTILINE | re.IGNORECASE):
        n += sum(1 for line in m.group(1).splitlines() if line.strip() and not line.startswith("**"))
    return n


def with_solver(inp: str, solver: str) -> str:
    m = re.search(r"^\*STATIC[^\n]*", inp, re.IGNORECASE | re.MULTILINE)
    if not m:
        raise SystemExit("job.inp 里没有 *STATIC")
    return inp.replace(m.group(0), f"*STATIC, SOLVER={solver}", 1)


def _peak_mb(pid: int) -> float | None:
    """操作系统记下的进程内存峰值（MB）；进程已退出或量不到返回 None"""
    if platform.system() == "Linux":
        try:
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
        except OSError:
            return None
        return None
    try:
        import psutil

        mi = psutil.Process(pid).memory_info()
        return getattr(mi, "peak_wset", mi.rss) / 2 ** 20
    except Exception:  # noqa: BLE001 — 进程刚退出等，量不到照实返回 None
        return None


class Job:
    """起一个 CalculiX 进程（单线程环境），边算边记内存峰值"""

    def __init__(self, inp_text: str, work: Path, tag: str):
        from analysis.common.solvers import find_ccx
        from analysis.fea.solve import ccx_env

        self.dir = work / tag
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "job.inp").write_text(inp_text, encoding="utf-8")
        env = ccx_env(dict(os.environ, FAP_CCX_THREADS="1"))
        self.log = open(self.dir / "ccx.log", "w", encoding="utf-8", errors="replace")  # noqa: SIM115 — 进程结束时在 wait() 里关
        self.t0 = time.perf_counter()
        self.p = subprocess.Popen([find_ccx(), "-i", "job"], cwd=self.dir, stdout=self.log, stderr=subprocess.STDOUT, env=env)
        self.peak = 0.0
        self._th = threading.Thread(target=self._watch, daemon=True)
        self._th.start()

    def _watch(self):
        while self.p.poll() is None:
            v = _peak_mb(self.p.pid)
            if v:
                self.peak = max(self.peak, v)
            time.sleep(0.2)

    def wait(self, timeout: float) -> dict:
        try:
            rc = self.p.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            self.p.kill()
            rc = self.p.wait()
            timed_out = True
        sec = time.perf_counter() - self.t0
        self._th.join(2)
        self.log.close()
        out = (self.dir / "ccx.log").read_text(errors="replace")
        frd = self.dir / "job.frd"
        disp = _disp_block(frd) if frd.is_file() else ""
        return {"rc": rc, "timed_out": timed_out, "seconds": round(sec, 2), "peak_mb": round(self.peak, 1),
                "errors": [x.strip() for x in out.splitlines() if "*ERROR" in x][:3], "u_max_mm": _umax(disp),
                "_disp": disp}


def _disp_block(frd: Path) -> str:
    lines, on = [], False
    for line in frd.read_text(errors="replace").splitlines():
        if line.startswith(" -4  DISP"):
            on = True
        elif on and line.startswith(" -3"):
            break
        if on:
            lines.append(line)
    return "\n".join(lines)


def _umax(disp: str) -> float | None:
    best = None
    for line in disp.splitlines():
        if line.startswith(" -1"):
            v = [float(line[13 + 12 * i:25 + 12 * i]) for i in range(3)]
            m = math.sqrt(sum(x * x for x in v))
            best = m if best is None else max(best, m)
    return best


def available_mb() -> float | None:
    from analysis.fea.solve import available_mb as av

    return av()


def skip_reason(solver: str, nodes: int, last: dict | None, timeout: float) -> str:
    """估计放不下，或上一个（更粗的）尺寸已超时 / 用了超过三成时限：跳过，免得把机器拖死"""
    from analysis.fea.solve import estimate_mb

    if last and (last.get("timed_out") or last.get("skipped")):
        return "上一个尺寸已超时或跳过"
    if last and last.get("seconds") and last["seconds"] > 0.3 * timeout:
        return f"上一个尺寸用了 {last['seconds']:.0f} 秒，下一个估计超时"
    av = available_mb()
    est = estimate_mb(solver if solver == "SPOOLES" else "ITERATIVE SCALING", nodes)
    if av and 0.5 * est > 0.85 * av:         # 旧公式偏高约一倍：按一半看，仍超过可用的八成五就不算
        return f"旧公式估计 {est:.0f} MB（按一半 {0.5 * est:.0f}），可用 {av:.0f} MB"
    return ""


def calib(step: str, work: Path, max_nodes: int, timeout: float, rows: list, save=lambda: None) -> list[dict]:
    from analysis.fea.geometry import load_step  # noqa: F401 — 先确认 gmsh 可用

    last = {}
    bb = _bbox(step)
    diag = math.dist(bb[:3], bb[3:])
    for n in DIVS:
        size = round(diag / n, 4)
        d = work / f"n{n}"
        d.mkdir(parents=True, exist_ok=True)
        try:
            info = make_inp(step, size, d / "job.inp")
        except Exception as exc:  # noqa: BLE001 — 网格失败照实记，停在这里
            rows.append({"div": n, "size_mm": size, "error": f"{type(exc).__name__}: {exc}"[:300]})
            break
        row = {"target_nodes": n, "size_mm": size, **info, "available_mb": available_mb(), "solvers": {}}
        print(json.dumps({k: v for k, v in row.items() if k != "solvers"}), flush=True)
        inp = (d / "job.inp").read_text(encoding="utf-8")
        for s in SOLVERS:
            why = skip_reason(s, info["nodes"], last.get(s), timeout)
            if why:
                row["solvers"][s] = {"skipped": why}
            else:
                r = Job(with_solver(inp, s), d, s.replace(" ", "_")).wait(timeout)
                r.pop("_disp")
                row["solvers"][s] = r
            last[s] = row["solvers"][s]
            print(" ", s, row["solvers"][s], flush=True)
        rows.append(row)
        save()
        shutil.rmtree(d, ignore_errors=True)
        if info["nodes"] > max_nodes:
            break
    return rows


def _bbox(step: str) -> list[float]:
    import analysis

    return analysis.run("fea", {"analysis": "faces", "step_path": step})["data"]["solid"]["bbox_mm"]


def parallel(step: str, work: Path, timeout: float, levels: int = 3, ratio: float = 1.6, div: int = 30) -> dict:
    bb = _bbox(step)
    h = math.dist(bb[:3], bb[3:]) / div
    inps, info = [], []
    for k in range(levels):
        d = work / f"lv{k}"
        d.mkdir(parents=True, exist_ok=True)
        info.append({"size_mm": round(h / ratio ** k, 4), **make_inp(step, h / ratio ** k, d / "job.inp")})
        inps.append(with_solver((d / "job.inp").read_text(encoding="utf-8"), "SPOOLES"))
    t = time.perf_counter()
    seq = [Job(x, work / "seq", f"lv{k}").wait(timeout) for k, x in enumerate(inps)]
    seq_sec = time.perf_counter() - t
    t = time.perf_counter()
    jobs = [Job(x, work / "par", f"lv{k}") for k, x in enumerate(inps)]
    par = [j.wait(timeout) for j in jobs]
    par_sec = time.perf_counter() - t
    same = [a["_disp"] == b["_disp"] and bool(a["_disp"]) for a, b in zip(seq, par)]
    for r in seq + par:
        r.pop("_disp")
    return {"levels": info, "sequential": {"seconds": round(seq_sec, 1), "runs": seq},
            "parallel": {"seconds": round(par_sec, 1), "runs": par, "peak_sum_mb": round(sum(r["peak_mb"] for r in par), 1)},
            "speedup": round(seq_sec / par_sec, 3) if par_sec else None, "bitwise_same": same}


def size_for_nodes(step: str, target: int, tries: int = 5) -> tuple[float, int]:
    """找一个网格尺寸，使节点数在 target 的 ±25 % 内（只划网格不算；节点数大约 ∝ 尺寸^-2.2）"""
    from analysis.common.solvers import find_ccx
    from analysis.fea import solve as SV
    from analysis.fea import study as S

    bb = _bbox(step)
    size = math.dist(bb[:3], bb[3:]) / 30
    n = 0
    for _ in range(tries):
        st = study_for(step, size)
        got = {}
        orig = SV._ccx

        def grab(c, tmp, limit, budget=None, *, _g=got, _o=orig):
            with open(os.path.join(tmp, "job.inp"), encoding="utf-8") as f:
                text = f.read()
            if re.search(r"^\*STATIC", text, re.IGNORECASE | re.MULTILINE):
                _g["n"] = _count(text, "NODE")
                raise _Got
            return _o(c, tmp, limit, budget)

        from analysis.fea import scale

        SV._ccx, keep = grab, scale.PROBE_MIN_NODES
        scale.PROBE_MIN_NODES = 10 ** 12           # 找尺寸时不试算：第一个静力输入就是正式网格
        try:
            st["checks"] = {"convergence": False}
            S.run(st, find_ccx())
        except _Got:
            pass
        finally:
            SV._ccx, scale.PROBE_MIN_NODES = orig, keep
        n = got.get("n", 0)
        if not n or abs(n / target - 1) <= 0.25:
            break
        size *= (n / target) ** (1 / 2.2)
    return round(size, 4), n


def estimate_check(step: str, targets=(80000, 200000)) -> list[dict]:
    """细则-F3 验收“估计”：按正常流程算（含算前试算外推，收敛核查关掉、只算一次），比外推的耗时、内存与正式求解实测。
    网格尺寸按目标节点数找（各零件曲率加密不同，按对角线比例取的尺寸节点数差很多）"""
    from analysis.common.solvers import find_ccx
    from analysis.fea import scale
    from analysis.fea import solve as SV
    from analysis.fea import study as S

    rows = []
    for n in targets:
        size, _n_found = size_for_nodes(step, n)
        got = {"plan": None, "runs": []}
        orig_plan, orig_ccx = scale.plan, SV._ccx

        def plan(*a, _o=orig_plan, _g=got):
            _g["plan"] = _o(*a)
            return _g["plan"]

        def ccx(c, tmp, limit, budget=None, *, _o=orig_ccx, _g=got):
            r = _o(c, tmp, limit, budget)
            with open(os.path.join(tmp, "job.inp"), encoding="utf-8") as f:
                m = re.search(r"^\*(STATIC[^\n]*|FREQUENCY|BUCKLE)", f.read(), re.MULTILINE | re.IGNORECASE)
            _g["runs"].append({"after_plan": _g["plan"] is not None, "kind": m.group(1) if m else None,
                               "seconds": round(r.seconds, 2), "peak_mb": round(r.peak_mb, 1) if r.peak_mb else None})
            return r

        scale.plan, SV._ccx = plan, ccx
        t = time.perf_counter()
        try:
            st = study_for(step, size)
            st["checks"] = {"convergence": False}
            _res, msgs = S.run(st, find_ccx())
            err = None
        except Exception as exc:  # noqa: BLE001 — 照实记
            msgs, err = [], f"{type(exc).__name__}: {exc}"[:300]
        finally:
            scale.plan, SV._ccx = orig_plan, orig_ccx
        pl = got["plan"] or {}
        main = [r for r in got["runs"] if r["after_plan"] and (r["kind"] or "").upper().startswith("STATIC")]
        row = {"target_nodes": n, "size_mm": size, "seconds_total": round(time.perf_counter() - t, 1), "error": err, "messages": msgs[:5],
               "nodes": pl.get("nodes"), "probe": pl.get("probe"), "estimates": pl.get("estimates"), "solver": pl.get("solver"),
               "estimate_seconds": pl.get("seconds"), "estimate_mb": pl.get("mb"), "runs": got["runs"]}
        if main and pl.get("seconds"):
            row["actual_seconds"], row["actual_mb"] = main[0]["seconds"], main[0]["peak_mb"]
            row["err_seconds"] = round(pl["seconds"] / main[0]["seconds"] - 1, 3)
            row["err_mb"] = round(pl["mb"] / main[0]["peak_mb"] - 1, 3) if pl.get("mb") and main[0]["peak_mb"] else None
        rows.append(row)
        print(json.dumps({k: row.get(k) for k in ("target_nodes", "nodes", "solver", "estimate_seconds", "actual_seconds", "err_seconds",
                                                  "estimate_mb", "actual_mb", "err_mb", "error")}, ensure_ascii=False), flush=True)
    return rows


def machine() -> dict:
    from analysis.common.solvers import ccx_version, find_ccx

    ccx = find_ccx()
    return {"platform": platform.platform(), "cpus": os.cpu_count(), "python": platform.python_version(),
            "ccx": ccx, "ccx_version": ccx_version(ccx) if ccx else None, "available_mb": available_mb()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--part", required=True, help="STEP 文件")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-nodes", type=int, default=1_200_000)
    ap.add_argument("--timeout", type=float, default=3600)
    ap.add_argument("--skip", choices=("calib", "parallel"), action="append", default=[])
    ap.add_argument("--estimate", action="store_true", help="只做验收“估计”：外推与实测对比（细则-F3 第三节）")
    a = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="fea-calib-"))
    step = str(Path(a.part).resolve())
    res = {"machine": machine(), "part": Path(a.part).name, "force_n": FORCE_N}
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    def save():
        out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    if a.estimate:
        res["estimate"] = estimate_check(step)
        save()
        return 0
    if "parallel" not in a.skip:
        res["parallel"] = parallel(step, work / "par", a.timeout)
        print("parallel", {k: res["parallel"][k] for k in ("speedup", "bitwise_same")}, flush=True)
        save()
    if "calib" not in a.skip:
        res["calib"] = []
        calib(step, work / "calib", a.max_nodes, a.timeout, res["calib"], save)
    save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

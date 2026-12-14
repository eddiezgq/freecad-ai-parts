"""多体动力学参数研究（ADR-0097 D7b，补充十九）：扫描、试验设计、优化。每次评估都是一次真实的多体计算。"""

from __future__ import annotations

import copy
import itertools
import math
import time

import numpy as np

from analysis.mbd.dae.expr import ExprError, compile_expr

PENALTY = 1e6
MAX_EVAL = 300


class StudyError(ValueError):
    pass


# ---------------------------------------------------------------- 指标
def series(data: dict, path: str):
    """结果里的点号路径 → 数组（如 measures.th.values、motions.m.effort、actuators.motor、joints.J1.force_n.0）"""
    cur = data
    parts = path.split(".")
    for k, p in enumerate(parts):
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and cur and isinstance(cur[0], list):
            cur = [row[int(p)] for row in cur]           # 每个时刻的第几个分量
        else:
            raise StudyError(f"结果里没有 {'.'.join(parts[:k + 1])}")
    arr = np.asarray(cur, float)
    if arr.ndim == 2:                                     # 向量序列取大小
        arr = np.linalg.norm(arr, axis=1)
    return arr


def metric(data: dict, m: dict) -> float:
    if m["kind"] == "frequency":
        lin = data.get("linear")
        if not lin:
            raise StudyError(f"指标 {m['id']}：frequency 要用线性化分析")
        fs = sorted(x["frequency_hz"] for x in lin["modes"] if x["frequency_hz"] > 1e-6)
        n = m.get("mode", 1)
        if len(fs) < n:
            raise StudyError(f"指标 {m['id']}：只有 {len(fs)} 阶非零频率")
        return float(fs[n - 1])
    if "series" not in m:
        raise StudyError(f"指标 {m['id']}：要写 series")
    y = series(data, m["series"])
    t = np.asarray(data["times_s"], float)
    if len(y) != len(t):
        raise StudyError(f"指标 {m['id']}：{m['series']} 不是时间序列")
    sel = t >= m.get("from_time_s", -math.inf)
    t, y = t[sel], y[sel]
    k = m["kind"]
    if k == "max":
        return float(y.max())
    if k == "min":
        return float(y.min())
    if k == "peak_abs":
        return float(np.abs(y).max())
    if k == "final":
        return float(y[-1])
    if k == "mean":
        return float(np.trapezoid(y, t) / (t[-1] - t[0])) if len(t) > 1 else float(y[0])
    if k == "rms":
        return float(math.sqrt(np.trapezoid(y * y, t) / (t[-1] - t[0]))) if len(t) > 1 else float(abs(y[0]))
    if k == "ise":
        try:
            ref = compile_expr(m["reference"])
        except (KeyError, ExprError) as exc:
            raise StudyError(f"指标 {m['id']}：ise 要写 reference 表达式") from exc
        e = np.array([ref(tt) for tt in t]) - y
        return float(np.trapezoid(e * e, t))
    raise StudyError(f"不认识的指标 {k}")


# ---------------------------------------------------------------- 变量与取样
def _pointer_set(model, path, value):
    cur = model
    parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")[1:]]
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur[p]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        if last not in cur:
            raise StudyError(f"模型里没有 {path}")
        cur[last] = value


def _scale(v, u):
    if v.get("log"):
        return math.exp(math.log(v["low"]) + u * (math.log(v["high"]) - math.log(v["low"])))
    return v["low"] + u * (v["high"] - v["low"])


def _unscale(v, x):
    if v.get("log"):
        return (math.log(x) - math.log(v["low"])) / (math.log(v["high"]) - math.log(v["low"]))
    return (x - v["low"]) / (v["high"] - v["low"])


def grid(variables):
    axes = [[_scale(v, u) for u in np.linspace(0, 1, v.get("levels", 5))] for v in variables]
    return [dict(zip([v["name"] for v in variables], combo, strict=True)) for combo in itertools.product(*axes)]


def latin_hypercube(variables, n, seed=0):
    rng = np.random.default_rng(seed)
    cols = []
    for _ in variables:
        cols.append((rng.permutation(n) + rng.random(n)) / n)
    return [{v["name"]: _scale(v, float(cols[j][i])) for j, v in enumerate(variables)} for i in range(n)]


# ---------------------------------------------------------------- 运行
def check(study: dict):
    from kb.validation import errors

    errs = errors("mbd-study.schema.json", study)
    if errs:
        raise StudyError("研究设置不符合 schema：" + "；".join(errs[:5]))
    errs = errors("mbd-model.schema.json", study["model"])
    if errs:
        raise StudyError(f"模型不符合 schema：{'；'.join(errs[:5])}")
    ids = {m["id"] for m in study["metrics"]}
    if study.get("objective") and study["objective"]["metric"] not in ids:
        raise StudyError(f"目标指标 {study['objective']['metric']} 不在 metrics 里")
    for c in study.get("constraints") or []:
        if c["metric"] not in ids:
            raise StudyError(f"约束指标 {c['metric']} 不在 metrics 里")
    for v in study["variables"]:
        if v["low"] >= v["high"]:
            raise StudyError(f"变量 {v['name']}：low 要小于 high")
        if v.get("log") and v["low"] <= 0:
            raise StudyError(f"变量 {v['name']}：按对数取值时 low 要大于 0")
        if not is_cad(v):
            _pointer_set(copy.deepcopy(study["model"]), v["path"], v["low"])
    if study["method"] == "optimize" and not study.get("objective"):
        raise StudyError("优化要写 objective")


CAD_PREFIX = "/cad:"


def is_cad(v) -> bool:
    """变量指向 CAD 文档里的参数（零件尺寸、位置，ADR-0219）：路径 /cad:对象名/属性[/分量]，不改模型文件"""
    return v["path"].startswith(CAD_PREFIX)


def evaluate(study, x, base_dir=None, prepare=None):
    from analysis.mbd.dae.run import run_model

    t0 = time.time()
    try:
        model = copy.deepcopy(prepare(x) if prepare is not None else study["model"])
    except Exception as exc:  # noqa: BLE001 — 改 CAD 失败（尺寸不合法等）记为这次评估失败
        return {"variables": dict(x), "metrics": None, "feasible": False, "error": f"改 CAD 失败：{exc}",
                "elapsed_s": time.time() - t0}
    for v in study["variables"]:
        if not is_cad(v):
            _pointer_set(model, v["path"], float(x[v["name"]]))
    try:
        data, _ = run_model(model, base_dir)
        vals = {m["id"]: metric(data, m) for m in study["metrics"]}
    except Exception as exc:  # noqa: BLE001 — 单次评估失败记下原因，不中断整个研究
        return {"variables": dict(x), "metrics": None, "feasible": False, "error": str(exc), "elapsed_s": time.time() - t0}
    viol = []
    for c in study.get("constraints") or []:
        val = vals[c["metric"]]
        if "max" in c and val > c["max"]:
            viol.append(f"{c['metric']} = {val:.4g} > {c['max']}")
        if "min" in c and val < c["min"]:
            viol.append(f"{c['metric']} = {val:.4g} < {c['min']}")
    return {"variables": dict(x), "metrics": vals, "feasible": not viol, "violations": viol, "error": None,
            "elapsed_s": time.time() - t0}


def _score(study, ev):
    """优化用的目标值（越小越好）：违反约束加罚"""
    if ev["metrics"] is None:
        return PENALTY * 10
    obj = study["objective"]
    val = ev["metrics"][obj["metric"]]
    val = -val if obj.get("sense") == "maximize" else val
    pen = 0.0
    for c in study.get("constraints") or []:
        m = ev["metrics"][c["metric"]]
        scale = max(abs(c.get("max", c.get("min", 1.0))), 1e-12)
        if "max" in c and m > c["max"]:
            pen += (m - c["max"]) / scale
        if "min" in c and m < c["min"]:
            pen += (c["min"] - m) / scale
    return val + PENALTY * pen


def run(study: dict, base_dir=None, prepare=None) -> dict:
    """prepare(x)：有 CAD 变量（ADR-0219）时，由问渠 CAD 按 x 改零件尺寸、位置并重建模型，返回新模型"""
    check(study)
    cad = [v["name"] for v in study["variables"] if is_cad(v)]
    if cad and prepare is None:
        raise StudyError(f"设计变量 {'、'.join(cad)} 指向 CAD 参数（/cad:…），要在问渠 CAD 的参数研究窗口里算")
    t0 = time.time()
    vs = study["variables"]
    method = study["method"]
    evals = []
    if method == "grid":
        pts = grid(vs)
        if len(pts) > MAX_EVAL:
            raise StudyError(f"网格 {len(pts)} 个点，超过 {MAX_EVAL}：减少档数")
        evals = [evaluate(study, x, base_dir, prepare) for x in pts]
    elif method == "latin_hypercube":
        n = study.get("samples", 10 * len(vs))
        evals = [evaluate(study, x, base_dir, prepare) for x in latin_hypercube(vs, n, study.get("seed", 0))]
    else:
        opt = study.get("optimizer") or {}
        nmax = min(opt.get("max_evaluations", 60), MAX_EVAL)
        algo = opt.get("algorithm", "nelder_mead")
        names = [v["name"] for v in vs]
        if algo == "nelder_mead":
            from scipy.optimize import minimize

            x0 = opt.get("x0") or {}
            u0 = [min(max(_unscale(v, x0[v["name"]]), 0.0), 1.0) if v["name"] in x0 else 0.5 for v in vs]

            def f(u):
                if len(evals) >= nmax:
                    raise _Stop
                x = {n_: _scale(v, float(min(max(ui, 0.0), 1.0))) for n_, v, ui in zip(names, vs, u, strict=True)}
                ev = evaluate(study, x, base_dir, prepare)
                evals.append(ev)
                return _score(study, ev)

            try:
                minimize(f, u0, method="Nelder-Mead", bounds=[(0, 1)] * len(vs),
                         options={"maxfev": nmax, "xatol": 1e-4, "fatol": 1e-10, "initial_simplex": _simplex(u0)})
            except _Stop:
                pass
        elif algo == "slsqp":
            _slsqp(study, vs, names, opt, nmax, evals, base_dir, prepare)
        else:
            try:
                import optuna
            except ImportError as exc:
                raise StudyError("TPE 要装 optuna：pip install -e \".[optimize]\"") from exc
            optuna.logging.set_verbosity(optuna.logging.WARNING)
            sampler = optuna.samplers.TPESampler(seed=study.get("seed", 0))
            st = optuna.create_study(direction="minimize", sampler=sampler)

            def obj(trial):
                x = {v["name"]: trial.suggest_float(v["name"], v["low"], v["high"], log=bool(v.get("log"))) for v in vs}
                ev = evaluate(study, x, base_dir, prepare)
                evals.append(ev)
                return _score(study, ev)

            st.optimize(obj, n_trials=nmax)
    ok = [e for e in evals if e["metrics"] is not None and e["feasible"]]
    best = []
    if study.get("objective") and ok:
        sgn = -1 if study["objective"].get("sense") == "maximize" else 1
        best = sorted(ok, key=lambda e: sgn * e["metrics"][study["objective"]["metric"]])[:5]
    notes = []
    if best:
        notes += _active_bounds(study, best[0])
    if method == "optimize" and algo_of(study) == "nelder_mead" and best:
        nmax = min((study.get("optimizer") or {}).get("max_evaluations", 60), MAX_EVAL)
        k = next(i for i, e in enumerate(evals) if e is best[0])
        if len(evals) >= nmax and k >= len(evals) - max(3, len(evals) // 10):
            # 线索第 85 条：Nelder–Mead 用满评估上限、最优点出现在最后几次时多半还没收敛
            notes.append(f"Nelder–Mead 用满了评估上限 {nmax} 次，最优点出现在第 {k + 1} 次（最后几次），多半还没收敛："
                         "加大 max_evaluations 再算，或换起点核对")
    si = study.pop("_slsqp_info", None)
    if si is not None:
        notes.append(f"SLSQP（ADR-0146）：梯度用中心差分（相对步长 {FD_REL:g}）；仿真 {si['function']} 次求函数值、"
                     f"{si['gradient']} 次求梯度；" + ("已收敛" if si["success"] else f"没收敛：{si['message']}"))
        if study["model"].get("contacts") or any(j.get("friction") for j in study["model"].get("joints") or []):
            notes.append("模型里有接触或摩擦，目标、约束可能不光滑，差分梯度可能不可靠：建议用 Nelder–Mead 或 TPE 对照")
    return {"name": study["name"], "method": method, "evaluations": evals, "best": best, "notes": notes,
            "n_failed": sum(1 for e in evals if e["metrics"] is None), "elapsed_s": time.time() - t0}


FD_REL = 1e-4          # ADR-0146：中心差分的相对步长（按变量区间宽度）


def _slsqp(study, vs, names, opt, nmax, evals, base_dir, prepare=None):
    """ADR-0146（书线索第 85 条）：SLSQP，变量归一到 [0, 1]，约束直接进算法（g ≥ 0），梯度用中心差分。
    同一点只算一次；评估次数（含梯度用的）不超过 nmax。结果在 study 的 _slsqp_info 里给 run() 写说明"""
    import numpy as np
    from scipy.optimize import minimize

    cache, info = {}, {"function": 0, "gradient": 0, "message": "", "success": False}
    mode = ["function"]

    def ev_at(u):
        u = np.clip(np.asarray(u, float), 0.0, 1.0)
        key = tuple(np.round(u, 12))
        if key not in cache:
            if len(evals) >= nmax:
                raise _Stop
            x = {n_: _scale(v, float(ui)) for n_, v, ui in zip(names, vs, u, strict=True)}
            ev = evaluate(study, x, base_dir, prepare)
            evals.append(ev)
            info[mode[0]] += 1
            cache[key] = ev
        return cache[key]

    obj = study["objective"]
    cons = study.get("constraints") or []
    x0 = opt.get("x0") or {}
    u0 = np.array([min(max(_unscale(v, x0[v["name"]]), 0.0), 1.0) if v["name"] in x0 else 0.5 for v in vs])
    first = ev_at(u0)
    if first["metrics"] is None:
        raise StudyError(f"起点算不出来：{first['error']}")
    f_scale = max(abs(first["metrics"][obj["metric"]]), 1e-12)

    def fval(ev):
        if ev["metrics"] is None:
            raise StudyError(f"SLSQP 求值失败：{ev['error']}（梯度法要每一点都算得出，换 Nelder–Mead 或 TPE）")
        v = ev["metrics"][obj["metric"]] / f_scale
        return -v if obj.get("sense") == "maximize" else v

    def gvals(ev):
        fval(ev)
        out = []
        for c in cons:
            m = ev["metrics"][c["metric"]]
            scale = max(abs(c.get("max", c.get("min", 1.0))), 1e-12)
            if "max" in c:
                out.append((c["max"] - m) / scale)
            if "min" in c:
                out.append((m - c["min"]) / scale)
        return np.array(out)

    def grad(fun):
        def g(u):
            mode[0] = "gradient"
            try:
                u = np.asarray(u, float)
                cols = []
                for k in range(len(u)):
                    up, dn = u.copy(), u.copy()
                    up[k], dn[k] = min(1.0, u[k] + FD_REL), max(0.0, u[k] - FD_REL)
                    cols.append((fun(ev_at(up)) - fun(ev_at(dn))) / (up[k] - dn[k]))
                return np.array(cols).T
            finally:
                mode[0] = "function"
        return g

    constraints = []
    if cons:
        constraints = [{"type": "ineq", "fun": lambda u: gvals(ev_at(u)), "jac": grad(gvals)}]
    try:
        res = minimize(lambda u: fval(ev_at(u)), u0, method="SLSQP", jac=grad(fval), bounds=[(0, 1)] * len(vs),
                       constraints=constraints, options={"maxiter": 100, "ftol": 1e-10})
        info.update(message=str(res.message), success=bool(res.success))
    except _Stop:
        info["message"] = f"用满评估上限 {nmax} 次"
    study["_slsqp_info"] = info


def algo_of(study):
    return (study.get("optimizer") or {}).get("algorithm", "nelder_mead")


BOUND_REL = 1e-3       # 变量离上下界不到范围的这个比例：在界上
ACTIVE_REL = 1e-3      # 约束余量不到限值的这个比例：约束起作用


def _active_bounds(study, ev):
    """《多体动力学》书第 45 章线索第 86 条（问渠 CAD 0.5 细则 A6-22）：最优点 kp = 2.0 正是变量上限、峰值 10.19989° 贴着约束 10.2°，
    结果只列变量与指标。这里标出在界上的变量、起作用的约束和余量，提示考虑放宽范围"""
    out = []
    for v in study["variables"]:
        x = float(ev["variables"][v["name"]])
        span = float(v["high"]) - float(v["low"])
        for side, b in (("下界", v["low"]), ("上界", v["high"])):
            if span > 0 and abs(x - float(b)) <= BOUND_REL * span:
                out.append(f"最优点的变量 {v['name']} = {x:.6g} 在{side}（{float(b):g}）上：真正的最优可能在范围外，考虑放宽范围")
    for c in study.get("constraints") or []:
        m = ev["metrics"][c["metric"]]
        for key, txt in (("max", "上限"), ("min", "下限")):
            if key in c:
                lim = float(c[key])
                gap = (lim - m) if key == "max" else (m - lim)
                if gap >= 0 and gap <= ACTIVE_REL * max(abs(lim), 1e-12):
                    out.append(f"约束 {c['metric']} 起作用：最优点 {m:.6g}，{txt} {lim:g}，余量 {gap:.3g}——"
                               "结论受这条约束限制，放宽它目标还能更好")
    return out


class _Stop(Exception):
    pass


def _simplex(u0):
    n = len(u0)
    s = [list(u0)]
    for i in range(n):
        p = list(u0)
        p[i] = p[i] + 0.25 if p[i] <= 0.5 else p[i] - 0.25
        s.append(p)
    return np.array(s)

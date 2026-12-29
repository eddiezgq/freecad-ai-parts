"""设计研究（细则-F17，ADR-0338，schema/fea-design.schema.json）：改尺寸、载荷、材料后逐个真算，或边推测边真算找最好的方案。

规矩：
- 推测（高斯过程）只决定下一个算谁；表里每个方案都是真算的，入选方案再做完整的可信度核查，结论由它给；
- 推测误差用留一检验估（每次留一个点不用、拿它检验）；点数不够或误差超限就先补点，不推荐；
- 重建失败、载荷面认不准的方案没有结果，不参加推测；
- 每算完一个点就存盘；同一份研究再跑一遍会直接取用算过的点，结果与一次算完相同。
不联网、不调用 LLM。重建几何由调用方给（FreeCAD 后台进程，freecad_addon.fc.fem_rebuild）。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import time
from pathlib import Path

import numpy as np

MIN_START = 8
PER_VAR_START, PER_VAR_MAX = 4, 10
EXPLORE_EVERY = 3                    # 每 3 次推荐里有 1 次去试没把握的地方
IMPROVE = 1e-3                       # 比现在最好的好这么多（相对）才算“更好”
N_CAND = 2048
MAX_FINALS = 4                       # 完整核查最多做几次（每种材料）
AT_BOUND = 0.01
STEP_KINDS = ("static", "modal", "buckling")
NEEDS = {"stress_max": "static", "safety_factor": "static", "displacement_max": "static", "frequency": "modal",
         "buckling_factor": "buckling"}
UNITS = {"mass": "kg", "stress_max": "MPa", "safety_factor": "", "displacement_max": "mm", "frequency": "Hz", "buckling_factor": ""}
NOT_A_QUANTITY = {"faces", "edges", "vertices", "layup", "axis", "point_mm", "center_mm"}


class DesignInvalid(ValueError):
    pass


class PointFailed(RuntimeError):
    """这个方案做不出来或算不了（写进表里，不影响别的方案）"""


# ---------------------------------------------------------------- 核对

def _get(study: dict, path: str) -> float:
    o = study
    keys = path.strip("/").split("/")
    if set(keys) & NOT_A_QUANTITY:
        raise DesignInvalid(f"{path} 不是能改的量（面号、方向、位置不能当变量）")
    try:
        for k in keys:
            o = o[int(k)] if isinstance(o, list) else o[k]
    except (KeyError, IndexError, ValueError, TypeError):
        raise DesignInvalid(f"算例里没有 {path}") from None
    if isinstance(o, bool) or not isinstance(o, (int, float)):
        raise DesignInvalid(f"算例里的 {path} 不是数")
    return float(o)


def _put(study: dict, path: str, value: float) -> None:
    keys = path.strip("/").split("/")
    o = study
    for k in keys[:-1]:
        o = o[int(k)] if isinstance(o, list) else o[k]
    o[int(keys[-1]) if isinstance(o, list) else keys[-1]] = value


def validate(design: dict) -> None:
    from analysis.fea.study import StudyInvalid
    from analysis.fea.study import validate as check_study
    from kb.validation import errors

    errs = errors("fea-design.schema.json", design)
    if errs:
        raise DesignInvalid("研究不符合格式：" + "；".join(errs[:5]))
    st = design["study"]
    try:
        check_study(st)
    except StudyInvalid as e:
        raise DesignInvalid(f"原始方案的算例有问题：{e}") from e
    kinds = {s["id"]: s["type"] for s in st["steps"]}
    bad = sorted({k for k in kinds.values() if k not in STEP_KINDS})
    if bad:
        raise DesignInvalid(f"设计研究现在只支持静力、频率、屈曲，算例里有：{'、'.join(bad)}")
    if any(b.get("plasticity") or b.get("nonlinear") for b in st["bodies"]) or \
            any(c.get("type") != "tie" for c in st.get("connections") or []) or st.get("cracks"):
        raise DesignInvalid("设计研究现在只支持线性算例：不能有塑性材料、接触、螺栓、裂纹")
    names = [v["name"] for v in design["variables"]]
    if len(set(names)) != len(names):
        raise DesignInvalid("变量重名")
    for v in design["variables"]:
        if not v["low"] < v["high"]:
            raise DesignInvalid(f"变量 {v['name']} 的下限要小于上限")
        if v.get("path"):
            _get(st, v["path"])
    cad = [v for v in design["variables"] if v.get("cad")]
    if cad:
        if len(st["bodies"]) > 1:
            raise DesignInvalid("改尺寸时算例里只能有一个零件")
        if design["geometry"][0]["body"] != st["bodies"][0]["id"]:
            raise DesignInvalid(f"算例里没有实体 {design['geometry'][0]['body']}")
        if any(p.get("point_mm") or p.get("linearize") for p in st.get("probes") or []):
            raise DesignInvalid("改尺寸时不能用按坐标取点的探针：尺寸一变，同一个坐标就不是同一个位置")
        if any(ld["type"] in ("remote_load", "patch_force") for ld in st.get("loads") or []):
            raise DesignInvalid("改尺寸时不能用按坐标给作用点的载荷（远程载荷、局部面载荷）：作用点不会跟着零件走")
    mids = [m["id"] for m in design["metrics"]]
    if len(set(mids)) != len(mids):
        raise DesignInvalid("指标重名")
    for m in design["metrics"]:
        if m["kind"] == "mass":
            continue
        if m["step"] not in kinds:
            raise DesignInvalid(f"指标 {m['id']}：算例里没有分析步 {m['step']}")
        if kinds[m["step"]] != NEEDS[m["kind"]]:
            raise DesignInvalid(f"指标 {m['id']}：分析步 {m['step']} 算不出这个结果")
    used = [c["metric"] for c in design.get("constraints") or []] + ([design["objective"]["metric"]] if design.get("objective") else [])
    for u in used:
        if u not in mids:
            raise DesignInvalid(f"目标或限制用到的指标 {u} 没有定义")
    for c in design.get("constraints") or []:
        if "min" in c and "max" in c and c["min"] > c["max"]:
            raise DesignInvalid(f"限制 {c['metric']} 的下限大于上限")
    mats = design.get("materials")
    if mats and mats["body"] not in [b["id"] for b in st["bodies"]]:
        raise DesignInvalid(f"算例里没有实体 {mats['body']}")
    lim = {v["name"]: v for v in design["variables"]}
    for i, p in enumerate(design.get("points") or [], 1):
        for k, x in (p.get("values") or {}).items():
            if k not in lim:
                raise DesignInvalid(f"方案 {i}：没有变量 {k}")
            if not lim[k]["low"] <= x <= lim[k]["high"]:
                raise DesignInvalid(f"方案 {i}：{k} = {x:g} 超出范围 {lim[k]['low']:g}–{lim[k]['high']:g}")
            if abs(_snap(lim[k], x) - x) > 1e-9 * max(1.0, abs(x)):
                raise DesignInvalid(f"方案 {i}：{k} = {x:g} 不在步长 {lim[k]['step']:g} 的格子上")
        if p.get("material") and (not mats or p["material"] not in mats["ids"]):
            raise DesignInvalid(f"方案 {i}：材料 {p['material']} 不在要比较的材料里")


def _snap(v: dict, x: float) -> float:
    if not v.get("step"):
        return min(max(x, v["low"]), v["high"])
    k = min(max(round((x - v["low"]) / v["step"]), 0), math.floor((v["high"] - v["low"]) / v["step"] + 1e-9))
    return round(v["low"] + k * v["step"], 10)


def violation(design: dict, metrics: dict, scale: dict | None = None) -> float:
    """超限程度（相对，取最大）；都满足为 0。scale：各指标先乘的修正系数"""
    out = 0.0
    for c in design.get("constraints") or []:
        y = metrics[c["metric"]] * (scale or {}).get(c["metric"], 1.0)
        if "max" in c:
            out = max(out, (y - c["max"]) / (abs(c["max"]) or 1.0))
        if "min" in c:
            out = max(out, (c["min"] - y) / (abs(c["min"]) or 1.0))
    return max(out, 0.0)


# ---------------------------------------------------------------- 推测

def _kernel(A, B, ell):
    d = math.sqrt(5) * np.sqrt((((A[:, None] - B[None]) / ell) ** 2).sum(-1))
    return (1 + d + d * d / 3) * np.exp(-d)


class Surrogate:
    """高斯过程（Matérn 5/2，每个变量各自的长度尺度，线性趋势）。结果全为正时在对数上拟合。x 已归一到 0–1"""

    def __init__(self, X, y, theta=None):
        self.X = np.asarray(X, float)
        y = np.asarray(y, float)
        self.log = bool((y > 0).all())
        z = np.log(y) if self.log else y
        self.mean, self.std = (0.0, 1.0) if self.log else (float(z.mean()), float(z.std()) or 1.0)
        self.z = (z - self.mean) / self.std
        self.theta = self._fit() if theta is None else theta
        self._nll(self.theta)

    def _fit(self):
        from scipy.optimize import minimize

        d = self.X.shape[1]
        best = None
        for l0 in (0.5, 2.0):
            r = minimize(self._nll, np.log([l0] * d + [1e-4]), method="L-BFGS-B",
                         bounds=[(-2.5, 3.0)] * d + [(math.log(1e-8), math.log(1e-1))])
            if best is None or r.fun < best.fun:
                best = r
        return best.x

    def _basis(self, A):
        """点数不够时不带线性趋势"""
        return np.c_[np.ones(len(A)), A] if len(self.X) >= 2 * self.X.shape[1] + 2 else np.ones((len(A), 1))

    def _nll(self, th):
        n = len(self.z)
        C = _kernel(self.X, self.X, np.exp(th[:-1])) + (math.exp(th[-1]) + 1e-10) * np.eye(n)
        L = np.linalg.cholesky(C)
        G = np.linalg.solve(L, self._basis(self.X))
        a = np.linalg.solve(L, self.z)
        self.beta = np.linalg.lstsq(G, a, rcond=None)[0]
        r = a - G @ self.beta
        self.L, self.alpha = L, np.linalg.solve(L.T, r)
        q = G.shape[1]
        self.s2 = max(float(r @ r) / (n - q), 1e-16)
        return 0.5 * (n - q) * math.log(self.s2) + float(np.log(np.diag(L)).sum()) + 0.5 * np.linalg.slogdet(G.T @ G)[1]

    def _z(self, A):
        A = np.atleast_2d(A)
        k = _kernel(A, self.X, np.exp(self.theta[:-1]))
        w = np.linalg.solve(self.L, k.T)
        return self._basis(A) @ self.beta + k @ self.alpha, np.sqrt(np.maximum(self.s2 * (1 - (w * w).sum(0)), 0))

    def predict(self, A):
        """（推测值, 相对标准差）"""
        z, s = self._z(A)
        z = z * self.std + self.mean
        return (np.exp(z), s) if self.log else (z, s * self.std / np.maximum(np.abs(z), 1e-12))

    def loo90(self) -> float:
        """留一检验的相对误差，90 % 分位（点数少时取最大的）"""
        n = len(self.z)
        e = []
        for i in range(n):
            m = np.arange(n) != i
            y = np.exp(self.z) if self.log else self.z * self.std + self.mean
            p = Surrogate(self.X[m], y[m], self.theta).predict(self.X[[i]])[0][0]
            e.append(abs(p / y[i] - 1) if y[i] else abs(p))
        return float(np.sort(e)[min(math.ceil(0.9 * (n + 1)), n) - 1])


# ---------------------------------------------------------------- 真算

class Evaluator:
    """真算一个方案：重建几何 → 认载荷面 → 计算 → 取指标。rebuild 给 FreeCAD 后台进程的 call（没有 CAD 变量时为 None）"""

    def __init__(self, design: dict, work_dir, rebuild=None, solve=None):
        from analysis.fea import facesig, geometry

        self.d, self.work, self.rebuild = design, Path(work_dir), rebuild
        self.work.mkdir(parents=True, exist_ok=True)
        self.cad = [v for v in design["variables"] if v.get("cad")]
        if solve is None:
            from analysis.fea import run_study as solve
        self.solve = solve
        self.study = copy.deepcopy(design["study"])
        self.base = {v["name"]: _get(self.study, v["path"]) for v in design["variables"] if v.get("path")}
        self.messages: list[str] = []
        if self.cad:
            if rebuild is None:
                raise DesignInvalid("要改 CAD 尺寸，但没有可用的 FreeCAD 后台进程")
            g = design["geometry"][0]
            r = rebuild("rebuild_open", {"document": g["document"], "object": g["object"], "work_dir": str(self.work / "cad")})
            dims = {x["cad"]: x for x in r["dimensions"]}
            for v in self.cad:
                if v["cad"] not in dims:
                    raise DesignInvalid(f"模型里没有能改的尺寸 {v['cad']}")
                if dims[v["cad"]]["unit"] != v["unit"]:
                    raise DesignInvalid(f"{v['cad']} 的单位是 {dims[v['cad']]['unit']}，不是 {v['unit']}")
                self.base[v["name"]] = float(dims[v["cad"]]["value"])
            b = self.study["bodies"][0]
            vol = float(geometry.faces(b["step_path"])[1]["volume_mm3"])
            if abs(r["volume_mm3"] / vol - 1) > 1e-4:
                raise DesignInvalid("FreeCAD 里的零件和算例用的 STEP 不是同一个形状（体积对不上）：先重新导出、确认算例")
            self.base_faces = geometry.faces(b["step_path"])[0]
            self.study = facesig.sign(self.study)
            byid = {int(f["id"]): f for f in self.base_faces}
            self.refine = {int(i): facesig.signature(byid[int(i)]) for i in (self.study.get("mesh") or {}).get("refine_faces") or []}
        for v in design["variables"]:
            if not v["low"] <= self.base[v["name"]] <= v["high"]:
                self.messages.append(f"{v['name']} 的现值 {self.base[v['name']]:g} 不在范围 {v['low']:g}–{v['high']:g} 里")

    def _geometry(self, st: dict, values: dict, out: dict) -> None:
        from analysis.fea import facesig, geometry

        n = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]
        path = str(self.work / "cad" / f"point_{n}.step")
        r = self.rebuild("rebuild_point", {"values": {v["cad"]: values[v["name"]] for v in self.cad}, "step_path": path})
        if not r["ok"]:
            raise PointFailed(f"做不出来：{r['reason']}")
        if r["repaired"]:
            out["repaired"] = r["repaired"]
        b = st["bodies"][0]
        b["step_path"] = path
        used = {int(i) for bid, ids in facesig._refs(st) for i in ids if bid == b["id"]}
        try:
            new, rep = facesig.reconcile(st)
        except facesig.FaceRefError as e:
            raise PointFailed(str(e)) from e
        fs = {int(f["id"]): f for f in geometry.faces(path)[0]}
        diag = self._diag(fs)
        moved = (rep.get(b["id"]) or {}).get("map") or {}
        old = {int(f["id"]): f for f in self.base_faces}
        for i in used:                                         # 面签名认出来的，再和 FreeCAD 自己的面名字对一次
            j = int(moved.get(str(i), i))
            nm = min(r["named_faces"], key=lambda f: math.dist(f["base_mm"], old[i]["center"]))
            if math.dist(nm["base_mm"], old[i]["center"]) > 1e-3 * diag or nm["now_mm"] is None:
                continue                                       # 重做过的圆角面名字会变：只用面签名
            if math.dist(nm["now_mm"], fs[j]["center"]) > 1e-3 * diag:
                raise PointFailed(f"载荷或支承的面 {i} 认不准：按形状认是面 {j}，按 FreeCAD 的名字认是另一个面")
        if self.refine:
            keep = [facesig.match(s, list(fs.values()), diag, any_area=True)[0] for s in self.refine.values()]
            if None in keep:                                   # 少了加密，应力会偏低，和别的方案没法比
                raise PointFailed("网格加密的面在新形状上认不准：各方案的网格不一致，结果没法比")
            new["mesh"]["refine_faces"] = keep
        st.clear()
        st.update(new)

    @staticmethod
    def _diag(fs: dict) -> float:
        c = np.array([f["center"] for f in fs.values()])
        return float(np.linalg.norm(c.max(0) - c.min(0))) or 1.0

    def __call__(self, values: dict, material: str | None = None, final: bool = False) -> dict:
        """返回 {ok, metrics, ...} 或 {ok: False, reason}。final：按算例原来的设置做完整核查"""
        t0 = time.time()
        out: dict = {"ok": True}
        try:
            st = copy.deepcopy(self.study)
            full = {**self.base, **values}
            for v in self.d["variables"]:
                if v.get("path"):
                    _put(st, v["path"], full[v["name"]])
            if material:
                next(b for b in st["bodies"] if b["id"] == self.d["materials"]["body"])["material"] = material
            if self.cad:
                self._geometry(st, full, out)
            st["checks"] = {**(st.get("checks") or {}), "convergence": final}
            r = self.solve(st)
            if r["status"] != "ok":
                raise PointFailed("；".join(str(m) for m in r.get("messages") or ["没有算出"]))
            out["metrics"] = self._metrics(st, r["data"], out)
            if final:
                out["trust"] = {s["id"]: s.get("trust") for s in r["data"]["steps"]}
                out["verdict"] = r["data"].get("trust_verdict") or "unknown"
                out["study"], out["result"] = st, r
        except PointFailed as e:
            out = {"ok": False, "reason": str(e), **({"repaired": out["repaired"]} if out.get("repaired") else {})}
        out["seconds"] = round(time.time() - t0, 2)
        return out

    def _metrics(self, st: dict, data: dict, out: dict) -> dict:
        from analysis.common import materials
        from analysis.fea import facesig, geometry

        steps = {s["id"]: s for s in data["steps"]}
        res = {}
        for m in self.d["metrics"]:
            s = steps.get(m.get("step"))
            k = m["kind"]
            if k == "mass":
                y = 0.0
                for b in st["bodies"]:
                    info = geometry.faces(b["step_path"])
                    if b.get("kind") == "beam":
                        raise DesignInvalid("梁单元的重量现在算不了：指标里去掉重量")
                    vol = sum(f["area_mm2"] for f in info[0]) * b["thickness_mm"] if b.get("kind") == "shell" else info[1]["volume_mm3"]
                    y += vol * 1e-9 * materials.get(b["material"])["density_kg_m3"]
            elif k == "stress_max":
                y = s["vm_max_mpa"]
            elif k == "safety_factor":
                y = s["strength_mpa"] / s["vm_max_mpa"] if s.get("strength_mpa") and s.get("vm_max_mpa") else None
            elif k == "displacement_max":
                y = s["u_max_mm"]
            elif k == "frequency":
                fr = s["freqs"]
                y = fr[m["mode"] - 1]["hz"] if len(fr) >= m["mode"] else None
            else:
                y = min((f for f in s["load_factors"] if f > 0), default=None)      # 负的是载荷反向才失稳
            if y is None or not math.isfinite(float(y)):
                raise PointFailed(f"没有算出指标 {m['id']}")
            res[m["id"]] = float(y)
            if k in ("stress_max", "safety_factor") and s.get("vm_max_faces"):
                fid = int(s["vm_max_faces"][0])
                out["stress_at_mm"] = s.get("vm_max_at")
                if self.cad:                                    # 换算成原始方案的面号，才能比“最大应力有没有换地方”
                    fs = geometry.faces(st["bodies"][0]["step_path"])[0]
                    f = next(f for f in fs if int(f["id"]) == fid)
                    fid = facesig.match(facesig.signature(f), self.base_faces, self._diag({x["id"]: x for x in fs}),
                                        any_area=True)[0]
                out.setdefault("stress_face", {})[m["id"]] = fid
        return res

    def close(self) -> str:
        """收尾：换回原始尺寸核对一次。返回问题（没有则空串）"""
        if not self.cad:
            return ""
        why = self.rebuild("rebuild_check", {})["reason"]
        self.rebuild("rebuild_close", {})
        return why


# ---------------------------------------------------------------- 存盘与续算

def fingerprint(design: dict) -> str:
    """算出结果的那部分内容的指纹：原始算例、几何文件、变量定义、指标。换了目标、限制、方案表，算过的点照用"""
    from analysis.fea.facesig import sha256

    files = [b["step_path"] for b in design["study"]["bodies"]] + [g["document"] for g in design.get("geometry") or []]
    key = {"study": design["study"], "geometry": design.get("geometry"), "metrics": design["metrics"], "materials": design.get("materials"),
           "variables": [{k: v.get(k) for k in ("name", "cad", "path", "unit")} for v in design["variables"]],
           "files": [sha256(p) if Path(p).is_file() else p for p in files]}
    return hashlib.sha256(json.dumps(key, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Journal:
    """算过的点，一行一个；指纹不同的旧记录不用"""

    def __init__(self, path, mark: str):
        self.path, self.mark, self.rows = Path(path) if path else None, mark, {}
        if self.path and self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:                    # 写到一半被打断的最后一行
                    continue
                if r.get("mark") == mark:
                    self.rows[r["key"]] = r["out"]

    @staticmethod
    def key(values: dict, material, final: bool) -> str:
        return json.dumps([{k: round(float(v), 9) for k, v in sorted(values.items())}, material, final], ensure_ascii=False)

    def put(self, key: str, out: dict) -> None:
        self.rows[key] = out
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"mark": self.mark, "key": key, "out": out}, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- 两种用法

class _Run:
    def __init__(self, design, evaluate, base, journal, on_point, on_estimate):
        self.d, self.ev, self.base, self.j = design, evaluate, base, journal
        self.on_point, self.on_estimate, self.asked = on_point, on_estimate, False
        self.rows: list[dict] = []

    def solve(self, values, material, role, planned, final=False, name=None, predicted=None) -> dict:
        full = {**self.base, **values}
        key = Journal.key(full, material, final)
        out = self.j.rows.get(key)
        if out is None:
            out = self.ev(full, material, final)
            self.j.put(key, out)
        row = {"n": len(self.rows) + 1, "role": role, "source": "solved", "values": full, **({"material": material} if material else {}),
               **({"name": name} if name else {}), **({"predicted": predicted} if predicted else {}), **out}
        if out["ok"]:
            row["violation"] = round(violation(self.d, out["metrics"]), 9)
            row["feasible"] = row["violation"] == 0
        self.rows.append(row)
        if self.on_point:
            self.on_point(row)
        if not self.asked and out["ok"] and not final:          # 决定 10：按第一个点的实测时间报总用时，太长先问
            self.asked = True
            left = out["seconds"] * max(planned - 1, 0)
            if self.on_estimate and not self.on_estimate(left):
                raise Stopped("估计用时太长，没有开始")
        return row


class Stopped(Exception):
    pass


def _lhs(d: int, n: int, seed: int):
    rng = np.random.default_rng(seed)
    return (np.array([rng.permutation(n) for _ in range(d)]).T + rng.random((n, d))) / n


class _Space:
    def __init__(self, variables):
        self.v = variables
        self.lo = np.array([v["low"] for v in variables], float)
        self.hi = np.array([v["high"] for v in variables], float)

    def unit(self, values) -> np.ndarray:
        return (np.array([values[v["name"]] for v in self.v], float) - self.lo) / (self.hi - self.lo)

    def values(self, u) -> dict:
        return {v["name"]: _snap(v, float(self.lo[i] + u[i] * (self.hi[i] - self.lo[i]))) for i, v in enumerate(self.v)}

    def candidates(self, best, seed) -> list[dict]:
        """铺满整个范围的点，加上现在最好的方案附近的点；按步长取整、去重"""
        d = len(self.v)
        U = _lhs(d, N_CAND, seed)
        if best is not None:
            rng = np.random.default_rng(seed + 1)
            b = self.unit(best)
            U = np.vstack([U, np.clip(b + rng.normal(0, 0.08, (N_CAND // 4, d)), 0, 1), np.clip(b + rng.normal(0, 0.02, (N_CAND // 4, d)), 0, 1)])
        U = np.vstack([U, np.array(np.meshgrid(*[[0.0, 1.0]] * d)).reshape(d, -1).T])      # 各个角：最优常在上下限上
        seen, out = set(), []
        for u in U:
            x = self.values(u)
            k = tuple(x.values())
            if k not in seen:
                seen.add(k)
                out.append(x)
        return out


def _near(U, P):
    """U 里每个点到 P 最近的点的距离"""
    return np.sqrt(((U[:, None] - P[None]) ** 2).sum(-1)).min(1)


def _over(design: dict, P: dict, errors: dict, k: float):
    """按推测值加 k 倍误差算的超限程度（k < 0 是往好处想），每个候选一个"""
    v = np.zeros(len(next(iter(P.values()))[0]))
    for c in design.get("constraints") or []:
        y = P[c["metric"]][0]
        e = np.abs(y) * k * errors[c["metric"]]
        if "max" in c:
            v = np.maximum(v, (y + e - c["max"]) / (abs(c["max"]) or 1.0))
        if "min" in c:
            v = np.maximum(v, (c["min"] - y + e) / (abs(c["min"]) or 1.0))
    return v


def _search(run: _Run, material: str | None, seed: int) -> dict:
    d = run.d
    sp = _Space(d["variables"])
    nv = len(sp.v)
    cfg = d.get("search") or {}
    n0 = cfg.get("start_points") or max(MIN_START, PER_VAR_START * nv)
    nmax = max(cfg.get("max_solves") or PER_VAR_MAX * nv, n0 + (0 if cfg.get("max_solves") else 6))
    limit, patience = cfg.get("error_limit_ratio", 0.15), cfg.get("patience", 3)
    obj, sign = d["objective"]["metric"], 1.0 if d["objective"]["sense"] == "minimize" else -1.0
    need = list(dict.fromkeys([obj] + [c["metric"] for c in d.get("constraints") or []]))
    mine: list[dict] = []
    done: set = set()

    def go(x, role, pred=None):
        done.add(tuple(x.values()))
        mine.append(run.solve(x, material, role, nmax, predicted=pred))
        return mine[-1]

    scale: dict = {}                     # 细网格 / 单层网格：完整核查后才有，用来修正后面的判断
    banned: set = set()
    finals: list[dict] = []

    def best():
        ok = [r for r in mine if r["ok"] and r["n"] not in banned and violation(d, r["metrics"], scale) == 0]
        return min(ok, key=lambda r: sign * r["metrics"][obj]) if ok else None

    base = {v["name"]: run.base[v["name"]] for v in sp.v}
    if all(v["low"] <= base[v["name"]] <= v["high"] for v in sp.v):
        go(base, "start")
    s = seed
    while len(mine) < nmax and sum(r["ok"] for r in mine) < n0:         # 起步点；做不出来的不算数，另补
        for u in _lhs(nv, n0, s):
            x = sp.values(u)
            if tuple(x.values()) not in done and len(mine) < nmax and sum(r["ok"] for r in mine) < n0:
                go(x, "start")
        s += 1
        if s - seed > 20:
            break
    out = {"material": material, "start_points": n0, "max_solves": nmax, "errors": {}, "models": None}
    stale, margin, picks = 0, 0.0, 0

    def settle(why) -> bool:
        """搜索停下来时：最好的方案做完整核查。合格就定下；不合格就按核查结果修正判断，返回 True 表示接着找"""
        out["stopped"] = why
        b = best()
        if b is None or len(finals) >= MAX_FINALS:
            return False
        f = run.solve({v["name"]: b["values"][v["name"]] for v in sp.v}, material, "final", nmax, final=True)
        finals.append(f)
        f["checks"] = b["n"]
        if f["ok"] and f["feasible"] and f.get("verdict") != "fail":
            out["final"] = f
            return False
        banned.add(b["n"])
        if f["ok"]:
            for m in need:
                if b["metrics"][m]:
                    scale[m] = f["metrics"][m] / b["metrics"][m]
        out["scale"] = {m: round(x, 4) for m, x in scale.items()}
        return True

    while True:
        ok = [r for r in mine if r["ok"]]
        if len(ok) < MIN_START:
            out["stopped"] = "能做出来的方案太少，没法推测：把范围缩小些"
            break
        X = np.array([sp.unit(r["values"]) for r in ok])
        gp = {m: Surrogate(X, [r["metrics"][m] for r in ok]) for m in need}
        out["errors"] = {m: round(g.loo90(), 4) for m, g in gp.items()}
        out["models"], out["n_fit"] = gp, len(ok)
        good = max(out["errors"].values()) <= limit
        b = best()
        if len(mine) >= nmax:
            if not settle(f"到了次数上限（{nmax} 次）"):
                break
            stale = 0
            continue
        if good and stale >= patience:
            if not settle(f"连续 {patience} 次真算没找到更好的"):
                break
            stale = 0
            continue
        C = [x for x in sp.candidates(b["values"] if b else None, seed + len(mine)) if tuple(x.values()) not in done]
        fail = [sp.unit(r["values"]) for r in mine if not r["ok"]]
        if fail and C:                                                  # 离做不出来的方案比离做得出来的还近：不去
            U = np.array([sp.unit(x) for x in C])
            C = [x for x, bad in zip(C, _near(U, np.array(fail)) < _near(U, X), strict=True) if not bad]
        if not C:
            if not settle("范围里的方案都算过了"):
                break
            stale = 0
            continue
        U = np.array([sp.unit(x) for x in C])
        P = {}
        for m, g in gp.items():
            y, e = g.predict(U)
            P[m] = (y * scale.get(m, 1.0), e)

        y = sign * P[obj][0]
        unsure = np.max([P[m][1] for m in need], axis=0)
        now = sign * b["metrics"][obj] * scale.get(obj, 1.0) if b else math.inf
        hope = (_over(d, P, out["errors"], -1.0) <= 0) & (y - np.abs(y) * out["errors"][obj] < now)
        if not good or picks % EXPLORE_EVERY == EXPLORE_EVERY - 1:      # 补点：可能更好的地方里最没把握的那个
            i, role = int(np.argmax(np.where(hope, unsure, unsure - 1e6) if hope.any() else unsure)), "explore"
        else:
            v = _over(d, P, out["errors"], margin)
            fits = v <= 0
            i = int(np.argmin(np.where(fits, y, np.inf))) if fits.any() else int(np.argmin(v))
            role = "pick"
        picks += good
        r = go(C[i], role, {m: float(P[m][0][i]) for m in need})
        fine = r["ok"] and violation(d, r["metrics"], scale) == 0
        if role == "pick":                                              # 推荐的真算超限：下次留点余量
            margin = 0.0 if fine else 0.5
        better = fine and sign * r["metrics"][obj] * scale.get(obj, 1.0) < now - IMPROVE * abs(now if b else 1.0)
        stale = 0 if better or not good else stale + 1
    out["rows"], out["best"], out["n_finals"] = mine, best(), len(finals)
    return out


def _effects(sp: _Space, gp: Surrogate, centre: dict) -> dict:
    """哪个尺寸最管用：推测模型在整个范围上的方差分解（单独影响、含相互影响），和以入选方案为中心每次只改一个的曲线"""
    d, n = len(sp.v), 2048
    A, B = _lhs(d, n, 11), _lhs(d, n, 12)
    fa, fb = gp.predict(A)[0], gp.predict(B)[0]
    var = float(np.var(np.r_[fa, fb])) or 1.0
    out = {}
    for i, v in enumerate(sp.v):
        M = A.copy()
        M[:, i] = B[:, i]
        fm = gp.predict(M)[0]
        grid = np.linspace(0, 1, 21)
        c = np.repeat(np.clip(sp.unit(centre), 0, 1)[None], 21, 0)
        c[:, i] = grid
        out[v["name"]] = {"single": round(max(float(np.mean(fb * (fm - fa))) / var, 0.0), 4),
                          "total": round(float(np.mean((fa - fm) ** 2)) / 2 / var, 4),
                          "curve": {"x": [float(sp.lo[i] + g * (sp.hi[i] - sp.lo[i])) for g in grid],
                                    "y": [float(q) for q in gp.predict(c)[0]], "source": "predicted"}}
    return out


def run(design: dict, evaluate, *, journal=None, on_point=None, on_estimate=None) -> dict:
    """跑一份研究。evaluate：Evaluator（或测试用的同形函数，带 base 属性）。journal：存盘文件，给了就能中途停、接着算"""
    validate(design)
    base = dict(getattr(evaluate, "base", {}))
    r = _Run(design, evaluate, base, Journal(journal, fingerprint(design)), on_point, on_estimate)
    out: dict = {"format": "fea-design-result/1", "name": design["name"], "method": design["method"], "base": base,
                 "units": {m["id"]: UNITS[m["kind"]] for m in design["metrics"]}, "messages": list(getattr(evaluate, "messages", []))}
    mats = (design.get("materials") or {}).get("ids") or [None]
    if design["method"] == "table":
        for p in design["points"]:
            r.solve(p.get("values") or {}, p.get("material"), "table", len(design["points"]), name=p.get("name"))
    else:
        parts = [_search(r, m, (design.get("search") or {}).get("seed", 0)) for m in mats]
        out["searches"] = [{k: v for k, v in p.items() if k not in ("rows", "models", "best", "final")} for p in parts]
        out["best"] = _finalize(design, parts, out)
        sp = _Space(design["variables"])
        for p, q in zip(parts, out["searches"], strict=True):
            if p["models"]:
                c = (p["best"] or min(p["rows"], key=lambda x: x.get("violation", math.inf)))["values"]
                q["effects"] = {m: _effects(sp, g, c) for m, g in p["models"].items()}
    out["points"] = [{k: v for k, v in x.items() if k not in ("study", "result")} for x in r.rows]
    faces: dict = {}
    for x in r.rows:
        for m, f in (x.get("stress_face") or {}).items():
            faces.setdefault(m, set()).add(f)
    if any(len(v) > 1 for v in faces.values()):
        out["messages"].append("各方案里最大应力不在同一个面上：应力随尺寸的变化不是一条光滑曲线，见表里的“应力所在面”")
    if hasattr(evaluate, "close"):
        why = evaluate.close()
        out["base_check"] = {"ok": not why, "reason": why}
        if why:
            out["messages"].append(f"收尾核对没过，这批结果不能用：{why}")
    return out


def _finalize(design, parts, out) -> dict | None:
    """各材料里通过完整核查的方案，取最好的；没有就说明差在哪"""
    obj, sign = design["objective"]["metric"], 1.0 if design["objective"]["sense"] == "minimize" else -1.0
    ok = [p["final"] for p in parts if p.get("final")]
    if not ok:
        rows = [x for p in parts for x in p["rows"] if x["ok"]]
        if any(p["n_finals"] for p in parts):
            out["messages"].append("排在最前的几个方案都没通过完整核查，没有入选的方案：放宽限制或范围")
        elif rows:
            x = min(rows, key=lambda x: x["violation"])
            out["messages"].append(f"没有找到满足全部限制的方案；最接近的是第 {x['n']} 个，还超 {x['violation'] * 100:.1f} %")
        return None
    f = min(ok, key=lambda x: sign * x["metrics"][obj])
    vals = {v["name"]: f["values"][v["name"]] for v in design["variables"]}
    for v in design["variables"]:
        t = (vals[v["name"]] - v["low"]) / (v["high"] - v["low"])
        if t <= AT_BOUND:
            out["messages"].append(f"{v['name']} 停在下限附近（{vals[v['name']]:.4g}）：放宽范围可能还有更好的")
        elif t >= 1 - AT_BOUND:
            out["messages"].append(f"{v['name']} 停在上限附近（{vals[v['name']]:.4g}）：放宽范围可能还有更好的")
    for tr in f.get("trust", {}).values():                       # 没全过：写明哪一项、怎么办
        for it in (tr or {}).get("items") or []:
            if it["verdict"] != "pass":
                out["messages"].append(f"完整核查里有一项没过：{it['name']}：{it.get('fix') or it['text']}")
    out["messages"].append("入选的是搜到的最好的方案，不保证是整个范围里最好的")
    return {"n": f["n"], "values": vals, **({"material": f["material"]} if f.get("material") else {}), "metrics": f["metrics"],
            "verdict": f["verdict"]}

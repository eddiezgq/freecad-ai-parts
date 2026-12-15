"""夹具接触迭代（ADR-0184 第 1 节；F9 零件变形用）。纯计算：不联网、不调用 LLM；调用本机 CalculiX。

在有限元算例里，定位、支承点是点弹簧（`point_spring`），压紧点、切削力是片上的力（`patch_force`）。这里在单次线性求解外面套一层迭代：
- **只推不拉**：`compression_only`（缺省真）的点，合法向力受拉就去掉（法向、切向一起）重算——每轮只去拉得最厉害的一个点；
  收敛后核被去掉的点：那一小片若压进了支承（沿 direction 的反向移动），加回来再算；
- **摩擦**（回映法，弹塑性一类问题的常规做法）：切向弹簧保留，另记一个滑移量 s——弹簧力 = −k_t (u_t − s)。
  切向力超过 μN 时把 s 挪到正好使切向力 = μN（方向不变），以“k_t·s 的片上的力”加回去再算；没超就保持 s（粘着）。
  切向弹簧一直在，零件在面内不会因为“摩擦只剩力”而约束不住；切向力超出 μN 不到 max(力门槛, μN/1000, 外载/10⁵) 即收敛。
  零件周围约束软时单纯回映收得很慢，滑移量用 Anderson 加速（见 `_Anderson`）。
  有点在滑时结果标“近似”（单调加载、不计加载路径）；
- **预载**（锁住的压紧件、液压支撑）：分两步叠加——第一步带预载的点当力（预载沿 direction 推零件），只加 clamp_loads 点名的
  片上的力（夹紧力；只有 `patch_force` 有名字可点，重力、温度等永远在第二步）；第二步所有点都是弹簧，加其余载荷和摩擦力。
  线性叠加：合力 = 第一步 + 第二步（带预载的点第一步的力就是预载）。
- **可信度**：每一步的反力平衡都按 `trust.balance` 判，有一步不过整体判 `unbalanced`（结果不能用）；网格质量照报。
- **错误分类**：输入错（StudyInvalid、方向不对、重名）、资源不够照常抛异常；只有求解失败、支承全去掉算 `unstable`；网格对不上是 `mesh_mismatch`。
各接触点、片附近加密（半径 2r 的球内单元 r/2），各步、各轮、以及 only_loads 只算一部分载荷时都用同一套网格（才能把位移相加、相减）。
"""

from __future__ import annotations

import copy

import numpy as np

from analysis.common import materials
from analysis.fea import study as S
from analysis.fea import trust

MAX_ROUNDS = 40
FRIC_REL = 1e-3          # 滑移收敛：每点切向力超出 μN 不到 μN 的千分之一，或不到外载的十万分之一（FRIC_ABS）
FRIC_ABS = 1e-5          # ——这么小的力差在切向弹簧上只差 1e-5·F/k_t 的位移，比要判的变形小几个数量级
ANDERSON_M = 5           # 滑移量迭代用 Anderson 加速，记最近几轮


class NoSprings(ValueError):
    pass


class MeshMismatch(RuntimeError):
    pass


def _mats(study: dict) -> dict:
    out = {}
    for b in study["bodies"]:
        out[b["id"]] = materials.get(b["material"])
        materials.require(out[b["id"]], ["elastic_modulus_mpa", "poisson_ratio", "density_kg_m3"], "有限元")
    return out


def _run(study: dict, ccx: str, mats: dict):
    from analysis.fea import solve

    inner = S._inner(study, mats)
    inner["contact_iteration"] = True
    inner["strength_optional"] = True        # 夹具接触迭代只要位移和反力；材料没给强度不报错（ADR-0218 S10：作业材料只有弹性常数）
    inner["refine_balls"] = (study.get("mesh") or {}).get("_balls") or []
    stats, surface, _ = solve.solve_bodies(inner["bodies"], inner, ccx)
    return stats, surface


def _check_input(study: dict) -> dict:
    S.validate(study)
    if len(study["bodies"]) != 1:
        raise S.StudyInvalid("夹具接触迭代只算一个零件")
    if study["bodies"][0].get("plasticity") or any(st.get("type") != "static" or st.get("large_deformation")
                                                   for st in study["steps"]):
        raise S.StudyInvalid("夹具接触迭代只用于线弹性、小变形的静力（叠加才成立）")
    if study.get("connections"):
        raise S.StudyInvalid("夹具接触迭代不带连接、螺栓预紧")
    names = [x["name"] for x in study["supports"] if x["type"] == "point_spring"]
    if not names:
        raise S.StudyInvalid("算例里没有点弹簧")
    if len(set(names)) != len(names):
        raise S.StudyInvalid("点弹簧重名")
    for x in study["supports"]:
        if x["type"] == "point_spring" and abs(float(np.linalg.norm(x["direction"])) - 1.0) > 1e-6:
            raise S.StudyInvalid(f"点弹簧 {x['name']} 的 direction 要是单位向量")
    for x in study.get("loads", []):
        if x.get("faces") and x["type"] != "patch_force":
            raise S.StudyInvalid(f"夹具接触迭代里面上的载荷只用 patch_force（{x['type']} 会加密整个面，各次计算网格对不上）")
    return {x["name"]: x for x in study["supports"] if x["type"] == "point_spring"}


def solve(study: dict, ccx: str, mu: dict[str, float] | None = None, clamp_loads: set[str] | frozenset = frozenset(),
          only_loads: set[str] | None = None, start: dict | None = None, checkpoint=None) -> dict:
    """study：只有一个实体、只有线弹性小变形静力步的算例；mu：{点名: 摩擦系数}，没给的点切向弹簧照挂、不核摩擦；
    clamp_loads：锁住前就有的片上的力（夹紧力）的名字；only_loads：只加这几个片上的力（网格照旧，用来算“只夹紧”的状态，
    与全部载荷的结果用 difference 相减得切削引起的增量）；start：从上一个结果（同一算例的点）的去点、滑移量接着算——
    先只夹紧、再加切削力时把夹紧的结果传进来，摩擦按这个加载顺序走，也少算几轮。输入错、资源不够照常抛异常；算不出、平衡不过、不收敛用 status 报"""
    pts = _check_input(study)
    mu = mu or {}
    mats = _mats(study)
    base = copy.deepcopy(study)
    # 只在各接触点、片附近加密（半径 2r 的球内单元 r/2，片里至少有几个节点），不加密整个面：整面加密在大底面上网格太大
    base.setdefault("mesh", {})["_balls"] = [
        {"center_mm": list(x["point_mm"]), "radius_mm": 2.0 * float(x["radius_mm"]), "size_mm": float(x["radius_mm"]) / 2.0}
        for x in study["supports"] + study.get("loads", []) if x["type"] in ("point_spring", "patch_force")]
    if only_loads is not None:
        base["loads"] = [x for x in base.get("loads", []) if x["type"] == "patch_force" and x.get("name") in only_loads]
    pre = {n for n, x in pts.items() if x.get("preload_n")}
    scale = sum(float(np.linalg.norm(x["vector_n"])) for x in base.get("loads", []) if x["type"] == "patch_force") + \
        sum(abs(float(pts[n]["preload_n"])) for n in pre)
    removed: set[str] = set(start.get("removed", ())) if start else set()
    slip: dict[str, np.ndarray] = {n: np.asarray(v, float) for n, v in (start.get("slip") or {}).items()
                                   if n in pts} if start else {}  # 各点的滑移量 s（切平面内，mm）
    removed &= set(pts)
    ck_key = _ck_key(study, mu, clamp_loads, only_loads) if checkpoint else None
    resumed = _ck_read(checkpoint, ck_key, pts) if checkpoint else None
    if resumed is not None:                                         # 续算：上次算到哪一轮的接触状态（ADR-0218 S16）
        removed, slip = resumed
    hist: list[dict] = []
    seen: dict = {}
    prev = ()
    acc = _Anderson()
    for rnd in range(MAX_ROUNDS):
        try:
            totals, surf, runs = _two_steps(base, ccx, mats, pts, pre, removed, slip, set(clamp_loads))
        except NoSprings as exc:
            return {"status": "unstable", "message": f"第 {rnd + 1} 轮：{exc}", "removed": sorted(removed), "rounds": hist}
        except MeshMismatch as exc:
            return {"status": "mesh_mismatch", "message": str(exc), "rounds": hist}
        except S.StudyInvalid:
            raise
        except RuntimeError as exc:                                 # 求解失败：多半是去掉点后约束不住零件
            return {"status": "unstable", "message": f"第 {rnd + 1} 轮算不出（去掉受拉的点后可能约束不住零件）：{exc}",
                    "removed": sorted(removed), "sliding": sorted(slip), "rounds": hist}
        sliding = _sliding(pts, totals, mu)
        info: dict = {}
        changed = _update(pts, totals, surf, removed, slip, mu, scale, info)
        if changed and not info.get("contact") and info.get("d"):
            acc.step(slip, info["d"])
        else:
            acc.reset()
        hist.append({"round": rnd + 1, "removed": sorted(removed), "sliding": sliding,
                     "slip_change_n": round(info.get("slip_change_n", 0.0), 6)})
        if checkpoint:
            _ck_write(checkpoint, ck_key, removed, slip)
        if not changed:
            break
        key = tuple(sorted(removed))
        if key != prev:                                             # 只数离开的点的反复；滑移量的更新是不动点迭代，会收敛
            seen[key] = seen.get(key, 0) + 1
            prev = key
        if seen.get(key, 0) >= 3:
            flip = sorted({n for h in hist for n in h["removed"]} - set.intersection(*[set(h["removed"]) for h in hist[-4:]]))
            return {"status": "no_converge", "rounds": hist, "flipping": flip,
                    "message": f"接触状态来回变，没收敛：{'、'.join(flip)} 一会儿受压一会儿受拉——多半是这几个点几乎不受力"
                               "（例如侧面定位点没有侧向夹紧力把零件推向它），给它们一个夹紧力，或去掉"}
    else:
        last = hist[-1].get("slip_change_n", 0.0) if hist else 0.0
        return {"status": "no_converge", "rounds": hist,
                "message": f"{MAX_ROUNDS} 轮还没收住：接触状态在变，或摩擦还没收敛（最后一轮切向力超出 μN {last:.3g} N）"}
    slipped = sorted(n for n, v in slip.items() if float(np.linalg.norm(v)) > 0)
    bals = [trust.balance(st.get("balance")) for st in runs]
    bal = next((b for b in bals if b["verdict"] != trust.PASS), bals[0])
    out = {"status": "ok", "points": totals, "removed": sorted(removed), "sliding": sliding, "rounds": hist,
           "slip": {n: [float(x) for x in v] for n, v in sorted(slip.items())}, "slipped": slipped,
           "surface": surf, "balance": bal, "mesh_quality": trust.mesh_quality(runs[0].get("mesh_quality")),
           "mesh_size_mm": runs[0].get("mesh_size_mm"),
           "coarse": sorted(n for n, t in totals.items() if t.get("coarse")),
           "offset": sorted(n for n, t in totals.items() if t.get("offset")),
           "coarse_loads": [c for st in runs for c in st.get("coarse_loads", [])],
           "approximate": bool(sliding or slipped),
           "notes": ["有点滑过（现在在滑或已滑后粘住）：摩擦按单调加载处理、不计加载路径，结果是近似"] if sliding or slipped else []}
    if bal["verdict"] != trust.PASS:
        out["status"] = "unbalanced"
        out["message"] = "外载与支承反力不平衡（例如有方向没有约束、载荷没有着落），结果不能用"
    return out


def _patch_u(surf: dict, pt: dict) -> np.ndarray:
    """一个点那一小片表面节点的平均位移"""
    tri = surf["triangles"][np.isin(surf["face_of_triangle"], list(pt.get("faces") or []))]
    idx = np.unique(tri.ravel())
    X = np.asarray(surf["positions"], float)[idx]
    d = np.linalg.norm(X - np.asarray(pt["point_mm"], float), axis=1)
    sel = idx[d <= float(pt["radius_mm"])]
    if not len(sel):
        sel = idx[[int(np.argmin(d))]]
    return np.asarray(surf["u"], float)[sel].mean(axis=0)


def _sliding(pts, totals, mu) -> list[str]:
    """切向力（投影到切平面，与 `_update` 同一判法）到了 μN 的点（在滑）"""
    out = []
    for n, t in totals.items():
        cap = mu.get(n, 0.0) * t["normal_n"]
        a = np.asarray(pts[n]["direction"], float)
        f = np.asarray(t["tangential_n"], float)
        f = f - (f @ a) * a
        if pts[n].get("tangential_stiffness_n_per_mm") and cap > 0 and float(np.linalg.norm(f)) >= cap * (1 - 1e-3):
            out.append(n)
    return sorted(out)


def _update(pts, totals, surf, removed, slip, mu, scale: float = 1.0, info: dict | None = None) -> bool:
    """改一次接触状态；没改返回 False（收敛）。scale：外载大小，力的门槛是它的百万分之一（不受舍入噪声误判）"""
    tol = 1e-6 * max(scale, 1.0)
    changed = False
    d_all: dict[str, np.ndarray] = {}
    for n, t in totals.items():                                     # 回映：切向力超 μN 就挪滑移量，使它正好 = μN
        kt = pts[n].get("tangential_stiffness_n_per_mm")
        if n in removed or n not in mu or not kt:
            continue
        kt = float(kt)
        a = np.asarray(pts[n]["direction"], float)
        f = np.asarray(t["tangential_n"], float)
        f = f - (f @ a) * a
        cap = mu[n] * max(t["normal_n"], 0.0)
        nf = float(np.linalg.norm(f))
        if nf <= cap + tol:
            d_all[n] = np.zeros(3)                                  # 粘着：滑移量不动（仍放进向量，加速时点集不变）
            continue
        d = (cap / nf - 1.0) * f / kt                               # s_new = s + (cap·f/|f| − f)/k_t
        d_all[n] = d
        if info is not None:
            info["slip_change_n"] = max(info.get("slip_change_n", 0.0), nf - cap)
        if nf - cap > max(tol, FRIC_REL * cap, FRIC_ABS * scale):
            changed = True
    if info is not None:
        info["d"] = d_all
    else:
        for n, d in d_all.items():
            slip[n] = slip.get(n, np.zeros(3)) + d
    if changed:                                                     # 先把摩擦在当前接触状态下收住，再看要不要去点、加点
        return True                                                 # （摩擦没收住时的法向力不可信：会误去点、来回变）
    tension = [(t["normal_n"], n) for n, t in totals.items()
               if n not in removed and pts[n].get("compression_only", True) and t["normal_n"] < -tol]
    if tension:                                                     # 只去拉得最厉害的一个
        n = min(tension)[1]
        removed.add(n)
        slip.pop(n, None)
        if info is not None:
            info["contact"] = True
        return True
    for n in sorted(removed):                                       # 被去掉的点压进了支承、挂回弹簧会受压超过门槛：加回来
        a = np.asarray(pts[n]["direction"], float)
        k = float(pts[n]["normal_stiffness_n_per_mm"])
        if pts[n].get("preload_n") and "u_late" in surf:
            # 带预载的点（锁住的压紧件、液压支撑）：弹簧从锁住时量起，挂回来的力 = 预载 + k × 锁住后压进的量；
            # 用总位移会把锁住前（夹紧那一步）的移动也算进去，误加回、再受拉去掉，来回变（ADR-0218 S16）
            f = float(pts[n]["preload_n"]) - float(_patch_u(dict(surf, u=surf["u_late"]), pts[n]) @ a) * k
        else:
            f = -float(_patch_u(surf, pts[n]) @ a) * k
        if f > tol:
            removed.discard(n)
            if info is not None:
                info["contact"] = True
            return True
    return False


class _Anderson:
    """滑移量的不动点迭代 s ← s + d(s) 用 Anderson 加速（Walker & Ni 2011 的第二类）。
    零件周围的约束比切向弹簧软得多时，单纯回映每轮只把超出的切向力减掉几个百分点（LS-HS 实测每轮剩 0.94），
    几十轮也收不住；Anderson 用最近几轮的 (s, d) 线性组合外推，滑移的点、方向稳定时几轮就到。
    向量里是所有没被去掉、核摩擦的点（粘着的点这一轮 d = 0），点集只在去点、加点时变；一变、或残差变大就清掉历史、
    退回单纯一步（不会比单纯回映差）。外推只改这一轮在滑的点；粘着的点滑移量保持原状（不让外推改掉加载顺序留下的状态）"""

    def __init__(self, m: int = ANDERSON_M):
        self.m = m
        self.reset()

    def reset(self) -> None:
        self.keys: tuple = ()
        self.x = self.r = None
        self.dx: list = []
        self.dr: list = []

    def step(self, slip: dict, d: dict) -> None:
        keys = tuple(sorted(d))
        if keys != self.keys:
            self.reset()
            self.keys = keys
        x = np.concatenate([slip.get(n, np.zeros(3)) for n in keys])
        r = np.concatenate([np.asarray(d[n], float) for n in keys])
        if self.r is not None and np.linalg.norm(r) > 1.5 * np.linalg.norm(self.r):
            self.dx, self.dr = [], []                               # 变坏了：清历史，走单纯一步
        elif self.r is not None:
            self.dx.append(x - self.x)
            self.dr.append(r - self.r)
            self.dx, self.dr = self.dx[-self.m:], self.dr[-self.m:]
        self.x, self.r = x, r
        new = x + r
        if self.dr:
            R = np.stack(self.dr, axis=1)
            X = np.stack(self.dx, axis=1)
            g = np.linalg.lstsq(R, r, rcond=None)[0]
            new = x + r - (X + R) @ g
        for i, n in enumerate(keys):                                # 粘着的点（这一轮 d = 0）滑移量不动：外推只挪在滑的点，
            if np.any(r[3 * i:3 * i + 3]):                          # 粘着点保持原状态（先夹紧、后切削的加载顺序不被外推改掉）
                slip[n] = new[3 * i:3 * i + 3]


def _variant(base: dict, pts: dict, *, removed, slip, as_force: set, loads_filter, add_friction: bool) -> dict:
    st = copy.deepcopy(base)
    sup, extra = [], []
    for x in st["supports"]:
        if x["type"] != "point_spring":
            sup.append(x)
            continue
        n = x["name"]
        if n in removed:
            continue
        if n in as_force:                                        # 第一步：带预载的点当力
            extra.append({"type": "patch_force", "body": x["body"], "faces": x["faces"], "name": n + "·预载",
                          "point_mm": x["point_mm"], "radius_mm": x["radius_mm"],
                          "vector_n": [float(x["preload_n"]) * float(v) for v in x["direction"]]})
            continue
        x = {k: v for k, v in x.items() if k != "preload_n"}
        if n in slip and add_friction and x.get("tangential_stiffness_n_per_mm"):     # 滑移量 s：弹簧力 −k_t(u − s) 中的 k_t·s
            kt = float(x["tangential_stiffness_n_per_mm"])
            extra.append({"type": "patch_force", "body": x["body"], "faces": x["faces"], "name": n + "·滑移",
                          "point_mm": x["point_mm"], "radius_mm": x["radius_mm"],
                          "vector_n": [kt * float(v) for v in slip[n]]})
        sup.append(x)
    if not sup:
        raise NoSprings("支承全去掉了，约束不住零件")
    st["supports"] = sup
    st["loads"] = [x for x in st.get("loads", []) if loads_filter(x)] + extra
    return st


def _ck_key(study: dict, mu, clamp_loads, only_loads) -> str:
    import hashlib
    import json
    blob = json.dumps({"study": study, "mu": mu, "clamp": sorted(clamp_loads),
                       "only": None if only_loads is None else sorted(only_loads)}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _ck_read(path, key: str, pts: dict):
    """续算点：同一算例、同一载荷组合（key 对得上）才用；对不上、读不了当没有"""
    import json
    from pathlib import Path
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("key") != key:
        return None
    return set(d["removed"]) & set(pts), {n: np.asarray(v, float) for n, v in d["slip"].items() if n in pts}


def _ck_write(path, key: str, removed: set, slip: dict) -> None:
    """每轮把下一轮要用的接触状态（去掉的点、滑移量）写下；长算被打断后从这里接着算，结果与不打断相同
    （迭代只靠这两样往下走；“来回变”的计数从续算起重数）"""
    import json
    import os
    from pathlib import Path
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps({"key": key, "removed": sorted(removed),
                               "slip": {n: [float(x) for x in v] for n, v in slip.items()}}), encoding="utf-8")
    os.replace(tmp, p)


def _zero() -> dict:
    return {"normal_n": 0.0, "tangential_n": np.zeros(3), "coarse": False, "offset": False}


def _two_steps(base, ccx, mats, pts, pre, removed, slip, clamp_loads):
    active_pre = pre - removed
    if pre:                                                      # 有预载点就总分两步（全被去掉也分）：加回判据要第二步的位移
        s1 = _variant(base, pts, removed=removed, slip=slip, as_force=active_pre,
                      loads_filter=lambda x: x.get("name") in clamp_loads, add_friction=False)
        # 只有夹紧力（“只夹紧”那次）：第二步只剩摩擦的滑移修正，它属于锁住以前，带预载的点这时还没锁、不当弹簧
        clamp_only = not any(x.get("name") not in clamp_loads for x in base.get("loads", []))
        s2 = _variant(base, pts, removed=removed | pre if clamp_only else removed, slip=slip, as_force=set(),
                      loads_filter=lambda x: x.get("name") not in clamp_loads, add_friction=True)
        r1 = _run(s1, ccx, mats) if s1["loads"] or not s2["loads"] else None
        r2 = _run(s2, ccx, mats) if s2["loads"] else None
        runs = [r for r in (r1, r2) if r is not None]
    else:
        s = _variant(base, pts, removed=removed, slip=slip, as_force=set(),
                     loads_filter=lambda x: True, add_friction=True)
        runs = [_run(s, ccx, mats)]
    totals: dict[str, dict] = {}
    for st, _surf in runs:
        for n, v in (st.get("point_springs") or {}).items():
            t = totals.setdefault(n, _zero())
            t["normal_n"] += v["normal_n"]
            t["tangential_n"] = t["tangential_n"] + np.asarray(v["tangential_n"], float)
            t["coarse"] = t["coarse"] or bool(v.get("coarse"))
            t["offset"] = t["offset"] or bool(v.get("offset"))
    for n in active_pre:                                         # 第一步里它是力：力就是预载
        totals.setdefault(n, _zero())["normal_n"] += float(pts[n]["preload_n"])
    for n, sv in slip.items():                                   # 滑移量的那部分弹簧力（以片上的力加的）记回这个点
        if n in totals:
            totals[n]["tangential_n"] = totals[n]["tangential_n"] + float(pts[n]["tangential_stiffness_n_per_mm"]) * sv
    for n in removed:
        totals[n] = _zero()
    surf = None
    for _st, s_ in runs:
        if surf is None:
            surf = {k: (v.copy() if hasattr(v, "copy") else v) for k, v in s_.items()}
        else:
            if s_["positions"].shape != surf["positions"].shape or not np.allclose(s_["positions"], surf["positions"]):
                raise MeshMismatch("两步的网格不一致，位移不能相加")
            surf["u"] = surf["u"] + s_["u"]
    if pre and surf is not None:                                 # 锁住以后的位移（只第二步）：带预载的点的弹簧从锁住时量起
        surf["u_late"] = np.asarray(r2[1]["u"], float) if r2 is not None else np.zeros_like(np.asarray(surf["u"], float))
    for t in totals.values():
        t["normal_n"] = round(float(t["normal_n"]), 6)
        t["tangential_n"] = [round(float(x), 6) for x in t["tangential_n"]]
    return totals, surf, [st for st, _ in runs]


def face_displacement(surface: dict, face_ids, direction) -> dict:
    """某几个 STEP 平面上节点沿 direction（加工面的法向）的位移：最小、最大、极差，以及扣掉最小二乘平面后的残差极差（平面度）"""
    if direction is None:
        raise ValueError("要给加工面的法向 direction")
    tri = surface["triangles"][np.isin(surface["face_of_triangle"], list(face_ids))]
    if not len(tri):
        raise ValueError(f"表面结果里没有面 {list(face_ids)}")
    idx = np.unique(tri.ravel())
    X = np.asarray(surface["positions"], float)[idx]
    U = np.asarray(surface["u"], float)[idx]
    v = U @ np.asarray(direction, float)
    A = np.hstack([X, np.ones((len(X), 1))])
    coef, *_ = np.linalg.lstsq(A, v, rcond=None)
    res = v - A @ coef
    return {"min_mm": float(v.min()), "max_mm": float(v.max()), "range_mm": float(v.max() - v.min()),
            "form_mm": float(res.max() - res.min()), "nodes": len(idx)}


def difference(full: dict, part: dict) -> dict:
    """同一套网格两次结果的位移差：全部载荷 − 只夹紧 = 切削引起的增量"""
    if full["positions"].shape != part["positions"].shape or not np.allclose(full["positions"], part["positions"]):
        raise MeshMismatch("两次结果的网格不一致，位移不能相减")
    d = dict(full)
    d["u"] = np.asarray(full["u"], float) - np.asarray(part["u"], float)
    return d

"""问渠有限元的安全底线检查（ADR-0201，细则 F1）。

F1-5（算前约束检测）、F1-9（模态零频个数）、F1-1（受压附带屈曲）、F1-2（小变形越界）、F1-4（支承与载荷都写进了求解器输入）、F1-3（温度超出材料性能范围）、F1-6/F1-7（最大应力处的局部网格质量）；ADR-0249 F2-7（接触区分辨率）。
- rigid_check(inner, ccx)：粗网格、带支承做一次模态（不加载荷），频率 < RIGID_HZ 的振型是没有约束住的运动。
  把每个这样的振型投影到 6 个刚体运动（3 个平移、3 个绕形心的转动）上，说出是哪个方向；再看载荷对它做不做功：
  做功 → 零件会被载荷推着走，静力解没有意义，拒绝计算（ConstraintMissing）；不做功 → 照算，但位移不可信。
  投影残差大（不像刚体运动）的零频振型是机构或零能模，单独列出。
- zero_freq_item(n_rigid, allowed)：模态结果里 < 1 Hz 的频率个数与算前检测允许的个数比较（F1-9）。
"""
from __future__ import annotations

import copy
import math

import numpy as np

from analysis.fea import remote as RP
from analysis.fea import trust

NAMES = ("沿 X 平移", "沿 Y 平移", "沿 Z 平移", "绕 X 轴转动", "绕 Y 轴转动", "绕 Z 轴转动")
WORK_TOL = 1e-3          # 载荷在该运动上做的功 / (载荷模之和 × 最大位移) 超过它，算“做功”
RIGID_RESIDUAL = 0.2     # 投影残差 / 振型范数超过它，不算刚体运动（机构或零能模）
N_MODES = 12


class ConstraintMissing(ValueError):
    """约束不足、载荷会推动零件：拒绝计算；消息说缺哪个方向。"""


def rigid_basis(xyz: np.ndarray) -> np.ndarray:
    """节点上 6 个刚体运动（各列已归一化）：(n·3, 6)"""
    c = xyz.mean(axis=0)
    r = xyz - c
    cols = []
    for k in range(3):
        t = np.zeros_like(xyz)
        t[:, k] = 1.0
        cols.append(t.ravel())
    for k in range(3):
        w = np.zeros(3)
        w[k] = 1.0
        cols.append(np.cross(w, r).ravel())
    B = np.array(cols).T
    return B / np.maximum(np.linalg.norm(B, axis=0), 1e-30)


def describe(phi: np.ndarray, B: np.ndarray) -> tuple[list[str], float]:
    """振型 phi (n, 3) 在刚体运动上的分解：返回占比 ≥ 20 % 的运动名称与投影残差比"""
    v = phi.ravel()
    a, *_ = np.linalg.lstsq(B, v, rcond=None)
    res = float(np.linalg.norm(v - B @ a) / max(np.linalg.norm(v), 1e-30))
    share = a ** 2 / max(float(np.sum(a ** 2)), 1e-30)
    return [NAMES[k] for k in np.argsort(-share) if share[k] >= 0.2], res


def _check_setup(inner: dict) -> dict | None:
    """把算例换成只带支承的粗网格模态。有接触、螺栓时不做（模态只用于线性模型）：返回 None"""
    if any(c["type"] == "contact" for c in inner.get("connections") or []) or inner.get("bolts") \
            or any(lk["type"] == "bolt" for lk in inner.get("links") or []):
        return None
    lv = copy.deepcopy(inner)
    for b in lv["bodies"]:
        b["refine_faces"] = []
        b["plastic"] = None
        if (b.get("material") or {}).get("hyper"):          # 橡胶：约束够不够与材料无关，按线弹性、随便一个密度算
            b["material"] = {**{k: v for k, v in b["material"].items() if k != "hyper"}, "poisson_ratio": 0.45,
                             "density_kg_m3": b["material"]["density_kg_m3"] or 1000.0}
        keep = []
        for ld in b["loads"]:
            if ld.get("delta_t_k"):
                continue
            if ld["type"] == "displacement":            # 强制位移当作约束（值改为 0）：只看约束住了什么
                ld = dict(ld, **{k: 0.0 for k in ("ux_mm", "uy_mm", "uz_mm") if ld.get(k)})
            if ld["type"] == "remote_displacement":     # 远端约束（细则-F19）同样只看约束住了什么
                ld = dict(ld, **{k: 0.0 for k in RP.DOFS if ld.get(k)})
            keep.append(ld)
        b["loads"] = keep
    lv.pop("refine_faces", None)
    lv.pop("nlgeom", None)
    lv["rigid_check"] = True
    lv["frequency"] = N_MODES
    return lv


def _reset_gmsh() -> None:
    """Gmsh 划网格中途失败后会留下半截状态，接着划正式网格会出“没有生成二阶四面体”：关掉会话，下次重新开"""
    import gmsh

    from analysis.fea.geometry import _LOCK
    with _LOCK:
        if gmsh.isInitialized():
            gmsh.finalize()


def _mesh_failure(e: Exception) -> bool:
    """是网格划不出（值得换细网格再试），还是别的原因（没有支承、求解失败：再试也一样）"""
    t = str(e).lower()
    return "mesh" in t or "网格" in t


def rigid_check(inner: dict, ccx: str) -> dict:
    """返回 {"done": bool, "allowed_rigid": k, "free": [{"motion": [...], "residual": r}], "mechanisms": n, "note": ...}；
    载荷推得动零件时抛 ConstraintMissing。"""
    from analysis.fea import solve

    lv = _check_setup(inner)
    if lv is None:
        return {"done": False, "note": "有接触或螺栓预紧：本版不做算前约束检测"}
    m = None
    solve.stage("算前约束检测")
    for fine in (False, True):            # 粗网格（对角线 / 10）在薄壁件上可能划不出：换正式计算的缺省尺寸再试一次
        lv["rigid_check_fine"] = fine
        try:
            m = solve.solve_bodies(lv["bodies"], lv, ccx)[0]
            break
        except solve.Cancelled:
            raise
        except Exception as e:  # noqa: BLE001  没有支承（自由模态）、网格划不出（Gmsh 抛 Exception）、求解失败：不拦，交给正式计算
            _reset_gmsh()
            err = e
            if not _mesh_failure(e):
                break
    if m is None:
        return {"done": False, "note": f"算前约束检测没有做成（{err}）"}
    R = m["rigid_phi"]
    if R.shape[2] == 0:
        return {"done": True, "allowed_rigid": 0, "free": [], "mechanisms": 0}
    B = rigid_basis(m["xyz"])
    F = m["load"]
    fscale = float(np.abs(F).sum()) or 1.0
    free, mech, pushed = [], 0, []
    for j in range(R.shape[2]):
        phi = R[:, :, j]
        names, res = describe(phi, B)
        work = abs(float(np.sum(F * phi))) / (fscale * max(float(np.abs(phi).max()), 1e-30))
        if res > RIGID_RESIDUAL:
            mech += 1
            continue
        free.append({"motion": names, "residual": round(res, 4), "work_ratio": work})
        if work > WORK_TOL:
            pushed.append("、".join(names))
    if pushed:
        raise ConstraintMissing("约束不足：载荷会推动零件（{}），静力解没有意义。请在这个方向上加支承或对称面，再计算".format(
            "；".join(pushed)))
    return {"done": True, "allowed_rigid": len(free), "free": free, "mechanisms": mech}


def free_motion_item(chk: dict) -> dict | None:
    """有不受约束、但载荷不推动的运动：位移不可信（应力照常）。没有时返回 None"""
    if not chk.get("done") or not chk.get("free"):
        return None
    names = "；".join("、".join(f["motion"]) for f in chk["free"])
    return trust.item("约束是否足够", trust.UNKNOWN,
                      f"有 {len(chk['free'])} 个运动没有被约束（{names}）；载荷不推动它，应力可用，但位移不可信：在这个方向上加约束",
                      "在这个方向上加约束", free_motions=[f["motion"] for f in chk["free"]])


def zero_freq_item(n_rigid: int, chk: dict) -> dict:
    """F1-9：模态里 < 1 Hz 的频率个数与算前检测允许的刚体运动个数比较"""
    if not chk.get("done"):
        return trust.item("零频个数", trust.UNKNOWN, "没有做算前约束检测，零频个数无法核对", "打开算前约束检测后重算", rigid_modes=n_rigid)
    allowed = int(chk["allowed_rigid"])
    if n_rigid == allowed:
        return trust.item("零频个数", trust.PASS, f"低于 1 Hz 的频率 {n_rigid} 个，与支承允许的刚体运动个数相同",
                          rigid_modes=n_rigid, allowed=allowed)
    return trust.item("零频个数", trust.UNKNOWN,
                      f"低于 1 Hz 的频率 {n_rigid} 个，支承只允许 {allowed} 个刚体运动：多出的零频可能是机构或零能模（沙漏），没有丢掉，请检查",
                      "检查各实体是否都连上、支承是否齐全；确是机构的，把对应的阶次标为刚体运动", rigid_modes=n_rigid, allowed=allowed)


# ---- F1-1：有显著压应力的线性静力，附带一次线性屈曲 ----
COMPRESSION_RATIO = 0.2     # 最小主应力 < −0.2 × 最大 von Mises 算“有显著压应力”
BUCKLE_MARGIN = 3.0         # 屈曲系数 < 3：裕量不足
BUCKLE_MARGIN_COARSE = 3.3  # ADR-0253：内存不够按放大网格算的屈曲系数，粗网格偏刚，通过线从严一成


def principal_min(stress: dict, ids) -> np.ndarray:
    """各节点最小主应力（MPa）；stress[n] = (sxx, syy, szz, sxy, syz, szx)"""
    S = np.array([stress[int(n)][:6] for n in ids], float).reshape(-1, 6)
    T = np.empty((len(S), 3, 3))
    T[:, 0, 0], T[:, 1, 1], T[:, 2, 2] = S[:, 0], S[:, 1], S[:, 2]
    T[:, 0, 1] = T[:, 1, 0] = S[:, 3]
    T[:, 1, 2] = T[:, 2, 1] = S[:, 4]
    T[:, 0, 2] = T[:, 2, 0] = S[:, 5]
    return np.linalg.eigvalsh(T)[:, 0]


def compressive(stats: dict) -> bool:
    s3, vm = stats.get("principal_min_mpa"), stats.get("vm_max_mpa")
    return s3 is not None and bool(vm) and s3 < -COMPRESSION_RATIO * vm


def buckling_item(factors: list | None, err: str | None = None, coarse: dict | None = None) -> dict:
    """屈曲系数 λ（参考载荷 = 这一步的载荷）：λ < 1 不通过；1–3 未知；≥ 3 通过。只看正的系数（负的是反向载荷才屈曲）。
    coarse（ADR-0253）：{"scale": 网格放大倍数, "nodes": 节点数}——内存不够时按放大的粗网格算的；粗网格偏刚、系数偏高，
    通过线从严到 BUCKLE_MARGIN_COARSE，3 到它之间判未知"""
    if err:
        return trust.item("屈曲", trust.UNKNOWN, f"零件有明显压应力，但附带的屈曲核查没有做成（{err}）：请另做屈曲分析", "请另做屈曲分析")
    how = ""
    extra = {}
    if coarse:
        nodes = f"，约 {coarse['nodes']} 个节点" if coarse.get("nodes") else ""
        how = f"（内存不够按静力网格算，按网格整体放大 {coarse['scale']:.3g} 倍{nodes}算；粗网格偏刚，屈曲系数偏高）"
        extra = {"buckling_mesh_scale": coarse["scale"]}
    pos = sorted(f for f in factors or [] if f > 0)
    if not pos:
        return trust.item("屈曲", trust.PASS, f"零件有明显压应力；附带的线性屈曲在算出的几阶里没有正的屈曲系数（这一载荷方向不会失稳）{how}",
                          load_factors=factors, **extra)
    lam = pos[0]
    if lam < 1:
        return trust.item("屈曲", trust.FAIL,
                          f"这个载荷下会失稳：线性屈曲系数 {lam:.3g} < 1（屈曲载荷只有所加载荷的 {lam:.0%}），静力结果不可用{how}",
                          "加大受压截面、缩短无支承长度或增加支承，使屈曲系数 ≥ 3", buckling_factor=lam, **extra)
    if lam < BUCKLE_MARGIN:
        return trust.item("屈曲", trust.UNKNOWN,
                          f"屈曲裕量不足 3 倍：线性屈曲系数 {lam:.3g}（实际结构有初始缺陷，屈曲载荷可能更低），请按屈曲设计{how}",
                          "请按屈曲设计", buckling_factor=lam, **extra)
    if coarse and lam < BUCKLE_MARGIN_COARSE:
        return trust.item("屈曲", trust.UNKNOWN,
                          f"线性屈曲系数 {lam:.3g}{how}，粗网格下要 ≥ {BUCKLE_MARGIN_COARSE:g} 才判通过：请用细网格（内存更大的机器）另做屈曲分析",
                          "请用细网格另做屈曲分析", buckling_factor=lam, **extra)
    line = BUCKLE_MARGIN_COARSE if coarse else BUCKLE_MARGIN
    return trust.item("屈曲", trust.PASS, f"零件有明显压应力；线性屈曲系数 {lam:.3g} ≥ {line:g}{how}", buckling_factor=lam, **extra)


# ---- F1-2：小变形假设是否成立 ----
ROTATION_MAX_RAD = 0.1
DISP_RATIO_MAX = 0.05


def max_rotation(tets: np.ndarray, P: dict, disp: dict) -> float:
    """单元的刚体转角（位移梯度反对称部分的轴向量模，rad），用四面体的四个角点按线性位移算，取最大"""
    C = np.asarray(tets)[:, :4]
    if not len(C):
        return 0.0
    X = np.array([[P[int(n)] for n in row] for row in C], float)
    U = np.array([[disp.get(int(n), (0, 0, 0))[:3] for n in row] for row in C], float)
    dX, dU = X[:, 1:] - X[:, :1], U[:, 1:] - U[:, :1]
    det = np.linalg.det(dX)
    ok = np.abs(det) > 1e-12 * np.maximum(np.abs(dX).max(axis=(1, 2)), 1e-30) ** 3
    if not ok.any():
        return 0.0
    Gt = np.linalg.solve(dX[ok], dU[ok])               # dU = dX · Gᵀ，G_ij = ∂u_i/∂X_j
    G = np.transpose(Gt, (0, 2, 1))
    W = 0.5 * (G - Gt)
    w = np.sqrt(W[:, 0, 1] ** 2 + W[:, 0, 2] ** 2 + W[:, 1, 2] ** 2)
    return float(w.max())


def small_deformation_item(stats: dict) -> dict | None:
    """转角 > 0.1 rad 或最大位移 > 5 % 包围盒对角线：小变形假设不成立。没越界时返回 None"""
    th, u, d = stats.get("rotation_max_rad"), stats.get("u_max_mm"), stats.get("bbox_diag_mm")
    if th is None or not d:
        return None
    ratio = (u or 0.0) / d
    if th <= ROTATION_MAX_RAD and ratio <= DISP_RATIO_MAX:
        return None
    est = (f"小变形解的偏差估计约 0.46θ² = {0.46 * th * th:.1%} 量级" if th <= 0.5     # 整句一个模板，英文才翻得出
           else "转角远超小变形范围，小变形解可能差好几倍")
    return trust.item("小变形假设", trust.UNKNOWN,
                      f"单元最大转角 {th:.3g} rad、最大位移为零件尺寸的 {ratio:.1%}，超出小变形范围（0.1 rad、5 %）：{est}，"
                      "请打开大变形（large_deformation）",
                      "请打开大变形（large_deformation）", rotation_max_rad=th, u_over_size=ratio)


# ---- F1-4：每个支承、载荷都写进了求解器输入 ----
class NotWritten(ValueError):
    """有支承或载荷没写进求解器输入：拒绝计算并点名。"""


def no_nodes(label: str, where) -> NotWritten:
    return NotWritten(f"{label}（{where}）上没有网格节点，没有写进求解器输入：请检查面号、边号")


def inp_contents(path: str) -> tuple[set, dict]:
    """读 CalculiX 输入文件：出现过的卡片名（大写、不带参数）与各节点集合的节点个数"""
    cards, nsets, cur = set(), {}, None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("**"):
                continue
            if line.startswith("*"):
                head = [x.strip() for x in line[1:].split(",")]
                cards.add(head[0].upper())
                cur = None
                if head[0].upper() == "NSET":
                    for x in head[1:]:
                        if x.upper().startswith("NSET="):
                            cur = x.split("=", 1)[1].strip().upper()
                            nsets.setdefault(cur, 0)
            elif cur is not None and line.strip():
                nsets[cur] += sum(1 for x in line.split(",") if x.strip())
    return cards, nsets


def verify_inp(path: str, cards: dict, nsets: dict) -> None:
    """cards：{卡片名: 说明}，nsets：{节点集合名: 说明}。少一张卡片、一个集合为空：抛 NotWritten 并点名"""
    have_c, have_n = inp_contents(path)
    miss = [f"{why}（缺 *{c}）" for c, why in cards.items() if c.upper() not in have_c]
    miss += [f"{why}（节点集合 {n} 为空或不在）" for n, why in nsets.items() if not have_n.get(n.upper())]
    if miss:
        raise NotWritten("有支承或载荷没有写进求解器输入：{}".format("；".join(miss)))


# ---- F1-3：温度超出材料性能范围 ----
CREEP_RATIO = 0.3            # T/T_m（开尔文）超过它，金属开始有明显蠕变


class TooHot(ValueError):
    """温度达到或超过熔点（固相线）：拒绝计算。"""


def temperature_items(mat: dict, t_max_c: float, where: str = "") -> list[dict]:
    """零件最高温度 t_max_c 与材料的熔点、性能适用上限比较。≥ 熔点抛 TooHot；其余返回核查项（可能为空）。
    t_max_c 不超过室温（20 ℃）时不查。"""
    tm, ts = mat.get("melting_point_c"), mat.get("service_temp_max_c")
    name = mat.get("name") or mat.get("id") or "材料"
    if tm is not None and t_max_c >= tm:
        raise TooHot(f"{where}温度 {t_max_c:.4g} ℃ 达到或超过 {name} 的熔点（固相线）{tm:.4g} ℃：零件已经熔化，不能按固体计算")
    if t_max_c <= 20:
        return []
    if ts is None:
        return [trust.item("温度范围", trust.UNKNOWN,
                           f"{where}温度 {t_max_c:.4g} ℃；材料库没有 {name} 性能适用的温度上限（没有出处不写），"
                           "无法判断弹性模量、屈服强度是否还能用室温值",
                           "在材料库里补上带出处的性能适用温度上限，或换已有上限的材料", t_max_c=t_max_c)]
    items = []
    if t_max_c > ts:
        creep = ""                                          # 整句一个模板（英文按模板翻），蠕变那半句作为字段填进去
        if tm is not None and (t_max_c + 273.15) / (tm + 273.15) > CREEP_RATIO:
            creep = f"；温度已到熔点（开尔文）的 {(t_max_c + 273.15) / (tm + 273.15):.0%}，长期受载会蠕变，需按高温设计"
        items.append(trust.item("温度范围", trust.UNKNOWN,
                                f"{where}温度 {t_max_c:.4g} ℃ 超过 {name} 性能适用的上限 {ts:.4g} ℃：材料性能取的是室温值，"
                                f"没有计入高温下弹性模量、屈服强度的下降，也没有计入蠕变{creep}",
                                "换适用温度更高的材料，或降低工作温度；按高温性能另行校核", t_max_c=t_max_c, service_temp_max_c=ts))
    return items


# ---- F1-7：最大应力、最大位移处的局部网格质量 ----
LOCAL_GAMMA_MIN = 0.1
LOCAL_DIHEDRAL_MAX_DEG = 165.0


def tet_shape(X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """四面体角点 X (k, 4, 3) → (gamma, 最大二面角°)。gamma = 3·内切球半径 / 外接球半径（正四面体为 1，同 Gmsh）"""
    a, b, c, d = X[:, 0], X[:, 1], X[:, 2], X[:, 3]
    V = np.abs(np.einsum("ij,ij->i", b - a, np.cross(c - a, d - a))) / 6
    faces = [(b, c, d), (a, c, d), (a, b, d), (a, b, c)]
    N = [np.cross(q - p, r - p) for p, q, r in faces]          # 各面法向（未归一化，模 = 2·面积）
    A = sum(np.linalg.norm(n, axis=1) / 2 for n in N)
    r_in = 3 * V / np.maximum(A, 1e-300)
    # 外接球心 c0 满足 2(Pi − a)·c0' = |Pi − a|²（c0' = c0 − a）
    M = np.stack([b - a, c - a, d - a], axis=1)
    rhs = 0.5 * np.einsum("kij,kij->ki", M, M)
    ok = V > 1e-300
    R = np.full(len(X), np.inf)
    if ok.any():
        R[ok] = np.linalg.norm(np.linalg.solve(M[ok], rhs[ok][..., None])[..., 0], axis=1)
    gamma = np.where(ok, 3 * r_in / R, 0.0)
    # 二阶面角：两面外法向夹角 θ，二面角 = 180° − θ
    cen = X.mean(axis=1)
    U = []
    for (p, _q, _r), n in zip(faces, N):
        n = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-300)
        U.append(np.where((np.einsum("ij,ij->i", n, p - cen) < 0)[:, None], -n, n))
    dmax = np.zeros(len(X))
    for i in range(4):
        for j in range(i + 1, 4):
            cosang = np.clip(np.einsum("ij,ij->i", U[i], U[j]), -1, 1)
            dmax = np.maximum(dmax, 180.0 - np.degrees(np.arccos(cosang)))
    return gamma, dmax


def local_quality(tets: np.ndarray, P: dict, at, radius: float, straightened_at=()) -> dict | None:
    """at 点 radius 之内（有角点在内）的单元：最小 gamma、最大二面角及其位置；
    straightened_at：局部改成直边的单元形心（细则-F5 决定 4），数一数有几个在这个范围里"""
    C = np.asarray(tets)[:, :4]
    X = np.array([[P[int(n)] for n in row] for row in C], float)
    near = (np.linalg.norm(X - np.asarray(at, float)[None, None, :], axis=2) <= radius).any(axis=1)
    if not near.any():
        return None
    g, dm = tet_shape(X[near])
    ig, idd = int(np.argmin(g)), int(np.argmax(dm))
    cen = X[near].mean(axis=1)
    return {"elements": int(near.sum()), "gamma_min": round(float(g[ig]), 4), "gamma_min_at": [round(float(x), 3) for x in cen[ig]],
            "dihedral_max_deg": round(float(dm[idd]), 2), "dihedral_max_at": [round(float(x), 3) for x in cen[idd]],
            "radius_mm": round(float(radius), 4),
            "straightened_near": int(sum(np.linalg.norm(np.asarray(c, float) - np.asarray(at, float)) <= radius
                                         for c in straightened_at))}


def local_quality_item(lq: dict | None) -> dict | None:
    """最大应力 / 最大位移处有坏单元：未知，写明位置。都没问题时返回 None"""
    bad = []
    for what, q in (lq or {}).items():
        if not q:
            continue
        if q["gamma_min"] < LOCAL_GAMMA_MIN:
            bad.append(f"{what}处 {q['gamma_min_at']} 有形状很差的单元（gamma {q['gamma_min']:.3g} < {LOCAL_GAMMA_MIN}）")
        if q["dihedral_max_deg"] > LOCAL_DIHEDRAL_MAX_DEG:
            bad.append(f"{what}处 {q['dihedral_max_at']} 有扁平单元（最大二面角 {q['dihedral_max_deg']:.1f}° > {LOCAL_DIHEDRAL_MAX_DEG:.0f}°）")
        if q.get("straightened_near"):
            bad.append(f"{what}处有 {q['straightened_near']} 个单元的边改成了直边（升二阶后太扭曲，曲面按弦近似）")
    if not bad:
        return None
    more = f"；另有 {len(bad) - 1} 处，见 local_quality" if len(bad) > 1 else ""      # 整句一个模板，英文才翻得出
    return trust.item("局部网格质量", trust.UNKNOWN, f"{bad[0]}：这一处的结果可能不准，请在那里加密或修改几何（去掉细小面、尖角）{more}",
                      "请在那里加密或修改几何（去掉细小面、尖角）", local_quality=lq)


# ---- F1-5 补：病态（刚度比悬殊、近不可压缩）的算前提示（线索 #49） ----
E_RATIO_MAX = 1e6
NU_MAX = 0.49


def ill_conditioning_item(mats: dict) -> dict | None:
    """各实体材料的弹性模量最大比值 > 1e6 或泊松比 ≥ 0.49：未知（求解器能算，但结果对舍入误差敏感 / 体积锁定）"""
    mats = {k: m for k, m in mats.items() if not m.get("hyper")}      # 超弹性材料本来就近不可压缩、比钢软几万倍，另有自己的核查（细则-F14）
    E = {k: m.get("elastic_modulus_mpa") for k, m in mats.items() if m.get("elastic_modulus_mpa")}
    nu = {k: m.get("poisson_ratio") for k, m in mats.items() if m.get("poisson_ratio") is not None}
    if len(E) > 1 and max(E.values()) / min(E.values()) > E_RATIO_MAX:
        hi, lo = max(E, key=E.get), min(E, key=E.get)
        return trust.item("病态", trust.UNKNOWN,
                          f"实体 {hi} 与 {lo} 的弹性模量相差 {E[hi] / E[lo]:.3g} 倍（> 1e6）：刚度矩阵病态，结果对舍入误差敏感；"
                          "要表示刚性零件请用刚体约束，不要放大弹性模量",
                          "要表示刚性零件请用刚体约束，不要放大弹性模量", e_ratio=E[hi] / E[lo])
    bad = [k for k, v in nu.items() if v >= NU_MAX]
    if bad:
        return trust.item("病态", trust.UNKNOWN,
                          f"实体 {bad[0]} 的泊松比 {nu[bad[0]]:.3g} ≥ 0.49（近不可压缩）：二次四面体会体积锁定，位移偏小",
                          "泊松比按材料手册取 0.49 以下的值；橡胶类材料请用超弹性材料模型", poisson_ratio=nu[bad[0]])
    return None


def stiff_connector_item(study: dict, e_mpa: dict, size_mm: float) -> dict | None:
    """连接件、弹性支承比零件硬 1e6 倍以上：未知（细则-F19，对标表 8.3）。零件的刚度量级：每单位面积 E/L、整体 E·L、转动 E·L³（L = 模型对角线）"""
    top = max(e_mpa.values(), default=0.0)
    if not top or not size_mm:
        return None
    rows = [(f"弹性支承（面 {'、'.join(map(str, x['faces']))}）", float(x["stiffness_n_per_mm3"]), e_mpa.get(x["body"], top) / size_mm, "N/mm³")
            for x in study.get("supports") or [] if x["type"] == "elastic_support"]
    for c in study.get("connections") or []:
        e = e_mpa.get((c.get("a") or {}).get("body"), top)
        for key, unit, ref in (("stiffness_n_per_mm", "N/mm", e * size_mm), ("radial_stiffness_n_per_mm", "N/mm", e * size_mm),
                               ("axial_stiffness_n_per_mm", "N/mm", e * size_mm), ("translational_stiffness_n_per_mm", "N/mm", e * size_mm),
                               ("rotational_stiffness_nmm_per_rad", "N·mm/rad", e * size_mm ** 3)):
            v = c.get(key)
            if v is not None:
                rows.append((f"连接 {c.get('id') or c['type']}", float(max(v) if isinstance(v, list) else v), ref, unit))
    bad = max(((k / ref, name, k, unit, ref) for name, k, ref, unit in rows if ref > 0), default=None)
    if not bad or bad[0] <= E_RATIO_MAX:
        return None
    r, name, k, unit, ref = bad
    fix = f"不超过 {1e3 * ref:.2g} {unit} 就已经相当于刚性；要完全不动，请改用固定或远端约束"
    return trust.item("病态", trust.UNKNOWN, f"{name}的刚度 {k:.3g} {unit} 比零件本身硬 {r:.2g} 倍（> 1e6），多半是单位填错；结果对舍入误差敏感。{fix}", fix, stiffness_ratio=r)


# ---- ADR-0249 F2-7：集中接触的分辨率（Hertz 估计，线索 #64） ----
CONTACT_A_OVER_H_MIN = 3.0
CONTACT_REFINE_A_OVER_H = 5.0


def hertz(kind: str, R_mm: float, F_n: float, E1: float, nu1: float, E2: float, nu2: float, length_mm: float | None = None) -> dict:
    """曲面压平面（另一侧曲率并进 R）：球 → 圆形接触半径 a 与 p₀；圆柱（长 l）→ 半宽 b 与 p₀"""
    es = 1 / ((1 - nu1 ** 2) / E1 + (1 - nu2 ** 2) / E2)
    if kind == "sphere":
        a = (3 * F_n * R_mm / (4 * es)) ** (1 / 3)
        return {"a_mm": a, "p0_mpa": 3 * F_n / (2 * math.pi * a * a), "e_star_mpa": es}
    b = math.sqrt(4 * F_n * R_mm / (math.pi * length_mm * es))
    return {"a_mm": b, "p0_mpa": 2 * F_n / (math.pi * b * length_mm), "e_star_mpa": es}


def contact_resolution_item(pairs: list[dict]) -> dict | None:
    """pairs：[{hertz, local_h_mm, yield_mpa?}]。a/h < 3：接触区没被网格分辨——力与位移可用，接触应力不可信"""
    if not pairs:
        return None
    worst = min(pairs, key=lambda p: p["hertz"]["a_mm"] / p["local_h_mm"])
    a, h = worst["hertz"]["a_mm"], worst["local_h_mm"]
    extra = ""
    ys = worst.get("yield_mpa")
    if ys and worst["hertz"]["p0_mpa"] > ys:
        extra = f"；Hertz 最大接触压力 {worst['hertz']['p0_mpa']:.4g} MPa 超过屈服强度 {ys:.4g} MPa，接触处会局部屈服"
    if a / h < CONTACT_A_OVER_H_MIN:
        return trust.item("接触区分辨率", trust.UNKNOWN,
                          f"按 Hertz 估计接触半径约 {a:.3g} mm，接触处单元约 {h:.3g} mm（只有 {a / h:.2g} 个单元宽，要 ≥ 3）："
                          f"接触区没有被网格分辨——力与位移可用，接触应力不可信{extra}",
                          "在接触点附近加密网格，使接触半径内至少有 3 个单元", hertz_a_mm=a, local_h_mm=h, p0_mpa=worst["hertz"]["p0_mpa"])
    return trust.item("接触区分辨率", trust.PASS,
                      f"按 Hertz 估计接触半径约 {a:.3g} mm，接触处单元约 {h:.3g} mm（{a / h:.2g} 个单元宽）{extra}",
                      hertz_a_mm=a, local_h_mm=h, p0_mpa=worst["hertz"]["p0_mpa"])

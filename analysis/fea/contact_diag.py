"""接触诊断（细则-F4 决定 1、2、4、5；对标 ANSYS Contact Tool）。纯计算：不联网、不调用 LLM、不调用求解器。

- 求解器接触自检：当前这份 CalculiX 在小算例上接触力是否等大反向（问题跟着编译走、不跟着版本号走，见 ccx_selftest）；
- 算前初始间隙：每个接触对从面节点到主面的带符号距离（正 = 间隙，负 = 穿透）；
- 算后状态：开 / 粘着 / 滑动 各占从面面积的多少；最大穿透、最大滑移、开着的地方最大间隙；
- 作用—反作用：两侧零件各自的受力平衡算出的接触力，大小相等、方向相反；
- 稳定弹簧：零件只靠接触挂着时加的很软的接地弹簧，算完报它分走的力。

CalculiX 的接触结果块 CONTACT（`*CONTACT FILE` 里的 CSTR）每个从面节点 6 个数：COPEN（接触开度，压紧时为负 = 穿透）、
CSLIP1、CSLIP2（累计滑移）、CPRESS、CSHEAR1、CSHEAR2。开着的从面节点 6 个数都是 0，所以间隙要自己按几何算。
"""

from __future__ import annotations

import math

import numpy as np

from analysis.fea import trust

STICK_RATIO = 0.98          # 切向应力 < 0.98 μp 判粘着，否则滑动（回映后滑动节点的 τ/μp 为 1，留 2 % 余量）
PEN_RATIO_MAX = 0.10        # 最大穿透 / 局部单元尺寸 超过它判接触太软（ANSYS 缺省穿透容差：单元厚度的 10 %）
PENALTY_RAISE = 10.0        # 穿透超标时罚刚度加大的倍数（只加一次）
AR_TOL = 0.01               # 作用—反作用：两侧接触力合力之差 / 较大者
STAB_SHARE_MAX = 0.01       # 稳定弹簧分走的力 / 总载荷 超过它判“未知”
STAB_K_REL = 1e-6           # 稳定弹簧总刚度 = STAB_K_REL × E × 零件对角线长（N/mm），分到 STAB_NODES 个节点、三个方向
STAB_NODES = 200
INIT_TOUCH_REL = 0.01       # 初始距离 ≤ 局部单元尺寸的 1 % 算“贴着”


def ccx_item(selftest: dict | None, has_contact: bool) -> dict | None:
    """求解器接触自检（ccx_selftest.contact_selftest 的结果）：不平衡判不通过、算不成判未知；没有接触不提"""
    if not has_contact or selftest is None:
        return None
    if selftest.get("ok") is None:
        return trust.item("求解器接触自检", trust.UNKNOWN, f"求解器接触自检没做成：{selftest.get('note')}——接触力对不对没核实",
                          "检查求解器能否正常运行")
    if not selftest["ok"]:
        return trust.item("求解器接触自检", trust.FAIL,
                          f"当前这份 CalculiX 在接触自检小算例上两侧反力不相等（固定面 {selftest['fixed_z_n']:.4g} N、"
                          f"压头 {selftest['indenter_z_n']:.4g} N，差 {selftest['mismatch']:.1%}）：它算的接触力不对，接触结果不能用",
                          "换一份接触力正确的 CalculiX（问渠 CAD 下一版会自带并在出包时过这一道自检）", **selftest)
    return trust.item("求解器接触自检", trust.PASS, "当前求解器在接触自检小算例上两侧反力等大反向", **selftest)


def _tri_normal(p0, p1, p2):
    n = np.cross(p1 - p0, p2 - p0)
    a = float(np.linalg.norm(n))
    return (n / a, a / 2) if a > 0 else (np.zeros(3), 0.0)


def _closest_on_tri(p, a, b, c):
    """点 p 到三角形 abc 的最近点（Ericson《Real-Time Collision Detection》5.1.5）"""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = ab @ ap, ac @ ap
    if d1 <= 0 and d2 <= 0:
        return a
    bp = p - b
    d3, d4 = ab @ bp, ac @ bp
    if d3 >= 0 and d4 <= d3:
        return b
    vc = d1 * d4 - d3 * d2
    if vc <= 0 and d1 >= 0 and d3 <= 0:
        return a + d1 / (d1 - d3) * ab
    cp = p - c
    d5, d6 = ab @ cp, ac @ cp
    if d6 >= 0 and d5 <= d6:
        return c
    vb = d5 * d2 - d1 * d6
    if vb <= 0 and d2 >= 0 and d6 <= 0:
        return a + d2 / (d2 - d6) * ac
    va = d3 * d6 - d5 * d4
    if va <= 0 and (d4 - d3) >= 0 and (d5 - d6) >= 0:
        return b + (d4 - d3) / ((d4 - d3) + (d5 - d6)) * (c - b)
    den = 1.0 / (va + vb + vc)
    return a + ab * (vb * den) + ac * (vc * den)


def signed_gaps(points: np.ndarray, master_tris: np.ndarray, X: dict, k: int = 8) -> np.ndarray:
    """每个点到主面（三角形角点 master_tris[:, :3]，坐标 X[节点]）的带符号距离：沿主面外法线为正（间隙），负为穿透。
    主面三角形按外法线定向（与 solve.patch_normal 同一约定）"""
    from scipy.spatial import cKDTree
    tri = np.asarray(master_tris)[:, :3]
    A = np.array([[X[int(n)] for n in t] for t in tri], float)          # (m, 3, 3)
    cen = A.mean(axis=1)
    tree = cKDTree(cen)
    kk = min(k, len(tri))
    out = np.empty(len(points))
    for i, p in enumerate(np.asarray(points, float)):
        _d, js = tree.query(p, kk)
        best, sgn = math.inf, 1.0
        for j in np.atleast_1d(js):
            a, b, c = A[j]
            q = _closest_on_tri(p, a, b, c)
            d = float(np.linalg.norm(p - q))
            if d < best:
                n, _ = _tri_normal(a, b, c)
                best, sgn = d, (1.0 if float((p - q) @ n) >= 0 else -1.0)
        out[i] = sgn * best
    return out


def initial_gap(slave_tris: np.ndarray, master_tris: np.ndarray, X: dict, local_h: float) -> dict:
    """算前初始间隙（ANSYS Initial Information）：从面角点到主面的带符号距离"""
    nodes = np.unique(np.asarray(slave_tris)[:, :3].ravel())
    g = signed_gaps(np.array([X[int(n)] for n in nodes], float), master_tris, X)
    tol = INIT_TOUCH_REL * local_h
    return {"min_gap_mm": round(float(g.min()), 6), "max_gap_mm": round(float(g.max()), 6),
            "max_penetration_mm": round(float(max(0.0, -g.min())), 6),
            "touching_fraction": round(float(np.mean(np.abs(g) <= tol)), 4),
            "closed_fraction": round(float(np.mean(g <= tol)), 4)}


def initial_notes(pair_id: str, ini: dict, local_h: float, interference_expected: bool) -> list[str]:
    """初始间隙的提示：几何压进去比局部单元还深、又不是有意的过盈；整对都开着"""
    out = []
    if ini["max_penetration_mm"] > local_h and not interference_expected:
        out.append(f"接触对 {pair_id}：算前两面已互相压进 {ini['max_penetration_mm']:.3g} mm（比局部单元 {local_h:.3g} mm 还深）——"
                   "是过盈配合吗？不是的话几何有问题（零件位置重叠）")
    if ini["closed_fraction"] == 0:
        out.append(f"接触对 {pair_id}：算前两面没有一处贴着（最小间隙 {ini['min_gap_mm']:.3g} mm），要靠变形才会接触")
    return out


OPEN, STICK, SLIDE = 0, 1, 2   # 节点接触状态（无摩擦时压紧的都记 STICK，界面上叫“合”）


def node_state(v, mu: float) -> tuple[int, float, float, float]:
    """一个从面节点的 CONTACT 6 个数 → (状态, 接触压力 MPa, 穿透 mm, 累计滑移 mm)"""
    p = float(v[3]) if v is not None and len(v) > 3 else 0.0
    if p <= 1e-9:
        return OPEN, 0.0, 0.0, 0.0
    pen = max(0.0, -float(v[0]))
    slip = math.hypot(float(v[1]), float(v[2]))
    tau = math.hypot(float(v[4]), float(v[5])) if len(v) > 5 else 0.0
    return (SLIDE if mu > 0 and tau >= STICK_RATIO * mu * p else STICK), p, pen, slip


def pair_status(slave_tris: np.ndarray, X: dict, cont: dict, mu: float, areas: dict) -> dict:
    """算后状态：按从面节点的分摊面积统计 开 / 粘着 / 滑动；最大穿透、最大滑移"""
    nodes = [int(n) for n in np.unique(np.asarray(slave_tris).ravel())]
    tot = sum(areas.get(n, 0.0) for n in nodes) or 1.0
    a_open = a_stick = a_slide = 0.0
    pen, slip = 0.0, 0.0
    for n in nodes:
        a = areas.get(n, 0.0)
        st, _p, pn, sl = node_state(cont.get(n), mu)
        if st == OPEN:
            a_open += a
            continue
        pen, slip = max(pen, pn), max(slip, sl)
        if st == SLIDE:
            a_slide += a
        else:
            a_stick += a
    out = {"open_fraction": round(a_open / tot, 4), "max_penetration_mm": round(pen, 7), "max_slip_mm": round(slip, 6)}
    if mu > 0:
        out.update(stick_fraction=round(a_stick / tot, 4), slide_fraction=round(a_slide / tot, 4))
    else:
        out["closed_fraction"] = round((a_stick + a_slide) / tot, 4)
    return out


def node_fields(pairs: list[tuple[np.ndarray, float]], X: dict, cont: dict) -> dict:
    """界面上的接触结果场（细则-F4 PR ④）：各接触对从面三角形 [(三角形, μ)] → 只含从面的表面网格与节点上的
    状态、接触压力、穿透、滑移。三角形只取角点（二次三角形的中点不单独成片）"""
    tris, mus = [], {}
    for t, mu in pairs:
        t = np.asarray(t)[:, :3].astype(int)
        tris.append(t)
        for n in np.unique(t.ravel()):
            mus[int(n)] = float(mu)
    if not tris:
        return {}
    T = np.concatenate(tris)
    nodes = [int(n) for n in np.unique(T.ravel())]
    idx = {n: i for i, n in enumerate(nodes)}
    st, pr, pe, sl = [], [], [], []
    for n in nodes:
        a, b, c, d = node_state(cont.get(n), mus[n])
        st.append(a)
        pr.append(round(b, 6))
        pe.append(round(c, 9))
        sl.append(round(d, 9))
    return {"points_mm": [[round(float(x), 6) for x in X[n]] for n in nodes],
            "triangles": [[idx[int(n)] for n in t] for t in T],
            "status": st, "pressure_mpa": pr, "penetration_mm": pe, "slip_mm": sl,
            "frictional": any(m > 0 for m in mus.values())}


def open_gap(slave_tris: np.ndarray, master_tris: np.ndarray, X: dict, disp: dict, cont: dict) -> float:
    """开着的从面角点在变形后的位置上到主面的最大间隙（CalculiX 对开着的节点不给开度）"""
    nodes = [int(n) for n in np.unique(np.asarray(slave_tris)[:, :3].ravel())
             if not (cont.get(int(n)) and len(cont[int(n)]) > 3 and cont[int(n)][3] > 1e-9)]
    if not nodes:
        return 0.0
    Xd = {}
    for t in np.asarray(master_tris)[:, :3]:
        for n in t:
            Xd[int(n)] = np.asarray(X[int(n)], float) + np.asarray(disp.get(int(n), [0, 0, 0])[:3], float)
    pts = np.array([np.asarray(X[n], float) + np.asarray(disp.get(n, [0, 0, 0])[:3], float) for n in nodes])
    return round(float(max(0.0, signed_gaps(pts, master_tris, Xd).max())), 6)


PRESSURE_RATIO_MAX = 2.0    # 接触压力最大值 / 零件表面自己的压应力 超过它，接触压力不能当真


def body_pressure(slave_tris, master_tris, X: dict, stress: dict, cont: dict) -> float | None:
    """接触面上零件内部应力的法向压应力最大值（MPa，两侧取大的）：接触压力该和它差不多。
    CalculiX 往节点外推接触压力时，棱边处可以虚高几十倍（轮毂上沿报 275 MPa，零件内部只有 8 MPa，细则-F24 第八节）"""
    best = None
    for tris in (slave_tris, master_tris):
        nrm = {}
        for t in np.asarray(tris):
            n, _a = _tri_normal(*(np.asarray(X[int(m)], float) for m in t[:3]))
            for m in t:
                nrm[int(m)] = nrm.get(int(m), 0) + n
        for m, n in nrm.items():
            s = stress.get(m)
            if s is None or np.linalg.norm(n) == 0:
                continue
            n = n / np.linalg.norm(n)
            xx, yy, zz, xy, yz, zx = s[:6]
            p = -float(n @ np.array([[xx, xy, zx], [xy, yy, yz], [zx, yz, zz]]) @ n)
            best = p if best is None else max(best, p)
    return None if best is None else round(max(best, 0.0), 4)


def pressure_item(pairs: list[dict]) -> dict | None:
    """最大接触压力和零件表面自己的压应力对得上吗（细则-F24）"""
    done = [p for p in pairs if p.get("body_pressure_mpa") is not None and (p.get("max_pressure_mpa") or 0) > 0]
    if not done:
        return None
    worst = max(done, key=lambda p: p["max_pressure_mpa"] / max(p["body_pressure_mpa"], 1e-9))
    a, b = worst["max_pressure_mpa"], worst["body_pressure_mpa"]
    if a > PRESSURE_RATIO_MAX * b:
        return trust.item("接触压力核对", trust.UNKNOWN,
                          f"接触对 {worst['id']} 报的最大接触压力 {a:.4g} MPa，比零件表面自己的压应力 {b:.4g} MPa 大得多："
                          "多半是棱边处外推出来的虚高值，不要拿它当接触压力；合力、位移、零件应力不受影响",
                          "看零件表面的应力，或把接触棱边倒圆、加密后再算", pair=worst["id"], contact_mpa=a, body_mpa=b)
    return trust.item("接触压力核对", trust.PASS, f"最大接触压力 {a:.4g} MPa，与零件表面自己的压应力 {b:.4g} MPa 对得上", contact_mpa=a, body_mpa=b)


def free_body_force(nodes, ext: dict, rf: dict, springs: dict) -> np.ndarray:
    """一个零件上外载、支承反力、弹簧力的合力；它的相反数就是这个零件从接触上受的合力（零件只有这一对连接时）。
    rf 是 CalculiX 的节点力（被约束的节点上 = 支承反力 + 加在这个节点上的载荷，见 solve._constrained_rf）：
    这种节点只取 rf，不再加 ext（12-15 界面验收查出：载荷和强制位移加在同一个面上时外载算了两遍，作用—反作用差 49 %）"""
    s = np.zeros(3)
    for n in nodes:
        n = int(n)
        v = rf.get(n)
        if v is None:
            v = ext.get(n)
        if v is not None:
            s += np.asarray(v, float)[:3]
        if springs.get(n) is not None:
            s += np.asarray(springs[n], float)[:3]
    return -s


def action_reaction(f_a: np.ndarray, f_b: np.ndarray) -> dict:
    """两侧零件受的接触合力应等大反向：差 = |F_a + F_b| / max(|F_a|, |F_b|)"""
    big = max(float(np.linalg.norm(f_a)), float(np.linalg.norm(f_b)))
    rel = float(np.linalg.norm(f_a + f_b)) / big if big > 0 else 0.0
    return {"force_a_n": [round(float(x), 4) for x in f_a], "force_b_n": [round(float(x), 4) for x in f_b],
            "mismatch": round(rel, 6)}


def action_reaction_item(pairs: list[dict]) -> dict | None:
    """pairs：[{id, action_reaction}]（只有两侧零件都只有这一对连接时才核得了）"""
    done = [p for p in pairs if p.get("action_reaction")]
    if not done:
        return None
    worst = max(done, key=lambda p: p["action_reaction"]["mismatch"])
    m = worst["action_reaction"]["mismatch"]
    fa, fb = worst["action_reaction"]["force_a_n"], worst["action_reaction"]["force_b_n"]
    if m > AR_TOL:
        return trust.item("接触力作用—反作用", trust.FAIL,
                          f"接触对 {worst['id']} 两侧受的接触力不相等（一侧 {np.linalg.norm(fa):.4g} N、另一侧 {np.linalg.norm(fb):.4g} N，"
                          f"差 {m:.1%}）：求解器的接触力不对，结果不能用",
                          "换一份过了接触自检的 CalculiX 重算（Windows 可用 MSYS2 的 2.23）；仍不平衡请把算例发给我们", pair=worst["id"], mismatch=m)
    return trust.item("接触力作用—反作用", trust.PASS,
                      f"{len(done)} 个接触对两侧的接触力等大反向（最大差 {m:.2%}）", mismatch=m)


def penetration_item(pairs: list[dict], raised: bool) -> dict | None:
    done = [p for p in pairs if p.get("local_h_mm")]
    if not done:
        return None
    worst = max(done, key=lambda p: p.get("max_penetration_mm", 0.0) / p["local_h_mm"])
    r = worst.get("max_penetration_mm", 0.0) / worst["local_h_mm"]
    tail = "（罚刚度已自动加大 10 倍重算过）" if raised else ""
    if r > PEN_RATIO_MAX:
        return trust.item("接触穿透", trust.UNKNOWN,
                          f"接触对 {worst['id']} 最大穿透 {worst['max_penetration_mm']:.3g} mm，是接触处单元 {worst['local_h_mm']:.3g} mm 的 "
                          f"{r:.0%}（要 ≤ {PEN_RATIO_MAX:.0%}）{tail}：接触太软，位移和接触区偏大",
                          "加密接触处网格，或检查接触压力是否大得不合理（载荷单位）", pair=worst["id"], ratio=r)
    return trust.item("接触穿透", trust.PASS,
                      f"最大穿透是接触处单元尺寸的 {r:.2%}（≤ {PEN_RATIO_MAX:.0%}）{tail}", ratio=r)


def stab_item(share: float | None, bodies: list[str]) -> dict | None:
    if share is None:
        return None
    names = "、".join(bodies)
    if share > STAB_SHARE_MAX:
        return trust.item("稳定弹簧", trust.UNKNOWN,
                          f"{names} 没有别的约束、只靠接触挂着，加了很软的稳定弹簧才算得下去；弹簧分走了总载荷的 {share:.2%}"
                          f"（要 ≤ {STAB_SHARE_MAX:.0%}）：接触没有把它托住，结果不可信",
                          f"给 {names} 加支承或连接（比如一侧固定、加轴承），或检查接触面是否选对、两面是否贴着", share=share)
    return trust.item("稳定弹簧", trust.PASS,
                      f"{names} 只靠接触挂着，加了稳定弹簧；弹簧只分走总载荷的 {share:.2%}，对结果没有影响", share=share)

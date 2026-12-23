"""动力学（ADR-0093 F5）：在模态结果上做模态叠加——谐响应、随机振动、响应谱、瞬态。纯计算：不联网、不调用 LLM、不启动求解器。

模态结果来自 solve.solve_bodies(frequency=n)：振型 φ 按质量归一化（φᵀMφ = 1），单位 mm、N、t、s。
每阶的模态方程：q̈ + 2ζω q̇ + ω² q = φᵀF·a(t)（外载），或 = −Γ·ü_b（基础加速度，Γ = φᵀM r 为参与系数）。
"""

from __future__ import annotations

import math

import numpy as np

# Von Mises 二次型：σ_vm² = σᵀ A σ，σ = (xx, yy, zz, xy, yz, zx)
MISES = np.array([[1, -0.5, -0.5, 0, 0, 0], [-0.5, 1, -0.5, 0, 0, 0], [-0.5, -0.5, 1, 0, 0, 0],
                  [0, 0, 0, 3, 0, 0], [0, 0, 0, 0, 3, 0], [0, 0, 0, 0, 0, 3]], float)


def _omega(m):
    return 2 * math.pi * np.asarray(m["freqs_hz"], float)


def modal_loads(m):
    """各阶的模态力 φᵢᵀF（N·√t 量纲，配合质量归一化振型）"""
    return np.einsum("nkm,nk->m", m["phi"], m["load"])


def static_from_modes(m):
    """0 Hz 时模态叠加得到的位移 Σ φᵢ (φᵢᵀF) / ωᵢ²，与真正的静力解比较判断模态截断"""
    return np.einsum("nkm,m->nk", m["phi"], modal_loads(m) / _omega(m) ** 2)


def trapz_weights(x):
    """梯形积分的权：∫ y dx ≈ Σ wᵢ yᵢ（非均匀网格）"""
    x = np.asarray(x, float)
    w = np.zeros_like(x)
    dx = np.diff(x)
    w[:-1] += dx / 2
    w[1:] += dx / 2
    return w


def frequency_grid(f1, f2, n, modes_hz, zeta):
    """对数等分 n 个点，另在 [f1, f2] 内每阶固有频率附近（±10ζ 带宽内）加 41 个点，共振峰不会落在点与点之间"""
    g = list(np.geomspace(f1, f2, n))
    for fn in modes_hz:
        band = fn * (1 + zeta * np.linspace(-10, 10, 41))
        g += [x for x in band if f1 <= x <= f2]
    return np.unique(np.round(np.array(g), 12))


def _h(omega_n, zeta, w):
    """模态坐标对单位模态力的复频响应 1 / (ωₙ² − ω² + 2jζωₙω)：形状 (阶数, 频率数)"""
    return 1.0 / (omega_n[:, None] ** 2 - w[None, :] ** 2 + 2j * zeta * omega_n[:, None] * w[None, :])


def nearest(m, point):
    return int(np.argmin(np.linalg.norm(m["xyz"] - np.asarray(point, float), axis=1)))


def _vm(s):
    """s：(..., 6) 的应力 → Von Mises"""
    return np.sqrt(np.maximum(np.einsum("...i,ij,...j->...", s, MISES, s), 0.0))


def vm_amplitude(S):
    """应力相量 S（(..., 6) 复数）→ 一个周期内 Von Mises 的最大值（解析式，不用逐相位取样）。
    σ(t) = a·cos t − b·sin t（a = Re S，b = Im S）：σ_vm² = P cos²t + Q sin²t − 2R sin t cos t，最大值 (P+Q)/2 + √(((P−Q)/2)² + R²)"""
    a, b = np.real(S), np.imag(S)
    P = np.einsum("...i,ij,...j->...", a, MISES, a)
    Q = np.einsum("...i,ij,...j->...", b, MISES, b)
    R = np.einsum("...i,ij,...j->...", a, MISES, b)
    return np.sqrt(np.maximum((P + Q) / 2 + np.sqrt(((P - Q) / 2) ** 2 + R ** 2), 0.0))


def static_stress_from_modes(m):
    """0 Hz 时模态叠加的应力（与静力解比较，ADR-0201 F1-6）：(节点, 6)"""
    return np.einsum("nkm,m->nk", m["sig"], modal_loads(m) / _omega(m) ** 2)


def harmonic(m, f1, f2, n_points, zeta, probes=()):
    """谐响应：载荷幅值 F、同相位。返回各频率下探针的位移幅值与相位、全模型最大位移幅值、峰值频率处的最大 Von Mises 幅值"""
    om = _omega(m)
    f = frequency_grid(f1, f2, n_points, m["freqs_hz"], zeta)
    w = 2 * math.pi * f
    Q = modal_loads(m)[:, None] * _h(om, zeta, w)                      # (阶数, 频率数)
    phi = m["phi"]
    amp = np.empty(len(f))
    where = np.empty(len(f), np.int64)
    for k in range(0, len(f), 64):                                     # 分批，免得 节点 × 3 × 频率 的复数组太大
        U = np.einsum("nkm,mf->nkf", phi, Q[:, k:k + 64])
        mag = np.sqrt((np.abs(U) ** 2).sum(axis=1))                    # 各分量幅值的平方和开方
        amp[k:k + 64] = mag.max(axis=0)
        where[k:k + 64] = mag.argmax(axis=0)
    ip = int(np.argmax(amp))
    S = np.einsum("nkm,m->nk", m["sig"], Q[:, ip])                     # 峰值频率处各节点的应力相量
    vm = vm_amplitude(S)
    jv = int(np.argmax(vm))
    # ADR-0201 F1-6：应力峰值不一定在位移峰值的频率上（局部模态位移小、应力大）——每个频率点都算全模型最大应力幅值
    svm = np.empty(len(f))
    swhere = np.empty(len(f), np.int64)
    for k in range(0, len(f), 8):
        V = vm_amplitude(np.moveaxis(np.einsum("nkm,mf->nfk", m["sig"], Q[:, k:k + 8]), 1, 0))   # (频率, 节点)
        svm[k:k + 8] = V.max(axis=1)
        swhere[k:k + 8] = V.argmax(axis=1)
    js = int(np.argmax(svm))
    out = {"frequencies_hz": [round(float(x), 6) for x in f], "u_amp_max_mm": [round(float(x), 9) for x in amp],
           "peak": {"frequency_hz": round(float(f[ip]), 6), "u_amp_mm": round(float(amp[ip]), 9),
                    "u_at_mm": [round(float(x), 3) for x in m["xyz"][where[ip]]],
                    "vm_amp_max_mpa": round(float(vm[jv]), 6), "vm_at_mm": [round(float(x), 3) for x in m["xyz"][jv]]},
           "stress_peak": {"frequency_hz": round(float(f[js]), 6), "vm_amp_max_mpa": round(float(svm[js]), 6),
                           "vm_at_mm": [round(float(x), 3) for x in m["xyz"][swhere[js]]]},
           "vm_amp_max_mpa": [round(float(x), 6) for x in svm],
           "probes": []}
    for p in probes:
        j = nearest(m, p["point_mm"])
        U = np.einsum("km,mf->kf", phi[j], Q)
        out["probes"].append({"id": p["id"], "node_at_mm": [round(float(x), 4) for x in m["xyz"][j]],
                              "u_amp_mm": [[round(float(x), 9) for x in np.abs(U[k])] for k in range(3)],
                              "u_phase_deg": [[round(float(x), 3) for x in np.degrees(np.angle(U[k]))] for k in range(3)]})
    return out


def asd_at(asd, f):
    """加速度功率谱：两点之间对数—对数线性插值，范围之外为 0"""
    fx = np.array([p[0] for p in asd], float)
    sx = np.array([p[1] for p in asd], float)
    out = np.zeros_like(f, dtype=float)
    inside = (f >= fx[0]) & (f <= fx[-1])
    out[inside] = np.exp(np.interp(np.log(f[inside]), np.log(fx), np.log(sx)))
    return out


def random_vibration(m, direction, asd, zeta, probes=()):
    """随机振动（基础加速度，平稳、零均值）。asd：[(Hz, (mm/s²)²/Hz)]（求解器内部单位；算例里是 (m/s²)²/Hz，入口乘 10⁶）。
    模态坐标的协方差 C_ij = ∫ Γᵢ Γⱼ Hᵢ Hⱼ* S df，任一线性量 x = Σ aᵢ qᵢ 的均方 = aᵀ Re(C) a；
    Von Mises 的均方 = Σ Re(C_ij) sᵢᵀ A sⱼ（Segalman, Fulcher, Reese, Field 2000, J. Sound Vib. 230(2)）"""
    d = np.asarray(direction, float)
    d = d / np.linalg.norm(d)
    if m.get("gamma") is None:
        raise RuntimeError("没有读到参与系数，不能算基础激励")
    g = m["gamma"] @ d                                                 # 各阶对激励方向的参与系数 φᵀM r
    om = _omega(m)
    f1, f2 = asd[0][0], asd[-1][0]
    f = frequency_grid(f1, f2, 2000, m["freqs_hz"], zeta)
    S = asd_at(asd, f)
    G = g[:, None] * _h(om, zeta, 2 * math.pi * f)                      # 相对位移的模态响应 / 基础加速度（差一个负号，不影响均方）
    C = np.real(np.einsum("if,jf,f->ij", G, np.conj(G), S * trapz_weights(f)))
    phi, sig = m["phi"], m["sig"]
    u_ms = np.einsum("nkm,mp,nkp->nk", phi, C, phi)                    # 各节点各分量的均方
    u_rms = np.sqrt(np.maximum(u_ms.sum(axis=1), 0))                   # 位移向量的均方根
    vm_ms = np.einsum("nim,ij,njp,mp->n", sig, MISES, sig, C)
    vm_rms = np.sqrt(np.maximum(vm_ms, 0))
    ju, jv = int(np.argmax(u_rms)), int(np.argmax(vm_rms))
    tm = m.get("total_mass")
    em = m.get("eff_mass")
    mass_frac = None
    if tm is not None and em is not None:
        tot = float(np.dot(d ** 2, tm))
        mass_frac = float(np.sum(em @ (d ** 2)) / tot) if tot > 0 else None
    a_rms = math.sqrt(float(np.sum(S * trapz_weights(f))))
    out = {"input_a_rms_m_s2": round(a_rms / 1000, 6), "u_rms_max_mm": round(float(u_rms[ju]), 9),
           "u_rms_at_mm": [round(float(x), 3) for x in m["xyz"][ju]],
           "vm_rms_max_mpa": round(float(vm_rms[jv]), 6), "vm_3sigma_mpa": round(3 * float(vm_rms[jv]), 6),
           "vm_rms_at_mm": [round(float(x), 3) for x in m["xyz"][jv]],
           "effective_mass_fraction": None if mass_frac is None else round(mass_frac, 6), "probes": []}
    for p in probes:
        j = nearest(m, p["point_mm"])
        out["probes"].append({"id": p["id"], "node_at_mm": [round(float(x), 4) for x in m["xyz"][j]],
                              "u_rms_mm": [round(float(math.sqrt(max(x, 0))), 9) for x in u_ms[j]],
                              "vm_rms_mpa": round(float(vm_rms[j]), 6)})
    return out


def spectrum_at(spec, f):
    """加速度谱：两点之间双对数线性插值。调用的一方先查范围，这里不外推"""
    fx, sx = (np.log(np.array([p[k] for p in spec], float)) for k in (0, 1))
    return np.exp(np.interp(np.log(np.asarray(f, float)), fx, sx))


def cqc_matrix(om, zeta):
    """各阶响应之间的相关系数（Der Kiureghian 1981；U.S. NRC Regulatory Guide 1.92 第 3 版 式 4），各阶阻尼比相同"""
    r = om[None, :] / om[:, None]
    return 8 * zeta ** 2 * (1 + r) * r ** 1.5 / ((1 - r ** 2) ** 2 + 4 * zeta ** 2 * r * (1 + r) ** 2)


def close_pairs(freqs, zeta):
    """频率相近的阶（RG 1.92）：阻尼比 ≤ 2 % 时相差 10 % 以内；更大时相差 5 倍阻尼比以内。返回 [(i, j)]，从 1 起"""
    lim = 0.1 if zeta <= 0.02 else 5 * zeta
    return [(i + 1, j + 1) for i in range(len(freqs)) for j in range(i + 1, len(freqs)) if freqs[j] - freqs[i] <= lim * freqs[i]]


def response_spectrum(m, spec, directions, zeta, method="cqc", zpa=None, probes=()):
    """响应谱（细则-F13 决定 2）。spec：[(Hz, mm/s²)]；directions：[(单位方向, 倍数)]；zpa：补缺失质量用的加速度 mm/s²（None = 不补）。

    只取谱最高频率以下的各阶（以上的按刚体，归缺失质量）。每个方向：
      周期部分 x² = Σᵢⱼ ρᵢⱼ xᵢ xⱼ，xᵢ = φᵢ·Γᵢ·Sa(fᵢ)/ωᵢ²；
      缺失质量 x_r = ZPA·(u₁ − Σ φᵢ Γᵢ/ωᵢ²)，u₁ 为单位加速度的惯性静力解；支承反力用总质量 mass_t（含支承面上的质量，它也跟着动）；两部分、三个方向都按平方和开方合并。
    Von Mises 用二次型在模态层面合并（同随机振动），是统计意义上的最大值"""
    om = _omega(m)
    f = np.asarray(m["freqs_hz"], float)
    use = np.flatnonzero(f <= spec[-1][0])
    om, phi, sig, gam = om[use], m["phi"][:, :, use], m["sig"][:, :, use], m["gamma"][use]
    sa = spectrum_at(spec, f[use]) if len(use) else np.zeros(0)
    rho = cqc_matrix(om, zeta) if method == "cqc" else np.eye(len(use))
    C = np.zeros((len(use), len(use)))
    u2, v2, base2 = np.zeros(phi.shape[:2]), np.zeros(phi.shape[0]), np.zeros(3)
    per_dir = []
    for k, (d, scale) in enumerate(directions):
        g = gam @ d
        q = g * sa * scale / om ** 2
        C += rho * np.outer(q, q)
        fb = gam * (g * sa * scale)[:, None]                          # 各阶的支承反力（三个分量）
        b2 = np.einsum("ik,ij,jk->k", fb, rho, fb)
        if zpa is not None:
            st = m["accel_static"][k]                                  # 载荷是 1 m/s² = 1000 mm/s²、沿 +d；反号不影响平方
            ur = zpa * scale * (st["u"] / 1000 - np.einsum("nkm,m->nk", phi, g / om ** 2))
            sr = zpa * scale * (st["s"] / 1000 - np.einsum("nkm,m->nk", sig, g / om ** 2))
            u2 += ur ** 2
            v2 += _vm(sr) ** 2
            b2 = b2 + (zpa * scale * (m["mass_t"] * d - gam.T @ g)) ** 2
        base2 += b2
        tot = float(m["mass_t"])
        per_dir.append({"direction": [round(float(x), 6) for x in d], "scale": scale,
                        "effective_mass_fraction": round(float(np.sum(g ** 2)) / tot, 6) if tot > 0 else None,
                        "base_force_n": [round(float(x), 6) for x in np.sqrt(b2)]})
    u2 += np.einsum("nkm,mp,nkp->nk", phi, C, phi, optimize=True)
    v2 += np.einsum("nim,ij,njp,mp->n", sig, MISES, sig, C, optimize=True)
    u, vm = np.sqrt(np.maximum(u2.sum(axis=1), 0)), np.sqrt(np.maximum(v2, 0))
    ju, jv = int(np.argmax(u)), int(np.argmax(vm))
    out = {"mode_combination": method, "u_max_mm": round(float(u[ju]), 9), "u_max_at_mm": [round(float(x), 3) for x in m["xyz"][ju]],
           "vm_max_mpa": round(float(vm[jv]), 6), "vm_max_at_mm": [round(float(x), 3) for x in m["xyz"][jv]],
           "base_force_n": [round(float(x), 6) for x in np.sqrt(base2)], "directions": per_dir, "n_modes_combined": len(use),
           "modes": [{"mode": int(i) + 1, "hz": round(float(f[i]), 4), "accel_m_s2": round(float(a) / 1000, 6),
                      "participation": [round(float(x), 9) for x in gam[j]]} for j, (i, a) in enumerate(zip(use, sa, strict=True))],
           "zpa_m_s2": None if zpa is None else round(zpa / 1000, 6), "probes": []}
    for p in probes:
        if not p.get("point_mm"):
            continue
        j = nearest(m, p["point_mm"])
        out["probes"].append({"id": p["id"], "node_at_mm": [round(float(x), 4) for x in m["xyz"][j]],
                              "u_mm": [round(float(math.sqrt(max(x, 0))), 9) for x in u2[j]], "vm_mpa": round(float(vm[j]), 6)})
    return out


def _coeffs(w, z, dt):
    """单位质量、刚度 ω² 的单自由度在一个时间步内、载荷线性变化时的精确递推系数（Chopra《Dynamics of Structures》表 5.2.1）"""
    k = w * w
    wd = w * math.sqrt(1 - z * z)
    e = math.exp(-z * w * dt)
    s, c = math.sin(wd * dt), math.cos(wd * dt)
    r = z / math.sqrt(1 - z * z)
    A = e * (r * s + c)
    B = e * s / wd
    C = (2 * z / (w * dt) + e * (((1 - 2 * z * z) / (wd * dt) - r) * s - (1 + 2 * z / (w * dt)) * c)) / k
    D = (1 - 2 * z / (w * dt) + e * ((2 * z * z - 1) / (wd * dt) * s + 2 * z / (w * dt) * c)) / k
    A1 = -e * (w / math.sqrt(1 - z * z)) * s
    B1 = e * (c - r * s)
    C1 = (-1 / dt + e * ((w / math.sqrt(1 - z * z) + z / (dt * math.sqrt(1 - z * z))) * s + c / dt)) / k
    D1 = (1 - e * (r * s + c)) / (k * dt)
    return A, B, C, D, A1, B1, C1, D1


def sdof_piecewise_linear(w, z, times, p):
    """单自由度 q̈ + 2ζω q̇ + ω² q = p(t)，p 在相邻时刻之间线性变化，初始静止；返回各时刻的 q"""
    q, v = 0.0, 0.0
    out = [0.0]
    cache = {}
    for i in range(len(times) - 1):
        dt = float(times[i + 1] - times[i])
        key = round(dt, 15)
        if key not in cache:
            cache[key] = _coeffs(w, z, dt)
        A, B, C, D, A1, B1, C1, D1 = cache[key]
        q, v = A * q + B * v + C * p[i] + D * p[i + 1], A1 * q + B1 * v + C1 * p[i] + D1 * p[i + 1]
        out.append(q)
    return np.array(out)


def amplitude_at(amp, t):
    ts = np.array([a[0] for a in amp], float)
    fs = np.array([a[1] for a in amp], float)
    return np.interp(t, ts, fs, left=fs[0], right=fs[-1])


PEAK_CANDIDATES = 5


def transient(m, amp, t_end, dt, zeta, probes=()):
    """瞬态：载荷 F × a(t)，a 分段线性。积分网格 = 输出时刻 ∪ 载荷折点，故按分段线性载荷精确积分"""
    t_out = np.arange(0, t_end + dt * 0.5, dt)
    breaks = np.array([a[0] for a in amp], float)
    t_all = np.unique(np.concatenate([t_out, breaks[(breaks > 0) & (breaks < t_end)]]))
    a = amplitude_at(amp, t_all)
    om = _omega(m)
    pl = modal_loads(m)
    Qall = np.array([sdof_piecewise_linear(float(om[i]), zeta, t_all, pl[i] * a) for i in range(len(om))])
    idx = np.searchsorted(t_all, t_out)
    idx = np.minimum(idx, len(t_all) - 1)
    Q = Qall[:, idx]                                                   # (阶数, 输出时刻)
    phi, sig = m["phi"], m["sig"]
    umax, uat, ut = 0.0, 0, 0.0
    vmax, vat, vt = 0.0, 0, 0.0
    gu, gv = np.zeros(len(t_out)), np.zeros(len(t_out))      # 各输出时刻全模型的最大位移、最大应力（找候选峰值区间用）
    for k in range(0, len(t_out), 100):
        U = np.einsum("nkm,mt->ntk", phi, Q[:, k:k + 100])
        mag = np.linalg.norm(U, axis=2)
        gu[k:k + 100] = mag.max(axis=0)
        j = np.unravel_index(int(np.argmax(mag)), mag.shape)
        if mag[j] > umax:
            umax, uat, ut = float(mag[j]), int(j[0]), float(t_out[k + j[1]])
        V = _vm(np.einsum("nim,mt->nti", sig, Q[:, k:k + 100]))
        gv[k:k + 100] = V.max(axis=0)
        j = np.unravel_index(int(np.argmax(V)), V.shape)
        if V[j] > vmax:
            vmax, vat, vt = float(V[j]), int(j[0]), float(t_out[k + j[1]])
    # ADR-0249 F2-5（线索 #53）：峰值不只在输出时刻上取——在采样最大值附近的几个区间里加密 20 倍再找（精确积分，不插值）
    t_min = 2 * math.pi / float(om.max()) if len(om) and om.max() > 0 else math.inf
    sub = []
    for g in (gu, gv):
        loc = [i for i in range(len(g)) if (i == 0 or g[i] >= g[i - 1]) and (i == len(g) - 1 or g[i] >= g[i + 1])]
        for i in sorted(loc, key=lambda i: -g[i])[:PEAK_CANDIDATES]:
            lo, hi = t_out[max(i - 1, 0)], t_out[min(i + 1, len(t_out) - 1)]
            sub += list(np.linspace(lo, hi, 41)[1:-1])
    if sub:
        ts = np.unique(np.concatenate([t_all, sub]))
        Qs = np.array([sdof_piecewise_linear(float(om[i]), zeta, ts, pl[i] * amplitude_at(amp, ts)) for i in range(len(om))])
        keep = np.searchsorted(ts, np.unique(sub))
        Qk, tk = Qs[:, keep], ts[keep]
        U = np.einsum("nkm,mt->ntk", phi, Qk)
        mag = np.linalg.norm(U, axis=2)
        j = np.unravel_index(int(np.argmax(mag)), mag.shape)
        if mag[j] > umax:
            umax, uat, ut = float(mag[j]), int(j[0]), float(tk[j[1]])
        V = _vm(np.einsum("nim,mt->nti", sig, Qk))
        j = np.unravel_index(int(np.argmax(V)), V.shape)
        if V[j] > vmax:
            vmax, vat, vt = float(V[j]), int(j[0]), float(tk[j[1]])
    out = {"times_s": [round(float(x), 9) for x in t_out], "u_max_mm": round(umax, 9), "u_max_time_s": round(ut, 9),
           "u_max_at_mm": [round(float(x), 3) for x in m["xyz"][uat]],
           "vm_max_mpa": round(vmax, 6), "vm_max_time_s": round(vt, 9), "vm_max_at_mm": [round(float(x), 3) for x in m["xyz"][vat]],
           "shortest_period_s": round(t_min, 9) if math.isfinite(t_min) else None,
           "sampled_peaks": {"u_max_mm": round(float(gu.max()), 9), "vm_max_mpa": round(float(gv.max()), 6)},
           "probes": []}
    for p in probes:
        j = nearest(m, p["point_mm"])
        U = phi[j] @ Q
        out["probes"].append({"id": p["id"], "node_at_mm": [round(float(x), 4) for x in m["xyz"][j]],
                              "u_mm": [[round(float(x), 9) for x in U[k]] for k in range(3)]})
    return out

"""螺纹的切深与公差带（书 8 章①、12 章⑤，M49 P1 包 A）。

- iso965：ISO 965-1 公差带（6g、6H 等）的基本偏差与中径公差。公式值按 R40 优先数圆整（标准的表值就是这样来的），
  d 取所在直径段两端的几何平均；公式值与公开表不一致处以表为准（TD2_TABLE）。
- cut_depth：车螺纹刀片要切多深（半径方向，从起切面量起：外螺纹从大径，内螺纹从小径 / 牙顶）。
  牙侧在基本位置要切到“尖顶点深度 − e”，e = r(1/sin β − 1) 是刀尖圆弧 r 最低点到尖顶点的距离（60° 时 e = r）；
  普通螺纹再按公差带落到中径带的中间。刀尖圆弧没写时不估计：按标准牙底圆弧的牙深（只到基本中径），由调用方报未知。
- mill_flank_gain：螺纹铣刀的环形齿沿螺旋线扫过时牙槽每侧比理想宽出的轴向量（中径处），刀心半径要往里收 Δ·cot β。
"""

from __future__ import annotations

import math

from analysis.cam.paths import THREAD_H, CamError, thread_depth

SQ3 = math.sqrt(3.0)
R40 = [100, 106, 112, 118, 125, 132, 140, 150, 160, 170, 180, 190, 200, 212, 224, 236, 250, 265, 280, 300, 315, 335, 355, 375,
       400, 425, 450, 475, 500, 530, 560, 600, 630, 670, 710, 750, 800, 850, 900, 950]
D_RANGES = [(0.99, 1.4), (1.4, 2.8), (2.8, 5.6), (5.6, 11.2), (11.2, 22.4), (22.4, 45.0), (45.0, 90.0), (90.0, 180.0), (180.0, 355.0)]
GRADE = {4: 0.63, 5: 0.8, 6: 1.0, 7: 1.25, 8: 1.6}
# 公开表（Metric Internal Thread Dimensions Chart）与公式圆整值不一致的项：(d, P, 等级) → T_D2 μm（书 12 章核对时发现）
TD2_TABLE = {(10.0, 1.5, 6): 180}
# 锥管螺纹的牙型：牙型角、H / P（尖三角高）；R 系列 ISO 7-1 牙顶牙底各截 H/6，NPT ASME B1.20.1 牙高 h = 0.8P
PIPE_H = {"r": 0.960491, "npt": SQ3 / 2}
ANGLE = {"iso": 60.0, "r": 55.0, "npt": 60.0}
# 大径到中径的直径差 d − d2 / P（ADR-0311）：ISO 3H/4；NPT、R 截顶对称，中径在牙高中间 → 等于牙高
D2_OFF = {"iso": 3 * SQ3 / 8, "npt": 0.8, "r": 0.640327}


def d2_offset(pitch: float, form: str = "iso") -> float:
    """大径到中径的直径差 d − d2（mm）"""
    if form not in D2_OFF:
        raise CamError(f"螺纹牙型 {form} 不认识：可用 iso、npt、r")
    return D2_OFF[form] * pitch


def _r40(x: float) -> float:
    k = 10 ** math.floor(math.log10(x) - 2)
    return min((v * k for v in [*R40, 1000]), key=lambda v: abs(v - x))


def _d_geo(d: float) -> float:
    for lo, hi in D_RANGES:
        if lo < d <= hi:
            return math.sqrt(lo * hi)
    raise CamError(f"直径 {d:g} 不在 ISO 965-1 的范围内（1–355 mm）")


def iso965(d: float, pitch: float, cls: str) -> dict:
    """公差带 → 中径的偏差与公差（mm）：外螺纹 {"es", "Td2"}，内螺纹 {"EI", "TD2"}"""
    try:
        grade, pos = int(cls[0]), cls[1]
    except (IndexError, ValueError, TypeError):
        raise CamError(f"螺纹公差带 {cls!r} 看不懂：写成 6g、6H 这样") from None
    if grade not in GRADE or len(cls) != 2:
        raise CamError(f"螺纹公差带 {cls}：等级只认 4–8")
    td2_6 = 90 * pitch ** 0.4 * _d_geo(d) ** 0.1                        # μm，6 级
    if pos.islower():
        es = {"e": 50 + 11 * pitch, "f": 30 + 11 * pitch, "g": 15 + 11 * pitch, "h": 0.0}.get(pos)
        if es is None:
            raise CamError(f"螺纹公差带 {cls}：外螺纹基本偏差只认 e、f、g、h")
        return {"es": -round(es + 1e-9) / 1000 if es else 0.0, "Td2": _r40(GRADE[grade] * td2_6) / 1000}
    ei = {"G": 15 + 11 * pitch, "H": 0.0}.get(pos)
    if ei is None:
        raise CamError(f"螺纹公差带 {cls}：内螺纹基本偏差只认 G、H")
    td2 = TD2_TABLE.get((float(d), float(pitch), grade)) or _r40(GRADE[grade] * 1.32 * td2_6)
    return {"EI": round(ei + 1e-9) / 1000 if ei else 0.0, "TD2": td2 / 1000}


def apex_depth(pitch: float, form: str = "iso", internal: bool = False) -> float:
    """牙槽（尖）顶点离起切面的半径方向深度：ISO 外从大径量 7H/8、内从小径 D1 量 3H/4；
    R 系列从牙顶量 5H/6；NPT 从牙顶量 (H + h)/2"""
    if form == "r":
        return PIPE_H["r"] * 5 / 6 * pitch
    if form == "npt":
        return (PIPE_H["npt"] + THREAD_H["npt"]) / 2 * pitch
    h = SQ3 / 2 * pitch
    return 0.75 * h if internal else 0.875 * h


def tip_offset(r: float, form: str = "iso") -> float:
    """刀尖圆弧 r（与两牙侧相切）最低点到尖顶点的距离 e = r(1/sin β − 1)；60° 时 e = r"""
    return r * (1 / math.sin(math.radians(ANGLE[form] / 2)) - 1)


def cut_depth(d: float, pitch: float, *, internal: bool = False, form: str = "iso", nose_r: float | None = None,
              cls: str | None = None) -> dict:
    """车螺纹最后一刀的切深（半径方向，从起切面量起）。
    返回 {"depth", "basis": "nose_r" | "standard", "cls"（普通螺纹用的公差带）, "shift"（落到带中间多切的半径量）}。
    nose_r 没给：按标准牙底圆弧的牙深（thread_depth，只到基本中径），basis = standard，由调用方报未知"""
    if nose_r is None:
        return {"depth": thread_depth(pitch, internal, form), "basis": "standard"}
    r = float(nose_r)
    if r < 0:
        raise CamError("刀尖圆弧不能小于 0")
    depth = apex_depth(pitch, form, internal) - tip_offset(r, form)
    out = {"basis": "nose_r", "nose_r": r}
    if form == "iso":
        c = cls or ("6H" if internal else "6g")
        if c[1:].islower() == internal:
            raise CamError(f"螺纹公差带 {c}：{'内螺纹用大写（6H）' if internal else '外螺纹用小写（6g）'}")
        t = iso965(d, pitch, c)
        shift = (t["EI"] + t["TD2"] / 2) / 2 if internal else (-t["es"] + t["Td2"] / 2) / 2
        depth += shift
        out.update(cls=c, shift=shift)
    if depth <= 0:
        raise CamError(f"刀尖圆弧 r{r:g} 对螺距 {pitch:g} 太大：牙侧到不了基本位置")
    out["depth"] = depth
    return out


def mill_flank_gain(d_major: float, pitch: float, tool_d: float, rc: float, beta_deg: float = 30.0, n: int = 2001,
                    lead: float | None = None, form: str = "iso") -> float:
    """内螺纹铣（刀心离螺纹轴 rc、齿尖半径 tool_d/2、齿半角 β）：中径处牙槽每侧比“齿在过轴平面里”宽出的轴向量。
    f(φ) = Lφ/2π − tanβ·(ρ(φ) − ρ0)，ρ(φ)² = r² + rc² − 2·r·rc·cos φ，取 φ∈[0, π] 上的最大值（密采样 + 抛物线细化）。
    L 是导程（多头螺纹 = 头数 × 螺距，ADR-0310；不给时等于螺距），中径半径 r 按螺距的牙型算（form：iso / npt / r，ADR-0311）"""
    # 中径半径（ISO 保持原式逐位不变）
    r = d_major / 2 - (3 * SQ3 / 2 * pitch / 8 if form == "iso" else d2_offset(pitch, form) / 2)
    lead = pitch if lead is None else lead
    tb = math.tan(math.radians(beta_deg))
    rho_t, rho0 = tool_d / 2, abs(r - rc)
    best, k_best, f = -math.inf, 0, []
    for k in range(n):
        ph = math.pi * k / (n - 1)
        rho = math.sqrt(max(0.0, r * r + rc * rc - 2 * r * rc * math.cos(ph)))
        v = lead * ph / (2 * math.pi) - tb * (rho - rho0) if rho <= rho_t + 1e-12 else -math.inf
        f.append(v)
        if v > best:
            best, k_best = v, k
    if 0 <= k_best < n - 1 and not math.isfinite(f[k_best + 1]):
        # 最大值在齿尖离开中径圆的边上（导程大时常见，ADR-0310）：二分求 ρ(φ) = 齿尖半径的 φ，取边上的值
        lo, hi = math.pi * k_best / (n - 1), math.pi * (k_best + 1) / (n - 1)
        for _ in range(60):
            mid = (lo + hi) / 2
            if math.sqrt(max(0.0, r * r + rc * rc - 2 * r * rc * math.cos(mid))) <= rho_t:
                lo = mid
            else:
                hi = mid
        rho = math.sqrt(max(0.0, r * r + rc * rc - 2 * r * rc * math.cos(lo)))
        return max(best, lead * lo / (2 * math.pi) - tb * (rho - rho0))
    if 0 < k_best < n - 1 and math.isfinite(f[k_best - 1]) and math.isfinite(f[k_best + 1]):
        y0, y1, y2 = f[k_best - 1], f[k_best], f[k_best + 1]
        den = y0 - 2 * y1 + y2
        if den < 0:
            return y1 - (y0 - y2) ** 2 / (8 * den)
    return best


def mill_center_radius(d_major: float, pitch: float, tool_d: float, beta_deg: float | None = None, lead: float | None = None,
                       form: str = "iso") -> dict:
    """螺纹铣刀心半径：理想 rc0 = (D − d_t)/2；环形齿沿螺旋线扫过牙槽变宽 Δ，中径大 2Δ·cot β——刀心往里收 δr = Δ·cot β
    （Δ 与 rc 有关，迭代两次；多头螺纹给 lead = 导程，ADR-0310；form 管牙型，β 不给时取牙型角一半，ADR-0311）。
    返回 {"rc", "rc0", "dr", "dD2"（不收时中径大多少）}"""
    d2_offset(pitch, form)
    beta_deg = ANGLE[form] / 2 if beta_deg is None else beta_deg
    rc0 = (d_major - tool_d) / 2
    if rc0 <= 0:
        raise CamError(f"螺纹铣刀 Ø{tool_d:g} 不比螺纹大径 Ø{d_major:g} 小，进不了孔")
    cot = 1 / math.tan(math.radians(beta_deg))
    g0 = mill_flank_gain(d_major, pitch, tool_d, rc0, beta_deg, lead=lead, form=form)
    rc = rc0
    for _ in range(3):
        rc = rc0 - mill_flank_gain(d_major, pitch, tool_d, rc, beta_deg, lead=lead, form=form) * cot
    return {"rc": rc, "rc0": rc0, "dr": rc0 - rc, "dD2": 2 * g0 * cot}


def mill_center_radius_ext(d_major: float, pitch: float, tool_d: float, beta_deg: float | None = None, lead: float | None = None,
                           form: str = "iso") -> dict:
    """外螺纹铣刀心半径（ADR-0294）：齿形中径线（齿顶往里 3H/8）对上螺纹中径（大径往里 3H/8）→ 理想 rc0 = (d + d_t)/2 − 3H/4；
    环形齿沿螺旋线扫过牙槽同样变宽 Δ（mill_flank_gain 用 |r − rc|，内外通用），外螺纹中径变小 2Δ·cot β——刀心往外放 δr = Δ·cot β。
    其他牙型（ADR-0311）：3H/4 换成该牙型的 d − d2。返回 {"rc", "rc0", "dr"（负数：往外放）, "dD2"（不放时中径小多少）}"""
    off = 3 * (SQ3 / 2 * pitch) / 4 if form == "iso" else d2_offset(pitch, form)     # ISO 保持原式 3H/4 逐位不变
    beta_deg = ANGLE[form] / 2 if beta_deg is None else beta_deg
    rc0 = (d_major + tool_d) / 2 - off
    if tool_d <= off * 2:
        raise CamError(f"螺纹铣刀 Ø{tool_d:g} 太小，齿深不够铣 P{pitch:g} 的外螺纹")
    cot = 1 / math.tan(math.radians(beta_deg))
    g0 = mill_flank_gain(d_major, pitch, tool_d, rc0, beta_deg, lead=lead, form=form)
    rc = rc0
    for _ in range(3):
        rc = rc0 + mill_flank_gain(d_major, pitch, tool_d, rc, beta_deg, lead=lead, form=form) * cot
    return {"rc": rc, "rc0": rc0, "dr": rc0 - rc, "dD2": 2 * g0 * cot}

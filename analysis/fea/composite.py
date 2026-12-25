"""各向异性材料与铺层（细则-F15 PR ②，ADR-0313）。纯计算：不联网、不调用 LLM。

- 常数：1 = 纤维方向，2 = 面内横向，3 = 厚度方向。铺层壳里数据表没给的常数取代用值并逐项记下；实体零件缺了就拒绝。
- 层合板理论（经典，不计横向剪切）：A、B、D 矩阵 → 等效模量、拉弯耦合。只用来给说明和对照，应力取自有限元。
- 失效判据（只判首层破坏，不计固化残余应力）：最大应力；Tsai–Wu（F12 = −0.5·√(F11·F22)）；Hashin 1980 平面应力四种方式。
  统一给“储备系数” R：应力同比放大到 R 倍时刚好破坏，R < 1 就是已经坏了。
"""

from __future__ import annotations

import math

import numpy as np

from analysis.common.materials import MissingData
from analysis.fea import trust

ELASTIC = ("e1_mpa", "e2_mpa", "e3_mpa", "nu12", "nu13", "nu23", "g12_mpa", "g13_mpa", "g23_mpa")
CRITERIA = ("hashin", "tsai_wu", "max_stress")
CRITERION_ZH = {"hashin": "Hashin", "tsai_wu": "Tsai–Wu", "max_stress": "最大应力"}
MODE_ZH = {"fiber_tension": "纤维拉断", "fiber_compression": "纤维压坏", "matrix_tension": "基体拉裂", "matrix_compression": "基体压坏",
           "shear": "面内剪切", "interactive": "综合（不分方式）"}
BASIS_ZH = {"mean": "平均值", "b_basis": "B 基值", "b_basis_estimate": "B 基值（报告标明只是估计）", "a_basis": "A 基值",
            "specified_minimum": "规范最小值"}
MIN_PROJ = math.sin(math.radians(10.0))     # 0° 方向与面法向夹角小于 10° 时投影没有意义
MAX_PLIES = 500


# ---------- 材料 ----------

def resolve(spec: dict) -> dict:
    """算例里的材料写法（库 id 或自己写的常数）→ 统一的常数表"""
    if "library" in spec:
        from analysis.common import ortho

        m = ortho.get(spec["library"])
        basis = spec.get("strength_basis", "b_basis")
        s = (m.get("strengths") or {}).get(basis)
        out = {k: m[k] for k in (*ELASTIC, "density_kg_m3") if k in m}
        out.update(name=m["name"], source="；".join(m["sources"]))
        if s:
            est = s.get("estimated")
            out["strength"] = {**{k: v for k, v in s.items() if k != "estimated"},
                               "basis": "b_basis_estimate" if est and basis == "b_basis" else basis, **({"estimated": est} if est else {})}
        if m.get("applicability"):
            out["applicability"] = m["applicability"]
        return out
    return {k: v for k, v in spec.items()}


def fill(m: dict) -> tuple[dict, list[str]]:
    """铺层壳：数据表没给的常数取代用值（决定 1、施工记录偏差 1）。→（常数齐全的材料, 说明）"""
    sub = {"e3_mpa": ("e2_mpa", "E3 = E2"), "nu13": ("nu12", "ν13 = ν12"), "nu23": ("nu12", "ν23 = ν12"),
           "g13_mpa": ("g12_mpa", "G13 = G12"), "g23_mpa": ("g12_mpa", "G23 = G12")}
    used = [k for k in sub if k not in m]
    out = {**m, **{k: m[sub[k][0]] for k in used}}
    return out, ([f"材料 {m['name']} 没有给全弹性常数，取代用值：{'、'.join(sub[k][1] for k in used)}（只影响横向剪切和厚度方向）"] if used else [])


def compliance(m: dict) -> np.ndarray:
    """6×6 柔度矩阵（11、22、33、12、13、23）"""
    S = np.zeros((6, 6))
    S[0, 0], S[1, 1], S[2, 2] = 1 / m["e1_mpa"], 1 / m["e2_mpa"], 1 / m["e3_mpa"]
    S[0, 1] = S[1, 0] = -m["nu12"] / m["e1_mpa"]
    S[0, 2] = S[2, 0] = -m["nu13"] / m["e1_mpa"]
    S[1, 2] = S[2, 1] = -m["nu23"] / m["e2_mpa"]
    S[3, 3], S[4, 4], S[5, 5] = 1 / m["g12_mpa"], 1 / m["g13_mpa"], 1 / m["g23_mpa"]
    return S


def check(m: dict) -> None:
    """材料必须成立：柔度矩阵正定。不成立时指出是哪个数"""
    miss = [k for k in ELASTIC if k not in m]
    if miss:
        raise MissingData(f"材料 {m.get('name', '')} 缺弹性常数：{'、'.join(miss)}")
    for nu, a, b in (("nu12", "e1_mpa", "e2_mpa"), ("nu13", "e1_mpa", "e3_mpa"), ("nu23", "e2_mpa", "e3_mpa")):
        lim = math.sqrt(m[a] / m[b])
        if abs(m[nu]) >= lim:
            raise ValueError(f"材料 {m.get('name', '')} 的 {nu} = {m[nu]:g} 不成立：绝对值必须小于 √({a}/{b}) = {lim:.4g}")
    if np.linalg.eigvalsh(compliance(m)[:3, :3]).min() <= 0:
        raise ValueError(f"材料 {m.get('name', '')} 的三个泊松比合在一起不成立（刚度矩阵不正定）：请核对 nu12、nu13、nu23")


def cards(name: str, m: dict) -> str:
    """CalculiX 材料卡。每行最多 8 个数；没有密度就不写"""
    v = [f"{m[k]:.9g}" for k in ELASTIC]
    s = f"*MATERIAL, NAME={name}\n*ELASTIC, TYPE=ENGINEERING CONSTANTS\n{','.join(v[:8])}\n{v[8]}\n"
    return s + (f"*DENSITY\n{m['density_kg_m3'] * 1e-12:.9g}\n" if m.get("density_kg_m3") else "")


def orientation(name: str, a, b) -> str:
    """方向卡。CalculiX 每个数只读 20 个字符，写长了会被截断成别的数（细则-F15 预研：错 8 %），所以限 9 位小数"""
    f = [f"{0.0 if abs(x) < 5e-10 else x:.9f}" for x in (*a, *b)]
    assert max(map(len, f)) <= 20
    return f"*ORIENTATION, NAME={name}\n{','.join(f)}\n"


def axes(d1, d2) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """实体零件的材料坐标：1 方向照给，2 方向去掉沿 1 的分量"""
    a, b = np.asarray(d1, float), np.asarray(d2, float)
    if np.linalg.norm(a) < 1e-12 or np.linalg.norm(b) < 1e-12:
        raise ValueError("材料方向不能是零向量")
    a = a / np.linalg.norm(a)
    b = b / np.linalg.norm(b)
    b = b - (a @ b) * a
    if np.linalg.norm(b) < math.sin(math.radians(1.0)):
        raise ValueError("材料的 1 方向和 2 方向几乎平行")
    b = b / np.linalg.norm(b)
    return a, b, np.cross(a, b)


# ---------- 铺层 ----------

def expand(layup: dict) -> list[dict]:
    """先重复、再对称 → 从下到上每一层"""
    p = [dict(x) for x in layup["plies"]] * int(layup.get("repeat", 1))
    if layup.get("symmetric"):
        p = p + p[::-1]
    if len(p) > MAX_PLIES:
        raise ValueError(f"铺层共 {len(p)} 层，超过 {MAX_PLIES} 层")
    for x in p:
        if x["material"] not in layup["materials"]:
            raise ValueError(f"铺层引用了没有定义的材料 {x['material']}")
    return p


def code(plies: list[dict]) -> str:
    """铺层的写法，如 [0/90/90/0]"""
    a = "/".join(f"{x['angle_deg']:g}" for x in plies)
    return f"[{a}]" if len(plies) <= 24 else f"[{'/'.join(a.split('/')[:24])}/…]（共 {len(plies)} 层）"


def q_plane(m: dict) -> np.ndarray:
    """单层平面应力刚度（材料坐标）"""
    d = 1 - m["nu12"] ** 2 * m["e2_mpa"] / m["e1_mpa"]
    q12 = m["nu12"] * m["e2_mpa"] / d
    return np.array([[m["e1_mpa"] / d, q12, 0], [q12, m["e2_mpa"] / d, 0], [0, 0, m["g12_mpa"]]])


def rot(angle_deg: float) -> np.ndarray:
    """应力从铺层坐标转到材料坐标"""
    c, s = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
    return np.array([[c * c, s * s, 2 * c * s], [s * s, c * c, -2 * c * s], [-c * s, c * s, c * c - s * s]])


def abd(plies: list[dict], mats: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    h = sum(p["thickness_mm"] for p in plies)
    z, R = -h / 2, np.diag([1.0, 1.0, 2.0])
    A, B, D = np.zeros((3, 3)), np.zeros((3, 3)), np.zeros((3, 3))
    for p in plies:
        T = rot(p["angle_deg"])
        q = np.linalg.inv(T) @ q_plane(mats[p["material"]]) @ R @ T @ np.linalg.inv(R)
        z1 = z + p["thickness_mm"]
        A += q * (z1 - z)
        B += q * (z1 ** 2 - z ** 2) / 2
        D += q * (z1 ** 3 - z ** 3) / 3
        z = z1
    return A, B, D


def laminate(plies: list[dict], mats: dict) -> dict:
    """等效模量（面内、弯曲）、总厚、有没有拉弯耦合"""
    A, B, D = abd(plies, mats)
    h = sum(p["thickness_mm"] for p in plies)
    a, d = np.linalg.inv(A), np.linalg.inv(D)
    couple = float(np.abs(B).max() / (np.abs(A).max() * h))
    rho = [mats[p["material"]].get("density_kg_m3") for p in plies]
    return {"thickness_mm": round(h, 9), "plies": len(plies), "code": code(plies),
            "ex_mpa": round(1 / (h * a[0, 0]), 3), "ey_mpa": round(1 / (h * a[1, 1]), 3), "gxy_mpa": round(1 / (h * a[2, 2]), 3),
            "nuxy": round(-a[0, 1] / a[0, 0], 5),
            "ex_bending_mpa": round(12 / (h ** 3 * d[0, 0]), 3), "ey_bending_mpa": round(12 / (h ** 3 * d[1, 1]), 3),
            "coupled": couple > 1e-6, "coupling_ratio": round(couple, 6),
            "density_kg_m3": sum(r * p["thickness_mm"] for r, p in zip(rho, plies, strict=True)) / h if all(rho) else None}


def ref_directions(zero: dict, centers: np.ndarray, normals: np.ndarray) -> np.ndarray:
    """每个单元的 0° 方向：投影到面上的单位向量"""
    if zero["type"] == "vector":
        v = np.asarray(zero["direction"], float)
        if np.linalg.norm(v) < 1e-12:
            raise ValueError("铺层的 0° 方向不能是零向量")
        V = np.tile(v / np.linalg.norm(v), (len(centers), 1))
    else:
        ax = np.asarray(zero["axis"]["dir"], float)
        if np.linalg.norm(ax) < 1e-12:
            raise ValueError("铺层的圆筒轴线方向不能是零向量")
        ax = ax / np.linalg.norm(ax)
        if zero["zero"] == "axial":
            V = np.tile(ax, (len(centers), 1))
        else:
            r = centers - np.asarray(zero["axis"]["origin_mm"], float)
            V = np.cross(ax, r - np.outer(r @ ax, ax))
            L = np.linalg.norm(V, axis=1)
            if (L < 1e-9).any():
                raise ValueError("铺层的环向在圆筒轴线上没有定义")
            V = V / L[:, None]
    P = V - np.einsum("ij,ij->i", V, normals)[:, None] * normals
    L = np.linalg.norm(P, axis=1)
    k = int(np.argmin(L))
    if L[k] < MIN_PROJ:
        at = "、".join(f"{x:.4g}" for x in centers[k])
        raise ValueError(f"铺层的 0° 方向在 ({at}) 附近几乎垂直于壳面，投影没有意义：请换一个方向，或把这几个面分开算")
    return P / L[:, None]


def element_axes(elems: list[tuple[int, list[int]]], P: dict, zero: dict) -> tuple[np.ndarray, np.ndarray]:
    """每个单元的 0° 方向与法向（按单元中心算）；方向相差不到半度的单元归成一组，组内取平均。→（组号, 各组的 [0°, 90°, 法向]）"""
    cen = np.array([np.mean([P[n] for n in nd], axis=0) for _e, nd in elems])
    q = len(elems[0][1]) == 8
    nor = np.array([np.cross(P[nd[2]] - P[nd[0]], P[nd[3]] - P[nd[1]]) if q else np.cross(P[nd[1]] - P[nd[0]], P[nd[2]] - P[nd[0]])
                    for _e, nd in elems])
    nor = nor / np.linalg.norm(nor, axis=1)[:, None]
    ref = ref_directions(zero, cen, nor)
    keys: dict[tuple, int] = {}
    grp = np.array([keys.setdefault(tuple(k), len(keys)) for k in np.round(np.hstack([ref, nor]) / 0.008).astype(int)])
    axs = []
    for g in range(len(keys)):
        n = nor[grp == g].mean(axis=0)
        n /= np.linalg.norm(n)
        e1 = ref[grp == g].mean(axis=0)
        e1 -= (e1 @ n) * n
        e1 /= np.linalg.norm(e1)
        axs.append([e1, np.cross(n, e1), n])
    return grp, np.array(axs)


def section_cards(plies: list[dict], elems: list[tuple[int, list[int]]], P: dict, zero: dict) -> str:
    """铺层截面：每组单元一张 *SHELL SECTION, COMPOSITE，每个角度一张方向卡"""
    grp, axs = element_axes(elems, P, zero)
    angles = sorted({float(p["angle_deg"]) for p in plies})
    names = {m: f"PM{k}" for k, m in enumerate(sorted({p["material"] for p in plies}))}
    out = []
    for g, (e1, e2, _n) in enumerate(axs):
        for k, t in enumerate(angles):
            c, s = math.cos(math.radians(t)), math.sin(math.radians(t))
            out.append(orientation(f"OR{g}A{k}", c * e1 + s * e2, -s * e1 + c * e2))
        out.append(f"*ELSET, ELSET=GR{g}\n" + "".join(f"{elems[i][0]},\n" for i in np.nonzero(grp == g)[0]))
        out.append(f"*SHELL SECTION, ELSET=GR{g}, COMPOSITE\n" + "".join(
            f"{p['thickness_mm']:.9g},,{names[p['material']]},OR{g}A{angles.index(float(p['angle_deg']))}\n" for p in plies))
    return "".join(out)


def material_cards(plies: list[dict], mats: dict) -> str:
    return "".join(cards(f"PM{k}", mats[m]) for k, m in enumerate(sorted({p["material"] for p in plies})))


# ---------- 失效判据 ----------

def _root(a, b):
    """a·R² + b·R = 1 的最小正根（a、b 为数组）；没有正根（怎么放大都不坏）给 inf"""
    a, b = np.broadcast_arrays(np.asarray(a, float), np.asarray(b, float))
    out = np.full(a.shape, np.inf)
    lin = np.abs(a) < 1e-30
    m = lin & (b > 0)
    out[m] = 1 / b[m]
    m = ~lin
    disc = b[m] ** 2 + 4 * a[m]
    with np.errstate(invalid="ignore", divide="ignore"):
        q = np.sqrt(disc)
        r = np.stack([(-b[m] + q) / (2 * a[m]), (-b[m] - q) / (2 * a[m])])
    r[~(r > 0)] = np.inf
    out[m] = r.min(axis=0)
    return out


def reserves(s1, s2, t12, st: dict) -> dict:
    """→ {判据: (储备系数数组, 方式名数组)}"""
    s1, s2, t12 = (np.asarray(x, float) for x in (s1, s2, t12))
    xt, xc, yt, yc, s = (float(st[k]) for k in ("xt_mpa", "xc_mpa", "yt_mpa", "yc_mpa", "s12_mpa"))
    s23 = float(st.get("s23_mpa", yc / 2))
    inf = np.full(s1.shape, np.inf)
    with np.errstate(divide="ignore"):
        ms = {"fiber_tension": np.where(s1 > 0, xt / np.abs(s1), inf), "fiber_compression": np.where(s1 < 0, xc / np.abs(s1), inf),
              "matrix_tension": np.where(s2 > 0, yt / np.abs(s2), inf), "matrix_compression": np.where(s2 < 0, yc / np.abs(s2), inf),
              "shear": np.where(t12 != 0, s / np.abs(t12), inf)}
        ha = {"fiber_tension": np.where(s1 > 0, _root((s1 / xt) ** 2 + (t12 / s) ** 2, 0 * s1), inf),
              "fiber_compression": np.where(s1 < 0, xc / np.abs(s1), inf),
              "matrix_tension": np.where(s2 >= 0, _root((s2 / yt) ** 2 + (t12 / s) ** 2, 0 * s1), inf),
              "matrix_compression": np.where(s2 < 0, _root((s2 / (2 * s23)) ** 2 + (t12 / s) ** 2, ((yc / (2 * s23)) ** 2 - 1) * s2 / yc), inf)}
    f1, f2, f11, f22, f66 = 1 / xt - 1 / xc, 1 / yt - 1 / yc, 1 / (xt * xc), 1 / (yt * yc), 1 / s ** 2
    tw = _root(f11 * s1 ** 2 + f22 * s2 ** 2 + f66 * t12 ** 2 - math.sqrt(f11 * f22) * s1 * s2, f1 * s1 + f2 * s2)

    def low(d):
        k = np.array(list(d))
        v = np.stack(list(d.values()))
        i = v.argmin(axis=0)
        return np.take_along_axis(v, i[None], 0)[0], k[i]

    return {"max_stress": low(ms), "hashin": low(ha), "tsai_wu": (tw, np.full(s1.shape, "interactive"))}


# ---------- 有限元结果 ----------

def solid_material(spec: dict) -> dict:
    """各向异性实体零件（决定 1）→ 求解器的材料表。九个常数缺一个就拒绝"""
    m = resolve(spec["material"])
    check(m)
    return {"id": f"ortho:{m['name']}", "name": m["name"], "sources": [m["source"]], "elastic_modulus_mpa": max(m["e1_mpa"], m["e2_mpa"], m["e3_mpa"]),
            "poisson_ratio": min(abs(m["nu12"]), 0.45), "density_kg_m3": m.get("density_kg_m3") or 0.0,
            "ortho": {"constants": m, "axes": axes(spec["direction_1"], spec["direction_2"])}}


def solid_stress(s: np.ndarray, at: np.ndarray, ax) -> dict:
    """节点应力（xx、yy、zz、xy、yz、zx）换到材料坐标：各分量的最大、最小与位置"""
    T = s[:, [0, 3, 5, 3, 1, 4, 5, 4, 2]].reshape(-1, 3, 3)
    Q = np.array(ax)
    L = np.einsum("ij,njk,lk->nil", Q, T, Q)
    out = {}
    for nm, i, j in (("s1", 0, 0), ("s2", 1, 1), ("s3", 2, 2), ("t12", 0, 1), ("t13", 0, 2), ("t23", 1, 2)):
        v = L[:, i, j]
        a, b = int(v.argmax()), int(v.argmin())
        out.update({f"{nm}_max_mpa": round(float(v[a]), 4), f"{nm}_max_at": [round(float(x), 3) for x in at[a]],
                    f"{nm}_min_mpa": round(float(v[b]), 4), f"{nm}_min_at": [round(float(x), 3) for x in at[b]]})
    return out


def solid_item() -> dict:
    return trust.item("各向异性强度", trust.UNKNOWN, "各向异性实体零件这一版只给材料方向的应力，不判强度：von Mises 和屈服强度的比较对它不成立",
                      "拿材料方向的应力和各方向的强度比；薄壁件请抽中面后用铺层")


# 二阶壳单元节点的平面坐标（四角、四边中点；三角形三角、三边中点）
AT_QUAD = np.array([(-1, -1), (1, -1), (1, 1), (-1, 1), (0, -1), (1, 0), (0, 1), (-1, 0)], float)
AT_TRI = np.array([(0, 0), (1, 0), (0, 1), (0.5, 0), (0.5, 0.5), (0, 0.5)], float)
# 结果文件里一层 = 一个 20 节点六面体 / 15 节点楔体：下、上两面的节点次序（对应壳单元的节点次序）
FACES_QUAD = ([0, 1, 2, 3, 8, 9, 10, 11], [4, 5, 6, 7, 16, 17, 18, 19])
FACES_TRI = ([0, 1, 2, 6, 7, 8], [3, 4, 5, 12, 13, 14])


def _shape_grad(quad: bool) -> np.ndarray:
    """二阶壳单元形函数对平面坐标的导数，在各节点上取值：[点, 节点, 2]"""
    out = []
    for x, y in AT_QUAD if quad else AT_TRI:
        if quad:
            d = [(a * (1 + b * y) * (2 * a * x + b * y) / 4, b * (1 + a * x) * (a * x + 2 * b * y) / 4) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            d += [(-x * (1 - y), -(1 - x * x) / 2), ((1 - y * y) / 2, -y * (1 + x)), (-x * (1 + y), (1 - x * x) / 2), (-(1 - y * y) / 2, -y * (1 - x))]
        else:
            z = 1 - x - y
            d = [(1 - 4 * z, 1 - 4 * z), (4 * x - 1, 0), (0, 4 * y - 1), (4 * (z - x), -4 * x), (4 * y, 4 * x), (-4 * y, 4 * (z - y))]
        out.append(d)
    return np.array(out, float)


def surface_rotation(elems: list[tuple[int, list[int]]], P: dict, U: dict) -> np.ndarray:
    """大变形后壳面在各节点处的刚体转动（极分解）：[单元, 点, 3, 3]"""
    g = _shape_grad(len(elems[0][1]) == 8)
    X = np.array([[P[n] for n in nd] for _e, nd in elems])
    x = X + np.array([[U[n] for n in nd] for _e, nd in elems])

    def base(Y):
        t = np.einsum("pnk,eni->epik", g, Y)
        n = np.cross(t[..., 0], t[..., 1])
        return np.concatenate([t, (n / np.linalg.norm(n, axis=-1, keepdims=True))[..., None]], axis=-1)

    F = base(x) @ np.linalg.inv(base(X))
    u, _s, vt = np.linalg.svd(F)
    return u @ vt


def frd_elements(frd) -> list[list[int]]:
    """结果文件的单元表：每个单元的节点号，按文件里的次序"""
    out, on = [], False
    with open(frd, errors="replace") as f:
        for line in f:
            if line.startswith("    3C"):
                on = True
                continue
            if not on:
                continue
            if line.startswith(" -3"):
                break
            if line.startswith(" -1"):
                out.append([])
            elif line.startswith(" -2"):
                b = line.rstrip("\n")[3:]
                out[-1] += [int(b[k:k + 10]) for k in range(0, len(b), 10) if b[k:k + 10].strip()]
    return out


def ply_stress(frd, stress: dict, PX: dict, elems: list, P: dict, zero: dict, plies: list[dict], U: dict | None = None) -> np.ndarray:
    """各层应力（材料坐标的 1、2、12）：[单元, 层, 下/上, 节点, 3]，单元次序同 elems。
    CalculiX 把每一层展开成单独的实体单元、单独的节点，应力是整体坐标的。不用 *EL PRINT 逐积分点打印：
    每个单元超过约 100 个积分点（S8R 12 层、S6 16 层）它就崩溃（12-25 实测）。
    U（大变形的中面位移）：纤维方向跟着壳面转过去再取分量——求解器自己的局部坐标不跟着转（实测转 30° 时纤维应力少报一半）"""
    quad, n = len(elems[0][1]) == 8, len(plies)
    bricks = frd_elements(frd)
    if len(bricks) != len(elems) * n:
        raise RuntimeError(f"求解失败：结果文件里各层的单元数不对（{len(bricks)} 个，应有 {len(elems) * n} 个）")
    grp, axs = element_axes(elems, P, zero)
    lo, up = FACES_QUAD if quad else FACES_TRI
    B = np.array(bricks).reshape(len(elems), n, -1)
    # 核对次序：每层下、上两面到中面的距离要等于铺层表给的位置
    z = np.cumsum([0.0] + [p["thickness_mm"] for p in plies]) - sum(p["thickness_mm"] for p in plies) / 2
    c0 = np.array([P[nd[0]] for _e, nd in elems])
    first = np.array([[[PX[int(b[0])], PX[int(b[up[0]])]] for b in el] for el in B[[0, -1]]])
    off = np.einsum("ekfi,ei->ekf", first - c0[[0, -1]][:, None, None], axs[grp[[0, -1]]][:, 2])
    if np.abs(off - np.stack([z[:-1], z[1:]], axis=-1)).max() > 0.05 * (z[-1] - z[0]) / n + 1e-4 * (z[-1] - z[0]):
        raise RuntimeError("求解失败：结果文件里各层的次序和铺层表对不上")
    ids = B[:, :, [lo, up]]                                                  # [单元, 层, 面, 点]
    uniq, inv = np.unique(ids, return_inverse=True)
    S = np.array([stress[int(k)][:6] for k in uniq])[inv.reshape(ids.shape)]            # xx、yy、zz、xy、yz、zx
    T = S[..., [0, 3, 5, 3, 1, 4, 5, 4, 2]].reshape(*S.shape[:-1], 3, 3)
    A = axs[grp]                                                             # [单元, 0° / 90° / 法向, 3]
    R = surface_rotation(elems, P, U) if U is not None else None
    out = np.empty((*S.shape[:-1], 3))
    for j, p in enumerate(plies):
        c, s = math.cos(math.radians(p["angle_deg"])), math.sin(math.radians(p["angle_deg"]))
        a, b = c * A[:, 0] + s * A[:, 1], -s * A[:, 0] + c * A[:, 1]
        k = ids.shape[-1]
        a, b = np.repeat(a[:, None], k, 1), np.repeat(b[:, None], k, 1)      # [单元, 点, 3]
        if R is not None:
            a, b = np.einsum("epij,epj->epi", R, a), np.einsum("epij,epj->epi", R, b)
        t = T[:, j]                                                          # [单元, 面, 点, 3, 3]
        out[:, j] = np.stack([np.einsum("epi,ezpij,epj->ezp", u, t, v) for u, v in ((a, a), (b, b), (a, b))], axis=-1)
    return out


def ply_table(eids, S, plies: list[dict], mats: dict, points: dict, criterion: str) -> dict:
    """各层应力与失效汇总：每层的应力范围、三个判据的储备系数与方式，再取全场最低"""
    rows, z = [], 0.0
    for k, p in enumerate(plies):
        s = S[:, k]                                             # [单元, 下/上, 点, 3]
        row = {"ply": k + 1, "material": p["material"], "angle_deg": p["angle_deg"], "thickness_mm": p["thickness_mm"],
               "z_bottom_mm": round(z, 6)}
        z += p["thickness_mm"]
        for i, nm in enumerate(("s1", "s2", "t12")):
            row[f"{nm}_max_mpa"], row[f"{nm}_min_mpa"] = round(float(s[..., i].max()), 4), round(float(s[..., i].min()), 4)
        st = mats[p["material"]].get("strength")
        if st:
            row["reserve"] = {}
            for c, (r, mode) in reserves(s[..., 0], s[..., 1], s[..., 2], st).items():
                j = np.unravel_index(int(np.argmin(r)), r.shape)
                v = float(r[j])
                row["reserve"][c] = {"value": round(v, 6) if math.isfinite(v) else None, "mode": str(mode[j]) if math.isfinite(v) else None,
                                     "face": ("bottom", "top")[j[1]], "at_mm": [round(float(x), 4) for x in points[int(eids[j[0]])][int(j[2])]]}
        rows.append(row)
    out = {"criterion": criterion, "rows": rows}
    full = all("reserve" in r for r in rows)
    if full:
        out["worst"] = {}
        for c in CRITERIA:
            hit = [r for r in rows if r["reserve"][c]["value"] is not None]
            if hit:
                w = min(hit, key=lambda r: r["reserve"][c]["value"])
                out["worst"][c] = {"ply": w["ply"], "angle_deg": w["angle_deg"], "material": w["material"], **w["reserve"][c]}
    out["s1_abs_max_mpa"] = max(max(abs(r["s1_max_mpa"]), abs(r["s1_min_mpa"])) for r in rows)
    return out


def failure_item(tab: dict, mats: dict) -> dict:
    """首层破坏核查。只有平均强度时，没坏也判“未知”"""
    name, c = "铺层失效", tab["criterion"]
    miss = sorted(m["name"] for m in mats.values() if not m.get("strength"))
    if miss:
        return trust.item(name, trust.UNKNOWN, f"材料 {'、'.join(miss)} 没有给强度，判不了会不会坏", "补上五个强度（Xt、Xc、Yt、Yc、S）和出处后重算")
    w = (tab.get("worst") or {}).get(c)
    if not w:
        return trust.item(name, trust.UNKNOWN, "各层几乎不受力，判不了", "检查载荷位置、方向和数值")
    basis = sorted({m["strength"]["basis"] for m in mats.values()})
    txt = (f"按 {CRITERION_ZH[c]}：第 {w['ply']} 层（{w['angle_deg']:g}°）{MODE_ZH[w['mode']]}最先发生，载荷还能放大到 {w['value']:.3g} 倍；"
           f"强度用{'、'.join(BASIS_ZH[b] for b in basis)}")
    kw = {"reserve_factor": w["value"], "ply": w["ply"], "mode": w["mode"], "strength_basis": basis}
    if w["value"] < 1:
        return trust.item(name, trust.FAIL, txt + "。这一层会先坏", "加厚、调整铺层角度或降低载荷", **kw)
    if "mean" in basis:
        return trust.item(name, trust.UNKNOWN, txt + "。平均值没有计入材料的离散，约一半试样达不到，不能用来下“够用”的结论",
                          "换 B 基值或规范最小值后重算", **kw)
    return trust.item(name, trust.PASS, txt, **kw)


LIMITS = ["铺层只判首层破坏：不算分层（层间开裂）、孔边和自由边的层间应力、冲击损伤，也不算第一层坏了以后还能承多少载",
          "各层应力不含固化降温留下的残余应力",
          "铺层壳的 von Mises 应力只用来画图，不能用来判强度"]

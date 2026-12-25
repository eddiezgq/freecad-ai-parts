"""壳单元与梁单元（ADR-0095）。纯计算：不联网、不调用 LLM；调用本机 CalculiX。

- 壳：STEP 是中面；gmsh 划二阶三角形 → CalculiX S6，`*SHELL SECTION` 给厚度。
- 梁：STEP 是轴线；gmsh 划二阶线段 → CalculiX B32R（减缩积分；管截面只认它），`*BEAM SECTION`（RECT / CIRC / PIPE）。
- 支承：固定 = 夹紧（1–6 自由度）；强制位移只约束写出的平动分量。作用在边（壳）、顶点（梁）上，也可在面上。
- 载荷一律化成节点力（`*CLOAD`），这样支承节点上加了多少载荷是知道的，反力平衡才核得准：
  力（顶点：均分到各顶点；边：二阶线段等效节点力 1/6、4/6、1/6；面：二阶三角形等效节点力，角点 0、边中点各 1/3）、
  压力（壳的面，正值沿面法向的反方向压——法向按 STEP 面的方向，与实体“压向表面”一致）、重力（质量 × 加速度，同样按等效节点力分）。
- 结果：CalculiX 把壳、梁展开成三维单元算，frd 里是展开后的节点（壳的上下表面、梁截面外缘）：最大位移、最大 von Mises 取其中最大。
- 可信度：三层整体加密（比值 1.6），最大位移、最大应力分别按 trust.convergence 判；反力平衡只核对力
  （壳、梁固定端的反力矩 CalculiX 不单独输出）；壳的单元形状质量（gamma），梁不适用。
"""

from __future__ import annotations

import math
import os
import shutil
import tempfile
import time

import numpy as np

from analysis.fea import composite as CP
from analysis.fea import solve as S
from analysis.fea import trust
from analysis.fea.geometry import _LOCK, _gmsh, load_step
from analysis.fea.solve import _ccx, read_frd_rf, von_mises

LEVELS, RATIO = 3, 1.6
FIELD_LINES_MAX = 2.5e6    # 壳大变形：场结果每个增量都写时的行数上限（约 300 MB）；超过就另跑一遍只写最后一次
LIMITS = ["壳、梁为线弹性、小变形；壳按中面计算，不计厚度方向的挤压；梁不计截面翘曲与局部屈曲",
          "梁的最大应力取自求解器展开截面上的点，比梁理论的外缘值偏低：矩形约 1 %、管约 3 %（对照题核实），校核时留出这个余量",
          "壳、梁的最大应力包含约束处（固定端弯矩最大是真实的，不避开）；尖角、点载荷处的应力可能随网格加密一直增大（奇异点），见网格收敛核查",
          "反力平衡只核对力：壳、梁固定端的反力矩求解器不单独输出"]


def _section(sec: dict) -> tuple[str, list[float], list[float] | None]:
    """→（CalculiX 截面名, 尺寸行, 局部 1 轴方向）"""
    if sec["shape"] == "rect":
        return "RECT", [float(sec["width_mm"]), float(sec["height_mm"])], [float(x) for x in sec["orientation"]]
    if sec["shape"] == "circle":
        # 实心圆按“壁厚 = 半径”的管截面算：CalculiX 2.21 的 CIRC 截面挠度对、应力低约 13 %（展开截面的取点问题），
        # PIPE(r, r) 挠度与应力都与梁理论相差 < 0.5 %（对照题核实，见 ADR-0095 施工记录）
        r = float(sec["diameter_mm"]) / 2
        return "PIPE", [r, r], None
    if sec["shape"] == "box":                                         # 箱形（ADR-0267）：a、b、四块壁厚
        t = float(sec["wall_mm"])
        return "BOX", [float(sec["width_mm"]), float(sec["height_mm"]), t, t, t, t], [float(x) for x in sec["orientation"]]
    ro = float(sec["outer_diameter_mm"]) / 2
    return "PIPE", [ro, float(sec["wall_mm"])], None


def section_props(sec: dict) -> dict:
    """截面面积与惯性矩（mm²、mm⁴）：A、I1（绕局部 1 轴）、I2（绕局部 2 轴）。对照题与重力合力用"""
    if sec["shape"] == "rect":
        b, h = float(sec["width_mm"]), float(sec["height_mm"])
        return {"area_mm2": b * h, "i1_mm4": b * h ** 3 / 12, "i2_mm4": h * b ** 3 / 12}
    if sec["shape"] == "circle":
        d = float(sec["diameter_mm"])
        return {"area_mm2": math.pi * d ** 2 / 4, "i1_mm4": math.pi * d ** 4 / 64, "i2_mm4": math.pi * d ** 4 / 64}
    if sec["shape"] == "box":
        from analysis.fea import frame
        c = frame.section(sec, 0.3)                                  # 面积、惯性矩与泊松比无关
        return {"area_mm2": c["A"], "i1_mm4": c["Iy"], "i2_mm4": c["Iz"]}
    do = float(sec["outer_diameter_mm"])
    di = do - 2 * float(sec["wall_mm"])
    i = math.pi * (do ** 4 - di ** 4) / 64
    return {"area_mm2": math.pi * (do ** 2 - di ** 2) / 4, "i1_mm4": i, "i2_mm4": i}


def _mesh(gmsh, kind: str, size: float, quad: bool = False):
    """quad：壳用 S8R（细则-F5 决定 6）——全四边形（Blossom 全四边形算法）、8 节点 serendipity"""
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.option.setNumber("Mesh.MeshSizeMin", size / 4)
    gmsh.option.setNumber("Mesh.ElementOrder", 2)
    gmsh.option.setNumber("Mesh.SecondOrderLinear", 0)
    if quad:                                              # Blossom；剩三角形就试全四边形算法（周期面上不支持），再试细分
        gmsh.option.setNumber("Mesh.RecombineAll", 1)
        gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1)
        try:                                              # 四条边的面用映射网格（结构化四边形，ANSYS 的 Face Meshing 同理）
            gmsh.model.mesh.setTransfiniteAutomatic()
        except Exception:                                 # noqa: BLE001, S110  没有能映射的面就照常自由划分
            pass
        for alg, sub in ((1, 0), (3, 0), (1, 1)):
            gmsh.model.mesh.clear()
            gmsh.option.setNumber("Mesh.RecombinationAlgorithm", alg)
            gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", sub)
            try:
                gmsh.model.mesh.generate(2)
            except Exception:                             # noqa: BLE001, S112  gmsh 对不支持的组合抛通用异常，换下一种
                continue
            if 9 not in [int(t) for t in gmsh.model.mesh.getElementTypes(2)]:
                break
    else:
        gmsh.model.mesh.generate(2 if kind == "shell" else 1)
    ntags, xyz, _ = gmsh.model.mesh.getNodes()
    P = {int(t): xyz[3 * i:3 * i + 3].astype(float) for i, t in enumerate(ntags)}
    dim, etype = (2, 16 if quad else 9) if kind == "shell" else (1, 8)
    elems = {}
    for _, tag in gmsh.model.getEntities(dim):
        ets, etags, enodes = gmsh.model.mesh.getElements(dim, tag)
        for et, eids, nodes in zip(ets, etags, enodes, strict=True):
            if et != etype:
                if quad and et == 9:
                    raise ValueError("S8R：面划不成全四边形，请改用 S6（不写 shell_element）")
                continue
            k = {9: 6, 16: 8, 8: 3}[et]
            elems[int(tag)] = [(int(e), [int(n) for n in nodes[k * j:k * j + k]]) for j, e in enumerate(eids)]
    if not elems:
        raise ValueError("没有划出网格：壳的 STEP 要有曲面、梁的 STEP 要有曲线")
    return P, elems


def _entity_nodes(gmsh, dim: int, tags: list[int]) -> set[int]:
    out: set[int] = set()
    for t in tags:
        nt, _, _ = gmsh.model.mesh.getNodes(dim, int(t), includeBoundary=True)
        out |= {int(n) for n in nt}
    return out


def _line_elems(gmsh, tag: int) -> list[list[int]]:
    ets, _, enodes = gmsh.model.mesh.getElements(1, int(tag))
    out = []
    for et, nodes in zip(ets, enodes, strict=True):
        if et == 8:
            out += [[int(n) for n in nodes[3 * j:3 * j + 3]] for j in range(len(nodes) // 3)]
    return out


def _distribute(total: np.ndarray, weights: dict[int, float]) -> dict[int, np.ndarray]:
    s = sum(weights.values())
    return {n: total * (w / s) for n, w in weights.items()} if s > 0 else {}


def _force_nodes(gmsh, P, elems, x: dict) -> dict[int, np.ndarray]:
    """力 → 节点力（合力 = vector_n）"""
    F = np.asarray(x["vector_n"], float)
    w: dict[int, float] = {}
    if x.get("vertices"):
        for n in _entity_nodes(gmsh, 0, x["vertices"]):
            w[n] = w.get(n, 0.0) + 1.0
    elif x.get("edges"):
        for t in x["edges"]:
            for a, b, m in _line_elems(gmsh, t):                     # gmsh 二阶线段：两端、中点
                L = float(np.linalg.norm(P[a] - P[m]) + np.linalg.norm(P[m] - P[b]))
                for n, f in ((a, 1 / 6), (m, 4 / 6), (b, 1 / 6)):
                    w[n] = w.get(n, 0.0) + f * L
    else:
        for t in x["faces"]:
            for _e, nd in elems.get(int(t), []):
                if len(nd) == 8:                                         # S8R：按形函数分（角点为负，F5）
                    for n, a in _quad_weights(P, nd).items():
                        w[n] = w.get(n, 0.0) + a
                    continue
                A = 0.5 * float(np.linalg.norm(np.cross(P[nd[1]] - P[nd[0]], P[nd[2]] - P[nd[0]])))
                for n in nd[3:]:
                    w[n] = w.get(n, 0.0) + A / 3
    if not w:
        raise ValueError("力作用的边、顶点或面上没有网格节点")
    return _distribute(F, w)


def _quad_weights(P, nd) -> dict[int, float]:
    """8 节点四边形的 ∫ N_i dA（3×3 高斯点，曲面上也对）"""
    out: dict[int, float] = {}
    for _k, N, _x, _n, wj in S.tri_points(np.array([nd]), P):
        for i, m in enumerate(nd):
            out[m] = out.get(m, 0.0) + float(N[i]) * wj
    return out


def _quad_pressure(P, nd, p) -> dict[int, np.ndarray]:
    """8 节点四边形上的压力 p（正值沿单元法向的反方向压）→ 节点力 −p ∫ N_i n dA"""
    out: dict[int, np.ndarray] = {}
    for _k, N, _x, n, wj in S.tri_points(np.array([nd]), P):
        for i, m in enumerate(nd):
            out[m] = out.get(m, np.zeros(3)) - p * float(N[i]) * wj * n
    return out


def _shell_symmetry(gmsh, P, elems, x) -> list[tuple[int, np.ndarray, np.ndarray]]:
    """壳的对称面（写在边上，细则-F5 决定 6）：对称面过这条边、垂直于壳面，法向 m = s × n（s 边的切向，n 壳的法向）。
    每个节点：垂直于对称面的位移 u·m = 0、沿边方向的转角 θ·s = 0；θ·m（在对称面内转）与绕壳法线的转角放开——
    把绕壳法线的转角也锁上会过刚（书第 15.6 节）。→ [(节点, m, s)]。
    CalculiX 壳节点转动自由度上的约束方程不起作用（施工查实，细则-F5 第七节），所以斜向的用节点局部坐标（*TRANSFORM）
    把 m、s 变成局部 1、2 轴，再锁局部 1 向位移、绕局部 2 轴转角"""
    ms, ss = {}, {}
    for t in x["edges"]:                                   # 边的切向、壳面的法向都按几何（不按网格）取：网格上取会偏半个单元的角度
        faces = [int(f) for f in gmsh.model.getAdjacencies(1, int(t))[0]]
        if not faces:
            raise ValueError("对称面的边不在壳上")
        nt, _xyz, _ = gmsh.model.mesh.getNodes(1, int(t), includeBoundary=True)
        for n in (int(v) for v in nt):
            _c, pu = gmsh.model.getClosestPoint(1, int(t), list(P[n]))
            s_ = np.asarray(gmsh.model.getDerivative(1, int(t), list(pu)), float)
            _c2, uv = gmsh.model.getClosestPoint(2, faces[0], list(P[n]))
            nn = np.asarray(gmsh.model.getNormal(faces[0], list(uv)), float)
            s_ /= np.linalg.norm(s_)
            m = np.cross(s_, nn / np.linalg.norm(nn))
            ss[n], ms[n] = s_, m / np.linalg.norm(m)
    if not ms:
        raise ValueError("对称面的边上没有网格节点")
    m0 = ms[next(iter(ms))]
    mm = sum((v if v @ m0 >= 0 else -v for v in ms.values()), np.zeros(3))
    mm /= np.linalg.norm(mm)
    if min(abs(float(v @ mm)) for v in ms.values()) < 0.999:
        raise ValueError("对称面的边不在同一个平面上（各处的对称面法向不一致）")
    return [(n, mm, ss[n]) for n in sorted(ms)]


def _settle_equations(sups, eqs):
    """约束方程与边界条件理顺：已被边界条件锁住的自由度从方程里去掉（它们是 0）；剩一项的改成边界条件（追加进 sups）；
    每个方程挑一个还没被别的方程占用的自由度当“被消去项”放第一个（CalculiX 要求被消去的自由度互不相同、也不在边界条件里）"""
    fixed = {(n, d) for nodes, dofs in sups for n in nodes for d, _v in dofs}
    out, dep = [], set()
    for terms in eqs:
        t = [x for x in terms if (x[0], x[1]) not in fixed]
        if not t:
            continue
        if len(t) == 1:
            sups.append(({t[0][0]}, [(t[0][1], 0.0)]))
            fixed.add((t[0][0], t[0][1]))
            continue
        t.sort(key=lambda x: -abs(x[2]))
        k = next((i for i, x in enumerate(t) if (x[0], x[1]) not in dep), None)
        if k is None:
            continue                                          # 和已有方程重复（两条对称边的公共角点）
        t.insert(0, t.pop(k))
        dep.add((t[0][0], t[0][1]))
        out.append(t)
    return out


def _bc_nodes(gmsh, x: dict) -> set[int]:
    if x.get("vertices"):
        return _entity_nodes(gmsh, 0, x["vertices"])
    if x.get("edges"):
        return _entity_nodes(gmsh, 1, x["edges"])
    return _entity_nodes(gmsh, 2, x["faces"])


def _write(path, kind, body, mat, P, elems, sups, forces, frequency, buckle=0, eqs=(), trans=(), nonlinear=None):
    """nonlinear：大变形（可带弹塑性）逐步加载，{"plastic": 曲线或 None, "max_increment": 0.05}；载荷、强制位移按时间 0～1 线性加"""
    lam = mat.get("laminate")
    allel = [(e, nd) for lst in elems.values() for e, nd in lst]
    with open(path, "w") as w:
        w.write("*NODE, NSET=NALL\n")
        w.writelines(f"{n},{p[0]:.10g},{p[1]:.10g},{p[2]:.10g}\n" for n, p in sorted(P.items()))
        if kind == "shell":
            w.write(f"*ELEMENT, TYPE={'S8R' if len(allel[0][1]) == 8 else 'S6'}, ELSET=EALL\n")
            w.writelines(f"{e},{','.join(map(str, nd))}\n" for e, nd in allel)
        else:
            w.write("*ELEMENT, TYPE=B32R, ELSET=EALL\n")                         # B32R：PIPE 截面只认它
            w.writelines(f"{e},{nd[0]},{nd[2]},{nd[1]}\n" for e, nd in allel)   # gmsh：两端、中点 → CalculiX：端、中、端
        if lam:                                               # 铺层（细则-F15 决定 2）
            w.write(CP.material_cards(lam["plies"], lam["mats"]))
        else:
            w.write("*MATERIAL, NAME=M\n*ELASTIC\n{:.9g},{:.9g}\n*DENSITY\n{:.9g}\n".format(
                mat["elastic_modulus_mpa"], mat["poisson_ratio"], mat["density_kg_m3"] * 1e-12))
            if nonlinear and nonlinear.get("plastic"):
                w.write("*PLASTIC\n" + "".join(f"{sg:.9g},{ep:.9g}\n" for sg, ep in nonlinear["plastic"]))
        if lam:
            w.write(CP.section_cards(lam["plies"], allel, P, lam["zero_direction"]))
        elif kind == "shell":
            w.write(f"*SHELL SECTION, ELSET=EALL, MATERIAL=M\n{float(body['thickness_mm']):.9g}\n")
        else:
            name, dims, ori = _section(body["section"])
            w.write(f"*BEAM SECTION, ELSET=EALL, MATERIAL=M, SECTION={name}\n" + ",".join(f"{d:.9g}" for d in dims) + "\n")
            w.write("{:.9g},{:.9g},{:.9g}\n".format(*(ori or _any_normal(P, allel))))
        sup_nodes = sorted({n for nodes, _ in sups for n in nodes} | {n for terms in eqs for n, _d, _c in terms})
        w.write("*NSET, NSET=NSUP\n" + "".join(f"{n},\n" for n in sup_nodes))
        w.writelines(f"*NSET, NSET=SY{n}\n{n}\n*TRANSFORM, NSET=SY{n}, TYPE=R\n" + ",".join(f"{v:.12g}" for v in (*m, *s_)) + "\n"
                     for n, m, s_ in trans)                   # 壳的斜向对称面：节点局部坐标（1 = m，2 = s）
        w.writelines(f"*EQUATION\n{len(terms)}\n" + ",".join(f"{n},{d},{c:.12g}" for n, d, c in terms) + "\n"
                     for terms in eqs)                        # 壳的对称面（细则-F5 决定 6）：Σ c·u = 0
        sv = f", SOLVER={S.SOLVER}"                           # 写明求解器：带 PaStiX 的 CalculiX 2.23 缺省用它，壳、梁展开后的方程它解不了
        head = f"*FREQUENCY{sv}\n{int(frequency)}\n" if frequency else f"*BUCKLE{sv}\n{int(buckle)}\n" if buckle else f"*STATIC{sv}\n"
        if nonlinear:
            dt = float(nonlinear.get("max_increment", 0.05))
            head = f"*STATIC{sv}\n{dt:.9g},1,{nonlinear.get('min_increment', 1e-5):.9g},{dt:.9g}\n"
            w.writelines(f"*NSET, NSET=NS{k}\n" + "".join(f"{n},\n" for n in sorted(nodes)) for k, (nodes, _d) in enumerate(sups, 1))
        w.write(("*STEP, NLGEOM, INC=1000\n" if nonlinear else "*STEP\n") + head)

        w.write("*BOUNDARY\n")
        for nodes, dofs in sups:
            for n in sorted(nodes):
                w.writelines(f"{n},{d},{d},{v:.9g}\n" for d, v in dofs)
        if not frequency:
            if forces:
                w.write("*CLOAD\n")
                for n, f in sorted(forces.items()):
                    for d in range(3):
                        if abs(f[d]) > 0:
                            w.write(f"{n},{d + 1},{f[d]:.9g}\n")
            if not buckle:
                w.write("*NODE PRINT, NSET=NSUP\nRF\n")
            if nonlinear or buckle:                           # 每个增量的中面位移、各支承的反力合力；屈曲时是各阶形状
                w.write("*NODE PRINT, NSET=NALL\nU\n")
            if nonlinear:
                w.writelines(f"*NODE PRINT, NSET=NS{k}, TOTALS=ONLY\nRF\n" for k in range(1, len(sups) + 1))
        if kind == "beam" and not frequency and not buckle:   # 梁轴线上的位移（梁节点，CalculiX 由展开截面算回）
            w.write("*NSET, NSET=NBEAM\n" + "".join(f"{n},\n" for n in sorted(P)) + "*NODE PRINT, NSET=NBEAM\nU\n")
        files = "all" if not nonlinear else nonlinear.get("files", "all")      # 大变形：场结果每个增量都写 / 只写最后一个 / 不写
        fq = ", FREQUENCY=100000" if files == "last" else ""
        w.write((f"*NODE FILE{fq}\nU\n*EL FILE{fq}\nS\n" if files else "") + "*END STEP\n")


def _any_normal(P, allel) -> list[float]:
    """圆、管截面也要给局部 1 轴：取与第一个单元轴线垂直的任一方向"""
    _e, nd = allel[0]
    t = P[nd[1]] - P[nd[0]]
    t = t / np.linalg.norm(t)
    a = np.array([0.0, 0.0, 1.0]) if abs(t[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    n = np.cross(t, a)
    return list(n / np.linalg.norm(n))


def _section_size(sec: dict) -> float:
    return max(float(sec.get(k, 0)) for k in ("width_mm", "height_mm", "diameter_mm", "outer_diameter_mm"))


def _read_rf(dat) -> dict[int, np.ndarray]:
    out, on = {}, False
    with open(dat, errors="replace") as f:
        for line in f:
            if "forces (fx,fy,fz)" in line:
                on, out = True, {}
                continue
            if on:
                p = line.split()
                if len(p) == 4 and p[0].isdigit():
                    out[int(p[0])] = np.array([float(v) for v in p[1:]])
                elif out and not p:
                    on = False
    return out


def _frd_nodes(frd) -> dict[int, np.ndarray]:
    P, on = {}, False
    with open(frd, errors="replace") as f:
        for line in f:
            if line.startswith("    2C"):
                on = True
                continue
            if on:
                if line.startswith(" -3"):
                    break
                if line.startswith(" -1"):
                    P[int(line[3:13])] = np.array([float(line[13 + 12 * i:25 + 12 * i]) for i in range(3)])
    return P


def solve_once(body: dict, mat: dict, supports: list, loads: list, ccx: str, size_mm: float, frequency: int = 0,
               keep_dir: str | None = None, time_limit: int | None = None, buckle: int = 0, nonlinear: dict | None = None,
               shape: dict | None = None, load_scale: float = 1.0) -> dict:
    """壳或梁算一次。返回统计。nonlinear：大变形逐步加载（细则-F15 决定 3、4）；shape：{节点: 位移}，加到网格上当初始缺陷；
    load_scale：全部载荷与强制位移的倍数"""
    kind = body["kind"]
    t0 = time.time()
    with _LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = _gmsh()
        gmsh.option.restoreDefaults()
        gmsh.option.setNumber("General.Terminal", 0)
        load_step(gmsh, body["step_path"], tmp, require_solid=False)
        P, elems = _mesh(gmsh, kind, size_mm, quad=kind == "shell" and body.get("shell_element") == "S8R")
        if kind == "beam":
            _check_orientation(body, P, elems)
        if shape is not None:
            if set(shape) != set(P):
                raise RuntimeError("求解失败：加缺陷的网格和屈曲的网格对不上")
            P = {n: p + shape[n] for n, p in P.items()}
        sups, eqs, trans = [], [], []
        for x in supports:
            nodes = _bc_nodes(gmsh, x)
            if not nodes:
                raise ValueError(f"支承 {x['type']} 作用的位置上没有网格节点")
            if x["type"] == "symmetry":
                for n, m, s_ in _shell_symmetry(gmsh, P, elems, x):
                    im, is_ = int(np.argmax(np.abs(m))), int(np.argmax(np.abs(s_)))
                    if abs(abs(m[im]) - 1) < 1e-4 and abs(abs(s_[is_]) - 1) < 1e-4:    # 和坐标轴平行：直接锁整体自由度
                        sups.append(({n}, [(im + 1, 0.0), (is_ + 4, 0.0)]))
                    else:
                        trans.append((n, m, s_))
                        sups.append(({n}, [(1, 0.0), (5, 0.0)]))             # 局部坐标：1 = m 向位移，5 = 绕 s 转
                continue
            if x["type"] == "fixed":
                dofs = [(d, 0.0) for d in range(1, 7)]
            else:
                dofs = [(i + 1, float(x[k]) * load_scale) for i, k in enumerate(("ux_mm", "uy_mm", "uz_mm")) if k in x]
            sups.append((nodes, dofs))
        eqs = _settle_equations(sups, eqs)
        tn = {n for n, _m, _s in trans}
        clash = sorted(n for nodes, _d in sups for n in nodes if n in tn and sum(n in nn for nn, _ in sups) > 1)
        if clash:
            raise ValueError("斜向的对称边和别的支承共用了节点（局部坐标下其他支承的方向会变）：请把它们分开")
        forces: dict[int, np.ndarray] = {}

        def add(n, f):
            forces[n] = forces.get(n, np.zeros(3)) + f

        for x in loads:
            if x["type"] == "force":
                for n, f in _force_nodes(gmsh, P, elems, x).items():
                    add(n, f)
            elif x["type"] == "pressure":                       # 等效节点力：二阶三角形角点 0、边中点各 1/3（正值沿单元法向的反方向压）
                for t in x["faces"]:
                    for _e, nd in elems.get(int(t), []):
                        if len(nd) == 8:
                            for n, f in _quad_pressure(P, nd, float(x["value_mpa"])).items():
                                add(n, f)
                            continue
                        av = np.cross(P[nd[1]] - P[nd[0]], P[nd[2]] - P[nd[0]]) / 2   # 面积 × 法向（按节点顺序 = 面的方向）
                        for n in nd[3:]:
                            add(n, -float(x["value_mpa"]) * av / 3)
            elif x["type"] == "gravity":                         # 质量 × 加速度，按二阶单元的等效节点力分
                acc = np.asarray(x["acceleration_m_s2"], float) * 1000.0      # m/s² → mm/s²
                rho = mat["density_kg_m3"] * 1e-12                           # t/mm³
                for lst in elems.values():
                    for _e, nd in lst:
                        if kind == "shell" and len(nd) == 8:
                            for n, a in _quad_weights(P, nd).items():
                                add(n, rho * float(body["thickness_mm"]) * a * acc)
                        elif kind == "shell":
                            m = rho * float(body["thickness_mm"]) * 0.5 * float(np.linalg.norm(
                                np.cross(P[nd[1]] - P[nd[0]], P[nd[2]] - P[nd[0]])))
                            for n in nd[3:]:
                                add(n, m * acc / 3)
                        else:
                            a_, b_, m_ = nd
                            L = float(np.linalg.norm(P[a_] - P[m_]) + np.linalg.norm(P[m_] - P[b_]))
                            m = rho * section_props(body["section"])["area_mm2"] * L
                            for n, f in ((a_, 1 / 6), (m_, 4 / 6), (b_, 1 / 6)):
                                add(n, m * f * acc)
        if load_scale != 1.0:
            forces = {n: f * load_scale for n, f in forces.items()}
        quality = None
        if kind == "shell":
            tags = [e for lst in elems.values() for e, _ in lst]
            if body.get("shell_element") == "S8R":                 # 四边形没有 gamma：用缩放雅可比
                sj = np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSJ"), float)
                quality = {"elements": len(tags), "element_kind": "quad", "min_sj_min": round(float(sj.min()), 4),
                           "inverted": int((sj <= 0).sum()), "sj_below_0_1": int((sj < 0.1).sum())}
            else:
                gam = np.asarray(gmsh.model.mesh.getElementQualities(tags, "gamma"), float)
                quality = {"elements": len(tags), "gamma_min": round(float(gam.min()), 4),
                           "gamma_below_0_1": int((gam < 0.1).sum()), "inverted": 0, "min_sj_min": 1.0}
        inp = os.path.join(tmp, "job.inp")
        again = None
        if nonlinear and nonlinear.get("files", "all") == "all":    # CalculiX 的输出频率全步共用：历程要每个增量写，场结果就也每个增量写
            n_ply = len(mat["laminate"]["plies"]) if mat.get("laminate") else 1
            lines = sum(len(v) for v in elems.values()) * n_ply * 24 / float(nonlinear.get("max_increment", 0.05))
            if lines > FIELD_LINES_MAX:
                again, nonlinear = {**nonlinear, "files": "last"}, {**nonlinear, "files": None}
        _write(inp, kind, body, mat, P, elems, sups, forces, frequency, buckle, eqs, trans, nonlinear)
        r = _ccx(ccx, tmp, S.TIME_LIMIT_S if time_limit is None else time_limit)
        frd, dat = os.path.join(tmp, "job.frd"), os.path.join(tmp, "job.dat")
        hist = _shell_history(dat, sups, forces) if nonlinear else None
        failed = r.returncode != 0 or not os.path.exists(frd) or "*ERROR" in r.stdout
        if hist and hist[-1]["load_fraction"] < 1 - 1e-9:          # 没加完：如实给到最后一个收敛的增量，不给应力
            if keep_dir:
                os.makedirs(keep_dir, exist_ok=True)
                shutil.copy(inp, os.path.join(keep_dir, "job.inp"))
            return {"completed": False, "load_fraction_reached": round(hist[-1]["load_fraction"], 6), "history": hist,
                    "u_max_mm": round(hist[-1]["u_max_mm"], 6), "nodes": len(P), "elements": sum(len(v) for v in elems.values()),
                    "mesh_size_mm": round(size_mm, 4), "mesh_quality": quality, "seconds": round(time.time() - t0, 1)}
        if failed:
            err = [x for x in (r.stdout + r.stderr).splitlines() if "ERROR" in x or "error" in x]
            raise RuntimeError("求解失败：" + ("；".join(err[-3:]) or (r.stdout + r.stderr)[-400:]))
        if keep_dir:
            os.makedirs(keep_dir, exist_ok=True)
            for name in ("job.inp", "job.frd", "job.dat"):
                shutil.copy(os.path.join(tmp, name), os.path.join(keep_dir, name))
        n_el = sum(len(v) for v in elems.values())
        if buckle:
            lf = S._read_buckling(dat)
            if not lf:
                raise RuntimeError("求解失败：没有读到屈曲系数")
            return {"load_factors": [round(f, 6) for f in lf], "_shapes": _mode_shapes(dat, len(lf)), "nodes": len(P), "elements": n_el, "mesh_size_mm": size_mm,
                    "mesh_quality": quality, "seconds": round(time.time() - t0, 1)}
        if frequency:
            from analysis.fea.modal import read_freqs

            fr = [hz for _k, hz in read_freqs(dat)]
            return {"freqs": [{"mode": i + 1, "hz": round(hz, 4), "rpm": round(hz * 60, 2)} for i, hz in enumerate(fr)],
                    "nodes": len(P), "elements": n_el, "mesh_size_mm": size_mm, "seconds": round(time.time() - t0, 1)}
        if nonlinear and not again and not nonlinear.get("files", "all"):       # 只要载荷—位移历程（压溃分析）
            return {"completed": True, "load_fraction_reached": 1.0, "history": hist, "u_max_mm": round(hist[-1]["u_max_mm"], 6), "nodes": len(P),
                    "elements": n_el, "mesh_size_mm": round(size_mm, 4), "mesh_quality": quality, "seconds": round(time.time() - t0, 1)}
        if again:
            _write(inp, kind, body, mat, P, elems, sups, forces, frequency, buckle, eqs, trans, again)
            r = _ccx(ccx, tmp, S.TIME_LIMIT_S if time_limit is None else time_limit)
            if r.returncode != 0 or "*ERROR" in r.stdout:
                raise RuntimeError("求解失败：为读场结果重算的一遍没有算完")
        disp, stress, _ = read_frd_rf(frd)
        PX = _frd_nodes(frd)
        un = {n: float(np.linalg.norm(v[:3])) for n, v in disp.items()}
        vm = {n: von_mises(s) for n, s in stress.items()}
        nu, nv = max(un, key=un.get), max(vm, key=vm.get)
        rf = _read_rf(dat)
        # CalculiX 的 RF 是节点上的全部外力（支承反力 + 加在这个节点上的载荷）：减去载荷才是支承反力
        R = sum((np.asarray(v) - forces.get(n, np.zeros(3)) for n, v in rf.items()), np.zeros(3))
        applied = sum(forces.values(), np.zeros(3))
        scale = max(float(np.linalg.norm(applied)), 1.0)
        bal = {"available": bool(rf), "applied_n": [round(float(v), 6) for v in applied],
               "reaction_n": [round(float(v), 6) for v in R], "force_error_ratio": float(np.linalg.norm(applied + R) / scale)}
        lam = mat.get("laminate")
        layers = _shell_layers(P, elems, PX, vm, float(body["thickness_mm"])) if kind == "shell" and not lam else None
        plies = None
        if lam:
            allel = [(e, nd) for lst in elems.values() for e, nd in lst]
            Um = None
            if nonlinear:
                Um = {int(x[0]): np.array(x[1:4]) for x in _blocks(dat, "displacements (vx,vy,vz) for set nall")[-1][2]}
            sp = CP.ply_stress(frd, stress, PX, allel, P, lam["zero_direction"], lam["plies"], Um)
            plies = CP.ply_table([e for e, _nd in allel], sp, lam["plies"], lam["mats"], {e: [P[n] for n in nd] for e, nd in allel}, lam["criterion"])
        beam = _beam_review(body, mat, P, elems, sups, forces, dat) if kind == "beam" else None
        return {**({"completed": True, "load_fraction_reached": 1.0, "history": hist} if hist else {}), **({"plies": plies} if plies else {}),
                **({"shell_layers": layers} if layers else {}), **({"beam": beam} if beam else {}),
                "u_max_mm": round(un[nu], 6), "u_max_at": [round(float(v), 4) for v in PX.get(nu, np.zeros(3))],
                "vm_max_mpa": round(vm[nv], 4), "vm_max_at": [round(float(v), 4) for v in PX.get(nv, np.zeros(3))],
                "nodes": len(P), "elements": n_el, "mesh_size_mm": round(size_mm, 4), "balance": bal, "mesh_quality": quality,
                "seconds": round(time.time() - t0, 1)}


def _blocks(dat, key: str) -> list[tuple[str, float, list[list[float]]]]:
    """.dat 里标题含 key 的各块：[(标题小写, 时间, 行)]"""
    out, on = [], False
    with open(dat, errors="replace") as f:
        for line in f:
            low = line.strip().lower()
            if low.startswith(key):
                try:
                    t = float(low.split()[-1])
                except ValueError:
                    t = 0.0
                out.append((low, t, []))
                on = True
                continue
            if on and low:
                try:
                    out[-1][2].append([float(x) for x in low.split()])
                except ValueError:
                    on = False
    return out


def _mode_shapes(dat, n: int) -> list[dict[int, np.ndarray]]:
    """屈曲各阶形状（中面节点位移，最大位移化成 1）。.dat 里第一块是参考载荷的静力解，取最后 n 块"""
    out = []
    for _h, _t, rows in _blocks(dat, "displacements (vx,vy,vz) for set nall")[-n:]:
        d = {int(x[0]): np.array(x[1:4]) for x in rows}
        m = max(float(np.linalg.norm(v)) for v in d.values()) or 1.0
        out.append({k: v / m for k, v in d.items()})
    return out


def _shell_history(dat, sups, forces) -> list[dict]:
    """大变形：每个收敛增量的载荷比例、中面最大位移、位移最大增速（每单位载荷比例）、各支承的反力合力"""
    if not os.path.exists(dat):
        return []
    U = [(t, np.array([x[1:4] for x in rows])) for _h, t, rows in _blocks(dat, "displacements (vx,vy,vz) for set nall") if rows]
    tot: dict[float, dict[int, list[float]]] = {}
    for h, t, rows in _blocks(dat, "total force (fx,fy,fz) for set ns"):
        name = h.split("for set")[1].split()[0]
        if name[2:].isdigit() and rows:
            tot.setdefault(round(t, 9), {})[int(name[2:]) - 1] = rows[0]
    out, t0, u0 = [], 0.0, None
    for t, u in U:
        d = u if u0 is None else u - u0
        rate = float(np.linalg.norm(d, axis=1).max()) / (t - t0) if t > t0 else 0.0
        row = {"load_fraction": round(t, 9), "u_max_mm": round(float(np.linalg.norm(u, axis=1).max()), 8), "u_rate_mm": rate, "supports": []}
        for k, (nodes, dofs) in enumerate(sups):
            v = np.asarray(tot.get(round(t, 9), {}).get(k, (0, 0, 0)), float)      # RF 含加在支承节点上的载荷，减去才是反力
            v = v - t * sum((forces[n] for n in nodes if n in forces), np.zeros(3))
            row["supports"].append({"force_n": [round(float(x), 4) for x in v],
                                    "displacement_mm": {("ux_mm", "uy_mm", "uz_mm")[d - 1]: round(val * t, 8) for d, val in dofs if d <= 3 and val}})
        out.append(row)
        t0, u0 = t, u
    return out


def load_peak(hist: list[dict]) -> dict | None:
    """按给定位移加载时的失稳顶点：驱动力（被推动的支承沿推动方向的反力）第一次掉头的地方。
    用顶点附近三个增量配抛物线，不受步长限制。没有掉头 → None"""
    pts = drive_curve(hist)
    for i in range(1, len(pts) - 1):
        a, b, c = pts[i - 1:i + 2]
        if b[1] > 0 and b[1] >= a[1] and b[1] - c[1] > 1e-4 * b[1]:
            q = np.polyfit([a[0], b[0], c[0]], [a[1], b[1], c[1]], 2)
            x = -q[1] / (2 * q[0]) if q[0] < 0 else b[0]
            x = min(max(x, a[0]), c[0])
            return {"force_n": round(float(np.polyval(q, x)), 4), "displacement_mm": round(float(x), 6)}
    return None


def drive_curve(hist: list[dict]) -> list[tuple[float, float]]:
    """给定位移加载：每个增量的（位移, 驱动力）；没有不为零的给定位移 → 空"""
    pts = []
    for h in hist:
        f = d = 0.0
        for s in h["supports"]:
            for k, v in s["displacement_mm"].items():
                i = ("ux_mm", "uy_mm", "uz_mm").index(k)
                f += s["force_n"][i] * (1 if v > 0 else -1)
                d = max(d, abs(v))
        pts.append((d, f))
    return pts if any(d for d, _f in pts) else []


def _shell_layers(P, elems, PX, vm, t) -> dict | None:
    """壳的上、中、下表面应力（细则-F5 决定 6）：CalculiX 把壳展开成三层节点（中面 ± t/2），按到中面的带符号距离分层。
    “上”是单元法向（节点次序右手定则）的正侧。中面的应力是薄膜应力，上下表面 = 薄膜 ± 弯曲"""
    from scipy.spatial import cKDTree

    acc: dict[int, np.ndarray] = {}
    for lst in elems.values():
        for _e, nd in lst:
            nv = np.cross(P[nd[1]] - P[nd[0]], P[nd[2]] - P[nd[0]])
            for n in nd:
                acc[n] = acc.get(n, np.zeros(3)) + nv
    ids = np.array(sorted(acc), np.int64)
    N = np.array([acc[int(n)] / (np.linalg.norm(acc[int(n)]) or 1.0) for n in ids])
    X = np.array([P[int(n)] for n in ids])
    tree = cKDTree(X)
    out = {"top": (-1.0, None), "mid": (-1.0, None), "bottom": (-1.0, None)}
    for n, v in vm.items():
        p = PX.get(n)
        if p is None:
            continue
        _d, js = tree.query(p, k=min(4, len(ids)))
        js = np.atleast_1d(js)
        r = p - X[js]
        off = np.einsum("ij,ij->i", r, N[js])
        tang = np.linalg.norm(r - off[:, None] * N[js], axis=1)
        k = int(np.argmin(tang))
        s = float(off[k])
        lay = "top" if s > t / 4 else "bottom" if s < -t / 4 else "mid"
        if v > out[lay][0]:
            out[lay] = (float(v), [round(float(x), 4) for x in p])
    if any(at is None for _v, at in out.values()):
        return None
    res = {f"vm_{k}_max_mpa": round(v, 4) for k, (v, _at) in out.items()}
    res.update({f"vm_{k}_max_at": at for k, (_v, at) in out.items()})
    res["max_surface"] = max(("top", "bottom", "mid"), key=lambda k: out[k][0])
    return res


ORI_MIN_DEG = 5.0          # 截面方向与梁轴线的夹角下限（线索 #10）
TORSION_RATIO = 0.5        # 矩形截面：扭转剪应力 > 弯曲正应力的一半算“以扭转为主”（线索 #52）
REVIEW_TOL = 0.01          # 独立 Timoshenko 复核与 CalculiX 轴线最大位移之差（线索 #8）


def _beam_ori(body, P, elems):
    allel = [(e, nd) for lst in elems.values() for e, nd in lst]
    _n, _d, ori = _section(body["section"])
    return ori or _any_normal(P, allel)


def _check_orientation(body, P, elems):
    """矩形、箱形截面的局部 1 轴与梁轴线夹角 < 5°：算前报错（线索 #10）"""
    if body["section"]["shape"] not in ("rect", "box"):
        return
    o = np.asarray(body["section"]["orientation"], float)
    o = o / np.linalg.norm(o)
    for lst in elems.values():
        for _e, (a, b, _m) in lst:
            t = P[b] - P[a]
            c = abs(float(np.dot(t, o))) / float(np.linalg.norm(t))
            if c > math.cos(math.radians(ORI_MIN_DEG)):
                raise ValueError(f"截面方向（orientation，宽度所沿的局部 1 轴）和梁轴线几乎平行（夹角 {math.degrees(math.acos(min(c, 1.0))):.1f}°）："
                                 "请改成和梁轴线垂直的方向，例如梁沿 x 时写 [0, 1, 0] 或 [0, 0, 1]")


def _read_axis_u(dat) -> dict[int, np.ndarray]:
    out, on = {}, False
    with open(dat, errors="replace") as f:
        for line in f:
            if "displacements (vx,vy,vz) for set NBEAM" in line:
                on, out = True, {}
                continue
            if on:
                p = line.split()
                if len(p) == 4 and p[0].isdigit():
                    out[int(p[0])] = np.array([float(v) for v in p[1:]])
                elif out and not p:
                    on = False
    return out


def _beam_review(body, mat, P, elems, sups, forces, dat) -> dict:
    """梁：CalculiX 的轴线位移 + 独立 Timoshenko 框架程序（frame.py）复核；截面内力、转角取自框架程序（细则-F5 决定 7、偏差 4）"""
    from analysis.fea import frame
    E, nu = float(mat["elastic_modulus_mpa"]), float(mat["poisson_ratio"])
    two = [[a, m] for lst in elems.values() for _e, (a, b, m) in lst] + [[m, b] for lst in elems.values() for _e, (a, b, m) in lst]
    fr = frame.solve(P, two, body["section"], E, nu, _beam_ori(body, P, elems), sups, forces)
    ax = _read_axis_u(dat)
    ucx = {n: float(np.linalg.norm(v)) for n, v in ax.items()}
    ufr = {n: float(np.linalg.norm(v[:3])) for n, v in fr["u"].items()}
    ncx = max(ucx, key=ucx.get) if ucx else None
    nfr = max(ufr, key=ufr.get)
    diff = abs(ucx[ncx] - ufr[nfr]) / max(ufr[nfr], 1e-30) if ncx is not None else None
    names = ("N", "Vy", "Vz", "T", "My", "Mz")
    peak = {k: (0.0, None) for k in names}
    diagram = []
    sec, s = body["section"], fr["section"]
    cy = cz = None
    if sec["shape"] in ("rect", "box"):
        cy, cz = float(sec["width_mm"]) / 2, float(sec["height_mm"]) / 2
    else:
        cy = cz = float(sec.get("diameter_mm") or sec.get("outer_diameter_mm")) / 2
    sig_b = tau_t = 0.0
    tors_at = None
    for a, b, _R3, f in fr["end_forces"]:
        for n, row in ((a, f[:6]), (b, f[6:])):
            for k, v in zip(names, row):
                if abs(v) > abs(peak[k][0]):
                    peak[k] = (float(v), [round(float(x), 4) for x in P[n]])
            sb = abs(row[4]) * cz / s["Iy"] + abs(row[5]) * cy / s["Iz"]
            if sec["shape"] == "rect":                      # Roark：τmax = T (3a + 1.8b) / (a² b²)，a ≥ b
                lo, hi = min(2 * cy, 2 * cz), max(2 * cy, 2 * cz)
                tt = abs(row[3]) * (3 * hi + 1.8 * lo) / (hi * hi * lo * lo)
            elif sec["shape"] == "box":                     # Bredt：τ = T / (2 A_m t)
                t = float(sec["wall_mm"])
                tt = abs(row[3]) / (2 * (2 * cy - t) * (2 * cz - t) * t)
            else:
                tt = abs(row[3]) * cy / s["J"]
            sig_b, tau_t = max(sig_b, sb), max(tau_t, tt)
            if sec["shape"] == "rect" and tt > TORSION_RATIO * sb and tt > 1e-9 * max(sb, 1.0) and tors_at is None:
                tors_at = [round(float(x), 4) for x in P[n]]    # 同一截面上扭转剪应力 > 弯曲正应力的一半
        diagram.append({"a_mm": [round(float(x), 4) for x in P[a]], "b_mm": [round(float(x), 4) for x in P[b]],
                        **{f"{k}_a": round(float(v), 4) for k, v in zip(names, f[:6])},
                        **{f"{k}_b": round(float(v), 4) for k, v in zip(names, f[6:])}})
    rot = max(float(np.linalg.norm(v[3:])) for v in fr["u"].values())
    return {"axis_u_max_mm": round(ucx[ncx], 6) if ncx is not None else None,
            "axis_u_max_at": [round(float(x), 4) for x in P[ncx]] if ncx is not None else None,
            "review_u_max_mm": round(ufr[nfr], 6), "review_diff_ratio": round(diff, 6) if diff is not None else None,
            "rotation_max_rad": round(rot, 8),
            "section_forces_max": {k: {"value": round(v, 4), "at_mm": at} for k, (v, at) in peak.items()},
            "bending_stress_max_mpa": round(sig_b, 4), "torsion_shear_max_mpa": round(tau_t, 4),
            "torsion_dominant": tors_at is not None, **({"torsion_dominant_at": tors_at} if tors_at else {}),
            "diagram": diagram, "torsion_constant_mm4": round(s["J"], 4)}


def beam_items(beam: dict) -> list[dict]:
    """梁的两项核查：独立 Timoshenko 复核（线索 #8）、矩形截面以扭转为主（线索 #52）"""
    out = []
    d = beam.get("review_diff_ratio")
    if d is None:
        out.append(trust.item("梁复核", trust.UNKNOWN, "没有读到 CalculiX 的轴线位移，独立梁程序没法对照", "检查结果文件，重算"))
    elif d <= REVIEW_TOL:
        out.append(trust.item("梁复核", trust.PASS, f"独立 Timoshenko 梁程序与 CalculiX 的轴线最大位移相差 {d:.2%}，截面内力取自独立程序",
                              review_diff_ratio=d))
    else:
        out.append(trust.item("梁复核", trust.UNKNOWN, f"独立 Timoshenko 梁程序与 CalculiX 的轴线最大位移相差 {d:.2%}（超过 1 %）："
                              "CalculiX 的梁单元收敛慢，多半是网格太粗；截面内力不可信", "把网格尺寸调小（每段梁至少十几个单元）后重算",
                              review_diff_ratio=d))
    if beam.get("torsion_dominant"):
        out.append(trust.item("矩形截面扭转", trust.UNKNOWN, "这根矩形截面梁以扭转为主：CalculiX 的 B32R 矩形截面扭转偏刚约 19 %，"
                              "扭转角和扭转剪应力偏小", "要准请改用实体单元（STEP 给实体、按实体算）"))
    return out


def run(study: dict, ccx: str, mats: dict, keep_dir: str | None = None) -> tuple[dict, list[str]]:
    """壳 / 梁算例：静力（带三层网格核查）与模态"""
    body = study["bodies"][0]
    mat = mats[body["id"]]
    checks = study.get("checks") or {}
    size0 = (study.get("mesh") or {}).get("size_mm")
    if not size0:
        size0 = _default_size(body)
    lam, lam_notes = None, []
    if body.get("layup"):
        mat, lam_notes = laminate_material(body["layup"], need_density=any(s["type"] == "modal" for s in study["steps"])
                                           or any(x["type"] == "gravity" for x in study.get("loads") or []))
        lam = mat["laminate"]
        body = {**body, "thickness_mm": lam["info"]["thickness_mm"]}
    steps, verdicts = [], []
    for st in study["steps"]:
        kd = os.path.join(keep_dir, st["id"]) if keep_dir else None
        if st["type"] == "modal":
            m = solve_once(body, mat, study["supports"], [], ccx, size0, frequency=int(st.get("n_modes", 6)), keep_dir=kd)
            steps.append({"id": st["id"], "type": "modal", **m})
            continue
        if st["type"] == "buckling":                                  # 壳的线性屈曲（细则-F5 决定 6）
            b = solve_once(body, mat, study["supports"], list(study.get("loads") or []), ccx, size0,
                           keep_dir=kd, buckle=int(st.get("n_modes", 3)))
            b.pop("_shapes", None)
            lf = b["load_factors"]
            items = [trust.mesh_quality(b["mesh_quality"]) if b["mesh_quality"] else
                     trust.item("网格质量", trust.PASS, "梁单元是线段，没有形状质量问题（不适用）"),
                     trust.item("网格收敛", trust.UNKNOWN, "屈曲系数没有做网格收敛核查", "用两种网格尺寸各算一次屈曲，比较屈曲系数")]
            steps.append({"id": st["id"], "type": "buckling", **b, "buckles_under_reference_load": bool(lf and min(lf) < 1),
                          "trust": {"verdict": trust.verdict(items), "items": items}})
            continue
        if st["type"] == "collapse":                                  # 带初始缺陷的压溃（细则-F15 决定 3）
            res, tr = _collapse(st, body, mat, study, ccx, size0, bool(checks.get("convergence", True)))
            verdicts.append(tr["verdict"])
            steps.append({"id": st["id"], "type": "collapse", **res, "trust": tr})
            continue
        loads = [x for x in study.get("loads") or []]
        levels = int(checks.get("levels", LEVELS)) if checks.get("convergence", True) else 1
        r = float(checks.get("refine_ratio", RATIO))
        nl = {"plastic": None} if st.get("large_deformation") else None
        runs = []
        for k in range(levels):
            runs.append(solve_once(body, mat, study["supports"], loads, ccx, size0 / r ** k, keep_dir=kd, nonlinear=nl))
            if not runs[-1].get("completed", True):
                break
        s = dict(runs[-1])
        if nl:
            pk = [load_peak(x["history"]) for x in runs]
            s["nonlinear"] = {"large_deformation": True, "completed": s.pop("completed"), "load_fraction_reached": s.pop("load_fraction_reached"),
                              "increments": len(s["history"]), "history": s.pop("history"), **({"peak": pk[-1]} if pk[-1] else {})}
        if nl and not s["nonlinear"]["completed"]:
            got = s["nonlinear"]["load_fraction_reached"]
            items = [trust.item("加载", trust.UNKNOWN,
                                f"只加到 {got:.1%} 就算不下去了：可能是结构失稳（载荷和位移一起往回走时，这个求解器走不过去），也可能是没有收敛；没有给应力",
                                "看载荷—位移曲线；要判断是不是失稳，用“压溃”分析步")]
            tr = {"verdict": trust.verdict(items), "items": items, "levels": []}
            verdicts.append(tr["verdict"])
            steps.append({"id": st["id"], "type": "static", **s, "trust": tr})
            continue
        items = [_balance_item(s["balance"], float(checks.get("balance_tolerance_ratio", 1e-3)))]
        if s["mesh_quality"]:
            items.append(trust.mesh_quality(s["mesh_quality"]))
        else:
            items.append(trust.item("网格质量", trust.PASS, "梁单元是线段，没有形状质量问题（不适用）"))
        if s.get("beam"):
            items += beam_items(s["beam"])
        if lam:
            items.append(CP.failure_item(s["plies"], lam["mats"]))
        if levels > 1:
            tol = float(checks.get("tolerance_ratio", 0.05))
            hs = [x["mesh_size_mm"] for x in runs]
            if lam:                                               # 铺层看失效指标（1 / 储备系数）；没给强度就看沿纤维应力
                c = lam["criterion"]
                full = all((x["plies"].get("worst") or {}).get(c) for x in runs)
                val = [1 / x["plies"]["worst"][c]["value"] if full else x["plies"]["s1_abs_max_mpa"] for x in runs]
                nm = "失效指标" if full else "沿纤维应力"
                items.append(_named(trust.convergence(val, r, tol, what=nm, hs=hs), f"网格收敛（{nm}）"))
            else:
                items.append(_named(trust.convergence([x["vm_max_mpa"] for x in runs], r, tol, hs=hs), "网格收敛（最大应力）"))
            if nl and s["nonlinear"].get("peak") and all(pk):
                items.append(_named(trust.convergence([x["force_n"] for x in pk], r, tol, what="顶点载荷", hs=hs), "网格收敛（顶点载荷）"))
            items.append(_named(trust.convergence([x["u_max_mm"] for x in runs], r, tol, what="最大位移", hs=hs), "网格收敛（最大位移）"))
            s["levels"] = [{"mesh_size_mm": x["mesh_size_mm"], "elements": x["elements"], "vm_max_mpa": x["vm_max_mpa"],
                            "u_max_mm": x["u_max_mm"]} for x in runs]
        else:
            items.append(trust.item("网格收敛", trust.UNKNOWN, "没有做网格收敛核查", "网格收敛核查取 3 层或更多后重算"))
        tr = {"verdict": trust.verdict(items), "items": items, "levels": s.pop("levels", [])}
        y = None if lam else mat.get("yield_strength_mpa")
        res = {"id": st["id"], "type": "static", **{k: v for k, v in s.items() if k != "balance"}, "balance": s["balance"],
               "trust": tr}
        if lam:                                                  # 铺层没有屈服强度：安全系数 = 首层破坏的储备系数
            w = (s["plies"].get("worst") or {}).get(lam["criterion"])
            res["safety_factor"] = w["value"] if w and tr["verdict"] == trust.PASS else None
            res["strength_kind"] = f"首层破坏（{CP.CRITERION_ZH[lam['criterion']]}）"
            if res["safety_factor"] is None:
                res["safety_factor_withheld"] = trust.withheld(tr["items"])
        if y and tr["verdict"] == trust.PASS:
            res.update(safety_factor=round(float(y) / s["vm_max_mpa"], 3), strength_mpa=y, strength_kind="屈服强度")
        elif y:
            res.update(safety_factor=None, strength_mpa=y, strength_kind="屈服强度",
                       safety_factor_withheld=trust.withheld(tr["items"]))
        verdicts.append(tr["verdict"])
        steps.append(res)
    data = {"study": study.get("name", ""), "element_kind": body["kind"], "steps": steps,
            "trust_verdict": trust.verdict([{"verdict": v} for v in verdicts]) if verdicts else None}
    if lam:
        data["laminate"] = {**lam["info"], "criterion": lam["criterion"], "notes": lam_notes,
                            "materials": {k: {x: m[x] for x in (*CP.ELASTIC, "name", "source", "strength", "applicability", "density_kg_m3") if x in m}
                                          for k, m in lam["mats"].items()}}
    lim = list(LIMITS)
    if any(s["type"] == "collapse" for s in steps):
        from analysis.fea import collapse

        lim += collapse.LIMITS
    if any(s.get("nonlinear") for s in steps):
        lim[0] = lim[0].replace("线弹性、小变形", "线弹性；勾了大变形的分析步按大变形算，其余按小变形")
    if any(s.get("nonlinear") or s["type"] == "collapse" for s in steps) and any(x["type"] == "pressure" for x in study.get("loads") or []):
        lim.append("大变形时压力的方向按变形前的壳面定，不跟着壳面转")
    return data, lim + ([*CP.LIMITS, *lam_notes] if lam else [])


def _collapse(st: dict, body: dict, mat: dict, study: dict, ccx: str, size0: float, convergence: bool) -> tuple[dict, dict]:
    from analysis.fea import collapse
    from analysis.fea.study import _plastic

    loads, lam = list(study.get("loads") or []), mat.get("laminate")
    pl = None if lam else _plastic(body, mat)

    def buckle(refine):
        b = solve_once(body, mat, study["supports"], loads, ccx, size0 * refine, buckle=5)
        return {**b, "shapes": b.pop("_shapes")}

    def nonlinear(shape, amp, top, refine):
        r = solve_once(body, mat, study["supports"], loads, ccx, size0 * refine, load_scale=top, shape={n: amp * v for n, v in shape.items()},
                       nonlinear={"plastic": pl, "files": None, "max_increment": collapse.MAX_INC, "min_increment": collapse.MIN_INC})
        h = r["history"]
        return {"rows": [(x["load_fraction"] * top, x["u_rate_mm"] / top) for x in h], "u": [x["u_max_mm"] for x in h],
                "completed": r["completed"], "seconds": r["seconds"], "nodes": r["nodes"]}

    cyl = collapse.axial_cylinder(body, loads)
    return collapse.run(st, buckle, nonlinear, convergence=convergence, cylinder=cyl, thickness_mm=float(body["thickness_mm"]),
                        composite=bool(lam))


def laminate_material(layup: dict, need_density: bool = False) -> tuple[dict, list[str]]:
    """铺层 → 求解用的材料表（带 laminate）和说明。常数不成立、缺密度时拒绝"""
    from analysis.common.materials import MissingData

    plies = CP.expand(layup)
    mats, notes = {}, []
    for k in sorted({p["material"] for p in plies}):
        m, n = CP.fill(CP.resolve(layup["materials"][k]))
        CP.check(m)
        mats[k] = m
        notes += n
        st = m.get("strength")
        if st and "s23_mpa" not in st:
            notes.append(f"材料 {m['name']} 没有给横向剪切强度，Hashin 横向受压按 Yc/2 = {st['yc_mpa'] / 2:g} MPa 算")
        if st and st.get("estimated"):
            notes.append(f"材料 {m['name']} 的这几项强度在报告里标明只是估计：{'、'.join(st['estimated'])}")
        if m.get("applicability"):
            notes.append(f"材料 {m['name']} 的适用条件：{m['applicability']}")
    info = CP.laminate(plies, mats)
    if info["coupled"]:
        notes.append("铺层上下不对称：拉伸会带出弯曲，固化降温后零件会翘")
    rho = info.pop("density_kg_m3")
    if rho:
        info["density_kg_m3"] = round(rho, 6)
    elif need_density:
        raise MissingData("铺层材料没有给密度，不能做模态、加自重")
    return {"density_kg_m3": rho, "laminate": {"plies": plies, "mats": mats, "zero_direction": layup["zero_direction"],
                                               "criterion": layup.get("criterion", "hashin"), "info": info}}, notes


def _named(it: dict, name: str) -> dict:
    return {**it, "name": name}


def _balance_item(b: dict, tol: float) -> dict:
    if not b.get("available"):
        return trust.item("反力平衡", trust.UNKNOWN, "没有读到支承反力", "检查支承是否加上、结果文件是否完整，再算一次")
    ok = b["force_error_ratio"] <= tol
    return trust.item("反力平衡", trust.PASS if ok else trust.FAIL,
                      "外载合力与支承反力相抵（只核对力）" if ok else "外载与支承反力不平衡：模型或求解有问题，结果不能用",
                      "检查载荷是否都落在零件上、支承是否齐全、各实体是否连上，改好后重算",
                      force_error_ratio=b["force_error_ratio"], tolerance_ratio=tol)


def _default_size(body: dict) -> float:
    """缺省网格尺寸：包围盒对角线 / 20（壳）或 / 40（梁）"""
    from analysis.fea.geometry import faces

    bb = faces(body["step_path"])[1]["bbox_mm"]
    diag = math.dist(bb[:3], bb[3:])
    return diag / (20 if body["kind"] == "shell" else 40)

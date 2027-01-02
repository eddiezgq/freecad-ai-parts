"""有限元求解：Gmsh 二阶四面体网格 → CalculiX 线性静力 → 节点应力、位移、表面结果（搬自问渠数字工厂第 11 轮，ADR-0056）。

载荷（单位：mm、N、MPa、N·mm）：
  {"type": "fixed", "faces": [3]}
  {"type": "cyl_support", "faces": [5], "axis": {"origin": [...], "dir": [...]}, "dofs": ["radial", "axial"], "band_mm": 1}
  {"type": "force", "faces": [2], "vector_n": [0, -100, 0]}        面上总力，均匀分布
  {"type": "pressure", "faces": [4], "value_mpa": 1.0}             正值压向表面
  {"type": "torque", "faces": [9], "value_nmm": 3.5e5, "axis": {...}}  按 r 线性分布的切向力
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import types
from pathlib import Path

import numpy as np

from analysis.common import materials
from analysis.common.solvers import ccx_version
from analysis.fea import bolts as BT
from analysis.fea import composite as CP
from analysis.fea import contact_diag as CD
from analysis.fea import crack as CK
from analysis.fea import direct as DT
from analysis.fea import drop as DP
from analysis.fea import errest
from analysis.fea import hyper as HY
from analysis.fea import links as LK
from analysis.fea import remote as RP
from analysis.fea.geometry import _LOCK, _gmsh, load_step
from analysis.fea.topology import smooth as SM

MAX_ELEMENTS = None    # 细则-F3 第二节第 2 条：不再硬卡单元数，由内存估计把关；免费版的 20 万单元另由 fem_flow 按版本加（ADR-0096）
TIME_LIMIT_S = 1800    # 没有人在旁边确认的计算（AI 起草后直接算、脚本、批量）的每次求解时限；界面里人确认过估计的传 0 = 不限


class TooBig(ValueError):
    pass


class Cancelled(Exception):
    """用户点了“停止”。不继承 RuntimeError / ValueError：流程里按“求解失败”处理的地方不会把它吞掉"""


CANCEL = threading.Event()     # 界面的“停止”按钮置位；每次计算开始前清掉
_progress = None               # 界面给的回调 fn(text, seconds)：在算哪一部分、这次求解已用几秒（None = 刚开始这一部分）


def set_progress(fn) -> None:
    """界面设进度回调 fn(text, seconds)（None 取消）。回调在计算线程里调，界面自己转回界面线程；text 是可翻译的整句"""
    global _progress
    _progress = fn


def progress(text: str, seconds: float | None = None) -> None:
    if _progress:
        try:
            _progress(text, seconds)
        except Exception:  # noqa: BLE001, S110 — 进度显示出错不影响计算
            pass


_stage = threading.local()
_interactive = threading.local()


class interactive:
    """界面里人确认过估计、能随时点“停止”的计算：这个线程里的求解不设时限（细则-F3 第二节第 2 条）"""

    def __enter__(self):
        _interactive.on = True
        CANCEL.clear()
        return self

    def __exit__(self, *exc):
        _interactive.on = False
        stage(None)
        return False


def stage(text: str | None) -> None:
    """当前在算哪一部分（如“网格收敛第 2/3 层”）：进度里和已用时间一起报"""
    _stage.text = text
    if text:
        progress(text)


def ccx_env(env=None) -> dict:
    """CalculiX 子进程的环境：缺省单线程，BLAS 也单线程。

    issue #543（2026-11-17 查清）：CalculiX 按机器核数开多线程时，4 核的 Linux CI 上同一算例连算两遍结果不同，
    屈曲载荷能差十倍、模态与静力也会偏；只把 BLAS 设成单线程不够，CalculiX 自己单线程后全部测试稳定通过。
    结果可复现比快重要，所以缺省单线程；确认过自己机器上多线程可靠的，可用环境变量 FAP_CCX_THREADS 另指定。"""
    env = dict(os.environ if env is None else env)
    env["OMP_NUM_THREADS"] = env.get("FAP_CCX_THREADS", "1")
    for k in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "GOTO_NUM_THREADS"):
        env[k] = "1"
    return env


class SlowIterative(Exception):
    """迭代法超过预算（试算外推的 3 倍）还没算完：多半是方程病态、迭代收敛很慢"""


def _ccx(ccx, tmp, limit, budget=None, hard=None, watch=None):
    """跑 CalculiX：limit 秒（0 或 None = 不限）；边算边看“停止”、报已用时间。输出写到 tmp/ccx.out（迭代法每步一行，
    用管道会塞满）。返回 CompletedProcess（stdout 是合并的输出，stderr 为空）。
    watch(已用秒数)：完全法瞬态每秒调一次，返回 False 就停；这时、以及点了“停止”时不抛错，返回的 stopped 为真，已写出的时刻照样能读"""
    stopped = False
    out_path = os.path.join(tmp, "ccx.out")
    t0 = time.monotonic()
    last = t0
    peak = 0.0
    with open(out_path, "w", encoding="utf-8", errors="replace") as out:
        p = subprocess.Popen([ccx, "-i", "job"], cwd=tmp, stdout=out, stderr=subprocess.STDOUT, env=ccx_env())
        while True:
            try:
                rc = p.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                pass
            peak = max(peak, _peak_mb(p) or 0.0)
            now = time.monotonic()
            if watch and (CANCEL.is_set() or (now - last >= 1.0 and not watch(now - t0))):
                p.kill()
                rc = p.wait()
                CANCEL.clear()
                stopped = True
                break
            if CANCEL.is_set() and not watch:
                p.kill()
                p.wait()
                raise Cancelled("已停止，没有留下结果")
            if budget and now - t0 > budget:
                p.kill()
                p.wait()
                raise SlowIterative(f"{now - t0:.0f}")
            if hard and now - t0 > hard:
                p.kill()
                p.wait()
                raise TooBig(f"附加的加密重算超过 {hard:.0f} 秒，没有算完")
            if limit and not getattr(_interactive, "on", False) and now - t0 > limit:
                p.kill()
                p.wait()
                raise TooBig(f"计算超过 {limit} 秒：请把网格尺寸调大")
            if now - last >= 1.0:
                last = now
                progress(getattr(_stage, "text", None) or "求解", now - t0)
    with open(out_path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    r = subprocess.CompletedProcess([ccx, "-i", "job"], rc, stdout=text, stderr="")
    r.seconds = time.monotonic() - t0          # 求解耗时与内存峰值（试算外推用，细则-F3 第二节第 3 条）
    r.peak_mb = peak or None
    r.stopped = stopped
    return r


def _peak_mb(p) -> float | None:
    """求解器进程到现在的内存峰值（MB），操作系统记的：Linux 读 /proc/<pid>/status 的 VmHWM；Windows 取 PeakWorkingSetSize
    （有 psutil 用它，没有用 ctypes 调 K32GetProcessMemoryInfo）。量不到返回 None"""
    try:
        if os.name == "posix" and os.path.exists(f"/proc/{p.pid}/status"):
            with open(f"/proc/{p.pid}/status") as f:
                for line in f:
                    if line.startswith("VmHWM:"):
                        return int(line.split()[1]) / 1024
            return None
        if os.name == "nt":
            try:
                import psutil

                return psutil.Process(p.pid).memory_info().peak_wset / 2 ** 20
            except ImportError:
                import ctypes
                from ctypes import wintypes

                class PMC(ctypes.Structure):
                    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

                c = PMC()
                c.cb = ctypes.sizeof(PMC)
                if ctypes.windll.kernel32.K32GetProcessMemoryInfo(wintypes.HANDLE(int(p._handle)), ctypes.byref(c), c.cb):
                    return c.PeakWorkingSetSize / 2 ** 20
    except Exception:  # noqa: BLE001, S110 — 进程刚退出等：量不到就不报
        pass
    return None


# 二阶四面体边中点顺序：gmsh（类型 11）01,12,20,03,23,13；CalculiX C3D10 01,12,20,03,13,23 —— 最后两个对调
GMSH2CCX_TET10 = [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]


def _smallest_face(gmsh, size_mm):
    """面网格里中位边长最小的面 →（中位边长, 面号）；比全局尺寸的一半还大就不算小特征，返回 None"""
    ntags, xyz, _ = gmsh.model.mesh.getNodes()
    pos = dict(zip(np.asarray(ntags, np.int64).tolist(), np.asarray(xyz, float).reshape(-1, 3)))
    best = None
    for _, f in gmsh.model.getEntities(2):
        types, _g, en = gmsh.model.mesh.getElements(2, f)
        if not len(types):
            continue
        nn = gmsh.model.mesh.getElementProperties(int(types[0]))[3]
        tri = np.asarray(en[0], np.int64).reshape(-1, nn)[:, :3]
        if not len(tri):
            continue
        P = np.array([[pos[int(n)] for n in t] for t in tri])
        hm = float(np.median(np.linalg.norm(P[:, 1] - P[:, 0], axis=1)))
        if best is None or hm < best[0]:
            best = (hm, f)
    if best is None or best[0] > 0.5 * size_mm:
        return None
    return best


def _smallest_face_hint(gmsh, size_mm) -> str:
    """网格超限时点名把局部尺寸压得最小的那个面（小圆角、小孔，按曲率加密造成；ADR-0249，线索 #33）"""
    best = _smallest_face(gmsh, size_mm)
    if best is None:
        return ""
    h, f = best
    return (f"。局部尺寸最小的是面 {f}（{gmsh.model.getType(2, f)}，约 {h:.3g} mm，全局尺寸 {size_mm:.3g} mm）："
            "多半是小圆角、小孔按曲率加密造成的——可以去掉这个特征、只看远处的应力，或把网格尺寸调大")


TET10_EDGES = ((0, 1, 4), (1, 2, 5), (2, 0, 6), (0, 3, 7), (2, 3, 8), (1, 3, 9))   # gmsh 二阶四面体：（角点, 角点, 边中点）
SJ_BAD = 0.1
WALL_ASK_EACH = 2000                                    # 量壁厚时点数不超过它就逐点问“在不在零件里”
WALL_RATIO = 3.0                                        # 单元尺寸 ≤ 3 × 局部壁厚（线索 #15；薄壁管实测 4 倍还不翻、6 倍开始翻）
BAD_LIST_MAX = 20                                       # 报告里最多列这么多个位置


def _straighten_bad(gmsh, rounds=4) -> bool:
    """升二阶后缩放雅可比 < 0.1 的单元：把它的 6 条边改直（边中点放回两角点的中点；相邻单元共用这条边，一起变，网格仍协调），
    其余单元保持曲边。改完再查，最多几轮。都好了返回 True，改直了哪些单元记进属性（quality() 报出个数和位置）；
    改了还有坏的（或单元本身就是平的、改直也没用）返回 False，由调用方整体退回直边"""
    et, etg, en = gmsh.model.mesh.getElements(3)
    if 11 not in list(et):
        return True
    k = list(et).index(11)
    etags = np.asarray(etg[k], np.int64)
    conn = np.asarray(en[k], np.int64).reshape(-1, 10)
    done: set[int] = set()
    for _ in range(rounds):
        sj = np.asarray(gmsh.model.mesh.getElementQualities(etags.tolist(), "minSJ"), float)
        bad = np.nonzero(sj < SJ_BAD)[0]
        if not len(bad):
            break
        if all(int(i) in done for i in bad):                # 已经改直还是坏：曲边不是原因
            return False
        nt, xyz, _ = gmsh.model.mesh.getNodes()
        pos = dict(zip(np.asarray(nt, np.int64).tolist(), np.asarray(xyz, float).reshape(-1, 3)))
        moved = {}
        for i in bad:
            done.add(int(i))
            c = conn[i]
            for a, b, m in TET10_EDGES:
                moved[int(c[m])] = 0.5 * (pos[int(c[a])] + pos[int(c[b])])
        for n, x in moved.items():
            gmsh.model.mesh.setNode(n, x.tolist(), [])
    else:
        sj = np.asarray(gmsh.model.mesh.getElementQualities(etags.tolist(), "minSJ"), float)
        if (sj < SJ_BAD).any():
            return False
    if done:
        gmsh.model.setAttribute("fap_straightened", [str(int(etags[i])) for i in sorted(done)])
    return True


class no_walls:
    """这一段里划网格不量壁厚（粗筛、面特别多的零件用：几千个小平面时光判“点在不在零件里”就要半小时以上）。薄壁不再自动加密，要靠几档网格比"""
    on = False

    def __enter__(self):
        no_walls.on = True

    def __exit__(self, *_):
        no_walls.on = False


_WALLS: dict = {}                                         # 最近一次量壁厚的结果：夹具接触迭代每轮用同一套网格，判“中点在不在零件里”占大半时间，不重复判


def _outward(gmsh, tri, owner, C, nrm, ln, vol: int, h: float) -> dict[int, int]:
    """每个面的网格法向朝外（1）还是朝里（−1）。面网格封闭、相邻三角形走向一致时，一整片只要问一次；不一致就返回空的，由调用处逐面问"""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    m = int(tri.max()) + 1
    a, b = tri[:, [0, 1, 2]].ravel(), tri[:, [1, 2, 0]].ravel()
    t = np.repeat(np.arange(len(tri)), 3)
    to, back = a * m + b, b * m + a
    i, j = np.argsort(to), np.argsort(back)
    if (np.diff(to[i]) == 0).any() or not np.array_equal(to[i], back[j]):      # 每条棱要正好被相邻两个三角形各走一次、方向相反
        return {}
    n, piece = connected_components(coo_matrix((np.ones(len(t)), (t[i], t[j])), (len(tri), len(tri))), directed=False)
    out: dict[int, int] = {}
    for p in range(n):
        on = np.nonzero(piece == p)[0]
        k = on[int(np.argmax(ln[on]))]
        for e in (1e-3, 1e-2, 5e-2, 0.2):                          # 曲面上三角形形心不在面上，离得太近时两边都在（或都不在）零件里：走远一点再问
            ins = [bool(gmsh.model.isInside(3, vol, (C[k] + s * e * h * nrm[k]).tolist())) for s in (1.0, -1.0)]
            if ins[0] != ins[1]:
                break
        else:
            return {}
        out.update(dict.fromkeys(owner[on].tolist(), -1 if ins[0] else 1))
    return out


def _wall_thickness(gmsh, h: float, skip=()) -> list[tuple[list[float], float]]:
    """按壁厚定尺寸（线索 #15，细则-F5 决定 2）：每个面三角形从形心沿法向（两个方向）打射线，打到对面、法向大致平行、
    中点在零件里面的三角形，距离就是这里的壁厚。只收壁厚 < h / WALL_RATIO 的点 → [(位置, 壁厚)]"""
    from scipy.spatial import cKDTree
    nt, xyz, _ = gmsh.model.mesh.getNodes()
    pos = dict(zip(np.asarray(nt, np.int64).tolist(), np.asarray(xyz, float).reshape(-1, 3)))
    tri, owner = [], []
    for f in (t for _, t in gmsh.model.getEntities(2) if t not in skip):       # skip：裂纹面不是零件的表面
        et, _g, en = gmsh.model.mesh.getElements(2, f)
        for t, n in zip(et, en):
            if t == 2:
                tri.extend(np.asarray(n, np.int64).reshape(-1, 3).tolist())
                owner += [f] * (len(tri) - len(owner))
    if not tri:
        return []
    T = np.array([[pos[a], pos[b], pos[c]] for a, b, c in tri], float)          # (m, 3, 3)
    e1, e2 = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
    nrm = np.cross(e1, e2)
    ln = np.linalg.norm(nrm, axis=1)
    keep = ln > 0
    T, e1, e2, nrm, ln = T[keep], e1[keep], e2[keep], nrm[keep], ln[keep]
    owner, solid_tri = np.asarray(owner, np.int64)[keep], keep
    nrm = nrm / ln[:, None]
    C = T.mean(axis=1)
    rad = np.max(np.linalg.norm(T - C[:, None, :], axis=2), axis=1)   # 每个三角形的外接半径（到形心的最大距离）
    eps = 1e-6 * h
    best = np.full(len(C), np.inf)
    side = np.zeros(len(C))
    # 打中三角形 j 的点离 C[i] 不超过 h/3，所以 j 的形心离 C[i] 不超过 h/3 + R_j。按 R_j 分组各建一棵树，大三角形少、搜得远，
    # 小三角形多、搜得近——加密球里成千上万个小三角形时点对数不会爆
    grp = np.floor(np.log2(np.maximum(rad, 1e-12) / h)).astype(int)
    groups = [(np.nonzero(grp == g)[0], float(rad[grp == g].max())) for g in np.unique(grp)]
    trees = [(ix, cKDTree(C[ix]), r) for ix, r in groups]
    for c0 in range(0, len(C), 2000):                             # 分块
        idx = np.arange(c0, min(c0 + 2000, len(C)))
        Is, Js = [], []
        for ix, tr, r in trees:
            nb = tr.query_ball_point(C[idx], h / WALL_RATIO + r)
            Is.append(np.repeat(idx, [len(x) for x in nb]))
            Js.append(ix[np.fromiter((j for x in nb for j in x), np.int64, count=sum(len(x) for x in nb))])
        I, J = np.concatenate(Is), np.concatenate(Js)
        keep = (I != J) & (np.abs(np.einsum("ij,ij->i", nrm[I], nrm[J])) > 0.7)
        I, J = I[keep], J[keep]
        for sgn in (1.0, -1.0):                                   # Möller–Trumbore，射线 C[i] + s·d，d = ±n_i
            d = sgn * nrm[I]
            p = np.cross(d, e2[J])
            det = np.einsum("ij,ij->i", e1[J], p)
            ok = np.abs(det) > 1e-14
            inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
            tv = C[I] - T[J, 0]
            u = np.einsum("ij,ij->i", tv, p) * inv
            q = np.cross(tv, e1[J])
            v = np.einsum("ij,ij->i", q, d) * inv
            sd = np.einsum("ij,ij->i", e2[J], q) * inv
            hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (sd > eps) & (sd < h / WALL_RATIO)
            cur = np.full(len(C), np.inf)
            np.minimum.at(cur, I[hit], sd[hit])
            better = cur < best
            best[better], side[better] = cur[better], sgn
    vols = [v_ for _, v_ in gmsh.model.getEntities(3)]
    key = hashlib.sha256(b"".join(a.tobytes() for a in (T, best, side)) + repr((h, vols, tuple(skip))).encode()).hexdigest()
    if key in _WALLS:
        return list(_WALLS[key])
    out = []
    hits = np.nonzero(np.isfinite(best))[0]
    outward: dict[int, int] = {}
    faces = np.unique(owner[hits])
    if len(vols) == 1 and len(hits) and len(gmsh.model.getEntities(2)) > 200:      # 面多时“在不在零件里”问一次要零点几秒，逐点、逐面问都要几分钟（细则-F21、F22）
        outward = _outward(gmsh, np.asarray(tri, np.int64)[solid_tri], owner, C, nrm, ln, vols[0], h)
    if not outward and len(hits) > WALL_ASK_EACH:                  # 每问一次 isInside 约 6 毫秒：点多时每个面只问一次朝向，朝里打的射线中点就在零件里
        for f in faces:
            on = np.nonzero(owner == f)[0]
            k = on[int(np.argmax(ln[on]))]
            ins = [any(gmsh.model.isInside(3, v_, (C[k] + sg * 1e-3 * h * nrm[k]).tolist()) for v_ in vols) for sg in (1.0, -1.0)]
            outward[int(f)] = 0 if ins[0] == ins[1] else (-1 if ins[0] else 1)      # 0：两边都是材料（两个实体的公共面）或都不是，照旧逐点问
    for i in hits:                                                 # 中点在零件里面，才是壁厚（不是两块之间的空隙）
        o = outward.get(int(owner[i]), 0)
        if o:
            if side[i] * o < 0:
                out.append((C[i].tolist(), float(best[i])))
            continue
        mid = (C[i] + 0.5 * best[i] * side[i] * nrm[i]).tolist()
        if any(gmsh.model.isInside(3, v_, mid) for v_ in vols):
            out.append((C[i].tolist(), float(best[i])))
    _WALLS.clear()
    _WALLS[key] = list(out)
    return out


ERROR_MAX_ELEMENTS = 400_000                             # 超过就不做误差估计（.dat 约 4 行 × 100 字节 / 单元）
GAMMA_FLAT = 1e-3                                        # 形状因子小于它的四面体当作压扁了（体积接近 0，CalculiX 报 nonpositive jacobian）
# 遇到扁平单元依次试：（尺寸倍数，三维算法 10 = HXT、1 = Delaunay）。gmsh 自带的优化修不好它，Netgen 优化会让进程崩溃（细则-F14 第三节）
CURVATURE = 16                      # 圆角、圆孔按曲率加密：一整圈划几个单元（算例 mesh.curvature_elements 可改）
FLAT_RETRY = ((0.94, 10), (0.94 ** 2, 10), (0.94 ** 3, 10), (1.0, 1))


def _flat_elements(gmsh) -> list[list[float]]:
    """压扁的四面体的形心（没有就是空表）"""
    et, etg, en = gmsh.model.mesh.getElements(3)
    k = list(et).index(11)
    gam = np.asarray(gmsh.model.mesh.getElementQualities(list(etg[k]), "gamma"), float)
    bad = np.nonzero(gam < GAMMA_FLAT)[0]
    if not len(bad):
        return []
    nt, xyz, _ = gmsh.model.mesh.getNodes()
    pos = dict(zip(np.asarray(nt, np.int64).tolist(), np.asarray(xyz, float).reshape(-1, 3)))
    conn = np.asarray(en[k], np.int64).reshape(-1, 10)
    return [[round(float(x), 3) for x in np.mean([pos[int(n)] for n in conn[i][:4]], axis=0)] for i in bad]


def mesh(gmsh, size_mm, fine_faces=(), max_elements=MAX_ELEMENTS, refine=None, balls=(), size_div=30, size_field=None, crack=None, curvature=CURVATURE):
    """划网格，算之前先查有没有压扁的单元（细则-F14 决定 5）：有就换尺寸、换算法重划，都不行就拒绝，不送去求解"""
    if "fap_remeshed" in gmsh.model.getAttributeNames():
        gmsh.model.removeAttribute("fap_remeshed")
    kw = {"max_elements": max_elements, "size_field": size_field, "crack": crack, "curvature": curvature}
    try:
        out = _mesh_once(gmsh, size_mm, fine_faces, refine=refine, balls=balls, size_div=size_div, **kw)
    except Exception as e:
        if crack is None or isinstance(e, TooBig):
            raise
        gmsh.model.mesh.clear()                           # 裂纹前缘贴近曲面时 HXT 会失败：换 Delaunay 再试（细则-F16 预研）
        try:
            out = _mesh_once(gmsh, size_mm, fine_faces, refine=refine, balls=balls, size_div=size_div, algorithm=1, **kw)
        except Exception as e2:  # noqa: BLE001
            raise CK.CrackError(f"裂纹附近划不出网格（多半是快穿透，或离小圆角太近）：{e2}") from None
    first = _flat_elements(gmsh)
    if not first:
        return out
    left = first
    for f, algo in FLAT_RETRY:
        gmsh.model.mesh.clear()
        try:
            out = _mesh_once(gmsh, size_mm * f if size_mm else None, fine_faces, size_div=size_div / f, algorithm=algo,
                             refine=dict(refine, size_mm=refine["size_mm"] * f) if refine else None,
                             balls=[dict(b, size_mm=b["size_mm"] * f) for b in balls or ()], **kw)
        except TooBig:                                    # 缩小尺寸后超限：换下一种
            continue
        left = _flat_elements(gmsh)
        if not left:
            gmsh.model.setAttribute("fap_remeshed", [str(len(first)), repr(f), str(algo), *(repr(x) for x in first[0])])
            return out
    at = "、".join(str(tuple(p)) for p in left[:3])
    raise ValueError(f"网格里有 {len(left)} 个压扁的单元（体积接近 0），换尺寸、换算法重划都没有去掉，位置 {at} mm："
                     "请修改那里的几何（去掉细小面、尖角），或换一个网格尺寸")


MESH_KEEP = 4                       # 记住最近几套网格（ADR-0335 第四节）：算前试算、静力、失稳检查、各工况用的是同一套
MESH_KEEP_ELEMENTS = 200_000        # 超过这么多单元的不记，免得占内存
_kept: collections.OrderedDict = collections.OrderedDict()
_MESH_OPTIONS = ("Mesh.MeshSizeMax", "Mesh.MeshSizeMin", "Mesh.MeshSizeFromCurvature", "Mesh.ElementOrder", "Mesh.HighOrderOptimize", "Mesh.Algorithm3D",
                 "Mesh.MaxNumThreads3D", "Mesh.SecondOrderLinear", "Mesh.MeshSizeExtendFromBoundary")


def _mesh_key(step_path, *args):
    return hashlib.sha256(Path(step_path).read_bytes()).hexdigest(), os.environ.get("FAP_MESH_THREADS", "1"), repr(args)


def _counts(gmsh) -> list:
    """每个几何元素上的节点数、单元数"""
    m = gmsh.model.mesh
    return [(d, t, len(m.getNodes(d, t)[0]), [len(x) for x in m.getElements(d, t)[1]]) for d, t in gmsh.model.getEntities()]


def _same_mesh(gmsh, counts) -> bool:
    return _counts(gmsh) == counts


def _mesh_file(gmsh, data: bytes | None = None) -> bytes:
    """当前网格存成 gmsh 二进制文件的内容（带曲面参数）；给了 data 就把它放回当前几何。
    不逐个几何元素加：addElements 每调一次就重建一遍全部节点的索引，小平面实体有上万个面，放回一次要两分半（细则-F21 实测，现在 0.2 秒）"""
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "keep.msh"
        if data is not None:
            f.write_bytes(data)
            gmsh.merge(str(f))
            return data
        opts = {"Mesh.Binary": 1, "Mesh.SaveAll": 1, "Mesh.SaveParametric": 1, "Mesh.MshFileVersion": 4.1}
        old = {o: gmsh.option.getNumber(o) for o in opts}
        try:
            for o, v in opts.items():
                gmsh.option.setNumber(o, v)
            gmsh.write(str(f))
        finally:
            for o, v in old.items():
                gmsh.option.setNumber(o, v)
        return f.read_bytes()


def mesh_step(gmsh, step_path, size_mm, fine_faces, max_elements, *, refine=None, balls=None, size_div=30, size_field=None, crack=None, curvature=CURVATURE):
    """当前模型是刚读进来的 step_path：同一个文件、同样的参数划过，就把那套网格原样放回去；否则划一遍并记住"""
    if size_field is not None or crack is not None or gmsh.model.getEntities(3) == []:      # 开了裂纹的，几何已经不是文件里的样子
        return mesh(gmsh, size_mm, fine_faces, max_elements, refine=refine, balls=balls, size_div=size_div, size_field=size_field, crack=crack, curvature=curvature)
    key = _mesh_key(step_path, size_mm, list(fine_faces), max_elements, refine, balls, size_div, curvature, WALL_RATIO, SJ_BAD, _straighten_bad)
    hit = _kept.get(key)
    if hit is None:
        ntags, xyz, tets = mesh(gmsh, size_mm, fine_faces, max_elements, refine=refine, balls=balls, size_div=size_div, curvature=curvature)
        if len(tets) <= MESH_KEEP_ELEMENTS:
            attrs = {a: gmsh.model.getAttribute(a) for a in gmsh.model.getAttributeNames() if a.startswith("fap_")}
            _kept[key] = _mesh_file(gmsh), _counts(gmsh), attrs, {o: gmsh.option.getNumber(o) for o in _MESH_OPTIONS}, (ntags.copy(), xyz.copy(), tets.copy())
            while len(_kept) > MESH_KEEP:
                _kept.popitem(last=False)
        return ntags, xyz, tets
    data, counts, attrs, options, out = hit
    _mesh_file(gmsh, data)
    if not _same_mesh(gmsh, counts):                       # gmsh 放不回去时只写日志、不抛异常：核对个数，对不上就重划
        del _kept[key]
        gmsh.model.mesh.clear()
        return mesh(gmsh, size_mm, fine_faces, max_elements, refine=refine, balls=balls, size_div=size_div, curvature=curvature)
    _kept.move_to_end(key)
    for a, v in attrs.items():
        gmsh.model.setAttribute(a, v)
    for o, v in options.items():
        gmsh.option.setNumber(o, v)
    return tuple(a.copy() for a in out)


def _mesh_once(gmsh, size_mm, fine_faces=(), max_elements=MAX_ELEMENTS, refine=None, balls=(), size_div=30, algorithm=10,
               size_field=None, crack=None, curvature=CURVATURE):
    """refine（ADR-0093 F1，网格收敛用）：{"center_mm": [x, y, z], "radius_mm": R, "size_mm": hs}——半径 R 的球内单元尺寸 hs；
    balls：同样写法的一串小球（ADR-0184：夹具接触迭代只在各接触点、片附近加密，不加密整个面）"""
    if "fap_coarse_face" in gmsh.model.getAttributeNames():
        gmsh.model.removeAttribute("fap_coarse_face")
    bb = gmsh.model.getBoundingBox(-1, -1)
    diag = math.dist(bb[:3], bb[3:])
    h = size_mm or diag / size_div
    gmsh.option.setNumber("Mesh.MeshSizeMax", h)
    gmsh.option.setNumber("Mesh.MeshSizeMin", h / 8)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", curvature)
    # 先生成一阶网格、再升二阶（边中点放在曲面上）；升阶后有翻转或很扭曲的单元（最小缩放雅可比 < 0.1）时，改成直边二阶单元
    # （边中点取在弦的中点，单元不会翻转，曲面按弦近似）。不用 gmsh 的高阶优化：薄板这类网格上它会抛出无法捕获的 C++ 异常、
    # 整个进程退出（ADR-0093 F2，NAFEMS LE1 的 0.1 m 薄板就会）
    gmsh.option.setNumber("Mesh.ElementOrder", 1)
    gmsh.option.setNumber("Mesh.HighOrderOptimize", 0)
    gmsh.option.setNumber("Mesh.Algorithm3D", algorithm)        # 10 = HXT，快
    gmsh.option.setNumber("Mesh.MaxNumThreads3D", int(os.environ.get("FAP_MESH_THREADS", "1")))  # 1：网格每次相同，数字可复现
    # 壁厚在加尺寸场之前、按全局尺寸划的面网格上量（细则-F5 决定 2）：加密球里成千上万个小三角形不参与，各层收敛网格用同一份
    gmsh.option.setNumber("Mesh.MeshSizeMin", h / 8)
    gmsh.model.mesh.generate(2)
    thin = [] if no_walls.on else _wall_thickness(gmsh, h, () if crack is None else (crack["face"],))
    gmsh.model.mesh.clear()
    fields = []
    f = gmsh.model.mesh.field
    if fine_faces:                                        # 载荷、圆角处加密
        d = f.add("Distance")
        f.setNumbers(d, "SurfacesList", list(fine_faces))
        t = f.add("Threshold")
        f.setNumber(t, "InField", d)
        f.setNumber(t, "SizeMin", h / 3)
        f.setNumber(t, "SizeMax", h)
        f.setNumber(t, "DistMin", h / 2)
        f.setNumber(t, "DistMax", 3 * h)
        fields.append(t)
    smin = h / 8
    for rb in ([refine] if refine else []) + list(balls or []):   # 球内加密：尺寸 hs，球外渐变到 h（过渡带宽一个半径）
        hs = min(float(rb["size_mm"]), h)
        smin = min(smin, hs)
        c, r = [float(x) for x in rb["center_mm"]], float(rb["radius_mm"])
        # Ball 场：球内尺寸 hs，球外一个半径的过渡带内渐变到 h。不往几何里加点（加一个孤立的几何点会把网格搞乱）
        tb = f.add("Ball")
        for k, v in (("XCenter", c[0]), ("YCenter", c[1]), ("ZCenter", c[2]), ("Radius", r), ("Thickness", r),
                     ("VIn", hs), ("VOut", h)):
            f.setNumber(tb, k, v)
        fields.append(tb)
    if crack is not None:                                 # 裂纹前缘加密（细则-F16 决定 2）
        smin = min(smin, crack["h"])
        fields.append(CK.add_size_field(gmsh, crack, h))
    near = None
    if size_field is not None:                            # 按误差定的尺寸（细则-F14 决定 4）：附近 4 个旧单元里取最小的
        from scipy.spatial import cKDTree
        sp, ss = np.asarray(size_field[0], float), np.asarray(size_field[1], float)
        smin = min(smin, float(ss.min()))
        stree = cKDTree(sp)

        def near(x, y, z):
            return float(ss[stree.query((x, y, z), k=min(4, len(ss)))[1]].min())
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    if fields:
        if len(fields) > 1:
            m = f.add("Min")
            f.setNumbers(m, "FieldsList", fields)
            f.setAsBackgroundMesh(m)
        else:
            f.setAsBackgroundMesh(fields[0])
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    def _build(smin_now):
        try:
            if near:
                gmsh.model.mesh.setSizeCallback(lambda dim, tag, x, y, z, lc: min(lc, near(x, y, z)))
            return _build_now(smin_now)
        finally:
            if near:
                gmsh.model.mesh.removeSizeCallback()

    def _build_now(smin_now):
        for a in ("fap_straight_sided", "fap_straightened", "fap_thin_wall"):     # 上一次划网格留下的记录
            if a in gmsh.model.getAttributeNames():
                gmsh.model.removeAttribute(a)
        gmsh.option.setNumber("Mesh.MeshSizeMin", smin_now)
        gmsh.model.mesh.generate(2)
        # 曲面网格自检：个别曲面（例如椭圆柱面）在加了尺寸场以后，缺省的 Frontal-Delaunay 会在参数平面里连出横跨整个面的三角形；
        # 有边长超过 3 倍单元尺寸的面，改用 MeshAdapt 重新划分（ADR-0093 F2，NAFEMS LE1 加密核查时出现）
        bad = []
        nt_all, xyz_all, _ = gmsh.model.mesh.getNodes()          # 全部节点：面上的三角形可能用到别的实体上的节点（周期面的接缝、退化点）
        X = dict(zip(nt_all, np.asarray(xyz_all, float).reshape(-1, 3)))
        for _, tag in gmsh.model.getEntities(2):
            et, _, en = gmsh.model.mesh.getElements(2, tag)
            if not len(et):
                continue
            tri = np.asarray(en[0], np.int64).reshape(-1, 3)
            A, B, C = (np.array([X[n] for n in tri[:, i]]) for i in range(3))
            L = np.max([np.linalg.norm(A - B, axis=1), np.linalg.norm(B - C, axis=1), np.linalg.norm(C - A, axis=1)])
            if L > 3 * h:
                bad.append(tag)
        if bad:
            gmsh.model.mesh.clear()
            for tag in bad:
                gmsh.model.mesh.setAlgorithm(2, tag, 1)
            gmsh.model.mesh.generate(2)
        if thin:                                              # 薄壁处单元尺寸 ≤ WALL_RATIO × 壁厚：升二阶时不翻转（偏差见细则-F5 第七节）
            from scipy.spatial import cKDTree
            tp = np.array([p for p, _ in thin], float)
            ts = np.maximum([WALL_RATIO * t for _, t in thin], smin_now)   # 刀口（斜孔出口、尖楔）壁厚趋于 0：不低于最小尺寸
            tt = cKDTree(tp)
            rad = float(h)

            def _thin_size(dim, tag, x, y, z, lc):
                d, j = tt.query((x, y, z))
                lc = min(lc, near(x, y, z)) if near else lc
                return float(min(lc, ts[j])) if d <= rad else lc
            gmsh.model.mesh.clear()
            gmsh.model.mesh.setSizeCallback(_thin_size)
            try:
                gmsh.model.mesh.generate(2)
            finally:
                gmsh.model.mesh.removeSizeCallback()
                if near:
                    gmsh.model.mesh.setSizeCallback(lambda dim, tag, x, y, z, lc: min(lc, near(x, y, z)))
            i = int(np.argmin([t for _, t in thin]))
            gmsh.model.setAttribute("fap_thin_wall", [repr(thin[i][1]), *(repr(float(x)) for x in thin[i][0]), repr(len(thin))])
        gmsh.model.mesh.generate(3)
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 0)
        gmsh.model.mesh.setOrder(2)
        if not _straighten_bad(gmsh):                         # 只改直坏单元的边（线索 #12，细则-F5 决定 4）；改不好才整体改直边
            gmsh.model.mesh.setOrder(1)
            gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
            gmsh.model.mesh.setOrder(2)
            gmsh.option.setNumber("Mesh.SecondOrderLinear", 0)
            gmsh.model.setAttribute("fap_straight_sided", ["1"])          # quality() 报出来
        etypes, _etags, enodes = gmsh.model.mesh.getElements(3)
        if 11 not in list(etypes):
            raise ValueError("网格没有生成二阶四面体")
        k = list(etypes).index(11)
        tets = np.asarray(enodes[k], np.int64).reshape(-1, 10)
        return tets

    tets = _build(smin)
    if max_elements and len(tets) > max_elements:
        hint = _smallest_face_hint(gmsh, h)
        face = _smallest_face(gmsh, h)
        if face is not None and not refine and not balls:        # 小圆角、小孔按曲率加密把网格撑爆（线索 #5，细则-F5 决定 3）：
            for floor in (h / 4, h / 2):                         # 抬高最小尺寸（那个面不再按曲率细分）重划，划得下就算
                if floor <= smin:
                    continue
                gmsh.model.mesh.clear()
                tets = _build(floor)
                if len(tets) <= max_elements:
                    bb = gmsh.model.getBoundingBox(2, face[1])
                    gmsh.model.setAttribute("fap_coarse_face", [str(face[1]), gmsh.model.getType(2, face[1]), repr(face[0]),
                                                                repr(floor), *(repr(float(x)) for x in bb)])
                    break
        if len(tets) > max_elements:
            raise TooBig(f"网格 {len(tets)} 个单元，超过上限 {max_elements}：请把网格尺寸调大" + hint)
    ntags, xyz, _ = gmsh.model.mesh.getNodes()
    return np.asarray(ntags, np.int64), np.asarray(xyz, float).reshape(-1, 3), tets


def quality(gmsh):
    """网格质量（ADR-0093 F1）：每个二阶四面体的最小缩放雅可比（minSJ，≤ 0 为翻转、不能用）和形状因子 gamma
    （内切球 / 外接球半径之比 × 3，正四面体为 1）。返回统计；判定在 analysis/fea/trust.py"""
    et, etags, en = gmsh.model.mesh.getElements(3)
    k = list(et).index(11)
    tags = list(etags[k])
    sj = np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSJ"), float)
    gam = np.asarray(gmsh.model.mesh.getElementQualities(tags, "gamma"), float)
    names = gmsh.model.getAttributeNames()
    straight = "fap_straight_sided" in names
    fixed = [int(t) for t in gmsh.model.getAttribute("fap_straightened")] if "fap_straightened" in names else []
    nt, xyz, _ = gmsh.model.mesh.getNodes()
    pos = dict(zip(np.asarray(nt, np.int64).tolist(), np.asarray(xyz, float).reshape(-1, 3)))
    conn = np.asarray(en[k], np.int64).reshape(-1, 10)
    row = {int(t): i for i, t in enumerate(tags)}

    def cen(i):
        return [round(float(x), 3) for x in np.mean([pos[int(n)] for n in conn[i][:4]], axis=0)]
    bad = np.nonzero((gam < 0.1) | (sj <= 0))[0]                        # 坏单元按位置报（线索 #32，细则-F5 决定 5）
    order = bad[np.argsort(gam[bad])][:BAD_LIST_MAX]
    return {"elements": len(tags), "straight_sided": straight, "min_sj_min": round(float(sj.min()), 4), "inverted": int((sj <= 0).sum()),
            "gamma_min": round(float(gam.min()), 4), "gamma_p01": round(float(np.percentile(gam, 1)), 4),
            "gamma_below_0_1": int((gam < 0.1).sum()),
            **({"thin_wall": {"min_mm": round(float(tw[0]), 4), "at_mm": [round(float(x), 3) for x in tw[1:4]], "points": int(tw[4])}}
               if (tw := ([float(x) for x in gmsh.model.getAttribute("fap_thin_wall")] if "fap_thin_wall" in names else None)) else {}),
            **({"coarse_face": {"face": int(cf[0]), "kind": cf[1], "feature_size_mm": round(float(cf[2]), 4),
                                "min_size_mm": round(float(cf[3]), 4), "bbox_mm": [round(float(x), 3) for x in cf[4:10]]}}
               if (cf := (gmsh.model.getAttribute("fap_coarse_face") if "fap_coarse_face" in names else None)) else {}),
            **({"remeshed": {"flat_elements": int(rm[0]), "size_factor": round(float(rm[1]), 4),
                             "algorithm": "hxt" if int(rm[2]) == 10 else "delaunay", "at_mm": [float(x) for x in rm[3:6]]}}
               if (rm := (gmsh.model.getAttribute("fap_remeshed") if "fap_remeshed" in names else None)) else {}),
            "straightened": len(fixed), "straightened_at": [cen(row[t]) for t in fixed[:BAD_LIST_MAX] if t in row],
            "bad_elements": [{"at_mm": cen(int(i)), "gamma": round(float(gam[i]), 4), "min_sj": round(float(sj[i]), 4)} for i in order]}


FACE_WIDTH = {9: 6, 16: 8, 3: 4}                         # gmsh 面单元类型 → 节点数：6 节点三角形、8 节点四边形、4 节点四边形


def face_tris(gmsh, tag):
    """某个面上的面单元：四面体网格是二阶三角形（6 节点：3 角点 + 3 边中点）；扫掠六面体网格是四边形
    （C3D20R：8 节点 = 4 角点 + 4 边中点；C3D8I：4 节点）。一个面上只有一种"""
    et, _, en = gmsh.model.mesh.getElements(2, tag)
    for t, n in zip(et, en):
        if t in FACE_WIDTH:
            return np.asarray(n, np.int64).reshape(-1, FACE_WIDTH[t])
    return np.zeros((0, 6), np.int64)


def face_corners(tris) -> int:
    """面单元的角点数：三角形 3，四边形 4"""
    return 3 if np.asarray(tris).shape[1] in (3, 6) else 4


def surf_rows(tris) -> np.ndarray:
    """面单元 → 6 列的“表面行”（前三列是一个三角形的角点；表面显示、找节点在哪个面上用）：四边形拆成两个三角形，
    后三列放这个四边形的其余节点（只用于“这个节点在不在这一行里”）"""
    tris = np.asarray(tris, np.int64)
    if tris.shape[1] == 6:
        return tris
    if tris.shape[1] == 8:
        a = tris[:, [0, 1, 2, 4, 5, 6]]
        b = tris[:, [0, 2, 3, 6, 7, 4]]
    else:
        a = tris[:, [0, 1, 2, 0, 1, 3]]
        b = tris[:, [0, 2, 3, 0, 2, 1]]
    return np.concatenate([a, b]) if len(tris) else np.zeros((0, 6), np.int64)


# 二阶三角形（6 节点：角点 0 1 2，边中点 3 = 0–1、4 = 1–2、5 = 2–0）上的 7 点高斯积分（5 阶，Radon）。
# 面力按真实的二阶曲面（位置、法向随点变化）积分：曲面上的压力合力与解析值一致（ADR-0093 F2；F1 按角点平面分配时，
# 厚壁圆筒内压的合力有 1.7 × 10⁻⁴ 倍总压力的轴向残量）。平面三角形上与原来的“角点 0、边中点各 1/3”完全相同。
_A1, _A2 = (6 - math.sqrt(15)) / 21, (6 + math.sqrt(15)) / 21
# 权重配对：a₁ = (6 − √15)/21 配 (155 − √15)/2400，a₂ = (6 + √15)/21 配 (155 + √15)/2400（Radon 1948；Strang & Fix 表 4.1）。
# 原来两组对调，规则只精确到 1 次——《有限元》书第 10 章线索第 19 条（问渠 CAD 0.3.6 细则 B1）。
_W0, _W1, _W2 = 9 / 80, (155 - math.sqrt(15)) / 2400, (155 + math.sqrt(15)) / 2400
_T6_GAUSS = [(1 / 3, 1 / 3, _W0)] + [(x, y, _W1) for x, y in ((_A1, _A1), (1 - 2 * _A1, _A1), (_A1, 1 - 2 * _A1))] + \
            [(x, y, _W2) for x, y in ((_A2, _A2), (1 - 2 * _A2, _A2), (_A2, 1 - 2 * _A2))]


def _t6(xi, eta):
    l1, l2, l3 = 1 - xi - eta, xi, eta
    N = np.array([l1 * (2 * l1 - 1), l2 * (2 * l2 - 1), l3 * (2 * l3 - 1), 4 * l1 * l2, 4 * l2 * l3, 4 * l3 * l1])
    dxi = np.array([-(4 * l1 - 1), 4 * l2 - 1, 0, 4 * (l1 - l2), 4 * l3, -4 * l3])
    deta = np.array([-(4 * l1 - 1), 0, 4 * l3 - 1, -4 * l2, 4 * l2, 4 * (l1 - l3)])
    return N, dxi, deta


_T6_TAB = [(*_t6(x, y), w) for x, y, w in _T6_GAUSS]


def _subdivided(rule, levels):
    """参考三角形均分成 4^levels 个小三角形，每个上用同一规则；给被积函数有折点的载荷用（轴承载荷的半圈边界）"""
    tris = [((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))]
    for _ in range(levels):
        nxt = []
        for a, b, c in tris:
            ab, bc, ca = [((p[0] + q[0]) / 2, (p[1] + q[1]) / 2) for p, q in ((a, b), (b, c), (c, a))]
            nxt += [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
        tris = nxt
    out = []
    for a, b, c in tris:
        ar = abs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]))     # 小三角形面积 / 参考三角形面积 × 1
        for x, y, w in rule:
            out.append((a[0] + x * (b[0] - a[0]) + y * (c[0] - a[0]), a[1] + x * (b[1] - a[1]) + y * (c[1] - a[1]), w * ar))
    return out


# 轴承载荷 p0·max(cosθ, 0) 在受压半圈的边界上有折点，7 点规则在跨边界的三角形上不精确（侧向合力漏出约 4e-6 倍载荷）；
# 这类载荷改用每个三角形均分 16 份的规则（0.3.6 细则 B1 连带：权重改对后，原来碰巧抵消的误差不再抵消）
_T6_TAB_FINE = [(*_t6(x, y), w) for x, y, w in _subdivided(_T6_GAUSS, 2)]


def _q8(xi, eta):
    """8 节点四边形（gmsh 次序：角点 (−1,−1)(1,−1)(1,1)(−1,1)，边中点 (0,−1)(1,0)(0,1)(−1,0)）的形函数与导数"""
    c = ((-1, -1), (1, -1), (1, 1), (-1, 1))
    N, dx, de = np.zeros(8), np.zeros(8), np.zeros(8)
    for i, (a, b) in enumerate(c):
        N[i] = 0.25 * (1 + a * xi) * (1 + b * eta) * (a * xi + b * eta - 1)
        dx[i] = 0.25 * a * (1 + b * eta) * (2 * a * xi + b * eta)
        de[i] = 0.25 * b * (1 + a * xi) * (a * xi + 2 * b * eta)
    for i, (a, b) in enumerate(((0, -1), (1, 0), (0, 1), (-1, 0)), 4):
        if a == 0:
            N[i] = 0.5 * (1 - xi * xi) * (1 + b * eta)
            dx[i] = -xi * (1 + b * eta)
            de[i] = 0.5 * b * (1 - xi * xi)
        else:
            N[i] = 0.5 * (1 + a * xi) * (1 - eta * eta)
            dx[i] = 0.5 * a * (1 - eta * eta)
            de[i] = -eta * (1 + a * xi)
    return N, dx, de


def _q4(xi, eta):
    c = ((-1, -1), (1, -1), (1, 1), (-1, 1))
    N = np.array([0.25 * (1 + a * xi) * (1 + b * eta) for a, b in c])
    dx = np.array([0.25 * a * (1 + b * eta) for a, b in c])
    de = np.array([0.25 * b * (1 + a * xi) for a, b in c])
    return N, dx, de


def _gauss_square(n):
    g, w = np.polynomial.legendre.leggauss(n)
    return [(float(x), float(y), float(wx * wy)) for x, wx in zip(g, w) for y, wy in zip(g, w)]


_Q8_TAB = [(*_q8(x, y), w) for x, y, w in _gauss_square(3)]
_Q8_TAB_FINE = [(*_q8(x, y), w) for x, y, w in _gauss_square(8)]
_Q4_TAB = [(*_q4(x, y), w) for x, y, w in _gauss_square(2)]
_Q4_TAB_FINE = [(*_q4(x, y), w) for x, y, w in _gauss_square(8)]


def _section(tris, P) -> dict | None:
    """平面支承面的截面几何：面积、形心、面内基 e1/e2、法向 n、惯性矩 I11/I22/I12、角点在面内的坐标（ADR-0249 F2-8）"""
    pts = tri_points(tris, P)
    if not len(pts):
        return None
    ns = pts.n
    n = ns.mean(0)
    if np.linalg.norm(n) < 1e-9 or np.min(np.abs(ns @ (n / np.linalg.norm(n)))) < 1 - 1e-6:
        return None                                     # 不是平面：不算截面
    n /= np.linalg.norm(n)
    A = sum(q[4] for q in pts)
    c = sum(q[2] * q[4] for q in pts) / A
    e1 = np.cross(n, [1, 0, 0] if abs(n[0]) < 0.9 else [0, 1, 0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(n, e1)
    y = np.array([[(q[2] - c) @ e1, (q[2] - c) @ e2] for q in pts])
    w = np.array([q[4] for q in pts])
    corners = np.array([[(P[int(k)] - c) @ e1, (P[int(k)] - c) @ e2] for k in np.unique(np.asarray(tris)[:, :face_corners(tris)])])
    return {"area_mm2": float(A), "centroid": c, "n": n, "e1": e1, "e2": e2,
            "I11": float(w @ y[:, 0] ** 2), "I22": float(w @ y[:, 1] ** 2), "I12": float(w @ (y[:, 0] * y[:, 1])), "y": corners}


def section_stress(sec: dict, R, M) -> dict:
    """支承面的反力 R、对原点的反力矩 M → 截面上的薄膜应力 F_n/A 与线性分布的弯曲应力最大值（节点力法，线索 #34）"""
    R, M = np.asarray(R, float), np.asarray(M, float)
    Mc = M - np.cross(sec["centroid"], R)               # 对形心
    m1, m2 = float(Mc @ sec["e1"]), float(Mc @ sec["e2"])
    # σ = a·y1 + b·y2；∫σ·y2 dA = m1，−∫σ·y1 dA = m2（e1 × n = −e2，e2 × n = e1）
    K = np.array([[sec["I12"], sec["I22"]], [-sec["I11"], -sec["I12"]]])
    a, b = np.linalg.solve(K, [m1, m2])
    sb = float(np.max(np.abs(sec["y"] @ [a, b])))
    sm = abs(float(R @ sec["n"])) / sec["area_mm2"]
    return {"membrane_mpa": round(sm, 4), "bending_mpa": round(sb, 4), "membrane_plus_bending_mpa": round(sm + sb, 4)}


class FacePoints:
    """面上全部高斯点，按数组存：k 面单元下标、N 形函数值、x 位置、n 单位法向、w 面积权 w·|J|。
    逐个取出来还是 (k, N, x, n, w)；能用数组就用数组（几万个面单元时逐点算要几分钟，细则-F21 提速）"""

    def __init__(self, k, N, x, n, w):
        self.k, self.N, self.x, self.n, self.w = k, N, x, n, w

    def __len__(self):
        return len(self.w)

    def __iter__(self):
        return ((int(k), N, x, n, float(w)) for k, N, x, n, w in zip(self.k, self.N, self.x, self.n, self.w))


def tri_points(tris, P, tab=None) -> FacePoints:
    """每个高斯点：(三角形下标, 形函数值, 位置, 单位法向, 面积权 w·|J|)。法向的朝向同角点 (b − a) × (c − a)。
    四边形面单元（扫掠六面体，细则-F5）按列数自动换 8 / 4 节点四边形的形函数与 3×3 / 2×2 高斯点"""
    tris = np.asarray(tris)
    if not len(tris):
        return FacePoints(np.zeros(0, int), np.zeros((0, 6)), np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0))
    width = tris.shape[1]
    fine = tab is _T6_TAB_FINE
    if width == 8:
        tab = _Q8_TAB_FINE if fine else _Q8_TAB
    elif width == 4:
        tab = _Q4_TAB_FINE if fine else _Q4_TAB
    else:
        tab = _T6_TAB if tab is None else tab
    ids, at = np.unique(tris, return_inverse=True)
    X = np.array([P[int(n)] for n in ids], float)[at.reshape(tris.shape)]                    # 面单元 × 节点 × 3
    N, dxi, deta = (np.array([row[c] for row in tab], float) for c in range(3))
    x, t1, t2 = (np.einsum("gi,kij->kgj", M, X).reshape(-1, 3) for M in (N, dxi, deta))
    n = np.cross(t1, t2)
    j = np.linalg.norm(n, axis=1)
    ok = j > 0
    k = np.repeat(np.arange(len(tris)), len(tab))
    w = np.tile(np.array([row[3] for row in tab], float), len(tris)) * j
    return FacePoints(k[ok], np.tile(N, (len(tris), 1))[ok], x[ok], n[ok] / j[ok, None], w[ok])


def face_area_centroid(tris, P):
    pts = tri_points(tris, P)
    a = float(pts.w.sum())
    return a, (pts.w @ pts.x / a if a > 0 else np.zeros(3)), pts


def _to_nodes(tris, pts, value):
    """∑ N_i·value（每个高斯点一个值或一个向量）→ {节点: 和}。形函数恰好为 0 的不列"""
    if not len(pts):
        return {}
    tris = np.asarray(tris)
    ids, at = np.unique(tris, return_inverse=True)
    at = at.reshape(tris.shape)[pts.k].ravel()
    hit = pts.N.ravel() != 0
    v = value.reshape(len(pts), -1)
    f = np.stack([np.bincount(at, (pts.N * v[:, [c]]).ravel(), len(ids)) for c in range(v.shape[1])], 1)
    used = np.bincount(at[hit], minlength=len(ids)) > 0
    return {int(n): (q if value.ndim > 1 else float(q[0])) for n, q, u in zip(ids, f, used) if u}


def consistent_loads(tris, P, traction_fn, pts=None):
    """面上分布力 → 节点力：f_i = ∫ N_i t dA，二阶曲面上 7 点高斯积分。
    traction_fn(点 m×3, 单位法向 m×3) → 每单位面积的力（m×3，或处处相同的一个向量）"""
    pts = tri_points(tris, P) if pts is None else pts
    if not len(pts):
        return {}
    t = np.broadcast_to(np.asarray(traction_fn(pts.x, pts.n), float), pts.x.shape)
    return _to_nodes(tris, pts, t * pts.w[:, None])


def nodal_areas(tris, P):
    """节点的“分摊面积” ∫ N_i dA（弹性支承用；平面二阶三角形的角点为 0、边中点为 1/3 面积）"""
    return _to_nodes(tris, pts := tri_points(tris, P), pts.w) if len(tris) else {}


def patch_normal(tris, P, point, radius):
    """小片处的局部外法线：离给定点 radius 以内（没有就取最近）的三角形法线按面积平均"""
    q = np.asarray(point, float)
    pts = tri_points(tris, P)
    near = [(n, w) for _k, _N, x, n, w in pts if float(np.linalg.norm(np.asarray(x) - q)) <= float(radius)]
    if not near:
        _k, _N, _x, n, w = min(pts, key=lambda t: float(np.linalg.norm(np.asarray(t[2]) - q)))
        near = [(n, w)]
    m = sum(np.asarray(n, float) * w for n, w in near)
    return m / np.linalg.norm(m)


def patch_nodes(tris, P, point, radius, springs=False):
    """面上以 point 为中心、radius 为半径的一小片（ADR-0184）：({节点: 权重}, 网格粗, 合力点有偏)。权重按节点分摊面积、合计 1。
    半径内一个节点都没有：取最近的面节点（权重 1），网格粗；落进来的节点少于 3 个也标网格粗。
    按面积分的权重，合力作用点会因网格偏离给定点（粗网格时零点几到几毫米，静定支承的反力就差零点几到几个百分点）：
    在 Σw = 1、切平面内 Σw·(x − p) = 0 的约束下取离面积权重最近的一组权重，让合力正好作用在给定点（只约束切平面内的分量，
    曲面上也可行）。力可以有很小的负分量；弹簧不能是负刚度：出现负的就去掉那几个节点重算（最多几轮），做不到就保留面积权重并标“合力点有偏”"""
    q = np.asarray(point, float)
    area = {n: a for n, a in nodal_areas(tris, P).items() if a > 0}
    allnodes = {int(n) for n in tris.ravel()}
    inside = {n for n in allnodes if float(np.linalg.norm(np.asarray(P[n]) - q)) <= float(radius)}
    if not inside:
        n0 = min(allnodes, key=lambda n: float(np.linalg.norm(np.asarray(P[n]) - q)))
        return {n0: 1.0}, True, float(np.linalg.norm(np.asarray(P[n0]) - q)) > 1e-9
    w = {n: area.get(n, 0.0) for n in inside}
    tot = sum(w.values())
    if tot <= 0:                                               # 只落进角点（分摊面积为 0）：平均分
        w = dict.fromkeys(inside, 1.0)
        tot = float(len(inside))
    w = {n: v / tot for n, v in w.items()}
    if len(inside) < 3:
        return w, True, True
    nrm = patch_normal(tris, P, point, radius)
    t1 = np.cross(nrm, [1.0, 0.0, 0.0] if abs(nrm[0]) < 0.9 else [0.0, 1.0, 0.0])
    t1 /= np.linalg.norm(t1)
    t2 = np.cross(nrm, t1)
    ns = sorted(w)
    for _round in range(5):
        w0 = np.array([w[n] for n in ns])
        w0 = w0 / w0.sum()
        R = np.array([np.asarray(P[n], float) - q for n in ns])
        A = np.vstack([np.ones(len(ns)), R @ t1, R @ t2])
        b = np.array([1.0, 0.0, 0.0])
        lam, *_ = np.linalg.lstsq(A @ A.T, b - A @ w0, rcond=1e-12)
        w1 = w0 + A.T @ lam
        if not np.allclose(A @ w1, b, atol=1e-9):
            break
        if not springs or np.all(w1 > 0):
            return dict(zip(ns, (float(x) for x in w1), strict=True)), False, False
        keep = [n for n, x in zip(ns, w1, strict=True) if x > 0]
        if len(keep) < 3:
            break
        ns = keep
    return w, False, True


def _tangents(nv):
    a = np.cross(nv, [1.0, 0.0, 0.0] if abs(nv[0]) < 0.9 else [0.0, 1.0, 0.0])
    a /= np.linalg.norm(a)
    return a, np.cross(nv, a)


def edge_nodes(gmsh, tag):
    et, _, en = gmsh.model.mesh.getElements(1, tag)
    nodes = set()
    for t, n in zip(et, en):
        nodes |= {int(x) for x in n}
    return nodes


def body_nodal(gmsh, rho, accel=None, omega2=0.0, o=None, d=None):
    """体力（重力 / 离心）的等效节点力 f_i = ∫ N_i ρ b dV，与 CalculiX C3D10 一样用 4 点积分。只用于核对反力平衡：
    CalculiX 报的 RF 含受约束节点上的体力份额，要减掉；载荷本身由 CalculiX 的 *DLOAD 加。返回 {节点: 力}"""
    et3 = [int(t) for t in gmsh.model.mesh.getElementTypes(3)]
    etype = next((t for t in (11, 17, 5) if t in et3), 11)          # 二阶四面体；扫掠六面体（20 / 8 节点，细则-F5）
    lc, w = gmsh.model.mesh.getIntegrationPoints(etype, "Gauss2" if etype == 11 else "Gauss3")
    ng = len(w)
    _jac, dets, xyz = gmsh.model.mesh.getJacobians(etype, lc)
    dets = np.asarray(dets, float).reshape(-1, ng)
    xyz = np.asarray(xyz, float).reshape(-1, ng, 3)
    _nc, N, _no = gmsh.model.mesh.getBasisFunctions(etype, lc, "Lagrange")
    N = np.asarray(N, float).reshape(ng, -1)                       # 每个积分点 10 个形函数（gmsh 节点次序）
    _et, enodes = gmsh.model.mesh.getElementsByType(etype)
    enodes = np.asarray(enodes, np.int64).reshape(len(dets), -1)
    dv = rho * dets * np.asarray(w, float)[None, :]                 # (单元, 积分点)
    b = np.zeros(xyz.shape)
    if accel is not None:
        b += np.asarray(accel, float)
    if omega2:
        r = xyz - o
        b += omega2 * (r - (r @ d)[..., None] * d)
    fe = np.einsum("eg,gi,egk->eik", dv, N, b)                      # (单元, 节点, 3)
    out = {}
    flat_n, flat_f = enodes.ravel(), fe.reshape(-1, 3)
    for n, f in zip(flat_n, flat_f):
        out[int(n)] = out.get(int(n), 0) + f
    return out


def _nset(w, name, nodes):
    w.write(f"*NSET, NSET={name}\n")
    ns = sorted(nodes)
    for i in range(0, len(ns), 12):
        w.write(",".join(str(int(n)) for n in ns[i:i + 12]) + "\n")


def _sliding(tris, P, vals):
    """给定位移是“滑动支承”吗：只限一个分量、值为 0、面是平面且法向就是这个分量的方向。滑动支承和对称面一样，不排除评估区域"""
    if len(vals) != 1 or abs(next(iter(vals.values()))) > 0 or not len(tris):
        return False
    ns = tri_points(tris, P).n
    m = ns.mean(0)
    if np.linalg.norm(m) < 1e-12:
        return False
    m = m / np.linalg.norm(m)
    if np.min(np.abs(ns @ m)) < 1 - 1e-6:
        return False
    ax = next(iter(vals)) - 1
    return abs(m[ax]) > 1 - 1e-6


def write_inp(path, ntags, xyz, tets, fixed_nodes, cyl_supports, nodal_forces, mat, reactions=False, extra=None):
    """cyl_supports: [(节点集合, 轴心, 轴向, [限制的局部自由度 1 径向 2 切向 3 轴向])]
    extra（ADR-0093 F2，可无）：{"disp": [(节点集合, {自由度: 值})], "rect": [(节点集合, a, b, [局部自由度])],
      "springs": [(节点, 刚度 N/mm)], "dload": ["EALL,GRAV,..."], "delta_t_k": ΔT}"""
    ex = extra or {}
    with open(path, "w") as w:
        w.write("*HEADING\nWenQuest CAE\n*NODE, NSET=NALL\n")
        w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(t, *p) for t, p in zip(ntags, xyz))
        w.write("*ELEMENT, TYPE=C3D10, ELSET=EALL\n")
        w.writelines("{},{}\n".format(i, ",".join(str(int(e[j])) for j in GMSH2CCX_TET10)) for i, e in enumerate(tets, 1))
        if fixed_nodes:
            _nset(w, "FIX", fixed_nodes)
        for k, (nodes, o, d, dofs) in enumerate(cyl_supports, 1):
            _nset(w, f"CYL{k}", nodes)
            a, b = np.asarray(o, float), np.asarray(o, float) + 100 * np.asarray(d, float)
            # 柱坐标系：局部 1 径向、2 切向、3 轴向（CalculiX *TRANSFORM TYPE=C，两点定轴）
            w.write("*TRANSFORM, NSET=CYL{}, TYPE=C\n{}\n".format(k, ",".join(f"{x:.9g}" for x in [*a, *b])))
        for k, (nodes, a, b, _dofs) in enumerate(ex.get("rect", []), 1):
            _nset(w, f"REC{k}", nodes)
            # 直角坐标系：局部 x 沿 a，局部 xy 平面含 b（*TRANSFORM TYPE=R）；对称面 a = 法向
            w.write("*TRANSFORM, NSET=REC{}, TYPE=R\n{}\n".format(k, ",".join(f"{x:.9g}" for x in [*a, *b])))
        for k, (nodes, _vals) in enumerate(ex.get("disp", []), 1):
            _nset(w, f"DSP{k}", nodes)
        eid = len(tets)
        for k, (n, kk) in enumerate(ex.get("springs", []), 1):
            for dof in (1, 2, 3):
                eid += 1
                w.write(f"*ELEMENT, TYPE=SPRING1, ELSET=SP{k}_{dof}\n{eid},{int(n)}\n*SPRING, ELSET=SP{k}_{dof}\n{dof}\n{kk:.9e}\n")
        w.write("*MATERIAL, NAME=M\n*ELASTIC\n{:.9g},{:.9g}\n*DENSITY\n{:.9g}\n".format(
            mat["elastic_modulus_mpa"], mat["poisson_ratio"], mat["density_kg_m3"] * 1e-12))  # kg/m³ → t/mm³
        if ex.get("delta_t_k"):
            w.write("*EXPANSION\n{:.9g}\n".format(mat["thermal_expansion_per_k"]))
        w.write("*SOLID SECTION, ELSET=EALL, MATERIAL=M\n")
        if ex.get("delta_t_k"):
            w.write("*INITIAL CONDITIONS, TYPE=TEMPERATURE\nNALL,20\n")
        w.write(f"*STEP\n*STATIC, SOLVER={SOLVER}\n*BOUNDARY\n")
        if fixed_nodes:
            w.write("FIX,1,3,0\n")
        for k, (_, _, _, dofs) in enumerate(cyl_supports, 1):
            w.writelines(f"CYL{k},{dof},{dof},0\n" for dof in dofs)
        for k, (_, _, _, dofs) in enumerate(ex.get("rect", []), 1):
            w.writelines(f"REC{k},{dof},{dof},0\n" for dof in dofs)
        for k, (_, vals) in enumerate(ex.get("disp", []), 1):
            w.writelines(f"DSP{k},{dof},{dof},{v:.9g}\n" for dof, v in sorted(vals.items()))
        if nodal_forces:
            w.write("*CLOAD\n")
            for n, f in nodal_forces.items():
                for d in range(3):
                    if abs(f[d]) > 0:
                        w.write(f"{int(n)},{d + 1},{f[d]:.9g}\n")
        if ex.get("dload"):
            w.write("*DLOAD\n" + "".join(x + "\n" for x in ex["dload"]))
        if ex.get("delta_t_k"):
            w.write("*TEMPERATURE\nNALL,{:.9g}\n".format(20 + float(ex["delta_t_k"])))
        w.write("*NODE FILE\n{}\n*EL FILE\nS\n*END STEP\n".format("U,RF" if reactions else "U"))


def read_frd(path):
    """CalculiX .frd（文本）里的节点位移 DISP 和节点应力 STRESS"""
    disp, stress, _ = read_frd_rf(path)
    return disp, stress


def read_frd_rf(path):
    """同 read_frd，另返回节点反力 FORC（*NODE FILE 里要求了 RF 时才有）"""
    disp, stress, forc, block = {}, {}, {}, None
    with open(path, errors="replace") as f:
        for line in f:
            if line.startswith(" -4"):
                name = line.split()[1]
                block = {"DISP": disp, "STRESS": stress, "FORC": forc}.get(name)
                continue
            if block is None:
                continue
            if line.startswith(" -3"):
                block = None
                continue
            if line.startswith(" -1"):
                nid = int(line[3:13])
                vals = [float(line[13 + 12 * i:25 + 12 * i]) for i in range((len(line.rstrip()) - 13) // 12)]
                block[nid] = vals
    return disp, stress, forc


def von_mises(s):
    sxx, syy, szz, sxy, syz, szx = s[:6]
    return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2) + 3 * (sxy ** 2 + syz ** 2 + szx ** 2))


PENALTY_FACTOR = 10.0     # 接触罚刚度 = PENALTY_FACTOR × E / h（N/mm³）
SOLVER = os.environ.get("FAP_CCX_SOLVER", "SPOOLES")
ITERATIVE = "ITERATIVE SCALING"   # ADR-0249 F2-9：ITERATIVE CHOLESKY 停得早，应力误差可达千分之几（线索 #48）
# 求解器内存估算（ADR-0093 补充十二第 5 步；CalculiX 2.21、二阶四面体，本机实测标定，见施工记录）：
# 直接法 SPOOLES ≈ A·(节点数 / 1e4)^B MB；迭代法（预条件共轭梯度）≈ C + D·(节点数 / 1e4) MB
MEM_SPOOLES = (206.0, 1.35)
MEM_ITERATIVE = (40.0, 43.0)
MEM_DIRECT_SHARE = 0.9               # 直接法估计值（标定时偏高约 5 %）不超过可用内存的九成就用直接法（快、多核）
MEM_SHARE = 0.7                      # 放不下直接法时，迭代法估计值不超过七成才用


class _Held:
    """拿着锁，可中途先放（gmsh 锁只管划网格那一段）；出 with 时没放的再放"""

    def __init__(self, lock):
        self.lock, self.on = lock, False

    def __enter__(self):
        self.lock.acquire()
        self.on = True
        return self

    def release(self):
        if self.on:
            self.on = False
            self.lock.release()

    def __exit__(self, *exc):
        self.release()
        return False


def interactive_flag() -> bool:
    return bool(getattr(_interactive, "on", False))


def run_in_thread_like_me(fn):
    """把当前线程的“界面里算（不设时限）”标记带到工作线程（并排算第 2、3 层用）"""
    on = interactive_flag()

    def wrapped(*a, **k):
        _interactive.on = on
        try:
            return fn(*a, **k)
        finally:
            _interactive.on = False
            stage(None)
    return wrapped


def _crashed(r) -> bool:
    """求解器不是正常报错、而是被杀或崩溃：POSIX 是负的信号号；Windows 是 0xC0000000 起的异常码（如 0xC0000005 访问冲突）"""
    rc = r.returncode
    return rc < 0 or (rc >= 0xC0000000 and "*ERROR" not in (r.stdout or ""))


def _set_solver(inp_path: str, solver: str) -> None:
    """把 job.inp 里 *STATIC 那一行的求解器换掉"""
    with open(inp_path, encoding="utf-8") as f:
        text = f.read()
    text = re.sub(r"^\*STATIC[^\n]*", f"*STATIC, SOLVER={solver}", text, count=1, flags=re.MULTILINE | re.IGNORECASE)
    with open(inp_path, "w", encoding="utf-8") as f:
        f.write(text)


def _probe_runs(ccx, tmp, solvers, setup) -> dict:
    out = {}
    for sv in solvers:
        _set_solver(os.path.join(tmp, "job.inp"), sv)
        r = _ccx(ccx, tmp, setup.get("time_limit_s", TIME_LIMIT_S))
        ok = r.returncode == 0 and "*ERROR" not in r.stdout
        out[sv] = {"seconds": round(r.seconds, 3), "peak_mb": round(r.peak_mb, 1) if r.peak_mb else None, "ok": ok}
    return out


def estimate_mb(solver: str, n_nodes: int) -> float:
    x = n_nodes / 1e4
    if solver == "SPOOLES":
        return MEM_SPOOLES[0] * x ** MEM_SPOOLES[1]
    return MEM_ITERATIVE[0] + MEM_ITERATIVE[1] * x


def available_mb() -> float | None:
    """可用内存（MB）：Linux 读 /proc/meminfo 的 MemAvailable；其他系统有 psutil 就用；都没有返回 None（不估）"""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    try:
        import psutil

        return psutil.virtual_memory().available / 2 ** 20
    except ImportError:
        return None


def pick_solver(n_nodes: int, iterative_ok: bool, avail: float | None = None) -> tuple[str, str]:
    """选求解器：环境变量 FAP_CCX_SOLVER 指定了就用它；否则直接法放得下就用直接法，放不下而这一步能用迭代法就改用迭代法，
    都放不下就算前报出来（不让系统杀进程）。迭代法只用于线性静力（模态、屈曲、接触、非线性要直接法）"""
    if os.environ.get("FAP_CCX_SOLVER"):
        return os.environ["FAP_CCX_SOLVER"], f"用环境变量 FAP_CCX_SOLVER 指定的 {os.environ['FAP_CCX_SOLVER']}"
    avail = available_mb() if avail is None else avail
    es = estimate_mb("SPOOLES", n_nodes)
    if avail is None or es <= MEM_DIRECT_SHARE * avail:
        return "SPOOLES", ""
    ei = estimate_mb(ITERATIVE, n_nodes)
    if iterative_ok and ei <= MEM_SHARE * avail:
        return ITERATIVE, (f"直接法估计要 {es:.0f} MB，超过本机可用内存 {avail:.0f} MB 的九成，改用迭代法"
                           f"（ITERATIVE SCALING，对角缩放预条件共轭梯度，估计 {ei:.0f} MB；应力与直接法差 < 1e-4 有测试）")
    need = ei if iterative_ok else es
    raise TooBig(f"{n_nodes} 个节点估计要 {need:.0f} MB 内存，本机可用 {avail:.0f} MB：请把网格尺寸调大，或换内存更大的机器")
SUPPORT_DOFS = {"radial": 1, "tangential": 2, "axial": 3}
SUPPORTS = ("fixed", "cyl_support", "displacement", "symmetry", "elastic_support", "point_spring", "remote_displacement")
BODY_LOADS = ("gravity", "centrifugal", "temperature")


def _mean_edge(tris, P) -> float:
    """面三角形（角点前三列）的平均边长 mm"""
    T = np.asarray(tris)[:, :face_corners(tris)]
    if not len(T):
        return math.inf
    X = np.array([[P[int(n)] for n in t] for t in T], float)
    return float(np.mean(np.linalg.norm(X - np.roll(X, 1, axis=1), axis=2)))


BEARING_BAND_MM = 1.0


def bearing_band(l: dict) -> float | None:
    """ADR-0249 F2-4：柱面支承不限切向（= 当轴承用）时，缺省只限轴承位中间宽 1 mm 的一圈（线索 #51：整个轴承位都限径向
    相当于把轴夹死，LS-101 上轴一阶频率高 41 %）。显式写 band_mm: 0 仍是整个面"""
    if "band_mm" in l:
        return l["band_mm"]
    return None if "tangential" in (l.get("dofs") or ["radial"]) else BEARING_BAND_MM


def band_nodes(nodes, P, o, d, band_mm):
    """轴承支承只限制轴承位中间宽 band_mm（建议 1 mm）的一圈（第 11 轮《机械设计》）：整个轴承位都限径向，相当于把轴夹住、不让它在
    轴承里转一点角度，弯曲刚度和固有频率都会偏高；单列深沟球轴承更接近“铰支”。band_mm 为空或 0 = 整个面（原来的做法）"""
    if not band_mm:
        return nodes
    zs = {n: float(np.dot(P[n] - o, d)) for n in nodes}
    mid = (min(zs.values()) + max(zs.values())) / 2
    gaps = sorted(abs(z - mid) for z in zs.values())
    thr = max(float(band_mm) / 2, gaps[min(11, len(gaps) - 1)])       # 网格粗时一圈里节点少：至少留 12 个
    keep = {n for n, z in zs.items() if abs(z - mid) <= thr + 1e-9}
    return keep or nodes


def _axis(l):
    o = np.array(l["axis"]["origin"], float)
    d = np.array(l["axis"]["dir"], float)
    return o, d / np.linalg.norm(d)


def solve(step_path, setup, ccx, workdir=None):
    """线性静力（单个实体）。返回 (统计, 表面结果, 全部节点应力)。多个实体、连接见 solve_bodies。

    支承：fixed（三个方向都固定）；cyl_support（圆柱面，按柱坐标限制 radial 径向 / tangential 转动 / axial 轴向——
    轴承一般限径向，止推的那个再限轴向，联轴器限转动）。
    约束面附近应力受边界条件影响（圣维南原理），“评估最大应力”不计约束面 1.5 个网格尺寸以内的点；云图照常显示。"""
    body = {"id": "b1", "step_path": step_path, "material": setup["material"], "loads": setup.get("loads") or [],
            "refine_faces": setup.get("refine_faces")}
    return solve_bodies([body], setup, ccx, workdir)


def _renumber(loads, body, crk) -> tuple[list, dict]:
    """开裂纹后几何重编了号：载荷、支承、连接、加密用的面号边号换成新的"""
    f2, e2 = crk["faces"], crk["edges"]

    def faces(fs):
        bad = [f for f in fs if f not in f2]
        if bad:
            raise ValueError(f"实体 {body['id']} 没有这些面：{bad}")
        return [n for f in fs for n in f2[f]]
    out = []
    for l in loads:
        l = dict(l)
        if l.get("faces"):
            l["faces"] = faces(l["faces"])
        if l.get("edges"):
            bad = [e for e in l["edges"] if not e2.get(e)]
            if bad:
                raise ValueError(f"裂纹切开了加载荷或支承的边 {bad}：把裂纹挪开，或者改加在面上")
            l["edges"] = [n for e in l["edges"] for n in e2[e]]
        out.append(l)
    return out, {**body, "refine_faces": faces(body.get("refine_faces") or []), "connection_faces": faces(body.get("connection_faces") or [])}


def _prep_body(gmsh, body, setup, tmp):
    """一个实体：读 STEP、划网格、处理它的支承和载荷。节点编号是这一个实体自己的（之后统一加偏移）"""
    mat = body["material"]
    loads = body.get("loads") or []
    load_step(gmsh, body["step_path"], tmp)
    crk = None
    if body.get("crack") and not setup.get("rigid_check"):        # 开裂纹（细则-F16）：面号、边号会变，把载荷、支承换到新号上
        crk = CK.imprint(gmsh, body["crack"], float(setup.get("crack_coarsen") or 1.0))
        loads, body = _renumber(loads, body, crk)
    all_faces = [t for _, t in gmsh.model.getEntities(2) if crk is None or t != crk["face"]]
    conn_faces = sorted(set(body.get("connection_faces") or []))
    used = sorted({f for l in loads for f in l.get("faces") or []} | set(conn_faces))
    bad = [f for f in used if f not in all_faces]
    if bad:
        raise ValueError(f"实体 {body['id']} 没有这些面：{bad}")
    all_edges = [t for _, t in gmsh.model.getEntities(1)]
    bad = sorted({e for l in loads for e in l.get("edges") or [] if e not in all_edges})
    if bad:
        raise ValueError(f"实体 {body['id']} 没有这些边：{bad}")
    size = body.get("size_mm") or (setup.get("mesh") or {}).get("size_mm")
    if setup.get("rigid_check"):                                  # 算前约束检测（ADR-0201 F1-5）：粗网格就够，不按载荷面加密
        size = None
    # 接触面不自动加密：面-面接触的接触单元数随两面三角形数的乘积增长，加密后一次迭代要十几秒（要加密用 refine_faces）
    # 夹具接触迭代（ADR-0184）里片上的力已由 refine_balls 在片附近加密；不再加密它整个面——否则“只夹紧”（不带切削力）与“全部载荷”
    # 两次的网格不一样，位移不能相减
    skip = (*SUPPORTS, "mass") + (("patch_force",) if setup.get("contact_iteration") else ())
    fine = [f for l in loads if l["type"] not in skip for f in l.get("faces") or []] + list(body.get("refine_faces") or [])
    if setup.get("rigid_check") or crk is not None:                # 裂纹计算只看前缘：载荷面不加密，一条寿命要算十来遍
        fine = []
    div = 10 if setup.get("rigid_check") and not setup.get("rigid_check_fine") else 30
    refine, balls = setup.get("refine"), setup.get("refine_balls")
    sc = float(setup.get("probe_scale") or 1.0)       # 试算网格（细则-F3 第二节第 3 条）：各处尺寸都放大 sc 倍
    if sc != 1.0:
        size = size * sc if size else None
        div = div / sc
        refine = dict(refine, size_mm=refine["size_mm"] * sc) if refine else None
        balls = [dict(b, size_mm=b["size_mm"] * sc) for b in balls] if balls else balls
    msh = setup.get("mesh") or {}
    hexes, sweep_info = None, None
    if msh.get("element") == "hex" and not setup.get("rigid_check"):    # 扫掠六面体（细则-F5 决定 1，ADR-0267）
        from analysis.fea import sweep
        bb = gmsh.model.getBoundingBox(-1, -1)
        hh = size or math.dist(bb[:3], bb[3:]) / div
        try:
            ntags, xyz, hexes, sweep_info = sweep.mesh(gmsh, hh, msh.get("hex_type", "C3D20R"),
                                                       refine=refine, balls=balls)
        except sweep.NotSweepable as e:
            sweep_info = {"not_sweepable": str(e)}
            gmsh.model.mesh.clear()
            load_step(gmsh, body["step_path"], tmp)                  # 扫掠试过、改过模型：重新读，退回四面体
    if hexes is None:
        ntags, xyz, tets = mesh_step(gmsh, body["step_path"], size, fine, setup.get("max_elements", MAX_ELEMENTS), refine=refine, balls=balls,
                                      size_div=div, size_field=body.get("size_field"), crack=crk,
                                      curvature=CURVATURE if setup.get("rigid_check") else msh.get("curvature_elements", CURVATURE))
        organic = SM.load(body.get("step_path")) if crk is None else None
        if organic is not None:                                   # 拓扑优化出来的小平面实体：节点挪到光滑面上（细则-F21）
            ntags, xyz, tets, _moved = SM.move(gmsh, organic, tets)
        qual = quality(gmsh)
        if crk is not None:
            CK.open_up(gmsh, crk)
            ntags, xyz, _ = gmsh.model.mesh.getNodes()
            ntags, xyz = np.asarray(ntags, np.int64), np.asarray(xyz, float).reshape(-1, 3)
            et, _g, en = gmsh.model.mesh.getElements(3)
            tets = np.asarray(en[list(et).index(11)], np.int64).reshape(-1, 10)
    else:
        from analysis.fea import sweep
        tets = np.zeros((0, 10), np.int64)
        qual = sweep.quality(gmsh)
        if setup.get("max_elements") and len(hexes) > setup["max_elements"]:
            raise TooBig(f"网格 {len(hexes)} 个单元，超过上限 {setup['max_elements']}：请把网格尺寸调大")
    h = float(gmsh.option.getNumber("Mesh.MeshSizeMax"))
    P = {int(t): p for t, p in zip(ntags, xyz)}
    fixed, cyl, forces, constrained = set(), [], {}, set()
    dsp, rect, springs, dload = [], [], [], []
    dsprings, pinfo, coarse_loads = [], {}, []         # 点弹簧（ADR-0184）：(节点, 方向, 刚度, 接触名, n/t)；各点的信息；网格粗的片上的力
    sup_dofs = []                                      # 各支承：(设置, 节点, 限制的整体自由度)——报各支承的反力
    sections = []                                      # 平面固定支承的截面几何（ADR-0249 F2-8：薄膜 + 弯曲）
    body_f, delta_t = {}, 0.0                          # 体力的等效节点力（只用于核对平衡）
    masses = {}                                        # 附加质量：节点 → t
    rho = mat["density_kg_m3"] * 1e-12

    def add(d):
        for n, f in d.items():
            forces[n] = forces.get(n, 0) + f

    def moment_traction(pts, o, d, T):
        # 切向面力 τ = T·r⊥ / J，J = ∫ r⊥² dA：合力矩正好是 T（右手定则绕 d）
        def arm(x):
            return (x - o) - ((x - o) @ d)[:, None] * d
        J = float(pts.w @ (arm(pts.x) ** 2).sum(1))
        return lambda x, n: T / J * np.cross(d, arm(x))

    def rigid_moment_traction(pts, c, M):
        # 力矩载荷（含远端载荷搬来的力矩）：面力 t = ω × r，r 从面形心 c 量起，ω = K⁻¹M，K = ∫(|r|²I − rrᵀ)dA。
        # 合力 = ω × ∫r dA = 0，合力矩 = Kω = M——任意方向都精确（细则-F4 第七节第 6 条：旧做法“绕力矩方向的扭矩”
        # 只在力矩沿面法向或面的惯性主轴时对，斜向时合力矩偏了，例：20×20 面加 (1000, 0, 500) 得到 (833, 0, 833)）
        r = pts.x - c
        K = float(pts.w @ (r ** 2).sum(1)) * np.eye(3) - (r * pts.w[:, None]).T @ r
        if np.linalg.cond(K) > 1e12:
            raise ValueError("加力矩的面太窄，传不了这个方向的力矩：换一个更宽的面")
        w = np.linalg.solve(K, M)
        return lambda x, n: np.cross(w, x - c)
    face_t, field = {}, None                           # 按面给温度、带入的温度场（细则-F11 决定 4）
    for l in loads:
        t = l["type"]
        if t == "face_temperature":
            ns = {int(n) for f in l["faces"] for n in face_tris(gmsh, f).ravel()}
            if not ns:
                from analysis.fea import safety
                raise safety.no_nodes(l.get("id") or t, l["faces"])
            face_t.update({n: float(l["temperature_c"]) for n in ns})
            continue
        if t == "temperature_field":
            field = l
            continue
        if t in BODY_LOADS:
            if t == "gravity":
                acc = np.array(l["acceleration_mm_s2"], float)
                g = float(np.linalg.norm(acc))
                if g:
                    dload.append("{{elset}},GRAV,{:.9g},{:.9g},{:.9g},{:.9g}".format(g, *(acc / g)))
                    for n, f in body_nodal(gmsh, rho, accel=acc).items():
                        body_f[n] = body_f.get(n, 0) + f
            elif t == "centrifugal":
                o, d = _axis(l)
                w2 = (float(l["speed_rpm"]) * 2 * math.pi / 60) ** 2
                dload.append("{{elset}},CENTRIF,{:.9g},{:.9g},{:.9g},{:.9g},{:.9g},{:.9g},{:.9g}".format(w2, *o, *d))
                for n, f in body_nodal(gmsh, rho, omega2=w2, o=o, d=d).items():
                    body_f[n] = body_f.get(n, 0) + f
            else:
                if not mat.get("thermal_expansion_per_k"):
                    raise ValueError("材料缺线膨胀系数，不能加温度载荷")
                delta_t += float(l["delta_t_k"])
            continue
        if l.get("edges"):
            nodes = set().union(*(edge_nodes(gmsh, e) for e in l["edges"]))
            tris = np.zeros((0, 6), np.int64)
        else:
            tris = np.concatenate([face_tris(gmsh, f) for f in l["faces"]]) if l.get("faces") else np.zeros((0, 6), np.int64)
            nodes = {int(n) for n in tris.ravel()}
        if not nodes:                                      # ADR-0201 F1-4：没落到节点上的支承、载荷不悄悄丢掉
            from analysis.fea import safety
            raise safety.no_nodes(l.get("name") or l.get("id") or t, l.get("faces") or l.get("edges") or "没有给面")
        if t == "fixed":
            sup_dofs.append((l, set(nodes), (1, 2, 3)))
            fixed |= nodes
            constrained |= nodes
            sec = _section(tris, P)
            if sec:
                sections.append({"l": l, **sec})
            continue
        if t == "cyl_support":
            o, d = _axis(l)
            dofs = sorted({SUPPORT_DOFS[k] for k in l.get("dofs") or ["radial"]})
            band = bearing_band(l)
            nodes = band_nodes(nodes, P, o, d, band)
            if band and 3 in dofs and len(dofs) > 1:
                # 铰支的止推：轴向只限一个节点（只消除沿轴线的刚体移动）；整圈都限轴向会把截面夹住、不让它转角
                n0 = min(nodes)
                cyl.append((nodes - {n0}, o, d, [x for x in dofs if x != 3]))
                cyl.append(({n0}, o, d, dofs))
            else:
                cyl.append((nodes, o, d, dofs))
            sup_dofs.append((l, set(nodes), (1, 2, 3)))         # 局部坐标的约束：反力整个算给它
            constrained |= nodes
            continue
        if t == "displacement":
            vals = {i + 1: float(l[k]) for i, k in enumerate(("ux_mm", "uy_mm", "uz_mm")) if k in l}
            dsp.append((nodes, vals))
            sup_dofs.append((l, set(nodes), tuple(vals)))
            if not _sliding(tris, P, vals):
                constrained |= nodes
            continue
        if t == "symmetry":
            ns = tri_points(tris, P).n
            m = ns.mean(0)
            m /= np.linalg.norm(m)
            if np.min(np.abs(ns @ m)) < 1 - 1e-6:
                if len(l["faces"]) > 1:                    # ADR-0249 F2-6（线索 #62(4)）：几个面各自是平面、但不共面
                    raise ValueError("对称面 {} 不在同一个平面上：请每个对称面单独写一项".format(l["faces"]))
                raise ValueError("对称面必须是平面：面 {} 不是".format(l["faces"]))
            ax = int(np.argmax(np.abs(m)))
            if abs(m[ax]) > 1 - 1e-9:                         # 与坐标轴平行：直接限该方向
                dsp.append((nodes, {ax + 1: 0.0}))
                sup_dofs.append((l, set(nodes), (ax + 1,)))
            else:
                b = np.cross(m, [1, 0, 0] if abs(m[0]) < 0.9 else [0, 1, 0])
                rect.append((nodes, m, b, [1]))
                sup_dofs.append((l, set(nodes), (1, 2, 3)))
            # 对称面不是真支承（面上应力就是整体结构内部的应力），不计入评估时排除的“约束面”——
            # 《有限元》书第 41 章线索第 35 条（问渠 CAD 0.3.6 细则 B2）：原来排除了对称面 1.5h，带孔板的孔边最大应力被漏掉
            continue
        if t == "remote_displacement":                     # 远端约束（细则-F19）：由 remote.build 连到面上
            constrained |= {int(n) for n in np.unique(tris)}
            continue
        if t == "mass" and l.get("point_mm") is not None:  # 质心在面外的附加质量：质点由 remote.build 建；重量按静力等效分到面上
            F = float(l["mass_t"]) * sum((np.array(x["acceleration_mm_s2"], float) for x in loads if x["type"] == "gravity"), np.zeros(3))
            if l.get("behavior") == "rigid":
                constrained |= {int(n) for n in np.unique(tris)}
            if np.linalg.norm(F):
                area, cen, _n = face_area_centroid(tris, P)
                pts = tri_points(tris, P)
                add(consistent_loads(tris, P, lambda x, n, v=F, A=area: v / A, pts))
                M = np.cross(np.array(l["point_mm"], float) - cen, F)
                if np.linalg.norm(M):
                    add(consistent_loads(tris, P, rigid_moment_traction(pts, cen, M), pts))
            continue
        if t == "mass":                                    # 附加质量：按节点面积分（ADR-0093 补充十）
            na = {n: a for n, a in nodal_areas(tris, P).items() if a > 0}
            tot = sum(na.values())
            for n, a in na.items():
                masses[n] = masses.get(n, 0.0) + float(l["mass_t"]) * a / tot
            continue
        if t == "point_spring":
            nv = np.asarray(l["direction"], float)
            if abs(float(np.linalg.norm(nv)) - 1.0) > 1e-6:
                raise ValueError(f"点弹簧 {l['name']} 的 direction 要是单位向量")
            if l.get("compression_only", True) and not setup.get("contact_iteration"):
                raise ValueError(f"点弹簧 {l['name']} 只推不拉：要用 analysis.fea.fixture_contact 迭代算（直接算要写 compression_only: false）")
            if l["name"] in {x[3] for x in dsprings}:
                raise ValueError(f"点弹簧重名：{l['name']}")
            if float(np.dot(nv, patch_normal(tris, P, l["point_mm"], l["radius_mm"]))) > -0.99:
                raise ValueError(f"点弹簧 {l['name']} 的 direction 要沿接触法向指向零件内部（与小片处的外法线反向，夹角 8° 以内）")
            wts, coarse, offset = patch_nodes(tris, P, l["point_mm"], l["radius_mm"], springs=True)
            kn, kt = float(l["normal_stiffness_n_per_mm"]), l.get("tangential_stiffness_n_per_mm")
            t1, t2 = _tangents(nv)
            for n, wgt in wts.items():
                if wgt <= 0:                                       # 二阶三角形的角点分摊面积为 0：不挂弹簧
                    continue
                dsprings.append((n, nv, kn * wgt, l["name"], "n"))
                if kt:
                    dsprings.append((n, t1, float(kt) * wgt, l["name"], "t"))
                    dsprings.append((n, t2, float(kt) * wgt, l["name"], "t"))
            if l.get("preload_n"):
                raise ValueError(f"点弹簧 {l['name']} 带预载：要分两步算（先当力、再锁成弹簧，叠加），用 analysis.fea.fixture_contact")
            pinfo[l["name"]] = {"nodes": len(wts), "coarse": bool(coarse), "offset": bool(offset), "direction": nv.tolist()}
            constrained |= set(wts)
            continue
        if t == "patch_force":
            wts, coarse, offset = patch_nodes(tris, P, l["point_mm"], l["radius_mm"])
            v = np.array(l["vector_n"], float)
            add({n: v * wgt for n, wgt in wts.items()})
            if coarse or offset:
                coarse_loads.append({"name": l.get("name") or str(l["point_mm"]), "coarse": bool(coarse), "offset": bool(offset)})
            continue
        if t == "elastic_support":
            k = float(l["stiffness_n_per_mm3"])
            springs += [(n, k * a) for n, a in nodal_areas(tris, P).items() if a > 0]
            sup_dofs.append((l, {n for n, a in nodal_areas(tris, P).items() if a > 0}, (1, 2, 3)))
            continue
        area, cen, pts = face_area_centroid(tris, P)
        if t == "force":
            v = np.array(l["vector_n"], float)
            add(consistent_loads(tris, P, lambda x, n, v=v, A=area: v / A, pts))
        elif t == "pressure":
            p = float(l["value_mpa"])
            add(consistent_loads(tris, P, lambda x, n, p=p: -p * n, pts))
        elif t in ("torque", "moment"):
            if t == "moment":
                # 问渠第 66 轮起：对端面加弯矩时面力垂直于面、与到中性轴的距离成正比（梁弯曲的线性正应力分布），
                # 加扭矩时面力在面内、与半径成正比；细则-F4 起斜向（弯 + 扭）也按 ω × r 精确合成
                mv = np.array(l["vector_nmm"], float)
                if not np.linalg.norm(mv):
                    raise ValueError("力矩的大小是 0")
                add(consistent_loads(tris, P, rigid_moment_traction(pts, cen, mv), pts))
            else:
                (o, d), T = _axis(l), float(l["value_nmm"])
                add(consistent_loads(tris, P, moment_traction(pts, o, d, T), pts))
        elif t == "remote_load":
            # 远端载荷（RBE3 式的静力等效分配，不增加刚度）：搬到面形心 C：F 不变，M' = M + (Q − C) × F
            F = np.array(l.get("vector_n") or [0, 0, 0], float)
            M = np.array(l.get("vector_nmm") or [0, 0, 0], float) + np.cross(np.array(l["point_mm"], float) - cen, F)
            if np.linalg.norm(F):
                add(consistent_loads(tris, P, lambda x, n, v=F, A=area: v / A, pts))
            if np.linalg.norm(M):
                add(consistent_loads(tris, P, rigid_moment_traction(pts, cen, M), pts))
            if l.get("behavior") == "rigid":               # 刚性连接把面撑硬：那一圈的应力不可信，和支承面一样不计入评估
                constrained |= {int(n) for n in np.unique(tris)}
        elif t == "bearing_load":
            # 轴承载荷：受压的半圈上 p = p0·cosθ（θ 为“指向面内的法向”与力方向的夹角），p0 由合力 = |F| 定
            o, d = _axis(l)
            F = np.array(l["vector_n"], float)
            fm = float(np.linalg.norm(F))
            if not fm or abs(np.dot(F, d)) > 1e-6 * fm:
                raise ValueError("轴承载荷必须是垂直于轴线的径向力")
            fh = F / fm
            pts = tri_points(tris, P, _T6_TAB_FINE)
            c2 = float(pts.w @ np.maximum(-pts.n @ fh, 0.0) ** 2)
            p0 = fm / c2
            add(consistent_loads(tris, P, lambda x, n, p0=p0, fh=fh: p0 * np.maximum(-n @ fh, 0.0)[:, None] * -n, pts))
        else:
            raise ValueError(f"不认识的载荷类型 {t}")
    temps, temps_src = None, None
    if face_t or field:                                # 节点温度（绝对 ℃）：按面温度 / 温度场 → 稳态热传导插值
        if hexes is not None:
            raise ValueError("六面体网格这一版不能用按面温度、温度场：请改用四面体网格")
        if face_t and field:
            raise ValueError(f"实体 {body['id']} 不能同时按面给温度又带入温度场")
        if delta_t:
            raise ValueError(f"实体 {body['id']} 的均匀温升不能和按面温度、温度场同时用")
        if not mat.get("thermal_expansion_per_k"):
            raise ValueError("材料缺线膨胀系数，不能加温度载荷")
        from analysis.fea import thermal_field as TF
        if setup.get("dry") or setup.get("rigid_check"):    # 只数节点 / 算前约束检测：温度不推动零件，不用插值
            field, face_t = None, {}
            temps = {int(n): 20.0 for n in ntags}
        if field:
            src = TF.load_source(field["source"], field.get("time_s"), field.get("step"))
            bn = {int(n) for f in all_faces for n in face_tris(gmsh, f).ravel()}
            face_t = TF.map_surface(src, {n: P[n] for n in bn}, tol_mm=max(0.05 * h, 0.01))
        if face_t:
            temps = TF.laplace(ntags, xyz, tets, face_t, setup["_ccx"], tmp, tag=str(body["id"]))
            temps_src = "field" if field else "faces"
    if not forces and not dload and not delta_t and not temps and not any(v for _n, vals in dsp for v in vals.values()) \
            and not body.get("passive") and not (setup.get("dynamic") or {}).get("velocity"):
        raise ValueError("还没有加载荷")
    acc_total = sum((np.array(l["acceleration_mm_s2"], float) for l in loads if l["type"] == "gravity"), np.zeros(3))
    if (masses or any(l["type"] == "mass" for l in loads)) and any(l["type"] == "centrifugal" for l in loads):
        raise ValueError("附加质量不能与离心载荷用在同一个实体上（ADR-0093 补充十）")
    if masses and np.any(acc_total):                   # 附加质量的重量按节点加在外载里（t × mm/s² = N）
        add({n: m * acc_total for n, m in masses.items()})
    surf = np.concatenate([surf_rows(face_tris(gmsh, f)) for f in all_faces])
    face_of = np.concatenate([np.full(len(surf_rows(face_tris(gmsh, f))), f) for f in all_faces])
    conn = {f: face_tris(gmsh, f) for f in conn_faces}
    if crk is not None:                                            # 外面仍按原来的面号说话
        back = {n: o for o, ns in crk["faces"].items() for n in ns}
        face_of = np.array([back[int(f)] for f in face_of])
        conn = {o: np.concatenate([conn[n] for n in ns]) for o, ns in crk["faces"].items() if all(n in conn for n in ns)}
    bf = None
    if crk is not None and any(l["type"] in ("gravity", "centrifugal") for l in loads):       # 域积分里的体力项
        ws = [((float(l["speed_rpm"]) * 2 * math.pi / 60) ** 2, *_axis(l)) for l in loads if l["type"] == "centrifugal"]

        def bf(x, g=rho * acc_total, ws=ws):
            return g + sum((rho * w2 * ((x - o) - d * np.dot(x - o, d)) for w2, o, d in ws), np.zeros(3))
    return {"id": body["id"], "crack": crk, "body_density": bf, "mat": mat, "plastic": body.get("plastic"), "ntags": np.asarray(ntags, np.int64), "xyz": xyz, "tets": np.asarray(tets, np.int64),
            "P": P, "fixed": fixed, "cyl": cyl, "dsp": dsp, "rect": rect, "springs": springs, "forces": forces,
            "dsprings": dsprings, "pinfo": pinfo, "coarse_loads": coarse_loads,
            "body_f": body_f, "sup_dofs": sup_dofs, "constrained": constrained, "dload": dload, "delta_t": delta_t, "temps": temps, "temps_src": temps_src,
            "surf": surf, "face_of": face_of, "conn": conn, "h": h, "qual": qual, "masses": masses, "remote": [l for l in loads if RP.is_remote(l)], "sections": sections,
            "mass_t": float(sum(f[0] for f in body_nodal(gmsh, rho, accel=np.array([1.0, 0, 0])).values())) if setup.get("mass_total") else None,
            "hexes": None if hexes is None else np.asarray(hexes, np.int64), "hex_type": msh.get("hex_type", "C3D20R"),
            "sweep": sweep_info}


def _shift(B, off):
    """实体的节点编号整体加 off（多个实体合成一个模型）"""
    if not off:
        return B
    m = lambda ns: {int(n) + off for n in ns}
    B["ntags"] = B["ntags"] + off
    if B.get("crack"):
        B["crack"] = {**B["crack"], "pairs": [(a + off, b + off) for a, b in B["crack"]["pairs"]]}
    B["tets"] = B["tets"] + off
    if B.get("hexes") is not None:
        B["hexes"] = B["hexes"] + off
    B["P"] = {n + off: p for n, p in B["P"].items()}
    B["fixed"] = m(B["fixed"])
    B["constrained"] = m(B["constrained"])
    B["cyl"] = [(m(ns), o, d, dofs) for ns, o, d, dofs in B["cyl"]]
    B["rect"] = [(m(ns), a, b, dofs) for ns, a, b, dofs in B["rect"]]
    B["dsp"] = [(m(ns), v) for ns, v in B["dsp"]]
    B["springs"] = [(int(n) + off, k) for n, k in B["springs"]]
    B["dsprings"] = [(int(n) + off, a, k, name, r) for n, a, k, name, r in B.get("dsprings", [])]
    B["forces"] = {int(n) + off: f for n, f in B["forces"].items()}
    B["body_f"] = {int(n) + off: f for n, f in B["body_f"].items()}
    B["masses"] = {int(n) + off: v for n, v in B.get("masses", {}).items()}
    B["sup_dofs"] = [(l, m(ns), dofs) for l, ns, dofs in B["sup_dofs"]]
    B["surf"] = B["surf"] + off
    B["conn"] = {f: t + off for f, t in B["conn"].items()}
    if B.get("temps"):
        B["temps"] = {int(n) + off: v for n, v in B["temps"].items()}
    return B


# CalculiX C3D10 的四个面（按 CalculiX 的节点次序 1..4）：S1 = 1-2-3、S2 = 1-4-2、S3 = 2-4-3、S4 = 3-4-1
_CCX_FACES = {1: (0, 1, 2), 2: (0, 3, 1), 3: (1, 3, 2), 4: (2, 3, 0)}


def _element_faces(tets_ccx, eid0, tris):
    """面上的三角形 → (单元号, 面号)，用于 *SURFACE TYPE=ELEMENT（接触、绑定的主面）"""
    want = {frozenset(int(x) for x in t[:3]) for t in tris}
    out = []
    for i, e in enumerate(tets_ccx):
        for fn, (a, b, c) in _CCX_FACES.items():
            if frozenset((e[a], e[b], e[c])) in want:
                out.append((eid0 + i + 1, fn))
    return out


_GMSH_MID = {4: (0, 1), 5: (1, 2), 6: (0, 2), 7: (0, 3), 8: (2, 3), 9: (1, 3)}   # gmsh 二阶四面体的边中节点


def _tri6_area_vector(x):
    """六节点曲边三角形（角点 0-2，边中 01、12、20）的面积向量 ∫ ∂x/∂ξ × ∂x/∂η，三点积分（被积函数二次，精确）"""
    x = np.asarray(x, float)
    out = np.zeros(3)
    for xi, eta in ((1 / 6, 1 / 6), (2 / 3, 1 / 6), (1 / 6, 2 / 3)):
        l0 = 1 - xi - eta
        dxi = np.array([-(4 * l0 - 1), 4 * xi - 1, 0, 4 * (l0 - xi), 4 * eta, -4 * eta])
        deta = np.array([-(4 * l0 - 1), 0, 4 * eta - 1, -4 * xi, 4 * xi, 4 * (l0 - eta)])
        out += np.cross(dxi @ x, deta @ x) / 6
    return out


def _bolt_cut(B, bolt, next_id):
    """螺栓预紧截面：按单元形心在截面哪一侧把实体分成两半，截面上的节点复制一份给“上侧”的单元，
    两侧用约束方程连接。返回 (节点对 [(下侧, 上侧)], 截面面积 mm²)，并改写 B 的单元与表面三角形。"""
    p0 = np.asarray(bolt["point_mm"], float)
    d = np.asarray(bolt["axis_dir"], float)
    d = d / np.linalg.norm(d)
    P = B["P"]
    corners = B["tets"][:, :4]
    cen = np.array([np.mean([P[int(n)] for n in e], axis=0) for e in corners])
    up = (cen - p0) @ d > 0
    if up.all() or not up.any():
        raise ValueError(f"螺栓预紧截面没有穿过实体 {B['id']}")
    lo_nodes = {int(n) for n in B["tets"][~up].ravel()}
    up_nodes = {int(n) for n in B["tets"][up].ravel()}
    sec = sorted(lo_nodes & up_nodes)
    dup = {n: next_id + i for i, n in enumerate(sec)}
    t = B["tets"].copy()
    for i in np.nonzero(up)[0]:
        t[i] = [dup.get(int(n), int(n)) for n in t[i]]
    B["tets"] = t
    for n in sec:
        B["P"][dup[n]] = P[n]
    B["ntags"] = np.concatenate([B["ntags"], np.array([dup[n] for n in sec], np.int64)])
    B["xyz"] = np.vstack([B["xyz"], np.array([P[n] for n in sec])])
    sc = np.array([np.mean([P[int(n)] for n in tri[:3]], axis=0) for tri in B["surf"]])
    sup = (sc - p0) @ d > 0
    s2 = B["surf"].copy()
    for i in np.nonzero(sup)[0]:
        s2[i] = [dup.get(int(n), int(n)) for n in s2[i]]
    B["surf"] = s2
    # 截面：下侧单元上角点都在截面节点上的面（截面按单元形心切开，是锯齿状的）。面积取它在垂直于轴线的平面上的投影
    # （按单元外法向带符号相加，锯齿的折返部分正负抵消）；螺栓力由 CalculiX 在这些面上积分应力得到（*SECTION PRINT）
    area = 0.0
    secset = set(sec)
    faces = []
    for i in np.nonzero(~up)[0]:
        e = corners[i]
        mid = {frozenset((int(B["tets"][i][x]), int(B["tets"][i][y]))): int(B["tets"][i][m]) for m, (x, y) in _GMSH_MID.items()}
        for fn, (a, b, c) in _CCX_FACES.items():
            f = [int(e[a]), int(e[b]), int(e[c])]
            if all(x in secset for x in f):
                other = next(int(x) for x in e if int(x) not in f)
                ms = [mid[frozenset((f[0], f[1]))], mid[frozenset((f[1], f[2]))], mid[frozenset((f[2], f[0]))]]
                a6 = _tri6_area_vector([P[x] for x in f + ms])
                if np.dot(np.cross(P[f[1]] - P[f[0]], P[f[2]] - P[f[0]]), P[other] - P[f[0]]) > 0:
                    a6 = -a6
                area += float(np.dot(a6, d))
                faces.append((int(i), fn))
    return [(n, dup[n]) for n in sec], abs(area), d, faces


def _write_multi(path, Bs, conns, bolts, contact, reactions=True, nlgeom=False, buckle=0, sup_sets=(), frequency=0, prestress=False,
                 solver=None, links=(), tref=20.0, superpose=False, accel_dirs=(), dynamic=None, error_print=False, bulk_scale=1.0, creep=None, remote=((), ())):
    """多个实体、连接、螺栓预紧的输入文件（ADR-0093 F3）。tref：无应力（参考）温度 ℃（细则-F11）。
    superpose：螺栓预紧而模型是线性的（没有接触、弹塑性、大变形）时，第二步把调节节点按 0 锁住、只加外载，
    结果由读的一方把两步相加（见 _superpose）。原因：CalculiX 线性静力第二步里，调节节点的非零位移（*BOUNDARY, FIXED 或直接写值）
    传不到弹簧另一端（SPRING2 两端自由度不同），整个结构位移为 0、螺栓力读成 k·u_adj（细则-F11 PR ⑤ 界面验收发现：
    绑定的接头不加载时螺栓力比预紧力大 9 %）；非线性（有接触）时按残差迭代，不受影响"""
    node_t = {}                                                    # 各节点的温度（℃）：均匀温升 = 参考温度 + ΔT，按面温度 / 温度场 = 插值值
    for B in Bs:
        if B.get("temps"):
            node_t.update(B["temps"])
        elif B.get("delta_t"):
            node_t.update({int(n): tref + float(B["delta_t"]) for n in B["ntags"]})
    thermal = bool(node_t)
    with open(path, "w") as w:
        w.write("*HEADING\nWenQuest CAE\n*NODE, NSET=NALL\n")
        for B in Bs:
            w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(t, *B["P"][int(t)]) for t in B["ntags"])
        w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(bl["ref"], *bl["point"]) for bl in bolts)
        gnd = [g for B in Bs for g in B.get("ground", [])]          # 点弹簧的地节点（固定）
        w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(g, *pos) for g, _n, pos, _k in gnd)
        for L in links:                                            # 连接单元的两个辅助节点（相对平移、相对转角），放在连接点
            w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(n, *L["point"]) for n in (L["dt"], L["dr"]) + ((L["adj"],) if L.get("adj") else ()))
        w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(n, *p) for n, p in RP.points(*remote))      # 远端点、合成惯量的质点（细则-F19）
        if (dynamic or {}).get("_floor"):
            w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(n, *p) for n, p in zip(dynamic["_floor"]["nodes"], dynamic["_floor"]["points"], strict=True))
        lbolts = [L for L in links if L.get("adj")]                 # 螺栓连接（细则-F11）：调节节点
        eid = 0
        for k, B in enumerate(Bs, 1):
            B["eid0"] = eid
            if B.get("hexes") is not None:                          # 扫掠六面体（细则-F5）
                from analysis.fea import sweep
                hx = B["hexes"]
                w.write(f"*ELEMENT, TYPE={B['hex_type']}, ELSET=B{k}\n")
                order = sweep.GMSH2CCX_HEX20 if hx.shape[1] == 20 else list(range(8))
                B["ccx"] = [[int(e[j]) for j in order] for e in hx]
                w.writelines("{},{},\n{}\n".format(eid + i, ",".join(map(str, e[:15])), ",".join(map(str, e[15:])))   # 一行最多 16 个数
                             if len(e) > 15 else "{},{}\n".format(eid + i, ",".join(map(str, e))) for i, e in enumerate(B["ccx"], 1))
                eid += len(hx)
                continue
            w.write(f"*ELEMENT, TYPE=C3D10, ELSET=B{k}\n")
            B["ccx"] = [[int(e[j]) for j in GMSH2CCX_TET10] for e in B["tets"]]
            w.writelines("{},{}\n".format(eid + i, ",".join(map(str, e))) for i, e in enumerate(B["ccx"], 1))
            eid += len(B["tets"])
        w.write("*ELSET, ELSET=EALL\n" + ",".join(f"B{k}" for k in range(1, len(Bs) + 1)) + "\n")
        for j, (g, n, _pos, kk) in enumerate(gnd, 1):                   # 点弹簧：节点到地节点的轴向弹簧（只沿这条线）
            eid += 1
            w.write(f"*ELEMENT, TYPE=SPRINGA, ELSET=PS{j}\n{eid},{n},{g}\n*SPRING, ELSET=PS{j}\n\n{kk:.9e}\n")
        if gnd:
            _nset(w, "GND", [g for g, *_ in gnd])
        j = 0
        for B in Bs:                                               # 附加质量：每个节点一个 MASS 单元（不在 EALL 里，不受 GRAV）
            for n, m in sorted(B.get("masses", {}).items()):
                eid += 1
                j += 1
                w.write(f"*ELEMENT, TYPE=MASS, ELSET=MS{j}\n{eid},{n}\n*MASS, ELSET=MS{j}\n{m:.9g}\n")
        fixed = set().union(*(B["fixed"] for B in Bs))
        cyl = [c for B in Bs for c in B["cyl"]]
        rect = [c for B in Bs for c in B["rect"]]
        dsp = [c for B in Bs for c in B["dsp"] if c[0]]
        springs = [c for B in Bs for c in B["springs"]]
        if fixed:
            _nset(w, "FIX", fixed)
        for k, (nodes, o, d, _dofs) in enumerate(cyl, 1):
            _nset(w, f"CYL{k}", nodes)
            a, b = np.asarray(o, float), np.asarray(o, float) + 100 * np.asarray(d, float)
            w.write("*TRANSFORM, NSET=CYL{}, TYPE=C\n{}\n".format(k, ",".join(f"{x:.9g}" for x in [*a, *b])))
        for k, (nodes, a, b, _dofs) in enumerate(rect, 1):
            _nset(w, f"REC{k}", nodes)
            w.write("*TRANSFORM, NSET=REC{}, TYPE=R\n{}\n".format(k, ",".join(f"{x:.9g}" for x in [*a, *b])))
        for k, (nodes, _vals) in enumerate(dsp, 1):
            _nset(w, f"DSP{k}", nodes)
        for k, (n, kk) in enumerate(springs, 1):
            for dof in (1, 2, 3):
                eid += 1
                w.write(f"*ELEMENT, TYPE=SPRING1, ELSET=SP{k}_{dof}\n{eid},{int(n)}\n*SPRING, ELSET=SP{k}_{dof}\n{dof}\n{kk:.9e}\n")
        # 连接单元（细则-F4 决定 6、第七节偏差 2）：辅助节点的三个自由度由约束方程定义为两组面的相对运动，再挂弹簧
        for j, L in enumerate(links, 1):
            w.write("*EQUATION\n" + "\n".join(LK.equation_lines(L, L["dt"], L["dr"])) + "\n")
            for i, kk in enumerate(L["k"]):
                if kk and L.get("adj") and i == 2:                 # 螺栓的轴向弹簧：一端是相对轴向位移，另一端是调节节点
                    eid += 1
                    w.write(f"*ELEMENT, TYPE=SPRING2, ELSET=LK{j}_3\n{eid},{L['dt']},{L['adj']}\n"
                            f"*SPRING, ELSET=LK{j}_3\n3,1\n{kk:.9e}\n")
                elif kk:
                    eid += 1
                    node, dof = (L["dt"], i + 1) if i < 3 else (L["dr"], i - 2)
                    w.write(f"*ELEMENT, TYPE=SPRING1, ELSET=LK{j}_{i + 1}\n{eid},{node}\n"
                            f"*SPRING, ELSET=LK{j}_{i + 1}\n{dof}\n{kk:.9e}\n")
        txt, eid = RP.cards(*remote, eid)
        w.write(txt)
        floor = (dynamic or {}).get("_floor")
        if floor:                                                  # 跌落的地面（细则-F20）
            txt, eid = DP.cards(floor, Bs, eid, _element_faces, _nset)
            w.write(txt)
        # 连接
        for k, c in enumerate(conns, 1):
            Ba, Bb = Bs[c["a_body"]], Bs[c["b_body"]]
            ta = np.concatenate([Ba["conn"][f] for f in c["a_faces"]])
            tb = np.concatenate([Bb["conn"][f] for f in c["b_faces"]])
            if c["type"] == "bonded" and _mean_edge(tb, Bb["P"]) < _mean_edge(ta, Ba["P"]):
                # ADR-0249 F2-3：绑定的从面取网格细的一侧（粗的作从面，细侧节点不受约束，交界应力可错 2.6 倍；线索 #50）
                Ba, Bb, ta, tb = Bb, Ba, tb, ta
                c["slave_side"] = "b"
            sb = _element_faces(Bb["ccx"], Bb["eid0"], tb)
            w.write(f"*SURFACE, NAME=M{k}, TYPE=ELEMENT\n" + "".join(f"{e},S{f}\n" for e, f in sb))
            if c["type"] == "bonded":
                _nset(w, f"SN{k}", {int(n) for n in ta.ravel()})
                w.write(f"*SURFACE, NAME=S{k}, TYPE=NODE\nSN{k}\n")
                w.write("*TIE, NAME=T{}, POSITION TOLERANCE={:.9g}\nS{},M{}\n".format(k, c["tolerance_mm"], k, k))
            else:
                sa = _element_faces(Ba["ccx"], Ba["eid0"], ta)
                w.write(f"*SURFACE, NAME=S{k}, TYPE=ELEMENT\n" + "".join(f"{e},S{f}\n" for e, f in sa))
                w.write(f"*CONTACT PAIR, INTERACTION=I{k}, TYPE=SURFACE TO SURFACE\nS{k},M{k}\n")
                w.write("*SURFACE INTERACTION, NAME=I{}\n*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=LINEAR\n{:.9g}\n".format(
                    k, c["penalty"]))
                if c.get("mu"):
                    w.write("*FRICTION\n{:.9g},{:.9g}\n".format(c["mu"], c["stick_slope"]))
        # 螺栓预紧：上侧 − 下侧的法向相对位移 = 参考节点的位移（第 1 自由度）；切向两侧一起动
        if bolts:
            w.write("*EQUATION\n")
        for bl in bolts:
            d = bl["dir"]
            t1 = np.cross(d, [1, 0, 0] if abs(d[0]) < 0.9 else [0, 1, 0])
            t1 /= np.linalg.norm(t1)
            t2 = np.cross(d, t1)
            dofs = list(np.argsort(-np.abs(d)))                    # 上侧节点的被消去自由度：三个方程各用一个
            dep = [dofs[0]]
            for v in (t1, t2):
                rest = [i for i in np.argsort(-np.abs(v)) if i not in dep]
                dep.append(rest[0])
            for lo, up in bl["pairs"]:
                for v, j, ref in ((d, dep[0], True), (t1, dep[1], False), (t2, dep[2], False)):
                    terms = [(up, j + 1, v[j])] + [(up, i + 1, v[i]) for i in range(3) if i != j and abs(v[i]) > 1e-12]
                    terms += [(lo, i + 1, -v[i]) for i in range(3) if abs(v[i]) > 1e-12]
                    if ref:
                        terms.append((bl["ref"], 1, -1.0))
                    w.write(f"{len(terms)}\n" + ",".join("{},{},{:.12g}".format(*x) for x in terms) + "\n")
            _nset(w, f"BREF{bl['k']}", {bl["ref"]})
            e0 = Bs[bl["body"]]["eid0"]
            w.write(f"*SURFACE, NAME=BS{bl['k']}, TYPE=ELEMENT\n" + "".join(f"{e0 + i + 1},S{fn}\n" for i, fn in bl["faces"]))
        for k, B in enumerate(Bs, 1):
            m = B["mat"]
            et = materials.table_points(m, "elastic_modulus_mpa") if thermal else []
            if m.get("hyper"):                                     # 超弹性（细则-F14 决定 1）
                w.write(f"*MATERIAL, NAME=M{k}\n" + HY.card(m, bulk_scale)
                        + ("*DENSITY\n{:.9g}\n".format(m["density_kg_m3"] * 1e-12) if m["density_kg_m3"] else ""))
            elif m.get("ortho"):                                   # 各向异性实体（细则-F15 决定 1）
                a_, b_, _c = m["ortho"]["axes"]
                w.write(CP.cards(f"M{k}", m["ortho"]["constants"]) + CP.orientation(f"OM{k}", a_, b_))
            elif et:                                               # 细则-F11 决定 5：弹性模量随温度（CalculiX 按单元温度插值）
                w.write(f"*MATERIAL, NAME=M{k}\n*ELASTIC\n" + "".join(f"{v:.9g},{m['poisson_ratio']:.9g},{t:.9g}\n" for t, v in et)
                        + "*DENSITY\n{:.9g}\n".format(m["density_kg_m3"] * 1e-12))
            else:
                w.write("*MATERIAL, NAME=M{}\n*ELASTIC\n{:.9g},{:.9g}\n*DENSITY\n{:.9g}\n".format(
                    k, m["elastic_modulus_mpa"], m["poisson_ratio"], m["density_kg_m3"] * 1e-12))   # kg/m³ → t/mm³
            if B.get("plastic"):                                   # Mises 屈服、各向同性硬化：真应力, 塑性应变（最后一点之后水平）
                w.write("*PLASTIC\n" + "".join(f"{sg:.9g},{ep:.9g}\n" for sg, ep in B["plastic"]))
            if creep and B.get("creep"):                           # 蠕变律（细则-F14 决定 3）：时间一律用小时
                c = B["creep"]
                w.write("*CREEP, LAW=NORTON\n{:.9g},{:.9g},{:.9g}\n".format(c["a"], c["n"], c.get("m") or 0.0))
            if thermal:
                if not m.get("thermal_expansion_per_k"):
                    raise ValueError(f"实体 {B['id']} 的材料缺线膨胀系数，不能加温度载荷")
                ea = materials.table_points(m, "thermal_expansion_per_k")
                if ea:                                             # 细则-F11 决定 5：随温度变的割线线膨胀系数（从 20 ℃ 量起）
                    w.write("*EXPANSION, ZERO=20\n" + "".join(f"{v:.9g},{t:.9g}\n" for t, v in ea))
                else:
                    w.write("*EXPANSION, ZERO=20\n{:.9g}\n".format(m["thermal_expansion_per_k"]))
            if dynamic and dynamic.get("rayleigh"):
                w.write("*DAMPING, ALPHA={:.9g}, BETA={:.9g}\n".format(*dynamic["rayleigh"]))
            w.write(f"*SOLID SECTION, ELSET=B{k}, MATERIAL=M{k}{f', ORIENTATION=OM{k}' if m.get('ortho') else ''}\n")
        if dynamic:                                                # 完全法瞬态（细则-F13 决定 4）
            w.write(DT.amplitude_card(dynamic["amplitude"]) + DT.time_points_card(dynamic["times"]))
            if dynamic.get("velocity"):                            # 起步速度（细则-F20，ADR-0350）
                w.write("*INITIAL CONDITIONS, TYPE=VELOCITY\n")
                w.writelines(f"{n},{i + 1},{v[i]:.9g}\n" for n, v in sorted(DP.start_velocity(Bs, dynamic["velocity"]).items()) for i in range(3) if v[i])
        if creep:                                                  # 只在这些时刻写结果：每个增量都写，文件会有几个 GB
            w.write(DT.time_points_card(creep["times_h"]))
        if thermal:
            w.write(f"*INITIAL CONDITIONS, TYPE=TEMPERATURE\nNALL,{tref:.9g}\n")
        plastic = any(B.get("plastic") for B in Bs)
        hyper = any(B["mat"].get("hyper") for B in Bs)
        freq_step = f"*STEP{', PERTURBATION' if prestress else ''}\n*FREQUENCY, SOLVER={solver or SOLVER}\n{int(frequency)}\n"
        if buckle:
            head = f"*STEP\n*BUCKLE, SOLVER={solver or SOLVER}\n{int(buckle)}\n"
        elif prestress:                                            # 预应力模态：先大变形静力（应力刚度要 NLGEOM 才进入下一步）
            head = f"*STEP, NLGEOM, INC=300\n*STATIC, SOLVER={solver or SOLVER}\n{0.1 if contact else 0.25},1\n"
        elif hyper:                                                # 超弹性：没有历程依赖，增量不超过 10 %；不收敛时求解器自己减半
            head = f"*STEP, NLGEOM, INC=2000\n*STATIC, SOLVER={solver or SOLVER}\n0.05,1,1e-5,0.1\n"
        elif plastic or nlgeom:                                    # 非线性：小增量起步，增量不超过 5 %（载荷—位移历程看得清）
            head = "*STEP{}, INC=2000\n*STATIC, SOLVER={}\n0.02,1,1e-5,0.05\n".format(", NLGEOM" if nlgeom else "", solver or SOLVER)
        elif creep:                                                # 瞬间加载：第一步的“时间”取得极短，不占蠕变时间
            head = f"*STEP\n*STATIC, SOLVER={solver or SOLVER}\n{creep['duration_h'] * 1e-9:.9g},{creep['duration_h'] * 1e-9:.9g}\n"
        elif contact:
            head = f"*STEP, INC=300\n*STATIC, SOLVER={solver or SOLVER}\n0.1,1\n"
        else:
            head = f"*STEP\n*STATIC, SOLVER={solver or SOLVER}\n"
        out = "*NODE FILE\n{}\n*EL FILE\n{}\n{}".format("U,RF" if reactions else "U", "S,PEEQ" if plastic or creep else "S,E" if hyper else "S",
                                                         "*CONTACT FILE\nCSTR\n" if contact else "")
        if buckle:
            out = "*NODE FILE\nU\n"
        for name, nodes in sup_sets:                               # 非线性：各支承每个增量的反力合力（载荷—位移历程）
            _nset(w, name, nodes)
        out += "".join(f"*NODE PRINT, NSET={name}, TOTALS=ONLY\nRF\n" for name, _n in sup_sets)
        if error_print:                                            # 积分点应力（误差估计，细则-F14 决定 4）
            out += "".join(f"*EL PRINT, ELSET=B{k}\nS\n" for k in range(1, len(Bs) + 1))
        if (links or any(remote)) and not buckle:
            # 连接单元的辅助节点直接打印（.dat）：锁住方向的相对运动只有 1e-9 量级，乘罚刚度才是力；从 .frd 的节点位移（6 位有效数字）
            # 按方程重算会被舍入误差淹没（细则-F4 第七节偏差 2）
            _nset(w, "LKAUX", {n for L in links for n in (L["dt"], L["dr"], L.get("adj")) if n} | RP.printed(*remote))
            out += "*NODE PRINT, NSET=LKAUX\nU\n"
        if bolts:
            out += "".join(f"*SECTION PRINT, SURFACE=BS{bl['k']}, NAME=SP{bl['k']}\nSOF\n" for bl in bolts)

        def bcs():
            w.write("*BOUNDARY\n")
            if fixed:
                w.write("FIX,1,3,0\n")
            if floor:
                w.write("FLOOR,1,3,0\n")
            if gnd:
                w.write("GND,1,3,0\n")
            w.writelines(f"{L['adj']},2,3,0\n" for L in lbolts)    # 调节节点只用第 1 个自由度
            for k, (_, _, _, dofs) in enumerate(cyl, 1):
                w.writelines(f"CYL{k},{dof},{dof},0\n" for dof in dofs)
            for k, (_, _, _, dofs) in enumerate(rect, 1):
                w.writelines(f"REC{k},{dof},{dof},0\n" for dof in dofs)
            w.writelines(RP.boundary(*remote))
        if frequency and not prestress:                            # 模态：只有支承，没有载荷
            w.write(freq_step)
            bcs()
            for k, (_, vals) in enumerate(dsp, 1):                 # 强制位移在这里都是 0（非零的已拒算）
                w.writelines(f"DSP{k},{dof},{dof},{v:.9g}\n" for dof, v in sorted(vals.items()))
            w.write("*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")
            for a in accel_dirs:                                   # 响应谱补缺失质量（细则-F13 决定 2）：同一套网格上，各方向 1 m/s² 的惯性静力
                d = np.asarray(a, float) / np.linalg.norm(a)
                w.write(f"*STEP\n*STATIC, SOLVER={solver or SOLVER}\n*DLOAD, OP=NEW\n" + "EALL,GRAV,{:.9g},{:.12g},{:.12g},{:.12g}\n".format(1000.0, *d))
                ms = [(n, m) for B in Bs for n, m in sorted(B.get("masses", {}).items())] + RP.soft_masses(remote[1])
                if ms:                                             # 附加质量（MASS 单元不受 GRAV）
                    w.write("*CLOAD, OP=NEW\n" + "".join(f"{n},{i + 1},{1000.0 * m * d[i]:.9g}\n" for n, m in ms for i in range(3) if d[i]))
                w.write("*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")
            return
        pre_out = out
        if dynamic:
            if dynamic.get("velocity"):                            # 跌落、冲击：能量、地面的力（每个增量），节点速度（算动量）
                out = out.replace("*NODE FILE\nU", "*NODE FILE\nV,U", 1) + "*EL PRINT, ELSET=EALL, TOTALS=ONLY\nELSE,ELKE\n"
                if floor:
                    out += "*NODE PRINT, NSET=FLOOR, TOTALS=ONLY\nRF\n"
            pre_out = out.replace("*EL FILE\nS", "*EL FILE\nENER,S", 1)   # CalculiX：能量输出要从第一步就写，否则下一步 *DYNAMIC 拒算
            if not (contact or plastic or nlgeom):
                head = f"*STEP, INC=100\n*STATIC, SOLVER={solver or SOLVER}\n0.5,1\n"     # 预紧按迭代算，调节节点的位移才带得进下一步
        if bolts or lbolts:                                        # 第一步：只加预紧
            w.write(head)
            bcs()
            for k, (_, vals) in enumerate(dsp, 1):                 # 螺栓连接：拧紧时强制位移的方向先按 0 固定，第二步再给值
                w.writelines(f"DSP{k},{dof},{dof},0\n" for dof in sorted(vals) if lbolts)
            w.write("*CLOAD\n" + "".join("{},1,{:.9g}\n".format(bl["ref"], -bl["force"]) for bl in bolts)
                    + "".join("{},1,{:.9g}\n".format(L["adj"], -L["bolt"]["preload_n"]) for L in lbolts))
            w.write(pre_out + "*END STEP\n")
        amp = ""
        if dynamic:
            amp = ", AMPLITUDE=TAMP"
            pressed = bool(bolts or lbolts) or any((c.get("initial") or {}).get("max_penetration_mm", 0) > 1e-6 for c in conns)
            # 起步时就压着的（先拧紧，或几何上压进去的过盈）第一步取上限的千分之一（之后每步自动放大约 10 %）：CalculiX 起步时的初始加速度没算进接触力，第一步多大、就踢多大一脚——
            # 压紧的两块静止不动，第一步 1e-5 s 时接触力假波动 30 %，1e-8 s 时 0.2 %（细则-F13 PR ④ 实测）
            head = "*STEP{}, INC=10000000\n*DYNAMIC, SOLVER={}\n{:.9g},{:.9g},{:.9g},{:.9g}\n".format(
                ", NLGEOM" if nlgeom else "", solver or SOLVER, dynamic["dt_max"] * (1e-3 if pressed else 1.0), dynamic["t_end"], dynamic["dt_max"] * 1e-7, dynamic["dt_max"])
            when = DT.output_every(dynamic)
            out = out.replace("*NODE FILE\n", f"*NODE FILE{when}\n").replace("*EL FILE\n", f"*EL FILE{when}\n").replace("*CONTACT FILE\n", f"*CONTACT FILE{when}\n")
            if dynamic.get("velocity"):                            # 能量、地面反力和变形同一时刻输出
                out = out.replace("*EL PRINT, ELSET=EALL, TOTALS=ONLY\n", f"*EL PRINT, ELSET=EALL, TOTALS=ONLY{when}\n") \
                    .replace("*NODE PRINT, NSET=FLOOR, TOTALS=ONLY\n", f"*NODE PRINT, NSET=FLOOR, TOTALS=ONLY{when}\n")
        w.write(head)
        bcs()
        for k, (_, vals) in enumerate(dsp, 1):
            w.writelines(f"DSP{k},{dof},{dof},{v:.9g}\n" for dof, v in sorted(vals.items()))
        if (bolts or lbolts) and superpose:
            w.write("*BOUNDARY\n" + "".join("{},1,1,0\n".format(bl["ref"]) for bl in bolts)
                    + "".join("{},1,1,0\n".format(L["adj"]) for L in lbolts))
        elif bolts or lbolts:
            w.write("*BOUNDARY, FIXED\n" + "".join("{},1\n".format(bl["ref"]) for bl in bolts)
                    + "".join("{},1\n".format(L["adj"]) for L in lbolts))
        forces = {}
        for B in Bs:
            for n, f in B["forces"].items():
                forces[n] = forces.get(n, 0) + f
        if forces or bolts or lbolts:
            w.write("*CLOAD{}{}\n".format(", OP=NEW" if bolts or lbolts else "", amp if forces else ""))
            for n, f in forces.items():
                for d in range(3):
                    if abs(f[d]) > 0:
                        w.write(f"{int(n)},{d + 1},{f[d]:.9g}\n")
        dl = [x.format(elset=f"B{k}") for k, B in enumerate(Bs, 1) for x in B["dload"]]
        if dl:
            w.write(f"*DLOAD{amp}\n" + "".join(x + "\n" for x in dl))
        if thermal:                                                # 各实体自己的温度（均匀温升或插值出的节点温度）
            w.write("*TEMPERATURE\n" + "".join(f"{n},{v:.9g}\n" for n, v in sorted(node_t.items())))
        w.write(out + "*END STEP\n")
        if creep:                                                  # 保持载荷不变，按时间算（外载、支承由上一步延续）
            w.write("*STEP{}, INC=1000000\n*VISCO, CETOL={:.9g}, SOLVER={}\n{:.9g},{:.9g},{:.9g},{:.9g}\n".format(
                ", NLGEOM" if nlgeom else "", creep["cetol"], solver or SOLVER, creep["dt_first"], creep["duration_h"],
                creep["dt_first"] * 1e-4, creep["dt_max"]) + out.replace("*NODE FILE\n", "*NODE FILE, TIME POINTS=TPTS\n")
                .replace("*EL FILE\n", "*EL FILE, TIME POINTS=TPTS\n").replace("*CONTACT FILE\n", "*CONTACT FILE, TIME POINTS=TPTS\n")
                + "*END STEP\n")
        if prestress:
            w.write(freq_step + "*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")


def _verify_multi(path, Bs, loads_too=True, links=(), remote=((), ())):
    """ADR-0201 F1-4：写完输入后核对每个支承、载荷都在文件里（节点集合非空、卡片在）"""
    from analysis.fea import safety

    fixed = set().union(*(B["fixed"] for B in Bs))
    cyl = [c for B in Bs for c in B["cyl"]]
    rect = [c for B in Bs for c in B["rect"]]
    dsp = [c for B in Bs for c in B["dsp"] if c[0]]
    nsets = {"FIX": "固定支承"} if fixed else {}
    nsets.update({f"CYL{k}": "圆柱面支承" for k in range(1, len(cyl) + 1)})
    nsets.update({f"REC{k}": "对称面" for k in range(1, len(rect) + 1)})
    nsets.update({f"DSP{k}": "给定位移 / 对称面" for k in range(1, len(dsp) + 1)})
    cards = {"BOUNDARY": "支承"} if (fixed or cyl or rect or dsp) else {}
    if links:
        cards["EQUATION"] = "连接单元"
    if remote[0]:
        cards["RIGID BODY"] = "刚性连接"
        nsets.update({f"RB{k}": "刚性连接的面" for k in range(1, len(remote[0]) + 1)})
    if any(not x.get("rigid") for x in remote[1]):
        cards["EQUATION"] = "远端点"
    if any(g["bc"] for g in remote[0]) or any(x["kind"] == "support" for x in remote[1]):
        cards["BOUNDARY"] = "支承"
    if loads_too:
        if any(B["forces"] for B in Bs):
            cards["CLOAD"] = "面载荷"
        if any(B["dload"] for B in Bs):
            cards["DLOAD"] = "重力 / 离心载荷"
        if any(B.get("delta_t") or B.get("temps") for B in Bs):
            cards["TEMPERATURE"] = "温度载荷"
    safety.verify_inp(path, cards, nsets)


def _read_blocks(path, upto=None):
    """.frd 里最后一步的各结果块 {名字: {节点: 数值}}。upto=(分析步, 增量)：只读到这个增量为止——
    非线性没收敛时 CalculiX 会把最后一次没收敛的迭代也写进 .frd（供排错），那一块不能当结果"""
    blocks, cur, here = {}, None, (0, 0)
    with open(path, errors="replace") as f:
        for line in f:
            if line.startswith("    1PSTEP"):
                v = line.split()
                here = (int(v[3]), int(v[2])) if len(v) >= 4 else here
            elif line.startswith(" -4"):
                name = line.split()[1]
                cur = blocks.setdefault(name, {}) if upto is None or here <= upto else None
            elif line.startswith(" -3"):
                cur = None
            elif cur is not None and line.startswith(" -1"):
                nid = int(line[3:13])
                vals = [float(line[13 + 12 * i:25 + 12 * i]) for i in range((len(line.rstrip("\n")) - 13) // 12)]
                cur[nid] = vals
    return blocks


def _first_step_blocks(path, only=1):
    """.frd 里第 1 个（或指定的第 only 个）分析步的各结果块（同 _read_blocks，只读这一步）"""
    blocks, cur, step = {}, None, 0
    with open(path, errors="replace") as f:
        for line in f:
            if line.startswith("    1PSTEP"):
                v = line.split()
                step = int(v[3]) if len(v) >= 4 else step
            elif line.startswith(" -4"):
                cur = blocks.setdefault(line.split()[1], {}) if step == only else None
            elif line.startswith(" -3"):
                cur = None
            elif cur is not None and line.startswith(" -1"):
                nid = int(line[3:13])
                cur[nid] = [float(line[13 + 12 * i:25 + 12 * i]) for i in range((len(line.rstrip("\n")) - 13) // 12)]
    return blocks


def _superpose(frd, dat, blocks, sof, aux, links):
    """线性模型的螺栓预紧：第 1 步（只有预紧）+ 第 2 步（调节节点锁在 0、只有外载）= 真实的第二步（线性叠加，精确）。
    节点位移、应力、反力，截面合力，连接辅助节点的位移都相加"""
    first = _first_step_blocks(frd)
    out = {}
    for name, b2 in blocks.items():
        b1 = first.get(name) or {}
        out[name] = {n: [a + c for a, c in zip(v, b1.get(n, [0.0] * len(v)), strict=False)] for n, v in b2.items()}
    sof2 = {k: (v[:-1] + [tuple(a + c for a, c in zip(v[0], v[-1], strict=True))] if len(v) >= 2 else v) for k, v in sof.items()}
    if links:
        a1 = _read_dat_nodes(dat, "LKAUX", first=True)
        aux = {n: [a + c for a, c in zip(v, a1.get(n, [0.0] * 3), strict=True)] for n, v in aux.items()}
        for L in links:                                  # 调节节点第 2 步锁在 0：真实值是第 1 步的
            if L.get("adj") in a1:
                aux[L["adj"]] = a1[L["adj"]]
    return out, sof2, aux


STUCK = 0.002                  # 求塑性极限：连着 4 个收敛的增量都不到已加载荷的 0.2 %，就当载荷已经涨不动


def _load_stuck(sta) -> bool:
    try:
        with open(sta, encoding="utf-8", errors="replace") as f:
            rows = [x.split() for x in f if x.strip()[:1].isdigit()]
    except OSError:
        return False
    ok = []
    for r in rows:
        try:
            if len(r) >= 7 and "U" not in r[2]:                   # 带 U 的是没收敛、退回去重试的
                ok.append((float(r[4]), float(r[6])))
        except ValueError:
            continue
    return len(ok) >= 4 and all(dt < STUCK * t for t, dt in ok[-4:])


def _last_converged(sta):
    """.sta 里最后一个收敛的 (分析步, 增量)：尝试号后面带 U 的是没收敛、要减小增量重试的"""
    last = None
    if not os.path.exists(sta):
        return last
    with open(sta, errors="replace") as f:
        for line in f:
            v = line.split()
            if len(v) >= 4 and v[0].isdigit() and v[1].isdigit() and not v[2].endswith("U"):
                last = (int(v[0]), int(v[1]))
    return last


def _read_dat_totals(path, sets):
    """.dat 里非线性各增量的 *NODE PRINT TOTALS=ONLY：[{load_fraction, totals: {集合名: (fx, fy, fz)}}]（时间就是载荷比例）"""
    out, cur, want = [], None, False
    if not os.path.exists(path) or not sets:
        return out
    with open(path, errors="replace") as f:
        for line in f:
            low = line.strip().lower()
            if low.startswith("total force (fx,fy,fz) for set"):
                name = line.split("for set")[1].split()[0].upper()
                t = float(low.split("time")[-1])
                cur, want = (name, t), name in sets
                continue
            if cur and want and line.strip():
                v = tuple(float(x) for x in line.split()[:3])
                if not out or abs(out[-1]["load_fraction"] - cur[1]) > 1e-12:
                    out.append({"load_fraction": cur[1], "totals": {}})
                out[-1]["totals"][cur[0]] = v
                cur, want = None, False
    return out


def _read_dat_nodes(path, name, first=False):
    """.dat 里 *NODE PRINT 的某个节点集合的位移，取最后一个增量（first=True 取第一个）：{节点: [ux, uy, uz]}"""
    out, cur = {}, None
    if not os.path.exists(path):
        return out
    with open(path, errors="replace") as f:
        for line in f:
            low = line.strip().lower()
            if low.startswith("displacements (vx,vy,vz) for set"):
                if line.split("for set")[1].split()[0].upper() == name and not (first and out):
                    cur = {}
                    out = cur
                else:
                    cur = None
                continue
            if cur is not None:
                parts = line.split()
                if len(parts) == 4 and parts[0].isdigit():
                    cur[int(parts[0])] = [float(x) for x in parts[1:]]
                elif low and not parts[0].isdigit():
                    cur = None
    return out


def _read_mode_blocks(path):
    """频率步的每一阶：[{"DISP": {节点: [ux, uy, uz]}, "STRESS": {节点: [6 个分量]}}]（按阶次）"""
    modes, cur, mode = {}, None, None
    with open(path, errors="replace") as f:
        for line in f:
            if line.startswith("  100C"):
                v = line.split()
                mode = next((int(x[:-5]) for x in v if x.endswith("MODAL") and x[:-5].isdigit()), None)
            elif line.startswith(" -4"):
                name = line.split()[1]
                cur = modes.setdefault(mode, {}).setdefault(name, {}) if mode is not None and name in ("DISP", "STRESS") else None
            elif line.startswith(" -3"):
                cur = None
            elif cur is not None and line.startswith(" -1"):
                cur[int(line[3:13])] = [float(line[13 + 12 * i:25 + 12 * i]) for i in range((len(line.rstrip("\n")) - 13) // 12)]
    return [modes[k] for k in sorted(modes)]


def _read_participation(path):
    """频率步 .dat 里的参与系数、有效质量（各阶 x、y、z 平动）和总有效质量（t）"""
    gam, eff, total, sec = [], [], None, None
    if not os.path.exists(path):
        return gam, eff, total
    with open(path, errors="replace") as f:
        for line in f:
            if "P A R T I C I P A T I O N" in line:
                sec = "g"
                continue
            if "T O T A L   E F F E C T I V E" in line:
                sec = "t"
                continue
            if "E F F E C T I V E   M O D A L" in line:
                sec = "e"
                continue
            v = line.split()
            if not v or sec is None:
                continue
            try:
                nums = [float(x) for x in v]
            except ValueError:
                continue
            if sec == "g" and len(nums) >= 4:
                gam.append(nums[1:4])
            elif sec == "e" and len(nums) >= 4:
                eff.append(nums[1:4])
            elif sec == "t" and len(nums) >= 3:
                total = nums[:3]
                sec = None
    return gam, eff, total


def _direct_result(ccx, tmp, setup, Bs, conns, step, n_nodes, n_el, t0):
    """完全法瞬态：求解（边算边估总时间）、读结果。中途停下时给已算出的时间段"""
    from analysis.fea import scale

    dyn, sta, asked = setup["dynamic"], os.path.join(tmp, "job.sta"), [False]

    def watch(elapsed):
        done = DT.step_times(sta, step)
        if asked[0] or elapsed < 10 or len(done) < 5:
            return True
        asked[0] = True                                            # 按开头几个增量估一次；repeat = 后面步长核查还要的倍数
        est = elapsed * dyn["t_end"] / max(done.values()) * float(dyn.get("repeat") or 1)
        try:
            scale.confirm({"seconds": est, "nodes": n_nodes}, "完全法瞬态", DT.ASK_SECONDS)
        except scale.Declined:
            return False
        return True
    r = _ccx(ccx, tmp, setup.get("time_limit_s", TIME_LIMIT_S), watch=watch)
    frd = os.path.join(tmp, "job.frd")
    if not r.stopped and (r.returncode < 0 or _crashed(r)):
        raise TooBig(f"计算被系统中止（退出码 {r.returncode}，多半是内存不够）：请把网格尺寸调大")
    failed = not r.stopped and (r.returncode != 0 or "*ERROR" in r.stdout)
    if not os.path.exists(frd):
        raise RuntimeError("求解失败：" + ("；".join([x for x in r.stdout.splitlines() if "ERROR" in x][-3:]) or r.stdout[-400:]))
    P = {}
    for B in Bs:
        P.update(B["P"])
    ids = np.array(sorted(P), np.int64)
    surf = np.concatenate([B["surf"] for B in Bs])[:, :3]
    used = np.unique(surf)
    pairs = [(c.get("id") or f"接触{k}", {int(n): float(a) for n, a in nodal_areas(np.concatenate([Bs[c["a_body"]]["conn"][f] for f in c["a_faces"]]), P).items()})
             for k, c in enumerate(conns, 1) if c["type"] == "contact"]
    impact = {"mass": DP.nodal_mass(Bs), "masses": {n: m for B in Bs for n, m in B.get("masses", {}).items()}, "floor": dyn.get("_floor"), "bodies": [(B["id"], sorted(B["P"])) for B in Bs],
              "corners": np.concatenate([t[:, :3] for _k, t in dyn["_floor"]["faces"]]) if dyn.get("_floor") else None} if dyn.get("velocity") else None
    res = DT.read(tmp, step, ids, np.array([P[int(n)] for n in ids]), used, pairs, setup.get("probes") or [], impact)
    if impact:
        res["contact_scale"] = float(dyn["penalty_scale"])
        got = DP.read_dat(os.path.join(tmp, "job.dat"))
        got["kinetic"] = DP.finite_kinetic(got["kinetic"], res["_impact"]["com"][-1, 0], Bs, ids, impact.get("_v_end"))
        res["_impact"].update(got,
                              start_ke=sum(0.5 * impact["mass"][n] * float(np.dot(v, v)) for n, v in DP.start_velocity(Bs, dyn["velocity"]).items()))
    if len(res["times_s"]) < 2:
        if r.stopped:
            raise Cancelled("已停止，还没有算出一个输出时刻")
        raise RuntimeError("求解失败：完全法瞬态一个输出时刻都没有算出来。" + "；".join([x.strip() for x in r.stdout.splitlines() if "ERROR" in x][-3:]))
    pk = res.pop("_surface_at_peak")
    res.update({"nodes": n_nodes, "elements": n_el, "mesh_size_mm": round(min(B["h"] for B in Bs), 3), "seconds": round(time.time() - t0, 1),
                "completed": not (failed or r.stopped), "stopped": bool(r.stopped), "mesh_quality": _merge_quality([B["qual"] for B in Bs])})
    surface = {"positions": np.round(np.array([P[int(n)] for n in used]), 4), "triangles": np.searchsorted(used, surf).astype(np.int32),
               "u": np.round(pk["u"], 9), "vm": np.round(pk["vm"], 6)}
    return res, surface, None


def _creep_history(frd, Bs) -> dict:
    """蠕变步（第 2 步）每个输出时刻的最大位移、最大 von Mises、最大等效蠕变应变；第一行是加载瞬间"""
    corner = set(np.unique(np.concatenate([B["surf"][:, :3] for B in Bs])).tolist())
    rows, cur, name, t = [], None, None, 0.0
    with open(frd, errors="replace") as f:
        for line in f:
            if line.startswith("  100CL"):
                t, name = float(line[12:24]), None
                if not rows or abs(rows[-1]["time_h"] - t) > 1e-12 * max(t, 1.0):
                    rows.append({"time_h": t, "u_max_mm": 0.0, "vm_max_mpa": 0.0, "creep_strain_max": 0.0})
                cur = rows[-1]
            elif line.startswith(" -4"):
                name = line.split()[1]
            elif line.startswith(" -3"):
                name = None
            elif name in ("DISP", "STRESS", "PE") and line.startswith(" -1"):
                nid = int(line[3:13])
                v = [float(line[13 + 12 * i:25 + 12 * i]) for i in range((len(line.rstrip("\n")) - 13) // 12)]
                if name == "DISP" and nid in corner:
                    cur["u_max_mm"] = max(cur["u_max_mm"], math.dist(v[:3], (0, 0, 0)))
                elif name == "STRESS":
                    cur["vm_max_mpa"] = max(cur["vm_max_mpa"], von_mises(v))
                elif name == "PE":
                    cur["creep_strain_max"] = max(cur["creep_strain_max"], v[0])
    t0 = rows[0]["time_h"] if rows else 0.0
    if len(rows) > 400:                                    # 曲线最多 400 点，头尾都留
        keep = sorted({int(i) for i in np.linspace(0, len(rows) - 1, 400)})
        rows = [rows[i] for i in keep]
    return {k: [float(f"{r[k] - (t0 if k == 'time_h' else 0.0):.6g}") for r in rows] for k in ("time_h", "u_max_mm", "vm_max_mpa", "creep_strain_max")}


def _frozen_contact(Bs, conns, cont):
    """预应力模态：静力结束时每个接触对的法向合力、最大压力、贴合的从面节点数"""
    P, out = {}, []
    for B in Bs:
        P.update(B["P"])
    for k, c in enumerate(conns, 1):
        if c["type"] != "contact":
            continue
        ta = np.concatenate([Bs[c["a_body"]]["conn"][f] for f in c["a_faces"]])
        pa = {int(n): float(cont[n][3]) for n in np.unique(ta.ravel()) if n in cont and len(cont[n]) > 3}
        fn = sum(pa.get(int(n), 0.0) * a for n, a in nodal_areas(ta, P).items())
        out.append({"id": c.get("id") or f"接触{k}", "normal_force_n": round(float(fn), 4),
                    "max_pressure_mpa": round(max(pa.values()), 4) if pa else 0.0,
                    "nodes_in_contact": sum(1 for v in pa.values() if v > 1e-9)})
    return out


def _modal_result(Bs, tmp, n_nodes, n_el, t0, prestress, want_rigid=False):
    """模态结果（质量归一化的振型，CalculiX 缺省如此）：频率、振型、振型应力、参与系数、有效质量，加上载荷向量和表面，
    供 analysis/fea/dynamics.py 做模态叠加"""
    from analysis.fea.modal import RIGID_HZ, read_eigen

    dat, frd = os.path.join(tmp, "job.dat"), os.path.join(tmp, "job.frd")
    eig = read_eigen(dat)
    freqs = [hz for _k, hz, _im in eig]
    if prestress and any(hz < RIGID_HZ and abs(im) >= RIGID_HZ for _k, hz, im in eig):
        raise RuntimeError("预应力模态没有结果：在这组载荷下结构已经失稳（特征值为负，载荷超过了屈曲载荷），固有频率没有意义。"
                           "请减小载荷，或先做线性屈曲看还有多少裕量")
    blocks = _read_mode_blocks(frd)
    gam, eff, total = _read_participation(dat)
    keep = [i for i, hz in enumerate(freqs) if hz >= RIGID_HZ and i < len(blocks)]
    rigid = [i for i, hz in enumerate(freqs) if hz < RIGID_HZ and i < len(blocks)]
    if not keep and not want_rigid:
        raise RuntimeError("没有求出弹性振型（支承是否太少？）")
    P = {}
    for B in Bs:
        P.update(B["P"])
    ids = np.array(sorted(P), np.int64)
    phi = np.zeros((len(ids), 3, len(keep)))
    sig = np.zeros((len(ids), 6, len(keep)))
    rphi = np.zeros((len(ids), 3, len(rigid)))
    for j, i in enumerate(rigid):
        d = blocks[i].get("DISP", {})
        rphi[:, :, j] = np.array([d.get(int(n), [0, 0, 0])[:3] for n in ids])
    for j, i in enumerate(keep):
        d, st = blocks[i].get("DISP", {}), blocks[i].get("STRESS", {})
        phi[:, :, j] = np.array([d.get(int(n), [0, 0, 0])[:3] for n in ids])
        sig[:, :, j] = np.array([st.get(int(n), [0] * 6)[:6] for n in ids])
    ext = {}
    for B in Bs:
        for src in (B["forces"], B["body_f"]):
            for n, f in src.items():
                ext[n] = ext.get(n, 0) + np.asarray(f, float)
    F = np.zeros((len(ids), 3))
    pos = {int(n): k for k, n in enumerate(ids)}
    for n, f in ext.items():
        F[pos[int(n)]] += f
    surf = np.concatenate([B["surf"] for B in Bs])
    corner = surf[:, :3]
    used = np.unique(corner)
    return {"nodes": n_nodes, "elements": n_el, "mesh_size_mm": round(min(B["h"] for B in Bs), 3),
            "seconds": round(time.time() - t0, 1), "mesh_quality": _merge_quality([B["qual"] for B in Bs]),
            "prestress": prestress, "rigid_modes": sum(1 for hz in freqs if hz < RIGID_HZ),
            "freqs_hz": np.array([freqs[i] for i in keep]), "node_ids": ids, "xyz": np.array([P[int(n)] for n in ids]),
            "imag_hz": np.array([eig[i][2] for i in keep]),
            "phi": phi, "sig": sig, "load": F, "rigid_phi": rphi, "rigid_freqs_hz": [float(freqs[i]) for i in rigid],
            "gamma": np.array([gam[i] for i in keep]) if len(gam) >= len(freqs) else None,
            "eff_mass": np.array([eff[i] for i in keep]) if len(eff) >= len(freqs) else None,
            "total_mass": np.array(total) if total else None,
            "constrained": set().union(*(B["constrained"] for B in Bs)),
            "surface": {"positions": np.array([P[int(n)] for n in used]), "triangles": np.searchsorted(used, corner).astype(np.int32),
                        "face_of_triangle": np.concatenate([B["face_of"] for B in Bs]).astype(np.int32), "nodes": used}}, None, None


def _read_buckling(path):
    """.dat 里的屈曲系数（*BUCKLE）"""
    out, on = [], False
    if not os.path.exists(path):
        return out
    with open(path, errors="replace") as f:
        for line in f:
            if "B U C K L I N G" in line:
                on = True
                continue
            if on:
                v = line.split()
                if len(v) == 2 and v[0].isdigit():
                    out.append(float(v[1]))
                elif out and not line.strip():
                    on = False
    return out


def _ext_total(Bs):
    out = {}
    for B in Bs:
        for n, f in B["forces"].items():
            out[n] = out.get(n, 0) + f
    return out


def _history(history, sup_sets, sup_dofs, ext):
    """载荷—位移历程：每个增量的载荷比例、各支承的反力合力（减去按比例加在这些节点上的载荷）"""
    names = [(name, i) for (name, nodes), i in zip(sup_sets, [int(n[3:]) - 1 for n, _ in sup_sets])]
    out = []
    for h in history:
        t = h["load_fraction"]
        row = {"load_fraction": round(t, 6), "supports": []}
        for name, i in names:
            l, nodes, _d = sup_dofs[i]
            v = np.asarray(h["totals"].get(name, (0, 0, 0)), float)
            v = v - t * sum((np.asarray(ext.get(n, np.zeros(3)), float) for n in nodes), np.zeros(3))
            row["supports"].append({"type": l["type"], "faces": l.get("faces"), "force_n": [round(float(x), 4) for x in v]})
        out.append(row)
    return out


def _read_dat_sof(path, sets):
    """.dat 里 *SECTION PRINT 的截面合力：{面名: [每个时间点的 (fx, fy, fz)]}"""
    out, cur, want = {}, None, False
    if not os.path.exists(path):
        return out
    with open(path, errors="replace") as f:
        for line in f:
            low = line.strip().lower()
            if low.startswith("statistics for surface set"):
                name = line.split("surface set")[1].split()[0].upper()
                cur = name if name in sets else None
                want = False
                continue
            if cur and low.startswith("total surface force"):
                want = True
                continue
            if cur and want and line.strip():
                out.setdefault(cur, []).append(tuple(float(x) for x in line.split()[:3]))
                cur, want = None, False
    return out


def _creep_bolts(dat, bolts, lbolts) -> dict:
    """蠕变过程中每个螺栓的拉力（细则-F15 决定 5）：{id: [(时间, 拉力)]}。第一个点是拧紧并加完外载的瞬间"""
    out: dict = {}
    names = {f"BS{b['k']}": b for b in bolts}
    aux, t_aux, cur, t, sec = {}, None, None, 0.0, None

    def flush():
        if t_aux is not None and aux:
            for L in lbolts:
                out.setdefault(L["id"], []).append((t_aux, -float(LK.result(L, {}, aux)["force_local"][2])))

    with open(dat, errors="replace") as f:
        for line in f:
            low = line.strip().lower()
            if low.startswith("displacements (vx,vy,vz) for set lkaux"):
                flush()
                aux, t_aux, cur = {}, float(low.split()[-1]), "aux"
                continue
            if low.startswith("statistics for surface set"):
                nm = line.split("surface set")[1].split()[0].upper()
                sec, t, cur = names.get(nm), float(low.split()[-1]), "sec"
                continue
            if cur == "aux" and low:
                q = low.split()
                if len(q) == 4 and q[0].isdigit():
                    aux[int(q[0])] = [float(x) for x in q[1:]]
                else:
                    cur = None
            elif cur == "sec" and sec and low.startswith("total surface force"):
                cur = "force"
            elif cur == "force" and low:
                out.setdefault(sec["id"], []).append((t, float(np.dot([float(x) for x in low.split()[:3]], sec["dir"]))))
                cur = None
    flush()
    return {k: v[1:] if len(v) > 2 else v for k, v in out.items()}      # 去掉只拧紧、还没加外载的那一步


ITER_BALANCE_TOL = 1e-3     # 迭代法的结果反力平衡误差超过它就不认（细则-F3 第二节第 4 条：用反力平衡判断是否真收敛）


def _raise_penalty_if_soft(out, bodies, setup, ccx, workdir):
    """细则-F4 决定 4：接触穿透超过局部单元尺寸的 10 % 判接触太软，罚刚度加大 10 倍重算一次（只一次）；
    重算后的结果带 penalty_raised，仍超标由可信度“接触穿透”一项判未知"""
    pairs = (out[0].get("contact") or {}).get("pairs") or []
    soft = [p for p in pairs if p.get("local_h_mm") and p.get("max_penetration_mm", 0.0) > CD.PEN_RATIO_MAX * p["local_h_mm"]]
    if not soft or setup.get("penalty_raised"):
        return out
    scale = float(setup.get("contact_penalty_scale") or 1.0) * CD.PENALTY_RAISE
    again = _solve_bodies_once(bodies, {**setup, "contact_penalty_scale": scale, "penalty_raised": True}, ccx, workdir)
    again[0]["contact"]["penalty_raised"] = {"from_pairs": [p.get("id") for p in soft], "scale": scale,
                                             "first_max_penetration_mm": max(p["max_penetration_mm"] for p in soft)}
    return again


class _UseGeneral(RuntimeError):
    """快解法不适用或没收敛，而求解器是自动选的"""


FAST = "FAST_CONTACT"            # 结果里 solver 一栏写的名字：只在接触面上迭代的解法（细则-F24）


def fast_mb(n: int) -> float:
    """接触快解法的内存（MB）：32 万节点实测 2.2～2.5 GB（细则-F24 第八节）"""
    return 400 + 0.0072 * n


def fast_seconds(n: int) -> float:
    """接触快解法一步的耗时：32 万节点 224～464 秒、3.6 万节点 26 秒（细则-F24 第八节），按节点数正比，取慢的一侧"""
    return 0.0014 * n


def fast_reason(setup, Bs, conns, bolts, links, rigid, soft_rp) -> str | None:
    """这个模型能不能用接触快解法：能 → None，不能 → 为什么"""
    from analysis.fea import contact_fast as CF
    if not any(c["type"] == "contact" for c in conns):
        return "没有接触"
    if not CF.AVAILABLE:
        return "没装 numba"
    for on, why in ((setup.get("nlgeom"), "大变形"), (setup.get("dynamic"), "瞬态"), (setup.get("creep"), "蠕变"),
                    (setup.get("frequency") or setup.get("buckle"), "模态、屈曲"), (setup.get("rates_only") or setup.get("stop_after_s"), "求极限载荷"),
                    (bolts, "实体螺栓的预紧截面（请改用螺栓连接）"), (rigid or soft_rp, "远端点"),
                    (any(B.get("plastic") for B in Bs), "弹塑性"), (any(B["mat"].get("hyper") for B in Bs), "橡胶"),
                    (any(B["mat"].get("ortho") for B in Bs), "各向异性材料"), (any(B.get("hexes") is not None for B in Bs), "六面体网格"),
                    (any(B["delta_t"] or B.get("temps") for B in Bs), "温度载荷"), (any(B.get("dsprings") for B in Bs), "点弹簧"),
                    (any(B.get("crack") for B in Bs), "裂纹")):
        if on:
            return why
    return None


def _nodal_loads(Bs) -> dict:
    """面上的载荷与体力合成的节点力"""
    out = {}
    for B in Bs:
        for part in (B["forces"], B["body_f"]):
            for n, f in part.items():
                out[int(n)] = out.get(int(n), 0) + np.asarray(f, float)
    return out


def _run_fast(Bs, conns, links, setup, frd=None) -> dict:
    """接触快解法：分步加载时先按顺序加前面各步。不适用、没收敛：自动选的改走 CalculiX，指定的、分步的照实报"""
    from analysis.fea import contact_fast as CF
    past = setup.get("_past") or []
    mesh = [B["tets"].tobytes() for B in Bs]
    if any(x["mesh"] != mesh for x in past):
        raise RuntimeError("分步加载各步的网格不一样，历史接不上")
    stages = [(x["forces"], x["dsp"]) for x in past] + [(_nodal_loads(Bs), [d for B in Bs for d in B["dsp"]])]
    t0 = time.monotonic()
    limit = setup.get("hard_limit_s") or (None if interactive_flag() else setup.get("time_limit_s", TIME_LIMIT_S))

    def stop():
        if CANCEL.is_set():
            raise Cancelled("已停止，没有留下结果")
        if limit and time.monotonic() - t0 > limit:
            raise TooBig(f"计算超过 {limit:.0f} 秒：请把网格尺寸调大")
    n = sum(len(B["ntags"]) for B in Bs)
    avail = available_mb()
    if avail is not None and fast_mb(n) > MEM_SHARE * avail:
        raise TooBig(f"{n} 个节点估计要 {fast_mb(n):.0f} MB 内存，本机可用 {avail:.0f} MB：请把网格尺寸调大，或换内存更大的机器")
    try:
        out = CF.solve(Bs, conns, links, stages, float(setup.get("travel_mm") or 0.0),
                       lambda _i, _r: progress(getattr(_stage, "text", None) or "求解", time.monotonic() - t0), stop)
    except (CF.NotSuitable, CF.NoConvergence) as e:
        if setup.get("history") or setup.get("staged") or (os.environ.get("FAP_CONTACT_SOLVER") or setup.get("contact_solver")) == "fast":
            raise RuntimeError(f"求解失败：接触快解法：{e}") from None
        raise _UseGeneral(str(e)) from None
    out["peak_mb"] = _peak_mb(types.SimpleNamespace(pid=os.getpid(), _handle=-1))      # 在本进程里算：本进程的峰值（-1 = 当前进程的句柄）
    if frd:
        CF.write_frd(frd, *out["mesh"], out["blocks"])
    return out


def _use_fast(setup, why) -> bool:
    want = os.environ.get("FAP_CONTACT_SOLVER") or setup.get("contact_solver") or "auto"
    if want == "fast" and why:
        raise ValueError(f"指定了接触快解法，但这个模型用不了：{why}")
    return want != "general" and not why


def _past_loads(setup, ccx, workdir) -> list:
    """分步加载：前面各步在同一套网格上的节点力与强制位移（细则-F24 第八节第 2 步）"""
    out = []
    for bs in setup["history"]:
        out.append(_solve_bodies_once(bs, {**{k: v for k, v in setup.items() if k not in ("history", "keep_dir", "probes")}, "loads_only": True}, ccx, workdir))
    return out


def solve_bodies(bodies, setup, ccx, workdir=None):
    """见 _solve_bodies_once。迭代法算出的结果先核对反力平衡：误差超过 ITER_BALANCE_TOL（迭代停得太早，多见于约束弱、
    方程病态的模型；12-12 厚壁圆筒只限切向时 CHOLESKY 力误差 5.5 %）就改用直接法重算并写明；直接法放不下就照原样交回，
    由可信度核查的反力平衡一项判不通过"""
    if setup.get("history") and "_past" not in setup:
        setup = {**setup, "_past": _past_loads(setup, ccx, workdir)}
    try:
        out = _solve_bodies_once(bodies, setup, ccx, workdir)
    except _UseGeneral as e:                        # 自动选的快解法算着发现不适用、收不拢：改走 CalculiX（细则-F24 决定 2）
        out = _solve_bodies_once(bodies, {**setup, "contact_solver": "general", "_fast_failed": str(e)}, ccx, workdir)
    if isinstance(out, dict):                       # 只划网格 / 试算
        return out
    out = _raise_penalty_if_soft(out, bodies, setup, ccx, workdir)
    st = out[0]
    if not str(st.get("solver") or "").startswith("ITERATIVE"):
        return out
    b = st.get("balance") or {}
    err = max(b.get("force_error_ratio") or 0.0, b.get("moment_error_ratio") or 0.0) if b.get("available") else None
    if err is not None and err <= ITER_BALANCE_TOL:
        return out
    avail = available_mb()
    n = st.get("nodes") or 0
    if avail is not None and n and estimate_mb("SPOOLES", n) > MEM_DIRECT_SHARE * avail:
        return out
    note = (f"迭代法（{st['solver']}）的结果反力平衡误差 {err:.2g}，超过 {ITER_BALANCE_TOL:g}（迭代停得太早），改用直接法 SPOOLES 重算"
            if err is not None else f"迭代法（{st['solver']}）的结果读不到反力，改用直接法 SPOOLES 重算")
    prev = setup.get("solver_note")
    return _solve_bodies_once(bodies, {**setup, "solver": "SPOOLES", "solver_note": (prev + "；" if prev else "") + note},
                              ccx, workdir)


def _add_imperfection(B, imp):
    """把 imp["shape"]（{节点: 位移}，同一套网格算出的）乘 imp["amplitude_mm"] 加到节点坐标上"""
    P = B["P"]
    if any(n not in imp["shape"] for n in P):
        raise RuntimeError("求解失败：加缺陷的网格和屈曲的网格对不上")
    for n in P:
        P[n] = np.asarray(P[n], float) + float(imp["amplitude_mm"]) * imp["shape"][n]


def _mode_shapes_frd(frd, n, nodes):
    """屈曲各阶形状（最大位移化成 1）：frd 里最后 n 个 DISP 块"""
    blocks, cur = [], None
    with open(frd, errors="replace") as f:
        for line in f:
            if line.startswith(" -4"):
                cur = {} if line.split()[1] == "DISP" else None
                if cur is not None:
                    blocks.append(cur)
            elif line.startswith(" -3"):
                cur = None
            elif cur is not None and line.startswith(" -1"):
                cur[int(line[3:13])] = np.array([float(line[13 + 12 * i:25 + 12 * i]) for i in range(3)])
    out = []
    for b in blocks[-n:]:
        m = max((float(np.linalg.norm(v)) for v in b.values()), default=0.0) or 1.0
        out.append({k: b.get(k, np.zeros(3)) / m for k in nodes})
    return out


def _frd_rates(frd, upto_t=None):
    """大变形逐步加载：每个增量的（载荷比例, 最大位移, 每单位载荷比例的最大位移增量）"""
    out, t, cur, prev, t0 = [], 0.0, None, None, 0.0

    def close():
        nonlocal prev, t0
        ids = sorted(cur)
        u = np.array([cur[i] for i in ids])
        d = u if prev is None else u - prev
        if t > t0 and (upto_t is None or t <= upto_t + 1e-9):
            out.append((t, float(np.linalg.norm(u, axis=1).max()), float(np.linalg.norm(d, axis=1).max()) / (t - t0)))
            prev, t0 = u, t

    with open(frd, errors="replace") as f:
        for line in f:
            if line.startswith("  100CL"):
                t = float(line[12:24])
            elif line.startswith(" -4"):
                cur = {} if line.split()[1] == "DISP" else None
            elif line.startswith(" -3"):
                if cur:
                    close()
                cur = None
            elif cur is not None and line.startswith(" -1"):
                cur[int(line[3:13])] = [float(line[13 + 12 * i:25 + 12 * i]) for i in range(3)]
    return out


def _solve_bodies_once(bodies, setup, ccx, workdir=None):
    """线性静力；多个实体（各自的材料）、绑定、接触、螺栓预紧（ADR-0093 F3）。
    bodies：[{id, step_path, material, loads, refine_faces?, connection_faces?, contact_faces?, passive?}]；
    setup["connections"]：[{type: bonded / contact, a_body, a_faces, b_body, b_faces, mu?, tolerance_mm?}]（a_body 为下标）；
    setup["bolts"]：[{body（下标）, point_mm, axis_dir, force_n}]"""
    t0 = time.time()
    setup = {**setup, "_ccx": ccx}                       # 按面温度的插值要单独跑一次 CalculiX（细则-F11）
    allloads = [l for b in bodies for l in b.get("loads") or []]
    links_in = setup.get("links") or []
    if not (setup.get("dynamic") or {}).get("velocity") and not any(l["type"] in SUPPORTS for l in allloads) and not any(lk.get("b_body") is None for lk in links_in):
        raise ValueError("至少要有一个固定或支承面，否则零件会整体移动、算不出来")
    moved = any(l["type"] in ("displacement", "remote_displacement") and any(l.get(k) for k in RP.DOFS) for l in allloads)
    bolts_in = setup.get("bolts") or []
    conns_in = setup.get("connections") or []
    pressed = any(c["type"] == "contact" for c in conns_in)        # 过盈配合：初始穿透本身就是载荷
    frequency = int(setup.get("frequency") or 0)
    prestress = bool(setup.get("prestress")) and bool(frequency)
    preloaded = any(lk.get("preload_n") or lk["type"] == "bolt" for lk in links_in)      # 螺栓连接总有预紧（只写拧紧力矩也算）
    if not any(l["type"] not in (*SUPPORTS, "mass") for l in allloads) and not moved and not bolts_in and not pressed and not preloaded \
            and (not frequency or prestress) and not (setup.get("dynamic") or {}).get("velocity"):
        raise ValueError("还没有加载荷")
    with tempfile.TemporaryDirectory(dir=workdir) as tmp, _Held(_LOCK) as held:
        gmsh = _gmsh()
        Bs, off = [], 0
        for k, body in enumerate(bodies):
            if k:
                gmsh.clear()
            b = dict(body)
            b["passive"] = len(bodies) > 1 or bool(bolts_in) or pressed or bool(frequency) or preloaded or moved
            b["connection_faces"] = [f for c in [*conns_in, *links_in] for side in ("a", "b") if c.get(side + "_body") == k
                                     for f in c.get(side + "_faces") or []] + \
                [f for pr in setup.get("probes") or [] if (pr.get("section") or {}).get("body") == k for f in pr["section"]["faces"]] + \
                list(body.get("rotor_faces") or []) + \
                [f for l in body.get("loads") or [] if RP.is_remote(l) for f in l["faces"]]      # 远端点连着的面（细则-F19）
            b["contact_faces"] = [f for c in conns_in if c["type"] == "contact" for side in ("a", "b")
                                  if c[side + "_body"] == k for f in c[side + "_faces"]]
            B = _shift(_prep_body(gmsh, b, setup, tmp), off)
            B["creep"] = b.get("creep")
            if setup.get("imperfection"):                     # 初始缺陷：线性屈曲的形状 × 幅值（细则-F15 决定 3）
                _add_imperfection(B, setup["imperfection"])
            off = int(max(B["ntags"].max(), max(B["P"]))) + 1
            Bs.append(B)
        # 一个节点只能有一个局部坐标系：固定的优先，其次整体坐标下的强制位移（含与坐标轴平行的对称面），再按先后
        fixed = set().union(*(B["fixed"] for B in Bs))
        seen = set(fixed) | {n for B in Bs for nodes, _v in B["dsp"] for n in nodes}
        for B in Bs:
            for nodes, *_ in B["cyl"] + B["rect"]:
                nodes -= seen
                seen |= nodes
            B["cyl"] = [c for c in B["cyl"] if c[0]]
            B["rect"] = [c for c in B["rect"] if c[0]]
            for nodes, _v in B["dsp"]:
                nodes -= fixed
        bolts = []
        for k, bl in enumerate(bolts_in, 1):
            B = Bs[bl["body"]]
            ref = off
            pairs, area, d, faces = _bolt_cut(B, bl, off + 1)
            off += len(pairs) + 2
            bolts.append({"k": k, "ref": ref, "pairs": pairs, "dir": d, "force": float(bl["force_n"]), "body": bl["body"], "faces": faces,
                          "point": np.asarray(bl["point_mm"], float), "area": area, "id": bl.get("id") or f"bolt{k}"})
        for B in Bs:                                                  # 点弹簧的地节点：沿弹簧方向离节点 1000 mm，固定（长一些，转动耦合小）
            B["ground"] = []
            for n, a, k, _name, _r in B.get("dsprings", []):
                B["ground"].append((off, n, np.asarray(B["P"][n], float) + 1000.0 * np.asarray(a, float), k))
                off += 1
        links, off = _links(Bs, links_in, off)
        used = {int(n) for c in conns_in for x in ("a", "b") for f in c[x + "_faces"] for n in np.unique(Bs[c[x + "_body"]]["conn"][f])} \
            | {int(n) for L in links for n in L["nodes"]}
        rigid, soft_rp, off = RP.build(Bs, off, used)          # 远端点（细则-F19）
        hmin = min(B["h"] for B in Bs)
        emax = max(B["mat"]["elastic_modulus_mpa"] for B in Bs)
        soft = [B["mat"]["elastic_modulus_mpa"] for B in Bs if B["mat"].get("hyper")]
        if (setup.get("dynamic") or {}).get("velocity") and not setup["dynamic"].get("penalty_scale"):      # 冲击（细则-F20）：接触先软后硬
            v0 = max(float(np.linalg.norm(v)) for v in setup["dynamic"]["velocity"].values())
            setup = {**setup, "dynamic": {**setup["dynamic"], "penalty_scale": DP.first_scale([B["mat"] for B in Bs], hmin, v0)}}
        conns = []
        for c in conns_in:
            c = dict(c)
            if c["type"] == "contact" and (setup.get("dynamic") or {}).get("velocity"):
                DP.small_side_first(c, Bs)
            if c["type"] == "bonded":
                c["tolerance_mm"] = float(c.get("tolerance_mm") or 0.1 * hmin)
            else:
                # 罚刚度（N/mm³）：PENALTY_FACTOR·E/h，缺省 10·E/h——穿透量约为接触压力的 h/(10E)，与单元变形相比可忽略、又不至于让迭代难收敛
                # 有橡胶时按软的一侧取：按钢取会比橡胶硬几万倍，迭代不收敛（细则-F14 预研用 20·E/h）
                sides = [Bs[c[x]]["mat"] for x in ("a_body", "b_body")]
                ep = min(x["elastic_modulus_mpa"] for x in sides) * 2 if soft and any(x.get("hyper") for x in sides) else emax
                c["penalty"] = PENALTY_FACTOR * ep / hmin * float(setup.get("contact_penalty_scale") or 1.0) * float((setup.get("dynamic") or {}).get("penalty_scale") or 1.0)
                c["mu"] = float(c.get("mu") or 0)
                # 粘着刚度取罚刚度的 1/10；完全法瞬态取 1/100：取 1/10 时，螺栓压紧、带摩擦的接头在瞬态里方程组会变奇异（细则-F13 PR ④ 实测）
                c["stick_slope"] = c["penalty"] / (100 if setup.get("dynamic") else 10)
            conns.append(c)
        contact = any(c["type"] == "contact" for c in conns)
        # 瞬态里零件有质量，不会算飞；加了弹簧反而拽住它（重块砸梁：吃掉 19 % 的能量，细则-F20）。先拧螺栓的那一步是静力，还要
        stab = _contact_prep(Bs, conns, bolts, pressed_expected=bool(setup.get("interference_expected")), links=links,
                             springs=not setup.get("dynamic") or bool(bolts) or any(L.get("adj") for L in links)) if contact else None
        n_el = sum(len(B["tets"]) + (len(B["hexes"]) if B.get("hexes") is not None else 0) for B in Bs)
        n_nodes = sum(len(B["ntags"]) for B in Bs)
        nlgeom = bool(setup.get("nlgeom"))
        buckle = int(setup.get("buckle") or 0)
        plastic = any(B.get("plastic") for B in Bs)
        if buckle and (contact or bolts or plastic):
            raise ValueError("线性屈曲不能带接触、螺栓预紧或弹塑性材料（线性屈曲以线弹性、固定的连接为前提）")
        dynamic = setup.get("dynamic")
        hyper = any(B["mat"].get("hyper") for B in Bs)
        creep = setup.get("creep")
        if (rigid or soft_rp) and (plastic or nlgeom or hyper or creep or dynamic or contact or bolts or any(L.get("adj") for L in links)):
            raise ValueError("远端约束、刚性连接、带质心位置的附加质量这一版只用于线性分析：不能带弹塑性、大变形、蠕变、完全法瞬态、接触和螺栓")
        if hyper:
            nlgeom = True
        if hyper and (frequency or buckle or dynamic or bolts or links_in):
            raise ValueError("超弹性材料这一版只用于静力，不能带屈曲、动力学、螺栓与弹簧类连接")
        if creep and (frequency or buckle or dynamic or any(lk["type"] != "bolt" for lk in links_in)):      # 螺栓可以带（细则-F15 决定 5）
            raise ValueError("蠕变这一版不能带屈曲、动力学、弹簧类连接")
        nonlin = (plastic or nlgeom) and not buckle and not dynamic
        sup_sets = []
        if nonlin:
            for i, (l, nodes, _d) in enumerate(sup_dofs_all := [c for B in Bs for c in B["sup_dofs"]], 1):
                if l["type"] != "elastic_support" and nodes:
                    sup_sets.append((f"SUP{i}", nodes))
        clamped = contact or bolts or any(L.get("adj") for L in links)
        if frequency and (plastic or nlgeom or buckle or (clamped and not prestress)):
            raise ValueError("模态与动力学只用于线性模型：不能带弹塑性、大变形；带接触、螺栓预紧时要勾“预应力”")
        if frequency and (any(B["delta_t"] or B.get("temps") for B in Bs) or any(v for B in Bs for _n, vals in B["dsp"] for v in vals.values())):
            raise ValueError("模态与动力学不能带温度载荷或非零的强制位移")
        if frequency and any(v for x in (*rigid, *soft_rp) for v in (x.get("bc") or {}).values()):
            raise ValueError("模态与动力学不能带温度载荷或非零的强制位移")
        if dynamic:
            if frequency or buckle or any(B["delta_t"] or B.get("temps") for B in Bs) or any(v for B in Bs for _n, vals in B["dsp"] for v in vals.values()):
                raise ValueError("完全法瞬态不能带温度载荷或非零的强制位移")
            if n_nodes * len(dynamic["times"]) > DT.MAX_NODE_OUTPUTS:
                raise TooBig(f"{n_nodes} 个节点 × {len(dynamic['times'])} 个输出时刻，结果文件太大：请把输出间隔调大，"
                             f"最多 {int(DT.MAX_NODE_OUTPUTS / n_nodes)} 个输出时刻")
            if dynamic.get("velocity") and any(B.get("hexes") is not None for B in Bs):
                raise ValueError("跌落、起步速度这一版只用四面体网格：把网格单元改成四面体")
            if dynamic.get("floor"):
                fl, off = DP.make_floor(Bs, conns, dynamic["floor"], off, dynamic["penalty_scale"])
                dynamic = {**dynamic, "_floor": fl}
                setup = {**setup, "dynamic": dynamic}
        linear_static = not (creep or dynamic or frequency or buckle or contact or nonlin or bolts or any(L.get("adj") for L in links))
        why_not = fast_reason(setup, Bs, conns, bolts, links, rigid, soft_rp)
        fast = _use_fast(setup, why_not)
        if (setup.get("history") or setup.get("staged")) and not fast:
            raise ValueError("分步加载要用接触快解法，这个模型用不了：" + (setup.get("_fast_failed") or why_not or "指定了 CalculiX"))
        if setup.get("loads_only"):                # 分步加载：只要这一步的载荷
            return {"forces": _nodal_loads(Bs), "dsp": [d for B in Bs for d in B["dsp"]], "mesh": [B["tets"].tobytes() for B in Bs]}
        if setup.get("dry"):                       # 只划网格、数节点（试算外推用，细则-F3 第二节第 3 条）
            return {"nodes": n_nodes, "elements": n_el, "linear_static": linear_static, "nonlinear": bool(nonlin), "fast_contact": fast}
        solver, solver_note = (FAST, "") if fast else pick_solver(n_nodes, linear_static)
        if contact and not fast:
            why = setup.get("_fast_failed") or why_not
            solver_note = (f"接触没有用快解法（{why}），用 CalculiX" if why else "按要求用 CalculiX") + ("；" + solver_note if solver_note else "")
        if setup.get("solver") and not fast and (linear_static or not setup["solver"].startswith("ITERATIVE")):
            solver, solver_note = setup["solver"], setup.get("solver_note") or ""
        superpose = bool(bolts or any(L.get("adj") for L in links)) and not (contact or nonlin or frequency or buckle or dynamic or creep)
        # 误差估计（细则-F14 决定 4）：线性静力、全是四面体、单元不太多（.dat 每单元 4 行）
        want_err = bool(setup.get("error_estimate")) and linear_static and not any(B["mat"].get("ortho") for B in Bs) and n_el <= ERROR_MAX_ELEMENTS \
            and all(B.get("hexes") is None and len(B["tets"]) for B in Bs)
        if not fast:
            _write_multi(os.path.join(tmp, "job.inp"), Bs, conns, bolts, contact, nlgeom=nlgeom, buckle=buckle, sup_sets=sup_sets,
                         frequency=frequency, prestress=prestress, solver=solver, links=links,
                         tref=float(setup.get("reference_temperature_c", 20.0)), superpose=superpose, accel_dirs=setup.get("accel_dirs") or (), dynamic=dynamic,
                         error_print=want_err, bulk_scale=float(setup.get("bulk_scale") or 1.0), creep=creep, remote=(rigid, soft_rp))
            _verify_multi(os.path.join(tmp, "job.inp"), Bs, loads_too=not (frequency and not prestress), links=links, remote=(rigid, soft_rp))
        held.release()                             # 网格与输入文件已写好，gmsh 用完：求解时让别的线程划网格（细则-F3 第 5 条并排算）
        if setup.get("probe"):                     # 试算：同一个网格分别用这几种求解器算，记耗时与内存峰值
            return {"nodes": n_nodes, "elements": n_el, "runs": _probe_runs(ccx, tmp, setup["probe"], setup)}
        budget = None
        if solver.startswith("ITERATIVE"):
            budget = float(os.environ.get("FAP_ITER_BUDGET_S") or 0) or setup.get("iter_budget_s")
        slow = None
        if dynamic:
            return _direct_result(ccx, tmp, setup, Bs, conns, 2 if (bolts or any(L.get("adj") for L in links)) else 1, n_nodes, n_el, t0)
        done = None
        if fast:
            done = _run_fast(Bs, conns, links, setup, os.path.join(tmp, "job.frd") if setup.get("keep_dir") else None)
            r = subprocess.CompletedProcess([ccx], 0, stdout="", stderr="")
            r.seconds, r.peak_mb = done["seconds"], done["peak_mb"]
        else:
            try:
                stop_s = setup.get("stop_after_s")             # 求塑性极限：到时限就停，用已收敛到的载荷（细则-F16 决定 4）
                r = _ccx(ccx, tmp, setup.get("time_limit_s", TIME_LIMIT_S), budget, setup.get("hard_limit_s"),
                         watch=(lambda t: t < stop_s and not _load_stuck(os.path.join(tmp, "job.sta"))) if stop_s else None)
                stuck = bool(stop_s) and (_load_stuck(os.path.join(tmp, "job.sta")) or (r.returncode != 0 and not r.stopped))
                if stop_s and r.stopped and r.seconds < stop_s and not stuck:
                    raise Cancelled("已停止，没有留下结果")
            except SlowIterative as e:
                slow = str(e)
                r = subprocess.CompletedProcess([ccx], 1, stdout="no convergence", stderr="")
        if solver.startswith("ITERATIVE") and "no convergence" in r.stdout:
            # 迭代法没收敛（CalculiX 报“*ERROR in PCG: no convergence”）：放得下就改直接法重算，并照实写进说明
            avail = available_mb()
            if avail is not None and estimate_mb("SPOOLES", n_nodes) > MEM_DIRECT_SHARE * avail:
                raise RuntimeError(f"迭代法（{solver}）没有收敛，直接法估计要 {estimate_mb('SPOOLES', n_nodes):.0f} MB、"
                                   f"本机可用 {avail:.0f} MB 放不下：请把网格尺寸调大，或检查约束是否足够、材料刚度是否相差太大")
            _set_solver(os.path.join(tmp, "job.inp"), "SPOOLES")
            again = (f"迭代法（{solver}）算了 {slow} 秒还没收敛（超过算前估计的 3 倍，多半是方程病态），改用直接法 SPOOLES 重算" if slow
                     else f"迭代法（{solver}）没有收敛，改用直接法 SPOOLES 重算")
            solver_note = (solver_note + "；" if solver_note else "") + again
            solver = "SPOOLES"
            r = _ccx(ccx, tmp, setup.get("time_limit_s", TIME_LIMIT_S))
        if solver == "SPOOLES" and linear_static and _crashed(r) \
                and estimate_mb(ITERATIVE, n_nodes) <= MEM_SHARE * (available_mb() or float("inf")):
            # 12-12 标定：Windows 安装包的 CalculiX 2.22 在约 39 万节点、9.5 GB 时直接法崩溃（退出码 0xC0000005，不出错误信息）。
            # 线性静力改用迭代法重算，并照实写进说明
            _set_solver(os.path.join(tmp, "job.inp"), "ITERATIVE CHOLESKY")
            solver_note = (solver_note + "；" if solver_note else "") + (
                f"直接法求解器异常退出（退出码 {r.returncode}，多半是内存不够），改用迭代法 ITERATIVE CHOLESKY 重算")
            solver = "ITERATIVE CHOLESKY"
            r = _ccx(ccx, tmp, setup.get("time_limit_s", TIME_LIMIT_S))
        frd = os.path.join(tmp, "job.frd")
        dat = os.path.join(tmp, "job.dat")
        if (r.returncode < 0 or _crashed(r)) and not getattr(r, "stopped", False):
            raise TooBig(f"计算被系统中止（退出码 {r.returncode}，多半是内存不够）：请把网格尺寸调大")
        history = _read_dat_totals(dat, {n for n, _ in sup_sets}) if nonlin else []
        partial = False
        if nonlin and (r.returncode != 0 or "*ERROR" in r.stdout) and history and os.path.exists(frd):
            partial = True                                          # 没算完全部载荷：如实报算到哪一成（塑性垮塌或不收敛）
        elif not fast and (r.returncode != 0 or not os.path.exists(frd) or "*ERROR" in r.stdout):
            err = [x for x in (r.stdout + r.stderr).splitlines() if "ERROR" in x or "error" in x]
            hint = "；可能有零件没有被约束住（只靠无摩擦接触时会整体滑动）" if contact else ""
            raise RuntimeError("求解失败：" + ("；".join(err[-3:]) or (r.stdout + r.stderr)[-400:]) + hint)
        if setup.get("keep_dir") and not partial:           # 留下求解器的输入与结果文件（FreeCAD 原生后处理读，ADR-0093 补充十二）
            os.makedirs(setup["keep_dir"], exist_ok=True)
            for name in ("job.inp", "job.frd", "job.dat"):
                if os.path.exists(os.path.join(tmp, name)):
                    shutil.copy(os.path.join(tmp, name), os.path.join(setup["keep_dir"], name))
        if frequency:
            res = _modal_result(Bs, tmp, n_nodes, n_el, t0, prestress, want_rigid=bool(setup.get("rigid_check") or setup.get("rotor")))
            if setup.get("rotor"):                                     # 转子动力学（细则-F18）：投影陀螺项要用单元和各面的节点
                res[0]["rotor_raw"] = [{"id": B["id"], "tets": B["tets"], "conn": B["conn"], "masses": B.get("masses", {}),
                                        "rho": B["mat"]["density_kg_m3"] * 1e-12} for B in Bs]
            if setup.get("mass_total"):                                # 总质量（t）：含支承面上的质量（CalculiX 报的“总有效质量”不含）
                res[0]["mass_t"] = sum(B["mass_t"] + sum(B.get("masses", {}).values()) for B in Bs) + sum(m for _n, m in RP.soft_masses(soft_rp))
            if setup.get("accel_dirs"):                                # 频率步是第 1 步，惯性静力从第 2 步起
                ids = res[0]["node_ids"]
                res[0]["accel_static"] = []
                for j in range(len(setup["accel_dirs"])):
                    bk = _first_step_blocks(frd, only=j + 2)
                    if not bk.get("DISP") or not bk.get("STRESS"):
                        raise RuntimeError("求解失败：没有读到惯性静力的结果（响应谱补缺失质量用）")
                    res[0]["accel_static"].append({"u": np.array([bk["DISP"].get(int(n), [0, 0, 0])[:3] for n in ids]),
                                                   "s": np.array([bk["STRESS"].get(int(n), [0] * 6)[:6] for n in ids])})
            if prestress and contact:                                  # 接触按静力结束时的状态冻结：写明每对贴没贴上（细则-F13 决定 1）
                n_static = 2 if (bolts or any(L.get("adj") for L in links)) else 1
                res[0]["frozen_contact"] = _frozen_contact(Bs, conns, _read_blocks(frd, upto=(n_static, 10 ** 9)).get("CONTACT") or {})
            return res
        if buckle:
            factors = _read_buckling(dat)
            if not factors:
                raise RuntimeError("求解失败：没有读到屈曲系数")
            return ({"nodes": n_nodes, "elements": n_el, "mesh_size_mm": round(min(B["h"] for B in Bs), 3),
                     "seconds": round(time.time() - t0, 1), "mesh_quality": _merge_quality([B["qual"] for B in Bs]),
                     "load_factors": [round(f, 6) for f in factors],
                     **({"_shapes": _mode_shapes_frd(frd, len(factors), [n for B in Bs for n in B["P"]])} if setup.get("shapes") else {})}, None, None)
        upto = _last_converged(os.path.join(tmp, "job.sta")) if partial else None
        if partial and upto is None:
            raise RuntimeError("求解失败：第一个增量就没有收敛（检查约束是否足够、载荷是否过大）")
        if setup.get("rates_only"):                        # 压溃分析只要载荷—位移历程（细则-F15 决定 3）
            last = history[-1]["load_fraction"] if partial and history else None
            if stop_s:
                return {"fraction": history[-1]["load_fraction"] if history else 0.0, "completed": not partial, "reached": stuck and partial,
                        "nodes": n_nodes, "elements": n_el, "seconds": round(time.time() - t0, 1)}
            return {"rates": _frd_rates(frd, last), "completed": not partial, "nodes": n_nodes, "elements": n_el,
                    "seconds": round(time.time() - t0, 1)}
        blocks = done["blocks"] if fast else _read_blocks(frd, upto)
        bolt_sof = {} if fast else _read_dat_sof(dat, {f"BS{bl['k']}" for bl in bolts})
        aux = done["aux"] if fast else _read_dat_nodes(dat, "LKAUX") if links or rigid or soft_rp else {}
        if superpose:                                    # 线性模型的螺栓预紧：两步相加（见 _write_multi 的 superpose）
            blocks, bolt_sof, aux = _superpose(frd, dat, blocks, bolt_sof, aux, links)
        disp, stress, forc = blocks.get("DISP", {}), blocks.get("STRESS", {}), blocks.get("FORC", {})
        peeq = {n: v[0] for n, v in (blocks.get("PE") or {}).items()}
        strain = blocks.get("TOSTRAIN") or {}
        creep_hist = _creep_history(frd, Bs) if creep else None
        lb_ = [L for L in links if L.get("adj")]
        bolt_t = _creep_bolts(dat, bolts, lb_) if creep and (bolts or lb_) else {}
        err_parts = None
        if want_err:
            gs = [errest.read_gauss_stress(dat, B["eid0"], len(B["tets"])) for B in Bs]
            if all(g is not None for g in gs):
                err_parts = [errest.estimate(B["tets"], B["P"], g, B["mat"]["elastic_modulus_mpa"], B["mat"]["poisson_ratio"])
                             for B, g in zip(Bs, gs)]
    P = {}
    for B in Bs:
        P.update(B["P"])
    constrained = set().union(*(B["constrained"] for B in Bs))
    forces, body_f = {}, {}
    for B in Bs:
        for n, f in B["forces"].items():
            forces[n] = forces.get(n, 0) + f
        for n, f in B["body_f"].items():
            body_f[n] = body_f.get(n, 0) + f
    springs = [c for B in Bs for c in B["springs"]]
    sup_dofs = [c for B in Bs for c in B["sup_dofs"]]
    h = Bs[0]["h"] if len(Bs) == 1 else hmin
    # 表面节点重新编号
    surf = np.concatenate([B["surf"] for B in Bs])
    face_of = np.concatenate([B["face_of"] for B in Bs])
    body_of = np.concatenate([np.full(len(B["surf"]), k) for k, B in enumerate(Bs)])
    corner = surf[:, :3]
    used_nodes = np.unique(corner)
    pos = np.array([P[int(n)] for n in used_nodes])
    U = np.array([disp.get(int(n), [0, 0, 0])[:3] for n in used_nodes])
    vm_all = {n: von_mises(s) for n, s in stress.items()}
    VM = np.array([vm_all.get(int(n), 0.0) for n in used_nodes])
    tri_idx = np.searchsorted(used_nodes, corner)
    umag = np.linalg.norm(U, axis=1)
    jmax = int(np.argmax(umag))
    # 评估用：离约束面 1.5h 以外的点（全部节点里找）
    allid = np.array(sorted(n for n in vm_all if n in P), np.int64)
    allp = np.array([P[int(n)] for n in allid])
    allvm = np.array([vm_all[int(n)] for n in allid])
    node_body = np.zeros(len(allid), np.int64)
    for k, B in enumerate(Bs):
        node_body[np.isin(allid, np.fromiter(B["P"].keys(), np.int64))] = k
    ok = np.ones(len(allid), bool)
    stats_excl = None
    if constrained:
        from scipy.spatial import cKDTree
        cp = np.array([P[n] for n in constrained])
        dist, _ = cKDTree(cp).query(allp)
        # ADR-0249 F2-8（线索 #34、#37(4)）：排除区用物理长度——至少 1.5 × 缺省网格尺寸（对角线 / 30），不随用户加密而缩小
        pall_ = np.array(list(P.values()), float)
        diag_ = float(np.linalg.norm(pall_.max(axis=0) - pall_.min(axis=0)))
        excl = 1.5 * max(float(setup.get("exclude_h_mm") or h), diag_ / 30)
        ok = dist > excl
        stats_excl = (excl, dist)
    if not ok.any():
        ok[:] = True
    ie = int(np.argmax(np.where(ok, allvm, -1)))
    ia = int(np.argmax(allvm))

    def face_at(nid):
        hit = [int(face_of[k]) for k in np.nonzero((surf == nid).any(axis=1))[0]]
        return sorted(set(hit)) or None

    tets_all = np.concatenate([B["tets"] if B.get("hexes") is None else _proxy_tets(B["hexes"]) for B in Bs])
    stats = {"nodes": n_nodes, "elements": n_el, "mesh_size_mm": round(h, 3), "seconds": round(time.time() - t0, 1),
             "vm_max_mpa": round(float(allvm[ie]), 3), "vm_max_at": [round(float(x), 3) for x in allp[ie]],
             "vm_max_faces": face_at(int(allid[ie])),
             "vm_peak_all_mpa": round(float(allvm[ia]), 3), "vm_peak_all_at": [round(float(x), 3) for x in allp[ia]],
             "u_max_mm": round(float(umag.max()), 6), "u_max_at": [round(float(x), 3) for x in pos[jmax]],
             "applied_force_n": [round(float(x), 3) for x in sum(forces.values(), np.zeros(3))]}
    if stats_excl:                                      # ADR-0249 F2-8：报告排除区大小与评估点离约束面多远
        stats["exclusion_mm"] = round(stats_excl[0], 4)
        stats["eval_to_constraint_mm"] = round(float(stats_excl[1][ie]), 4)
    from analysis.fea import safety  # ADR-0201 F1-1、F1-2
    stats["principal_min_mpa"] = round(float(safety.principal_min(stress, allid[ok]).min()), 3) if ok.any() else None
    pall = np.array(list(P.values()), float)
    stats["bbox_diag_mm"] = round(float(np.linalg.norm(pall.max(axis=0) - pall.min(axis=0))), 4)
    stats["rotation_max_rad"] = round(safety.max_rotation(tets_all, P, disp), 6)
    mq = _merge_quality([B["qual"] for B in Bs])
    fixed_at = mq.get("straightened_at", [])
    stats["local_quality"] = {                                        # ADR-0201 F1-7：两倍局部单元尺寸之内
        "最大应力": safety.local_quality(tets_all, P, allp[ie], 2 * _local_h(tets_all, P, int(allid[ie]), h), fixed_at),
        "最大位移": safety.local_quality(tets_all, P, pos[jmax], 2 * _local_h(tets_all, P, int(used_nodes[jmax]), h), fixed_at)}
    if not ok[ia] and allvm[ia] > 1.1 * allvm[ie]:
        over = 100 * (allvm[ia] / allvm[ie] - 1)
        stats["vm_peak_excluded_note"] = (
            f"全部节点的最大应力 {allvm[ia]:.4g} MPa 在支承面附近（评估时排除的区域，见 vm_peak_all_at），比评估最大应力 "
            f"{allvm[ie]:.4g} MPa 大 {over:.0f}%；支承处的应力受边界条件影响，评估不计，但真实结构在那里怎么受力要单独确认")
    if len(Bs) > 1:
        stats["vm_max_body"] = Bs[int(node_body[ie])]["id"]
    if nonlin:
        frac = history[-1]["load_fraction"] if history else 1.0
        if partial:
            frac = min(frac, 0.999999)
        stats["nonlinear"] = {"large_deformation": nlgeom, "plasticity": plastic, "completed": not partial,
                              "load_fraction_reached": round(frac, 6), "increments": len(history),
                              "history": _history(history, sup_sets, sup_dofs_all, _ext_total(Bs))}
        if partial:                                                 # 外载按已加到的比例核对平衡
            forces = {n: f * frac for n, f in forces.items()}
            body_f = {n: f * frac for n, f in body_f.items()}
    if creep_hist:
        stats["creep_history"] = creep_hist
        if bolt_t:
            stats["bolt_history"] = [{"id": k, "time_h": [round(max(t - v[0][0], 0.0), 9) for t, _f in v], "force_n": [round(f, 4) for _t, f in v]}
                                     for k, v in bolt_t.items()]
    for k, B in enumerate(Bs):                             # 各向异性实体：应力换到材料方向（细则-F15 决定 1）
        if B["mat"].get("ortho"):
            i = np.nonzero((node_body == k) & ok)[0]
            i = i if len(i) else np.nonzero(node_body == k)[0]
            stats.setdefault("ortho", []).append({"id": B["id"], "material": B["mat"]["name"], **CP.solid_stress(
                np.array([stress[int(allid[j])][:6] for j in i]), allp[i], B["mat"]["ortho"]["axes"])})
    stretch = {}
    if hyper:                                              # 主伸长比（细则-F14 决定 1）：最大、最小与位置，离约束面远的点里取
        for k, B in enumerate(Bs):
            sel = np.nonzero(node_body == k)[0] if B["mat"].get("hyper") else []
            sel = [i for i in sel if int(allid[i]) in strain]
            if not len(sel):
                continue
            lam = HY.stretches(np.array([strain[int(allid[i])][:6] for i in sel]))
            use = ok[sel] if ok[sel].any() else np.ones(len(sel), bool)
            a_, i_ = np.where(use, lam[:, 0], -1).argmax(), np.where(use, lam[:, 2], 1e9).argmin()
            stats.setdefault("rubber", []).append({
                "id": B["id"], "stretch_max": round(float(lam[a_, 0]), 6), "stretch_max_at": [round(float(x), 3) for x in allp[sel[a_]]],
                "stretch_min": round(float(lam[i_, 2]), 6), "stretch_min_at": [round(float(x), 3) for x in allp[sel[i_]]],
                "stretch_peak_all": round(float(lam[:, 0].max()), 6), "bulk_modulus_mpa": round(B["mat"]["hyper"]["bulk_used_mpa"], 6),
                "bulk_origin": B["mat"]["hyper"]["bulk_origin"], "shear_modulus_mpa": round(B["mat"]["hyper"]["shear_modulus_mpa"], 6),
                "element": "hex" if B.get("hexes") is not None else "tet"})
            stretch[B["id"]] = lam[use]
    if plastic:
        pe = {n: v for n, v in peeq.items() if n in P}
        if pe:
            n_pe = max(pe, key=pe.get)
            stats["peeq_max"] = round(float(pe[n_pe]), 6)
            stats["peeq_max_at"] = [round(float(x), 3) for x in P[n_pe]]
        else:
            stats["peeq_max"] = 0.0
    cf = mq.get("coarse_face")
    if cf:                                                            # 没按曲率加密的小特征离最大应力点多远（细则-F5 决定 3）
        lo, hi = np.asarray(cf["bbox_mm"][:3]), np.asarray(cf["bbox_mm"][3:])
        cf["to_vm_max_mm"] = round(float(np.linalg.norm(np.asarray(allp[ie], float) - np.clip(allp[ie], lo, hi))), 3)
    for b in mq.get("bad_elements", []):                             # 坏单元离最大应力点多远（线索 #32）
        b["to_vm_max_mm"] = round(float(np.linalg.norm(np.asarray(b["at_mm"]) - np.asarray(allp[ie], float))), 3)
    stats["mesh_quality"] = mq
    sw = {B["id"]: B["sweep"] for B in Bs if B.get("sweep")}
    if sw:                                                          # 扫掠六面体（细则-F5）：扫了的方向、层数；没扫成的原因
        stats["sweep"] = sw
    spring_r = {int(n): [-k * x for x in disp.get(int(n), [0, 0, 0])[:3]] for n, k in springs}
    points = {}
    for B in Bs:                                           # 点弹簧（ADR-0184）：弹簧推零件的力 = −k (u·a) a
        for n, a, k, name, role in B.get("dsprings", []):
            a = np.asarray(a, float)
            f = -k * float(np.dot(np.asarray(disp.get(int(n), [0, 0, 0])[:3], float), a)) * a
            cur = spring_r.setdefault(int(n), [0.0, 0.0, 0.0])
            spring_r[int(n)] = [cur[i] + f[i] for i in range(3)]
            info = points.setdefault(name, {"normal_n": 0.0, "tangential_n": np.zeros(3), **B["pinfo"].get(name, {})})
            if role == "n":
                info["normal_n"] += float(np.dot(f, a))
            else:
                info["tangential_n"] = info["tangential_n"] + f
    link_f = {}                                            # 连接单元经约束方程给各节点的力（支承面上的节点，RF 里含这一份，算反力时扣掉）
    if links:                                              # 连接单元：给两组面的力并进“弹簧力”（接地的就是反力，两侧的互相抵消）
        stats["links"] = []
        for L in links:
            res = LK.result(L, disp, aux)
            for n, f in res["nodal"].items():
                cur = spring_r.setdefault(int(n), [0.0, 0.0, 0.0])
                spring_r[int(n)] = [cur[i] + float(f[i]) for i in range(3)]
                link_f[int(n)] = link_f.get(int(n), np.zeros(3)) + np.asarray(f, float)
            stats["links"].append(_link_stats(L, res))
        lb = [L for L in links if L.get("adj")]
        if lb:                                             # 螺栓连接（细则-F11）：预紧、工作力、剩余夹紧力、松脱与强度
            clamps = _bolt_clamps(lb, conns, Bs, blocks.get("CONTACT") or {}, P)
            stats.setdefault("bolts", [])
            for L in lb:
                stats["bolts"].append(_bolt_stats(L, LK.result(L, disp, aux), clamps[L["id"]]))
    for name, info in points.items():
        info["normal_n"] = round(info["normal_n"], 6)
        info["tangential_n"] = [round(float(x), 6) for x in info["tangential_n"]]
    if points:
        stats["point_springs"] = points
    cl_ = [c for B in Bs for c in B.get("coarse_loads", [])]
    if cl_:
        stats["coarse_loads"] = cl_
    ext = dict(forces)                                     # 全部外载的节点力：面上的 + 体力的
    for n, f in body_f.items():
        ext[n] = ext.get(n, 0) + f
    # 接触力作用在两面的同一个空间点上；按原位置算力矩时，它落在相距“两侧相对位移”的两个材料点上，多出
    # Σ 相对位移 × 接触力 的力偶（摩擦滑动 0.2 mm 时约占 0.5 %；过盈配合两环轴向伸缩不同也有）。这一项估出上界，从力矩误差里扣除
    slip_m = sum(_contact_couple(c, Bs, P, disp, blocks.get("CONTACT") or {}) for c in conns if c["type"] == "contact")
    # 大变形：平衡在变形后的位置上成立，力矩按变形后的位置算（节点力的方向 CalculiX 已按整体坐标给出，载荷方向不随转动）
    Pb = {n: np.asarray(p) + np.asarray(disp.get(n, [0, 0, 0])[:3]) for n, p in P.items()} if nlgeom else P
    if rigid or soft_rp:                                   # 远端点（细则-F19）：约束给面的力并进反力
        stats["remote_points"], push = RP.result(rigid, soft_rp, disp, forc, ext, aux, P)
        for x in stats["remote_points"]:
            x["body"] = Bs[x.pop("body_index")]["id"]
        for n, f in push.items():
            cur = spring_r.setdefault(int(n), [0.0, 0.0, 0.0])
            spring_r[int(n)] = [cur[i] + float(f[i]) for i in range(3)]
            link_f[int(n)] = link_f.get(int(n), np.zeros(3)) + np.asarray(f, float)
    rf_c = _constrained_rf(sup_dofs, forc, ext, link_f)
    stats["balance"] = _balance(ext, rf_c, Pb, springs=spring_r, slip_moment=slip_m)
    if body_f:
        stats["body_force_n"] = [round(float(x), 6) for x in sum(body_f.values(), np.zeros(3))]
    prs = setup.get("probes") or []
    stats["probes"] = _probes([p for p in prs if p.get("point_mm") is not None], P, disp, stress) + \
        _section_probes([p for p in prs if p.get("section")], Bs, forc, P)
    lin = [p for p in prs if p.get("linearize")]
    if lin:                                                # 应力线性化（细则-F13 决定 5）：线画不出来的只标这一条，不拦整个结果
        from analysis.fea import linearize as LN
        stats["linearized"] = []
        for p in lin:
            try:
                sp = p["linearize"]
                stats["linearized"].append({"id": p["id"], **LN.run(sp, Bs[sp["body"]], stress, constrained, sp.get("axis"))})
            except LN.PathError as e:
                stats["linearized"].append({"id": p["id"], "error": str(e), "assessment": {"verdict": "unknown", "text": str(e)}})
    stats["support_reactions"] = _support_reactions(sup_dofs, forc, ext, spring_r, P, link_f)
    secs = []
    for B in Bs:                                        # ADR-0249 F2-8：平面固定支承截面上的薄膜 + 弯曲（约束面附近的评定量）
        for sec in B.get("sections") or []:
            i = next((k for k, (l, _n, _d) in enumerate(sup_dofs) if l is sec["l"]), None)
            if i is None:
                continue
            rr = stats["support_reactions"][i]
            secs.append({"faces": sec["l"].get("faces"), **section_stress(sec, rr["force_n"], rr["moment_nmm"])})
    if secs:
        stats["support_sections"] = secs
    stats["vm_max_node"] = int(allid[ie])
    stats["vm_max_local_h_mm"] = _local_h(tets_all, P, int(allid[ie]), h)
    if setup.get("track_point_mm") is not None:              # 收敛核查：加密球内（各层同一区域）的最大应力
        q = np.asarray(setup["track_point_mm"], float)
        near = ok & (np.linalg.norm(allp - q, axis=1) <= float(setup["track_radius_mm"]))
        cand = np.nonzero(near if near.any() else ok)[0]
        it = int(cand[np.argmax(allvm[cand])])
        stats["vm_at_track_mpa"] = round(float(allvm[it]), 3)
        stats["track_local_h_mm"] = _local_h(tets_all, P, int(allid[it]), h)
    if len(Bs) == 1:
        materials.safety(stats, Bs[0]["mat"], optional=bool(setup.get("strength_optional")))
    else:                                                  # 每个实体按自己的材料；总的安全系数取最小
        per = []
        for k, B in enumerate(Bs):
            sel = ok & (node_body == k)
            if not sel.any():
                sel = node_body == k
            j = int(np.argmax(np.where(sel, allvm, -1)))
            st = {"vm_max_mpa": round(float(allvm[j]), 3)}
            materials.safety(st, B["mat"], optional=bool(setup.get("strength_optional")))
            per.append({"id": B["id"], "vm_max_mpa": st["vm_max_mpa"], "vm_max_at": [round(float(x), 3) for x in allp[j]],
                        **{k2: st[k2] for k2 in ("strength_mpa", "strength_kind", "safety_factor") if k2 in st}})
        stats["bodies"] = per
        sfs = [x["safety_factor"] for x in per if "safety_factor" in x]
        if sfs:
            worst = min(per, key=lambda x: x.get("safety_factor", math.inf))
            stats.update(strength_mpa=worst["strength_mpa"], strength_kind=worst["strength_kind"], safety_factor=min(sfs),
                         safety_body=worst["id"])
    tref = float(setup.get("reference_temperature_c", 20.0))
    tinfo = _temperature_stats(Bs, node_body, allid, allvm, allp, ok, tref)
    if tinfo:                                              # 细则-F11 决定 4、5：各实体的温度范围、按节点温度的强度与安全系数
        stats["temperatures"] = tinfo
        _apply_temperature_safety(stats, tinfo)
    if bolts:
        stats.setdefault("bolts", [])
        for bl in bolts:
            sof = bolt_sof.get(f"BS{bl['k']}") or []
            final = float(np.dot(sof[-1], bl["dir"])) if sof else None          # 正为拉
            stats["bolts"].append({"id": bl["id"], "preload_n": bl["force"], "section_area_mm2": round(bl["area"], 3),
                                   "force_n": round(final, 3) if final is not None else None})
    cont = blocks.get("CONTACT") or {}
    if conns and any(c["type"] == "contact" for c in conns):
        press = [v[3] for v in cont.values() if len(v) > 3]
        stats["contact"] = {"max_pressure_mpa": round(float(max(press)), 4) if press else 0.0,
                            "nodes_in_contact": int(sum(1 for x in press if x > 1e-9)), "pairs": []}
        for c, exact in zip(conns, done["pairs"] if done else [None] * len(conns), strict=True):      # ADR-0249 F2-7：每个接触对的法向合力、最大压力位置、从面网格尺寸（估接触区分辨率）
            if c["type"] != "contact":
                continue
            ta = np.concatenate([Bs[c["a_body"]]["conn"][f] for f in c["a_faces"]])
            pa = {int(n): float(cont[n][3]) for n in np.unique(ta.ravel()) if n in cont and len(cont[n]) > 3}
            areas = nodal_areas(ta, P)
            fn = sum(pa.get(int(n), 0.0) * a for n, a in areas.items())
            nmax = max(pa, key=pa.get) if pa else None
            near = [t for t in ta if nmax is not None and np.linalg.norm(P[int(t[0])] - P[nmax]) < 4 * _mean_edge(ta, P)]
            stats["contact"]["pairs"].append({
                "id": c.get("id"), "normal_force_n": round(float(fn), 4),
                "max_pressure_mpa": round(max(pa.values()), 4) if pa else 0.0,
                "max_pressure_at": [round(float(x), 4) for x in P[nmax]] if nmax is not None else None,
                "local_h_mm": round(_mean_edge(np.array(near), P) if near else _mean_edge(ta, P), 4)})
            pr = stats["contact"]["pairs"][-1]
            tb = np.concatenate([Bs[c["b_body"]]["conn"][f] for f in c["b_faces"]])
            pr.update(CD.pair_status(ta, P, cont, float(c.get("mu") or 0.0), areas))       # 细则-F4 决定 4：状态、穿透、滑移
            if exact:                                       # 快解法按积分点的精确统计（节点值只用来画云图）
                pr.update(exact)
            pr["body_pressure_mpa"] = CD.body_pressure(ta, tb, P, stress, cont)
            pr["max_gap_mm"] = CD.open_gap(ta, tb, P, disp, cont)
            pr["contact_local_h_mm"] = round(_mean_edge(ta, P), 4)
            if c.get("initial"):
                pr["initial"] = c["initial"]
            # 决定 2：两侧零件都只有这一对连接（也没有螺栓）时，各自受力平衡算出的接触力应等大反向
            if all(_only_link(c, conns, side) for side in ("a", "b")) and not bolts:
                fa = CD.free_body_force(Bs[c["a_body"]]["P"].keys(), ext, rf_c, spring_r)
                fb = CD.free_body_force(Bs[c["b_body"]]["P"].keys(), ext, rf_c, spring_r)
                pr["action_reaction"] = CD.action_reaction(fa, fb)
        if stab:
            ref = max(sum(float(np.linalg.norm(f)) for f in ext.values()), sum(float(np.linalg.norm(f)) for f in rf_c.values()))
            got = sum(float(np.linalg.norm(spring_r.get(int(n), [0, 0, 0]))) for n in stab["nodes"])
            stats["contact"]["stabilized"] = {"bodies": stab["bodies"], "share": round(got / ref, 6) if ref > 0 else None,
                                              "stiffness_n_per_mm": stab["k_total"]}
        cnotes = [x for c in conns for x in c.get("notes") or []]
        if cnotes:
            stats["contact"]["notes"] = cnotes
        if setup.get("keep_dir") and not partial:        # 细则-F4 PR ④：界面上的接触状态 / 压力 / 穿透 / 滑移云图
            fl = CD.node_fields([(np.concatenate([Bs[c["a_body"]]["conn"][f] for f in c["a_faces"]]), float(c.get("mu") or 0.0))
                                 for c in conns if c["type"] == "contact"], P, cont)
            if fl:
                with open(os.path.join(setup["keep_dir"], "contact_fields.json"), "w", encoding="utf-8") as fh:
                    json.dump(fl, fh)
    surface = {"positions": np.round(pos, 4), "triangles": tri_idx.astype(np.int32),
               "face_of_triangle": face_of.astype(np.int32), "vm": np.round(VM, 4), "u": np.round(U, 7)}
    if len(Bs) > 1:
        surface["body_of_triangle"] = body_of.astype(np.int32)
    if err_parts:
        stats["error_estimate"] = errest.summary(err_parts)
        dens = {int(n): v for p in err_parts for n, v in zip(p["node_ids"], p["node_density"])}
        mean = sum(p["total2"] for p in err_parts) / sum(float(p["volume"].sum()) for p in err_parts)
        if mean > 0:                                       # 误差分布：该处误差能密度的平方根 / 全体平均能量密度的平方根
            surface["error"] = np.round([math.sqrt(dens.get(int(n), 0.0) / mean) for n in used_nodes], 6)
            if setup.get("keep_dir"):                      # 界面上的误差分布云图（细则-F14 决定 4）
                with open(os.path.join(setup["keep_dir"], "error_field.json"), "w", encoding="utf-8") as fh:
                    json.dump({"points_mm": surface["positions"].tolist(), "triangles": surface["triangles"].tolist(),
                               "error": surface["error"].tolist()}, fh)
    stats["solver"] = solver
    if fast:
        stats["contact_iterations"], stats["load_splits"] = done["iterations"], done["parts"]
    else:
        stats["solver_version"] = ccx_version(ccx)             # 细则-F4：结果里记下求解器版本
    if solver_note:
        stats["solver_note"] = solver_note
    stats["solve_seconds"] = round(r.seconds, 2)           # 这一次求解本身（细则-F3：估计与实测对比）
    if r.peak_mb:
        stats["solve_peak_mb"] = round(r.peak_mb, 1)
    return stats, surface, {"vm": vm_all, "nodes": P, "stress": stress,                       # 应力张量、节点所属实体：疲劳用（细则-F11）
                            "node_body": {int(n): int(k) for n, k in zip(allid, node_body)},
                            "body_tets": {k: B["tets"] if B.get("hexes") is None else _proxy_tets(B["hexes"]) for k, B in enumerate(Bs)   # 查截面屈服用（细则-F25）
                                          if len(B["tets"]) or B.get("hexes") is not None},
                            "crack": _crack_fields(Bs, disp), "stretch": stretch, "work_nmm": sum(float(np.dot(f, disp[n])) for B in Bs for n, f in B["forces"].items() if n in disp),
                             "error_parts": err_parts, "body_h_mm": [float(B["h"]) for B in Bs],
                            "eval_nodes": {int(n) for n in allid[ok]}}   # 与最大应力同一个评估区（排除约束面附近）


def _crack_fields(Bs, disp) -> dict | None:
    """带裂纹的那个实体：沿前缘的 J 与 K（细则-F16）"""
    B = next((b for b in Bs if b.get("crack")), None)
    if B is None:
        return None
    n = max(B["P"]) + 1
    X, U = np.zeros((n, 3)), np.zeros((n, 3))
    for k, p in B["P"].items():
        X[k] = p
        U[k] = disp.get(k, [0, 0, 0])[:3]
    return {"frame": B["crack"], "field": CK.intensity(B["crack"], X, B["tets"], U, float(B["mat"]["elastic_modulus_mpa"]),
                                                       float(B["mat"]["poisson_ratio"]), B.get("body_density"))}


def _links(Bs, links_in, off):
    """连接单元（细则-F4 决定 6）：两组面的运动算子、刚度、预载；返回 (连接列表, 下一个空的节点号)"""
    P = {}
    for B in Bs:
        P.update(B["P"])
    local = set()                                         # 用局部坐标的节点（圆柱面支承、斜对称面）：方程按整体坐标写，不能混用
    for B in Bs:
        for nodes, *_ in B["cyl"] + B["rect"]:
            local |= set(nodes)
    out = []
    cells = _bolt_cells(Bs, links_in, P)                  # 几根螺栓共用一组面时，各取离自己孔轴最近的那一片（细则-F11）
    for j, lk in enumerate(links_in, 1):
        name = lk.get("id") or f"连接{j}"
        Ba = Bs[lk["a_body"]]
        # 共用面上分出来的那一片只用角点耦合（线性三角形权重）：方程项数约为全部边中点的三分之一，稠密块小一个数量级
        ta = cells[j - 1]["a"] if j - 1 in cells else np.concatenate([Ba["conn"][f] for f in lk["a_faces"]])
        wa = _corner_weights(ta, P) if j - 1 in cells else LK.weights(ta, P)
        Bb, wb = None, None
        if lk.get("b_body") is not None:
            Bb = Bs[lk["b_body"]]
            tb = cells[j - 1]["b"] if j - 1 in cells else np.concatenate([Bb["conn"][f] for f in lk["b_faces"]])
            wb = _corner_weights(tb, P) if j - 1 in cells else LK.weights(tb, P)
        if j - 1 in cells:
            lk = {**lk, "_axis_hint": cells[j - 1]["axis"]}
        if local & (set(wa) | set(wb or ())):
            raise ValueError(f"连接 {name} 的面和圆柱面支承 / 斜对称面共用节点（那些节点用局部坐标）：请把连接面和支承面分开")
        e = max(B["mat"]["elastic_modulus_mpa"] for B in (Ba, Bb) if B is not None)
        if lk["type"] == "bolt":
            lk = _bolt_link(lk, wa, wb, P, name)
        L = LK.build({**lk, "_area_mm2": sum(nodal_areas(ta, P).values())}, wa, wb, P, e)
        L.update(id=name, type=lk["type"], kind=lk.get("kind"), a_body=lk["a_body"], b_body=lk.get("b_body"), dt=off, dr=off + 1)
        off += 2
        if lk["type"] == "bolt":                          # 调节节点（第一步加 −F0，第二步锁住），见 bolts.py
            L.update(adj=off, bolt=lk["_bolt"])
            off += 1
        for n, f in LK.preload(lk, wa, wb, P).items():
            owner = Ba if n in Ba["P"] else Bb
            owner["forces"][n] = owner["forces"].get(n, 0) + f
        if Bb is None:                                    # 接地的连接相当于支承：评估最大应力时离它 1.5h 以外
            Ba["constrained"] = set(Ba["constrained"]) | set(wa)
        out.append(L)
    return out, off


def _temperature_stats(Bs, node_body, allid, allvm, allp, ok, tref):
    """有温度载荷的实体：温度范围（℃）；材料有温度表时按每个节点的温度取强度，算安全系数（细则-F11 决定 5）。
    温度超出表的区间 → 该项判不了（None + 原因），不外推"""
    out = []
    for k, B in enumerate(Bs):
        if not (B.get("temps") or B.get("delta_t")):
            continue
        m = B["mat"]
        nt = B.get("temps") or {int(n): tref + float(B["delta_t"]) for n in B["ntags"]}
        vals = np.array(list(nt.values()), float)
        it = {"id": B["id"], "t_min_c": round(float(vals.min()), 3), "t_max_c": round(float(vals.max()), 3),
              "source": B.get("temps_src") or "uniform",
              "table": bool(m.get("temperature_table"))}
        if m.get("temperature_table"):
            out_of = []
            for key, name in (("elastic_modulus_mpa", "弹性模量"), ("thermal_expansion_per_k", "线膨胀系数")):
                pts = materials.table_points(m, key)
                lo = min(20.0, pts[0][0]) if pts and key == "thermal_expansion_per_k" else (pts[0][0] if pts else 0)
                # 线膨胀系数是“20 ℃ 到该温度”的平均值：20 ℃ 到表首之间取表首的值（CalculiX 也这样取），不算外推
                if pts and (vals.min() < lo - 1e-9 or vals.max() > pts[-1][0] + 1e-9):
                    out_of.append(f"{name}（表内 {lo:g}–{pts[-1][0]:g} ℃）")
            it["out_of_table"] = out_of
            skey = "ultimate_strength_mpa" if m.get("brittle") else "yield_strength_mpa"
            sel = ok & (node_body == k)
            if not sel.any():
                sel = node_body == k
            best, missing = None, None
            for j in np.nonzero(sel)[0]:
                t = nt.get(int(allid[j]), tref)
                st = materials.at_temperature(m, skey, t)
                if st is None:
                    missing = t
                    break
                sf = st / max(float(allvm[j]), 1e-9)
                if best is None or sf < best[0]:
                    best = (sf, j, t, st)
            it["strength_kind"] = "抗拉强度" if m.get("brittle") else "屈服强度"
            if missing is not None:
                pts = materials.table_points(m, skey)
                rng = f"{pts[0][0]:g}–{pts[-1][0]:g} ℃" if pts else "没有这一项"
                it["safety_unknown"] = f"{missing:.4g} ℃ 超出 {m.get('name') or m['id']} 的{it['strength_kind']}温度表（{rng}），强度不外推"
            elif best is not None:
                sf, j, t, st = best
                it.update(safety_factor=round(sf, 3), strength_mpa=round(st, 3), at_temperature_c=round(t, 3),
                          vm_at_mpa=round(float(allvm[j]), 3), at=[round(float(x), 3) for x in allp[j]])
        out.append(it)
    return out


def _apply_temperature_safety(stats, tinfo):
    """有温度表的实体：安全系数换成按节点温度的强度算的（取最小）；判不了的不给"""
    per = {b["id"]: b for b in stats.get("bodies") or []}
    for it in tinfo:
        if not it["table"]:
            continue
        tgt = per.get(it["id"]) if per else stats
        if tgt is None:
            continue
        if it.get("safety_unknown"):
            for k in ("safety_factor", "strength_mpa"):
                tgt.pop(k, None)
            tgt["safety_unknown"] = it["safety_unknown"]
        elif it.get("safety_factor") is not None:
            tgt.update(safety_factor=it["safety_factor"], strength_mpa=it["strength_mpa"], strength_kind=it["strength_kind"],
                       strength_temperature_c=it["at_temperature_c"])
    if per:
        sfs = [b for b in per.values() if b.get("safety_factor") is not None]
        if any(b.get("safety_unknown") for b in per.values()):
            stats["safety_factor"] = None
            stats["safety_unknown"] = "；".join(b["safety_unknown"] for b in per.values() if b.get("safety_unknown"))
        elif sfs:
            w = min(sfs, key=lambda b: b["safety_factor"])
            stats.update(safety_factor=w["safety_factor"], strength_mpa=w["strength_mpa"], strength_kind=w["strength_kind"],
                         safety_body=w["id"])
    elif stats.get("safety_unknown"):
        stats["safety_factor"] = None


def _corner_weights(tris, P):
    """只用角点的面积权重（每个三角形面积的三分之一给三个角点），和为 1"""
    w = {}
    for t in np.asarray(tris)[:, :3]:
        a, b_, c = (np.asarray(P[int(x)], float) for x in t)
        ar = np.linalg.norm(np.cross(b_ - a, c - a)) / 6
        for x in t:
            w[int(x)] = w.get(int(x), 0.0) + ar
    tot = sum(w.values())
    if tot <= 0:
        raise ValueError("连接面面积为 0")
    return {n: v / tot for n, v in w.items()}


def _tri_normal_area(tris, P):
    """面三角形（角点前三列）的面积加权平均法向（未归一）与总面积"""
    v = np.zeros(3)
    for t in np.asarray(tris)[:, :3]:
        a, b_, c = (np.asarray(P[int(x)], float) for x in t)
        v += np.cross(b_ - a, c - a) / 2
    return v


def _tri_centroid(tris, P):
    cs, ws = np.zeros(3), 0.0
    for t in np.asarray(tris)[:, :3]:
        a, b_, c = (np.asarray(P[int(x)], float) for x in t)
        w = np.linalg.norm(np.cross(b_ - a, c - a)) / 2
        cs += w * (a + b_ + c) / 3
        ws += w
    return cs / max(ws, 1e-30)


def _planar(tris, P, tol=1e-3) -> bool:
    """这组面三角形是否在一个平面上（面积加权法向之和的长度 ≈ 总面积）"""
    tot = 0.0
    for t in np.asarray(tris)[:, :3]:
        a, b_, c = (np.asarray(P[int(x)], float) for x in t)
        tot += np.linalg.norm(np.cross(b_ - a, c - a)) / 2
    return tot > 0 and float(np.linalg.norm(_tri_normal_area(tris, P))) >= (1 - tol) * tot


def _bolt_cells(Bs, links_in, P):
    """几根螺栓的头部面（或螺纹面）是同一组面时（法兰一整圈端面上 4 颗螺栓），各螺栓只耦合离自己孔轴最近的那一片三角形里、
    孔轴周围直径 2d 圆内的部分，
    孔轴过“没被共用的那一侧”（如螺纹孔的圆柱面）的形心、沿共用平面的法向。两侧都被共用 → 定不出孔轴，报错。
    没有共用、一侧平面一侧不是（单颗螺栓压在整块顶面上、拧进孔里）的也按这样取。
    返回 {连接下标: {"a": 三角形, "b": 三角形, "axis": (点, 方向)}}，只含上面这两种螺栓"""
    bolts = [(j, lk) for j, lk in enumerate(links_in) if lk["type"] == "bolt"]
    if not bolts:
        return {}
    key = lambda lk, s: (lk[s + "_body"], tuple(sorted(lk[s + "_faces"])))
    shared = {s: {} for s in ("a", "b")}
    for j, lk in bolts:
        for s in ("a", "b"):
            shared[s].setdefault(key(lk, s), []).append(j)
    out = {}
    tris = lambda lk, s: np.concatenate([Bs[lk[s + "_body"]]["conn"][f] for f in lk[s + "_faces"]])
    axes = {}
    for j, lk in bolts:
        sa, sb = len(shared["a"][key(lk, "a")]) > 1, len(shared["b"][key(lk, "b")]) > 1
        if not (sa or sb):
            # 没有共用：一侧是平面（如盖板顶面）、另一侧不是（如螺纹孔的圆柱面）时同样处理——孔轴过孔面形心、沿平面法向，
            # 平面只耦合孔轴周围直径 2d 的圆内。整块顶面都耦合会让约束方程稠密到算不动（细则-F11 PR ⑤ 界面验收发现），
            # 用两面形心连线当孔轴在孔不居中时也偏。两侧都是平面的（标准题的四分之一模型）照旧
            pa, pb = _planar(tris(lk, "a"), P), _planar(tris(lk, "b"), P)
            if pa == pb:
                continue
            sa, sb = pa, pb
        name = lk.get("id") or f"连接{j + 1}"
        if sa and sb:
            raise ValueError(f"螺栓 {name} 的头部面和螺纹面都被几根螺栓共用，定不出各自的孔轴：螺纹一侧请选螺纹孔的圆柱面（或每颗螺栓各自的面）")
        own, sh = ("b", "a") if sa else ("a", "b")
        pt = _tri_centroid(tris(lk, own), P)
        nv = _tri_normal_area(tris(lk, sh), P)
        if np.linalg.norm(nv) < 1e-9:
            raise ValueError(f"螺栓 {name} 共用的那组面不是平面（法向互相抵消），定不出孔轴方向")
        z = nv / np.linalg.norm(nv)
        c_sh = _tri_centroid(tris(lk, sh), P)
        if (np.dot(c_sh - pt, z) < 0) == (sh == "a"):    # 方向：从螺纹一侧指向头部一侧
            z = -z
        axes[j] = (pt, z, sh)
    for j, lk in bolts:
        if j not in axes:
            continue
        pt, z, sh = axes[j]
        group = shared[sh][key(lk, sh)]
        T = tris(lk, sh)
        cen = np.array([np.mean([np.asarray(P[int(x)], float) for x in t[:3]], axis=0) for t in T])
        dist = []
        for g in group:
            if g not in axes:
                raise ValueError("共用一组面的几根螺栓，另一侧都要各自选面（如各自的螺纹孔圆柱面）")
            p2, z2, _ = axes[g]
            r = cen - p2
            dist.append(np.linalg.norm(r - np.outer(r @ z2, z2), axis=1))
        mine = np.argmin(np.array(dist), axis=0) == group.index(j)
        # 只耦合孔轴周围直径 2d 的圆内（按带平垫圈的支承面：ISO 7089 垫圈外径 M5–M12 正好是 2d）：共用的面往往是整圈法兰面、
        # 载荷面还会加密，整片耦合会让约束方程稠密到算不动，也不符合螺栓头只压一圈的实际
        rw = float(lk["_bolt"]["nominal_diameter_mm"])
        near = dist[group.index(j)] <= rw
        if (mine & near).sum() >= 3:
            mine = mine & near
        if not mine.any():
            raise ValueError(f"螺栓 {lk.get('id') or j + 1} 在共用的面上分不到区域：检查孔的位置")
        own = "b" if sh == "a" else "a"
        out[j] = {sh: T[mine], own: tris(lk, own), "axis": (pt, z)}
    return out


def _bolt_link(lk, wa, wb, P, name):
    """螺栓 → 连接单元：孔轴、夹紧长度、刚度；连接点放在孔轴上两组面之间的中点。
    孔轴：一般取两组面形心的连线；几根螺栓共用一组面时由 _bolt_cells 给（过自己那一侧形心、沿共用平面法向）"""
    ca = sum(w * np.asarray(P[n], float) for n, w in wa.items())
    cb = sum(w * np.asarray(P[n], float) for n, w in wb.items())
    if lk.get("_axis_hint") is not None:
        p0, z = lk["_axis_hint"]
        lc0 = abs(float(np.dot(ca - cb, z)))
        if lc0 < 1e-6:
            raise ValueError(f"螺栓 {name} 的头部面和螺纹面沿孔轴没有距离：检查选的面")
        cb = p0 + z * float(np.dot(cb - p0, z))
        ca = cb + z * lc0
        d = ca - cb
    else:
        d = ca - cb
        if np.linalg.norm(d) < 1e-6:
            raise ValueError(f"螺栓 {name} 的头部面和螺纹面形心重合，定不出孔轴：检查选的面")
        z = d / np.linalg.norm(d)
    bl = lk["_bolt"]
    lc = float(bl.get("clamp_length_mm") or np.linalg.norm(d))
    ktr, kro = BT.stiffness(bl["e_mpa"], bl["nu"], bl["stress_area_mm2"], lc)
    out = dict(lk, _axis=z, _k_tr=ktr, _k_ro=kro, point_mm=list((ca + cb) / 2.0))
    out["_bolt"] = {**bl, "clamp_length_mm": lc, "axial_stiffness_n_per_mm": ktr[2], "axis": z}
    return out


def _bolt_stats(L, res, clamp):
    """一根螺栓（连接单元）的结果与核查"""
    bl = L["bolt"]
    f = -float(res["force_local"][2])                     # 连接给头部一侧的力沿 −z（拉近）= 螺栓拉力
    out = {"id": L["id"], "kind": "connector", "preload_n": round(bl["preload_n"], 3), "force_n": round(f, 3),
           "increment_n": round(f - bl["preload_n"], 3), "stress_area_mm2": round(bl["stress_area_mm2"], 4),
           "clamp_length_mm": round(bl["clamp_length_mm"], 4), "axial_stiffness_n_per_mm": round(bl["axial_stiffness_n_per_mm"], 3),
           "nominal_diameter_mm": bl["nominal_diameter_mm"], "point_mm": [round(float(x), 4) for x in L["point"]],
           "axis": [round(float(x), 6) for x in bl["axis"]]}
    for k in ("property_class", "tightening_torque_nm", "torque_coefficient"):
        if bl.get(k) is not None:
            out[k] = bl[k]
    if clamp is not None:
        out["residual_clamp_n"] = round(float(clamp), 3)
    out["loosening"] = BT.loosening(out)
    out["strength"] = BT.strength(out)
    return out


def _bolt_clamps(lbolts, conns, Bs, cont, P):
    """各螺栓的剩余夹紧力：头部、螺纹两侧实体之间的接触对，接触面节点按离哪根螺栓轴最近分组，压力 × 节点面积求和。
    两侧实体之间没有接触对 → None（绑定分不开，判不了松脱）"""
    out = {L["id"]: None for L in lbolts}
    for c in conns:
        if c["type"] != "contact":
            continue
        mine = [L for L in lbolts if {L["a_body"], L["b_body"]} == {c["a_body"], c["b_body"]}]
        if not mine:
            continue
        ta = np.concatenate([Bs[c["a_body"]]["conn"][f] for f in c["a_faces"]])
        areas = nodal_areas(ta, P)
        for L in mine:
            out[L["id"]] = out[L["id"]] or 0.0
        for n, a in areas.items():
            v = cont.get(int(n))
            p = float(v[3]) if v is not None and len(v) > 3 else 0.0
            x = np.asarray(P[int(n)], float)
            dist = [np.linalg.norm(np.cross(x - L["point"], L["bolt"]["axis"])) for L in mine]
            L = mine[int(np.argmin(dist))]
            out[L["id"]] += p * a
    return out


def _link_stats(L, res):
    return LK.stats(L, res)


def _only_link(c, conns, side) -> bool:
    """接触对 c 的 side 一侧零件只有这一个连接"""
    k = c[side + "_body"]
    return sum(1 for x in conns if k in (x["a_body"], x["b_body"])) == 1


def _contact_prep(Bs, conns, bolts, pressed_expected=False, links=(), springs=True):
    """细则-F4 决定 5：算前查每个接触对的初始间隙；零件没有支承、也没有绑定到有支承的零件、只靠接触挂着时，
    加很软的接地稳定弹簧（总刚度 STAB_K_REL × E × 对角线长，分到最多 STAB_NODES 个角点、三个方向），返回加了哪些"""
    P = {}
    for B in Bs:
        P.update(B["P"])
    for k, c in enumerate(conns, 1):
        if c["type"] != "contact":
            continue
        ta = np.concatenate([Bs[c["a_body"]]["conn"][f] for f in c["a_faces"]])
        tb = np.concatenate([Bs[c["b_body"]]["conn"][f] for f in c["b_faces"]])
        h = _mean_edge(ta, P)
        c["initial"] = CD.initial_gap(ta, tb, P, h)
        c["notes"] = CD.initial_notes(c.get("id") or f"接触{k}", c["initial"], h, pressed_expected)
    anch = {k for k, B in enumerate(Bs) if B["sup_dofs"] or B["springs"] or B.get("dsprings")}
    anch |= {L["a_body"] for L in links if L["b_body"] is None}
    ties = [c for c in conns if c["type"] == "bonded"] + [L for L in links if L["b_body"] is not None]
    grew = True
    while grew:
        grew = False
        for c in ties:
            if (c["a_body"] in anch) != (c["b_body"] in anch):
                anch |= {c["a_body"], c["b_body"]}
                grew = True
    floating = [k for k in range(len(Bs)) if k not in anch
                and any(c["type"] == "contact" and k in (c["a_body"], c["b_body"]) for c in conns)]
    if not floating or not springs:
        return None
    nodes, ktot = [], 0.0
    for k in floating:
        B = Bs[k]
        corners = np.unique(B["tets"][:, :4].ravel())
        pick = corners[np.linspace(0, len(corners) - 1, min(CD.STAB_NODES, len(corners))).astype(int)]
        pts = np.array([B["P"][int(n)] for n in corners], float)
        kt = CD.STAB_K_REL * B["mat"]["elastic_modulus_mpa"] * float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
        B["springs"] = list(B["springs"]) + [(int(n), kt / len(pick)) for n in pick]
        nodes += [int(n) for n in pick]
        ktot += kt
    return {"bodies": [Bs[k]["id"] for k in floating], "nodes": nodes, "k_total": round(ktot, 6)}


def _contact_couple(c, Bs, P, disp, cst):
    """接触对的力偶上界（N·mm）：每个从面节点的接触力（CPRESS、CSHEAR × 节点面积）× 它与最近主面节点的相对位移——
    法向力乘相对位移的切向分量，剪力乘整个相对位移"""
    from scipy.spatial import cKDTree
    ta = np.concatenate([Bs[c["a_body"]]["conn"][f] for f in c["a_faces"]])
    tb = np.concatenate([Bs[c["b_body"]]["conn"][f] for f in c["b_faces"]])
    mnodes = np.unique(tb.ravel())
    tree = cKDTree(np.array([P[int(n)] for n in mnodes]))
    nrm = {}
    for t in ta:
        nv = np.cross(P[int(t[1])] - P[int(t[0])], P[int(t[2])] - P[int(t[0])])
        for n in t:
            nrm[int(n)] = nrm.get(int(n), 0) + nv
    out = 0.0
    for n, A in nodal_areas(ta, P).items():
        v = cst.get(int(n))
        if not v or len(v) < 6 or A <= 0:
            continue
        _d, j = tree.query(P[int(n)])
        du = np.asarray(disp.get(int(mnodes[j]), [0, 0, 0])[:3], float) - np.asarray(disp.get(int(n), [0, 0, 0])[:3], float)
        nn = nrm[int(n)] / (np.linalg.norm(nrm[int(n)]) or 1.0)
        dn = float(np.dot(du, nn))
        dt = float(np.linalg.norm(du - dn * nn))
        out += A * (abs(v[3]) * dt + math.hypot(v[4], v[5]) * float(np.linalg.norm(du)))
    return out


_HEX_TETS = ((0, 1, 3, 4), (1, 2, 3, 6), (1, 4, 5, 6), (3, 4, 6, 7), (1, 3, 4, 6))     # 六面体角点剖成 5 个四面体


def _proxy_tets(hexes) -> np.ndarray:
    """扫掠六面体 → 10 列的“代用四面体”行（前 4 列是剖出来的四面体角点），给按四面体写的转角、局部尺寸、局部质量核查用；
    后 6 列放这个六面体的边中点（20 节点时），让“节点在哪些单元里”也能找到边中点"""
    hexes = np.asarray(hexes, np.int64)
    rows = []
    for k, t in enumerate(_HEX_TETS):
        c = hexes[:, list(t)]
        if hexes.shape[1] == 20 and k < 2:
            pad = hexes[:, 8 + 6 * k: 14 + 6 * k]
        else:
            pad = c[:, [0, 1, 2, 3, 0, 1]]
        rows.append(np.concatenate([c, pad], axis=1))
    return np.concatenate(rows) if len(hexes) else np.zeros((0, 10), np.int64)


def _merge_quality(qs):
    """多个实体的网格质量合起来。四面体与扫掠六面体的指标不同（六面体没有 gamma，有长宽比），各取有的"""
    if len(qs) == 1:
        return qs[0]

    def mn(k):
        v = [q[k] for q in qs if q.get(k) is not None]
        return min(v) if v else None

    def sm(k):
        return sum(q.get(k, 0) for q in qs)
    out = {"elements": sm("elements"), "straight_sided": any(q.get("straight_sided") for q in qs), "min_sj_min": mn("min_sj_min"),
           "inverted": sm("inverted"), "gamma_below_0_1": sm("gamma_below_0_1"), "tet_elements": sum(q["elements"] for q in qs
                                                                                                     if q.get("element_kind") != "hex"),
           **({"coarse_face": cfs[0]} if (cfs := [q["coarse_face"] for q in qs if q.get("coarse_face")]) else {}),
           **({"remeshed": rms[0]} if (rms := [q["remeshed"] for q in qs if q.get("remeshed")]) else {}),
           "straightened": sm("straightened"),
           "straightened_at": [a for q in qs for a in q.get("straightened_at", [])][:BAD_LIST_MAX],
           "bad_elements": sorted((b for q in qs for b in q.get("bad_elements", [])), key=lambda b: b.get("gamma", 1.0))[:BAD_LIST_MAX]}
    for k in ("gamma_min", "gamma_p01"):
        if mn(k) is not None:
            out[k] = mn(k)
    if any(q.get("element_kind") == "hex" for q in qs):
        out["hex_elements"] = sum(q["elements"] for q in qs if q.get("element_kind") == "hex")
        out["aspect_max"] = max(q["aspect_max"] for q in qs if q.get("element_kind") == "hex")
        out["aspect_above_20"] = sm("aspect_above_20")
    return out


def _constrained_rf(sup_dofs, forc, ext, mpc=None):
    """只留被约束的方向上的节点力（其余方向换成该节点上的外载，减去后为 0）。绑定的从面节点同时在对称面上时，
    没被约束的方向上有约束方程传来的力，不是支承反力。mpc：连接单元经约束方程加在节点上的力——连接面与支承面共用节点时
    （螺栓的螺纹面就是固定面），RF 里含这一份，要扣掉才是支承反力（细则-F11）"""
    mpc = mpc or {}
    dofs = {}
    for l, nodes, ds in sup_dofs:
        if l["type"] == "elastic_support":
            continue
        for n in nodes:
            dofs.setdefault(n, set()).update(ds)
    out = {}
    for n, ds in dofs.items():
        if n not in forc:
            continue
        f = np.asarray(ext.get(n, np.zeros(3)), float)
        g = mpc.get(n, np.zeros(3))
        out[n] = [forc[n][i] - g[i] if i + 1 in ds else f[i] for i in range(3)]
    return out


def _balance(forces, reactions, P, springs=None, slip_moment=0.0):
    """反力与外载的平衡（ADR-0093 F1）：ΣF + ΣR = 0、Σr×F + Σr×R = 0（对坐标原点）。外载含面上的节点力和体力（重力、离心）的合力、
    合力矩；反力含支承反力和弹性支承的弹簧力。相对误差以外载合力（或各力的模之和）和外载力矩量级为分母。判定在 analysis/fea/trust.py。
    slip_moment：接触滑移造成的力偶上界（N·mm），从力矩误差里扣除（ADR-0093 F3）"""
    F = np.zeros(3)
    M = np.zeros(3)
    fsum = 0.0
    msum = 0.0
    for n, f in forces.items():
        f = np.asarray(f, float)
        F += f
        fsum += np.linalg.norm(f)
        m = np.cross(P[n], f)
        M += m
        msum += np.linalg.norm(m)
    R = np.zeros(3)
    MR = np.zeros(3)
    rsum = 0.0
    if not reactions and not springs:
        return {"available": False}
    for n, r in reactions.items():
        # CalculiX 的 RF 是节点上的全部外力（支承反力 + 加在这个节点上的载荷），整体坐标；减去载荷才是支承反力
        r = np.asarray(r[:3], float) - np.asarray(forces.get(n, np.zeros(3)), float)
        R += r
        rsum += np.linalg.norm(r)
        MR += np.cross(P[int(n)], r)
    for n, r in (springs or {}).items():
        r = np.asarray(r, float)
        R += r
        rsum += np.linalg.norm(r)
        MR += np.cross(P[int(n)], r)
    mrsum = sum(float(np.linalg.norm(np.cross(P[int(n)], np.asarray(r[:3], float) - np.asarray(forces.get(n, np.zeros(3)), float))))
                for n, r in reactions.items()) + sum(float(np.linalg.norm(np.cross(P[int(n)], np.asarray(r, float))))
                                                     for n, r in (springs or {}).items())
    # 下限 1 N、1 N × 模型尺寸：没有外载（只有温度变化、强制位移）时力都接近 0，相对误差没有意义
    size = max(float(np.linalg.norm(p)) for p in P.values()) or 1.0
    scale_f = max(np.linalg.norm(F), (fsum + rsum) * 1e-3, 1.0)
    scale_m = max(np.linalg.norm(M), (msum + mrsum) * 1e-3, size)
    return {"available": True, "applied_n": [round(float(x), 6) for x in F], "reaction_n": [round(float(x), 6) for x in R],
            "force_error_ratio": float(np.linalg.norm(F + R) / scale_f),
            "moment_error_ratio": float(max(np.linalg.norm(M + MR) - slip_moment, 0.0) / scale_m),
            **({"contact_slip_moment_nmm": round(float(slip_moment), 3),
                "moment_error_raw_ratio": float(np.linalg.norm(M + MR) / scale_m)} if slip_moment else {})}


def _support_reactions(sup_dofs, forc, ext, spring_r, P, mpc=None):
    """各支承的反力（整体坐标）与对原点的力矩。一个节点的某个方向被几个支承同时限制时，这个方向的反力算给先写的那个
    （例如拉杆端面的强制位移与侧面对称面共用的棱边节点：x 向反力归强制位移、y 向归对称面）"""
    owner = {}
    for i, (_l, nodes, dofs) in enumerate(sup_dofs):
        for n in nodes:
            for dof in dofs:
                owner.setdefault((n, dof), i)
    R = [np.zeros(3) for _ in sup_dofs]
    M = [np.zeros(3) for _ in sup_dofs]
    for (n, dof), i in owner.items():
        if sup_dofs[i][0]["type"] == "elastic_support":
            v = spring_r.get(n, [0, 0, 0])[dof - 1]
        elif n in forc:
            v = forc[n][dof - 1] - np.asarray(ext.get(n, np.zeros(3)), float)[dof - 1] - (mpc or {}).get(n, np.zeros(3))[dof - 1]
        else:
            continue
        e = np.zeros(3)
        e[dof - 1] = v
        R[i] += e
        M[i] += np.cross(P[n], e)
    return [{"type": l["type"], "faces": l.get("faces"), "edges": l.get("edges"),
             "force_n": [round(float(x), 6) for x in R[i]], "moment_nmm": [round(float(x), 4) for x in M[i]]}
            for i, (l, _n, _d) in enumerate(sup_dofs)]


def _probes(probes, P, disp, stress):
    """结果探针：取离给定点最近的节点，报应力张量（节点平均）、Von Mises、位移"""
    if not probes:
        return []
    ids = np.array(sorted(stress), np.int64)
    pts = np.array([P[int(n)] for n in ids])
    out = []
    for pr in probes:
        q = np.asarray(pr["point_mm"], float)
        k = int(np.argmin(np.linalg.norm(pts - q, axis=1)))
        n = int(ids[k])
        s6 = [round(float(x), 6) for x in stress[n][:6]]
        out.append({"id": pr["id"], "point_mm": [float(x) for x in q], "node_at_mm": [round(float(x), 4) for x in pts[k]],
                    "distance_mm": round(float(np.linalg.norm(pts[k] - q)), 4),
                    "stress_mpa": dict(zip(("xx", "yy", "zz", "xy", "yz", "zx"), s6)),
                    "vm_mpa": round(float(von_mises(stress[n])), 6),
                    "u_mm": [round(float(x), 9) for x in disp.get(n, [0, 0, 0])[:3]]})
    return out


def _section_probes(probes, Bs, forc, P):
    """截面合力探针（细则-F11 决定 3）：这组面上各节点的节点力（求解器的 RF，即单元内力在节点上的合力）之和，对面形心取矩。
    节点只属于一个实体，所以和就是“另一侧（支承、连接、相邻零件）通过这组面作用在这个实体上的力”；固定面上就是支承反力，
    与反力平衡核查同一套求和。没有加载荷的面上，节点力就是传过来的内力"""
    out = []
    for pr in probes:
        B = Bs[pr["section"]["body"]]
        tris = np.concatenate([B["conn"][f] for f in pr["section"]["faces"]])
        areas = nodal_areas(tris, P)
        tot = sum(areas.values())
        c = sum(a * np.asarray(P[int(n)], float) for n, a in areas.items()) / tot
        F, M = np.zeros(3), np.zeros(3)
        for n in areas:
            f = np.asarray(forc.get(int(n), [0, 0, 0])[:3], float)
            F += f
            M += np.cross(np.asarray(P[int(n)], float) - c, f)
        out.append({"id": pr["id"], "kind": "section", "centroid_mm": [round(float(x), 4) for x in c], "area_mm2": round(float(tot), 4),
                    "force_n": [round(float(x), 6) for x in F], "moment_nmm": [round(float(x), 4) for x in M],
                    "nodes": len(areas)})
    return out


def _local_h(tets, P, node, default):
    """某节点周围单元的平均边长（收敛核查按它逐层缩小局部尺寸）"""
    rows = tets[(tets == node).any(axis=1)][:, :4]
    if not len(rows):
        return round(float(default), 4)
    L = [np.linalg.norm(P[int(r[i])] - P[int(r[j])]) for r in rows for i in range(4) for j in range(i + 1, 4)]
    return round(float(np.mean(L)), 4)


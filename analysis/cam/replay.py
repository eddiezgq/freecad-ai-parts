"""回放（ADR-0106 Q2 第 5 步）：把一个程序的仿真整理成按时间走的帧，供界面的回放条、程序窗口用。

- 帧：每段走刀一帧——程序行号、起止时间（按 sim.move_time，与程序时间一致）、刀尖起止点、刀号、快移 / 切削；
- 事件：检查清单里带行号的条目（碰撞、快移切削、超程……）挂到那一行的第一帧上，时间轴上标出来；
- 在制毛坯：铣削用 dexel（每隔若干段存一份，拖到任意一帧时从最近一份往后补切），车削用半径网格（每段存一份，数据小）。
  铣削画面由三向 dexel 重建封闭的三维实体（solid_mesh，ADR-0315；侧面孔、倒扣都画得出）；车削画成回转面。
纯计算，不调用 FreeCAD。
"""

from __future__ import annotations

import bisect
import math

import numpy as np

from analysis.cam import dexel as DX
from analysis.cam import sim as S

MAX_CKPT = 60


class Replay:
    def __init__(self, gcode: str | None, machine: dict, replay_in: dict, checks=None, h=None, keep_every=20):
        """gcode 为 None（整机仿真不通过、没出程序）时用 replay_in 里留下的仿真程序"""
        gcode = gcode or replay_in.get("gcode") or ""
        self.gcode = gcode
        self.lines = gcode.splitlines()
        if replay_in.get("nonrtcp") and not machine.get("nonrtcp"):
            # 没开刀尖跟随的五轴联动：程序是机床各轴位置，解析要按出程序时的刀长、工件零点正解回工件坐标（书稿 M49 → M43）
            machine = {**machine, "nonrtcp": {int(k): v for k, v in replay_in["nonrtcp"].items()}}
        if replay_in.get("index_center_mm") and not machine.get("index_center_mm"):
            # 四轴立加（分度、缠绕）：程序坐标按 A 轴线转回工件坐标，A 轴线不过工件零点时要出程序时的那一点（ADR-0378）
            machine = {**machine, "index_center_mm": [float(v) for v in replay_in["index_center_mm"]]}
        self.tools = {int(k): v for k, v in (replay_in.get("tools") or {}).items()}
        balls = {k: float(v["d"]) for k, v in self.tools.items() if v.get("kind") == "probe"}
        if balls:                                    # 测头（ADR-0245）：测量动作按测针球径展开
            machine = {**machine, "probe_balls": {**(machine.get("probe_balls") or {}), **balls}}
        self.machine = machine
        self.kind = replay_in["kind"]
        self.parsed = S.parse(gcode, machine)
        self.lathe = self.parsed["lathe"]
        self.frames = []
        tm = S.timing(self.parsed, machine)        # 每段 dt：没有加速度时就是 move_time；有就是两遍规划的时间（与程序时间一致，ADR-0161）
        self.time_model = tm.get("time_model", "lower_bound")
        t = 0.0
        tc = float(machine.get("tool_change_s") or 0.0)
        changes = sorted(self.parsed["tool_changes"])
        k = 0
        for i, mv in enumerate(self.parsed["moves"]):
            while k < len(changes) and changes[k] <= mv["line"]:   # 换刀时间放在换刀后第一段前面（与程序时间一致）
                t += tc
                k += 1
            dt = float(mv["dt"])
            self.frames.append({"i": i, "line": mv["line"], "t0": t, "t1": t + dt, "a": tuple(mv["a"]), "b": tuple(mv["b"]),
                                "tool": mv["tool"], "rapid": mv["t"] == "rapid", "home": bool(mv.get("home")),
                                "axis": tuple(mv["axis"]) if mv.get("axis") is not None else (0.0, 0.0, 1.0),
                                **({"axis_b": tuple(mv["axis_b"])} if mv.get("axis_b") is not None else {}),     # 五轴联动：终点刀轴
                                **({"pieces": [(tuple(map(float, p0)), tuple(map(float, p1)), tuple(map(float, w)))
                                               for p0, p1, w in mv["pieces"]]} if mv.get("mill") else {})})
            t += dt
        self.duration = t + tc * (len(changes) - k)
        self._t0 = [f["t0"] for f in self.frames]
        self.events = []
        by_line = {}
        for f in self.frames:
            by_line.setdefault(f["line"], f["i"])
        for c in checks or []:
            if c.get("line") is not None and c["line"] in by_line:
                self.events.append({"i": by_line[c["line"]], "line": c["line"], "level": c["level"], "text": c["text"]})
        self.events.sort(key=lambda e: e["i"])
        self.keep_every = keep_every
        self.mill_tools = {int(k): v for k, v in (replay_in.get("mill_tools") or {}).items()}   # 车铣的动力刀（ADR-0106 C2b）
        self.mill0 = next((f["i"] for f in self.frames if "pieces" in f), None) if self.lathe and self.mill_tools else None
        self._stock_in = replay_in.get("stock") or {}
        self._target = replay_in.get("target") or {}
        self._h = h
        self._built = False

    # ---- 时间与位置
    def frame_at(self, t: float) -> int:
        """时间 t（秒）所在的帧号"""
        if not self.frames:
            return 0
        return max(0, min(len(self.frames) - 1, bisect.bisect_right(self._t0, t) - 1))

    def frames_of_line(self, line: int) -> list[int]:
        return [f["i"] for f in self.frames if f["line"] == line]

    def is_mill(self, i: int) -> bool:
        """第 i 帧是车铣的铣削段（tip 返回工件坐标 x, y, z，不是 (半径, 0, z)）"""
        return "pieces" in self.frames[i]

    def tip(self, i: int, s: float = 1.0) -> tuple[float, float, float]:
        """第 i 帧走到 s（0–1）时刀尖在工件坐标里的位置；车床返回 (半径, 0, z)，车铣的铣削段返回工件坐标 (x, y, z)"""
        f = self.frames[i]
        if "pieces" in f:
            pcs = f["pieces"]
            want = s * sum(math.dist(p0, p1) for p0, p1, _w in pcs)       # 沿各小段走过的路程
            for j, (p0, p1, _w) in enumerate(pcs):
                li = math.dist(p0, p1)
                if want <= li or j == len(pcs) - 1:
                    u = 0.0 if li <= 0 else min(1.0, want / li)
                    return tuple(float(a + (b - a) * u) for a, b in zip(p0, p1, strict=True))
                want -= li
        a, b = np.asarray(f["a"], float), np.asarray(f["b"], float)
        p = a + (b - a) * s
        if self.lathe:
            return (float(p[0] / 2), 0.0, float(p[2]))
        return tuple(float(v) for v in p)

    def axis(self, i: int, s: float = 1.0) -> tuple[float, float, float]:
        """第 i 帧走到 s 时的刀轴（工件坐标，刀尖指向主轴）；五轴联动在起止刀轴间球面插值"""
        f = self.frames[i]
        if "axis_b" not in f:
            return tuple(float(v) for v in f["axis"])
        from analysis.cam import fiveaxis as FA

        return tuple(float(v) for v in FA.slerp(f["axis"], f["axis_b"], s))

    def at(self, t: float) -> tuple[int, float]:
        """时间 t → (帧号, 帧内比例)"""
        i = self.frame_at(t)
        f = self.frames[i]
        dt = f["t1"] - f["t0"]
        return i, (0.0 if dt <= 0 else min(1.0, max(0.0, (t - f["t0"]) / dt)))

    def nearest_frame(self, p, max_dist=None) -> int | None:
        """离点 p（工件坐标）最近的那段走刀（点视图里的刀路跳到那一行用）"""
        p = np.asarray(p, float)
        best, bi = math.inf, None
        for f in self.frames:
            if f["home"]:
                continue
            a, b = np.asarray(self.tip(f["i"], 0.0)), np.asarray(self.tip(f["i"], 1.0))
            ab = b - a
            L2 = float(ab @ ab)
            s = 0.0 if L2 < 1e-12 else min(1.0, max(0.0, float((p - a) @ ab) / L2))
            d = float(np.linalg.norm(a + ab * s - p))
            if d < best:
                best, bi = d, f["i"]
        return bi if max_dist is None or best <= max_dist else None

    # ---- 在制毛坯
    def _build(self):
        if self._built:
            return
        if self.lathe:
            st = self._stock_in
            stock = {k: float(v) for k, v in st.items() if k in ("d", "z_right", "z_left", "bore_d")}
            self._hist = []
            S.simulate_turn(self.parsed, stock, self.tools, h=self._h or 0.05, history=self._hist)
            if self.mill0 is not None:                # 车铣：第一段铣削之前车完的外形回转成 dexel，铣削段在上面切（画面用 Z 组方柱）
                from analysis.cam import millturn as MT

                z, r, _ri = self._hist[self.mill0]
                prof = MT.grid_profile(z, r, stock["z_right"], stock["z_left"])
                self._mspecs = {k: {**v, "L": v.get("L") or 3 * float(v["d"])} for k, v in self.mill_tools.items()}
                dx = MT.turned_dexel(prof, self._mspecs, h=self._h or 0.5)
                self._mckpt = {self.mill0: dx.copy()}
                built = {k: DX.Tool.from_spec(v) for k, v in self._mspecs.items()}
                every = max(self.keep_every, math.ceil(len(self.frames) / MAX_CKPT))
                for f in self.frames[self.mill0:]:
                    self._mill_cut(dx, built, f)
                    if (f["i"] + 1) % every == 0:
                        self._mckpt[f["i"] + 1] = dx.copy()
                self._mfinal = dx
        else:
            st = self._stock_in
            x0, y0, x1, y1 = (float(v) for v in st["box"])
            top = float(st.get("top", 0.0))
            depth = max([top - min(f["b"][2] for f in self.frames)] + [1.0])
            height = float(st.get("height") or depth + 5.0)
            h = self._h or math.ceil(max(0.2, max(x1 - x0, y1 - y0) / 250.0) * 100 - 1e-9) / 100   # 取到 0.01 的整数倍（书 25 章⑤）
            pad = max([v.get("d", 10.0) for v in self.tools.values()] + [10.0])
            self._stock0 = DX.Dexel.box([x0, y0, top - height], [x1, y1, top], h, pad=pad)
            _stock_solid(self._stock0, st)
            if all(f["home"] or (f.get("axis_b") is None and np.allclose(f["axis"], (0.0, 0.0, 1.0))) for f in self.frames):
                self._stock0.vol_k = 2                  # 三轴竖直刀具：去除体积只用 Z 组（X、Y 组在水平面上有一阶误差，书 25 章⑤）
            self._specs = {k: {**v, "L": v.get("L") or 3 * v.get("d", 10.0)} for k, v in self.tools.items()
                           if v.get("kind") != "probe"}          # 测头不切料（ADR-0245）
            self._ckpt = {0: self._stock0.copy()}
            dx = self._stock0.copy()
            built = {k: DX.Tool.from_spec(v) for k, v in self._specs.items()}
            self._volume = [0.0]
            every = max(self.keep_every, math.ceil(len(self.frames) / MAX_CKPT))   # 检查点最多 MAX_CKPT 份（曲面程序十几万段，每 20 段存一份会耗尽内存）
            for r in _cut_frames(dx, built, self.frames, every, self._ckpt):
                self._volume.append(self._volume[-1] + r)
            self._final = dx
        self._built = True

    @staticmethod
    def _mill_cut(dx, built, f):
        tl = built.get(f["tool"])
        if tl is not None and "pieces" in f:
            for p0, p1, w in f["pieces"]:
                dx.cut(tl, p0, p1, w=w)

    def final_stock(self):
        """铣：全部走完以后的毛坯（ADR-0247）。没建过回放时不逐段减料，按刀、刀轴分批一次减去全部扫掠
        （Dexel.cut_union，最后的毛坯与逐段减相同）；已经建过就直接用。车、车铣照旧"""
        if self._built or self.lathe:
            return self.stock_after(len(self.frames))
        if getattr(self, "_fast_final", None) is not None:
            return self._fast_final
        st = self._stock_in
        x0, y0, x1, y1 = (float(v) for v in st["box"])
        top = float(st.get("top", 0.0))
        depth = max([top - min(f["b"][2] for f in self.frames)] + [1.0])
        height = float(st.get("height") or depth + 5.0)
        h = self._h or math.ceil(max(0.2, max(x1 - x0, y1 - y0) / 250.0) * 100 - 1e-9) / 100   # 与 _build 同一个网格
        pad = max([v.get("d", 10.0) for v in self.tools.values()] + [10.0])
        dx = DX.Dexel.box([x0, y0, top - height], [x1, y1, top], h, pad=pad)
        _stock_solid(dx, st)
        if all(f["home"] or (f.get("axis_b") is None and np.allclose(f["axis"], (0.0, 0.0, 1.0))) for f in self.frames):
            dx.vol_k = 2                                # 同 _build：三轴竖直刀具只用 Z 组算体积
        specs = {k: {**v, "L": v.get("L") or 3 * v.get("d", 10.0)} for k, v in self.tools.items() if v.get("kind") != "probe"}
        built = {k: DX.Tool.from_spec(v) for k, v in specs.items()}
        groups: dict = {}
        for f in self.frames:
            tl = built.get(f["tool"])
            if tl is None or f["home"]:
                continue
            if f.get("axis_b") is not None:
                dx.cut(tl, f["a"], f["b"], w=f["axis"], w_end=f["axis_b"])
                continue
            groups.setdefault((f["tool"], tuple(f["axis"])), []).append(f)
        for (t, w), fs in groups.items():
            dx.cut_union(built[t], [f["a"] for f in fs], [f["b"] for f in fs], w=w)
        self._fast_final = dx
        return dx

    def stock_after(self, n: int):
        """前 n 段走完以后的在制毛坯：铣 → Dexel；车 → (z, r, ri)；车铣过了第一段铣削 → Dexel"""
        self._build()
        n = max(0, min(n, len(self.frames)))
        if self.lathe and self.mill0 is not None and n > self.mill0:
            if n == len(self.frames):
                return self._mfinal
            k = max(c for c in self._mckpt if c <= n)
            dx = self._mckpt[k].copy()
            built = {t: DX.Tool.from_spec(v) for t, v in self._mspecs.items()}
            for f in self.frames[k:n]:
                self._mill_cut(dx, built, f)
            return dx
        if self.lathe:
            return self.turned_after(n)
        if n == len(self.frames):
            return self._final
        k = max(c for c in self._ckpt if c <= n)
        dx = self._ckpt[k].copy()
        built = {t: DX.Tool.from_spec(v) for t, v in self._specs.items()}
        _cut_frames(dx, built, self.frames[k:n], 0, None)
        return dx

    def turned_after(self, n: int):
        """车：前 n 段走完以后车出来的半径网格 (z, r, ri)（车铣的铣削段不算，色差比对按这个）"""
        self._build()
        n = max(0, min(n, len(self.frames)))
        return self._hist[n]

    def removed_volume(self, n: int) -> float:
        """铣：前 n 段一共切掉的体积（mm³）"""
        self._build()
        return self._volume[n] if not self.lathe else float("nan")


BATCH = 64          # 一起算几何的走刀段数（ADR-0174）：再多内存涨、快不了多少


def _cut_frames(dx, built, frames, every, ckpt):
    """按回放的走刀段在 dexel 上切（会改 dx），返回每段切掉的体积。刀轴不变、同一把刀的相邻段一起算（Dexel.cut_many，结果与逐段相同）；
    every > 0 时第 every、2·every… 段走完存一份毛坯到 ckpt。"""
    out = []
    run = []

    def flush():
        if run:
            tl, w = built[run[0]["tool"]], run[0]["axis"]
            out.extend(r["volume"] for r in dx.cut_many(tl, [f["a"] for f in run], [f["b"] for f in run], w=w))
            run.clear()

    for f in frames:
        tl = built.get(f["tool"])
        if tl is None or f["home"]:
            flush()
            out.append(0.0)
        elif f.get("axis_b") is not None:
            flush()
            out.append(dx.cut(tl, f["a"], f["b"], w=f["axis"], w_end=f["axis_b"])["volume"])
        else:
            if run and (run[0]["tool"] != f["tool"] or run[0]["axis"] != f["axis"] or len(run) >= BATCH):
                flush()
            run.append(f)
        if every and (f["i"] + 1) % every == 0:
            flush()
            ckpt[f["i"] + 1] = dx.copy()
    flush()
    return out


def height_mesh(dx: DX.Dexel, stride: int = 1, cells: bool = False):
    """铣削在制毛坯画面：Z 向 dexel 每根射线的最高点当顶面高度，画成“高度场方块”网格（顶面 + 相邻高度差处的侧面 + 外围侧面）。
    返回 (顶点 (n,3), 三角形 (m,3))；cells=True 时再加每个三角形属于哪一格 (m, 2)（色差上色用）。
    没有材料的格不画。stride > 1 时隔格取（大网格时画得快）。"""
    E = dx.E[2][::stride, ::stride]
    S0 = dx.S[2][::stride, ::stride]
    top = np.where(np.isnan(E), np.nan, E)
    top = np.fmax.reduce(np.nan_to_num(top, nan=-np.inf), -1)
    bot = np.fmin.reduce(np.nan_to_num(S0, nan=np.inf), -1)
    has = np.isfinite(top)
    h = dx.h * stride
    xs, ys = dx.c[0][::stride], dx.c[1][::stride]
    nx, ny = top.shape
    V, T, C = [], [], []

    def quads(p0, p1, p2, p3, ci, cj):
        base = sum(len(v) for v in V)
        n = len(p0)
        if not n:
            return
        V.append(np.concatenate([p0, p1, p2, p3]))
        idx = np.arange(n)
        T.append(np.stack([base + idx, base + n + idx, base + 2 * n + idx], 1))
        T.append(np.stack([base + idx, base + 2 * n + idx, base + 3 * n + idx], 1))
        cc = np.stack([ci, cj], 1) * stride
        C.extend([cc, cc])

    I, J = np.nonzero(has)
    x0, x1 = xs[I] - h / 2, xs[I] + h / 2
    y0, y1 = ys[J] - h / 2, ys[J] + h / 2
    z = top[I, J]
    quads(np.stack([x0, y0, z], 1), np.stack([x1, y0, z], 1), np.stack([x1, y1, z], 1), np.stack([x0, y1, z], 1), I, J)
    zb = bot[I, J]
    quads(np.stack([x0, y0, zb], 1), np.stack([x0, y1, zb], 1), np.stack([x1, y1, zb], 1), np.stack([x1, y0, zb], 1), I, J)
    # 侧面：本格比邻格高的那一段
    for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        ni, nj = I + di, J + dj
        inside = (ni >= 0) & (ni < nx) & (nj >= 0) & (nj < ny)
        nt = np.full(len(I), -np.inf)
        nt[inside] = top[ni[inside], nj[inside]]
        nt = np.where(np.isfinite(nt), np.maximum(nt, zb), zb)
        sel = z > nt + 1e-9
        if not sel.any():
            continue
        if di:
            xx = (x1 if di == 1 else x0)[sel]
            ya, yb = (y0[sel], y1[sel]) if di == 1 else (y1[sel], y0[sel])
            pa, pb = np.stack([xx, ya], 1), np.stack([xx, yb], 1)
        else:
            yy = (y1 if dj == 1 else y0)[sel]
            xa_, xb_ = (x1[sel], x0[sel]) if dj == 1 else (x0[sel], x1[sel])
            pa, pb = np.stack([xa_, yy], 1), np.stack([xb_, yy], 1)
        lo, hi = nt[sel], z[sel]
        quads(np.column_stack([pa, lo]), np.column_stack([pb, lo]), np.column_stack([pb, hi]), np.column_stack([pa, hi]),
              I[sel], J[sel])
    if not V:
        empty = (np.zeros((0, 3)), np.zeros((0, 3), int))
        return (*empty, np.zeros((0, 2), int)) if cells else empty
    if cells:
        return np.concatenate(V), np.concatenate(T), np.concatenate(C)
    return np.concatenate(V), np.concatenate(T)


_UV = {0: (1, 2), 1: (2, 0), 2: (0, 1)}      # 沿 a 轴的边：另两轴按右手顺序（u, v, a）
SOLID_NODES = 2_000_000                       # 回放画实体毛坯的格点数上限（超过就隔格取，ADR-0315）


def solid_stride(dx: DX.Dexel, budget: int = SOLID_NODES) -> int:
    """格点数不超过 budget 的最小隔格数"""
    n = float(np.prod(dx.n))
    return max(1, math.ceil((n / budget) ** (1.0 / 3.0) - 1e-9))


def _ray(dx: DX.Dexel, a: int, iu, iv):
    """沿 a 轴、过格点 (u = iu, v = iv) 的射线的区间 (S, E)，形状 (n, K)。Dexel 的射线按另两轴升序存"""
    u, v = _UV[a]
    if u < v:
        return dx.S[a][iu, iv], dx.E[a][iu, iv]
    return dx.S[a][iv, iu], dx.E[a][iv, iu]


def solid_mesh(dx: DX.Dexel, stride: int = 1):
    """在制毛坯画成三维实体（ADR-0315）：三向 dexel 的射线交成格点网，每个格点正好在 X、Y、Z 三根射线上。
    格点有没有料按 Z 射线判；表面穿过的格边上，交点取这条边所在射线的区间端点（精确值）；每个对偶格放一个顶点
    （各穿表面边交点的平均，Surface Nets），每条穿表面的边连周围 4 个顶点成四边形，法向朝外。四周补一圈空格点，网格封闭。
    stride > 1 时隔格取射线（格边长 stride·h，交点仍是射线上的精确端点）。返回 (顶点 (n,3), 三角形 (m,3))。"""
    s = max(1, int(stride))
    ix = [np.arange(0, int(dx.n[a]), s) for a in range(3)]
    hs = dx.h * s
    cp = [np.concatenate([[dx.c[a][ix[a][0]] - hs], dx.c[a][ix[a]], [dx.c[a][ix[a][-1]] + hs]]) for a in range(3)]
    S2, E2 = dx.S[2][np.ix_(ix[0], ix[1])], dx.E[2][np.ix_(ix[0], ix[1])]
    z = dx.c[2][ix[2]]
    occ = np.zeros(tuple(len(c) for c in cp), bool)
    inner = np.zeros((len(ix[0]), len(ix[1]), len(z)), bool)
    with np.errstate(invalid="ignore"):
        for q in range(S2.shape[2]):
            inner |= (S2[:, :, q:q + 1] <= z) & (z < E2[:, :, q:q + 1])
    occ[1:-1, 1:-1, 1:-1] = inner
    shape = np.array(occ.shape) - 1
    cnt = np.zeros(shape)
    acc = np.zeros((*shape, 3))
    edges = []
    for a in range(3):
        u, v = _UV[a]
        lo, hi = [slice(None)] * 3, [slice(None)] * 3
        lo[a], hi[a] = slice(0, -1), slice(1, None)
        o0, o1 = occ[tuple(lo)], occ[tuple(hi)]
        m = np.argwhere(o0 != o1)                      # 穿表面的边：下端格点（补层后的下标）
        if not len(m):
            continue
        enter = o1[tuple(m.T)]                          # 沿 +a 进入材料：交点是区间起点，否则是终点
        t0, t1 = cp[a][m[:, a]], cp[a][m[:, a] + 1]
        Sa, Ea = _ray(dx, a, ix[u][m[:, u] - 1], ix[v][m[:, v] - 1])
        arr = np.where(enter[:, None], Sa, Ea)
        mid = 0.5 * (t0 + t1)
        with np.errstate(invalid="ignore"):
            ok = (arr >= t0[:, None] - 1e-9) & (arr <= t1[:, None] + 1e-9)
        d = np.where(ok, np.abs(arr - mid[:, None]), np.inf)
        r = np.arange(len(m))
        k = np.argmin(d, 1)
        t = np.clip(np.where(np.isfinite(d[r, k]), arr[r, k], mid), t0, t1)
        p = np.empty((len(m), 3))
        p[:, a], p[:, u], p[:, v] = t, cp[u][m[:, u]], cp[v][m[:, v]]
        cells = []
        for du, dv in ((1, 1), (0, 1), (0, 0), (1, 0)):   # 绕 +a 逆时针的 4 个对偶格
            c = m.copy()
            c[:, u] -= du
            c[:, v] -= dv
            idx = tuple(c.T)
            np.add.at(cnt, idx, 1.0)
            np.add.at(acc, idx, p)
            cells.append(idx)
        edges.append((cells, enter))
    if not edges:
        return np.zeros((0, 3)), np.zeros((0, 3), int)
    has = cnt > 0
    vid = np.full(cnt.shape, -1, int)
    vid[has] = np.arange(int(has.sum()))
    V = acc[has] / cnt[has][:, None]
    T = []
    for cells, enter in edges:
        q = np.stack([vid[c] for c in cells], 1)        # 法向 +a
        q = np.where(enter[:, None], q[:, ::-1], q)     # 进料边：外面在 −a 一侧，翻过来
        T += [q[:, [0, 1, 2]], q[:, [0, 2, 3]]]
    return V, np.concatenate(T)


def _stock_solid(dx, st) -> None:
    """毛坯模型（铸锻件、圆棒、上一道工序的工件；ADR-0286、ADR-0321）：回放与三维比对的初始毛坯按它的三角网格（程序坐标），
    三向射线逐根求交，是模型本身的形状；没给就是长方体"""
    tris = st.get("triangles")
    if tris is None or not len(tris):
        return
    tris = np.asarray(tris, float).reshape(-1, 3, 3)
    for k in range(3):
        dx._set_from_triangles(k, tris)


def solid_deviation(stock: DX.Dexel, points: dict, tris=None, tol: float = 0.01, stride: int = 1):
    """色差画在三维实体上（ADR-0316）：stock 按 solid_mesh 重建，每个三角形取偏差上色。
    points：dexel.compare 的毛坯表面点 {"p", "dev"}（负 = 过切，正 = 残留）；每个三角形取离它重心最近的那个毛坯表面点（里外由那根射线判定）。
    给了零件三角网格 tris 时，读数在上色范围内（|偏差| ≤ 10·tol + 2·格距，超出的颜色已是满色）的，
    大小改按那个点到零件三角网格的精确距离（采样点距离只会偏大：陡斜面、侧孔孔壁上能读大一倍）。返回 (V, T, dev)"""
    V, T = solid_mesh(stock, stride)
    dev = np.zeros(len(T))
    P, D = np.asarray(points.get("p", np.zeros((0, 3)))), np.asarray(points.get("dev", np.zeros(0)))
    if not len(T) or not len(P):
        return V, T, dev
    from scipy.spatial import cKDTree

    near = cKDTree(P).query(V[T].mean(1))[1]
    dev = D[near].astype(float)
    if tris is not None and len(tris):
        band = np.abs(dev) <= 10.0 * tol + 2.0 * stock.h * stride
        u, inv = np.unique(near[band], return_inverse=True)
        if len(u):
            # 距离从毛坯表面点（射线端点，精确在毛坯面上）量，不从三角形重心量：重建面在尖角处磨圆半格，重心量会在每条棱上假报残留
            exact = DX.nearest_triangle_distance(P[u], np.asarray(tris, float))[inv]
            dev[band] = np.where(D[near[band]] < 0, -exact, exact)
    return V, T, dev


# 色差色标（ADR-0317）：7 档分段色，边界 = 色标公差 × 1 / 2 / 5（对标 Vericut AUTO-DIFF、NX 偏差量规的分段色标）
DEV_BAND_STEPS = (1.0, 2.0, 5.0)
DEV_BAND_COLORS = ((0.70, 0.00, 0.00), (0.95, 0.25, 0.15), (1.00, 0.62, 0.50),   # 过切：深 → 浅
                   (0.25, 0.75, 0.30),                                            # 公差内
                   (0.60, 0.75, 1.00), (0.25, 0.45, 0.95), (0.05, 0.12, 0.65))   # 残留：浅 → 深


def dev_band_edges(tol: float) -> list[float]:
    """7 档的 8 个边界（mm）：−∞, −5t, −2t, −t, t, 2t, 5t, +∞"""
    s = [k * tol for k in DEV_BAND_STEPS]
    return [-math.inf, -s[2], -s[1], -s[0], s[0], s[1], s[2], math.inf]


def dev_band_index(dev, tol: float) -> np.ndarray:
    """每个偏差落在第几档（0 = 过切最深 … 3 = 公差内 … 6 = 残留最深）；|偏差| 恰在边界上算较轻那一档"""
    d = np.asarray(dev, float).reshape(-1)
    a = np.abs(d)
    k = np.zeros(len(d), int)
    for s in DEV_BAND_STEPS:
        k += a > s * tol
    return 3 + np.sign(d).astype(int) * k


def dev_band_stats(V, T, dev, tol: float) -> np.ndarray:
    """每档占毛坯表面积的比例（7 个数，和为 1；没有面时全 0）"""
    T = np.asarray(T, int)
    out = np.zeros(len(DEV_BAND_COLORS))
    if not len(T):
        return out
    tri = np.asarray(V, float)[T]
    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    np.add.at(out, dev_band_index(dev, tol), area)
    tot = out.sum()
    return out / tot if tot > 0 else out


def pick_face(V, T, p, k: int = 16) -> tuple[int, float]:
    """离点 p 最近的三角形（点选读偏差用）：返回 (下标, 距离 mm)；没有面返回 (-1, inf)。
    先按重心取最近 k 个算出一个距离 d；再把重心在 d + 最大外接半径以内的三角形全算一遍（更远的三角形不可能更近），结果是精确最近"""
    T = np.asarray(T, int)
    if not len(T):
        return -1, math.inf
    from scipy.spatial import cKDTree

    tri = np.asarray(V, float)[T]
    cen = tri.mean(1)
    rad = float(np.linalg.norm(tri - cen[:, None, :], axis=2).max())
    q = np.asarray(p, float).reshape(1, 3)
    tree = cKDTree(cen)
    _, idx = tree.query(q[0], min(k, len(T)))
    idx = np.atleast_1d(idx)
    d = DX._pt_tri(q[:, None, :], tri[idx, 0], tri[idx, 1], tri[idx, 2])[0]
    idx = np.asarray(tree.query_ball_point(q[0], float(d.min()) + rad), int)
    d = DX._pt_tri(q[:, None, :], tri[idx, 0], tri[idx, 1], tri[idx, 2])[0]
    j = int(np.argmin(d))
    return int(idx[j]), float(d[j])


def lathe_mesh(z, r, ri=None, seg=48, stride=5):
    """车削在制毛坯：半径网格旋成回转面（外圆面 + 内孔面 + 两端环面）。返回 (顶点, 三角形)"""
    z, r = np.asarray(z)[::stride], np.asarray(r)[::stride]
    ri = np.zeros_like(r) if ri is None else np.asarray(ri)[::stride]
    ang = np.linspace(0, 2 * np.pi, seg, endpoint=False)
    c, s = np.cos(ang), np.sin(ang)
    V, T = [], []

    def surface(rad):
        base = sum(len(v) for v in V)
        n = len(z)
        pts = np.stack([rad[:, None] * c[None, :], rad[:, None] * s[None, :], np.repeat(z[:, None], seg, 1)], -1).reshape(-1, 3)
        V.append(pts)
        tris = []
        for i in range(n - 1):
            if rad[i] <= 1e-9 and rad[i + 1] <= 1e-9:
                continue
            a = base + i * seg + np.arange(seg)
            b = base + i * seg + (np.arange(seg) + 1) % seg
            a2, b2 = a + seg, b + seg
            tris.append(np.stack([a, b, b2], 1))
            tris.append(np.stack([a, b2, a2], 1))
        if tris:
            T.append(np.concatenate(tris))

    solid = r > ri + 1e-9
    surface(np.where(solid, r, 0.0))
    if (ri > 1e-9).any():
        surface(np.where(solid, ri, 0.0))
    if not V:
        return np.zeros((0, 3)), np.zeros((0, 3), int)
    return np.concatenate(V), (np.concatenate(T) if T else np.zeros((0, 3), int))


def lathe_deviation(rp: Replay, tol=0.01, seg=48, stride=5):
    """车削：加工完的半径网格与目标轮廓（replay_in 的 target，外圆与内孔）比，给色差图用。
    返回 {"over_max", "under_max", "tol", "mesh": (顶点, 三角形, 每个三角形的偏差)}；偏差正 = 残留，负 = 过切（半径方向）"""
    from analysis.cam.paths import d_at

    z, r, ri = rp.turned_after(len(rp.frames))
    tg = rp._target if hasattr(rp, "_target") else {}
    outer = tg.get("outer")
    if not outer:
        return None
    zt = min(zz for zz, _ in outer)
    rt = np.array([d_at(outer, zz) / 2 for zz in z])
    dev_o = np.where((z <= 0) & (z >= zt), r - rt, 0.0)
    for gr in tg.get("grooves") or []:                # (z 右边, 宽, 槽底直径[, 刀片圆角])
        zr, w, db = gr[:3]
        g = (z <= zr + 1e-9) & (z >= zr - w - 1e-9)
        dev_o = np.where(g, r - db / 2, dev_o)
    for t in tg.get("threads") or []:
        t = S._thread_entry(t)
        if not t["internal"]:
            dev_o = np.where((z <= t["za"]) & (z >= t["zb"]), 0.0, dev_o)   # 螺纹段按整圈切，不上色
    v, t = lathe_mesh(z, r, ri, seg=seg, stride=stride)
    zs = np.asarray(z)[::stride]
    do = dev_o[::stride]
    outer_tri = t.max(1) < len(zs) * seg                              # 外圆面的顶点在最前面
    dev = np.zeros(len(t))
    dev[outer_tri] = do[np.minimum(t[outer_tri].min(1) // seg, len(do) - 1)]
    return {"over_max": float(max(0.0, -dev_o.min())), "under_max": float(max(0.0, dev_o.max())), "tol": tol,
            "mesh": (v, t, dev)}

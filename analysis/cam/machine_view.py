"""整机运动回放（ADR-0152）：回放的每一帧，整台机床各部件、工件一侧、刀具一侧在机床坐标里的位姿。

画的就是查的：各轴位置由 `machine_sim.run` 同一段代码逆解（trace，只逆解不查碰撞），部件外形、跟着哪根轴、刀具外形
都取整机仿真查碰撞用的那一套。纯计算，不调用 FreeCAD。

坐标：程序（工件）坐标 p → 机床坐标 = Tw · (p + 工件零点偏置)；刀具一侧 Tt 作用在“所有轴零位时”的刀具外形上。
"""

from __future__ import annotations

import bisect

import numpy as np

from analysis.cam import collide as CL
from analysis.cam import kinematics as K
from analysis.cam import machine_sim as MS


def _T(v) -> np.ndarray:
    T = np.eye(4)
    T[:3, 3] = np.asarray(v, float)
    return T


def shape_spec(s) -> dict:
    """collide 的形状 → 画图用的描述（零位时、机床坐标）：box / cylinder / mesh"""
    if isinstance(s, CL.Box):
        return {"type": "box", "center": s.c.tolist(), "half": s.h.tolist(), "R": s.R.tolist()}
    if isinstance(s, CL.Cylinder):
        return {"type": "cylinder", "p0": s.p0.tolist(), "p1": s.p1.tolist(), "r": float(s.r)}
    if isinstance(s, CL.Mesh):
        tr = np.asarray(s.tris, float) @ s.T[:3, :3].T + s.T[:3, 3]
        return {"type": "mesh", "tris": tr.tolist()}
    raise TypeError(f"不认得的形状 {type(s).__name__}")


class MachineView:
    def __init__(self, model: dict, parsed: dict, cfg: dict, stock: dict | None = None):
        self.model = model
        self.parsed = parsed
        self.cfg = cfg
        self.off = np.asarray(cfg.get("work_offset_mm") or [0, 0, 0], float)
        self.trace: list = []
        MS.run(model, parsed, cfg, stock, trace=self.trace, collisions=False)
        self.ids = K.axis_ids(model)
        self.axes = {a["id"]: a for a in model["axes"]}
        by: dict = {}
        for mi, s, q in self.trace:
            by.setdefault(mi, []).append((s, np.array([float(q.get(k, 0.0)) for k in self.ids])))
        self._by = by
        self._known = sorted(by)
        comps, self.notes = MS.components(model)
        self.components = [{"id": c["id"], "name": c["name"], "attached": c["attached"], "side": c["side"],
                            "shape": shape_spec(c["shape"])} for c in comps]
        self.fixtures = []
        places = MS.station_offsets(cfg) or [(None, self.off)]      # 多工位（ADR-0206）：每个工位画一份夹具（相对第一个工位平移）
        for fx in cfg.get("fixtures") or []:
            s = CL.shape(fx)
            if s is not None:
                for code, o in places:
                    sh = s if code is None else s.moved(MS._translate(np.asarray(o, float) - self.off))
                    self.fixtures.append({"id": fx["id"] if code is None else f"{fx['id']}@G{code}",
                                          "name": fx.get("name", fx["id"]) + ("" if code is None else f"（G{code}）"), "shape": shape_spec(sh)})
        self.specs, _ = MS.tool_specs(model, cfg, parsed)
        self.home = {k: 0.0 for k in self.ids}
        self.lathe = model["kind"] in ("lathe", "mill_turn")
        live_pre, bhead = MS._live_by_tool(model, parsed), self.lathe and MS._b_head(model)
        self._tdef = [MS.move_tool(model, mv, live_pre, bhead) for mv in parsed["moves"]]

    # ---- 轴位置
    def q_at(self, i: int, s: float = 1.0) -> dict:
        """第 i 段走到 s（0–1）时各轴位置：段内按采样点线性插值；这一段没有采样点（回原点、换刀、倾斜后的接近段）时
        取前面最近一段的末点，开头之前取第一个采样点"""
        if not self._known:
            return dict(self.home)
        if i in self._by:
            pts = self._by[i]
            ss = [p[0] for p in pts]
            k = bisect.bisect_right(ss, s)
            if k == 0:
                v = pts[0][1]
            elif k >= len(pts):
                v = pts[-1][1]
            else:
                (s0, v0), (s1, v1) = pts[k - 1], pts[k]
                u = 0.0 if s1 <= s0 else (s - s0) / (s1 - s0)
                v = v0 + (v1 - v0) * u
        else:
            k = bisect.bisect_left(self._known, i)
            v = self._by[self._known[k - 1]][-1][1] if k > 0 else self._by[self._known[0]][0][1]
        return {a: float(x) for a, x in zip(self.ids, v, strict=True)}

    # ---- 位姿
    def poses(self, q: dict) -> dict:
        """{"components": {部件 id: 4×4}, "work": 4×4（程序坐标 → 机床坐标，含工件零点）, "tool": 4×4（零位刀具 → 机床）}"""
        Tw = np.eye(4)
        for a in K.chains(self.model)[1]:
            Tw = Tw @ K._motion(a, float(q.get(a["id"], 0.0)))
        return {"components": {c["id"]: MS._prefix_pose(self.model, c["attached"], q) for c in self.components},
                "work": Tw @ _T(self.off), "tool": MS._prefix_pose(self.model, "spindle", q)}

    def tool_def(self, i: int | None = None) -> dict:
        """第 i 段刀具的朝向与刀长基准：车铣的动力刀按 live_tools（和整机仿真同一段 move_tool），其余按机床文件的 tool"""
        lt = self._tdef[i] if i is not None and 0 <= i < len(self._tdef) else None
        return lt or self.model.get("tool") or {}

    def _tip0(self, tool_no: int, i: int | None):
        sp = self.specs[tool_no]
        tl = self.tool_def(i)
        d0 = np.asarray(tl.get("direction", [0, 0, 1]), float)
        d0 = d0 / np.linalg.norm(d0)
        return np.asarray(tl.get("gauge_point_mm", [0, 0, 0]), float) - sp["L"] * d0, d0

    def tool_parts(self, tool_no: int, i: int | None = None) -> list[dict]:
        """零位时刀具各部分，机床坐标：圆柱 {part, p0, p1, r}（刃部、刀杆、刀柄；车刀的刀尖圆弧）、
        长方体 {part, box: [x0, y0, z0, x1, y1, z1]}（车刀刀杆、镗杆，holders.boxes，已平移到刀尖）；刀长没填的刀返回空"""
        if not self.specs.get(tool_no):
            return []
        sp = self.specs[tool_no]
        tip0, d0 = self._tip0(tool_no, i)
        out = [{"part": pt["part"], "p0": (tip0 + pt["z0"] * d0).tolist(), "p1": (tip0 + max(pt["z1"], pt["z0"] + 1e-6) * d0).tolist(),
                "r": float(pt["r"])} for pt in sp["parts"]]
        for bx in sp.get("boxes", []):
            b = np.asarray(bx["box"], float)
            out.append({"part": bx["part"], "box": (b + np.concatenate([tip0, tip0])).tolist()})
        return out

    def tip_machine(self, q: dict, tool_no: int, i: int | None = None) -> np.ndarray:
        """刀尖在机床坐标里的位置（标准题用：应与 work × 回放刀尖重合）"""
        tip0, _d0 = self._tip0(tool_no, i)
        return (self.poses(q)["tool"] @ np.append(tip0, 1.0))[:3]

    def prog_point(self, i: int, s: float) -> np.ndarray:
        """第 i 段走到 s 时刀尖的程序坐标（车削：直径 → 半径；标准题用）"""
        mv = self.parsed["moves"][i]
        if mv.get("mill"):
            raise ValueError("铣削段按 pieces 取")
        a, b = np.asarray(mv["a"], float), np.asarray(mv["b"], float)
        p = a + (b - a) * s
        if self.lathe:
            p = np.array([p[0] / 2, 0.0, p[2]])
        return p

    # ---- 读数
    def readout(self, q: dict, near: float = 0.05) -> list[dict]:
        """每根轴：{id, value, state}；state：ok / near（离行程头不到 near × 行程）/ over（超程）；连续回转轴总是 ok"""
        out = []
        for k in self.ids:
            a, v = self.axes[k], float(q.get(k, 0.0))
            state = "ok"
            if a.get("min") is not None and a.get("max") is not None and not a.get("continuous"):
                lo, hi = float(a["min"]), float(a["max"])
                if v < lo - 1e-6 or v > hi + 1e-6:
                    state = "over"
                elif min(v - lo, hi - v) < near * (hi - lo):
                    state = "near"
            out.append({"id": k, "value": v, "state": state, "unit": "°" if a["type"] == "rotary" else "mm"})
        return out

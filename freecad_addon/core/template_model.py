"""开源整机模板的模型（ADR-0142 第 8 节四、五）：用 MuJoCo 读 MJCF，按连杆列出可视几何，关节角 → 各连杆位置。

不依赖 FreeCAD；位置全由 MuJoCo 正运动学算（mj_kinematics），不自己推。长度单位：毫米；角度：度。
可视几何的挑法与问渠零件库（generators/b_robot.py）一致：有 1、2 组就只取这两组且不参与碰撞的，否则取非 3 组的。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Geom:
    kind: str                     # box | sphere | cylinder | capsule | ellipsoid | mesh
    size_mm: tuple                # MuJoCo 的 size（半长、半径），毫米
    pos_mm: tuple                 # 在连杆坐标系里
    quat: tuple                   # (w, x, y, z)
    rgba: tuple
    vertices_mm: list = field(default_factory=list)    # 网格：顶点（几何坐标系）
    faces: list = field(default_factory=list)


@dataclass
class Body:
    id: int
    name: str
    parent: int
    geoms: list[Geom]


@dataclass
class Joint:
    name: str
    kind: str                     # hinge | slide
    qpos: int                     # 在 qpos 里的位置
    lower: float | None           # 度（hinge）或毫米（slide）；没有限位时 None
    upper: float | None

    @property
    def unit(self) -> str:
        return "°" if self.kind == "hinge" else "mm"

    def to_q(self, v: float) -> float:
        return math.radians(v) if self.kind == "hinge" else v / 1000.0

    def from_q(self, q: float) -> float:
        return math.degrees(q) if self.kind == "hinge" else q * 1000.0


class TemplateModel:
    def __init__(self, path: str | Path):
        import mujoco

        self._mj = mujoco
        self.path = Path(path)
        self.m = mujoco.MjModel.from_xml_path(str(path))
        self.d = mujoco.MjData(self.m)
        m = self.m
        name = lambda obj, i, dflt: mujoco.mj_id2name(m, obj, i) or dflt
        B = mujoco.mjtObj.mjOBJ_BODY
        geoms = _visual_geoms(mujoco, m)
        self.bodies = [Body(b, name(B, b, f"body_{b}"), int(m.body_parentid[b]),
                            [_geom(mujoco, m, g) for g in geoms if int(m.geom_bodyid[g]) == b])
                       for b in range(1, m.nbody)]
        J = mujoco.mjtJoint
        self.joints: list[Joint] = []
        for j in range(m.njnt):
            t = int(m.jnt_type[j])
            if t not in (int(J.mjJNT_HINGE), int(J.mjJNT_SLIDE)):
                continue                                        # 自由关节（浮动底座）、球关节不列
            kind = "hinge" if t == int(J.mjJNT_HINGE) else "slide"
            jt = Joint(name(mujoco.mjtObj.mjOBJ_JOINT, j, f"joint_{j}"), kind, int(m.jnt_qposadr[j]), None, None)
            if m.jnt_limited[j]:
                jt.lower, jt.upper = (jt.from_q(float(m.jnt_range[j][0])), jt.from_q(float(m.jnt_range[j][1])))
            self.joints.append(jt)
        self.qpos = self.rest_qpos()

    def jid(self, joint: str) -> int:
        return int(self._mj.mj_name2id(self.m, self._mj.mjtObj.mjOBJ_JOINT, joint))

    def jname(self, jid: int) -> str:
        return self._mj.mj_id2name(self.m, self._mj.mjtObj.mjOBJ_JOINT, jid) or f"joint_{jid}"

    def bname(self, bid: int) -> str:
        return self._mj.mj_id2name(self.m, self._mj.mjtObj.mjOBJ_BODY, bid) or f"body_{bid}"

    def joint_frame(self, joint: str) -> tuple[tuple, tuple, int]:
        """按当前关节角：关节位置（毫米）、轴向（单位向量）、关节所在连杆的上一个连杆 id（执行器外壳跟它走）"""
        self.d.qpos[:] = self.qpos
        self._mj.mj_kinematics(self.m, self.d)
        j = self.jid(joint)
        return (tuple(float(x) * 1000.0 for x in self.d.xanchor[j]), tuple(float(x) for x in self.d.xaxis[j]),
                int(self.m.body_parentid[int(self.m.jnt_bodyid[j])]))

    def rest_qpos(self) -> list[float]:
        """初始姿态：有关键帧用第一个（一般是 home），没有就用模型的零位 qpos0"""
        q = self.m.key_qpos[0] if self.m.nkey else self.m.qpos0
        return [float(x) for x in q]

    def angles(self) -> dict[str, float]:
        return {j.name: j.from_q(self.qpos[j.qpos]) for j in self.joints}

    def set(self, values: dict[str, float]) -> None:
        """按关节名设角度（度或毫米）；超出限位的按限位截"""
        by = {j.name: j for j in self.joints}
        for k, v in values.items():
            j = by[k]
            if j.lower is not None:
                v = min(max(v, j.lower), j.upper)
            self.qpos[j.qpos] = j.to_q(v)

    def reset(self) -> None:
        self.qpos = self.rest_qpos()

    def poses(self) -> dict[int, tuple[tuple, tuple]]:
        """{连杆 id: (位置 mm, 四元数 w,x,y,z)}，按当前关节角"""
        self.d.qpos[:] = self.qpos
        self._mj.mj_kinematics(self.m, self.d)
        return {b.id: (tuple(float(x) * 1000.0 for x in self.d.xpos[b.id]), tuple(float(x) for x in self.d.xquat[b.id]))
                for b in self.bodies}


def _visual_geoms(mujoco, m) -> list[int]:
    groups = set(m.geom_group.tolist())
    vis = [g for g in range(m.ngeom) if (m.geom_group[g] in (1, 2) if groups & {1, 2} else m.geom_group[g] != 3)
           and not (m.geom_contype[g] and m.geom_conaffinity[g] and groups & {1, 2})]
    if not vis:                                   # 有的模型显示几何同时参与碰撞
        vis = [g for g in range(m.ngeom) if m.geom_group[g] in (1, 2)] or list(range(m.ngeom))
    plane = int(mujoco.mjtGeom.mjGEOM_PLANE)
    hfield = int(mujoco.mjtGeom.mjGEOM_HFIELD)
    return [g for g in vis if int(m.geom_type[g]) not in (plane, hfield) and int(m.geom_bodyid[g]) != 0]


KINDS = {"mjGEOM_BOX": "box", "mjGEOM_SPHERE": "sphere", "mjGEOM_CYLINDER": "cylinder", "mjGEOM_CAPSULE": "capsule",
         "mjGEOM_ELLIPSOID": "ellipsoid", "mjGEOM_MESH": "mesh"}


def _geom(mujoco, m, g) -> Geom:
    t = int(m.geom_type[g])
    kind = next(v for k, v in KINDS.items() if int(getattr(mujoco.mjtGeom, k)) == t)
    mat = m.geom_matid[g]
    rgba = tuple(float(x) for x in (m.mat_rgba[mat] if mat >= 0 else m.geom_rgba[g]))
    out = Geom(kind, tuple(float(x) * 1000.0 for x in m.geom_size[g]), tuple(float(x) * 1000.0 for x in m.geom_pos[g]),
               tuple(float(x) for x in m.geom_quat[g]), rgba)
    if kind == "mesh":
        mid = int(m.geom_dataid[g])
        va, vn = int(m.mesh_vertadr[mid]), int(m.mesh_vertnum[mid])
        fa, fn = int(m.mesh_faceadr[mid]), int(m.mesh_facenum[mid])
        out.vertices_mm = [tuple(float(c) * 1000.0 for c in v) for v in m.mesh_vert[va:va + vn]]
        out.faces = [tuple(int(i) for i in f) for f in m.mesh_face[fa:fa + fn]]
    return out

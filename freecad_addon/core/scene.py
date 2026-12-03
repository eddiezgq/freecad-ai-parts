"""布局场景（ADR-0032）：实例、位姿与端口配合。场景以 MCP 服务端为准，FreeCAD 文档只是它的视图。

配合约定（ADR-0032 第 2 节）：
- 相配端口的轴向在世界坐标中相同（装配插入方向）
- 面配合（flange↔flange、mount_face↔mount_face）：原点重合，绕轴转角 roll_deg
- 圆柱配合（cyl_male↔cyl_female）：同轴；只有圆柱配合时孔口放在“轴端 − 插入深度”处，
  插入深度取轴的 usable_length_mm 与孔的 depth_mm 中较小的一个，都缺时为 0 并提示；offset_mm 沿轴向平移
- connect(a, b) 移动 b 所在的刚性组；a、b 已在同一组时不移动，只核对对齐并给出偏差
- 两个结构件（structural）面贴面：端口都指向各自实体，轴向相反（ADR-0142 第 7 节二）
- 基座、转一下、关节（ADR-0142 第 7 节三、四）：turn、set_joint 绕配合轴转不含基座的那一侧；闭环时不转
- 孔系连接（grid_hole↔grid_hole，ADR-0164）：元件底面贴到孔网面上，第一个安装位置落在孔网的第 (i, j) 个孔，
  绕孔网法向转 0/90/180/270°（roll_deg）；能不能放由 engine.fixture.connect 判定，cell 记在连接里
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass

from freecad_addon.core.geometry import LayoutError, Port, distance_to_line, port, spec_nominal
from freecad_addon.core.pose import (
    Pose,
    add,
    angle_deg,
    cross,
    dot,
    norm,
    quat_axis_angle,
    rotate,
    scale,
    shortest_arc,
    sub,
)

FACE = {"mechanical.flange": "mechanical.flange", "mechanical.mount_face": "mechanical.mount_face"}
GRID = "mechanical.grid_hole"
CYL = {"mechanical.cyl_male": "mechanical.cyl_female", "mechanical.cyl_female": "mechanical.cyl_male"}

INSTANCE_RE = re.compile(r"[a-z][a-z0-9_]*")
TOL_MM = 0.01
TOL_DEG = 0.01


def mate_kind(type_a: str, type_b: str) -> str:
    if type_a == GRID and type_b == GRID:
        return "grid"
    if FACE.get(type_a) == type_b:
        return "face"
    if CYL.get(type_a) == type_b:
        return "cylinder"
    raise LayoutError(f"端口类型 {type_a} 与 {type_b} 不能配合")


def split_ref(ref: str) -> tuple[str, str]:
    inst, sep, pid = ref.partition(".")
    if not sep or not inst or not pid:
        raise LayoutError(f"端口引用须写成 实例.端口，收到 {ref!r}")
    return inst, pid


@dataclass
class Connection:
    a: str
    b: str
    kind: str
    roll_deg: float = 0.0
    offset_mm: float = 0.0
    opposed: bool = False        # 两个结构件面贴面：轴向相反
    cell: tuple[int, int] | None = None   # 孔系连接：mount 第一个位置落在孔网的第 (i, j) 个孔

    def to_dict(self) -> dict:
        d = {"a": self.a, "b": self.b, "kind": self.kind, "roll_deg": self.roll_deg, "offset_mm": self.offset_mm}
        if self.opposed:
            d["opposed"] = True
        if self.cell is not None:
            d["cell"] = list(self.cell)
        return d


def _engagement(male: Port, female: Port) -> tuple[float, str | None]:
    known = [v for v in (spec_nominal(male, "usable_length_mm"), spec_nominal(female, "depth_mm")) if v is not None]
    if known:
        return min(known), None
    return 0.0, "插入深度未知（轴无 usable_length_mm、孔无 depth_mm），孔口按轴端放置，请用 offset_mm 指定"


class Scene:
    def __init__(self, tol_mm: float = TOL_MM, tol_deg: float = TOL_DEG):
        self.tol_mm = tol_mm
        self.tol_deg = tol_deg
        self.instances: dict[str, dict] = {}  # 名称 → {"component": 组件, "pose": Pose}
        self.connections: list[Connection] = []
        self.order: list[str] = []            # 放进来的先后（默认基座是第一个）
        self.ground_name: str | None = None   # 人指定的基座
        self.joints: dict[str, float] = {}    # 关节实例 → 当前角度（度，从接上时算起）

    # ------------------------------------------------------------ 查询

    def component(self, instance: str) -> dict:
        if instance not in self.instances:
            raise LayoutError(f"场景中没有实例 {instance}")
        return self.instances[instance]["component"]

    def pose(self, instance: str) -> Pose:
        self.component(instance)
        return self.instances[instance]["pose"]

    def port_world(self, ref: str) -> tuple[Port, tuple, tuple]:
        inst, pid = split_ref(ref)
        p = port(self.component(inst), pid)
        pose = self.pose(inst)
        return p, pose.apply(p.origin), pose.apply_dir(p.axis)

    @property
    def ground(self) -> str | None:
        """转关节、转连接时不动的那一件：人指定的，否则第一个放进来的"""
        if self.ground_name in self.instances:
            return self.ground_name
        return next((n for n in self.order if n in self.instances), None)

    def group(self, instance: str, connections: list[Connection] | None = None) -> set[str]:
        """经配合连在一起的实例（刚性组）。"""
        self.component(instance)
        conns = self.connections if connections is None else connections
        seen, todo = {instance}, [instance]
        while todo:
            cur = todo.pop()
            for c in conns:
                ends = (split_ref(c.a)[0], split_ref(c.b)[0])
                if cur in ends:
                    other = ends[1] if ends[0] == cur else ends[0]
                    if other not in seen:
                        seen.add(other)
                        todo.append(other)
        return seen

    # ------------------------------------------------------------ 修改

    def place(self, instance: str, component: dict | None = None, pose: Pose | None = None) -> dict:
        """新增实例，或把已有实例（连同其刚性组）移到给定位姿。"""
        pose = pose or Pose()
        if instance not in self.instances:
            if component is None:
                raise LayoutError(f"新实例 {instance} 须给出组件")
            if not INSTANCE_RE.fullmatch(instance):
                raise LayoutError(f"实例名 {instance!r} 须为小写字母开头，只含小写字母、数字与下划线（同系统 schema）")
            self.instances[instance] = {"component": copy.deepcopy(component), "pose": pose}
            self.order.append(instance)
            return {"instance": instance, "moved": [instance]}
        if component is not None and component.get("id") != self.component(instance).get("id"):
            raise LayoutError(f"实例 {instance} 已是 {self.component(instance).get('id')}，换组件须先删除")
        delta = pose.compose(self.pose(instance).inverse())
        moved = sorted(self.group(instance))
        for name in moved:
            self.instances[name]["pose"] = delta.compose(self.instances[name]["pose"])
        return {"instance": instance, "moved": moved}

    def remove(self, instance: str) -> dict:
        self.component(instance)
        del self.instances[instance]
        self.order = [n for n in self.order if n != instance]
        self.joints.pop(instance, None)
        if self.ground_name == instance:
            self.ground_name = None
        dropped = [c.to_dict() for c in self.connections if instance in (split_ref(c.a)[0], split_ref(c.b)[0])]
        self.connections = [c for c in self.connections
                            if instance not in (split_ref(c.a)[0], split_ref(c.b)[0])]
        return {"removed": instance, "dropped_connections": dropped}

    def opposed(self, a: str, b: str) -> bool:
        """两个结构件面贴面时轴向相反（ADR-0142 第 7 节二）"""
        return all(self.component(split_ref(r)[0]).get("category") == "structural" for r in (a, b))

    def aligned(self, a: str, b: str) -> bool:
        """两端口已经对上（面配合原点重合、圆柱配合同轴；轴向按约定），不挪动就能连。孔系连接要给孔位，不在这里认"""
        pa, oa, aa = self.port_world(a)
        pb, ob, ab = self.port_world(b)
        kind = mate_kind(pa.type, pb.type)
        if kind == "grid":
            return False
        want = scale(aa, -1.0) if kind == "face" and self.opposed(a, b) else aa
        dev = norm(sub(ob, oa)) if kind == "face" else distance_to_line(ob, oa, aa)
        return dev <= self.tol_mm and angle_deg(want, ab) <= self.tol_deg

    def connect(self, a: str, b: str, roll_deg: float = 0.0, offset_mm: float = 0.0, keep_pose: bool = False,
                cell: tuple[int, int] | None = None) -> dict:
        """keep_pose：两端口已经对上时只登记、不挪（重新打开方案时用，ADR-0142 第 7 节六）。
        cell：孔系连接时 mount 第一个位置落在孔网的哪个孔 (i, j)；不给时取该转角下的第一个可放位置。"""
        ia, ib = split_ref(a)[0], split_ref(b)[0]
        if ia == ib:
            raise LayoutError("不能连接同一实例的两个端口")
        pa, _, _ = self.port_world(a)
        pb, _, _ = self.port_world(b)
        kind = mate_kind(pa.type, pb.type)
        for c in self.connections:
            if {c.a, c.b} == {a, b}:
                raise LayoutError(f"{a} 与 {b} 已经连接")
            for ref in (a, b):
                # 一个端口只能连一个对象（同 engine.system.load_system）；孔网可以装多个元件，各占自己的孔
                if ref in (c.a, c.b) and not self.shared_grid(ref):
                    raise LayoutError(f"端口 {ref} 已与 {c.b if ref == c.a else c.a} 连接，不能再连接其他端口")
        if kind == "grid":
            if offset_mm:
                raise LayoutError("孔系连接不支持 offset_mm（贴面放在孔位上）")
            return self._connect_grid(a, b, roll_deg, cell, keep_pose)
        if cell is not None:
            raise LayoutError("cell 只用于孔系连接")
        if kind == "face" and offset_mm:
            raise LayoutError("面配合不支持 offset_mm（原点须重合）")
        result: dict = {"a": a, "b": b, "kind": kind}
        conn = Connection(a, b, kind, float(roll_deg), float(offset_mm), kind == "face" and self.opposed(a, b))

        if keep_pose and ib not in self.group(ia):
            if kind == "face" and self.aligned(a, b):
                self.connections.append(conn)
                return {**result, "moved": [], "kept": True}
            result["note"] = "记录的位置与配合对不上，已按配合重新放"

        if ib not in self.group(ia):
            result.update(self._mate(a, b, kind, roll_deg, offset_mm, sorted(self.group(ib)), conn.opposed))
            self.connections.append(conn)
            return result

        # 已在同一刚性组。面配合时，若两实例只经它们之间的圆柱配合相连，则由面配合重定轴向位置
        cyl_between = [c for c in self.connections
                       if c.kind == "cylinder" and {split_ref(c.a)[0], split_ref(c.b)[0]} == {ia, ib}]
        rest = [c for c in self.connections if c not in cyl_between]
        movable = self.group(ib, rest)
        if kind == "face" and cyl_between and ia not in movable:
            saved = {n: v["pose"] for n, v in self.instances.items()}
            result.update(self._mate(a, b, kind, roll_deg, 0.0, sorted(movable)))
            checks = []
            for c in cyl_between:
                try:
                    checks.append({"a": c.a, "b": c.b, **self._check(c.a, c.b, "cylinder")})
                except LayoutError:
                    for n, pose in saved.items():
                        self.instances[n]["pose"] = pose
                    raise
            result["rechecked"] = checks
            result["note"] = "两实例此前只经圆柱配合相连，已按面配合重定轴向位置，并核对圆柱配合同轴"
            self.connections.append(conn)
            return result

        if roll_deg or offset_mm:
            raise LayoutError(f"{ia} 与 {ib} 已在同一刚性组，不能再用 roll_deg、offset_mm 调整")
        result.update(moved=[], check=self._check(a, b, kind, conn.opposed))
        self.connections.append(conn)
        return result

    def _mate(self, a: str, b: str, kind: str, roll_deg: float, offset_mm: float, movable: list[str],
              opposed: bool = False) -> dict:
        """把 movable（含 b 的实例）整体移到与 a 配合的位置；opposed 时 b 的轴向与 a 相反（面贴面）。"""
        pa, oa, aa = self.port_world(a)
        pb, _, _ = self.port_world(b)
        ib = split_ref(b)[0]
        out: dict = {}
        rot = quat_axis_angle(aa, roll_deg) if roll_deg else (1.0, 0.0, 0.0, 0.0)
        r = Pose(rot).compose(Pose(shortest_arc(pb.axis, scale(aa, -1.0) if opposed else aa)))
        target_origin = oa
        if kind == "cylinder":
            male, female = (pa, pb) if pa.type == "mechanical.cyl_male" else (pb, pa)
            e, note = _engagement(male, female)
            # a 为轴：孔口在轴端后退 e；a 为孔：轴端在孔口前进 e
            target_origin = add(oa, scale(aa, -e if pa.type == "mechanical.cyl_male" else e))
            target_origin = add(target_origin, scale(aa, offset_mm))
            out["engagement_mm"] = e
            if note and not offset_mm:
                out["note"] = note
        target = Pose(r.rotation, sub(target_origin, r.apply(pb.origin)))
        delta = target.compose(self.pose(ib).inverse())
        for name in movable:
            self.instances[name]["pose"] = delta.compose(self.instances[name]["pose"])
        out["moved"] = movable
        return out

    def _check(self, a: str, b: str, kind: str, opposed: bool = False) -> dict:
        """核对已在同一刚性组的两端口是否对齐；超出容差则报错。"""
        pa, oa, aa = self.port_world(a)
        _, ob, ab = self.port_world(b)
        ang = angle_deg(scale(aa, -1.0) if opposed else aa, ab)
        dev = norm(sub(ob, oa)) if kind == "face" else distance_to_line(ob, oa, aa)
        check = {"position_deviation_mm": round(dev, 6), "angle_deviation_deg": round(ang, 6)}
        if kind == "cylinder":
            # 实际插入深度 = 轴端到孔口沿轴向的距离
            depth = dot(sub(oa, ob), aa) if pa.type == "mechanical.cyl_male" else dot(sub(ob, oa), aa)
            check["engagement_mm"] = round(depth, 6)
        if dev > self.tol_mm or ang > self.tol_deg:
            raise LayoutError(f"{a} 与 {b} 未对齐：{'位置' if kind == 'face' else '同轴'}偏差 {dev:.4f} mm、"
                              f"角度偏差 {ang:.4f}°（容差 {self.tol_mm} mm、{self.tol_deg}°）")
        return check

    # ------------------------------------------------------------ 孔系连接（ADR-0164）

    def shared_grid(self, ref: str) -> bool:
        """孔网端口（grid_hole、role = grid）：可以装多个元件"""
        try:
            p = self._raw_port(ref)
        except LayoutError:
            return False
        return p.get("type") == GRID and (p.get("spec", {}).get("role") or {}).get("value") == "grid"

    def holes_used(self, gref: str, skip: tuple[str, str] | None = None) -> dict[tuple[int, int], str]:
        """孔网 gref 上已被元件占的孔 → 占它的端口"""
        from engine.fixture.connect import cells

        used: dict[tuple[int, int], str] = {}
        for c in self.connections:
            if c.kind != "grid" or gref not in (c.a, c.b) or (skip and {c.a, c.b} == set(skip)):
                continue
            mref = c.b if c.a == gref else c.a
            spec = self._raw_port(gref)["spec"]
            px, py = float(spec["pitch_x_mm"]["value"]), float(spec["pitch_y_mm"]["value"])
            for cell in cells(self._raw_port(mref)["spec"]["positions_mm"], px, py, c.cell, round(c.roll_deg)):
                used[cell] = mref
        return used

    def _raw_port(self, ref: str) -> dict:
        inst, pid = split_ref(ref)
        for p in self.component(inst).get("ports", []):
            if p.get("id") == pid:
                return p
        raise LayoutError(f"{inst} 没有端口 {pid}")

    def _grid_target(self, gref: str, mref: str, cell: tuple[int, int], rot: int) -> Pose:
        """mount 所在实例应有的位姿：mount 第一个位置落在孔网 cell 孔上、绕孔网法向转 rot（孔网不动）"""
        from engine.fixture.elements import plane_axes

        gp, mp = self._raw_port(gref), self._raw_port(mref)
        g_inst = split_ref(gref)[0]
        pg = self.pose(g_inst)
        spec = gp["spec"]
        px, py = float(spec["pitch_x_mm"]["value"]), float(spec["pitch_y_mm"]["value"])
        gu, gv = plane_axes(gp["frame"]["axis"])
        n = pg.apply_dir(tuple(gp["frame"]["axis"]))
        u, v = pg.apply_dir(gu), pg.apply_dir(gv)
        target_pt = add(add(pg.apply(tuple(gp["frame"]["origin_mm"])), scale(u, cell[0] * px)), scale(v, cell[1] * py))
        u_rot = rotate(quat_axis_angle(n, float(rot)), u)
        nm = tuple(mp["frame"]["axis"])
        mu, _ = plane_axes(scale(nm, -1.0))            # 安装位置按 −法向 的面内方向写（第 2a 节）
        r1 = shortest_arc(scale(nm, -1.0), n)
        mu1 = rotate(r1, mu)
        ang = math.degrees(math.atan2(dot(cross(mu1, u_rot), n), dot(mu1, u_rot)))
        q = Pose(quat_axis_angle(n, ang)).compose(Pose(r1)).rotation
        return Pose(q, sub(target_pt, rotate(q, tuple(mp["frame"]["origin_mm"]))))

    def _connect_grid(self, a: str, b: str, roll_deg: float, cell: tuple[int, int] | None, keep_pose: bool) -> dict:
        from engine.fixture import connect as FC

        res = FC.check(self._raw_port(a), self._raw_port(b))
        if res.status != "pass":
            raise LayoutError(f"{a} 与 {b} 连不上：{res.message}")
        rot = round(roll_deg) % 360
        if rot not in FC.ROTATIONS:
            raise LayoutError("孔系连接的转角只能是 0、90、180、270°")
        ok = [p for p in res.placements if p.rot_deg == rot]
        if not ok:
            raise LayoutError(f"转 {rot}° 时放不下")
        role_a = self._raw_port(a)["spec"]["role"]["value"]
        gref, mref = (a, b) if role_a == "grid" else (b, a)
        used = self.holes_used(gref)
        spec = self._raw_port(gref)["spec"]
        px, py = float(spec["pitch_x_mm"]["value"]), float(spec["pitch_y_mm"]["value"])
        positions = self._raw_port(mref)["spec"]["positions_mm"]

        def taken(p):
            return sorted({used[c] for c in FC.cells(positions, px, py, (p.i, p.j), p.rot_deg) if c in used})

        if cell is None:
            pick = next((p for p in ok if not taken(p)), None)
            if pick is None:
                raise LayoutError(f"转 {rot}° 时孔网上没有空着的位置")
        else:
            pick = next((p for p in ok if (p.i, p.j) == tuple(cell)), None)
            if pick is None:
                raise LayoutError(f"孔位 {tuple(cell)}、转 {rot}° 放不下（越出孔网）")
            if taken(pick):
                raise LayoutError(f"孔位 {tuple(cell)}、转 {rot}° 要用的孔已被 {'、'.join(taken(pick))} 占了")
        ia, ib = split_ref(a)[0], split_ref(b)[0]
        mi = split_ref(mref)[0]
        target = self._grid_target(gref, mref, (pick.i, pick.j), rot)
        conn = Connection(a, b, "grid", float(rot), 0.0, True, (pick.i, pick.j))
        result: dict = {"a": a, "b": b, "kind": "grid", "cell": [pick.i, pick.j], "roll_deg": rot}
        current = self.pose(mi)
        dev = norm(sub(current.translation, target.translation))
        dq = Pose(target.rotation).compose(Pose(current.rotation).inverse()).axis_angle()[1]
        if ib in self.group(ia):
            if dev > self.tol_mm or dq > self.tol_deg:
                raise LayoutError(f"{a} 与 {b} 已在同一刚性组，但不在这个孔位上：位置偏差 {dev:.4f} mm、角度偏差 {dq:.4f}°")
            self.connections.append(conn)
            return {**result, "moved": []}
        if keep_pose and dev <= self.tol_mm and dq <= self.tol_deg:
            self.connections.append(conn)
            return {**result, "moved": [], "kept": True}
        if mi == ib:                                   # b 是元件：把它移到孔位上
            delta = target.compose(current.inverse())
        else:                                          # b 是孔网：挪孔网，让 a（元件）正好落在孔位上
            delta = current.compose(target.inverse())
        movable = sorted(self.group(ib))
        for name in movable:
            self.instances[name]["pose"] = delta.compose(self.instances[name]["pose"])
        self.connections.append(conn)
        return {**result, "moved": movable}

    # ------------------------------------------------------------ 基座、转一下、关节（ADR-0142 第 7 节）

    def set_ground(self, instance: str) -> dict:
        self.component(instance)
        self.ground_name = instance
        return {"ground": instance}

    def _rotate(self, names: set[str] | list[str], axis: tuple, origin: tuple, deg: float) -> None:
        """把 names 里的实例整体绕过 origin 的 axis 转 deg 度"""
        r = Pose(quat_axis_angle(axis, deg))
        delta = Pose(r.rotation, sub(origin, r.apply(origin)))
        for n in names:
            self.instances[n]["pose"] = delta.compose(self.instances[n]["pose"])

    def _split(self, cut: list[Connection], near: str, far: list[str]) -> tuple[set[str], set[str]]:
        """去掉 cut 这几条连接后：near 所在的一侧、far 各件所在的一侧；两侧还连着（闭环）时报错"""
        rest = [c for c in self.connections if c not in cut]
        side_near = self.group(near, rest)
        side_far: set[str] = set()
        for f in far:
            side_far |= self.group(f, rest)
        locked = sorted(side_near & side_far)
        if locked:
            raise LayoutError(f"两侧被别的零件连成一体（闭环），转不动：{'、'.join(locked)} 两边都连着")
        return side_near, side_far

    def _turn_sides(self, near: set[str], far: set[str], axis: tuple, origin: tuple, deg: float) -> list[str]:
        """far 一侧绕轴转 deg；基座在 far 一侧时改为 near 一侧转 −deg。返回动了的实例"""
        if self.ground in far:
            self._rotate(near, axis, origin, -deg)
            return sorted(near)
        self._rotate(far, axis, origin, deg)
        return sorted(far)

    def turn(self, a: str, b: str, deg: float) -> dict:
        """绕 a、b 这一对已连端口的轴，把不含基座的那一侧转 deg 度（右手定则，轴取 a 的轴向）"""
        conn = next((c for c in self.connections if {c.a, c.b} == {a, b}), None)
        if conn is None:
            raise LayoutError(f"{a} 与 {b} 没有连接")
        _, oa, aa = self.port_world(conn.a)
        if conn.a != a:                                   # 按调用者给的 a 的轴向
            _, oa, aa = self.port_world(a)
        near, far = self._split([conn], split_ref(a)[0], [split_ref(b)[0]])
        moved = self._turn_sides(near, far, aa, oa, float(deg))
        return {"a": a, "b": b, "angle_deg": float(deg), "moved": moved}

    def joint_ports(self, instance: str) -> list[str]:
        """关节执行器上接了东西的转动端口（输出在前）；不是关节时为空"""
        comp = self.component(instance)
        if comp.get("category") != "smart_actuator":
            return []
        used = {r for c in self.connections for r in (c.a, c.b)}
        ports = [p for p in comp.get("ports", []) if p.get("motion") == "rotating" and p.get("type") in FACE
                 and "frame" in p]
        ports.sort(key=lambda p: p.get("dir") != "out")
        return [f"{instance}.{p['id']}" for p in ports if f"{instance}.{p['id']}" in used]

    def joints_list(self) -> list[str]:
        return [n for n in self.order if n in self.instances and self.joint_ports(n)]

    def set_joint(self, instance: str, angle_deg: float, move: bool = True) -> dict:
        """关节转到 angle_deg（从接上时算起，正方向按输出法兰轴向右手定则）。
        move 为 False 时只登记角度、不挪（重新打开方案时，位置已按记录放好）"""
        refs = self.joint_ports(instance)
        if not refs:
            raise LayoutError(f"{instance} 不是关节：只有关节执行器的输出（或惰轮）舵盘接了东西才能转")
        delta = float(angle_deg) - self.joints.get(instance, 0.0)
        moved: list[str] = []
        if move and abs(delta) > 1e-12:
            cut = [c for c in self.connections if c.a in refs or c.b in refs]
            partners = [split_ref(c.b if c.a in refs else c.a)[0] for c in cut]
            near, far = self._split(cut, instance, partners)
            _, origin, axis = self.port_world(refs[0])
            moved = self._turn_sides(near, far, axis, origin, delta)
        self.joints[instance] = float(angle_deg)
        return {"joint": instance, "angle_deg": float(angle_deg), "moved": moved}

    # ------------------------------------------------------------ 序列化

    def to_dict(self) -> dict:
        return {
            "tolerance": {"position_mm": self.tol_mm, "angle_deg": self.tol_deg},
            "instances": [{"instance": n, "component": v["component"], "pose": v["pose"].to_dict()}
                          for n, v in sorted(self.instances.items())],
            "connections": [c.to_dict() for c in self.connections],
            "order": [n for n in self.order if n in self.instances],
            "ground": self.ground,
            "joints": dict(self.joints),
        }

    @staticmethod
    def from_dict(d: dict) -> Scene:
        tol = d.get("tolerance", {})
        s = Scene(tol.get("position_mm", TOL_MM), tol.get("angle_deg", TOL_DEG))
        for item in d.get("instances", []):
            s.instances[item["instance"]] = {"component": item["component"], "pose": Pose.from_dict(item["pose"])}
        s.connections = [Connection(c["a"], c["b"], c["kind"], c.get("roll_deg", 0.0), c.get("offset_mm", 0.0),
                                    bool(c.get("opposed", False)),
                                    tuple(int(x) for x in c["cell"]) if c.get("cell") is not None else None)
                         for c in d.get("connections", [])]
        s.order = [n for n in d.get("order", sorted(s.instances)) if n in s.instances]
        s.ground_name = d.get("ground")
        s.joints = {k: float(v) for k, v in (d.get("joints") or {}).items()}
        return s

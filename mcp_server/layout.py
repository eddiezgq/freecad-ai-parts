"""FreeCAD 组工具的会话（M4b #85，ADR-0032）：场景由服务端持有，FreeCAD worker 只做干涉检查与截图。

后端由环境变量 FAP_FREECAD 选择：
- headless：按需启动 FreeCAD 子进程（freecad_addon.fc.client.HeadlessWorker）
- gui：连接用户打开的 FreeCAD 中的桥接（ADR-0036）；布局变化后同步显示
- 未设置或 none：位姿类工具（place_component、connect_ports）照常可用，干涉检查与截图报“未连接 FreeCAD”
一个服务端进程一个场景（stdio 下即一个客户端）；HTTP 下多个客户端共用同一场景。
"""

from __future__ import annotations

import math
import os
import threading
from collections.abc import Callable
from typing import Any, Protocol

from freecad_addon.core import attach as A
from freecad_addon.core.browser import instance_name_for
from freecad_addon.core.geometry import LayoutError, bbox
from freecad_addon.core.pose import Pose, quat_axis_angle
from freecad_addon.core.scene import Scene, split_ref
from freecad_addon.fc.client import VIEW_NAMES, GuiBridgeClient, HeadlessWorker, WorkerError
from mcp_server.tools import ToolInputError

DEFAULT_THRESHOLD_MM3 = 1.0


class Backend(Protocol):
    def call(self, method: str, params: dict | None = None) -> dict: ...

    def close(self) -> None: ...


class ToolBackendError(ToolInputError):
    """FreeCAD 后端不可用或执行失败（REST 返回 503）。"""


def default_backend() -> Backend | None:
    mode = (os.environ.get("FAP_FREECAD") or "none").lower()
    if mode == "headless":
        return HeadlessWorker()
    if mode == "gui":
        return GuiBridgeClient()
    if mode == "none":
        return None
    raise ToolBackendError(f"FAP_FREECAD={mode!r} 无效，可选 headless、gui、none")


def _vec3(v: Any, what: str) -> tuple[float, float, float]:
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise ToolInputError(f"{what} 须为 3 个数 [x, y, z]")
    out = []
    for c in v:
        if isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c):
            raise ToolInputError(f"{what} 须为 3 个有限的数")
        out.append(float(c))
    return out[0], out[1], out[2]


def _num(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ToolInputError(f"{what} 须为有限的数")
    return float(v)


class LayoutSession:
    def __init__(self, library: Callable[[], Any], backend_factory: Callable[[], Backend | None] = default_backend):
        self._library = library
        self._backend_factory = backend_factory
        self._backend: Backend | None = None
        self._backend_ready = False
        self._backend_error: ToolBackendError | None = None
        self._lock = threading.RLock()
        self.scene = Scene()
        self.requirement: dict | None = None      # 这次会话最近一次选型用的需求（ADR-0099 41.0）

    def remember_requirement(self, requirement: dict) -> None:
        """记下选型用的需求。同一需求（同 id 或同原话）再次选型时少了的条件照旧保留：AI 为了找到方案放宽条件重选，
        原话里说过的条件（例如“220 V 单相供电”）在最后校验时仍要带上；换了原话就是新需求，重新记"""
        if not isinstance(requirement, dict):
            return
        from mcp_server.tools import REQ_CONDITIONS, _same_ids

        old = self.requirement
        new = dict(requirement)
        if old and _same_ids(new, old):
            for k in REQ_CONDITIONS:
                if k in old and k not in new:
                    new[k] = old[k]
        self.requirement = new

    def complete_requirement(self, system: dict) -> tuple[dict, dict]:
        from mcp_server.tools import complete_requirement

        return complete_requirement(system, self.requirement)

    # ------------------------------------------------------------ 状态

    def state(self) -> dict:
        """当前布局：各实例的组件、位姿、世界包围盒与所在刚性组，以及配合关系。"""
        instances = []
        for n, v in sorted(self.scene.instances.items()):
            item = {"instance": n, "component": v["component"]["id"], **v["pose"].to_dict()}
            try:
                item["bbox_mm"] = bbox(v["component"], v["pose"])
            except LayoutError:
                item["bbox_mm"] = None  # 包络缺尺寸
            item["group"] = sorted(self.scene.group(n))
            instances.append(item)
        joints = {n: self.scene.joints.get(n, 0.0) for n in self.scene.joints_list()}
        return {"instances": instances, "connections": [c.to_dict() for c in self.scene.connections],
                "ground": self.scene.ground, "ground_by_user": self.scene.ground_name in self.scene.instances,
                "order": [n for n in self.scene.order if n in self.scene.instances], "joints": joints}

    def layout_for(self, system: dict) -> dict:
        """把当前场景中属于该系统的实例位姿写成系统的 layout（ADR-0034）；实例的组件须与系统一致。"""
        if not isinstance(system, dict) or not isinstance(system.get("components"), list):
            raise ToolInputError("系统须含 components 列表")
        with self._lock:
            poses = {}
            for item in system["components"]:
                name = item.get("instance") if isinstance(item, dict) else None
                if name in self.scene.instances:
                    have = self.scene.component(name)["id"]
                    if have != item.get("component"):
                        raise ToolInputError(f"场景中的 {name} 是 {have}，与系统中的 {item.get('component')} 不一致")
                    poses[name] = self.scene.pose(name).to_dict()
            if not poses:
                raise ToolInputError("场景中没有该系统的实例：先用 place_component、connect_ports 布局")
            return {"poses": poses}

    def with_layout(self, system: dict, use_layout: bool) -> dict:
        if not isinstance(use_layout, bool):
            raise ToolInputError("use_layout 须为 true / false")
        return {**system, "layout": self.layout_for(system)} if use_layout else system

    def _synced(self, result: dict, keep_view: bool = False) -> dict:
        """gui 后端：布局变化后让 FreeCAD 同步显示；失败不影响工具结果，只在 view 中注明（ADR-0036）。"""
        self._ensure_backend()
        if self._backend is None or not getattr(self._backend, "syncs_view", False):
            return result
        try:
            if self.scene.instances:
                self._backend.call("sync", {"scene": self.scene.to_dict(), "keep_view": keep_view})
            result["view"] = "已同步到 FreeCAD"
        except WorkerError as exc:
            result["view"] = f"未同步到 FreeCAD：{exc}"
        return result

    def _ensure_backend(self) -> None:
        if not self._backend_ready:
            try:
                self._backend = self._backend_factory()
            except ToolBackendError as exc:
                self._backend, self._backend_error = None, exc
            self._backend_ready = True

    def _backend_or_error(self) -> Backend:
        self._ensure_backend()
        if self._backend_error is not None:
            raise self._backend_error
        if self._backend is None:
            raise ToolBackendError("未连接 FreeCAD：干涉检查与截图需要 FreeCAD。设置环境变量 FAP_FREECAD=headless"
                                   "（并用 scripts/fetch_freecad.sh 准备 FreeCAD，或设置 FAP_FREECAD_PYTHON）后重启服务端")
        return self._backend

    def _call(self, method: str, params: dict) -> dict:
        backend = self._backend_or_error()
        try:
            return backend.call(method, params)
        except WorkerError as exc:
            if exc.kind in ("input", "snapshot"):
                raise ToolInputError(str(exc)) from exc
            raise ToolBackendError(f"FreeCAD 后端出错（{exc.kind}）：{exc}") from exc

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()

    # ------------------------------------------------------------ 工具

    def place(self, instance: str, component_id: str | None = None, position_mm: Any = None,
              rotation_axis: Any = None, rotation_deg: Any = 0.0, remove: bool = False) -> dict:
        with self._lock:
            try:
                if remove:
                    if component_id is not None or position_mm is not None or rotation_axis is not None or rotation_deg:
                        raise ToolInputError("remove 时不能同时给出组件或位姿")
                    out = self.scene.remove(instance)
                    return self._synced({**out, "layout": self.state()})
                comp = None
                if component_id is not None:
                    comp = self._library().get(component_id)
                    if comp is None:
                        raise ToolInputError(f"组件不存在：{component_id}")
                pos = _vec3(position_mm if position_mm is not None else [0, 0, 0], "position_mm")
                axis = _vec3(rotation_axis if rotation_axis is not None else [0, 0, 1], "rotation_axis")
                deg = _num(rotation_deg, "rotation_deg")
                if deg and math.sqrt(sum(c * c for c in axis)) < 1e-12:
                    raise ToolInputError("rotation_axis 不能是零向量")
                rot = quat_axis_angle(axis, deg) if deg else (1.0, 0.0, 0.0, 0.0)
                out = self.scene.place(instance, comp, Pose(rot, pos))
            except LayoutError as exc:
                raise ToolInputError(str(exc)) from exc
            return self._synced({**out, "layout": self.state()})

    def connect(self, a: str, b: str, roll_deg: Any = 0.0, offset_mm: Any = 0.0, keep_pose: bool = False,
                cell: Any = None) -> dict:
        if not isinstance(keep_pose, bool):
            raise ToolInputError("keep_pose 须为 true / false")
        if cell is not None and not (isinstance(cell, (list, tuple)) and len(cell) == 2
                                     and all(isinstance(x, int) and not isinstance(x, bool) for x in cell)):
            raise ToolInputError("cell 须为两个整数 [i, j]")
        with self._lock:
            try:
                out = self.scene.connect(a, b, _num(roll_deg, "roll_deg"), _num(offset_mm, "offset_mm"), keep_pose,
                                         tuple(cell) if cell is not None else None)
            except LayoutError as exc:
                raise ToolInputError(str(exc)) from exc
            return self._synced({**out, "layout": self.state()})

    # ------------------------------------------------------------ 机器人库第 3 步（ADR-0142 第 7 节）

    def _free(self, ref: str) -> None:
        if self.scene.shared_grid(ref):        # 孔网可以装多个元件（ADR-0164）；孔被占时由 connect 报
            return
        for c in self.scene.connections:
            if ref in (c.a, c.b):
                raise ToolInputError(f"{ref} 已与 {c.b if ref == c.a else c.a} 连接，选一个空着的接口")

    def attach(self, component_id: str, to: str, port: str | None = None, instance: str | None = None) -> dict:
        """把零件放进文档并接到空端口 to 上；用哪个端口按规则挑；新零件别的端口正好对上别处的空端口时一并连上"""
        with self._lock:
            comp = self._library().get(component_id)
            if comp is None:
                raise ToolInputError(f"组件不存在：{component_id}")
            try:
                tinst, tport = split_ref(to)
                target = self.scene.component(tinst)
                self._free(to)
                pick, cands = A.choose(target, tport, comp, port)
                name = instance or instance_name_for(comp, self.scene.instances)
                if name in self.scene.instances:
                    raise ToolInputError(f"实例 {name} 已存在，换个名字")
                self.scene.place(name, comp)
                try:
                    out = self.scene.connect(to, f"{name}.{pick.port}")
                except LayoutError:
                    self.scene.remove(name)
                    raise
                also = self._connect_aligned(name)
            except LayoutError as exc:
                raise ToolInputError(str(exc)) from exc
            return self._synced({"instance": name, "port": pick.port, "to": to, "reason": A.explain(pick, cands),
                                 "choices": [c.to_dict() for c in cands], "connected": [f"{to} ↔ {name}.{pick.port}"]
                                 + also, "moved": out.get("moved", []), "layout": self.state()})

    def _connect_aligned(self, name: str) -> list[str]:
        """name 的空端口与场景里别的空端口正好对上时一并连上（例：U 型支架接上输出后惰轮那侧）"""
        used = {r for c in self.scene.connections for r in (c.a, c.b)}
        comp = self.scene.component(name)
        done = []
        for p in comp.get("ports", []):
            mine = f"{name}.{p['id']}"
            if mine in used or "frame" not in p:
                continue
            for other, v in self.scene.instances.items():
                if other == name:
                    continue
                for q in v["component"].get("ports", []):
                    ref = f"{other}.{q['id']}"
                    if ref in used or "frame" not in q:
                        continue
                    try:
                        if not self.scene.aligned(ref, mine):
                            continue
                        self.scene.connect(ref, mine)
                    except LayoutError:
                        continue
                    used |= {ref, mine}
                    done.append(f"{ref} ↔ {mine}")
                    break
                if mine in used:
                    break
        return done

    def set_joint(self, instance: str, angle_deg: Any, move: bool = True) -> dict:
        if not isinstance(move, bool):
            raise ToolInputError("move 须为 true / false")
        deg = _num(angle_deg, "angle_deg")
        with self._lock:
            try:
                out = self.scene.set_joint(instance, deg, move)
            except LayoutError as exc:
                raise ToolInputError(str(exc)) from exc
            return self._synced({**out, "layout": self.state()}, keep_view=True)

    def set_ground(self, instance: str) -> dict:
        with self._lock:
            try:
                out = self.scene.set_ground(instance)
            except LayoutError as exc:
                raise ToolInputError(str(exc)) from exc
            return {**out, "layout": self.state()}

    def turn(self, a: str, b: str, angle_deg: Any) -> dict:
        deg = _num(angle_deg, "angle_deg")
        with self._lock:
            try:
                out = self.scene.turn(a, b, deg)
            except LayoutError as exc:
                raise ToolInputError(str(exc)) from exc
            return self._synced({**out, "layout": self.state()}, keep_view=True)

    def interference(self, threshold_mm3: Any = DEFAULT_THRESHOLD_MM3) -> dict:
        thr = _num(threshold_mm3, "threshold_mm3")
        if thr < 0:
            raise ToolInputError("threshold_mm3 不能为负")
        with self._lock:
            if not self.scene.instances:
                raise ToolInputError("场景为空：先用 place_component 放置组件")
            return self._call("interference", {"scene": self.scene.to_dict(), "threshold_mm3": thr})

    def snapshot(self, view: str = "iso", width: Any = 800, height: Any = 600) -> dict:
        if view not in VIEW_NAMES:
            raise ToolInputError(f"未知视角 {view}，可选：{'、'.join(VIEW_NAMES)}")
        for v, what in ((width, "width"), (height, "height")):
            if isinstance(v, bool) or not isinstance(v, int) or not 64 <= v <= 4096:
                raise ToolInputError(f"{what} 须为 64–4096 的整数像素")
        with self._lock:
            if not self.scene.instances:
                raise ToolInputError("场景为空：先用 place_component 放置组件")
            return self._call("snapshot", {"scene": self.scene.to_dict(), "view": view, "width": width,
                                           "height": height})

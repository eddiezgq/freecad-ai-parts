"""系统装载与连接图（ADR-0025）。

组件由调用方给出（golden fixtures、知识库或候选求解器），引擎本身不读数据库。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from engine.geometry import Pose


class SystemError_(ValueError):
    """系统本身不合法（实例重复、引用不存在的组件或端口、端口重复连接）。"""


@dataclass(frozen=True)
class PortRef:
    instance: str
    port: str

    def __str__(self) -> str:
        return f"{self.instance}.{self.port}"

    @classmethod
    def parse(cls, ref: str) -> PortRef:
        inst, _, port = ref.partition(".")
        return cls(inst, port)


@dataclass
class System:
    id: str
    requirement: dict
    instances: dict[str, dict]  # 实例名 → 组件
    connections: list[tuple[PortRef, PortRef]]
    _ports: dict[PortRef, dict] = field(default_factory=dict, repr=False)
    poses: dict[str, Pose] | None = None  # 布局结果（ADR-0034）；没有 layout 时为 None

    def port(self, ref: PortRef) -> dict:
        return self._ports[ref]

    def has_port(self, ref: PortRef) -> bool:
        return ref in self._ports

    def spec(self, ref: PortRef, name: str) -> dict | None:
        return self._ports[ref]["spec"].get(name)

    def of_category(self, category: str) -> list[str]:
        return [name for name, c in self.instances.items() if c["category"] == category]

    def one(self, category: str) -> str | None:
        """该品类的唯一实例名；没有时返回 None。多于一个时也返回 None，调用方须先用 too_many 检查。"""
        found = self.of_category(category)
        return found[0] if len(found) == 1 else None

    def too_many(self, *categories: str) -> str | None:
        """V1 的电机、减速器、驱动器在一个系统中各至多一个；超出时返回说明（相关校验判 unknown）。"""
        names = {"servo_motor": "电机", "reducer": "减速器", "drive": "驱动器"}
        extra = [f"{len(self.of_category(c))} 个{names.get(c, c)}" for c in categories if len(self.of_category(c)) > 1]
        return f"系统中有 {'、'.join(extra)}，V1 每个关节只支持一个，无法判定" if extra else None

    def partner(self, ref: PortRef) -> PortRef | None:
        for a, b in self.connections:
            if a == ref:
                return b
            if b == ref:
                return a
        return None

    def connected(self, start: PortRef, goal: PortRef, port_types: set[str],
                  link_ok: Callable[[dict, dict], bool] | None = None) -> bool:
        """start 与 goal 之间是否有一条连接路径，中间只经过转接件（ADR-0020）。

        转接件视为直通：从它的一个端口进入，可以从它另一个同类端口（同在 port_types 中）出去。
        link_ok 给出时，只走它认可的连接（如只走通过 C1 的连接）。
        """
        seen = {start}
        frontier = [start]
        while frontier:
            ref = frontier.pop()
            if ref == goal:
                return True
            nxt = []
            other = self.partner(ref)
            if other is not None and (link_ok is None or link_ok(self.port(ref), self.port(other))):
                nxt.append(other)
            comp = self.instances[ref.instance]
            if comp["category"] == "adapter" and ref != start:
                nxt += [PortRef(ref.instance, p["id"]) for p in comp["ports"]
                        if p["id"] != ref.port and p["type"] in port_types]
            for n in nxt:
                if n not in seen:
                    seen.add(n)
                    frontier.append(n)
        return False


def _shared_grid(port: Mapping) -> bool:
    """孔系组合夹具的孔网（grid_hole、role = grid）上可以装多个元件，各占自己的孔（ADR-0164 第 2a 节）"""
    return port.get("type") == "mechanical.grid_hole" and (port.get("spec", {}).get("role") or {}).get("value") == "grid"


def load_system(system: Mapping, resolve: Callable[[str], dict | None]) -> System:
    """由系统对象（schema/system.schema.json）与组件解析函数装载系统。"""
    instances: dict[str, dict] = {}
    for c in system["components"]:
        name = c["instance"]
        if name in instances:
            raise SystemError_(f"实例名重复：{name}")
        comp = resolve(c["component"])
        if comp is None:
            raise SystemError_(f"找不到组件 {c['component']}")
        instances[name] = comp
    ports = {PortRef(n, p["id"]): p for n, comp in instances.items() for p in comp["ports"]}
    conns = []
    used: set[PortRef] = set()
    for c in system["connections"]:
        a, b = PortRef.parse(c["a"]), PortRef.parse(c["b"])
        for r in (a, b):
            if r not in ports:
                raise SystemError_(f"端口不存在：{r}")
            if r in used and not _shared_grid(ports[r]):
                raise SystemError_(f"端口重复连接：{r}")
            used.add(r)
        conns.append((a, b))
    poses = None
    if system.get("layout") is not None:
        poses = {}
        for name, raw in system["layout"]["poses"].items():
            if name not in instances:
                raise SystemError_(f"布局中的实例 {name} 不在 components 中")
            try:
                poses[name] = Pose.from_dict(raw)
            except (ValueError, KeyError, TypeError) as exc:
                raise SystemError_(f"实例 {name} 的位姿不合法：{exc}") from exc
    return System(system["id"], dict(system["requirement"]), instances, conns, ports, poses)

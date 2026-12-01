"""零件库分类树（ADR-0142 第 1 步）：读树文件、核对、把零件挂到叶节点、生成浏览用的树。纯函数，不依赖 FreeCAD 与 Qt。

- load：读 data/taxonomy/<id>.json，按 schema 校验，再做 schema 表达不了的核对（check），有错就报
- check：节点 id 全树唯一；match 的品类有品类 schema 时，参数名在那个品类里有声明、值在它的枚举里
- classify：每个零件落在哪个叶节点；落不进的进“未归类”，落进两个的报错（树写错了）
- outline：浏览用的树——树文件里的节点，叶节点下面按厂商、系列、型号自动往下分，每个节点带零件个数；
  整机模板的叶节点（template_type）挂开源整机模板（ADR-0142 第 8 节），同样按厂商往下分
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from kb.validation import SCHEMA_DIR, errors

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = ROOT / "data" / "taxonomy" / "robot.json"
UNCLASSIFIED = "unclassified"


class TaxonomyError(ValueError):
    pass


def walk(nodes: Iterable[Mapping], parents: tuple[str, ...] = ()):
    """按先序列出 (节点, 祖先 id 元组)"""
    for node in nodes:
        yield node, parents
        yield from walk(node.get("children", []), parents + (node["id"],))


def leaves(tree: Mapping) -> list[Mapping]:
    return [node for node, _ in walk(tree["nodes"]) if "match" in node]


def template_leaves(tree: Mapping) -> list[Mapping]:
    return [node for node, _ in walk(tree["nodes"]) if "template_type" in node]


def _category_params(category: str) -> dict | None:
    """品类 schema 里声明的参数：{参数名: 枚举值列表或 None}；没有品类 schema 时返回 None（不核参数）"""
    path = SCHEMA_DIR / "categories" / f"{category}.schema.json"
    if not path.exists():
        return None
    props = json.loads(path.read_text(encoding="utf-8")).get("properties", {}).get("params", {}).get("properties", {})
    out = {}
    for name, spec in props.items():
        enum = None
        for part in spec.get("allOf", []) + [spec]:
            enum = (part.get("properties", {}).get("value", {}) or {}).get("enum", enum)
        out[name] = enum
    return out


def check(tree: Mapping) -> list[str]:
    """schema 表达不了的核对；返回问题清单，空表示没问题"""
    problems, seen, types = [], set(), set()
    for node, _ in walk(tree["nodes"]):
        nid = node["id"]
        if nid in seen or nid == UNCLASSIFIED:
            problems.append(f"节点 id 重复或用了保留名：{nid}")
        seen.add(nid)
        if "template_type" in node:
            if node["template_type"] in types:
                problems.append(f"{nid}：模板类型 {node['template_type']} 已挂在别的叶节点")
            types.add(node["template_type"])
        match = node.get("match")
        if not match:
            continue
        declared = _category_params(match["category"])
        for name, want in (match.get("params") or {}).items():
            if declared is None:
                problems.append(f"{nid}：品类 {match['category']} 没有品类 schema，不能按参数 {name} 分")
                continue
            if name not in declared:
                problems.append(f"{nid}：品类 {match['category']} 没有参数 {name}")
                continue
            enum = declared[name]
            for v in want if isinstance(want, list) else [want]:
                if enum is not None and v not in enum:
                    problems.append(f"{nid}：{name} 的值 {v!r} 不在品类 {match['category']} 的枚举里")
    return problems


def load(path: str | Path = DEFAULT) -> dict:
    tree = json.loads(Path(path).read_text(encoding="utf-8"))
    bad = errors("taxonomy.schema.json", tree)
    bad = bad or check(tree)                       # schema 不过时不做后面的核对（结构可能不全）
    if bad:
        raise TaxonomyError(f"分类树 {Path(path).name} 有问题：" + "；".join(bad))
    return tree


def _value(comp: Mapping, name: str):
    pv = (comp.get("params") or {}).get(name)
    return pv.get("value") if isinstance(pv, Mapping) else None


def matches(match: Mapping, comp: Mapping) -> bool:
    if comp.get("category") != match["category"]:
        return False
    for name, want in (match.get("params") or {}).items():
        v = _value(comp, name)
        if v is None or v not in (want if isinstance(want, list) else [want]):
            return False
    return True


def classify(tree: Mapping, components: Iterable[Mapping]) -> dict[str, list[Mapping]]:
    """{叶节点 id: [零件…]}，另有 UNCLASSIFIED；一个零件落进两个叶节点时报 TaxonomyError"""
    out: dict[str, list[Mapping]] = {leaf["id"]: [] for leaf in leaves(tree)}
    out[UNCLASSIFIED] = []
    for comp in components:
        hit = [leaf["id"] for leaf in leaves(tree) if matches(leaf["match"], comp)]
        if len(hit) > 1:
            raise TaxonomyError(f"{comp.get('id')} 同时落在 {'、'.join(hit)}：分类树的 match 有重叠")
        out[hit[0] if hit else UNCLASSIFIED].append(comp)
    return out


@dataclass
class Node:
    key: str                     # 浏览树里的唯一键：树节点 id，或 “叶节点 id/厂商[/系列]”
    name: str
    name_en: str
    note: str = ""
    category: str | None = None  # 叶节点及其下的厂商、系列节点：零件的品类（列表显示该品类的主要参数）
    ids: list[str] = field(default_factory=list)     # 这个节点下（含子孙）所有零件 id
    children: list[Node] = field(default_factory=list)
    auto: bool = False           # 由代码按厂商、系列自动分出来的节点

    @property
    def empty(self) -> bool:
        return not self.ids


def _group(key: str, comps: list[Mapping], category: str) -> list[Node]:
    """叶节点下按厂商、系列（有的话）分"""
    out = []
    for vendor in sorted({c.get("vendor", "") for c in comps}):
        vs = [c for c in comps if c.get("vendor", "") == vendor]
        vnode = Node(f"{key}/{vendor}", vendor, vendor, category=category, ids=[c["id"] for c in vs], auto=True)
        series = sorted({c["series"] for c in vs if c.get("series")})
        if len(series) > 1 or (series and any(not c.get("series") for c in vs)):
            for s in series:
                ss = [c["id"] for c in vs if c.get("series") == s]
                vnode.children.append(Node(f"{vnode.key}/{s}", s, s, category=category, ids=ss, auto=True))
        out.append(vnode)
    return out


def outline(tree: Mapping, components: Iterable[Mapping], templates: Iterable[Mapping] = ()) -> list[Node]:
    """浏览用的树；有未归类的零件时最后加一个“未归类”节点。templates：kb.templates.templates() 的结果"""
    groups = classify(tree, components)
    tpl: dict[str, list[Mapping]] = {}
    for t in templates:
        tpl.setdefault(t["template_type"], []).append(t)

    def build(node: Mapping) -> Node:
        n = Node(node["id"], node["name"], node["name_en"], node.get("note", ""))
        if "match" in node:
            comps = sorted(groups[node["id"]], key=lambda c: (c.get("vendor", ""), c.get("model", "")))
            n.category = node["match"]["category"]
            n.ids = [c["id"] for c in comps]
            n.children = _group(n.key, comps, n.category)
        elif "template_type" in node:
            ts = sorted(tpl.get(node["template_type"], []), key=lambda t: (t["vendor"], t["name_en"]))
            n.category = "robot_template"
            n.ids = [t["id"] for t in ts]
            n.children = _group(n.key, ts, n.category)
        else:
            n.children = [build(c) for c in node.get("children", [])]
            n.ids = [i for c in n.children for i in c.ids]
        return n

    out = [build(node) for node in tree["nodes"]]
    if groups[UNCLASSIFIED]:
        comps = groups[UNCLASSIFIED]
        out.append(Node(UNCLASSIFIED, "未归类", "Unclassified", "分类树里没有对应的位置；照样能用",
                        ids=[c["id"] for c in comps]))
    return out


def find(nodes: Iterable[Node], key: str) -> Node | None:
    for n in nodes:
        if n.key == key:
            return n
        hit = find(n.children, key)
        if hit is not None:
            return hit
    return None

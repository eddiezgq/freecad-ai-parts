"""组合夹具的种类功能表、组合规则表（ADR-0215）在拼装搜索里的用法。纯函数：只读本仓库 schema/rules/ 的两张表，
不联网、不读数据库、不调 LLM。

拼装搜索按这里给出的“分组”用元件，不再按种类名写死：
- 能往上叠（stack）的种类是垫底件；
- 其余按功能面的位置算法（at）分组：顶面圆 → 可调支承、支承钉顶面 → 支承钉、侧面 → 挡块、顶丝端头 → 可调挡块、
  压紧点 / 转角压臂 / 缸推杆 → 压紧件、辅助支承顶面 → 液压支撑。
- 带 when_param 的行整行覆盖基本行：元件写了这个参数（值是字符串），就只按这一行分组（例如可调挡块按 stop_screw_thread 认）。
  只对表里写了覆盖行的种类生效：别的种类写了 stop_screw_thread 不当可调挡块（G2 之前任何种类都当，库里没有这样的元件，ADR-0215 G2 实现记录）。
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache

from engine.rules import _table

# 功能面位置算法 → 拼装搜索里的分组（每组对应 assemble._Search 的一种元件柱算法）
GROUP_OF_AT = {
    "circle_top": "adjust", "pad_top": "pad", "box_side": "side", "screw_tip": "adjstop",
    "strap_reach": "clamp", "swing_arm": "clamp", "cylinder_push": "clamp", "work_top": "work",
    "push_face": "sidepush",
}


@cache
def kind_table() -> dict:
    return _table("fixture-kind-functions")


@cache
def compose_table() -> dict:
    return _table("fixture-compose-rules")


@cache
def _rows() -> dict[str, list[Mapping]]:
    out: dict[str, list[Mapping]] = {}
    for e in kind_table()["entries"]:
        out.setdefault(e["kind"], []).append(e)
    return out


def row(comp: Mapping) -> Mapping | None:
    """元件在种类功能表里的那一行：写了 when_param 的行优先（整行覆盖），没有就基本行；种类不在表里 None"""
    rows = _rows().get(comp["params"]["element_kind"]["value"], [])
    params = comp["params"]
    for r in rows:
        pv = params.get(r.get("when_param", ""))
        if "when_param" in r and isinstance(pv, Mapping) and isinstance(pv.get("value"), str):
            return r                                    # 与 assemble._text 同一个条件：值是字符串才算写了
    return next((r for r in rows if "when_param" not in r), None)


def stackable(comp: Mapping) -> bool:
    r = row(comp)
    return bool(r and r["stack"])


def group(comp: Mapping) -> str | None:
    """元件在拼装搜索里的分组；垫底件、没有功能面的种类返回 None（垫底件另由 stackable 认）"""
    r = row(comp)
    if r is None or r["stack"]:
        return None
    groups = {GROUP_OF_AT[f["at"]] for f in r["faces"] if f["at"] in GROUP_OF_AT}
    if len(groups) > 1:
        raise ValueError(f"种类 {r['kind']} 的功能面分属多组 {sorted(groups)}，拼装搜索还不支持")
    return next(iter(groups), None)


def can(comp: Mapping, role: str) -> bool:
    """元件的功能面里有没有能做这件事（support / locate / clamp / aux_support）的"""
    r = row(comp)
    return bool(r) and any(role in f["can"] for f in r["faces"])


def needs(comp: Mapping) -> list[str]:
    """这一行各功能面要用的参数（去重，保持表里的顺序）"""
    r = row(comp)
    out: list[str] = []
    for f in r["faces"] if r else ():
        for n in f.get("needs", ()):
            if n not in out:
                out.append(n)
    return out


def max_base() -> int:
    return int(compose_table()["limits"]["max_base"])

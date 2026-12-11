"""夹紧力需求按吴拓手册（ADR-0222 B 节）：安全系数 K = K0·K1·…·K6 按表 3-1、3-2 选档，摩擦系数按第 78 页的表选行。

纯函数：只读本仓库 schema/rules/ 的 clamp-safety-factors.json、clamp-friction.json，不联网、不调 AI。
两张表目前是草稿（每行 verified: false，逐值对照书页的测试见 tests/test_clamp_tables_0222.py），记录里照写“草稿”。
取值方向都偏安全：K 的区间取上端（要求更高），μ 的区间取下端（F3 里 μ 越小 s* 越小）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from engine.rules import _table
from engine.workholding.clamping import Friction

FACTORS = ("K0", "K1", "K2", "K3", "K4", "K5", "K6")
SURFACES = ("flat", "spherical")


def _book() -> str:
    src = _table("clamp-safety-factors")["sources"][0]
    return src["title"]


@dataclass(frozen=True)
class Tier:
    factor: str                  # K0…K6
    choice: str                  # 选的档（K2 为 k2_table 的行 id 加材料、条件）
    label: str
    value: float
    page: int

    def to_dict(self) -> dict:
        return {"factor": self.factor, "choice": self.choice, "label": self.label, "value": self.value, "page": self.page}


@dataclass(frozen=True)
class SafetyK:
    """选好档的安全系数：各档、K 的乘积、出处。存进夹具记录，可复核（ADR-0222 B 节）"""

    tiers: tuple[Tier, ...]
    source: str
    choice: Mapping = field(default_factory=dict)            # 人选的档，照存（复核时按它重算）
    draft: bool = True
    missing: tuple[str, ...] = field(default_factory=tuple)   # 没选档的因子；非空时 F3 判 unknown

    @property
    def value(self) -> float | None:
        if self.missing:
            return None
        return math.prod(t.value for t in self.tiers)

    def to_dict(self) -> dict:
        return {"choice": _plain(self.choice), "tiers": [t.to_dict() for t in self.tiers], "k": self.value,
                "source": self.source, "draft": self.draft}


def _plain(choice: Mapping) -> dict:
    return {k: (dict(v) if isinstance(v, Mapping) else v) for k, v in choice.items()}


def _k2(sel) -> Tier:
    if not isinstance(sel, Mapping):
        raise TypeError("K2 要按表 3-2 选：写 row（行 id）、material（cast_iron 或 steel），钢有两档时写 condition")
    rows = {r["id"]: r for r in _table("clamp-safety-factors")["k2_table"]}
    row = rows.get(sel.get("row"))
    if row is None:
        raise ValueError(f"K2 表里没有这一行：{sel.get('row')!r}")
    mat = sel.get("material")
    if mat == "cast_iron":
        if row.get("cast_iron_na"):
            raise ValueError(f"表 3-2 的 {row['method']} 没有铸铁一栏")
        cell, cond = row["cast_iron"], None
    elif mat == "steel":
        cells = row["steel"]
        if len(cells) == 1:
            cell, cond = cells[0], cells[0].get("condition")
            if sel.get("condition") is not None and sel.get("condition") != cond:
                raise ValueError(f"表 3-2 的 {row['method']} 钢只有一档，不用写条件")
        else:
            hit = [c for c in cells if c.get("condition") == sel.get("condition")]
            if len(hit) != 1:
                raise ValueError(f"表 3-2 的 {row['method']} 钢有两档，要写条件："
                                 f"{'、'.join(c['condition'] for c in cells)}")
            cell, cond = hit[0], hit[0]["condition"]
    else:
        raise ValueError("K2 的材料要写 cast_iron 或 steel")
    label = f"{row['method']} {row['force']}，{'铸铁' if mat == 'cast_iron' else '钢'}" + (f"（{cond}）" if cond else "")
    choice = f"{row['id']}/{mat}" + (f"/{cond}" if cond else "")
    return Tier("K2", choice, label, float(cell["value_high"]), int(row["page"]))


def safety_factor(choice: Mapping) -> SafetyK:
    """按表 3-1、3-2 选档：choice = {"K0": "base", "K1": "rough", "K2": {row, material, condition?}, …}。
    没选的因子记进 missing（F3 判 unknown）；选了表里没有的档是输入错，报 ValueError"""
    entries = {e["factor"]: e for e in _table("clamp-safety-factors")["entries"]}
    extra = sorted(set(choice) - set(FACTORS))
    if extra:
        raise ValueError(f"安全系数没有这些因子：{'、'.join(extra)}")
    tiers, missing = [], []
    for f in FACTORS:
        sel = choice.get(f)
        if sel is None:
            missing.append(f)
            continue
        if f == "K2":
            tiers.append(_k2(sel))
            continue
        e = entries[f]
        opt = next((o for o in e["options"] if o["id"] == sel), None)
        if opt is None:
            raise ValueError(f"{f} 没有这一档：{sel!r}（可选：{'、'.join(o['id'] for o in e['options'])}）")
        tiers.append(Tier(f, opt["id"], f"{e['consideration']}：{opt['label']}", float(opt["value_high"]), int(e["page"])))
    draft = _table("clamp-safety-factors")["status"] != "verified"
    return SafetyK(tuple(tiers), _book() + "，表 3-1、3-2（第 69–70 页），区间取上端", _plain(choice), draft, tuple(missing))


def check_saved(d: Mapping) -> SafetyK:
    """夹具记录里存的 safety_factor 复核：按 choice 用规则表重算，各档、K 要与存的一致（ADR-0222 C2 实施记录）。
    对不上（记录被改过，或规则表改过）报 ValueError"""
    k = safety_factor(d["choice"])
    if k.missing:
        raise ValueError(f"记录里的安全系数没选全档：缺 {'、'.join(k.missing)}")
    if [t.to_dict() for t in k.tiers] != [dict(t) for t in d["tiers"]] or not math.isclose(k.value, d["k"], rel_tol=1e-9):
        raise ValueError("记录里的安全系数各档或 K 与按规则表重算的不一致（记录或规则表改过）")
    return k


def rough_guide() -> str:
    """没选档时给的提示：第 67 页的粗略取值"""
    d = _table("clamp-safety-factors")
    parts = [f"{g['label']} K = {g['value_low']:g}–{g['value_high']:g}" for g in d["rough_guide"]]
    return f"没给安全系数，按 1 判；吴拓手册第 {d['rough_guide_page']} 页：{'，'.join(parts)}"


def friction_for(part_machined: bool | None = None, element_surface: str | None = None, serrated: bool = False,
                 high_force: bool = False) -> Friction:
    """组合夹具接触点的摩擦系数（第 78 页表，ADR-0222 B 节的选行规则）。卡盘、弹簧夹头的四行不用。
    part_machined：零件这个接触面是不是加工过的表面（前道工序加工过 True，毛坯 False，不知道 None）；
    element_surface：元件接触面 flat 或 spherical，不知道按平面；serrated：零件和元件都写明齿纹；high_force：较大的相互作用力。
    只有“毛坯面配球面支承”能取到 0.2；其余情形（含不知道）取 0.16——它是适用各行里最小的，偏安全"""
    if element_surface is not None and element_surface not in SURFACES:
        raise ValueError(f"元件接触面要写 {' 或 '.join(SURFACES)}")
    rows = {r["id"]: r for r in _table("clamp-friction")["entries"]}
    book = _table("clamp-friction")["sources"][0]["title"]
    if serrated and high_force:
        r, note = rows["serrated_high_force"], ""
    elif part_machined is True:
        r, note = rows["machined"], ""
    elif part_machined is False and element_surface == "spherical":
        r, note = rows["blank_spherical_support"], ""
    elif part_machined is False:
        r, note = rows["machined"], "；毛坯面配平面元件表里没有对应的行，取加工面那一行（比球面支承那行小，偏安全）"
    else:
        r, note = rows["machined"], "；零件接触面加工过没有不知道，取适用各行里最小的（偏安全）"
    return Friction(float(r["mu_low"]), f"{book}，第 {r['page']} 页摩擦系数表“{r['condition']}”，取下限 {r['mu_low']:g}{note}")

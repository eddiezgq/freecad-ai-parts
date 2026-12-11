"""补件决策（ADR-0218 第 2 节，S3）：同一个缺口，三条路逐一试过，按代价从低到高选一条，写明理由。纯函数。

三条路（都用同一套验证：先拼定位，再在位姿上加侧压，gap.supply）：
1. 现有件：库存里已有的、种类功能表允许的用法（例如可调挡块当侧压）。库存够 → 不用买也不用做；
   库存不够 → 同型号补几件（型号已在用，排在买新型号之前）。
2. 目录件：候选里的真实厂家件（公开库里库存以外的，或目录索引给出的）。要买，件数按拼出来用到的算。
3. 目录件加转接板（ADR-0222 C3）：目录侧压器装法对不上孔网，按侧压点各做一块转接板（族 connection_plate_side_clamp）。
   夹紧力是厂商标定的，比自研件可信；转接板是自研件，要做、要验证，所以排在能直接装的目录件后面。
4. 自研：按元件族生成（family.py），要做，状态 design，未经实物验证。

选法（确定的，不靠打分权重）：
- 先比路：现有件（不补）< 现有件（补同型号）< 目录件 < 目录件加转接板 < 自研 < 都不行；
- 同一路里比：要新买或新做的件数少的在前，再比全套件数少的，再按元件 id 排（结果不随候选顺序变）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.fixture import assemble as A

ROUTES = ("现有件", "现有件补同型号", "目录件", "目录件加转接板", "自研", "都不行")


def short(cid: str) -> str:
    """元件 id 去掉“品类.厂家.”前缀（型号里可能有小数点，不能按最后一个点切）"""
    parts = cid.split(".", 2)
    return parts[2] if len(parts) == 3 else cid


@dataclass(frozen=True)
class Option:
    route: str                     # ROUTES 之一
    comp_id: str
    ok: bool
    new_pieces: int                # 要新买或新做的件数
    total_pieces: int              # 拼出的全套件数
    text: str                      # 说明（拼不上时是原因）
    assembly: A.Assembly | None = None

    def key(self):
        return (ROUTES.index(self.route), self.new_pieces, self.total_pieces, self.comp_id)


@dataclass
class Decision:
    choice: Option | None
    options: list[Option] = field(default_factory=list)
    reason: str = ""


def option(comp_id: str, a: A.Assembly | None, stock: Mapping[str, int], is_design: bool, text: str) -> Option:
    used = 0 if a is None else a.bom.get(comp_id, 0)
    if a is None or a.status != "ok" or used == 0:     # 拼不上，或拼上了却没用到这一件（不算这条路）
        # 拼不上的不分补不补同型号：有库存的记“现有件”，没有的记“目录件”
        route = "自研" if is_design else ("现有件" if stock.get(comp_id, 0) > 0 else "目录件")
        return Option(route, comp_id, False, 0, 0, text if a is None or a.status != "ok" else text + "（没用到这一件）")
    have = stock.get(comp_id, 0)
    if is_design:
        route, new = "自研", used
    elif have > 0:
        route, new = ("现有件" if have >= used else "现有件补同型号"), max(0, used - have)
    else:
        route, new = "目录件", used
    return Option(route, comp_id, True, new, sum(a.bom.values()), text, a)


def plated(catalog_id: str, a: A.Assembly | None, stock: Mapping[str, int], plates: Sequence[Mapping], text: str) -> Option:
    """目录件加转接板这条路：新件 = 要做的转接板块数 + 要买的目录件件数（库存不够的部分）"""
    if a is None or a.status != "ok":
        return Option("目录件加转接板", catalog_id, False, 0, 0, text)
    ids = {c["id"] for c in plates}
    made = sum(n for k, n in a.bom.items() if k in ids)
    buy = max(0, made - stock.get(catalog_id, 0))
    return Option("目录件加转接板", catalog_id, True, made + buy, sum(a.bom.values()), text, a)


def decide(options: Sequence[Option]) -> Decision:
    opts = sorted(options, key=lambda o: (not o.ok, *o.key()))
    ok = [o for o in opts if o.ok]
    if not ok:
        return Decision(None, opts, "三条路都拼不上：" + "；".join(f"{o.route} {short(o.comp_id)}：{o.text}" for o in opts))
    c = ok[0]
    sc = short(c.comp_id)
    why = {
        "现有件": f"库存里的 {sc} 换个用法就够（不用买、不用做）",
        "现有件补同型号": f"用库存里在用的型号 {sc}，补 {c.new_pieces} 件（不引入新型号）",
        "目录件": f"现有件不行，目录里的现成件 {sc} 拼得上，买 {c.new_pieces} 件（真实厂家件，比自研少验证风险）",
        "目录件加转接板": f"现有件、能直接装的目录件都不行，目录侧压器 {sc} 加按点设计的转接板拼得上，新件 {c.new_pieces} 件"
                         "（买目录件、做转接板；转接板是自研设计件，未经实物验证，强度校核见说明）",
        "自研": f"现有件、目录件都不行，按元件族自研 {sc}，做 {c.new_pieces} 件（自研设计件，未经实物验证）",
    }[c.route]
    why += "；拼得上不等于夹得住：夹紧力和 F3 另看"
    rest = [o for o in ok[1:]]
    if rest:
        why += "；也拼得上但没选：" + "、".join(f"{o.route} {short(o.comp_id)}（新件 {o.new_pieces}）" for o in rest[:3])
    return Decision(c, opts, why)

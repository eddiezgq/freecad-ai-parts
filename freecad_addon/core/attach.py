"""拖进来按端口对接（ADR-0142 第 7 节一）：新零件上用哪个端口接到场景里的空端口。纯函数。

规则按顺序：
1. 类型能配（法兰配法兰、安装面配安装面、轴配孔）；
2. 单个连接的判定（C1，以及法兰、安装面的 C3、圆柱的 C2）最好的：通过 ＞ 注意 ＞ 待确认 ＞ 不通过；
3. 还一样时取零件数据里排在前面的端口。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from engine.link import check_link
from engine.result import FAIL, PASS, UNKNOWN, WARN
from freecad_addon.core.geometry import MECHANICAL, LayoutError
from freecad_addon.core.scene import mate_kind

RANK = {PASS: 0, WARN: 1, UNKNOWN: 2, FAIL: 3}
STATUS_TEXT = {PASS: "通过", WARN: "注意", UNKNOWN: "待确认", FAIL: "不通过"}


@dataclass(frozen=True)
class Choice:
    port: str
    status: str
    reason: str          # 最要紧的一条判定

    def to_dict(self) -> dict:
        return {"port": self.port, "status": self.status, "reason": self.reason}


def _mechanical(comp: Mapping) -> list[dict]:
    return [p for p in comp.get("ports", []) if p.get("type") in MECHANICAL and "frame" in p]


def candidates(target: Mapping, target_port: str, new: Mapping, taken: Iterable[str] = ()) -> list[Choice]:
    """new 上能接到 target.target_port 的端口，按规则排好（最好的在前）"""
    tp = next((p for p in _mechanical(target) if p["id"] == target_port), None)
    if tp is None:
        raise LayoutError(f"{target.get('id')} 没有机械端口 {target_port}")
    taken = set(taken)
    out = []
    for order, p in enumerate(_mechanical(new)):
        if p["id"] in taken:
            continue
        try:
            mate_kind(tp["type"], p["type"])
        except LayoutError:
            continue
        r = check_link(target, target_port, new, p["id"])
        worst = max(r["findings"], key=lambda f: RANK.get(f["status"], 2))
        out.append((RANK.get(r["status"], 2), order, Choice(p["id"], r["status"], worst["message"])))
    return [c for _, _, c in sorted(out, key=lambda x: (x[0], x[1]))]


def choose(target: Mapping, target_port: str, new: Mapping, port: str | None = None) -> tuple[Choice, list[Choice]]:
    """返回 (用哪个端口, 全部候选)。给了 port 就用它（但仍须类型能配）"""
    cands = candidates(target, target_port, new)
    if not cands:
        raise LayoutError(f"{new.get('model', new.get('id'))} 上没有能接到 {target.get('model', target.get('id'))} "
                          f"{target_port} 的端口（类型配不上）")
    if port is None:
        return cands[0], cands
    pick = next((c for c in cands if c.port == port), None)
    if pick is None:
        raise LayoutError(f"{new.get('model', new.get('id'))} 的 {port} 接不到 {target_port}："
                          f"能接的有 {'、'.join(c.port for c in cands)}")
    return pick, cands


def explain(pick: Choice, cands: list[Choice]) -> str:
    """挑选的理由（一句话）"""
    if len(cands) == 1:
        return f"用 {pick.port}：只有它类型配得上（判定：{STATUS_TEXT.get(pick.status, pick.status)}）"
    others = "、".join(f"{c.port}（{STATUS_TEXT.get(c.status, c.status)}）" for c in cands if c is not pick)
    return f"用 {pick.port}（判定：{STATUS_TEXT.get(pick.status, pick.status)}）；其他能接的：{others}"

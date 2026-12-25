"""疲劳裂纹扩展数据（ADR-0324）：analysis/common/crack_growth.yaml。da/dN 用 mm/次，ΔK 用 MPa·√m；没有的值不写，不外推。"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml

from analysis.common.materials import MissingData
from kb.validation import errors

PATH = Path(__file__).with_name("crack_growth.yaml")


@cache
def _table() -> dict[str, dict]:
    out = {}
    for m in yaml.safe_load(PATH.read_text(encoding="utf-8"))["materials"] or []:
        errs = errors("crack-growth.schema.json", m)
        if errs:
            raise ValueError(f"裂纹扩展数据 {m.get('id')} 不符合 schema：{'；'.join(errs[:3])}")
        out[m["id"]] = m
    return out


def all_entries() -> list[dict]:
    return [dict(m) for m in _table().values()]


def get(mid: str) -> dict:
    if mid not in _table():
        raise MissingData(f"裂纹扩展数据库里没有 {mid}；现有：{'、'.join(_table()) or '（空）'}")
    return dict(_table()[mid])


def rate_mm_per_cycle(m: dict, delta_k: float, r: float) -> float:
    """da/dN。r < 0 时调用方先把 ΔK 取成 Kmax、r 取 0（SSM 2018:18 式 2.7）"""
    if not 0 <= r < 1:
        raise ValueError("应力比要在 0 到 1 之间")
    k = delta_k / (1 - r) ** (1 - m["walker_m"]) if "walker_m" in m else delta_k
    return m["c"] * k ** m["n"]


def threshold(m: dict, r: float) -> float | None:
    """门槛值 ΔKth，MPa·√m；没有数据 → None"""
    if "threshold_mpa_sqrt_m" in m:           # 算例里自己写的
        return m["threshold_mpa_sqrt_m"]
    t = m.get("threshold")
    if not t:
        return None
    return t["low_r_mpa_sqrt_m"] if r < t["r_break"] else t["high_r_mpa_sqrt_m"] * (1 - t["high_r_slope"] * r)


def trusted_range(m: dict, r: float) -> tuple[float, float] | None:
    """公式可信的 ΔK 范围（下限、上限）。两个应力比之间取两侧的公共部分；没有范围数据、或应力比在试验之外超过 0.1 → None"""
    rows = sorted(m.get("coverage") or [], key=lambda c: c["r"])
    if not rows or r < rows[0]["r"] - 0.1 or r > rows[-1]["r"] + 0.1:
        return None
    lo = [c for c in rows if c["r"] <= r][-1:] or rows[:1]
    hi = [c for c in rows if c["r"] >= r][:1] or rows[-1:]
    a = max(c["delta_k_min_mpa_sqrt_m"] for c in lo + hi)
    b = min(c["delta_k_max_mpa_sqrt_m"] for c in lo + hi)
    return (a, b) if a < b else None

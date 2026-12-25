"""各向异性材料库（ADR-0313）：analysis/common/ortho_materials.yaml，每条注明出处，没有的常数不写。"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml

from analysis.common.materials import MissingData
from kb.validation import errors

PATH = Path(__file__).with_name("ortho_materials.yaml")


@cache
def _table() -> dict[str, dict]:
    out = {}
    for m in yaml.safe_load(PATH.read_text(encoding="utf-8"))["materials"] or []:
        errs = errors("ortho-material.schema.json", m)
        if errs:
            raise ValueError(f"各向异性材料 {m.get('id')} 不符合 schema：{'；'.join(errs[:3])}")
        out[m["id"]] = m
    return out


def all_materials() -> list[dict]:
    return [dict(m) for m in _table().values()]


def get(mid: str) -> dict:
    if mid not in _table():
        raise MissingData(f"各向异性材料库里没有 {mid}；现有：{'、'.join(_table()) or '（空）'}")
    return dict(_table()[mid])

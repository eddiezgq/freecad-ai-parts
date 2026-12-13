"""ADR-0245：刀具库加刀具种类 probe（测头）的 schema 测试（只测 schema，不测实现）。"""

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schema"
ID_BASE = "https://github.com/eddiezgq/freecad-ai-parts/schema/"


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


_REG = Registry().with_resources(
    [(s["$id"], Resource.from_contents(s)) for s in map(_load, sorted(SCHEMA_DIR.rglob("*.schema.json")))]
)
TOOL = Draft202012Validator(_REG.contents(ID_BASE + "cam-tool.schema.json"), registry=_REG)
SRC = {"kind": "example", "ref": "测试用虚构测头"}


def _errs(tool: dict) -> list:
    return list(TOOL.iter_errors({"format": "cam-tool/1", "name": "t", "example": True, "tools": [tool]}))


def _probe(**kw) -> dict:
    return {"id": "PR6", "number": 20, "kind": "probe", "diameter_mm": 6.0, "stickout_mm": 100.0,
            "shank_diameter_mm": 4.5, "source": SRC, **kw}


def test_probe_valid():
    assert _errs(_probe()) == []
    assert _errs(_probe(holder={"id": "OMP40", "profile_mm": [[20.0, 50.0], [20.0, 100.0]]})) == []


def test_probe_requires_ball_and_length():
    for k in ("diameter_mm", "stickout_mm"):
        t = _probe()
        del t[k]
        assert _errs(t), k


def test_probe_rejects_cutting_and_insert():
    assert _errs(_probe(cutting=[{"iso_group": "P"}]))
    assert _errs(_probe(insert={"iso": "CNMG120408"}))

"""ADR-0251：刀具库加刀具寿命 life 的 schema 测试（只测 schema，不测实现）。"""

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
SRC = {"kind": "example", "ref": "测试用虚构刀具"}


def _errs(tool: dict) -> list:
    return list(TOOL.iter_errors({"format": "cam-tool/1", "name": "t", "example": True, "tools": [tool]}))


def _mill(**kw) -> dict:
    return {"id": "EM10", "number": 1, "kind": "flat_endmill", "diameter_mm": 10.0, "flutes": 4, "source": SRC, **kw}


def test_life_valid():
    assert _errs(_mill(life=[{"limit_min": 60.0}])) == []
    assert _errs(_mill(life=[{"limit_count": 200}])) == []
    assert _errs(_mill(life=[{"iso_group": "P", "limit_min": 45.0, "warn_min": 40.0, "vc_m_min": 180.0},
                             {"iso_group": "M", "limit_count": 50, "warn_count": 45, "note": "企业经验"}])) == []


def test_life_needs_a_limit():
    assert _errs(_mill(life=[{"iso_group": "P"}]))
    assert _errs(_mill(life=[{"warn_min": 10.0}]))
    assert _errs(_mill(life=[]))


def test_life_warn_needs_matching_limit():
    assert _errs(_mill(life=[{"limit_count": 100, "warn_min": 10.0}]))
    assert _errs(_mill(life=[{"limit_min": 30.0, "warn_count": 10}]))


def test_life_rejects_bad_values():
    assert _errs(_mill(life=[{"limit_min": 0}]))
    assert _errs(_mill(life=[{"limit_count": 0}]))
    assert _errs(_mill(life=[{"limit_count": 2.5}]))
    assert _errs(_mill(life=[{"limit_min": 30.0, "iso_group": "X"}]))
    assert _errs(_mill(life=[{"limit_min": 30.0, "vb_mm": 0.3}]))


def test_probe_rejects_life():
    probe = {"id": "PR6", "number": 20, "kind": "probe", "diameter_mm": 6.0, "stickout_mm": 100.0, "source": SRC}
    assert _errs(probe) == []
    assert _errs({**probe, "life": [{"limit_min": 60.0}]})

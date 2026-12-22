"""ADR-0260 S9：M8 小规格砖——目录件录入（02040、02390、04088、04090）与自研小孔距过渡板。不联网、不对 PDF 做文字抽取。"""
import json
import math
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import connect as K
from engine.fixture import family as F
from engine.result import FAIL, PASS
from ingest import norelem_cat2022, norelem_gooseneck, norelem_supports
from tests.test_schema import _validator

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"
PRE = "fixture_element.norelem-normelemente-gmbh-co-kg."


def lib(m):
    return json.loads((LIB / f"{PRE}{m}.json").read_text(encoding="utf-8"))


def port(c, pid):
    return next(p for p in c["ports"] if p["id"] == pid)


BASE = lib("01126-21240060")


def test_files_match_ingest():
    want = {"02040-1081", "02040-1101", "04088-08005", "04088-08010", "04090-08", "04090-208",
            *(f"02390-080{h}" for h in (16, 20, 25, 32, 40, 50))}
    got = {c["model"]: c for m in (norelem_cat2022, norelem_supports, norelem_gooseneck) for c in m.build()
           if port(c, "mount")["spec"].get("thread", {}).get("value") == "M8"}
    assert set(got) == want
    for m, c in got.items():
        assert lib(m) == json.loads(json.dumps(c))


def test_catalogue_values():
    assert [lib(m)["params"]["height_mm"]["nominal"] for m in ("02040-1081", "02040-1101")] == [8.0, 10.0]
    p = lib("02390-08025")
    assert p["params"]["contact_diameter_mm"]["value"] == 25.0 and port(p, "mount")["frame"]["origin_mm"] == [3.5, 0.0, 0.0]
    a, b = lib("04088-08005")["params"], lib("04090-08")["params"]
    assert a["clamp_reach_mm"]["value"] == 44.0 and a["width_mm"]["value"] == 20.0 and a["clamping_force_n"]["value"] == 8770.0
    assert b["clamp_reach_mm"]["value"] == 37.5 and "clamping_force_n" not in b       # 04090 表里的 F 没说是什么力
    assert "clamp_height_range_mm" not in a


@pytest.mark.parametrize("size,L,W,n", [(0, 150, 100, (6, 4)), (1, 200, 150, (8, 6))])
def test_adapter_plate(size, L, W, n):
    c = F.adapter_plate(BASE, size).comp
    _validator("component.schema.json").validate(c)
    pl, base = A.plate_info(c), A.plate_info(BASE)
    assert (pl.L, pl.W, pl.H, pl.px, pl.py, (pl.nx, pl.ny)) == (L, W, 25.0, 25.0, 25.0, n)
    # 装板螺钉两两相距都是底板孔距的整数倍，且落在四个 M8 孔正中间，沉孔不碰 M8 孔
    m = port(c, "mount")
    o = m["frame"]["origin_mm"]
    ps = [(o[0] + x, o[1] + y) for x, y in m["spec"]["positions_mm"]]
    grid = [(pl.x0 + i * 25, pl.y0 + j * 25) for i in range(pl.nx) for j in range(pl.ny)]
    for x, y in ps:
        assert (x - ps[0][0]) % base.px == 0 and (y - ps[0][1]) % base.py == 0
        near = sorted(math.dist((x, y), g) for g in grid)[:4]
        assert near == pytest.approx([25 / math.sqrt(2)] * 4) and near[0] - 10 - 4 > 3.6
        assert L / 2 - abs(x) >= 24 - 1e-9 and W / 2 - abs(y) >= 24 - 1e-9          # 离边不小于 2d
    assert all(L / 2 - abs(x) >= 12.5 - 1e-9 and W / 2 - abs(y) >= 12.5 - 1e-9 for x, y in grid)
    assert K.check(port(BASE, "grid_top"), m).status == PASS


def test_small_elements_fit_the_adapter_not_the_base():
    top = port(F.adapter_plate(BASE, 0).comp, "grid_top")
    for m in ("02040-1081", "02390-08025", "04088-08005"):
        mount = port(lib(m), "mount")
        assert K.check(top, mount).status == PASS
        assert K.check(port(BASE, "grid_top"), mount).status == FAIL


def test_adapter_only_for_m12_50():
    assert F.adapter_plate(lib("01126-21640060"), 0).comp is None
    assert F.adapter_plate(BASE, 2).comp is None


def test_small_strap_on_adapter():
    c = F.adapter_plate(BASE, 0).comp
    pads = [lib(m) for m in ("02040-1081", "02040-1101", "02040-110")]
    s = F.clamp_strap(20.0, 20.0, c, pads)
    assert s.comp is not None, s.why
    big = F.clamp_strap(20.0, 20.0, BASE, pads)
    assert s.comp["params"]["thread"]["value"] == "M8" and s.pad.endswith("02040-1101") and big.pad.endswith("02040-110")
    assert s.comp["params"]["width_mm"]["value"] < big.comp["params"]["width_mm"]["value"]
    assert A.elem_info(s.comp) is not None

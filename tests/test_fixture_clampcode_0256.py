"""ADR-0256 T2：装夹码和分族（engine/fixture/clampcode）。只读仓库里的零件几何（examples/fixtures/m1、examples/fixtures/parts），
不要 OpenCascade。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from engine.fixture import clampcode as C
from engine.fixture import realpart as R
from engine.fixture import topology as T

ROOT = Path(__file__).resolve().parents[1]
INDEX = json.loads((ROOT / "examples/fixtures/parts/index.json").read_text(encoding="utf-8"))
RAW = ROOT / "data" / "raw"


def _g(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


HOUSINGS = {"l": "examples/fixtures/m1/wqls_l_geometry.json", "u": "examples/fixtures/m1/wqls_u_geometry.json"}


@pytest.mark.parametrize("part", INDEX["parts"], ids=lambda p: p["id"])
def test_shape_class_matches_what_the_picture_shows(part):
    """每个零件判出的大类与看三维图的一致（看图的结论写在 index.json，待人确认）；五类都不像的只要求判得出"""
    c = C.code(_g(part["geometry"]))
    if part["eyeball_class"] is None:
        assert c["shape_class"] in {x["id"] for x in C.table()["shape_classes"]}
    else:
        assert c["shape_class"] == part["eyeball_class"], c["why"]


def test_index_sources_are_registered_and_geometry_fingerprints_match():
    from kb.sources import SourceRegistry
    reg = SourceRegistry.load()
    for p in INDEX["parts"]:
        assert reg.sources[p["source"]].approved, p["id"]
        assert _g(p["geometry"])["step_sha256"] == p["step_sha256"], p["id"]


def test_both_housings_are_one_box_family_and_prefer_one_plane_two_pins():
    a, b = (C.code(_g(HOUSINGS[w])) for w in "lu")
    assert a["shape_class"] == b["shape_class"] == "box"
    assert a["family"] == b["family"]
    assert a["preferred"] == b["preferred"] == "plane+2holes"
    assert [e["kinds"] for e in a["skeleton"]["elements"] if e["role"] == "locate"] == [["locating_pin_round"], ["locating_pin_diamond"]]


def test_round_and_bar_parts_get_their_own_locating_mode():
    want = {"wq_sh301b": ("shaft", "v-block"), "wq_lowershaft": ("shaft", "v-block"),
            "wq_gr302": ("disc", "hole+face"), "wq_gr203": ("disc", "hole+face"),
            "wq_takeuplever": ("fork", "plane+2holes")}
    for p in INDEX["parts"]:
        if p["id"] in want:
            c = C.code(_g(p["geometry"]))
            assert (c["shape_class"], c["preferred"]) == want[p["id"]], p["id"]


def test_tilted_part_uses_the_oriented_box():
    """挑线连杆在模型里斜放：轴对齐的外包长宽比只有 1.29，按有向外包是 4.28，才判得出“叉架”"""
    g = _g(next(p["geometry"] for p in INDEX["parts"] if p["id"] == "wq_takeuplink"))
    lo, hi = g["bbox_mm"]
    ext = sorted((h - lo_ for lo_, h in zip(lo, hi)), reverse=True)
    assert ext[0] / ext[1] < 1.5
    m = C.measures(g, T.recognize(g))
    assert m["lm"] > C.table()["params"]["fork_lm"]["value"]


def test_code_fields_and_family_grouping():
    res = {k: C.code(_g(v)) for k, v in HOUSINGS.items()}
    res |= {p["id"]: C.code(_g(p["geometry"])) for p in INDEX["parts"][:4]}
    fam = C.families(res)
    assert sorted(n for v in fam.values() for n in v) == sorted(res)
    assert any(set(v) == {"l", "u"} for v in fam.values())
    c = res["l"]
    assert c["family"].startswith("box-") and c["size_bin"] == "≤1000" and c["opposite_pairs"] >= 2
    assert "箱体" in c["text"] and c["why"]
    assert C.same_family_rank(res["l"], res["u"]) == 0


def test_lower_housing_pin_candidate_still_the_process_holes():
    g = _g(HOUSINGS["l"])
    rec = T.recognize(g)
    best = next(c for c in rec["clamp_candidates"] if c["kind"] == "plane+2holes")
    mf = [R.ModelFace.from_dict(f) for f in g["faces"]]
    req = _g("examples/partreq/wqls_hsg_l.json")
    proc, _ = R.feature_faces(next(f for f in req["features"] if f["id"] == "proc"), mf)
    feats = {f["id"]: f for f in rec["features"]}
    assert {i for h in best["holes"] for i in feats[h]["faces"]} >= set(proc)


def test_hole_and_face_candidate_on_a_gear():
    g = _g(next(p["geometry"] for p in INDEX["parts"] if p["id"] == "wq_gr302"))
    rec = T.recognize(g)
    hf = [c for c in rec["clamp_candidates"] if c["kind"] == "hole+face"]
    assert hf and hf[0]["through"] is True                                       # 通孔排前（齿轮腹板的环形凹槽认成大盲孔，不能套心轴）
    assert hf[0]["diameter_mm"] == max(c["diameter_mm"] for c in hf if c["through"])


def test_missing_oriented_box_is_refused():
    g = _g(HOUSINGS["l"])
    g.pop("obb")
    with pytest.raises(ValueError, match="obb"):
        C.code(g)


@pytest.mark.skipif(not (RAW / "nist" / "NIST-PMI-STEP-Files.zip").exists(), reason="NIST 原件不入 git（data/raw/nist/）")
def test_nist_zip_fingerprint_matches_the_registry():
    import yaml
    reg = yaml.safe_load((ROOT / "data" / "sources.yaml").read_text(encoding="utf-8"))
    src = next(s for s in reg["sources"] if s["id"] == "nist-mbe-pmi")
    doc = next(d for d in src["documents"] if d["id"] == "src-nist-pmi-step-files")
    assert hashlib.sha256((RAW / "nist" / "NIST-PMI-STEP-Files.zip").read_bytes()).hexdigest() == doc["sha256"]


def _box_part(L, M, S, hole_axis=None):
    """合成的长方块几何（只有判大类用到的字段）：六个平面，可选一个沿某轴的孔"""
    faces = []
    for n, a in (((1, 0, 0), M * S), ((-1, 0, 0), M * S), ((0, 1, 0), L * S), ((0, -1, 0), L * S), ((0, 0, 1), L * M), ((0, 0, -1), L * M)):
        faces.append({"surface": "plane", "normal": list(n), "area_mm2": a})
    feats = []
    if hole_axis:
        feats.append({"id": "hole1", "kind": "hole", "axis_dir": list(hole_axis), "axis_point": [0, 0, 0], "diameters_mm": [8.0],
                      "lengths_mm": [S], "length_mm": S, "faces": []})
    g = {"obb": {"center": [0, 0, 0], "size_mm": [L, M, S], "axes": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]},
         "faces": faces, "volume_mm3": L * M * S * 0.95}
    rec = {"features": feats, "clamp_candidates": []}
    return g, rec


def test_square_plate_or_cube_with_a_hole_is_not_a_disc():
    """审查发现：L≈M 时带一个孔的方板、方块原来会判成盘套"""
    g, rec = _box_part(100, 100, 10, (0, 0, 1))
    assert C.shape_class(g, rec)[0] == "plate"
    g, rec = _box_part(100, 98, 95, (0, 0, 1))
    assert C.shape_class(g, rec)[0] == "block"


def test_no_preferred_mode_gives_no_skeleton_and_is_not_same_family():
    g, rec = _box_part(100, 60, 40)
    c = C.code(g, rec)
    assert c["preferred"] is None and c["skeleton"] is None and "一种都没认出来" in c["why"][-1]
    assert C.same_family_rank(c, dict(c)) == 1

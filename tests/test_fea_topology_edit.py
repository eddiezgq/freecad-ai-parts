"""光滑曲面实体加厚、减薄（细则-F22 PR 4，ADR-0362）：动多少就是多少，别处不动，改过就撤下强度结论"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("gmsh")

from analysis.fea import trust
from analysis.fea.topology import edit, model, skin, smooth
from analysis.fea.topology import study as TS

BOX = [-14.0, -14.0, -14.0, 14.0, 14.0, 14.0]


def _field(fn, half=20.0, h=1.0):
    n = round(2 * half / h)
    base = np.full(3, -half + h / 2)
    x = np.stack(np.meshgrid(*[base[k] + h * np.arange(n) for k in range(3)], indexing="ij"), -1)
    return smooth.Field(np.clip(0.5 + fn(x) / (4 * h), 0, 1), base, np.full(3, h), 0.5)


def _slab(x):
    """8 mm 厚的圆角板"""
    q = np.abs(x) - np.array([12, 12, 4.0]) + 3
    return 3 - np.linalg.norm(np.maximum(q, 0), axis=-1) - np.minimum(q.max(-1), 0)


def _ball(x):
    return 10 - np.linalg.norm(x, axis=-1)


def _top(f, x, y, near):
    """(x, y) 处表面的高度，取离 near 最近的"""
    z = np.linspace(near - 3, near + 3, 6001)
    v = f.value(np.c_[np.full_like(z, x), np.full_like(z, y), z]) - f.iso
    k = np.flatnonzero(np.diff(np.sign(v)))
    return z[k[np.argmin(np.abs(z[k] - near))]]


@pytest.mark.parametrize("fn,top", [(_slab, 4.0), (_ball, 10.0)], ids=["板", "球"])
@pytest.mark.parametrize("mm", [2.0, 1.0, -1.5])
def test_moves_by_the_asked_amount(fn, top, mm):
    f = _field(fn)
    g, seen = edit.apply(f, BOX, [{"at_mm": [0.0, 0.0, top], "amount_mm": mm, "radius_mm": 8.0}], 8.0)
    assert np.allclose(seen[0]["normal"], [0, 0, 1], atol=0.02)
    assert _top(g, 0, 0, top + mm) - top == pytest.approx(mm, abs=0.05)
    assert _top(g, 0, 0, -top) == pytest.approx(-top, abs=0.02)      # 薄壁的背面不动：不然加厚 2 实际厚了 4
    if fn is _slab:
        assert _top(g, 8.3, 0, top) == pytest.approx(top, abs=0.05)  # 范围以外不动


def test_changes_add_up_in_order():
    f = _field(_slab)
    e = {"at_mm": [0.0, 0.0, 4.0], "amount_mm": 1.0, "radius_mm": 8.0}
    g, _ = edit.apply(f, BOX, [e, {**e, "at_mm": [0.0, 0.0, 5.0]}], 8.0)
    assert _top(g, 0, 0, 6) == pytest.approx(6, abs=0.1)


def test_kept_region_is_not_thinned():
    """保留区是 x < 0 的那些格子：一直到它的边上都不许变薄"""
    f = _field(_slab)
    keep = np.zeros((40, 40, 40), bool)
    keep[:20] = True
    held = edit.keeper({"keep": keep, "size": [1, 1, 1], "origin": [-20, -20, -20]})
    assert held(np.array([[-0.01, 0, 4], [-9, 0, 0], [2.1, 0, 4]])) == pytest.approx([1, 1, 0], abs=0.02)
    g, _ = edit.apply(f, BOX, [{"at_mm": [1.0, 0.0, 4.0], "amount_mm": -2.0, "radius_mm": 8.0}], 8.0, held)
    assert all(_top(g, x, 0, 4) == pytest.approx(4, abs=0.05) for x in (-0.5, -2, -5)) and _top(g, 3, 0, 2.2) < 2.8


@pytest.mark.parametrize("e,why", [({"at_mm": [0, 0, 13.0], "amount_mm": 2.0, "radius_mm": 8.0}, "第 1 处：点中的地方不是优化做出来的面"),
                                   ({"at_mm": [0, 0, 4.0], "amount_mm": 3.0, "radius_mm": 2.0}, "影响范围 2 mm 太小")])
def test_bad_picks_are_explained(e, why):
    with pytest.raises(edit.EditFailed, match=why):
        edit.apply(_field(_slab), BOX, [e], 8.0)


def test_measured_on_the_solid():
    p = np.array([[-5, -5, 6.0], [5, -5, 6], [0, 5, 6], [-5, -5, -4], [5, -5, -4], [0, 5, -4]], float)
    t = np.array([[0, 1, 2], [3, 5, 4]])
    n = np.array([0, 0, 1.0])
    assert edit.moved((p, t), np.array([0, 0, 4.0]), n, 2.0) == pytest.approx(2)
    assert edit.moved((p, t), np.array([0, 0, 4.0]), n, -8.0) == pytest.approx(-8)
    assert edit.moved((p, t), np.array([50, 0, 4.0]), n, 2.0) is None


@pytest.fixture
def part(tmp_path, monkeypatch):
    """不真的切格子、不真的算：只看结果怎么带"""
    monkeypatch.setattr(TS, "validate", lambda _s: None)
    monkeypatch.setattr(TS, "_inner", lambda _s: ({}, {"elastic_modulus_mpa": 70000.0}))
    monkeypatch.setattr(model, "build", lambda *_a: {"bbox": BOX, "size": [1, 1, 1], "origin": [-14, -14, -14], "keep": np.zeros((28, 28, 28), bool), "cases": [{"id": None}]})
    monkeypatch.setattr(smooth, "load", lambda _p: _field(_slab))
    z = [6.0]
    monkeypatch.setattr(skin, "build", lambda *_a: {"volume_mm3": 5000.0, "facets": 300, "solids": 1, "deviation_99_mm": .1, "deviation_max_mm": .2, "fold_max_deg": 0.0, "radius_min_mm": 2.0,
                                                    "surface": (np.array([[-9, -9, z[0]], [9, -9, z[0]], [0, 9, z[0]]]), np.array([[0, 1, 2]]))})
    monkeypatch.setattr(skin, "checks", lambda *_a: [trust.item("实体", trust.PASS, "一块"), trust.item("体积", trust.PASS, "—")])
    design = {"volume_ratio": 0.35, "volume_mm3": 4000.0, "mass_kg": 0.4, "strain_energy_nmm": {"all": 3.0}, "facet_step_path": "x", "step_path": "old",
              "cad": {"kind": "surface", "adopted": True}, "verify": {"vm_max_mpa": 10.0, "safety_factor": 26.0}, "verify_dir": "v", "softer_than_original": {"all": 1.5},
              "verify_items": [], "study": {}, "thinnest_mm": 9.0, "trust": {"items": [trust.item("黑白", trust.PASS, "—"), trust.item("复核", trust.PASS, "—")], "verdict": "pass"}}
    spec = {"study": {}, "min_size_mm": 8.0, "edits": [{"at_mm": [0.0, 0.0, 4.0], "amount_mm": 2.0, "radius_mm": 8.0}]}
    return spec, design, tmp_path, z


def test_strength_is_withdrawn_after_a_change(part):
    spec, design, out, _z = part
    d = edit.shape(spec, design, "ccx", out)
    assert not {"verify", "verify_dir", "softer_than_original", "verify_items", "study", "thinnest_mm"} & set(d)
    assert d["trust"]["verdict"] == "unknown" and d["trust"]["items"][-1]["text"] == "改过，还没有重新做有限元"
    assert d["mass_kg"] == pytest.approx(0.5) and d["edits"] == spec["edits"]
    assert next(i for i in d["trust"]["items"] if i["name"] == "改动")["verdict"] == "pass"


def test_change_cut_off_by_the_part_is_flagged(part):
    spec, design, out, z = part
    z[0] = 4.5                                                      # 零件外表面切掉了，只长了 0.5
    i = next(i for i in edit.shape(spec, design, "ccx", out)["trust"]["items"] if i["name"] == "改动")
    assert i["verdict"] == "unknown" and "实际动了 0.50 mm" in i["text"]


def test_strength_comes_back_after_recheck(part, monkeypatch):
    spec, design, out, _z = part
    d = edit.shape(spec, design, "ccx", out)
    asked = {}

    def again(_M, r, *_a, **k):
        asked.update(k, cases=r["cases"])
        return {"verify": {"safety_factor": 30.0}, "trust": {"items": [trust.item("复核", trust.PASS, "全过")], "verdict": "pass"}}
    monkeypatch.setattr(TS, "_recheck", again)
    got = edit.recheck(spec, d, {"strain_energy_nmm": {"all": 2.0}}, "ccx", out)
    assert got["trust"]["verdict"] == "pass" and got["verify"]["safety_factor"] == 30 and [i["name"] for i in got["trust"]["items"]].count("复核") == 1
    assert asked["deliver"] is False and asked["folder"] == "verify-35-edited"
    with pytest.raises(edit.EditFailed, match="改动变了"):
        edit.recheck({**spec, "edits": []}, d, {}, "ccx", out)


@pytest.mark.parametrize("cad", [{"kind": "sketch", "adopted": True}, {"kind": "surface", "adopted": False}, None])
def test_only_smooth_solids_can_be_changed_here(part, cad):
    spec, design, out, _z = part
    with pytest.raises(edit.EditFailed, match="只有光滑曲面的方案"):
        edit.shape(spec, {**design, "cad": cad}, "ccx", out)

"""拓扑优化的界面逻辑与报告（细则-F21 PR 3）：填的字怎么变成优化要求、结果怎么说、报告里那一节的数对得上。不开 FreeCAD"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

pytest.importorskip("gmsh")

from analysis.fea.geometry import _LOCK, _gmsh, faces
from freecad_addon.fc import fem_topo as G


@pytest.fixture(scope="module")
def study(tmp_path_factory):
    p = tmp_path_factory.mktemp("t") / "a.step"
    with _LOCK:
        g = _gmsh()
        g.clear()
        g.model.add("p")
        g.model.occ.addBox(0, 0, 0, 60, 20, 30)
        g.model.occ.synchronize()
        g.write(str(p))
        g.clear()
    f, _ = faces(str(p))
    end = lambda x: [q["id"] for q in f if abs(q["bbox"][0] - x) < 1e-3 and abs(q["bbox"][3] - x) < 1e-3]
    return {"format": "fea-study/1", "name": "beam", "bodies": [{"id": "b", "step_path": str(p), "material": "6061-T6"}], "supports": [{"type": "fixed", "body": "b", "faces": end(0)}],
            "loads": [{"type": "force", "body": "b", "faces": end(60), "vector_n": [0.0, 0.0, -500.0]}], "steps": [{"id": "s1", "type": "static"}]}


def test_what_is_typed_becomes_the_request(study):
    d = G.build(study, {"ratios": "50, 35 % 25", "min_size": "8", "depth": "5", "faces": [3, 1, 3], "making": "one+y", "symmetry": ["z"], "weights": ""})
    assert d["volume_ratios"] == [0.5, 0.35, 0.25] and d["min_size_mm"] == 8 and d["keep"] == {"faces": [1, 3], "depth_mm": 5}
    assert d["manufacturing"] == {"access": ["+y"], "symmetry": [{"normal": "z"}]} and d["source"] == "手工"
    plain = G.build(study, {"ratios": "35", "min_size": "8"})
    assert "manufacturing" not in plain and "keep" not in plain
    assert G.build(study, {"ratios": "35", "min_size": "8", "making": "eveny"})["manufacturing"] == {"uniform_along": "y"}


@pytest.mark.parametrize("change,why", [
    ({"ratios": ""}, "先填留下多少"), ({"ratios": "0.35"}, "百分数"), ({"ratios": "三成"}, "不是数"), ({"ratios": "60 50 40 30 20"}, "最多"),
    ({"min_size": ""}, "最小壁厚"), ({"min_size": "-2"}, "大于 0"), ({"depth": "0"}, "大于 0"), ({"weights": "cruise=1"}, "没有工况"),
])
def test_bad_input_is_explained(study, change, why):
    with pytest.raises(G.TopoError, match=why):
        G.build(study, {"ratios": "35", "min_size": "8", **change})


def test_unsupported_study_is_refused(study):
    s = copy.deepcopy(study)
    s["loads"].append({"type": "gravity", "body": "b", "acceleration_m_s2": [0, 0, -9.81]})
    with pytest.raises(G.TopoError, match="不能用于拓扑优化"):
        G.build(s, {"ratios": "35", "min_size": "8"})


def test_weights_and_plan():
    assert G.weights_of("a=1，b = 2.5", ["a", "b"]) == {"a": 1, "b": 2.5}
    with pytest.raises(G.TopoError, match="不小于 0"):
        G.weights_of("a=-1", ["a"])
    box = [0, 0, 0, 100, 40, 60]
    s = G.suggest_size(box)
    p = G.plan(box, s, 1)
    assert 20_000 < p["cells"] < 90_000 and p["minutes"] >= 1 and G.plan(box, s, 2)["minutes"] > p["minutes"]
    with pytest.raises(G.TopoError, match="加到约"):
        G.plan(box, 1.0, 1)


def _result(study, verdict="pass"):
    items = [{"name": "格子模型", "verdict": "pass", "text": "原零件用格子算的应变能与正式有限元差 -1.0 %（限 10 %）"},
             {"name": "最小壁厚", "verdict": verdict, "text": "最薄处约 5.0 mm（要求 8 mm，限 80 %）；原零件自己的薄壁、保留区不算", "fix": "把最小壁厚调大一些再算"}]
    d = {"volume_ratio": 0.35, "above_bound_ratio": 0.12, "step_path": "x.step", "mass_kg": 0.034, "thinnest_mm": 5.0, "softer_than_original": {"all": 2.5},
         "verify": {"vm_max_mpa": 20.0, "u_max_mm": 0.1, "safety_factor": 13.0}, "study": study, "trust": {"items": items, "verdict": verdict}}
    return {"status": "ok", "messages": [], "data": {"original": {"mass_kg": 0.0972}, "keep_ratio": 0.2, "keep_faces": [1, 2], "designs": [d]}, "limitations": ["不能改尺寸"]}


def test_safety_factor_is_withheld_unless_everything_passed(study):
    good, bad = _result(study), _result(study, "unknown")
    assert G.line(good["data"]["designs"][0])[G.HEAD.index("安全系数")] == "13.00" and G.line(bad["data"]["designs"][0])[G.HEAD.index("安全系数")] == "—"
    assert "减重 65 %" in G.summary(good)
    t = G.summary(bad)
    assert "未知" in t and "改法：把最小壁厚调大" in t and "减重" not in t
    assert G.usable(good) and not G.usable({"data": {"designs": [{"trust": {}}]}}) and not G.usable(None)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_says_where_the_part_came_from(study, tmp_path, lang):
    """报告多一节来历；每个数都记进出处账；算例对不上就不出"""
    from docx import Document

    import analysis
    from assist import fea_report as R

    s = {**study, "checks": {"convergence": False}, "mesh": {"size_mm": 8.0}}
    res = analysis.run("fea", s)
    if res["status"] != "ok":
        pytest.skip("要 CalculiX")
    r = _result(s)
    spec = G.build(study, {"ratios": "50, 35", "min_size": "8", "making": "twoy", "symmetry": ["z"]})
    got = R.build(s, res, tmp_path / "r.docx", lang=lang, topology={"spec": spec, "data": r["data"], "limitations": r["limitations"]})
    doc = Document(got["docx"])
    heads = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert any(("Origin: topology" if lang == "en" else "拓扑优化的来历") in h for h in heads), heads
    cells = [c.text for t in doc.tables for row in t.rows for c in row.cells]
    assert "0.35" in cells and "0.0972 / 0.034" in cells and "2.5" in cells and any("+y" in c and "-y" in c for c in cells)
    led = json.loads(Path(got["ledger"]).read_text(encoding="utf-8"))
    assert any(e["source"] == "topology" and e["pointer"] == "/data/original/mass_kg" for e in led["entries"])
    other = copy.deepcopy(r["data"])
    other["designs"][0]["study"] = {**s, "name": "别的"}
    with pytest.raises(ValueError, match="拓扑优化"):
        R.build(s, res, tmp_path / "q.docx", topology={"spec": spec, "data": other})

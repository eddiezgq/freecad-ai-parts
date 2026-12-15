"""ADR-0260 S3：面邻接矩阵的 WL 指纹、相似度、零件组与拓扑族。"""

from __future__ import annotations

import json
from pathlib import Path

from engine.fixture import matrices as M
from engine.fixture import partfamily as PF

ROOT = Path(__file__).resolve().parents[1]


def _box(extra_hole=False, area=1.0, order=None, flip=False):
    """长方体六个面；extra_hole：顶面打一个通孔（多一个圆柱面，与顶、底面凹接）"""
    faces = [{"surface": "plane", "area_mm2": area} for _ in range(6)]
    edges = [{"faces": [a, b], "kind": "convex"} for a in range(6) for b in range(a + 1, 6) if a // 2 != b // 2]
    if extra_hole:
        faces.append({"surface": "cylinder", "area_mm2": area})
        edges += [{"faces": [4, 6], "kind": "convex" if flip else "concave"},
                  {"faces": [5, 6], "kind": "convex" if flip else "concave"}]
    if order is not None:                              # 面重新编号：order[旧号] = 新号
        nf = [None] * len(faces)
        for old, new in enumerate(order):
            nf[new] = faces[old]
        faces = nf
        edges = [{**e, "faces": [order[e["faces"][0]], order[e["faces"][1]]]} for e in edges]
    return M.part_matrix({"faces": faces, "edges": edges})


def _code(cls, mode):
    return {"shape_class": cls, "preferred": mode}


def test_same_topology_is_identical_and_deterministic():
    a, b = PF.fingerprint(_box()), PF.fingerprint(_box())
    assert a == b and PF.similarity(a, b) == 1.0
    assert all(k.startswith(("r0:", "r1:", "r2:", "r3:")) for k in a)


def test_size_variant_and_renumbering_do_not_change_fingerprint():
    base = PF.fingerprint(_box(True))
    assert PF.similarity(base, PF.fingerprint(_box(True, area=37.5))) == 1.0
    assert PF.fingerprint(_box(True, order=[6, 5, 4, 3, 2, 1, 0])) == base


def test_edge_kind_matters():
    assert PF.similarity(PF.fingerprint(_box(True)), PF.fingerprint(_box(True, flip=True))) < 1.0


def test_similarity_splits_rounds_on_first_colon_only():
    a = {"r0:s:plane": 2, "r1:abc": 1}
    b = {"r0:s:plane": 4, "r1:abc": 2}
    assert PF.similarity(a, b) == 1.0
    assert PF.similarity(a, {"r0:s:cylinder": 2, "r1:abc": 1}) == 0.5


def test_a_hole_lowers_similarity():
    s = PF.similarity(PF.fingerprint(_box()), PF.fingerprint(_box(True)))
    assert 0.0 < s < 1.0


def test_families_need_same_clamp_key_and_close_topology():
    fp, fh = PF.fingerprint(_box()), PF.fingerprint(_box(True))
    parts = {"a": (_code("plate", "plane+2holes"), fp), "a2": (_code("plate", "plane+2holes"), fp),
             "b": (_code("box", "plane+2holes"), fp),                  # 拓扑一样、大类不同：不同族
             "c": (_code("plate", "plane+2holes"), fh)}                # 同键、拓扑不同：单独一族
    fams = PF.families(parts)
    members = sorted(f["members"] for f in fams)
    assert members == [["a", "a2"], ["b"], ["c"]]
    assert all(f["min_link"] is None and f["min_pair"] is None for f in fams if len(f["members"]) == 1)
    assert next(f for f in fams if f["members"] == ["a", "a2"])["min_link"] == 1.0
    groups = PF.groups({k: v[0] for k, v in parts.items()})
    assert [g["members"] for g in groups] == [["b"], ["a", "a2", "c"]]


def test_nearest_prefers_clamp_key_then_topology():
    fp, fh = PF.fingerprint(_box()), PF.fingerprint(_box(True))
    parts = {"x": (_code("plate", "plane+2holes"), fp), "same_key": (_code("plate", "plane+2holes"), fh),
             "same_topo": (_code("box", "plane+2holes"), fp)}
    assert [r[0] for r in PF.nearest("x", parts)] == ["same_key", "same_topo"]


def test_corpus_output_is_consistent():
    d = json.loads((ROOT / "examples/fixtures/auto/part_families.json").read_text(encoding="utf-8"))
    names = d["names"]
    assert len(names) == 20 and len(d["similarity"]) == 20
    assert len(d["groups"]) == 8 and len(d["families"]) == 20
    assert all(d["similarity"][i][j] == d["similarity"][j][i] for i in range(20) for j in range(20))
    assert d["topology_nn_vs_eyeball"]["of"] == sum(1 for p in d["parts"] if p["eyeball_class"])
    assert all(d["similarity"][i][i] == 1.0 for i in range(20))
    assert sorted(m for f in d["families"] for m in f["members"]) == sorted(names)
    assert sorted(m for g in d["groups"] for m in g["members"]) == sorted(names)
    near = {p["part"]: p["nearest"][0][0] for p in d["parts"]}
    assert near["wq_gr302"] == "wq_gr203" and near["nist_ctc_02"] == "nist_ctc_05"


def test_chain_link_reports_lower_min_pair():
    """A–B、B–C 都连上、A–C 不够：同一族，min_link ≥ 门槛、min_pair 低于门槛"""
    a, b, c = {"r0:x": 1}, {"r0:x": 1, "r0:y": 1}, {"r0:y": 1}
    key = _code("plate", "plane+2holes")
    fams = PF.families({"A": (key, a), "B": (key, b), "C": (key, c)}, link=0.7)
    assert [f["members"] for f in fams] == [["A", "B", "C"]]
    assert fams[0]["min_link"] >= 0.7 > fams[0]["min_pair"]


def test_nearest_ties_by_name_and_k():
    fp = PF.fingerprint(_box())
    key = _code("plate", "plane+2holes")
    parts = {n: (key, fp) for n in ("x", "c", "a", "b")}
    assert [r[0] for r in PF.nearest("x", parts, k=2)] == ["a", "b"]

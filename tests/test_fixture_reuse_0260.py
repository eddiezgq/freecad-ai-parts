"""ADR-0260 S15：旧方案存成记录，新零件找最像的来改——归并面、配面、搬位置、检索、记录格式。"""
import copy
import json
import math
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import clampcode as C
from engine.fixture import partfamily as PF
from engine.fixture import realpart as R
from engine.fixture import reuse as RU
from tests.test_schema import _validator

ROOT = Path(__file__).resolve().parents[1]
VAR = ROOT / "examples/fixtures/variants"
INDEX = json.loads((VAR / "index.json").read_text(encoding="utf-8"))
DONE = [x for x in INDEX if x["ok"]]
LIVE = sorted((ROOT / "examples/fixtures/schemes").glob("*.json"))
STORE = sorted((ROOT / "tests/fixtures/schemes_before_s23").glob("*.json"))      # 查找、改方案的机制用 S23 以前的库测：正式库里会压坏的方案不再当样板


def _geo(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def recs():
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in STORE}


def test_records_follow_the_schema():
    recs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in LIVE}
    v = _validator("fixture-scheme-record.schema.json")
    new = {k: r for k, r in recs.items() if r["source"]["result"].startswith("examples/fixtures/intake/")}   # 送件进来的（S17）：库会长，语料 20 份不许少
    old = [r for k, r in recs.items() if k not in new]
    assert len(old) == 20 and sum(r["result"]["assembled"] for r in old) >= 13
    for k, r in new.items():
        rec = json.loads((ROOT / "examples/fixtures/intake" / k / "intake.json").read_text(encoding="utf-8"))
        assert rec["part"]["step_sha256"] == r["source"]["step_sha256"] and "given" not in rec, k
        assert (rec["verdict"] == "passed") == (r.get("trust") == {"level": "illustrative"}) and rec.get("scheme", k) == k
    for k, r in recs.items():
        assert not [e.message for e in v.iter_errors(r)], k


def test_variants_say_they_are_not_products():
    assert len(DONE) == 19 and len(INDEX) == 21
    assert all("不是真实产品" in _geo(x["geometry"])["note"] and x["from"] in _geo(x["geometry"])["note"] for x in DONE)
    assert all(x["how"] for x in INDEX if not x["ok"])               # 做不了的写了原因


def test_split_faces_do_not_change_the_fingerprint():
    """FTC-09 原件每个孔是两块半圆柱（158 面），拉长件重建后并成一块（125 面）：没归并时只像 0.33，归并后同一个指纹"""
    old, new = _geo("examples/fixtures/parts/nist_ftc_09_geometry.json"), _geo("examples/fixtures/variants/nist_ftc_09-long_geometry.json")
    assert (len(old["faces"]), len(new["faces"])) == (158, 125)
    assert RU.merged(old)[0].n == RU.merged(new)[0].n == 125
    assert PF.similarity(RU.fingerprint(old), RU.fingerprint(new)) == pytest.approx(1.0)


@pytest.mark.parametrize("x", DONE, ids=lambda x: x["id"])
def test_every_variant_finds_its_parent(x, recs):
    g = _geo(x["geometry"])
    hits = RU.rank(C.code(g), g, list(recs.values()))
    assert hits and hits[0].record["source"]["part"] == x["from"] and hits[0].similarity == pytest.approx(1.0, abs=1e-3)


def _block(lx, ly, lz, turn=lambda p: p):
    """长方体零件几何，带一个贴边的小凸台面区分左右；turn 换摆法"""
    def face(i, n, pts):
        c = [sum(p[k] for p in pts) / 4 for k in range(3)]
        a, b = pts[0], pts[2]
        dims = [abs(a[k] - b[k]) for k in range(3) if abs(n[k]) < .5]
        return {"index": i, "center": list(turn(c)), "area_mm2": dims[0] * dims[1], "surface": "plane", "normal": list(turn(n)), "point": list(turn(c)),
                "outline": [list(turn(p)) for p in pts], "holes": []}
    fs = [face(0, (0, 0, -1), [(0, 0, 0), (lx, 0, 0), (lx, ly, 0), (0, ly, 0)]), face(1, (0, 0, 1), [(0, 0, lz), (lx, 0, lz), (lx, ly, lz), (0, ly, lz)]),
          face(2, (-1, 0, 0), [(0, 0, 0), (0, ly, 0), (0, ly, lz), (0, 0, lz)]), face(3, (1, 0, 0), [(lx, 0, 0), (lx, ly, 0), (lx, ly, lz), (lx, 0, lz)]),
          face(4, (0, -1, 0), [(0, 0, 0), (lx, 0, 0), (lx, 0, lz), (0, 0, lz)]), face(5, (0, 1, 0), [(0, ly, 0), (lx, ly, 0), (lx, ly, lz), (0, ly, lz)])]
    ed = [{"faces": [a, b], "kind": "convex", "dihedral_deg": 90.0, "length_mm": 1.0, "mid": [0, 0, 0]} for a in range(6) for b in range(a + 1, 6) if a // 2 != b // 2]
    pts = [p for f in fs for p in f["outline"]]
    return {"faces": fs, "edges": ed, "bbox_mm": [[min(p[k] for p in pts) for k in range(3)], [max(p[k] for p in pts) for k in range(3)]]}


def test_carry_keeps_the_relative_position():
    """100 × 60 × 40 的块搬到 200 × 60 × 50：顶面上 (25, 15) → (50, 15)，高度落到新顶面"""
    old, new = _block(100, 60, 40), _block(200, 60, 50)
    m = RU.match_faces(old, new, [0, 1, 2, 4])
    assert m.rotation == ((1, 0, 0), (0, 1, 0), (0, 0, 1)) and m.faces == {0: 0, 1: 1, 2: 2, 4: 4} and not m.lost
    assert RU.carry(old["faces"][1], new["faces"][1], m.rotation, (25, 15, 40)) == pytest.approx([50, 15, 50])


def test_match_works_when_the_part_is_modelled_lying_down():
    """同一个块换个坐标系建模（x→y→z→x）：面照样配得上，点跟着转"""
    old, new = _block(100, 60, 40), _block(100, 60, 40, turn=lambda p: (p[2], p[0], p[1]))
    m = RU.match_faces(old, new, [0, 1, 2, 4])
    assert not m.lost and m.faces[1] in (0, 1)                        # 块上下对称，配到哪头都算对
    q = RU.carry(old["faces"][1], new["faces"][m.faces[1]], m.rotation, (25, 15, 40))
    f = new["faces"][m.faces[1]]
    assert abs(sum(n * (a - b) for n, a, b in zip(f["normal"], q, f["point"], strict=True))) < 1e-9
    assert sorted(round(min(q[k], new["bbox_mm"][1][k] - q[k]), 6) for k in (1, 2)) == [15, 25]


def test_lost_face_is_reported():
    """新零件上没有朝那个方向的面：配不上要写出来，不硬配"""
    old, new = _block(100, 60, 40), _block(100, 60, 40)
    new["faces"] = [f for f in new["faces"] if abs(f["normal"][2]) < .5]
    new["edges"] = []
    for f in old["faces"]:
        f["inner"] = None
    new["faces"] = [{**f, "surface": "other"} for f in new["faces"]]
    m = RU.match_faces(old, new, [1])
    assert m.lost == [1] and not m.faces


def test_positions_in_the_record_lie_on_their_faces(recs):
    """底板坐标换回零件坐标换对了：每个压紧点、支承点都在记的那个面的平面上，受力方向和面的外法向相反"""
    n = 0
    for r in recs.values():
        g = _geo(r["source"]["geometry"])
        for c in r["scheme"].get("contacts", []):
            if "face" not in c:                               # 销插在孔里；轴压在外圆上；盘压在圆角环的顶上；拉紧拧在螺孔里
                assert c["role"] == "locate" or c["name"].startswith("拉紧") or r["scheme"]["mode"] in ("v-block", "hole+face"), c
                continue
            f = g["faces"][c["face"]]
            assert abs(sum(a * (p - q) for a, p, q in zip(f["normal"], c["point_mm"], f["point"], strict=True))) < 0.06
            assert sum(a * b for a, b in zip(f["normal"], c["normal"], strict=True)) == pytest.approx(-1, abs=1e-6)
            n += c["role"] == "clamp"
    assert n >= 15


def test_rank_skips_other_classes_and_unassembled(recs):
    g = _geo("examples/fixtures/variants/nist_ftc_09-up_geometry.json")
    code, rs = C.code(g), list(recs.values())
    assert all(h.record["part"]["shape_class"] == code["shape_class"] for h in RU.rank(code, g, rs))
    assert [h.record["id"] for h in RU.rank(code, g, rs)] == ["nist_ftc_09", "nist_ftc_08"]          # 同为板、拼出来了的只有这两个
    assert [h.record["id"] for h in RU.rank(code, g, rs, skip=["nist_ftc_09"])] == ["nist_ftc_08"]
    bad = copy.deepcopy(recs["nist_ftc_09"])
    bad["result"] = {"assembled": False, "stuck": ["x"]}
    assert RU.rank(code, g, [bad]) == []
    bare = copy.deepcopy(recs["nist_ftc_09"])                         # 只有定位、没有压紧的也不当母件
    bare["scheme"]["contacts"] = [c for c in bare["scheme"]["contacts"] if c["role"] != "clamp"]
    assert RU.rank(code, g, [bare]) == []


def test_same_topology_crosses_the_class_border(recs):
    """FTC-06 拉长后最短边是中边的 0.344、实心，大类划成板；拓扑和原件一样，照样找到原件（块），定位方式照旧方案 3-2-1"""
    from engine.fixture import autoplan as AP
    from engine.fixture import topology as T
    g = _geo("examples/fixtures/variants/nist_ftc_06-long_geometry.json")
    rec = T.recognize(g)
    code = C.code(g, rec)
    assert code["shape_class"] == "plate" and recs["nist_ftc_06"]["part"]["shape_class"] == "block"
    h = RU.rank(code, g, list(recs.values()))[0]
    assert h.record["id"] == "nist_ftc_06" and "拓扑几乎一样" in h.why
    assert AP.build(g, rec, code, prefer_mode="3-2-1")["mode"] == "3-2-1" and AP.build(g, rec, code)["mode"] == "plane+2holes"


def test_near_split_follows_the_old_faces():
    faces = [type("F", (), {"id": f"F{i}"})() for i in (6, 8, 13)]
    job = R.Job(clamp_count=3, near=((8, (1.0, 2.0, 3.0), 25.0), (8, (5.0, 2.0, 3.0), 25.0), (13, (9.0, 2.0, 3.0), 25.0)))
    counts, near = R.near_split(job, faces, lambda p: (p[0] + 10, p[1], p[2]))
    assert counts == [0, 2, 1] and near == {"F8": ((11.0, 2.0, 25.0), (15.0, 2.0, 25.0)), "F13": ((19.0, 2.0, 25.0),)}


def test_near_circles_follow_the_pose():
    z = A.ClampZone("压紧 F1", ((0, 0), (10, 0), (10, 10)), 0.0, 1, 0.0, near=((10.0, 0.0, 25.0),))
    (x, y, r), = A._near_w(z, 90, (100.0, 50.0, 0.0))
    assert (x, y, r) == pytest.approx((100.0, 60.0, 25.0))
    assert A._near_w(A.ClampZone("a", ((0, 0),), 0.0, 1, 0.0), 0, (0, 0, 0)) == []


def test_same_parts_counts():
    from tools.fixture_m1 import reuse_plan as RP
    P = "fixture_element."
    rec = {"scheme": {"plate": {"id": "板1"}, "bom": {"板1": 1, P + "fap-design.csh-m12-a": 3, P + "n.02040-110": 3}}}
    run = {"assembly": {"plate": "板2", "bom": {"板2": 1, P + "fap-design.csh-m12-a": 1, P + "fap-design.csh-m12-b-z107.8-f2": 3, P + "n.02040-110": 3}}}
    assert RP.same_parts(rec, run) == {"plate_same": False, "plate_redrill": False, "same": 4, "resized": 2, "new": 1, "dropped": 0}


def test_bbox_counts_only_the_solid():
    """NIST 三件的 STEP 带实体以外的线，外包原来偏大：外包要和平面轮廓的范围一致"""
    for p in ("nist_ctc_01", "nist_ctc_03", "nist_ftc_06"):
        g = _geo(f"examples/fixtures/parts/{p}_geometry.json")
        pts = [q for f in g["faces"] for q in f.get("outline", [])]
        for k in range(3):
            assert math.isclose(min(q[k] for q in pts), g["bbox_mm"][0][k], abs_tol=0.01)
            assert math.isclose(max(q[k] for q in pts), g["bbox_mm"][1][k], abs_tol=0.01)


# ---------------------------------------------------------------- 改方案的次序（假的拼装，不跑搜索）
def _fake(monkeypatch, answer):
    """answer(plates, kw) → (块数, 标签, 倍数, 别的不通过几条, 辅助支承几个)；记下每次怎么调的"""
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import drilled as DR
    from tools.fixture_m1 import reuse_plan as RP
    from tools.fixture_m1 import small_bricks as SB
    calls = []

    def one(gpath, cfg, plates, comps, design, more, small, fixed=None, datums=None, mode=None):
        calls.append(({k: v for k, v in (fixed or {}).items()}, datums))
        n, lab, s, bad, aux = answer(plates, fixed or {})
        run = {"x": {"assembled": n > 0, "other_fails": bad, "label": lab, "s": s, "cover": 0.01, "clamps": n}, "aux": aux,
               "assembly": {"plate": plates[0]["id"], "bom": {plates[0]["id"]: 1}, "stuck": {}}}
        return {"runs": {"real": run}}
    monkeypatch.setattr(AU, "_one", one)
    monkeypatch.setattr(SB, "summary", lambda run, g: dict(run["x"]))
    monkeypatch.setattr(DR, "run_aux", lambda run: run["aux"])
    return RP, calls


def _adapt(RP, rec):
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    return RP.adapt("examples/fixtures/variants/nist_ftc_09-up_geometry.json", rec, AU.settings(), rp, rc)


def test_adapt_uses_the_old_datums_and_positions_first(monkeypatch, recs):
    RP, calls = _fake(monkeypatch, lambda p, kw: (4, "示意通过", 5.0, 0, 0))
    a = _adapt(RP, recs["nist_ftc_09"])
    (kw, datums), = calls
    assert a["ok"] and a["stage"] == "照旧位置" and kw["clamp_count"] == len(kw["near"]) == 4
    assert datums == [("L1", 0), ("L2", 1), ("L3", 26)]                 # 放大件面序号没变：就是旧方案的基准


def test_adapt_frees_positions_then_adds_clamps(monkeypatch, recs):
    RP, calls = _fake(monkeypatch, lambda p, kw: (kw["clamp_count"], "示意通过" if kw["clamp_count"] >= 6 else "示意不通过", 1.0 * kw["clamp_count"], 0, 0))
    a = _adapt(RP, recs["nist_ftc_09"])
    assert [t["stage"] for t in a["tries"]] == ["照旧位置", "照旧搭法", "加到 5 块压板", "加到 6 块压板"] and a["ok"]
    assert ["near" in kw for kw, _ in calls] == [True, False, False, False]


def test_adapt_removes_clamps_when_they_do_not_fit(monkeypatch, recs):
    RP, _ = _fake(monkeypatch, lambda p, kw: (2, "示意通过", 5.0, 0, 0) if kw["clamp_count"] == 2 else (0, "不通过", 0.0, 0, 0))
    a = _adapt(RP, recs["nist_ftc_09"])
    assert [t["stage"] for t in a["tries"]] == ["照旧位置", "照旧搭法", "照旧搭法，减到 2 块压板"] and a["ok"]


@pytest.mark.parametrize("bad", [(4, "示意通过", 5.0, 1, 0), (4, "示意通过", 5.0, 0, 2), (4, "示意不通过", 2.0, 0, 0), (0, "不通过", 0.0, 0, 0)])
def test_adapt_never_accepts_a_worse_verdict(monkeypatch, recs, bad):
    """别的项不通过、比旧方案多靠辅助支承、倍数不够、压板放不下：哪一档都不算改成"""
    RP, _ = _fake(monkeypatch, lambda p, kw: bad)
    a = _adapt(RP, recs["nist_ftc_09"])
    assert not a["ok"] and a["stage"] is None and not any(t["ok"] for t in a["tries"])


def test_datums_of_the_old_scheme_win_when_they_form_a_candidate():
    from engine.fixture import autoplan as AP
    from engine.fixture import topology as T
    g = _geo("examples/fixtures/parts/nist_ftc_09_geometry.json")
    rec = T.recognize(g)
    code, feats = C.code(g, rec), {f["id"]: f for f in rec["features"]}
    base = AP.build(g, rec, code)["candidate"]
    other = next(c for c in rec["clamp_candidates"] if c["kind"] == "plane+2holes" and c["plane"] == base["plane"] and set(c["holes"]) != set(base["holes"]))
    want = [("L1", feats[other["plane"]]["faces"][0]), *((f"L{k + 2}", feats[h]["faces"][0]) for k, h in enumerate(other["holes"][::-1]))]
    got = AP.build(g, rec, code, datums=want)
    assert got["candidate"]["holes"] == other["holes"][::-1] and any("照相似零件的旧方案" in w for w in got["why"])
    assert AP.build(g, rec, code, datums=[("L1", 10 ** 6), ("L2", 0), ("L3", 0)])["candidate"] == base          # 凑不成一组：照自动选的

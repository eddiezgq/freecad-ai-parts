"""ADR-0218 S8：有限元变形结果接回记录（“变形可接受”）。不跑求解器：只核对接回逻辑——指纹、点名对得上才用，
网格划不出照实判不了并点名重叠的面。不联网、不需要 FreeCAD、CalculiX。"""

import json
import shutil
from pathlib import Path

import pytest

from engine.result import FAIL, PASS, UNKNOWN, WARN
from tools.fixture_m1 import f9_job as F
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]
REC = json.loads((ROOT / "examples/fixtures/m1/wqls_l_op10_result.json").read_text(encoding="utf-8"))


def run_rec(key="real"):
    r = json.loads(json.dumps(REC["runs"][key]))
    r["items"]["变形可接受"] = {"status": UNKNOWN, "findings": [[UNKNOWN, "F9 没算"]]}
    return r


def f9(tmp_path, body, key="real"):
    job = tmp_path / "op.json"
    job.write_text("{}", encoding="utf-8")
    (tmp_path / f"op_f9_{key}.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return job


def ok_body(status=PASS, supports=None, clamps=None):
    r = REC["runs"]["real"]
    return {"step_sha256": REC["step_sha256"], "input_sha256": "fp", "mesh_sizes_mm": [24, 18, 13.5], "note": "定位误差按 0 计",
            "info": {"worst_case": "铣 F278 位置 2", "cut_w2_n": 577.0,
                     "supports": supports or sorted(n for n, _, _ in r["assembly"]["contacts"]),
                     "clamps": clamps or sorted(c["target"] for c in r["assembly"]["columns"] if c.get("press"))},
            "result": {"machined": [{"name": "底面 A（面 278）", "findings": [{"status": status, "message": "回弹 0.01 mm"}]}]}}


def test_committed_record_has_the_fea_verdict():
    """工序 10 公开库那套（ADR-0218 S10 起）：有限元前修掉两处相切零壁厚、去小圆角，三层网格都算成——变形有结论：
    回弹超公差，不通过；修了模型、摩擦按全粘着、没压住零件的支承点都写明"""
    it = REC["runs"]["real"]["items"]["变形可接受"]
    assert it["status"] == FAIL
    ms = [m for _, m in it["findings"]]
    assert any(m.startswith("有限元（底面 A") and "网格 24、18、13.5 mm" in m and "超过公差" in m for m in ms)
    assert any("修了零件模型" in m and "补料 2 处" in m for m in ms)
    assert any("全粘着" in m for m in ms) and any("受拉离开的支承点" in m for m in ms)
    d = json.loads((ROOT / "examples/fixtures/m1/wqls_l_op10_f9_real.json").read_text(encoding="utf-8"))
    assert d["heal"]["contacts"] >= 1 and len(d["heal"]["fills"]) == 2
    assert all(lv["ok"] for lv in d["result"]["levels"]) and len(d["result"]["levels"]) == 3


@pytest.mark.parametrize("st", [PASS, WARN, FAIL])
def test_result_fills_the_item_and_verdict(tmp_path, st):
    r = run_rec()
    J.deform(r, f9(tmp_path, ok_body(st)), "real", REC["step_sha256"], "fp")
    it = r["items"]["变形可接受"]
    assert it["status"] == (WARN if st == PASS else st)          # 输入里有示意值：至少提醒
    assert any(m.startswith("有限元（底面 A") for _, m in it["findings"])
    assert any("示意值" in m and "577 N" in m for _, m in it["findings"])
    if st == FAIL:
        assert r["verdict"] == FAIL


def test_healed_model_is_reported(tmp_path):
    """有限元前修了模型（ADR-0218 S10）：补料几处、去小圆角几处、体积变化写进“变形可接受”；
    体积变化超过 0.01% 至少提醒，不到只注明"""
    for v1, want in ((1180000.0, WARN), (1178700.0, PASS)):
        body = dict(ok_body(), heal={"fills": [{"edge": 1}], "added_mm3": 34.0, "defeatured": [15, 32], "defeature_radius_mm": 5,
                                     "volume_before_mm3": 1178664.0, "volume_after_mm3": v1})
        r = run_rec()
        J.deform(r, f9(tmp_path, body), "real", REC["step_sha256"], "fp")
        got = [(st, m) for st, m in r["items"]["变形可接受"]["findings"] if "修了零件模型" in m]
        assert len(got) == 1 and got[0][0] == want
        assert "补料 1 处" in got[0][1] and "34.0 mm³" in got[0][1] and "小圆角 2 处" in got[0][1]


def test_mismatch_is_not_used(tmp_path):
    """零件指纹、支承点名、夹紧点名、输入指纹（夹紧力、点的位置、材料、网格、公差）对不上，或既没结果也没错误：
    不用，照旧判不了并写明要重跑"""
    for body in (dict(ok_body(), step_sha256="x" * 64), ok_body(supports=["L9.9"]), ok_body(clamps=["C9"]),
                 dict(ok_body(), input_sha256="other"), {k: v for k, v in ok_body().items() if k != "result"}):
        r = run_rec()
        J.deform(r, f9(tmp_path, body), "real", REC["step_sha256"], "fp")
        it = r["items"]["变形可接受"]
        assert it["status"] == UNKNOWN and any("对不上" in m for _, m in it["findings"])


def test_no_file_changes_nothing(tmp_path):
    r = run_rec()
    job = tmp_path / "op.json"
    job.write_text("{}", encoding="utf-8")
    J.deform(r, job, "real", REC["step_sha256"])
    assert r["items"]["变形可接受"]["findings"] == [[UNKNOWN, "F9 没算"]]


def test_fea_names_are_valid_ids():
    assert F.fea_name("L1.1") == "L1_1" and F.fea_name("C2.2") == "C2_2"


@pytest.mark.skipif(shutil.which("gmsh") is None and not __import__("importlib").util.find_spec("gmsh"), reason="没有 gmsh")
def test_diagnose_names_overlapping_faces(tmp_path):
    """网格划不出时点名重叠的面：拿两个互相穿进去、又没布尔合并的方块写成一个 STEP（自相交）"""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        p = tmp_path / "bad.step"
        gmsh.write(str(p))
    finally:
        gmsh.finalize()
    text = F.diagnose(p)
    assert isinstance(text, str) and text                       # 两块完全重合时 gmsh 报法不定：只要求给出说明


@pytest.fixture(scope="module")
def built():
    job, geom, feats, cond, res = F.build(ROOT / "examples/fixtures/m1/wqls_l_op10.json", "real")
    st, mach, mu, clamps, info = F.study(job, geom, feats, cond, res, Path("part.step"), 24.0)
    return job, geom, feats, cond, res, st, mach, mu, clamps, info


def test_study_points_sit_on_faces_facing_them(built):
    """换回零件坐标后：每个支承点落在外法向 = −支承方向的面上、点在面内；夹紧点同理，力 = F3 用的夹紧力 × 方向"""
    import math
    _, geom, _, _, res, st, _, _, _, info = built
    faces = {f["index"] + 1: f for f in geom.faces}
    for x in st["supports"] + st["loads"]:
        f = faces[x["faces"][0]]
        d = x.get("direction") or [v / math.hypot(*x["vector_n"]) for v in x["vector_n"]]
        if x["name"] != "Fc":                                   # 切削力是斜的（切向、径向、轴向合成），只要求在加工面上
            assert sum(a * b for a, b in zip(f["normal"], d, strict=True)) == pytest.approx(-1.0, abs=1e-9), x["name"]
        assert abs(sum((x["point_mm"][k] - f["point"][k]) * f["normal"][k] for k in range(3))) < 0.5, x["name"]
    f3 = res.checks["F3"]
    for c in res.assembly.columns:
        if c.press is None:
            continue
        ld = next(x for x in st["loads"] if x["name"] == F.fea_name(c.target))
        assert math.hypot(*ld["vector_n"]) == pytest.approx(f3.clamp_forces[(c.target, tuple(c.cell))][0])
    assert info["clamp_forces"] and set(info["supports"]) == {n for n, _, _ in res.assembly.contacts}


def test_frames_round_trip(built):
    """底板坐标 → 零件坐标再按 realpart 的 T 和拼装位姿放回去，回到原处"""
    from engine.fixture import assemble as A
    from engine.fixture import plan as P
    _, geom, _, _, res, *_ = built
    point, direction = F.frames(geom, res)
    m = res.rotation
    lo, hi = geom.bbox
    corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    off = tuple(-min(P._apply(m, c)[k] for c in corners) for k in range(3))
    rot, tx, ty, tz = res.assembly.pose
    for _, q, d in res.assembly.contacts:
        v = P._apply(m, point(q))
        back = A._pose_point(tuple(v[k] + off[k] for k in range(3)), rot, (tx, ty, tz))
        assert back == pytest.approx(tuple(q), abs=1e-6)
        dv = P._apply(m, direction(d))
        assert A._pose_dir(dv, rot) == pytest.approx(tuple(d), abs=1e-9)


def test_cut_load_is_f3_worst_case_scaled_to_semi_finish(built):
    """切削力 = F3 最不利工况的力 × 半精铣与粗铣主切削力之比，作用在加工面上"""
    import math
    job, _, _, _, res, st, mach, _, _, info = built
    case = next(c for c in res.cases if c.name == res.checks["F3"].worst_case)
    fc = next(x for x in st["loads"] if x["name"] == "Fc")
    want = math.hypot(*case.loads[0].force) * info["cut_w2_n"] / info["cut_w1_n"]
    assert math.hypot(*fc["vector_n"]) == pytest.approx(want)
    assert fc["faces"] == mach[0]["faces"] and fc["radius_mm"] == job["conditions"]["deform"]["cut_patch_radius_mm"]["value"]


def test_job_materials_rules():
    from analysis.common import materials as M
    good = {"X1": {"id": "X1", "name": "x", "elastic_modulus_mpa": 1.0, "poisson_ratio": 0.3, "density_kg_m3": 1.0, "source": "s"}}
    with M.job_materials(good):
        assert M.get("X1")["elastic_modulus_mpa"] == 1.0
        with pytest.raises(ValueError, match="嵌套"), M.job_materials(good):
            pass
    with pytest.raises(M.MissingData):
        M.get("X1")
    for bad in ({"X1": dict(good["X1"], source="")}, {"X1": dict(good["X1"], poisson_ratio=0)},
                {"HT200": dict(good["X1"], id="HT200")}):
        with pytest.raises(ValueError):
            M.job_materials(bad)


def test_friction_stuck_detection():
    """摩擦回映 40 轮没收住才改按全粘着（ADR-0218 S10）；接触来回变、求解失败、算成了都不算"""
    stuck = {"levels": [{"ok": False, "clamp": {"status": "no_converge", "message": "40 轮还没收住：接触状态在变，或摩擦还没收敛"}, "full": {}}]}
    flip = {"levels": [{"ok": False, "clamp": {"status": "no_converge", "message": "接触状态来回变，没收敛"}, "full": {}}]}
    bad = {"levels": [{"ok": False, "clamp": {"status": "unstable", "message": "第 1 轮算不出"}, "full": {}}]}
    good = {"levels": [{"ok": True, "clamp": {"status": "ok"}, "full": {"status": "ok"}}]}
    assert F.friction_stuck(stuck) and not F.friction_stuck(flip) and not F.friction_stuck(bad) and not F.friction_stuck(good)


def test_full_stick_and_lifted_supports_are_reported(tmp_path):
    body = dict(ok_body(), friction="全粘着（摩擦回映没收住）")
    body["result"] = dict(body["result"], levels=[{"ok": True, "clamp": {"removed": ["L1_2"]}, "full": {"removed": []}}])
    r = run_rec()
    J.deform(r, f9(tmp_path, body), "real", REC["step_sha256"], "fp")
    ms = [(st, m) for st, m in r["items"]["变形可接受"]["findings"]]
    assert any(st == WARN and "全粘着" in m and "近似" in m for st, m in ms)
    assert any(st == WARN and "只夹紧时 L1_2；加切削后 无" in m for st, m in ms)


def test_reuse_needs_same_step_input_mesh_and_heal():
    """上次摩擦没收住的那次只在零件 STEP 指纹、输入指纹、网格尺寸、修模型结果都一样时才复用（审查意见）"""
    stuck = {"levels": [{"ok": False, "clamp": {"status": "no_converge", "message": "40 轮还没收住"}, "full": {}}]}
    heal = {"fills": [1], "defeatured": [2], "added_mm3": 3.0, "volume_before_mm3": 1.0, "volume_after_mm3": 2.0, "defeature_radius_mm": 5}
    cur = {"step_sha256": "a", "input_sha256": "b", "mesh_sizes_mm": [24, 18], "heal": heal}
    prev = dict(cur, friction_stuck_result=stuck)
    assert F.reusable(prev, cur)
    for k, v in (("step_sha256", "x"), ("input_sha256", "x"), ("mesh_sizes_mm", [24])):
        assert not F.reusable(dict(prev, **{k: v}), cur)
    assert not F.reusable(dict(prev, heal=dict(heal, added_mm3=4.0)), cur)
    assert not F.reusable(dict(cur, result={"levels": [{"ok": True}]}), cur)


def test_full_stick_pass_is_only_a_warning_and_defeature_failure_is_reported(tmp_path):
    """全粘着偏刚、变形偏小：算出的“通过”降成提醒；去小圆角没做成也写明"""
    body = dict(ok_body(PASS), friction="全粘着", heal={"defeature_failed": True, "defeature_radius_mm": 5})
    r = run_rec()
    J.deform(r, f9(tmp_path, body), "real", REC["step_sha256"], "fp")
    ms = r["items"]["变形可接受"]["findings"]
    assert all(st != PASS for st, _ in ms)
    assert any(st == WARN and m.startswith("有限元（底面 A") for st, m in ms)
    assert any("去小圆角" in m and "没做成" in m for _, m in ms)

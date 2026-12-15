"""ADR-0218 S11：一面两销夹具接零件有限元（tools/fixture_m1/f9_job.study_pins）。合成方块同 S9 的测试件；
算例结构不要求求解器，平衡两条要 CalculiX 与 gmsh。"""

from __future__ import annotations

import math
import shutil

import pytest

pytest.importorskip("OCP")

from engine.fixture import realpart as R
from tests.test_fixture_pins_0218 import (  # noqa: F401  (pytest 夹具)
    JOB,
    MILL,
    PULLS,
    go,
    lib,
    part,
)
from tools.fixture_m1 import f9_job as F

F_PULL = 5000.0


def deform(cut="铣端面", feature="t:end", tol=0.5):
    tag = lambda v: {"value": v, "tier": "测试", "source": "测试"}
    return {"conditions": {"deform": {
        "feature": tag(feature), "tol_mm": tag(tol), "cut": tag(cut), "elastic_modulus_mpa": tag(103000), "poisson_ratio": tag(0.26),
        "density_kg_m3": tag(7200), "contact_diameter_mm": tag(10), "friction": tag(0.16), "cut_patch_radius_mm": tag(3),
        "mesh_sizes_mm": tag([30])}}}


@pytest.fixture(scope="module")
def built(part, lib, tmp_path_factory):  # noqa: F811
    res = go(part, lib)
    assert res.assembly.status == "ok" and res.fea_pins
    g, feats = part
    step = tmp_path_factory.mktemp("f9p") / "block.step"
    st, machined, mu, clamps, info = F.study(deform(), g, feats, R.Conditions(cuts=(MILL,), pull_force=(F_PULL, "测试")), res, step, 30.0)
    return res, g, st, machined, mu, clamps, info


def test_pins_are_normal_springs_on_both_sides_without_friction(built):
    """每个销接触方向（圆柱销两个、菱形销一个）在孔壁正对的两点各一个只推不拉的法向弹簧：不设切向、不在摩擦表里"""
    _res, g, st, _machined, mu, _clamps, info = built
    pins = [s for s in st["supports"] if s["name"].startswith("pin")]
    assert len(pins) == 6
    for s in pins:
        assert s.get("compression_only", True) and "tangential_stiffness_n_per_mm" not in s and s["name"] not in mu
        f = g.faces[s["faces"][0] - 1]
        assert f["surface"] == "cylinder"
        a, u, r = f["axis_point"], f["axis_dir"], f["radius_mm"]
        w = [s["point_mm"][k] - a[k] for k in range(3)]
        t = sum(w[k] * u[k] for k in range(3))
        rad = [w[k] - t * u[k] for k in range(3)]
        assert math.sqrt(sum(x * x for x in rad)) == pytest.approx(r, abs=1e-6)              # 点在孔壁上
        assert [x / r for x in rad] == pytest.approx(s["direction"], abs=1e-9)                # 推向孔外（零件里）
    for k in range(0, 6, 2):
        a_, b_ = pins[k], pins[k + 1]
        assert a_["direction"] == pytest.approx([-x for x in b_["direction"]])               # 正对的两点、方向相反
    d1, d2 = pins[0]["direction"], pins[2]["direction"]
    assert abs(sum(d1[k] * d2[k] for k in range(3))) < 1e-9                                  # 圆柱销两个方向互相垂直
    assert pins[0]["faces"] == pins[2]["faces"] != pins[4]["faces"]                         # 圆柱销、菱形销在不同的孔
    assert len(info["pins"]) == 6


def test_pulls_are_patch_forces_in_tapped_holes(built):
    _res, g, st, _machined, _mu, clamps, info = built
    pulls = [x for x in st["loads"] if x["name"].startswith("pull_")]
    assert len(pulls) == 4 and clamps == {x["name"] for x in pulls}
    for x in pulls:
        f = g.faces[x["faces"][0] - 1]
        assert f["surface"] == "cylinder" and f["radius_mm"] == pytest.approx(4.25)
        assert x["vector_n"] == pytest.approx([0.0, 0.0, -F_PULL], abs=1e-6)      # 往主基准面拉（主基准是底面 z = 0）
        assert x["point_mm"][2] == pytest.approx(4.25, abs=1e-6)                   # 圆柱面起点（z 0）以里一个孔半径
    assert sorted((round(x["point_mm"][0]), round(x["point_mm"][1])) for x in pulls) == sorted(PULLS)
    sup = [s for s in st["supports"] if not s["name"].startswith("pin")]
    assert len(sup) == 4 and all(s["direction"] == pytest.approx([0, 0, 1]) for s in sup)
    assert not info["aux_not_in_fea"] and info["note"] == ""


def test_cut_case_is_the_worst_of_that_step(built):
    res, g, st, machined, _mu, _clamps, info = built
    f3 = res.checks["F3"]
    mine = {n: s for n, s in f3.per_case.items() if n.startswith("铣端面")}
    assert info["worst_case"] == min(mine, key=mine.get)
    cuts = [x for x in st["loads"] if x["name"].startswith("Fc")]
    case = next(c for c in res.cases if c.name == info["worst_case"])
    assert len(cuts) == sum(1 for x in case.loads if x.scaled) >= 1
    assert machined[0]["tol_mm"] == 0.5 and g.faces[machined[0]["faces"][0] - 1]["normal"] == pytest.approx([1, 0, 0])


def test_unknown_cut_or_missing_pull_force_is_refused(part, lib):  # noqa: F811
    res = go(part, lib)
    g, feats = part
    with pytest.raises(ValueError, match="工况里没有"):
        F.study(deform(cut="没有这个工步"), g, feats, R.Conditions(), res, "x.step", 30.0)
    res0 = go(part, lib, cond=R.Conditions(cuts=(MILL,)))
    with pytest.raises(ValueError, match="拉紧力没给|F3 没算"):
        F.study(deform(), g, feats, R.Conditions(), res0, "x.step", 30.0)


def test_aux_supports_stay_out_and_are_written_down(part, lib):  # noqa: F811
    from tests.test_fixture_pins_0218 import setup
    g, feats = part
    res = go(part, lib, s=setup(aux=[(150.0, 80.0, 60.0)]))
    assert res.fea_pins["aux"]
    st, _machined, _mu, _clamps, info = F.study(deform(), g, feats, R.Conditions(cuts=(MILL,)), res, "x.step", 30.0)
    assert info["aux_not_in_fea"] and "偏保守" in info["note"]
    assert not any("辅助" in s["name"] for s in st["supports"])


def _aux_deform(**extra):
    d = deform()
    tag = lambda v: {"value": v, "tier": "测试", "source": "测试"}
    d["conditions"]["deform"].update({k: tag(v) for k, v in extra.items()})
    return d


def test_aux_supports_enter_as_preloaded_compression_springs(part, lib):  # noqa: F811
    """ADR-0218 S16：给了刚度和推力，每个辅助支承一个点弹簧——带预载（拉紧时只有弹簧推力）、法向刚度、没有切向、只推不拉"""
    from tests.test_fixture_pins_0218 import setup
    g, feats = part
    res = go(part, lib, s=setup(aux=[(150.0, 80.0, 60.0)]))
    st, _machined, mu, _clamps, info = F.study(_aux_deform(aux_stiffness_n_per_mm=60000, aux_preload_n=10), g, feats,
                                               R.Conditions(cuts=(MILL,)), res, "x.step", 30.0)
    aux = [s for s in st["supports"] if s["name"].startswith("aux")]
    assert [s["name"] for s in aux] == ["aux1"]
    a = aux[0]
    assert a["preload_n"] == 10.0 and a["normal_stiffness_n_per_mm"] == 60000.0
    assert "tangential_stiffness_n_per_mm" not in a and a.get("compression_only", True)
    assert math.dist(a["point_mm"], F.frames(g, res)[0](res.fea_pins["aux"][0][1])) < 1e-6
    assert "aux1" not in mu                                       # 浮动支承只撑法向，不核摩擦
    assert info["aux"] == [["aux1", res.fea_pins["aux"][0][0]]] and "aux_not_in_fea" not in info
    assert "示意值" in info["note"]


def test_aux_supports_need_both_numbers(part, lib):  # noqa: F811
    from tests.test_fixture_pins_0218 import setup
    g, feats = part
    res = go(part, lib, s=setup(aux=[(150.0, 80.0, 60.0)]))
    st, *_rest, info = F.study(_aux_deform(aux_stiffness_n_per_mm=60000), g, feats, R.Conditions(cuts=(MILL,)), res, "x.step", 30.0)
    assert not any(s["name"].startswith("aux") for s in st["supports"])
    assert info["aux_not_in_fea"] and "aux_preload_n" in info["note"]


def test_aux_on_curved_face_uses_the_job_face_number(part, lib, monkeypatch):  # noqa: F811
    """点不在平面、圆柱面上（零件几何里曲面只有面心）：用作业 aux_faces 给的面号；没给就拒算"""
    from tests.test_fixture_pins_0218 import setup
    g, feats = part
    res = go(part, lib, s=setup(aux=[(150.0, 80.0, 60.0)]))

    at = F.frames(g, res)[0](res.fea_pins["aux"][0][1])
    face_of = F.face_of

    def nope(*_a, **_k):
        raise ValueError("测试：不在平面上")

    def face_of_but_aux(geom, p, outward):
        return nope() if math.dist(p, at) < 1e-9 else face_of(geom, p, outward)
    monkeypatch.setattr(F, "face_of", face_of_but_aux)
    monkeypatch.setattr(F, "near_face", nope)
    with pytest.raises(ValueError, match="aux_faces"):
        F.study(_aux_deform(aux_stiffness_n_per_mm=6e4, aux_preload_n=10), g, feats, R.Conditions(cuts=(MILL,)), res, "x.step", 30.0)
    st, *_ = F.study(_aux_deform(aux_stiffness_n_per_mm=6e4, aux_preload_n=10, aux_faces={"1": 7}), g, feats,
                     R.Conditions(cuts=(MILL,)), res, "x.step", 30.0)
    assert next(s for s in st["supports"] if s["name"] == "aux1")["faces"] == [8]


needs_fea = pytest.mark.skipif(shutil.which("ccx") is None, reason="要 CalculiX")


@needs_fea
def test_clamp_only_balances_on_supports_and_pins_carry_nothing(built, tmp_path):
    """只加拉紧力：主基准面支承的法向反力之和等于四个拉紧力之和；销几乎不受力"""
    pytest.importorskip("gmsh")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from analysis.fea import heal as H
    from tests.test_fixture_pins_0218 import PINS
    shape = BRepPrimAPI_MakeBox(300.0, 160.0, 60.0).Shape()
    for (x, y), r, h in [*((p, 5.0, 15.0) for p in PINS), *((p, 4.25, 20.0) for p in PULLS)]:
        shape = BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1.0), gp_Dir(0, 0, 1)), r, h + 1.0).Shape()).Shape()
    step = tmp_path / "block.step"
    H.save(shape, step)
    _res, _g, st, _machined, mu, clamps, _info = built
    st = {**st, "bodies": [{**st["bodies"][0], "step_path": str(step)}]}
    # gmsh 自带一份 OpenCascade，与 cadquery-ocp 同进程会段错误（S10）：有限元放子进程
    import json
    import subprocess
    import sys
    from pathlib import Path
    job = tmp_path / "in.json"
    job.write_text(json.dumps({"study": st, "mu": mu, "clamps": sorted(clamps), "mat": F.MAT}), encoding="utf-8")
    code = ("import json, sys\nfrom analysis.fea import fixture_contact as FC\nfrom analysis.common import materials\n"
            "a = json.load(open(sys.argv[1], encoding='utf-8'))\n"
            "m = {a['mat']: {'id': a['mat'], 'name': 'x', 'elastic_modulus_mpa': 103000.0, 'poisson_ratio': 0.26, 'density_kg_m3': 7200.0, 'source': 'x'}}\n"
            "with materials.job_materials(m):\n    r = FC.solve(a['study'], 'ccx', a['mu'], set(a['clamps']), only_loads=set(a['clamps']))\n"
            "pts = {n: t['normal_n'] for n, t in (r.get('points') or {}).items()}\n"
            "sys.stdout.write('\\n@@' + json.dumps({'status': r['status'], 'message': r.get('message'), 'points': pts}))\n")
    out = subprocess.run([sys.executable, "-c", code, str(job)], capture_output=True, text=True, timeout=1200, check=False,
                         cwd=Path(__file__).resolve().parents[1])
    assert "@@" in out.stdout, out.stderr[-800:]
    r = json.loads(out.stdout.rsplit("@@", 1)[1])
    assert r["status"] == "ok", r.get("message")
    sup = sum(v for n, v in r["points"].items() if not n.startswith("pin"))
    assert sup == pytest.approx(4 * F_PULL, rel=0.01)
    assert all(abs(v) <= 0.01 * 4 * F_PULL for n, v in r["points"].items() if n.startswith("pin"))


@needs_fea
def test_full_load_is_balanced_by_supports_pins_and_friction(built, tmp_path):
    """加上铣端面的切削力：主基准面支承（法向 + 摩擦）和销的反力合起来与拉紧力、切削力平衡（误差 ≤ 2%）；销分担了水平力"""
    pytest.importorskip("gmsh")
    import json
    import subprocess
    import sys
    from pathlib import Path

    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from analysis.fea import heal as H
    from tests.test_fixture_pins_0218 import PINS
    shape = BRepPrimAPI_MakeBox(300.0, 160.0, 60.0).Shape()
    for (x, y), r, h in [*((p, 5.0, 15.0) for p in PINS), *((p, 4.25, 20.0) for p in PULLS)]:
        shape = BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1.0), gp_Dir(0, 0, 1)), r, h + 1.0).Shape()).Shape()
    step = tmp_path / "block.step"
    H.save(shape, step)
    _res, _g, st, _machined, mu, clamps, _info = built
    st = {**st, "bodies": [{**st["bodies"][0], "step_path": str(step)}]}
    job = tmp_path / "in.json"
    job.write_text(json.dumps({"study": st, "mu": mu, "clamps": sorted(clamps), "mat": F.MAT}), encoding="utf-8")
    code = ("import json, sys\nimport numpy as np\nfrom analysis.fea import fixture_contact as FC\nfrom analysis.common import materials\n"
            "a = json.load(open(sys.argv[1], encoding='utf-8'))\n"
            "m = {a['mat']: {'id': a['mat'], 'name': 'x', 'elastic_modulus_mpa': 103000.0, 'poisson_ratio': 0.26, 'density_kg_m3': 7200.0, 'source': 'x'}}\n"
            "with materials.job_materials(m):\n    r = FC.solve(a['study'], 'ccx', a['mu'], set(a['clamps']))\n"
            "dirs = {s['name']: np.array(s['direction'], float) for s in a['study']['supports']}\n"
            "R = {n: (t['normal_n'] * dirs[n] + np.asarray(t['tangential_n'], float)).tolist() for n, t in (r.get('points') or {}).items()}\n"
            "sys.stdout.write('\\n@@' + json.dumps({'status': r['status'], 'message': r.get('message'), 'R': R}))\n")
    out = subprocess.run([sys.executable, "-c", code, str(job)], capture_output=True, text=True, timeout=1800, check=False,
                         cwd=Path(__file__).resolve().parents[1])
    assert "@@" in out.stdout, out.stderr[-800:]
    r = json.loads(out.stdout.rsplit("@@", 1)[1])
    assert r["status"] == "ok", r.get("message")
    applied = [sum(x["vector_n"][k] for x in st["loads"]) for k in range(3)]
    react = [sum(v[k] for v in r["R"].values()) for k in range(3)]
    scale = math.sqrt(sum(x * x for x in applied))
    assert all(abs(applied[k] + react[k]) <= 0.02 * scale for k in range(3)), (applied, react)
    pins_h = [sum(v[k] for n, v in r["R"].items() if n.startswith("pin")) for k in range(2)]
    assert math.hypot(*pins_h) > 0.05 * math.hypot(*applied[:2])            # 销分担了水平力


def test_degenerate_lp_from_upper_housing_does_not_cycle():
    """机壳上件工序 20 F3 里的一个退化 LP（98 个变量、7 个等式、右端多为 0）：舍入出的极小负右端项让比值为负，
    Bland 规则也循环到迭代上限；比值按 max(右端, 0) 算后两种实现都收住，最优值 0（HiGHS 同一题也是 0）"""
    import json
    from pathlib import Path

    from engine.workholding import lp
    d = json.loads((Path(__file__).parent / "data" / "lp_degenerate_cycle_0218.json").read_text(encoding="utf-8"))
    for f in (lp._maximize_np, lp._maximize_py):
        r = f(d["c"], d["a_eq"], d["b_eq"])
        assert r.status == "optimal" and abs(r.value) < 1e-6


def test_tapped_hole_with_mouth_chamfer_still_opens_on_the_plane():
    """机壳上件 M10 螺孔：孔口倒角 1 mm，圆柱面从 z 1 到 22（面心 z 11.5、孔长 21）——仍算开口在 z = 0 平面上；
    离平面一整段的盲孔不算（S9 审查加的“孔要开口在主基准面上”不放宽）"""
    from engine.fixture import realpins as RP
    fd = {"surface": "cylinder", "inner": True, "axis_dir": [0.0, 0.0, 1.0], "axis_point": [319.8, -42.2, 0.0], "radius_mm": 4.25,
          "center": [319.8, -42.2, 11.5], "area_mm2": 2 * math.pi * 4.25 * 21.0}
    assert RP._hole_center(fd, (0.0, 0.0, 0.0), (0.0, 0.0, -1.0)) == pytest.approx((319.8, -42.2, 0.0))
    far = dict(fd, center=[319.8, -42.2, 40.0])                                  # 圆柱面在 z 29.5…50.5：不开口在 z = 0
    assert RP._hole_center(far, (0.0, 0.0, 0.0), (0.0, 0.0, -1.0)) is None
    thin = {"surface": "cylinder", "inner": True, "axis_dir": [0.0, 0.0, 1.0], "axis_point": [0.0, 0.0, 0.0], "radius_mm": 5.0,
            "center": [0.0, 0.0, 13.0], "area_mm2": 2 * math.pi * 5.0 * 20.0}   # 背面钻的 Ø10 盲孔，圆柱面 z 3…23：底厚 3 mm，不收（审查意见）
    assert RP._hole_center(thin, (0.0, 0.0, 0.0), (0.0, 0.0, -1.0)) is None


def test_upper_housing_record_says_why_deform_is_unknown():
    """机壳上件工序 20 的记录（ADR-0218 S15）：加了侧推后一层 24 mm、全粘着两步都算成；只有一层、没判网格收敛——
    变形判不了，照写算出的量级（不进判定），以及修模型、全粘着；方案书由记录生成"""
    import json
    from pathlib import Path

    from tools.fixture_m1 import run_job as J
    root = Path(__file__).resolve().parents[1]
    rec = json.loads((root / "examples/fixtures/m1/wqls_u_op20_result.json").read_text(encoding="utf-8"))
    it = rec["runs"]["real"]["items"]["变形可接受"]
    assert it["status"] == "unknown"
    msgs = [m for _, m in it["findings"]]
    assert not any("没算成" in m for m in msgs) and any("算出的量级" in m and "不进判定" in m for m in msgs)
    mm = json.loads((root / "examples/fixtures/m1/wqls_u_op20_f9_real.json").read_text(encoding="utf-8"))["result"]["machined"][0]
    assert not mm["trusted"] and mm["cutting_mm"] == pytest.approx(1.054, abs=1e-3) and mm["springback_mm"] < 1e-3
    assert all(lv["clamp"]["status"] == "ok" == lv["full"]["status"] for lv in
               json.loads((root / "examples/fixtures/m1/wqls_u_op20_f9_real.json").read_text(encoding="utf-8"))["result"]["levels"])
    assert any("全粘着" in m for m in msgs) and any("坏角" in m and "补料 10 处" in m for m in msgs)
    assert (root / "examples/fixtures/m1/wqls_u_op20_result.md").read_text(encoding="utf-8") == J.solution_md(rec)
    f9 = json.loads((root / "examples/fixtures/m1/wqls_u_op20_f9_real.json").read_text(encoding="utf-8"))
    assert len([p for p in f9["info"]["pins"]]) == 6 and f9["info"]["clamps"] == ["pull_F650", "pull_F651", "pull_F664", "pull_F665", "push_1"] and f9["heal"]["contacts"] >= 1


def test_points_are_moved_into_the_cylinder_face():
    """孔口有倒角时圆柱面从倒角下沿起：销弹簧、拉紧力的中心沿孔轴挪进圆柱面范围（审查意见）"""
    fd = {"axis_point": [0.0, 0.0, 0.0], "axis_dir": [0.0, 0.0, 1.0], "radius_mm": 4.25, "center": [0.0, 4.25, 11.5],
          "area_mm2": 2 * math.pi * 4.25 * 21.0}                                  # 圆柱面 z 1…22
    assert F.along_hole(fd, (0.0, 0.0, 0.0), 4.25)[2] == pytest.approx(5.25)
    assert F.along_hole(fd, (0.0, 0.0, 4.0), 0.5)[2] == pytest.approx(4.0)       # 已在范围里不动
    assert F.along_hole(fd, (0.0, 0.0, 30.0), 0.5)[2] == pytest.approx(21.5)


def test_lp_refuses_a_real_negative_rhs():
    """比值按 max(右端, 0) 只吞舍入误差：表里出现明显为负的右端项就报错（审查意见）"""
    import numpy as np

    from engine.workholding import lp
    t = np.array([[1.0, 1.0, -1e-3]])
    with pytest.raises(RuntimeError, match="右端项为负"):
        lp._simplex_np(t, [1], [1.0, 0.0], 2)


def test_f9_main_stick_flag(tmp_path, monkeypatch):
    """--stick（ADR-0218 S14）：从参数里拿掉、传给 run；其余参数照旧（网格尺寸）"""
    import json as _json
    import sys as _sys

    from tools.fixture_m1 import f9_job as F
    job = tmp_path / "j.json"
    job.write_text(_json.dumps({"conditions": {"deform": {"mesh_sizes_mm": {"value": [24, 18]}}}}), encoding="utf-8")
    got = {}

    def fake(job_path, step, key, sizes, ccx, previous=None, stick=False):
        got.update(sizes=sizes, stick=stick, key=key)
        return {"result": {"machined": []}}
    monkeypatch.setattr(F, "run", fake)
    monkeypatch.setattr(_sys, "argv", ["f9_job", str(job), "p.step", "real", "24", "--stick"])
    F.main()
    assert got == {"sizes": [24.0], "stick": True, "key": "real"}
    monkeypatch.setattr(_sys, "argv", ["f9_job", str(job), "p.step", "real"])
    F.main()
    assert got == {"sizes": [24.0, 18.0], "stick": False, "key": "real"}


def test_deform_reports_failed_level_and_downgrades_pass_for_stick(tmp_path):
    """run_job.deform（ADR-0218 S14）：一面两销记录（没有半精铣缩放力）、全粘着、只夹紧没收敛：
    写明哪层哪一步没算成；全粘着下的“通过”降成提醒；不报 KeyError"""
    import json as _json

    from engine.result import PASS, UNKNOWN, WARN
    from tools.fixture_m1 import run_job as J
    job = tmp_path / "j.json"
    rec = {"step_sha256": "s", "input_sha256": "fp", "mesh_sizes_mm": [24.0], "note": "注",
           "info": {"worst_case": "工步 4 走刀2", "supports": ["L1.1"], "pins": [["pin1a", "L2-1", 1]], "clamps": ["pull_F1"]},
           "friction": "全粘着（直接按全粘着算）",
           "result": {"machined": [{"name": "panel", "findings": [{"status": PASS, "message": "平面度通过"}]}],
                      "levels": [{"mesh_size_mm": 24.0, "ok": False,
                                  "clamp": {"status": "no_converge", "message": "pin2b 来回变"}, "full": {"status": "ok"}}]}}
    (tmp_path / "j_f9_real.json").write_text(_json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    r = {"items": {"变形可接受": {"status": UNKNOWN, "findings": []}},
         "assembly": {"contacts": [["L1.1", [0, 0, 0], [0, 0, 1]]], "columns": []}}
    J.deform(r, job, "real", "s", "fp")
    fs = r["items"]["变形可接受"]["findings"]
    assert [UNKNOWN, "有限元网格 24 mm 那层只夹紧没算成（no_converge）：pin2b 来回变"] in fs
    assert all(st != PASS for st, _ in fs) and any(st == WARN and "平面度通过" in m for st, m in fs)
    assert any("不缩放" in m and "工步 4 走刀2" in m for _, m in fs) and r["items"]["变形可接受"]["status"] == UNKNOWN


def test_preloaded_aux_is_only_a_force_in_clamp_only_solve(monkeypatch):
    """ADR-0218 S16 靠 fixture_contact 的预载两步：只加夹紧力时只算第一步，辅助支承只是预载的力、不加刚度；
    加切削时第二步它才是弹簧（求解换成桩，只看两步各带什么）"""
    import numpy as np

    from analysis.fea import fixture_contact as FC
    runs = []

    def fake_run(st, _ccx, _mats):
        runs.append(st)
        return {"point_springs": {}}, {"positions": np.zeros((1, 3)), "u": np.zeros((1, 3))}
    monkeypatch.setattr(FC, "_run", fake_run)
    spring = lambda n, **k: {"type": "point_spring", "body": "b", "faces": [1], "name": n, "point_mm": [0, 0, 0],
                             "direction": [0, 0, 1], "radius_mm": 5, "normal_stiffness_n_per_mm": 1e4, **k}
    base = {"supports": [spring("S1", tangential_stiffness_n_per_mm=1e3), spring("aux1", preload_n=10.0)],
            "loads": [{"type": "patch_force", "name": "pull", "faces": [1], "point_mm": [0, 0, 0], "radius_mm": 5, "vector_n": [0, 0, -100]},
                      {"type": "patch_force", "name": "Fc1", "faces": [1], "point_mm": [0, 0, 0], "radius_mm": 5, "vector_n": [10, 0, 0]}]}
    pts = {x["name"]: x for x in base["supports"]}
    clamp_only = dict(base, loads=base["loads"][:1])
    tot, *_ = FC._two_steps(clamp_only, "ccx", {}, pts, {"aux1"}, set(), {}, {"pull"})
    assert len(runs) == 1
    assert [x["name"] for x in runs[0]["supports"]] == ["S1"]
    assert any(x["name"] == "aux1·预载" and x["vector_n"] == [0.0, 0.0, 10.0] for x in runs[0]["loads"])
    assert tot["aux1"]["normal_n"] == 10.0
    runs.clear()
    FC._two_steps(base, "ccx", {}, pts, {"aux1"}, set(), {}, {"pull"})
    assert len(runs) == 2
    s2 = next(x for x in runs[1]["supports"] if x["name"] == "aux1")
    assert "preload_n" not in s2 and [x["name"] for x in runs[1]["loads"]] == ["Fc1"]


def test_removed_preloaded_point_is_readded_by_motion_after_locking():
    """带预载的点（锁住后才是弹簧）去掉后要不要加回：按锁住后的位移（第二步）加预载判，不按总位移——
    夹紧那一步压向它的移动它没受过（ADR-0218 S16，审查发现的来回变）"""
    import numpy as np

    from analysis.fea import fixture_contact as FC
    pt = {"name": "aux1", "faces": [1], "point_mm": [0, 0, 0], "direction": [0, 0, 1], "radius_mm": 5,
          "normal_stiffness_n_per_mm": 1e4, "preload_n": 10.0}
    surf = {"triangles": np.array([[0, 0, 0]]), "face_of_triangle": np.array([1]), "positions": np.zeros((1, 3)),
            "u": np.array([[0.0, 0.0, -1.0]]),            # 总位移：压向支承 1 mm（夹紧那一步造成的）
            "u_late": np.array([[0.0, 0.0, 0.01]])}       # 锁住后：离开支承 0.01 mm → 10 − 1e4 × 0.01 < 0，不加回
    removed = {"aux1"}
    assert FC._update({"aux1": pt}, {"aux1": FC._zero()}, surf, removed, {}, {}) is False and removed == {"aux1"}
    surf["u_late"] = np.array([[0.0, 0.0, -0.001]])       # 锁住后压进 0.001 mm → 10 + 10 > 0，加回
    assert FC._update({"aux1": pt}, {"aux1": FC._zero()}, surf, removed, {}, {}) is True and not removed
    plain = {k: v for k, v in pt.items() if k != "preload_n"}   # 不带预载的点照旧按总位移
    removed = {"aux1"}
    assert FC._update({"aux1": plain}, {"aux1": FC._zero()}, dict(surf, u_late=np.zeros((1, 3))), removed, {}, {}) is True


def test_clamp_only_friction_step_has_no_locked_springs(monkeypatch):
    """只夹紧那次若有摩擦滑移修正（第二步只有滑移的片上的力），带预载的点还没锁，不进第二步（审查建议 1）"""
    import numpy as np

    from analysis.fea import fixture_contact as FC
    runs = []
    monkeypatch.setattr(FC, "_run", lambda st, *_a: (runs.append(st) or ({"point_springs": {}},
                                                                         {"positions": np.zeros((1, 3)), "u": np.zeros((1, 3))})))
    spring = lambda n, **k: {"type": "point_spring", "body": "b", "faces": [1], "name": n, "point_mm": [0, 0, 0],
                             "direction": [0, 0, 1], "radius_mm": 5, "normal_stiffness_n_per_mm": 1e4, **k}
    base = {"supports": [spring("S1", tangential_stiffness_n_per_mm=1e3), spring("aux1", preload_n=10.0)],
            "loads": [{"type": "patch_force", "name": "pull", "faces": [1], "point_mm": [0, 0, 0], "radius_mm": 5, "vector_n": [0, 0, -100]}]}
    pts = {x["name"]: x for x in base["supports"]}
    FC._two_steps(base, "ccx", {}, pts, {"aux1"}, set(), {"S1": np.array([0.001, 0, 0])}, {"pull"})
    assert len(runs) == 2 and [x["name"] for x in runs[1]["supports"]] == ["S1"]


def test_contact_solve_resumes_from_checkpoint(monkeypatch, tmp_path):
    """长算被打断（ADR-0218 S16）：每轮把接触状态写进续算点，重跑同一算例从那里接着算；算例改了续算点不用"""
    import json

    import numpy as np

    from analysis.fea import fixture_contact as FC
    seen = []

    def fake_two_steps(base, ccx, mats, pts, pre, removed, slip, clamp):
        seen.append(sorted(removed))
        tot = {n: dict(FC._zero(), normal_n=(-5.0 if n == "B" and "B" not in removed else 5.0)) for n in pts}
        surf = {"triangles": np.array([[0, 0, 0]]), "face_of_triangle": np.array([9]), "positions": np.zeros((1, 3)),
                "u": np.zeros((1, 3))}
        return tot, surf, [{"balance": None, "mesh_quality": None}]
    monkeypatch.setattr(FC, "_two_steps", fake_two_steps)
    monkeypatch.setattr(FC, "_mats", lambda st: {})
    monkeypatch.setattr(FC.trust, "balance", lambda b: {"verdict": FC.trust.PASS})
    monkeypatch.setattr(FC.trust, "mesh_quality", lambda q: {"verdict": FC.trust.PASS})
    monkeypatch.setattr(FC, "_patch_u", lambda surf, pt: np.zeros(3))
    sp = lambda n: {"type": "point_spring", "body": "b", "faces": [1], "name": n, "point_mm": [0, 0, 0], "direction": [0, 0, 1],
                    "radius_mm": 5, "normal_stiffness_n_per_mm": 1e4}
    study = {"format": "fea-study/1", "bodies": [{"id": "b", "step_path": "x.step", "material": "m"}],
             "supports": [sp("A"), sp("B")], "loads": [{"type": "patch_force", "name": "P", "faces": [1], "point_mm": [0, 0, 0],
                                                        "radius_mm": 5, "vector_n": [0, 0, -1]}], "steps": [{"id": "s", "type": "static"}]}
    monkeypatch.setattr(FC, "_check_input", lambda st: {x["name"]: x for x in st["supports"]})
    ck = tmp_path / "ck.json"
    r = FC.solve(study, "ccx", checkpoint=ck)
    assert r["status"] == "ok" and r["removed"] == ["B"] and seen == [[], ["B"]]
    assert json.loads(ck.read_text())["removed"] == ["B"]
    seen.clear()
    FC.solve(study, "ccx", checkpoint=ck)                      # 续算：直接从去掉 B 的状态起，一轮就收
    assert seen == [["B"]]
    seen.clear()
    FC.solve(dict(study, name="改了"), "ccx", checkpoint=ck)    # 算例变了：续算点作废，从头算
    assert seen == [[], ["B"]]

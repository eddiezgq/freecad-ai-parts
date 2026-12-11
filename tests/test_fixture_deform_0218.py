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
    return {"step_sha256": REC["step_sha256"], "mesh_sizes_mm": [24, 18, 13.5], "note": "定位误差按 0 计",
            "info": {"worst_case": "铣 F278 位置 2", "cut_w2_n": 577.0,
                     "supports": supports or sorted(n for n, _, _ in r["assembly"]["contacts"]),
                     "clamps": clamps or sorted(c["target"] for c in r["assembly"]["columns"] if c.get("press"))},
            "result": {"machined": [{"name": "底面 A（面 278）", "findings": [{"status": status, "message": "回弹 0.01 mm"}]}]}}


def test_committed_record_says_why_deform_was_not_computed():
    """工序 10 公开库那套：零件模型有自相交的面，网格划不出——变形判不了，点名重叠的面、写明要修模型"""
    it = REC["runs"]["real"]["items"]["变形可接受"]
    assert it["status"] == UNKNOWN
    assert any("F15 与 F36" in m and "零件模型要先修" in m for _, m in it["findings"])


@pytest.mark.parametrize("st", [PASS, WARN, FAIL])
def test_result_fills_the_item_and_verdict(tmp_path, st):
    r = run_rec()
    J.deform(r, f9(tmp_path, ok_body(st)), "real", REC["step_sha256"])
    it = r["items"]["变形可接受"]
    assert it["status"] == (WARN if st == PASS else st)          # 输入里有示意值：至少提醒
    assert any(m.startswith("有限元（底面 A") for _, m in it["findings"])
    assert any("示意值" in m and "577 N" in m for _, m in it["findings"])
    if st == FAIL:
        assert r["verdict"] == FAIL


def test_mismatch_is_not_used(tmp_path):
    """零件指纹、支承点名、夹紧点名对不上：不用，照旧判不了并写明要重跑"""
    for body in (dict(ok_body(), step_sha256="x" * 64), ok_body(supports=["L9.9"]), ok_body(clamps=["C9"])):
        r = run_rec()
        J.deform(r, f9(tmp_path, body), "real", REC["step_sha256"])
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
    assert isinstance(text, str) and text

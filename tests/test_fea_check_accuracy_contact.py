"""ADR-0208 细则 F2-7（集中接触的分辨率，线索 #64）的回归题。

《有限元》第 34 章 ex34_3_wqfea.py：钢球 R = 20 mm 压钢板，F = 40 kN，Hertz：a = 1.73 mm、p₀ = 6363 MPa。
修复前网格 3 mm 时最大 von Mises 只有 Hertz 的 3.4 %，核查只因收敛核查没做判 unknown，没说出“接触区没有被网格分辨”。"""
from __future__ import annotations

import math

import pytest

from analysis.fea import safety
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.test_fea_f4 import _body, _run
from tests.verification import record, record_verdict


def test_hertz_sphere_matches_book():
    hz = safety.hertz("sphere", 20.0, 40e3, 210000.0, 0.3, 210000.0, 0.3)
    assert hz["a_mm"] == pytest.approx(1.733, rel=2e-3)
    assert hz["p0_mpa"] == pytest.approx(6363, rel=3e-3)
    record(("Hertz 接触半径 a（钢球 R = 20 压钢板 40 kN）", "Hertz contact radius a (steel ball R = 20 on steel plate, 40 kN)"),
           hz["a_mm"], 1.733, tol=2e-3, unit="mm", formula="《有限元》第 34 章 ex34_3 / FEM book ch. 34")
    record(("Hertz 最大接触压力 p₀", "Hertz peak contact pressure p₀"), hz["p0_mpa"], 6363, tol=3e-3, unit="MPa",
           formula="《有限元》第 34 章 ex34_3 / FEM book ch. 34")
    cyl = safety.hertz("cylinder", 10.0, 1000.0, 210000.0, 0.3, 210000.0, 0.3, 20.0)
    es = 210000.0 / (2 * (1 - 0.09))
    assert cyl["a_mm"] == pytest.approx(math.sqrt(4 * 1000 * 10 / (math.pi * 20 * es)))


def test_contact_resolution_item():
    hz = safety.hertz("sphere", 20.0, 40e3, 210000.0, 0.3, 210000.0, 0.3)
    coarse = safety.contact_resolution_item([{"hertz": hz, "local_h_mm": 3.0, "yield_mpa": 600.0}])
    assert coarse["verdict"] == "unknown" and "没有被网格分辨" in coarse["text"] and "局部屈服" in coarse["text"]
    fine = safety.contact_resolution_item([{"hertz": hz, "local_h_mm": 0.3}])
    assert fine["verdict"] == "pass"
    assert safety.contact_resolution_item([]) is None


def test_sphere_on_flat_flags_and_refines(tmp_path):
    """四分之一模型球压块（同 test_fea_f4 的赫兹题），网格故意取粗：应先判“未分辨”，在接触点加密后重算"""
    _need_fea()
    R, W, d = 5.0, 4.0, 0.05

    def ball(o):
        o.intersect([(3, o.addSphere(0, 0, R, R))], [(3, o.addBox(0, 0, 0, R + 1, R + 1, R))])
    blk = _write(tmp_path / "blk.step", lambda o: o.addBox(0, 0, -W, W, W, W))
    bal = _write(tmp_path / "ball.step", ball)
    fb, fs = _faces(blk), _faces(bal)
    sph = next(x["id"] for x in fs if x["kind"] == "sphere")
    sup = [{"type": "symmetry", "body": n, "faces": [_plane(f, ax, 0)]} for n, f in (("blk", fb), ("ball", fs)) for ax in (0, 1)]
    sup += [{"type": "fixed", "body": "blk", "faces": [_plane(fb, 2, -W)]},
            {"type": "displacement", "body": "ball", "faces": [_plane(fs, 2, R)], "uz_mm": -d}]
    s = _run([_body("blk", blk), _body("ball", bal)], sup, [], [{"id": "s", "type": "static"}], 2.0,
             connections=[{"type": "contact", "a": {"body": "ball", "faces": [sph]}, "b": {"body": "blk", "faces": [_plane(fb, 2, 0)]}}])
    it = next(i for i in s["trust"]["items"] if i["name"] == "接触区分辨率")
    notes = s["trust"]["notes"]
    if any("接触区按 Hertz" in n for n in notes):          # 加密后重算成了：接触区已分辨
        assert it["verdict"] == "pass" and it["local_h_mm"] <= it["hertz_a_mm"] / 3
        expected = "pass"
    else:                                                 # 加密后超时 / 超单元上限：如实说没算成，仍判未知
        assert any("没算成" in n for n in notes) and it["verdict"] == "unknown" and "没有被网格分辨" in it["text"]
        expected = "unknown"
    record_verdict(("球压块粗网格：先判接触区未分辨，在接触点加密后重算（重算成了判通过，没算成如实判未知）",
                    "ball on block, coarse mesh: flagged unresolved, refined at the contact point and rerun"), it["verdict"], expected)

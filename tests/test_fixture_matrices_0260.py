"""ADR-0260 S2：三矩阵与定位判断。标准题按教材的定位结论对照：3-2-1、一面两销定 6 个自由度；
两个短 V 形块 + 端面挡块、短销 + 端面只定 5 个（绕轴线转动），豁免后才算完全；少一个挡块报没限住的方向。"""

from __future__ import annotations

import math
from types import SimpleNamespace

from engine.fixture import matrices as M
from engine.result import FAIL, PASS, UNKNOWN

S45 = math.sqrt(0.5)


def _sys(rows):
    return M.System(None, [M.Row(n, role, ct, p, d, in_rank=role != "clamp") for n, role, ct, p, d in rows])


def _three_two_one(drop_last=False):
    rows = [("z1", "support", "point", (10, 10, 0), (0, 0, 1)), ("z2", "support", "point", (90, 10, 0), (0, 0, 1)),
            ("z3", "support", "point", (50, 70, 0), (0, 0, 1)),
            ("y1", "locate", "point", (20, 0, 10), (0, 1, 0)), ("y2", "locate", "point", (80, 0, 10), (0, 1, 0)),
            ("x1", "locate", "point", (0, 40, 10), (1, 0, 0)),
            ("压", "clamp", "clamp_point", (50, 40, 30), (0, 0, -1))]
    return _sys(rows[:5] + rows[6:] if drop_last else rows)


def test_three_two_one_is_complete():
    loc = M.locating(_three_two_one())
    assert loc.result.status == PASS and loc.rank == 6
    assert loc.count == 6                                  # 压紧点不进定位秩


def test_missing_end_stop_reports_free_translation():
    loc = M.locating(_three_two_one(drop_last=True))
    assert loc.result.status == FAIL and loc.rank == 5
    assert len(loc.free) == 1 and loc.free[0].w == (0.0, 0.0, 0.0) and abs(loc.free[0].v[0]) == 1.0


def test_plane_and_two_pins_is_complete():
    rows = [("z1", "support", "point", (-20, -20, 0), (0, 0, 1)), ("z2", "support", "point", (120, -20, 0), (0, 0, 1)),
            ("z3", "support", "point", (50, 40, 0), (0, 0, 1)),
            ("L2-1", "locate", "short_pin", (0, 0, 5), (1, 0, 0)), ("L2-2", "locate", "short_pin", (0, 0, 5), (0, 1, 0)),
            ("L3", "locate", "diamond_pin", (100, 0, 5), (0, 1, 0))]
    assert M.locating(_sys(rows)).rank == 6


def _shaft():
    """轴线沿 x、半径 20；两个 90° 短 V 形块在 x = ±40，端面挡块在 x = −100"""
    rows = []
    for k, x in enumerate((-40.0, 40.0)):
        for side in (1, -1):
            rows.append((f"V{k}{side}", "locate", "short_v", (x, -side * 20 * S45, -20 * S45), (0, side * S45, S45)))
    rows.append(("端", "locate", "point", (-100, 0, 0), (1, 0, 0)))
    return _sys(rows)


def test_two_short_v_blocks_and_end_stop_leave_rotation_about_axis():
    loc = M.locating(_shaft())
    assert loc.result.status == FAIL and loc.rank == 5
    assert loc.free[0].w[0] != 0 and loc.free[0].w[1:] == (0.0, 0.0)


def test_shaft_family_exempts_rotation_about_axis():
    fam = M.scheme_family("shaft-V")
    assert M.locating(_shaft(), fam, (0, 0, 0), (1, 0, 0)).result.status == PASS
    # 工序要求角向位置（铣键槽）：不豁免
    assert M.locating(_shaft(), fam, (0, 0, 0), (1, 0, 0), needs_angle=True).result.status == FAIL
    # 轴线没给：判不了
    assert M.locating(_shaft(), fam).result.status == UNKNOWN


def test_exemption_must_be_the_axis_itself():
    fam = M.scheme_family("shaft-V")
    assert M.locating(_shaft(), fam, (0, 0, 0), (0, 1, 0)).result.status == FAIL     # 豁免了别的轴，不算


def test_disc_short_pin_and_face():
    rows = [("面1", "support", "point", (30, 0, 0), (0, 0, 1)), ("面2", "support", "point", (-15, 26, 0), (0, 0, 1)),
            ("面3", "support", "point", (-15, -26, 0), (0, 0, 1)),
            ("销1", "locate", "short_pin", (0, 0, 5), (1, 0, 0)), ("销2", "locate", "short_pin", (0, 0, 5), (0, 1, 0))]
    s = _sys(rows)
    assert M.locating(s).rank == 5
    assert M.locating(s, M.scheme_family("disc-H"), (0, 0, 0), (0, 0, 1)).result.status == PASS


def test_box_family_has_no_exemption():
    loc = M.locating(_three_two_one(drop_last=True), M.scheme_family("box-P"), (0, 0, 0), (1, 0, 0))
    assert loc.result.status == FAIL


def test_part_matrix_of_a_cube():
    faces = [{"surface": "plane", "area_mm2": 100.0, "normal": n} for n in
             ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))]
    edges = [{"faces": [a, b], "kind": "convex", "dihedral_deg": 90.0, "length_mm": 10.0}
             for a in range(6) for b in range(a + 1, 6) if a // 2 != b // 2]
    pm = M.part_matrix({"faces": faces, "edges": edges + [{"faces": [0, 0], "kind": "smooth", "length_mm": 1.0}]})
    assert pm.n == 6 and len(pm.adj) == 12
    assert all(pm.degree(i) == 4 for i in range(6))
    assert pm.neighbors(0) == [2, 3, 4, 5]


def test_part_matrix_merges_parallel_edges():
    faces = [{"surface": "plane", "area_mm2": 1.0}, {"surface": "cylinder", "area_mm2": 1.0}]
    edges = [{"faces": [0, 1], "kind": "concave", "length_mm": 2.0}, {"faces": [1, 0], "kind": "smooth", "length_mm": 3.0}]
    e = M.part_matrix({"faces": faces, "edges": edges}).adj[(0, 1)]
    assert e["kind"] == "mixed" and e["length_mm"] == 5.0


def test_table_lookups():
    assert M.contact_of("v_block") == "short_v"
    assert M.contact_of("hydraulic_work_support") is None
    assert M.family_for_class("shaft")["id"] == "shaft-V"
    assert M.family_for_class("nothing") is None


def test_system_of_a_two_pin_fixture():
    elem = SimpleNamespace(comp_id="strap-1", kind="clamp_strap")
    col = SimpleNamespace(target="压紧 F9", cell=(1, 2), parts=[SimpleNamespace(elem=elem)], press=(5.0, 5.0, 30.0),
                          press_dir=(0.0, 0.0, -1.0))
    a = SimpleNamespace(status="ok", plate="底板-A", columns=[col],
                        contacts=[(f"L1.{k}", (float(k), 0.0, 10.0), (0.0, 0.0, 1.0)) for k in range(3)])
    res = SimpleNamespace(assembly=a, shown=[("定位板", None)],
                          fea_pins={"pins": [("L2-1", (0, 0, 12), (1, 0, 0), 7), ("L2-2", (0, 0, 12), (0, 1, 0), 7),
                                             ("L3", (100, 0, 12), (0, 1, 0), 8)],
                                    "aux": [("辅1", (1, 1, 10), (0, 0, 1))]})
    s = M.system_of(res)
    assert s.counts() == {"support": 3, "locate": 3, "clamp": 1, "aux": 1}
    kinds = {r.name: r.contact for r in s.rows}
    assert kinds["L2-1"] == kinds["L2-2"] == "short_pin" and kinds["L3"] == "diamond_pin"
    assert {r.name for r in s.rows if not r.in_rank} == {"压紧 F9@(1, 2)", "辅1"}
    assert all(r.element == "定位板" for r in s.rows if r.role == "support")
    hows = sorted((k.a, k.b, k.how) for k in s.links)
    assert ("定位板", "L2", "press_fit") in hows and ("定位板", "L3", "press_fit") in hows
    assert ("底板-A", "strap-1@(1, 2)#0", "bolt") in hows


def test_system_of_unassembled_result_keeps_only_part():
    s = M.system_of(SimpleNamespace(assembly=SimpleNamespace(status="stuck")))
    assert s.rows == [] and s.links == [] and s.notes


def test_unregistered_support_kind_stays_out_of_rank():
    elem = SimpleNamespace(comp_id="x", kind="base_cube")
    col = SimpleNamespace(target="L1.1", cell=(0, 0), parts=[SimpleNamespace(elem=elem)], press=None)
    a = SimpleNamespace(status="ok", plate="P", columns=[col], contacts=[("L1.1", (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
                                                                        ("L1.10", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0))])
    s = M.system_of(SimpleNamespace(assembly=a, shown=[], fea_pins={}))
    rows = {r.name: r for r in s.rows}
    assert rows["L1.1"].kind == "base_cube" and not rows["L1.1"].in_rank and rows["L1.1"].contact is None
    assert rows["L1.10"].kind is None and not rows["L1.10"].in_rank      # 不会错配到 L1.1 那根柱
    assert len(s.notes) == 2


def test_parallel_offset_axis_is_not_the_exemption():
    fam = M.scheme_family("shaft-V")
    assert M.locating(_shaft(), fam, (0, 30, 0), (1, 0, 0)).result.status == FAIL

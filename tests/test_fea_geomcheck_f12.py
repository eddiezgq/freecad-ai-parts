"""几何体检、拆装配、自动认接触（细则-F12 PR ②，ADR-0290）。不联网、不调用 LLM。
参考值：
- 重叠体积：两个盒子 200×20×20 与 500×10×10（线索 #2 的那一对）交出 200×10×10 = 20000 mm³（几何）。
- 绑定跨缝隙：两块 100×10×10 叠成 100×10×20 的悬臂，端部挠度对一整块 ≤ 0.5 %（与 F3 的绑定拉杆同一道理）。
"""

from __future__ import annotations

import pytest

import analysis
from analysis.fea import geomcheck as C
from tests.test_fea_bench import _faces, _need_fea, _plane, _write


def _study(bodies, supports, loads, connections=(), size=5.0, steps=None, **kw):
    st = {"format": "fea-study/1", "name": "f12",
          "bodies": [{"id": i, "step_path": p, "material": "45-QT"} for i, p in bodies],
          "supports": supports, "loads": loads, "connections": list(connections),
          "steps": steps or [{"id": "s1", "type": "static"}], "mesh": {"size_mm": size}, "checks": {"convergence": False}}
    st.update(kw)
    return st


def _fixed_x0(body, faces):
    return {"type": "fixed", "body": body, "faces": [_plane(faces, 0, 0)]}


def test_overlapping_solids_in_one_step_are_refused(tmp_path):
    """线索 #2：一个 STEP 里两个重叠的盒子不能照算（以前端部位移只有正确值的 1/117）"""
    _need_fea()
    p = _write(tmp_path / "ov.step", lambda o: (o.addBox(0, 0, 0, 200, 20, 20), o.addBox(0, 5, 5, 500, 10, 10)))
    r = C.body(p)
    assert len(r["solids"]) == 2 and r["overlaps"][0]["volume_mm3"] == pytest.approx(20000.0, rel=1e-6)
    f = _faces(p)
    res = analysis.run("fea", _study([("b", p)], [_fixed_x0("b", f)],
                                     [{"type": "force", "body": "b", "faces": [_plane(f, 0, 500)], "vector_n": [0, 0, -100]}]))
    assert res["status"] != "ok" and any("重叠 20000 mm³" in m for m in res["messages"]), res["messages"]


def _assembly(tmp_path):
    """底板 100×100×10，轴承座 40×40×30 压在底板上、中间 Ø20 通孔，Ø20 轴插在孔里、下端顶在底板上：三块都贴合"""
    def build(o):
        o.addBox(0, 0, 0, 100, 100, 10)
        seat = o.addBox(30, 30, 10, 40, 40, 30)
        o.cut([(3, seat)], [(3, o.addCylinder(50, 50, 9, 0, 0, 32, 10))])
        o.addCylinder(50, 50, 10, 0, 0, 70, 10)
    return _write(tmp_path / "asm.step", build)


def test_assembly_step_split_and_candidate_connections(tmp_path):
    """装配 STEP：三块实体两两贴合 → 报告三块；拆成三个零件后，候选连接恰好是贴合的三对面（两对平面、一对同轴圆柱）"""
    _need_fea()
    p = _assembly(tmp_path)
    r = C.body(p)
    assert len(r["solids"]) == 3 and not r["overlaps"] and sorted(map(sorted, r["touching"])) == [[0, 1], [0, 2], [1, 2]]
    from analysis.fea import geomprep

    sol = r["solids"]
    order = sorted(range(3), key=lambda i: sol[i]["volume_mm3"])            # 轴 < 轴承座 < 底板
    names = dict(zip(order, ("shaft", "seat", "base")))
    st = _study([("asm", p)], [], [])
    st["geometry_prep"] = {"multi_solid": [{"body": "asm", "action": "split", "solids": [
        {"id": names[i], "solid": {"volume_mm3": sol[i]["volume_mm3"], "center_mm": sol[i]["center_mm"]}, "material": "45-QT"}
        for i in range(3)]}]}
    new, notes = geomprep.split(st, tmp_path / "prep")
    assert [b["id"] for b in new["bodies"]] == [names[i] for i in range(3)] and notes
    bt = C.between([{"id": b["id"], "step_path": b["step_path"]} for b in new["bodies"]])
    pairs = sorted((tuple(sorted((c["a"]["body"], c["b"]["body"]))), c["kind"]) for c in bt["candidates"])
    assert pairs == [(("base", "seat"), "plane"), (("base", "shaft"), "plane"), (("seat", "shaft"), "cylinder")], pairs
    assert not bt["gaps"] and not bt["overlaps"]


def test_unsplit_separate_solids_are_refused(tmp_path):
    """一个 STEP 里两块分开的实体（像装配体）：不拆就不算，问要不要拆"""
    _need_fea()
    p = _write(tmp_path / "two.step", lambda o: (o.addBox(0, 0, 0, 10, 10, 10), o.addBox(20, 0, 0, 10, 10, 10)))
    f = _faces(p)
    res = analysis.run("fea", _study([("b", p)], [_fixed_x0("b", f)],
                                     [{"type": "force", "body": "b", "faces": [_plane(f, 0, 30)], "vector_n": [0, 0, -100]}]))
    assert res["status"] != "ok" and any("互不相连" in m for m in res["messages"]), res["messages"]


def _blocks(tmp_path, gap):
    a = _write(tmp_path / "a.step", lambda o: o.addBox(0, 0, 0, 100, 10, 10))
    b = _write(tmp_path / f"b{gap}.step", lambda o: o.addBox(0, 0, 10 + gap, 100, 10, 10))
    return a, b


def test_gap_without_connection_says_not_connected(tmp_path):
    """线索 #59(5)：两块悬臂之间缝隙 1e-6 mm、没写连接 → 求解前报“没连上”，写明间隙"""
    _need_fea()
    a, b = _blocks(tmp_path, 1e-6)
    fa, fb = _faces(a), _faces(b)
    st = _study([("A", a), ("B", b)], [_fixed_x0("A", fa)],
                [{"type": "force", "body": "B", "faces": [_plane(fb, 0, 100)], "vector_n": [0, 0, -100]}])
    res = analysis.run("fea", st)
    assert res["status"] != "ok"
    msg = " ".join(res["messages"])
    assert "没连上" in msg and "1e-06 mm" in msg and "零件 B" in msg, msg


def test_bonded_across_gap_matches_one_block(tmp_path):
    """缝隙 0.01 mm、写了绑定（容差 0.015 mm）：两块叠起来的悬臂与一整块 100×10×20 的端部挠度差 ≤ 0.5 %；
    候选连接标记为已连"""
    _need_fea()
    a, b = _blocks(tmp_path, 0.01)
    fa, fb = _faces(a), _faces(b)
    load = 200.0
    st = _study([("A", a), ("B", b)], [_fixed_x0("A", fa), _fixed_x0("B", fb)],
                [{"type": "force", "body": "B", "faces": [_plane(fb, 0, 100)], "vector_n": [0, 0, -load]}],
                [{"type": "bonded", "a": {"body": "B", "faces": [_plane(fb, 2, 10.01)]},
                  "b": {"body": "A", "faces": [_plane(fa, 2, 10)]}, "tolerance_mm": 0.015}], size=2.5,
                probes=[{"id": "tip", "point_mm": [100, 5, 10]}])
    res = analysis.run("fea", st)
    assert res["status"] == "ok", res["messages"]
    gap = res["data"]["geometry"]["between"]["gaps"]
    assert len(gap) == 1 and gap[0]["distance_mm"] == pytest.approx(0.01, rel=1e-6) and gap[0]["connected"]
    one = _write(tmp_path / "one.step", lambda o: o.addBox(0, 0, 0, 100, 10, 20))
    fo = _faces(one)
    ref = analysis.run("fea", _study([("O", one)], [_fixed_x0("O", fo)],
                                     [{"type": "force", "body": "O", "faces": [_plane(fo, 0, 100)], "vector_n": [0, 0, -load]}],
                                     size=2.5, probes=[{"id": "tip", "point_mm": [100, 5, 10]}]))
    assert ref["status"] == "ok", ref["messages"]

    def uz(r):
        return next(p for p in r["data"]["steps"][0]["probes"] if p["id"] == "tip")["u_mm"][2]
    assert uz(res) == pytest.approx(uz(ref), rel=0.005)


def test_narrow_face_is_listed(tmp_path):
    """顶面有一条 0.01 mm 宽的窄条面：几何体检列出来（宽度、位置），面号与算例一致"""
    _need_fea()

    def build(o):
        a = o.addBox(0, 0, 0, 50, 20, 10)
        b = o.addBox(0, 20, 0, 50, 0.01, 10)
        o.fragment([(3, a)], [(3, b)])
    p = _write(tmp_path / "strip.step", build)
    r = C.body(p, mesh_size_mm=2.0)
    assert any(x["width_mm"] == pytest.approx(0.01, rel=1e-3) for x in r["narrow_faces"]), r["narrow_faces"]
    fs = {f["id"]: f for f in _faces(p)}
    top = [x for x in r["narrow_faces"] if abs(fs[x["face"]]["area_mm2"] - 0.5) < 1e-3 and fs[x["face"]]["center"][2] == 10]
    assert len(top) == 1 and top[0]["width_mm"] == pytest.approx(0.01, rel=1e-3)     # 顶面那条 50 × 0.01


# ---------------------------------------------------------------- PR ③：合并碎面、去小特征、修几何


def test_merge_faces_removes_narrow_strip(tmp_path):
    """线索 #59(5)：顶面 0.01 mm 窄条面合并后，几何体检不再有窄条面、网格质量核查通过；载荷面按几何对到新面号"""
    _need_fea()

    def build(o):
        o.fragment([(3, o.addBox(0, 0, 0, 50, 20, 10))], [(3, o.addBox(0, 20, 0, 50, 0.01, 10))])
    p = _write(tmp_path / "strip.step", build)
    f = _faces(p)
    end = [x["id"] for x in f if x["kind"] == "plane" and abs(x["center"][0] - 50) < 1e-6 and x["area_mm2"] > 1]
    st = _study([("b", p)], [_fixed_x0("b", f)], [{"type": "force", "body": "b", "faces": end, "vector_n": [0, 0, -100]}], size=2.0)
    st["geometry_prep"] = {"merge_faces": ["b"]}
    res = analysis.run("fea", st)
    assert res["status"] == "ok", res["messages"]
    geo = res["data"]["geometry"]
    assert geo["bodies"]["b"]["counts"]["narrow_faces"] == 0 and len(geo["bodies"]["b"]["solids"]) == 1
    assert any("合并同一曲面上的碎面" in n for n in geo["prepared"])
    q = next(x for x in res["data"]["steps"][0]["trust"]["items"] if x["name"] == "网格质量")
    assert q["verdict"] == "pass", q


def _plate(tmp_path, name, corner_fillets=False, hole_fillet=False):
    """板 100×40×5，中间 Ø10 通孔；可选：远端两个竖棱 R0.5 圆角（离孔远），孔口上沿 R0.5 圆角（就在孔边）"""
    import gmsh

    def build(o):
        v = o.addBox(0, 0, 0, 100, 40, 5)
        o.cut([(3, v)], [(3, o.addCylinder(50, 20, -1, 0, 0, 7, 5))])
        o.synchronize()
        edges = []
        for _, e in gmsh.model.getEntities(1):
            bb = gmsh.model.getBoundingBox(1, e)
            vertical = abs(bb[0] - bb[3]) < 1e-6 and abs(bb[1] - bb[4]) < 1e-6
            if corner_fillets and vertical and abs(bb[0] - 100) < 1e-6:
                edges.append(e)
            if hole_fillet and abs(bb[2] - 5) < 1e-6 and abs(bb[5] - 5) < 1e-6 and abs(bb[3] - bb[0] - 10) < 1e-3:
                edges.append(e)
        if edges:
            o.fillet([v], edges, [0.5])
    return _write(tmp_path / f"{name}.step", build)


def _plate_study(p, size=1.5):
    f = _faces(p)
    end = next(x["id"] for x in f if x["kind"] == "plane" and abs(x["center"][0] - 100) < 1e-6)
    return _study([("b", p)], [_fixed_x0("b", f)], [{"type": "force", "body": "b", "faces": [end], "vector_n": [4000, 0, 0]}],
                  size=size, probes=[{"id": "edge", "point_mm": [50, 25, 2.5]}, {"id": "tip", "point_mm": [100, 20, 2.5]}]), f


def test_defeature_far_fillets_keeps_hole_stress(tmp_path):
    """远端 R0.5 圆角去掉：几何与不带圆角的板完全相同、端部位移一致；载荷面（与圆角相邻）对到新面号并写明面积变化"""
    _need_fea()
    p = _plate(tmp_path, "far", corner_fillets=True)
    st, f = _plate_study(p)
    rounds = [x["id"] for x in f if x["kind"] == "cylinder" and abs(x.get("radius_mm", 0) - 0.5) < 0.05]
    assert len(rounds) == 2
    st["geometry_prep"] = {"defeature": [{"body": "b", "faces": rounds, "reason": "离孔远"}]}
    res = analysis.run("fea", st)
    assert res["status"] == "ok", res["messages"]
    s = res["data"]["steps"][0]
    assert not s["defeatured_near_max"]
    assert [x["verdict"] for x in s["trust"]["items"] if x["name"] == "去掉的特征"] == ["pass"]      # 核过、离得远：列一条“通过”
    assert any("面积变成原来的" in n for n in res["data"]["geometry"]["prepared"])
    # 去掉远端圆角后的几何与本来就没有圆角的板完全相同（体积、每个面的类型、面积、中心）：孔边应力就不受影响。
    # 不直接比孔边应力——同一几何换一次网格，h = 1.5 mm 时孔边节点应力就会差 4 % 左右（12-21 实测 64.2 / 66.8 MPa），比的是网格噪声
    from analysis.fea import geometry as G
    from analysis.fea import geomprep

    plain = _plate(tmp_path, "plain")
    new, _notes, _rem = geomprep.heal(st, tmp_path / "prep")
    (fa, sa), (fb, sb) = G.faces(new["bodies"][0]["step_path"]), G.faces(plain)
    assert sa["volume_mm3"] == pytest.approx(sb["volume_mm3"], rel=1e-6)

    def sig(fs):
        return sorted((x["kind"], round(x["area_mm2"], 2), tuple(round(c, 3) for c in x["center"])) for x in fs)
    assert sig(fa) == sig(fb)
    ref = analysis.run("fea", _plate_study(plain)[0])["data"]["steps"][0]
    tip = [next(x for x in step["probes"] if x["id"] == "tip")["u_mm"][0] for step in (s, ref)]
    assert tip[0] == pytest.approx(tip[1], rel=0.002)


def test_defeature_next_to_max_stress_is_unknown(tmp_path):
    """孔口圆角去掉：最大应力就在孔边 → “去掉的特征”判未知，写明原有 R0.5 圆角"""
    _need_fea()
    p = _plate(tmp_path, "hole", hole_fillet=True)
    st, f = _plate_study(p)
    rounds = [x["id"] for x in f if x["kind"] == "torus"]
    assert rounds, [x["kind"] for x in f]
    st["geometry_prep"] = {"defeature": [{"body": "b", "faces": rounds}]}
    res = analysis.run("fea", st)
    assert res["status"] == "ok", res["messages"]
    it = next(x for x in res["data"]["steps"][0]["trust"]["items"] if x["name"] == "去掉的特征")
    assert it["verdict"] == "unknown" and "原为圆角" in it["text"], it


def test_defeature_refuses_loaded_face(tmp_path):
    """有载荷的面不许去掉"""
    _need_fea()
    p = _plate(tmp_path, "far2", corner_fillets=True)
    st, _f = _plate_study(p)
    st["geometry_prep"] = {"defeature": [{"body": "b", "faces": st["loads"][0]["faces"]}]}
    res = analysis.run("fea", st)
    assert res["status"] != "ok" and any("不能去掉" in m for m in res["messages"]), res["messages"]


# ---------------------------------------------------------------- PR ④：抽中面、抽梁


def _umax(res):
    assert res["status"] == "ok", res["messages"]
    return res["data"]["steps"][0]["u_max_mm"]


def test_midsurface_l_bracket_matches_solid(tmp_path):
    """等厚 2 mm 的 L 形支架抽中面：壳模型端部位移对实体模型 ≤ 3 %；壁厚量出 2 mm；侧边窄面上的固定、力搬到中面的边上"""
    _need_fea()
    p = _write(tmp_path / "L.step", lambda o: o.fuse([(3, o.addBox(0, 0, 0, 2, 40, 60))], [(3, o.addBox(0, 0, 0, 50, 40, 2))]))
    f = _faces(p)
    far, top = _plane(f, 0, 50), _plane(f, 2, 60)

    def st(prep, size):
        s = _study([("b", p)], [{"type": "fixed", "body": "b", "faces": [far]}],
                   [{"type": "force", "body": "b", "faces": [top], "vector_n": [20, 0, 0]}], size=size)
        if prep:
            s["geometry_prep"] = {"midsurface": ["b"]}
        return s
    shell = analysis.run("fea", st(True, 2.0))
    assert "壁厚 2 mm" in shell["data"]["geometry"]["prepared"][0]
    assert _umax(shell) == pytest.approx(_umax(analysis.run("fea", st(False, 1.0))), rel=0.03)


def test_midsurface_refuses_uneven_wall(tmp_path):
    """一边 2 mm、一边 4 mm 的 L 形支架：不等厚，不抽中面，写明哪两个面"""
    _need_fea()
    p = _write(tmp_path / "L2.step", lambda o: o.fuse([(3, o.addBox(0, 0, 0, 2, 40, 60))], [(3, o.addBox(0, 0, 0, 50, 40, 4))]))
    f = _faces(p)
    st = _study([("b", p)], [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 50)]}],
                [{"type": "force", "body": "b", "faces": [_plane(f, 2, 60)], "vector_n": [20, 0, 0]}], size=2.0)
    st["geometry_prep"] = {"midsurface": ["b"]}
    res = analysis.run("fea", st)
    assert res["status"] != "ok" and any("不等厚" in m for m in res["messages"]), res["messages"]


def _tube(o, box, inner):
    o.cut([(3, o.addBox(*box))], [(3, o.addBox(*inner))])


def test_beam_cantilever_tube_matches_theory(tmp_path):
    """20×20×2 方管悬臂 400 mm 抽梁：截面认成方管，端部挠度对 PL³/3EI ≤ 3 %（梁含剪切变形，略大）"""
    _need_fea()
    from analysis.common import materials

    p = _write(tmp_path / "t.step", lambda o: _tube(o, (0, 0, 0, 400, 20, 20), (-1, 2, 2, 402, 16, 16)))
    f = _faces(p)
    st = _study([("t", p)], [_fixed_x0("t", f)], [{"type": "force", "body": "t", "faces": [_plane(f, 0, 400)], "vector_n": [0, 0, -100]}],
                size=10)
    st["geometry_prep"] = {"beams": ["t"]}
    res = analysis.run("fea", st)
    E, I = materials.get("45-QT")["elastic_modulus_mpa"], (20 ** 4 - 16 ** 4) / 12
    assert _umax(res) == pytest.approx(100 * 400 ** 3 / (3 * E * I), rel=0.03)
    assert "box" in res["data"]["geometry"]["prepared"][0]


def test_beam_l_frame_two_tubes(tmp_path):
    """两根方管焊成 L 形（实体里用绑定连）抽梁：轴线在角上连到交点；端部位移对结构力学手算 ≤ 3 %，对实体模型 ≤ 5 %
    （实体多了接头处薄壁的局部柔度，梁模型没有，差约 3 %）"""
    _need_fea()
    import math

    from analysis.common import materials

    h = _write(tmp_path / "h.step", lambda o: _tube(o, (0, 0, 0, 300, 20, 20), (-1, 2, 2, 302, 16, 16)))
    v = _write(tmp_path / "v.step", lambda o: _tube(o, (280, 0, 20, 20, 20, 280), (282, 2, 19, 16, 16, 282)))
    fh, fv = _faces(h), _faces(v)

    def st(prep, size):
        s = _study([("H", h), ("V", v)], [_fixed_x0("H", fh)],
                   [{"type": "force", "body": "V", "faces": [_plane(fv, 2, 300)], "vector_n": [50, 0, 0]}],
                   [{"type": "bonded", "a": {"body": "V", "faces": [_plane(fv, 2, 20)]}, "b": {"body": "H", "faces": [_plane(fh, 2, 20)]}}],
                   size=size)
        if prep:
            s["geometry_prep"] = {"beams": ["H", "V"]}
        return s
    beam = analysis.run("fea", st(True, 10))
    assert "1 处绑定变成刚接" in beam["data"]["geometry"]["prepared"][0]
    E, I, P, a, b = materials.get("45-QT")["elastic_modulus_mpa"], (20 ** 4 - 16 ** 4) / 12, 50.0, 290.0, 290.0
    dx = P * b ** 3 / (3 * E * I) + P * b * b * a / (E * I)          # 竖杆悬臂 + 角点转角 θ = Pba/EI 带来的水平位移
    dz = P * b * a * a / (2 * E * I)                                  # 横杆受弯矩 Pb，角点下沉
    assert _umax(beam) == pytest.approx(math.hypot(dx, dz), rel=0.03)
    assert _umax(beam) == pytest.approx(_umax(analysis.run("fea", st(False, 2.0))), rel=0.05)


# ---------------------------------------------------------------- PR ⑤：对称切割、切分


def _plate_sym_study(p, size, sym=False, force=(4000, 0, 0)):
    f = _faces(p)
    st = _study([("b", p)], [_fixed_x0("b", f)],
                [{"type": "force", "body": "b", "faces": [_plane(f, 0, 100)], "vector_n": list(force)}], size=size,
                probes=[{"id": "tip", "point_mm": [100, 20, 2.5]}])
    st["mesh"]["refine_faces"] = [x["id"] for x in f if x["kind"] == "cylinder"]       # 孔壁加密：两套网格在孔边都够细
    if sym:
        st["geometry_prep"] = {"symmetry_cut": {"planes": [{"point_mm": [0, 20, 0], "normal": [0, 1, 0]},
                                                           {"point_mm": [0, 0, 2.5], "normal": [0, 0, 1]}]}}
    return st


def test_symmetry_quarter_plate_with_hole(tmp_path):
    """带孔板受拉（对 y = 20、z = 2.5 两个面对称）切四分之一：孔壁加密后孔边最大应力对整件 ≤ 1 %、端部位移 ≤ 0.5 %；
    固定端反力写回整件 = −4000 N"""
    _need_fea()
    p = _plate(tmp_path, "symplate")
    q = analysis.run("fea", _plate_sym_study(p, 1.5, sym=True))
    assert q["status"] == "ok", q["messages"]
    full = analysis.run("fea", _plate_sym_study(p, 1.5))
    sq, sf = q["data"]["steps"][0], full["data"]["steps"][0]
    assert q["data"]["geometry"]["symmetry"]["factor"] == 4
    fix = next(r for r in sq["support_reactions"] if r["type"] == "fixed")
    assert fix["full_model_force_n"][0] == pytest.approx(-4000, rel=1e-3)
    tip = [next(x for x in s["probes"] if x["id"] == "tip")["u_mm"][0] for s in (sq, sf)]
    assert tip[0] == pytest.approx(tip[1], rel=0.005)
    assert sq["vm_max_mpa"] == pytest.approx(sf["vm_max_mpa"], rel=0.01)


def test_symmetry_refuses_asymmetric_load(tmp_path):
    """力带了垂直于对称面的分量：不切，写明载荷不对称"""
    _need_fea()
    p = _plate(tmp_path, "symplate2")
    res = analysis.run("fea", _plate_sym_study(p, 2.0, sym=True, force=(4000, 500, 0)))
    assert res["status"] != "ok" and any("不对称" in m for m in res["messages"]), res["messages"]


def test_split_pressure_on_half_top(tmp_path):
    """方块 100×20×10 在 x = 50 处切分：压力只加在左半个顶面上，合力 = p × 50 × 20（支承反力对上）；面号以切分后的几何为准"""
    _need_fea()
    from analysis.fea import geometry as G
    from analysis.fea import geomprep

    p = _write(tmp_path / "blk.step", lambda o: o.addBox(0, 0, 0, 100, 20, 10))
    split = geomprep.split_step(p, [([50, 0, 0], [1, 0, 0])], tmp_path / "blk_split.step")
    fs = G.faces(str(split))[0]
    left_top = next(f["id"] for f in fs if f["kind"] == "plane" and abs(f["center"][2] - 10) < 1e-6 and f["center"][0] < 50)
    bottom = [f["id"] for f in fs if f["kind"] == "plane" and abs(f["center"][2]) < 1e-6]
    st = _study([("b", p)], [{"type": "fixed", "body": "b", "faces": bottom}],
                [{"type": "pressure", "body": "b", "faces": [left_top], "value_mpa": 0.5}], size=4.0)
    st["geometry_prep"] = {"splits": [{"body": "b", "plane": {"point_mm": [50, 0, 0], "normal": [1, 0, 0]}}]}
    res = analysis.run("fea", st)
    assert res["status"] == "ok", res["messages"]
    rz = sum(r["force_n"][2] for r in res["data"]["steps"][0]["support_reactions"])
    assert rz == pytest.approx(0.5 * 50 * 20, rel=1e-3)

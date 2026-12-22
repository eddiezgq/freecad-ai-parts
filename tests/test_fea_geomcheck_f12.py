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

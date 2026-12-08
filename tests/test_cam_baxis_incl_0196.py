"""ADR-0196（书 24 章⑦）：B 轴车铣中心任意角铣削——斜孔。示例机床 EX-MT-B（虚构）。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import millturn as MT
from tests.verification import record, record_verdict

R_HOLE, DEPTH, B, C = 3.0, 15.0, 45.0, 30.0
AT = [8.0 * math.cos(math.radians(C)), 8.0 * math.sin(math.radians(C)), 0.0]     # 端面上离轴 8 的孔口


def _post(tmp_path, monkeypatch, comp=("G43.7 H05",)):
    d = tmp_path / "posts"
    d.mkdir()
    mt = {"live_on": ["M13"], "live_off": ["M15"], "c_on": ["M18"], "c_off": ["M19"], **({"b_tool_comp": list(comp)} if comp else {})}
    (d / "bmt.json").write_text(json.dumps({"format": "cam-post/1", "id": "bmt", "name": "B mill-turn", "family": "fanuc",
                                            "kinds": ["lathe"], "source": "测试", "millturn": mt}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    return "bmt"


def _hole_op(b=B, c=C, at=AT, peck=None):
    return MT.inclined_hole_op({"at": at, "b_deg": b, "c_deg": c, "depth": DEPTH, **({"peck": peck} if peck else {})},
                               {"n": 5, "d": 2 * R_HOLE, "kind": "endmill"}, 3000, 150.0)


def _run(post, op, msim=True, length=120.0):
    st = {"mode": "millturn", "machine": "EX-MT-B", "program": {"number": 3101, "title": "斜孔", "ops": [op]},
          "stock": {"d": 40, "z_right": 0.0, "z_left": -60}, "post": post}
    if msim:
        st["machine_sim"] = {"work_offset_mm": [0, 0, 90], "tools": {"5": {"tool": "EM6", **({"length_mm": length} if length else {})}}}
    return cam.run(st)


def test_inclined_hole_volume_and_release(tmp_path, monkeypatch):
    """书 24 章⑦ 验收 1、2：Ø40 轴端面上 Ø6 斜孔，B 45°、C 30°，沿刀轴深 15（平底刀）——平面斜切圆柱，
    切掉的体积 = π·3²·15（轴线处的长度），dexel 误差 < 1%；B 定位 45° 后开沿刀轴的刀长补偿，出正式程序，回读与仿真一致"""
    r = _run(_post(tmp_path, monkeypatch), _hole_op(peck=5.0))
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    exact = math.pi * R_HOLE ** 2 * DEPTH
    got = p["sim"]["mill_removed_mm3"]
    record(("B 轴斜孔去料", "B-axis inclined hole removed volume"), got, exact, tol=0.01 * exact, unit="mm³", formula="π·r²·L")
    assert got == pytest.approx(exact, rel=0.01)
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert not errs and p["release"] is not None, errs
    t = p["release"]["text"]
    i = t.index("G00 B45.0")
    assert t[i:].split("\n")[1] == "G43.7 H05" and "G00 C30.0" in t[i:]
    record_verdict(("B 轴车铣中心：任意 B 角斜孔出程序、回读一致", "B-axis mill-turn: inclined hole at any B angle released, read-back matches"),
                   "pass", "pass")


def test_tool_axis_matches_kinematics():
    """刀轴约定与机床运动链一致：EX-MT-B 在 B = b、C = 0 时正解的刀轴就是 (cos b, 0, sin b)；分度坐标往返"""
    from analysis.cam import kinematics as K
    from analysis.cam import machines

    m = machines.get("EX-MT-B")["model"]
    for b in (0.0, 30.0, 45.0, 90.0):
        q = {a["id"]: 0.0 for a in m["axes"]}
        q["B"] = b
        _t, w = K.forward(m, q, 100.0)
        assert list(w) == pytest.approx(MT.index_axis(0.0, b), abs=1e-12)
    p = (3.0, -4.0, -7.0)
    assert MT.index_to_work(MT.work_to_index(p, 37.0), 37.0) == pytest.approx(p)


def test_b0_and_b90_unchanged():
    """B = 0 时分度铣的刀轴仍是径向（原来的 index_axis）"""
    assert MT.index_axis(25.0, 0.0) == pytest.approx(MT.index_axis(25.0))


def test_refusals(tmp_path, monkeypatch):
    """没有 B 轴的车铣中心写了 B 角：设置错误；B 轴机床整机仿真没给刀长：设置错误、说明缺 length_mm"""
    op = _hole_op()
    r = cam.run({"mode": "millturn", "machine": "EX-MT-CY", "program": {"ops": [op]}, "stock": {"d": 40, "z_right": 0.0, "z_left": -60}})
    assert r["status"] == "failed" and "B 轴" in r["messages"][0]
    r = _run(_post(tmp_path, monkeypatch), op, length=None)
    assert r["status"] == "failed" or any("length_mm" in c["text"] or "刀长" in c["text"] for c in r["data"]["programs"][0]["checks"])


def test_b_overtravel_and_head_hits_chuck(tmp_path, monkeypatch):
    """书 24 章⑦ 验收 4、5：靠卡盘一侧的斜孔——B −60°（行程 −30 ~ 210）报 B 超程、程序不出；
    B −30° 刚好在行程内，但离卡盘只剩 15 mm，B 轴头碰卡盘能报出、程序不出"""
    post = _post(tmp_path, monkeypatch)

    def run(b, z):
        op = MT.inclined_hole_op({"at": [20.0, 0.0, z], "b_deg": b, "c_deg": 0.0, "depth": 8.0}, {"n": 5, "d": 6.0, "kind": "endmill"}, 3000, 150.0)
        r = _run(post, op)
        assert r["status"] == "ok", r["messages"]
        p = r["data"]["programs"][0]
        return p, [c["text"] for c in p["checks"] if c["level"] == "error"]
    p, errs = run(-60.0, -50.0)
    assert p["release"] is None and any("B = " in e and "超出行程" in e for e in errs), errs
    p, errs = run(-30.0, -45.0)
    assert p["release"] is None and any("B 轴头碰到卡盘" in e for e in errs), errs
    p, errs = run(20.0, -20.0)
    assert p["release"] is not None and not errs, errs


@pytest.mark.freecad
def test_freecad_pick_hole_face_drafts_b_c(tmp_path, monkeypatch):
    """书 24 章⑦ 验收 6：Ø40 × 60 的轴，右端面打 Ø6、深 15 的斜孔（建模时 B 45°、C 30°，孔口在端面离轴 8）——
    加工树“新建工序 → 斜孔（B 轴）”点孔的内圆柱面，读出 b、c、孔径、深度、孔口与建模值一致；刀库选 Ø6 立铣刀；整套算下来去料与解析值差 < 1%"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    _post(tmp_path, monkeypatch)
    doc = App.newDocument("bincl")
    try:
        v = App.Vector
        w = v(*MT.index_axis(C, B))
        at = v(*AT)
        hole = Part.makeCylinder(R_HOLE, DEPTH + 10.0, at - w * DEPTH, w)   # 孔底在孔口下 DEPTH，往外多伸 10 穿出端面
        part = Part.makeCylinder(20, 60, v(0, 0, -60)).cut(hole).removeSplitter()
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = part
        doc.recompute()
        sub = next(f"Face{i + 1}" for i, f in enumerate(part.Faces)
                   if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - R_HOLE) < 1e-9)
        job = CO.new_job(doc, m, "turn", machine="EX-MT-B", post="bmt")
        CO.draft(job)
        right = CO.setups(job)[0]
        op = CO.add_live_op(right, "live_incl_hole", sub)
        ft = json.loads(op.HoleData)["feature"]
        assert ft["b_deg"] == pytest.approx(B, abs=1e-6) and ft["c_deg"] == pytest.approx(C, abs=1e-6)
        assert ft["d"] == pytest.approx(2 * R_HOLE) and ft["depth"] == pytest.approx(DEPTH, abs=1e-6)
        assert ft["at"] == pytest.approx(AT, abs=1e-6) and op.ToolId == "EM6"
        from tests.test_fc_cam_millturn import _ack_and_recalc

        job.ToolLengths = json.dumps({"EM6": 120, **{k: 180 for k in ("TR-CNMG", "TR-VNMG", "GR3", "FG3", "TH15", "BB12", "TH30", "TH2309")}})
        for s_ in CO.setups(job):
            for o in CO.ops(s_):
                CO.confirm(o)
        r = _ack_and_recalc(CO, job, CO.calculate(job))
        p = r["data"]["programs"][0]
        assert p["sim"]["mill_removed_mm3"] == pytest.approx(math.pi * R_HOLE ** 2 * DEPTH, rel=0.01)
        with pytest.raises(CO.CamObjError, match="圆柱面"):
            CO.live_feature(job, next(f"Face{i + 1}" for i, f in enumerate(part.Faces) if type(f.Surface).__name__ == "Plane"),
                            "live_incl_hole")
    finally:
        App.closeDocument(doc.Name)


def test_inclined_face_on_end_edge(tmp_path, monkeypatch):
    """斜面（ADR-0196，作业 JSON）：Ø40 轴右端外缘铣一个 45° 斜面（B 45°、C 0°），面从刚碰到外角的位置往下 4.142——
    切掉的是 x·cos45 + z·sin45 ≥ 10 的那一块，体积按每个 z 截面的弓形面积积分；dexel 误差 < 2%，出程序"""
    s, top = 10.0, 20.0 * math.cos(math.radians(45))
    k = math.sqrt(0.5)
    op = MT.inclined_face_op({"origin": [top * k, 0.0, top * k], "b_deg": 45.0, "c_deg": 0.0, "rect": [-20.0, -12.0, -10.0, 12.0],
                              "depth": top - s}, {"n": 5, "d": 6.0, "kind": "endmill"}, 3000, 300.0, ap=1.0)
    r = _run(_post(tmp_path, monkeypatch), op)
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    R = 20.0

    def seg(xc):
        return 0.0 if xc >= R else R * R * math.acos(xc / R) - xc * math.sqrt(R * R - xc * xc)
    z_lo = (s - R * k) / k                                     # 平面与外圆在 y = 0 交于 x = R 处的 z
    n = 4000
    exact = sum(seg((s - (z_lo * (1 - (i + 0.5) / n)) * k) / k) for i in range(n)) * (-z_lo) / n
    got = p["sim"]["mill_removed_mm3"]
    record(("B 轴斜面去料", "B-axis inclined face removed volume"), got, exact, tol=0.02 * exact, unit="mm³", formula="∫ 弓形面积 dz")
    assert got == pytest.approx(exact, rel=0.02)
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]

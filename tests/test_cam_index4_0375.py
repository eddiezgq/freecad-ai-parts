"""ADR-0375：四轴分度（对标清单 A13）——立加加数控转台（A 轴）、数控系统没开倾斜面（G68.2）时，倾斜面工序写
“转台转到 A 角 + 转过以后的普通三轴坐标”。示例机床 EX-VMC4A（虚构）。
修之前：没有四轴立加（EX-VMC4A 不存在，各项红）；修之后绿。"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import machine_model as MM
from analysis.cam import machines, postproc, sim
from tests.verification import record, record_verdict

EX = Path(__file__).resolve().parents[1] / "examples" / "wenquest-cam" / "04-four-faces-32" / "build.py"
MILL_POSTS = sorted(k for k, v in postproc.posts().items() if v["mill"])


def _ex():
    spec = importlib.util.spec_from_file_location("wq_ex4_i4", EX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _setup(machine, post="fanuc", faces=(1, 3), center=None, drill=False):
    """例子 4 的四斜面块只铣 +Y、−Y 两个 30° 斜面（法向在 YZ 平面里，A 轴转得到）；drill：+Y 斜面上再钻三个孔（G81）"""
    s = _ex().setup("plane")
    s.pop("tilt_output")
    s.update(machine=machine, post=post)
    ops = s["program"]["ops"]
    s["program"]["ops"] = [ops[i] for i in faces]
    if drill:
        s["program"]["ops"].append({"tool": {"n": 2, "d": 6.8, "kind": "drill"}, "spindle": {"rpm": 2000}, "safe": 10.0, "title": "孔",
                                    "frame": ops[1]["frame"], "moves": [{"t": "drill", "x": x, "y": -6, "z": -4, "r": 2, "f": 120} for x in (-20, 0, 20)]})
        s["machine_sim"]["tools"]["2"] = {"tool": "DR6.8", "length_mm": 110}
    if center is not None:
        s["index_center_mm"] = center
    return s


def _work_path(p, machine, center=None):
    m = machines.get(machine)
    if center is not None:
        m = {**m, "index_center_mm": center}
    return np.array([x["b"] for x in sim.parse(p["gcode"], m)["moves"] if x["t"] != "rapid"])


def test_machine_is_four_axis():
    m4, m5 = machines.model("EX-VMC4A"), machines.model("EX-5AX-AC")
    assert MM.is_four_axis(m4) and MM.index_axis(m4)["id"] == "A"
    assert not MM.is_four_axis(m5) and MM.index_axis(m5) is None and MM.index_axis(machines.model("EX-VMC")) is None
    assert machines.get("EX-VMC4A")["rotary"] == ["A"]


def test_sim_reads_table_rotation():
    """只转转台的段：之后的程序坐标是转台转过以后的——A90 后程序点 (0, 0, 10) 是工件上 (0, 10, 0)，刀轴在工件里是 +Y；A0 取消"""
    lines = ("G21 G17 G90 G94", "T1 M06", "G54", "S1000 M03", "G91 G28 Z0.0", "G90", "G00 A90.0", "G43 Z20.0 H01",
             "G00 X0.0 Y0.0", "G01 Z10.0 F100.0", "G91 G28 Z0.0", "G90", "G00 A0.0", "G00 X0.0 Y0.0 Z20.0", "G01 Z10.0", "M30")
    g = "\n".join(lines)
    mv = [x for x in sim.parse(g, machines.get("EX-VMC4A"))["moves"] if x["t"] == "feed"]
    assert mv[0]["b"] == pytest.approx((0.0, 10.0, 0.0), abs=1e-9) and mv[0]["axis"] == pytest.approx((0.0, 1.0, 0.0), abs=1e-12)
    assert mv[1]["b"] == pytest.approx((0.0, 0.0, 10.0), abs=1e-9) and mv[1].get("axis") is None


def test_indexed_matches_g68_program():
    """±Y 两个 30° 斜面：四轴分度程序（G00 A30 / A−30 + 三轴坐标，不写 G68.2）与五轴 G68.2 程序在工件坐标里的切削刀路一致
    （< 0.001 mm，坐标 3 位小数）；去料与两条三角柱的解析体积差 < 0.5%；整机仿真通过"""
    pa = cam.run(_setup("EX-5AX-AC"))["data"]["programs"][0]
    pb = cam.run(_setup("EX-VMC4A"))["data"]["programs"][0]
    assert pb["release"] is not None, [c["text"] for c in pb["checks"] if c["level"] == "error"]
    t = pb["release"]["text"]
    assert "G68.2" not in t and "G00 A30.0" in t and "G00 A-30.0" in t
    assert any("G54 的 Y、Z 要对到 A 轴中心线上" in c["text"] for c in pb["checks"])
    a, b = _work_path(pa, "EX-5AX-AC"), _work_path(pb, "EX-VMC4A")
    assert a.shape == b.shape and len(a) == 24
    dev = float(np.abs(a - b).max())
    record(("四轴分度程序与 G68.2 程序切削刀路差", "4-axis indexed vs G68.2 cutting path difference"), dev, 0.0, tol=1e-3, unit="mm",
           formula="逐段终点（工件坐标）")
    assert dev < 1e-3
    tn = math.tan(math.radians(30.0))
    exact = 2 * (0.5 * 10 * 10 * tn * 80)
    assert pb["sim"]["removed_mm3"] == pytest.approx(exact, rel=5e-3)
    assert pb["machine_sim"]["status"] == "pass"
    record_verdict(("四轴分度程序与倾斜面程序等价", "4-axis indexed program equals the tilted-plane program"), "pass", "pass")


def test_axis_off_work_zero_and_drill_cycles():
    """A 轴线不过工件零点（index_center_mm = [0, 0, −15]）、斜面上钻孔：刀路（含三个孔）照样与 G68.2 程序一致"""
    c = [0.0, 0.0, -15.0]
    pa = cam.run(_setup("EX-5AX-AC", drill=True))["data"]["programs"][0]
    pb = cam.run(_setup("EX-VMC4A", center=c, drill=True))["data"]["programs"][0]
    assert pb["release"] is not None, [x["text"] for x in pb["checks"] if x["level"] == "error"]
    a, b = _work_path(pa, "EX-5AX-AC"), _work_path(pb, "EX-VMC4A", c)
    assert a.shape == b.shape and float(np.abs(a - b).max()) < 1e-3


@pytest.mark.parametrize("post", MILL_POSTS)
def test_all_mill_posts_release(post):
    """12 家铣削后处理都出得了正式程序（回读与仿真程序逐段一致），转台写成 A30 / A−30（海德汉 L A+30 R0 FMAX）"""
    p = cam.run(_setup("EX-VMC4A", post=post))["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    want = ("L A+30.0 R0 FMAX", "L A-30.0 R0 FMAX") if post == "heidenhain" else \
        (("G0 A30.0", "G0 A-30.0") if post.startswith("siemens") else ("G00 A30.0", "G00 A-30.0"))
    assert all(w in t for w in want)


def test_unreachable_face_and_plane_option():
    """法向不垂直于 A 轴的面（+X 斜面）报设置错误；这台机床没开倾斜面，写 tilt_output = plane 也报"""
    r = cam.run(_setup("EX-VMC4A", faces=(0, 1)))
    assert r["status"] == "failed" and "四轴分度只能加工法向垂直于 A 轴的面" in r["messages"][0]
    r = cam.run({**_setup("EX-VMC4A"), "tilt_output": "plane"})
    assert r["status"] == "failed" and "没开倾斜面功能" in r["messages"][0]


@pytest.mark.freecad
def test_freecad_job_index_center():
    """FreeCAD：EX-VMC4A 的铣削作业，点斜面建倾斜面装夹、加型腔铣，仿真程序写 A60（草稿工序未确认，不出正式程序）；作业 IndexCenter 进设置"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camindex4")
    try:
        blk = Part.makeBox(60, 40, 30, App.Vector(-30, -20, -30))
        cut = Part.makeBox(80, 40, 40, App.Vector(-40, 0, 0))
        cut.rotate(App.Vector(0, 10, 0), App.Vector(1, 0, 0), 30)         # 绕 X 转 30°：+Y 边上切出一个斜面
        m = doc.addObject("Part::Feature", "Wedge")
        m.Shape = blk.cut(cut.translated(App.Vector(0, 10, -5.773502692)))
        doc.recompute()
        face = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces)
                    if abs(f.normalAt(0, 0).x) < 1e-9 and 0.1 < f.normalAt(0, 0).y < 0.9 and f.normalAt(0, 0).z > 0)
        job = CO.new_job(doc, m, "mill", machine="EX-VMC4A", post="fanuc")
        s = CO.new_tilt_setup(job, face)
        assert json.loads(s.Frame)["z"][0] == pytest.approx(0.0, abs=1e-9)
        CO.add_op(s, "pocket")
        doc.recompute()
        assert "index_center_mm" not in CO.build_setup(job)
        job.IndexCenter = App.Vector(0, 0, -15)
        assert CO.build_setup(job)["index_center_mm"] == [0.0, 0.0, -15.0]
        job.IndexCenter = App.Vector(0, 0, 0)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert "G68.2" not in p["gcode"] and "G00 A60.0" in p["gcode"].splitlines()      # 斜面法向 (0, sin60, cos60) → A60
    finally:
        App.closeDocument(doc.Name)

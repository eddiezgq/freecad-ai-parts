"""问渠CAM 双主轴接料前的动力刀工序（ADR-0106 F4）：主主轴一侧（右端）车完后铣键槽，再接料、切断、背面车削，一个正式程序；
铣削排在副主轴接料、切断之前。副主轴一侧（背面）的动力刀工序（ADR-0151）：C 角、Y、极坐标按副主轴自己的坐标换算。示例机床 EX-MT-TS（虚构）。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import millturn as MT
from tests.test_cam_millturn_c2b import _keyway_volume
from tests.test_cam_twin_c4b import PART, TWIN
from tests.verification import record_verdict

MILLTURN = {"live_on": ["M13"], "live_off": ["M15"], "c_on": ["M18"], "c_off": ["M19"]}
SIM = {**PART["machine_sim"], "tools": {**PART["machine_sim"]["tools"], "10": {"tool": "EM6", "length_mm": 40}}}


def _key():
    return [{"tool": {"n": 10, "d": 6.0}, "spindle": {"rpm": 3000}, "title": "键槽", "interp": {"cyl": 18.0},
             "moves": MT.keyway_moves(90.0, 18.0, 2.0, -5.0, -20.0, 6, 2, 200, 100)}]


@pytest.fixture()
def tw(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    (d / "tw.json").write_text(json.dumps({"format": "cam-post/1", "id": "tw", "name": "twin", "family": "fanuc", "kinds": ["lathe"],
                                           "source": "测试", "twin": TWIN, "millturn": MILLTURN}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    return "tw"


def test_twin_with_live_keyway_on_main_side(tw):
    """右端 Ø36 上 90° 方向键槽（宽 6、深 2、z −5 ~ −20）：铣掉的体积与积分值差 < 1%；整机仿真无碰撞；
    正式程序一个，键槽（G07.1 C18.0）在副主轴同步（M210）、夹紧（M220）之前；回读与仿真一致"""
    r = cam.run({**PART, "post": tw, "live_ops": {"right": _key()}, "machine_sim": SIM})
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert right["sim"]["mill_removed_mm3"] == pytest.approx(_keyway_volume(r=18.0, r_bot=16.0, w=6.0, L=15.0), rel=0.01)
    assert not [c["text"] for c in right["checks"] if c["level"] == "error"]
    assert right["release"] is not None and left["release"] is None and right["twin"]["readback"] == "ok"
    t = right["release"]["text"].split("\n")
    i_mill, i_sync, i_clamp = (next(k for k, ln in enumerate(t) if w in ln) for w in ("G07.1 C18.0", "M210", "M220"))
    assert i_mill < i_sync < i_clamp
    record_verdict(("双主轴：主主轴一侧车完铣键槽，再接料、切断、背面车削，一个程序；去料与积分值一致",
                    "twin spindle: keyway milled on the main-spindle side before transfer, parting and back turning in one program; removed volume matches the integral"),
                   "pass", "pass")


def _back_key():
    return [{"tool": {"n": 10, "d": 6.0}, "spindle": {"rpm": 3000}, "title": "背面键槽", "interp": {"cyl": 15.0},
             "moves": MT.keyway_moves(90.0, 15.0, 2.0, -5.0, -20.0, 6, 2, 200, 100)}]


BACK_SIM = {**SIM, "tools": {**SIM["tools"], "20": {"tool": "EM6", "length_mm": 40}}}


@pytest.mark.parametrize("s", [1, -1])
def test_sub_side_transform_geometry(s):
    """ADR-0151 的换算：模型上一点 (X, Y) 在调头坐标里是 (−X, Y)；换算后的副主轴坐标按副主轴 C 轴的约定落回机床，应正好是 (X, Y)
    （交接只沿 Z 平移、不转）。s = +1：副主轴坐标 X = 机床 X、Y = −机床 Y（ISO）；s = −1：Y = 机床 Y"""
    from analysis.cam.postproc import sub_live_ops

    for X, Y in ((7.0, 3.0), (-4.0, 9.0), (0.0, -6.0), (5.0, 0.0)):
        # 极坐标插补：程序 X 是直径，C 是平面上另一个直角坐标（mm）
        (op,) = sub_live_ops([{"interp": "polar", "moves": [{"t": "feed", "x": -2 * X, "c": Y, "z": -1.0}]}], s)
        u, v = op["moves"][0]["x"] / 2, op["moves"][0]["c"]          # 副主轴坐标 → 机床：ISO 时 Y 取反
        assert (u, -v if s == 1 else v) == pytest.approx((X, Y))
        # 圆柱插补：C 是角度；副主轴坐标里的角度换回机床角度（ISO 绕 −Z，取负）
        r = math.hypot(X, Y) or 1.0
        th = math.degrees(math.atan2(Y, -X)) % 360
        (op,) = sub_live_ops([{"interp": {"cyl": r}, "moves": [{"t": "feed", "x": 2 * r, "c": th, "z": -1.0}]}], s)
        a = math.radians(op["moves"][0]["c"] * (-1 if s == 1 else 1))
        assert (r * math.cos(a), r * math.sin(a)) == pytest.approx((X, Y) if X or Y else (1.0, 0.0), abs=1e-9)
        # C 分度 + Y 轴铣：分度角同圆柱，Y 取反
        (op,) = sub_live_ops([{"interp": {"index": th}, "moves": [{"t": "feed", "x": 10.0, "y": Y, "z": -1.0}]}], s)
        a = math.radians(op["interp"]["index"] * (-1 if s == 1 else 1))
        assert (r * math.cos(a), r * math.sin(a)) == pytest.approx((X, Y) if X or Y else (1.0, 0.0), abs=1e-9)
        assert op["moves"][0]["y"] == -Y


def test_twin_live_keyway_on_sub_side(tw):
    """背面 Ø30 上 90° 方向键槽（宽 6、深 2、z′ −5 ~ −20）：铣掉的体积与积分值差 < 1%；无错误；一个正式程序，回读一致；
    键槽在切到副主轴（G14）之后，C 角是 90 + 180 = 270（EX-MT-TS 副主轴 C2 绕 −Z，ISO），Z 取反；检查清单提示首件核对相对角度"""
    r = cam.run({**PART, "post": tw, "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key()}, "machine_sim": BACK_SIM})
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert left["sim"]["mill_removed_mm3"] == pytest.approx(_keyway_volume(r=15.0, r_bot=13.0, w=6.0, L=15.0), rel=0.01)
    assert not [c["text"] for p in (right, left) for c in p["checks"] if c["level"] == "error"]
    assert any("相对角度" in c["text"] for c in left["checks"])
    assert right["release"] is not None and right["twin"]["readback"] == "ok"
    t = right["release"]["text"].split("\n")
    i_sub, i_mill = next(k for k, ln in enumerate(t) if ln.strip() == "G14"), next(k for k, ln in enumerate(t) if "G07.1 C15.0" in ln)
    assert i_sub < i_mill and t[i_mill + 2].startswith("G00 X34.0 C270.0 Z5.0"), t[i_mill:i_mill + 4]
    record_verdict(("双主轴：副主轴一侧车完铣键槽，C 角按副主轴坐标换算（C′ + 180°），一个程序；去料与积分值一致",
                    "twin spindle: keyway milled on the sub-spindle side with C converted to the sub-spindle frame (C' + 180 deg), one program; removed volume matches the integral"),
                   "pass", "pass")


def test_sub_side_live_refusals(tw, tmp_path, monkeypatch):
    """背面动力刀：缺 back_tools 不出程序；机床没写副主轴 C 轴、两个刀架的机床作业不算；西门子没写变换组号不出，都写明原因"""
    r = cam.run({**PART, "post": tw, "live_ops": {"left": _back_key()}, "machine_sim": BACK_SIM})
    assert r["status"] == "ok" and r["data"]["programs"][0]["release"] is None
    assert any("back_tools" in c["text"] and "T10" in c["text"] for c in r["data"]["programs"][1]["checks"])

    from analysis.cam import machines as M

    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path / "machines"))
    m = M.copy_model("EX-MT-TS", "MY-TS", "无副主轴 C 轴")
    m["sub_spindle"].pop("c_axis")
    m["axes"] = [a for a in m["axes"] if a["id"] != "C2"]
    M.save_model(m)
    r = cam.run({**PART, "machine": "MY-TS", "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key()}})
    assert r["status"] == "failed" and "副主轴的 C 轴" in r["messages"][0]

    r = cam.run({**PART, "machine": "EX-MT-TT", "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key()}})
    assert r["status"] == "failed" and "两个刀架" in r["messages"][0]

    from analysis.cam import postproc

    with pytest.raises(postproc.ReleaseError, match="sub_trafo.tracyl"):      # 西门子没写变换组号（ADR-0192）
        postproc.render_twin({"ops": []}, {"ops": _back_key()}, {"axis": "B", "home": 0.0}, {"home": (250.0, 150.0)}, "siemens", None)


def test_live_ops_before_parting():
    """车铣工序合并：铣削排在切断之前，其余车削之后"""
    from analysis.cam import _with_live

    ops = [{"title": "粗车"}, {"title": "精车"}, {"title": "切断", "part": True}]
    assert [o["title"] for o in _with_live(ops, [{"title": "键槽"}])] == ["粗车", "精车", "键槽", "切断"]


SIE_TWIN = {**TWIN, "sub_select": ["SETMS(2)"], "main_select": ["SETMS(1)"]}
SIE_MT = {"live_on": ["M3"], "live_off": ["M5"], "c_on": ["SPOS[1]=0"], "c_off": ["M15"]}


def _sie_post(tmp_path, monkeypatch, sub_trafo):
    d = tmp_path / "sposts"
    d.mkdir()
    tw_ = {**SIE_TWIN, **({"sub_trafo": sub_trafo} if sub_trafo is not None else {})}
    (d / "stw.json").write_text(json.dumps({"format": "cam-post/1", "id": "stw", "name": "sie twin", "family": "siemens", "kinds": ["lathe"],
                                            "source": "测试", "twin": tw_, "millturn": SIE_MT}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    return "stw"


def test_siemens_live_keyway_on_sub_side(tmp_path, monkeypatch, tw):
    """ADR-0192：西门子背面键槽——写了 twin.sub_trafo 能出、回读一致，程序里 TRACYL(30.0, 2)；
    C 角与 FANUC 程序同一换算（展开弧长换回角度 = 270）"""
    fan = cam.run({**PART, "post": tw, "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key()}, "machine_sim": BACK_SIM})
    cid = _sie_post(tmp_path, monkeypatch, {"transmit": 2, "tracyl": 2})
    r = cam.run({**PART, "post": cid, "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key()}, "machine_sim": BACK_SIM})
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert not [c["text"] for p in (right, left) for c in p["checks"] if c["level"] == "error"]
    assert right["release"] is not None and right["twin"]["readback"] == "ok"
    t = right["release"]["text"].split("\n")
    i_sub, i_cyl = t.index("SETMS(2)"), t.index("TRACYL(30.0, 2)")
    assert i_sub < i_cyl and t[i_cyl + 1] == "G19"
    first = next(ln for ln in t[i_cyl:] if ln.startswith("G0 X"))
    y = float(next(w for w in first.split() if w.startswith("Y"))[1:])
    assert y * 360 / (math.pi * 30.0) == pytest.approx(270.0, abs=1e-3)
    assert "G07.1 C15.0" in fan["data"]["programs"][0]["release"]["text"]
    assert any("sub_trafo" in c["text"] for c in left["checks"])
    record_verdict(("西门子双主轴：副主轴一侧铣键槽用第 2 组 TRACYL，C 角按副主轴坐标换算，回读一致",
                    "Siemens twin spindle: sub-spindle keyway with TRACYL data set 2, C converted to the sub-spindle frame, read-back matches"),
                   "pass", "pass")


@pytest.mark.parametrize("trafo", [None, {"transmit": 2}])
def test_siemens_sub_side_needs_trafo_set(tmp_path, monkeypatch, trafo):
    """没写 sub_trafo、只写了 transmit 而背面是圆柱面铣：不出，写明 twin.sub_trafo.tracyl"""
    cid = _sie_post(tmp_path, monkeypatch, trafo)
    r = cam.run({**PART, "post": cid, "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key()}, "machine_sim": BACK_SIM})
    right = r["data"]["programs"][0]
    assert right["release"] is None and any("sub_trafo.tracyl" in c["text"] for c in right["checks"])


def test_siemens_sub_index_axis_name():
    """分度铣写机床文件里副主轴 C 轴的名字（C2=…），端面写 TRANSMIT(n)；回读 C2= 换回 C"""
    from analysis.cam import post, postproc

    op = {"tool": {"n": 10}, "spindle": {"rpm": 1000}, "title": "x", "interp": {"index": 270.0}, "c_name": "C2",
          "moves": [{"t": "feed", "x": 10.0, "y": 1.0, "z": -1.0, "f": 100}]}
    lines = post.millturn_lines_siemens(op, (200.0, 100.0), SIE_MT)
    assert "G0 C2=270.0" in lines
    op2 = {**op, "interp": "polar", "trafo_n": 2, "moves": [{"t": "feed", "x": 10.0, "c": 1.0, "z": -1.0, "f": 100}]}
    assert "TRANSMIT(2)" in post.millturn_lines_siemens(op2, (200.0, 100.0), SIE_MT)
    back = postproc.to_fanuc("G0 C2=270.0\nTRANSMIT(2)\nTRAFOOF\nTRACYL(30.0, 2)\nTRAFOOF\nM30", "siemens", True)
    assert "C270.0" in back and back.count("G12.1") == 1 and "G07.1 C15" in back

"""问渠CAM 真实五轴机床（ADR-0153）：哈斯 UMC-500 / 750 / 1000。

回转中心厂家不公开（出厂实测，存在数控系统设置 255、256、257 里）：机床文件不写，编程前报出来；在“机床…”窗口按本机值填好后能编程。
标准题里的回转中心是假设值（X −381、Y −254、Z −700，只用于测试，不是哪台真机床的值）。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import kinematics as K
from analysis.cam import machine_model as MM
from analysis.cam import machines as M
from analysis.cam import postproc, sim
from analysis.cam.machine_view import MachineView
from tests.test_cam_fiveaxis_c3a import _prog
from tests.verification import record_verdict

ROOT = Path(__file__).resolve().parents[1]
MRZP = [-381.0, -254.0, -700.0]           # 假设的回转中心（测试用）
OFF, L = [-381.0, -254.0, -610.0], 150.0  # 工件零点放在台面中心（UMC-750 台面在 B0 时 Z −610）、刀长

SPEC = {   # id: (X, Y, Z 行程, 快移 mm/min 或 None, 换刀 s 或 None, 回转轴快移 °/min 或 None)
    "HAAS-UMC-500": (610, 406, 406, None, None, None),
    "HAAS-UMC-750": (762, 508, 508, 22900, 3.6, 3000),
    "HAAS-UMC-1000": (1016, 635, 635, None, None, None),
}


def _mine(tmp_path, monkeypatch, center=MRZP, mid="MY-UMC", rtcp=True):
    """复制一台 UMC-750、填上回转中心；rtcp=False 是关掉 G234（按机床模型逆解写各轴位置，ADR-0106 C3c-2）"""
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path))
    m = M.copy_model("HAAS-UMC-750", mid, "我的 UMC-750")
    for a in m["axes"]:
        if a["type"] == "rotary":
            a["point_mm"] = list(center)
    if not rtcp:
        m["features"] = {"rtcp": False}
    M.save_model(m)
    return mid


def _run(mid, prog, post="haas-mill"):
    st = {"mode": "program", "machine": mid, "program": prog, "stock": {"box": [-90, -90, 90, 90], "height": 30}, "post": post,
          "machine_sim": {"work_offset_mm": OFF, "tools": {"1": {"tool": "EM10", "length_mm": L}}}}
    r = cam.run(st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


@pytest.mark.parametrize("mid", sorted(SPEC))
def test_umc_files_match_sources(mid):
    """行程、B 轴 −35° ~ 120°、C 轴连续、主轴 8100 r/min / 22.4 kW 与来源一致；哈斯机床坐标（回零为 0、行程在负方向）；
    B 平行 Y、C 平行 Z，都带工件动；不写回转中心；有刀尖跟随（G234，ADR-0154）；没公开的数不写"""
    m = M.model(mid)
    x, y, z, rapid, tc, rrap = SPEC[mid]
    ax = {a["id"]: a for a in m["axes"]}
    for k, n in zip("XYZ", (x, y, z)):
        assert (ax[k]["min"], ax[k]["max"], ax[k]["carrier"]) == (-float(n), 0.0, "tool")
        assert ax[k].get("rapid") == (float(rapid) if rapid else None)
    assert (ax["B"]["min"], ax["B"]["max"]) == (-35.0, 120.0) and ax["C"].get("continuous") is True
    assert ax["B"]["direction"] == [0, -1, 0] and ax["C"]["direction"] == [0, 0, -1]
    assert all(ax[k]["carrier"] == "workpiece" and "point_mm" not in ax[k] for k in "BC")
    assert ax["B"].get("rapid") == (float(rrap) if rrap else None)
    torque = {"torque_n_m": 122.0} if "最大扭矩 122 N·m" in m["source"] else {}      # 规格页给了扭矩的才写（M49 P1 包 C）
    assert m["spindle"] == {"max_rpm": 8100, "power_kw": 22.4, **torque} and m["tool"]["gauge_point_mm"] == [0.0, 0.0, 0.0]
    assert m.get("tool_change_s") == tc and m.get("features") == {"rtcp": True} and not m.get("components") and not m.get("example")
    assert "255" in m["source"] and "ADR-0153" in m["source"]
    assert MM.is_three_plus_two(m)


@pytest.mark.parametrize("mid", sorted(SPEC))
def test_missing_rotary_center_reported_before_programming(mid):
    with pytest.raises(M.MachineError) as e:
        M.get(mid)
    assert "回转中心" in str(e.value) and "255" in str(e.value)
    if SPEC[mid][3] is None:
        assert "快移" in str(e.value) and "换刀时间" in str(e.value)
    record_verdict((f"{mid} 没填回转中心：编程前报出来", f"{mid} without rotary centres: reported before programming"), "fail", "fail")


@pytest.mark.parametrize("center,msg", [([381.0, -254.0, -700.0], "不在 X 轴行程"),           # 正负号写反
                                        ([-381.0, -10000.0, -700.0], "不在 Y 轴行程"),        # 英制按 mm 当了（或者多写了 0）
                                        ([-381.0, -254.0, 27.6], "不在主轴下方")])
def test_wrong_center_rejected_on_save(tmp_path, monkeypatch, center, msg):
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path))
    m = M.copy_model("HAAS-UMC-750", "MY-UMC", "我的 UMC-750")
    for a in m["axes"]:
        if a["type"] == "rotary":
            a["point_mm"] = list(center)
    with pytest.raises(M.MachineError) as e:
        M.save_model(m)
    assert msg in str(e.value) and "25.4" in str(e.value)


def test_window_center_fields_fill_along_axis():
    """“机床…”窗口只填 B 的 X、Z 和 C 的 X、Y（哈斯设置 255、257、256）：沿轴向那一格从另一根回转轴补齐；垂直的两格缺一格就不写"""
    m = M.model("HAAS-UMC-750")
    vals = {"center.B.0": -381.0, "center.B.1": None, "center.B.2": -700.0, "center.C.0": -381.0, "center.C.1": -254.0, "center.C.2": None}
    M.fill_centers(m, vals)
    ax = {a["id"]: a for a in m["axes"]}
    assert ax["B"]["point_mm"] == [-381.0, -254.0, -700.0] and ax["C"]["point_mm"] == [-381.0, -254.0, -700.0]
    M.fill_centers(m, {**vals, "center.C.1": None})
    assert "point_mm" not in {a["id"]: a for a in m["axes"]}["C"]


def test_five_axis_cone_release_haas_g234(tmp_path, monkeypatch):
    """ADR-0154：填好回转中心后，五轴圆锥台（四分之一圈）出哈斯 G234 刀尖跟随程序：先转 B、C，再 G234 H01，G49 关；不出 G43.4；
    回读（G234 换回 G43.4）刀尖与刀位一致（< 0.01 mm）；整机仿真通过，并说明部件外形没公开、没查"""
    mid = _mine(tmp_path, monkeypatch)
    prog, tips, _axes = _prog(a1=90.0, n=30)
    p = _run(mid, prog)
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    lines = [ln.strip() for ln in t.splitlines()]
    assert "Haas mill" in t and "G43.4" not in t and "NON-RTCP" not in t
    k = lines.index("G234 H01")
    assert lines[k - 1].startswith("G00 B") and " C" in lines[k - 1] and "G49" in lines[k + 1:]
    assert p["machine_sim"]["status"] == "unknown"           # 只有开 G234 后从机床 Z 原点到第一个刀位那一段没逐点查（数控系统走）
    assert [c["text"] for c in p["checks"] if c["level"] == "unknown" and "刀尖跟随" in c["text"]]
    # 厂家没公开部件外形：碰床身、转台、主轴头没查，整机仿真报未知（不当“通过”，书稿附录 F.26.3 第 4 条、M49 P0-4）；没有错误
    assert [c["text"] for c in p["checks"] if c["level"] == "error"] == []
    assert "机床文件没写部件（主轴头、工作台或转台、床身）：刀具、刀柄碰机床部件，主轴头碰工件、夹具、毛坯都没查" in [
        c["text"] for c in p["checks"] if c["level"] == "unknown"]
    assert any("部件外形厂家没公开" in c["text"] for c in p["checks"])
    back = sim.parse(postproc.to_fanuc(t, "haas-mill", False), M.get(mid))
    pts = np.array([m["b"] for m in back["moves"] if m["t"] == "feed"])
    worst = max(float(np.min(np.linalg.norm(pts - tp, axis=1))) for tp in tips)
    assert worst < 0.01
    record_verdict(("哈斯 UMC-750 五轴圆锥台：G234 程序回读与刀位一致", "Haas UMC-750 5-axis cone: G234 program reads back onto the tool positions"),
                   "pass" if worst < 0.01 else "fail", "pass")


def test_g234_program_does_not_depend_on_rotary_center(tmp_path, monkeypatch):
    """G234 程序由数控系统按本机 MRZP 算：机床文件里回转中心差 0.1 mm，程序一字不变（除了仿真指纹那一行）；整机仿真的轴位置跟着变"""
    prog, _tips, _axes = _prog(a1=90.0, n=30)
    p1 = _run(_mine(tmp_path, monkeypatch), prog)
    shifted = [MRZP[0] + 0.1, MRZP[1], MRZP[2]]
    p2 = _run(_mine(tmp_path, monkeypatch, center=shifted, mid="MY-UMC-2"), prog)
    body = [lambda t: [ln for ln in t.splitlines() if "FINGERPRINT" not in ln and "MACHINE" not in ln]][0]
    assert body(p1["release"]["text"]) == body(p2["release"]["text"])
    assert p1["machine_sim"]["fingerprint"] != p2["machine_sim"]["fingerprint"]


def test_center_error_shifts_output_as_kinematics_says(tmp_path, monkeypatch):
    """回转中心差 0.1 mm（X 方向）：拿差了的机床回读正确机床出的程序，刀尖偏差逐点等于 |(I − R) d|（R 是该点 B、C 合成的转动），
    不大于 0.2 mm；B、C 都为 0 的点不偏。说明回转中心必须按本机值填"""
    mid = _mine(tmp_path, monkeypatch, rtcp=False)                  # 不用 G234 时程序写各轴位置，直接受回转中心影响
    prog, _tips, _axes = _prog(a1=90.0, n=30)
    t = _run(mid, prog)["release"]["text"]
    assert "NON-RTCP T1 L150.000 WORK ZERO X-381 Y-254 Z-610" in t and "G234" not in t
    good = M.get(mid)["model"]
    bad = json.loads(json.dumps(good))
    d = np.array([0.1, 0.0, 0.0])
    for a in bad["axes"]:
        if a["type"] == "rotary":
            a["point_mm"] = (np.asarray(a["point_mm"]) + d).tolist()
    q, n = {}, 0
    for line in t.splitlines():                       # 程序里的机床各轴位置（模态）
        w = line.split()
        q.update({x[0]: float(x[1:]) for x in w if x[:1] in "XYZBC" and x[1:2] in "-.0123456789"})
        if not any(x[:1] in "XYZBC" for x in w) or len(q) < 5 or line.startswith("("):
            continue
        tip_good = K.forward(good, q, L)[0]
        tip_bad = K.forward(bad, q, L)[0]
        R = K.relative(good, {"B": q["B"], "C": q["C"]})[:3, :3]
        err = float(np.linalg.norm(tip_bad - tip_good))
        assert err <= 0.2 + 1e-9
        assert abs(err - float(np.linalg.norm((np.eye(3) - R) @ d))) < 1e-6
        n += 1
    assert n > 10


def test_three_plus_two_tilted_face(tmp_path, monkeypatch):
    """3+2：刀轴固定（B ±30°）在斜面上铣一圈——G234 下走，回读刀位与刀路一致"""
    mid = _mine(tmp_path, monkeypatch)
    import math

    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    ax = [-s, 0.0, c]
    pts = [[x, y, 0.0] for x, y in ((-20, -20), (20, -20), (20, 20), (-20, 20), (-20, -20))]
    mv = [{"t": "rapid", "x": pts[0][0], "y": pts[0][1], "z": 10.0, "axis": ax}]
    mv += [{"t": "feed", "x": p[0], "y": p[1], "z": p[2], "axis": ax, "f": 500.0} for p in pts]
    mv += [{"t": "rapid", "x": pts[-1][0], "y": pts[-1][1], "z": 10.0, "axis": ax}]
    prog = {"number": 7102, "title": "斜面一圈", "ops": [{"tool": {"n": 1, "d": 10, "kind": "endmill"}, "spindle": {"rpm": 6000},
                                                          "safe": 10.0, "title": "斜面", "simul5": True, "moves": mv}]}
    p = _run(mid, prog)
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    assert any(abs(abs(float(w[1:])) - 30.0) < 1e-6 for line in t.splitlines() for w in line.split() if w.startswith("B") and w[1:2] in "-0123456789")
    assert "G234 H01" in t
    back = sim.parse(postproc.to_fanuc(t, "haas-mill", False), M.get(mid))
    got = np.array([m["b"] for m in back["moves"] if m["t"] == "feed"])
    for q in pts:
        assert float(np.min(np.linalg.norm(got - np.asarray(q), axis=1))) < 0.01


def test_machine_view_runs_without_components(tmp_path, monkeypatch):
    """整机画面：真实机床没有部件外形——只画刀具与工件；每个采样点刀具一侧刀尖与工件一侧刀尖在机床坐标里重合，整段不超程"""
    mid = _mine(tmp_path, monkeypatch)
    prog, _tips, _axes = _prog(a1=90.0, n=30)
    p = _run(mid, prog)
    mi = p["replay_in"]["machine"]
    from analysis.cam import replay as R

    rp = R.Replay(p["gcode"], M.get(mid), p["replay_in"], p["checks"])
    mv = MachineView(mi["model"], rp.parsed, mi["cfg"], mi["stock"])
    assert mv.components == [] and mv._known
    lim = {a["id"]: a for a in mi["model"]["axes"]}
    for i in mv._known:
        q = mv.q_at(i, 1.0)
        for k in "XYZB":
            assert lim[k]["min"] - 1e-6 <= q[k] <= lim[k]["max"] + 1e-6


def test_rtcp_dialect_round_trip_and_config_check():
    """dialect.rtcp（ADR-0154）：FANUC 写法 G43.4 H07 ↔ 哈斯 G234 H07，G49 不变；开的那行不带 {h}、关的那行带占位符都报配置错误"""
    import copy

    from analysis.cam import postcfg

    cfg = postproc.posts()["haas-mill"]["cfg"]
    lines = ["G00 B15.0 C-180.0", "G43.4 H07", "G00 X1.0 Y2.0 Z3.0", "G49"]
    out = postcfg.apply_dialect(lines, cfg, False)
    assert out == ["G00 B15.0 C-180.0", "G234 H07", "G00 X1.0 Y2.0 Z3.0", "G49"]
    assert postcfg.undo_dialect("\n".join(out), cfg, False).split("\n") == lines
    raw = json.loads((ROOT / "analysis/cam/posts/haas-mill.json").read_text(encoding="utf-8"))
    postcfg.check(copy.deepcopy(raw))
    assert "rtcp：G234 H{h} / G49" in postcfg.summary(raw)            # 后处理配置窗口里看得到这一项和出处
    for bad in (["G234", "G49"], ["G234 H{h}", "G49 H{h}"]):
        c = copy.deepcopy(raw)
        c["dialect"]["rtcp"] = bad
        with pytest.raises(postcfg.PostConfigError, match="rtcp"):
            postcfg.check(c)


def test_replay_of_axis_position_program_keeps_b_c(tmp_path, monkeypatch):
    """没开刀尖跟随时程序写各轴位置（ADR-0106 C3c-2）：回放用机床窗口里的机床（不带出程序时的刀长、工件零点）解析，
    仍要按出程序时的刀长、工件零点正解回工件坐标——刀轴跟着 B、C 转，不是一直竖直（书稿 M49 → M43，#893）"""
    from analysis.cam import replay as R
    mid = _mine(tmp_path, monkeypatch, rtcp=False)
    prog, _tips, _axes = _prog(a1=90.0, n=30)
    p = _run(mid, prog)
    assert p["replay_in"].get("nonrtcp")
    mach = M.get(mid)
    assert "nonrtcp" not in mach
    rp = R.Replay(p["release"]["text"], mach, json.loads(json.dumps(p["replay_in"])))   # 存进文档后键是字符串
    tilted = [f for f in rp.frames if abs(f["axis"][2]) < 0.99]
    assert len(tilted) > 10
    tips = np.array([rp.tip(f["i"]) for f in rp.frames if not f["rapid"]])
    assert np.abs(tips).max() < 200                 # 工件坐标（零件附近），不是机床坐标里的 −600 多

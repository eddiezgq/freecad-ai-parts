"""ADR-0161 实现 ①：运动（A1–A7）。

标准题的数取《数控编程与 CAM》书稿：第 27 章 27.7 节（式 27.7.3、命题 27.7.3；a = 2 m/s²、J = 40 m/s³、ε = 0.01 mm 是本书设定，
不是哪台机床的参数）、第 3 章 3-⑥（HAAS-VF-2 的 G00 狗腿）、第 35 章 35-⑥（G95 F800、S3000、最大进给 10000 mm/min 本书设定）、
第 8 章 8-⑥（M6×1、T = 0.033 s、vc 60）。示例机床 EX-* 文件不改：每题用它的副本，副本里补的新字段只在测试里。
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import dynamics as D
from analysis.cam import machine_sim as MS
from analysis.cam import machines, progdiff, replay, sim
from analysis.cam import motion as MO
from tests.verification import record_verdict

ROOT = Path(__file__).resolve().parents[1]
A_BOOK, J_BOOK, EPS_BOOK = 2000.0, 40000.0, 0.01          # 第 27 章的“硬”参数：mm/s²、mm/s³、mm（本书设定）
EX_VMC = machines.get("EX-VMC")
EX_LATHE = machines.get("EX-LATHE")


def _mach(base=None, a=None, J=None, eps=None, look=None, mode=None, max_feed=None, T=None):
    """示例机床副本（example: true，新字段不要出处）；补加速度等"""
    m = copy.deepcopy(base or EX_VMC)
    for ax in m["model"]["axes"]:
        if ax["type"] != "linear":
            continue
        if a is not None:
            ax["accel_mm_s2"] = a
        if J is not None:
            ax["jerk_mm_s3"] = J
        if max_feed is not None:
            ax["max_feed_mm_min"] = max_feed
        if T is not None:
            ax["servo_time_const_s"] = T
    mo = {k: v for k, v in (("corner_tol_mm", eps), ("lookahead_blocks", look), ("rapid_mode", mode)) if v is not None}
    if mo:
        m["model"]["motion"] = mo
    return m


def _zigzag(L=2.0, F=6000.0, n=40):
    """等长、90° 拐角的折线（+X、+Y 交替）"""
    out = ["G21 G17 G90 G94", "T1 M06", "S3000 M03", "G00 X0 Y0 Z5.", f"G01 Z0 F{F:g}"]
    x = y = 0.0
    for i in range(n):
        if i % 2 == 0:
            x += L
        else:
            y += L
        out.append(f"X{x:g} Y{y:g}")
    return "\n".join([*out, "G00 Z50.", "M30"]) + "\n"


def _feeds(parsed):
    return [mv for mv in parsed["moves"] if mv["t"] == "feed"]


# ---------------------------------------------------------------- 出处规则（ADR-0161 第 3 节）
def test_provenance_real_machine_unsourced_field_is_ignored():
    m = copy.deepcopy(machines.get("HAAS-VF-2")["model"])
    assert m["example"] is False or not m.get("example")
    for ax in m["axes"]:
        if ax["id"] == "X":
            ax["accel_mm_s2"] = 1500.0
    m["motion"] = {"rapid_mode": "dogleg", "lookahead_blocks": 10}
    assert D.axis_field(m, "X", "accel_mm_s2") is None and D.rapid_mode(m) == "unknown"          # 没出处：当它不存在
    assert set(D.unsourced_fields(m)) == {"axes.X.accel_mm_s2", "motion.rapid_mode", "motion.lookahead_blocks"}
    m["field_sources"] = {"axes.X": {"kind": "manual", "ref": "说明书 3.2 节"}, "motion.rapid_mode": {"kind": "catalog", "ref": "HAAS 规格页"}}
    assert D.axis_field(m, "X", "accel_mm_s2") == 1500.0                                         # 前缀 axes.X 覆盖下级
    assert D.rapid_mode(m) == "dogleg"
    assert D.motion_field(m, "lookahead_blocks") is None                                         # 这一项仍没有出处
    assert D.unsourced_fields(m) == ["motion.lookahead_blocks"]
    m["field_sources"]["motion.lookahead_blocks"] = {"kind": "example", "ref": "本书设定"}       # 真实机床不认 example
    assert D.motion_field(m, "lookahead_blocks") is None
    m["field_sources"]["motion"] = {"kind": "measured", "ref": "2026-12-01 实测，王工，百分表"}   # 前缀 motion 覆盖
    assert D.motion_field(m, "lookahead_blocks") == 10


def test_provenance_example_machine_needs_no_source_and_bad_values_ignored():
    m = _mach(a=1000.0)["model"]
    assert D.axis_field(m, "X", "accel_mm_s2") == 1000.0
    m["axes"][0]["accel_mm_s2"] = 0
    assert D.axis_field(m, "X", "accel_mm_s2") is None
    m["axes"][0]["accel_mm_s2"] = True
    assert D.axis_field(m, "X", "accel_mm_s2") is None
    m["axes"][0].update({"servo_time_const_s": 0.033, "position_loop_gain_per_s": 30.0})      # 两个都写（schema 不许）：按没有
    assert D.servo_time_const_s(m, "X") is None
    m["axes"][0].pop("servo_time_const_s")
    assert D.servo_time_const_s(m, "X") == pytest.approx(1 / 30.0)


# ---------------------------------------------------------------- A1–A4 时间（27-④）
def test_no_accel_time_is_lower_bound_and_identical_to_old_numbers():
    """没有 A1：time_model = lower_bound，数值与原来逐段 move_time 之和完全一致"""
    txt = _zigzag()
    p = sim.parse(txt, EX_VMC)
    t = sim.timing(p, EX_VMC)
    old = sum(sim.move_time(mv, EX_VMC, False) for mv in p["moves"]) + len(p["tool_changes"]) * EX_VMC["tool_change_s"]
    assert t["time_model"] == "lower_bound" and "time_notes" not in t
    assert t["total_s"] == pytest.approx(old, rel=0, abs=1e-12)
    assert all(mv["dt"] == sim.move_time(mv, EX_VMC, False) for mv in p["moves"])
    # 只有一部分轴写了加速度：不规划一半，整体按下限并说明
    m = _mach(a=1000.0)
    del m["model"]["axes"][1]["accel_mm_s2"]
    t2 = sim.timing(sim.parse(txt, m), m)
    assert t2["time_model"] == "lower_bound" and "Y" in t2["time_notes"][0]
    record_verdict(("没有加速度时时间标 lower_bound、数值不变", "no acceleration: time_model lower_bound, numbers unchanged"),
                   "pass", "pass" if t["time_model"] == "lower_bound" else "fail")


def test_chain_middle_segment_matches_closed_form_27_7_3():
    """式 27.7.3：等长等角折线的中间一段。L = 2 < (F² − v_c²)/a：第二支；L = 50：第一支"""
    for L, F in ((2.0, 6000.0), (50.0, 6000.0), (2.0, 3000.0)):
        m = _mach(a=A_BOOK, eps=EPS_BOOK)
        p = sim.parse(_zigzag(L=L, F=F), m)
        t = sim.timing(p, m)
        assert t["time_model"] == "trapezoid"
        f = F / 60.0
        R = min(EPS_BOOK * math.cos(math.pi / 4) / (1 - math.cos(math.pi / 4)), L / (2 * math.tan(math.pi / 4)))   # 90°：φ = π/2
        vc = min(math.sqrt(A_BOOK * R), f)
        if L >= (f * f - vc * vc) / A_BOOK:
            closed = 1 + (f - vc) ** 2 / (A_BOOK * L)
        else:
            closed = 2 * f * (math.sqrt(vc * vc + A_BOOK * L) - vc) / (A_BOOK * L)
        mid = _feeds(p)[20]
        assert mid["dt"] / (L / f) == pytest.approx(closed, rel=1e-9), (L, F)
    # 计入加减速只会更长
    assert sim.timing(sim.parse(_zigzag(), _mach(a=A_BOOK, eps=EPS_BOOK)), _mach(a=A_BOOK, eps=EPS_BOOK))["total_s"] > \
        sim.timing(sim.parse(_zigzag(), EX_VMC), EX_VMC)["total_s"]
    record_verdict(("等角折线的闭式时间（式 27.7.3）", "closed-form time of an equal-angle polyline (eq. 27.7.3)"), "pass", "pass")


def _simulate_scurve(v0, v1, a, J, dt=1e-5):
    """独立核对（照书稿 mini-cam）：按加加速度 +J、0、−J 逐步积分，每步三次多项式精确推进"""
    sgn = 1.0 if v1 >= v0 else -1.0
    dv = abs(v1 - v0)
    tj, ta = (a / J, dv / a - a / J) if dv >= a * a / J else (math.sqrt(dv / J), 0.0)
    v, acc, d, t = v0, 0.0, 0.0, 0.0
    for jj, dur in ((sgn * J, tj), (0.0, ta), (-sgn * J, tj)):
        n = max(1, round(dur / dt))
        h = dur / n
        for _ in range(n):
            d += v * h + acc * h * h / 2 + jj * h ** 3 / 6
            v += acc * h + jj * h * h / 2
            acc += jj * h
            t += h
    return t, d, v


def _rest_closed(L, vmax, a, J):
    """静止到静止的 S 形四种情形闭式（书 27.7.4 / mini-cam scurve_rest）"""
    if vmax >= a * a / J:
        if L >= vmax * (vmax / a + a / J):
            return L / vmax + vmax / a + a / J
        vp = 0.5 * a * (-a / J + math.sqrt(a * a / (J * J) + 4 * L / a))
        if vp >= a * a / J:
            return 2 * (vp / a + a / J)
    if L >= 2 * vmax * math.sqrt(vmax / J) and vmax < a * a / J:
        return L / vmax + 2 * math.sqrt(vmax / J)
    return 4.0 * (L / (2 * J)) ** (1 / 3)


def test_scurve_rest_to_rest_four_cases_prop_27_7_3():
    # 命题 27.7.3：一次变速的时间、路程 = 逐步积分
    for v0, v1 in ((0.0, 100.0), (0.0, 20.0), (30.0, 90.0), (100.0, 10.0), (50.0, 49.0)):
        T, D_ = MO.scurve_dv(v0, v1, A_BOOK, J_BOOK)
        Ts, Ds, ve = _simulate_scurve(v0, v1, A_BOOK, J_BOOK)
        assert T == pytest.approx(Ts, abs=1e-9) and D_ == pytest.approx(Ds, abs=1e-9) and ve == pytest.approx(v1, abs=1e-9)
    # 静止到静止：书里六组 (L mm, v_max mm/s)，覆盖四种情形；经 sim.timing（一段孤立的直线进给）也要等于闭式
    seen = set()
    m = _mach(a=A_BOOK, J=J_BOOK, eps=EPS_BOOK)
    for L, vm in ((100.0, 100.0), (5.0, 100.0), (0.5, 100.0), (0.02, 100.0), (50.0, 30.0), (2.0, 30.0)):
        closed = _rest_closed(L, vm, A_BOOK, J_BOOK)
        assert MO.rest_time(L, vm, A_BOOK, J_BOOK) == pytest.approx(closed, rel=1e-9, abs=1e-12)
        seen.add("L" if L >= vm * (vm / A_BOOK + A_BOOK / J_BOOK) else "short")
        txt = f"G21 G17 G90 G94\nT1 M06\nS3000 M03\nG00 X0 Y0 Z5.\nG01 X{L:g} F{vm * 60:g}\nG00 Z50.\nM30\n"
        p = sim.parse(txt, m)
        t = sim.timing(p, m)
        assert t["time_model"] == "s_curve"
        assert p["moves"][-2]["dt"] == pytest.approx(closed, rel=1e-9, abs=1e-12) if p["moves"][-2]["t"] == "feed" else True
        feed = next(mv for mv in p["moves"] if mv["t"] == "feed")
        assert feed["dt"] == pytest.approx(closed, rel=1e-9, abs=1e-12)
    assert seen == {"L", "short"}
    record_verdict(("S 形静止到静止四种情形（命题 27.7.3）", "S-curve rest to rest, four regimes (prop. 27.7.3)"), "pass", "pass")


def test_scurve_slower_than_trapezoid_and_notes():
    txt = _zigzag(L=0.5, F=6000.0)
    mt = _mach(a=A_BOOK, eps=EPS_BOOK, look=5, mode="linear")
    ms = _mach(a=A_BOOK, J=J_BOOK, eps=EPS_BOOK, look=5, mode="linear")
    tt, ts = sim.timing(sim.parse(txt, mt), mt), sim.timing(sim.parse(txt, ms), ms)
    assert tt["time_model"] == "trapezoid" and ts["time_model"] == "s_curve"
    assert any("未计加加速度" in n for n in tt["time_notes"]) and "time_notes" not in ts
    assert ts["total_s"] > tt["total_s"]


def test_missing_corner_tol_stops_at_corners_and_missing_lookahead_is_flagged():
    txt = _zigzag(L=2.0)
    m_no = _mach(a=A_BOOK)
    m_eps = _mach(a=A_BOOK, eps=EPS_BOOK)
    t_no, t_eps = sim.timing(sim.parse(txt, m_no), m_no), sim.timing(sim.parse(txt, m_eps), m_eps)
    assert any("准停" in n for n in t_no["time_notes"]) and not any("准停" in n for n in t_eps["time_notes"])
    assert t_no["total_s"] > t_eps["total_s"]                       # 准停偏慢
    # 准停：每段静止到静止
    p = sim.parse(txt, m_no)
    sim.timing(p, m_no)
    f = 100.0
    assert _feeds(p)[20]["dt"] == pytest.approx(MO.rest_time(2.0, f, A_BOOK), rel=1e-12)
    assert any("前瞻" in n for n in t_eps["time_notes"])
    # 前瞻只看 1 段：比不限前瞻慢（拐角速度受限于一段内停得住）；两个值给定时无“前瞻”说明
    m_la = _mach(a=A_BOOK, eps=EPS_BOOK, look=1)
    t_la = sim.timing(sim.parse(txt, m_la), m_la)
    assert t_la["total_s"] >= t_eps["total_s"] - 1e-12 and not any("前瞻" in n for n in t_la["time_notes"])


def test_rapid_time_dogleg_is_max_axis_time_linear_is_not_faster():
    """命题 27.7.5：狗腿 = max T_i；直线插补 ≥ 狗腿；各轴 a/r 相同时两者相等"""
    r, a = [400.0, 400.0, 333.0], [2000.0, 2000.0, 2000.0]
    d = [70.0, 0.0, 53.0]
    dog = MO.rapid_time(d, r, a, [None] * 3, True)
    lin = MO.rapid_time(d, r, a, [None] * 3, False)
    assert dog == pytest.approx(max(MO.rest_time(d[0], r[0], a[0]), MO.rest_time(d[2], r[2], a[2])))
    assert lin >= dog - 1e-12
    same = MO.rapid_time([30.0, 40.0, 0.0], [400.0] * 3, [2000.0] * 3, [None] * 3, False)
    assert same == pytest.approx(MO.rapid_time([30.0, 40.0, 0.0], [400.0] * 3, [2000.0] * 3, [None] * 3, True), rel=1e-12)


def test_time_model_shown_in_progdiff_and_replay():
    txt = _zigzag(L=2.0)
    r0 = progdiff.compare(txt, txt, EX_VMC)
    rep = progdiff.report(r0)
    assert r0["time_model"] == ["lower_bound", "lower_bound"] and "≥ " in rep and "下限" in rep
    m = _mach(a=A_BOOK, eps=EPS_BOOK)
    r1 = progdiff.compare(txt, txt, m)
    assert r1["time_model"] == ["trapezoid", "trapezoid"] and "≥ " not in progdiff.report(r1)
    # 回放的时间轴 = 程序时间（有加速度时用规划后的每段时间）
    for mach in (EX_VMC, m):
        rp = replay.Replay(txt, mach, {"kind": "mill"}, [])
        assert rp.duration == pytest.approx(sim.timing(sim.parse(txt, mach), mach)["total_s"], rel=1e-12)
    assert replay.Replay(txt, m, {"kind": "mill"}, []).time_model == "trapezoid"


def test_old_result_without_time_model_displays_as_lower_bound():
    old = {"same": True, "controllers": ["fanuc", "fanuc"], "moves": [1, 1], "tools": {"added": [], "removed": [], "a": [], "b": []},
           "speeds": [], "hunks": [], "time": {k: {"a": 1.0, "b": 1.0, "diff": 0.0} for k in ("cut_s", "rapid_s", "tool_s", "total_s")}}
    assert "≥ 1.0" in progdiff.report(old)


# ---------------------------------------------------------------- A5 快移方式（3-⑥）
HAAS = json.loads((ROOT / "analysis" / "cam" / "machines" / "HAAS-VF-2.json").read_text(encoding="utf-8"))
CRASH = "G21 G17 G90 G94\nT1 M06\nS3000 M03\nG00 X80.0 Y0 Z40.0\nG00 X0 Y0 Z-10.0\nG00 Z40.0\nM30\n"      # 书 ex03_3 (d)：凸台 x ∈ [20, 35]、顶面 Z0
CRASH_SETUP = {"mode": "check", "machine": "HAAS-VF-2", "gcode": CRASH, "stock": {"box": [20, -10, 35, 10]},
               "tools": {"1": {"kind": "endmill", "d": 2.0}}}


def _install(tmp_path, monkeypatch, model):
    d = tmp_path / "machines"
    d.mkdir(exist_ok=True)
    (d / f"{model['id']}.json").write_text(json.dumps(model), encoding="utf-8")
    monkeypatch.setenv("FAP_MACHINES_DIR", str(d))
    monkeypatch.setenv("FAP_MACHINES", str(tmp_path / "none.yaml"))


def _haas(mode):
    m = copy.deepcopy(HAAS)
    if mode is not None:
        m["motion"] = {"rapid_mode": mode}
        m["field_sources"] = {"motion.rapid_mode": {"kind": "manual", "ref": "FANUC 参数 1401#1（测试用）"}}
    return m


def _rapid_texts(res, level):
    return [c["text"] for c in res["data"]["programs"][0]["checks"] if c["level"] == level and ("快移" in c["text"])]


@pytest.mark.parametrize("mode,want", [("linear", "pass"), ("dogleg", "error"), (None, "unknown"), ("unknown", "unknown")])
def test_3_6_same_program_three_rapid_modes(tmp_path, monkeypatch, mode, want):
    _install(tmp_path, monkeypatch, _haas(mode))
    r = cam.run(CRASH_SETUP)
    assert r["status"] == "ok", r["messages"]
    err = [t for t in _rapid_texts(r, "error")]
    unk = [t for t in _rapid_texts(r, "unknown") if "可能撞" in t]
    if want == "pass":
        assert not err and not unk
    elif want == "error":
        assert err and "切进 10.00 mm" in err[0] and not unk              # 书：狗腿切进 10 mm
    else:
        assert not err and unk and "取决于快移方式" in unk[0]
    record_verdict(("同一程序 linear / dogleg / unknown 的结论（3-⑥）", "same program under linear / dogleg / unknown rapid mode (3-⑥)"),
                   want, want)


def test_3_6_unsourced_rapid_mode_on_real_machine_is_unknown(tmp_path, monkeypatch):
    m = _haas("dogleg")
    m["field_sources"] = {}                                       # 真实机床、没出处：当它不存在
    _install(tmp_path, monkeypatch, m)
    r = cam.run(CRASH_SETUP)
    assert not _rapid_texts(r, "error") and any("可能撞" in t for t in _rapid_texts(r, "unknown"))


def test_3_6_box_hit_with_both_paths_clear_is_unknown_not_pass():
    """直线、折线都不撞、但轴向长方体包络切进材料：未知（不是通过）"""
    m = machines.get("HAAS-VF-2")
    parsed = sim.parse("G21 G17 G90 G94\nT1 M06\nS3000 M03\nG00 X50.0 Y0 Z30.0\nG00 X10 Y0 Z-1.0\nG00 Z40.\nM30\n", m)
    r = sim.simulate_mill(parsed, {"box": (20, -10, 35, 10), "top": 0.0}, {1: {"kind": "endmill", "d": 2.0}}, machine=m)
    # 终点在凸台左边 x = 10：折线先下 Z 再向左穿过凸台；直线从 (50, 30) 到 (10, −1)：x = 35 时 z = 18.4 > 0，x = 20 时 z = 6.6 > 0
    texts = [(c["level"], c["text"]) for c in r["issues"]]
    assert any(lv == "unknown" and "可能撞" in t for lv, t in texts) or any(lv == "error" for lv, t in texts), texts


def test_simulate_mill_without_machine_keeps_old_straight_line_check():
    m = machines.get("HAAS-VF-2")
    parsed = sim.parse(CRASH, m)
    r = sim.simulate_mill(parsed, {"box": (20, -10, 35, 10), "top": 0.0}, {1: {"kind": "endmill", "d": 2.0}})
    assert not r["issues"]


def test_machine_sim_rapid_modes_whole_machine():
    """整机仿真：同一程序、一个夹具凸台（x 30–45、顶面 Z0；刀 Ø10）在 EX-VMC 副本上，linear 不撞、dogleg 撞、unknown 报未知"""
    cfg = {"work_offset_mm": [0, 0, 150], "fixtures": [{"id": "boss", "name": "凸台", "box_mm": [30, -10, -30, 45, 10, 0]}],
           "tools": {"1": {"tool": "EM10", "length_mm": 100}}, "clearance_mm": 1.0}
    res = {}
    for mode in ("linear", "dogleg", "unknown"):
        m = _mach(mode=mode)
        parsed = sim.parse(CRASH, m)
        res[mode] = MS.run(m["model"], parsed, cfg, None, CRASH)
    errs = {k: [c for c in v["checks"] if c["level"] == "error"] for k, v in res.items()}
    unks = {k: [c for c in v["checks"] if c["level"] == "unknown" and "可能撞" in c["text"]] for k, v in res.items()}
    assert not errs["linear"] and not unks["linear"], res["linear"]["checks"]
    assert errs["dogleg"] and not unks["dogleg"]
    assert not errs["unknown"] and unks["unknown"] and "取决于快移方式" in unks["unknown"][0]["text"]
    assert all("_keys" not in v for v in res.values())
    record_verdict(("整机仿真：linear / dogleg / unknown（3-⑥）", "machine simulation: linear / dogleg / unknown (3-⑥)"), "unknown", "unknown")


# ---------------------------------------------------------------- A6 进给上限（35-⑥）
def _p1(g="G94"):
    """书 P1 的程序头与 T1：S3000、F800（programs35 的 T1）；本程序只取进给相关部分"""
    return (f"G21 G17 G90 {g}\nT1 M06\nS3000 M03\nG00 X30. Y15.\nG00 Z2.\nG01 Z-4. F800.\nG01 X70.\nG00 Z50.\nM30\n")


def test_35_6_g95_f800_exceeds_max_feed_is_error_and_missing_is_unknown():
    m = _mach(max_feed=10000.0)                                     # 10000 mm/min：书 programs35.MAX_FEED（本书设定）
    p95 = sim.parse(_p1("G95"), m)
    out = sim.machine_checks(p95, m)
    errs = [c for c in out if c["level"] == "error" and "最大进给" in c["text"]]
    assert errs and "2400000" in errs[0]["text"]                    # F800 × S3000 = 2,400,000 mm/min
    assert not [c for c in sim.machine_checks(sim.parse(_p1("G94"), m), m) if "最大进给" in c["text"]]
    # 没写：不报错，也不当通过——记下哪几根轴没查，check 模式据此报未知
    p = sim.parse(_p1("G95"), EX_VMC)
    sim.machine_checks(p, EX_VMC)
    assert p["feed_unlimited_axes"] == ["X", "Z"]
    d = cam.run({"mode": "check", "machine": "EX-VMC", "gcode": _p1("G95")})["data"]
    assert any("没有最大切削进给" in c["text"] for c in d["programs"][0]["checks"] if c["level"] == "unknown")
    record_verdict(("G95 F800 换算超过最大进给报错误、没写报未知（35-⑥）", "G95 F800 over the max feed is an error, absent is unknown (35-⑥)"),
                   "fail", "fail")


def test_max_feed_is_per_axis_component():
    m = _mach(max_feed=10000.0)
    txt = "G21 G17 G90 G94\nT1 M06\nS3000 M03\nG00 X0 Y0 Z5.\nG01 X30. Y40. F12000.\nG00 Z50.\nM30\n"   # 路径 12000：X 分量 7200、Y 分量 9600
    assert not [c for c in sim.machine_checks(sim.parse(txt, m), m) if "最大进给" in c["text"]]
    txt2 = txt.replace("F12000.", "F20000.")                           # X 12000、Y 16000：超
    assert [c for c in sim.machine_checks(sim.parse(txt2, m), m) if "最大进给" in c["text"]]
    m2 = _mach(max_feed=10000.0)
    del m2["model"]["axes"][1]["max_feed_mm_min"]                    # Y 没写：Y 上的进给没查
    p = sim.parse(txt, m2)
    sim.machine_checks(p, m2)
    assert p["feed_unlimited_axes"] == ["Y"]


# ---------------------------------------------------------------- A7 伺服（8-⑥）
def test_8_6_servo_run_in_m6x1():
    """M6×1、T = 0.033 s、a = 1 %、vc 60 m/min：转速 3183 r/min；书 F.8.3：引入长应 ≥ 6.33 mm 或转速 ≤ 1006 r/min（引入长 2 mm）"""
    rpm = min(1000 * 60 / (math.pi * 6), 4000.0)
    rpm = round(rpm)
    v = 1.0 * rpm / 60.0
    d1 = MO.delta1(v, 0.033)
    assert d1 == pytest.approx(6.33, abs=0.005)
    assert round(MO.n_max_runin(2.0, 1.0, 0.033)) == 1006
    assert MO.delta2(v, 0.033) == pytest.approx(v * 0.033)
    e = MO.lead_error_at(2.0, v, 0.033)
    assert 0.0 < e["rel"] < 1.0 and e["dz"] == pytest.approx(v * 0.033 * e["rel"])
    m = _mach(base=EX_LATHE, T=0.033)
    info = [{"tv": {"d": 6.0, "pitch": 1.0, "starts": 1}, "rpm": float(rpm), "side": "right", "run_in": 2.0}]
    out = cam.thread_sync_checks(m, info)
    warn = [c for c in out if c["level"] == "warn" and "引入长" in c["text"] and "不够" in c["text"]]
    assert warn and "δ1 = 6.33" in warn[0]["text"] and "1006" in warn[0]["text"]
    assert any("收尾" in c["text"] and "δ2" in c["text"] for c in out)
    # 引入长够了（≥ δ1）就不报“不够”
    info[0]["run_in"] = 6.5
    assert not [c for c in cam.thread_sync_checks(m, info) if "不够" in c["text"]]
    # 位置环增益 Kv = 1/T 等价
    m2 = _mach(base=EX_LATHE)
    for ax in m2["model"]["axes"]:
        ax["position_loop_gain_per_s"] = 1 / 0.033
    info[0]["run_in"] = 2.0
    assert [c["text"] for c in cam.thread_sync_checks(m2, info)] == [c["text"] for c in cam.thread_sync_checks(m, info)]
    # 没有伺服时间常数：未知，不估
    out0 = cam.thread_sync_checks(EX_LATHE, info)
    assert len(out0) == 1 and out0[0]["level"] == "unknown" and "没有伺服时间常数，起刀处导程误差没算" in out0[0]["text"]
    record_verdict(("车螺纹引入长不足 / 缺伺服时间常数报未知（8-⑥）", "thread run-in too short / missing servo constant is unknown (8-⑥)"),
                   "unknown", "unknown")


TURN_THREAD = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [24, 60]], "chamfer_mm": 1,
               "grooves": [{"z": -26, "width": 4, "d": 20}], "threads": [{"z_start": 0, "z_end": -24, "d": 24, "pitch": 1.5}]}


def _texts(r, level):
    return [c["text"] for p in r["data"]["programs"] for c in p["checks"] if c["level"] == level]


def test_thread_check_reaches_turn_results(tmp_path, monkeypatch):
    r0 = cam.run(TURN_THREAD)
    assert r0["status"] == "ok", r0["messages"]
    assert any("没有伺服时间常数，起刀处导程误差没算" in t for t in _texts(r0, "unknown"))
    m = json.loads((ROOT / "analysis" / "cam" / "machines" / "EX-LATHE.json").read_text(encoding="utf-8"))
    m["id"] = "EX-LATHE"                                             # 同 id：企业的覆盖示例
    m["example"] = False
    for ax in m["axes"]:
        ax["servo_time_const_s"] = 0.033
    m["field_sources"] = {"axes": {"kind": "measured", "ref": "测试用：某日实测"}}
    _install(tmp_path, monkeypatch, m)
    r1 = cam.run(TURN_THREAD)
    assert r1["status"] == "ok", r1["messages"]
    assert not any("没有伺服时间常数" in t for t in _texts(r1, "unknown"))
    assert any("收尾" in t and "δ2" in t for t in _texts(r1, "warn"))


def test_check_mode_partial_max_feed_names_the_unlimited_axes(tmp_path, monkeypatch):
    m = json.loads((ROOT / "analysis" / "cam" / "machines" / "EX-VMC.json").read_text(encoding="utf-8"))
    for ax in m["axes"]:
        if ax["id"] == "X":
            ax["max_feed_mm_min"] = 10000.0
    _install(tmp_path, monkeypatch, m)                                # 同 id 的企业文件覆盖示例；真实机床、没出处：不用
    d = cam.run({"mode": "check", "machine": "EX-VMC", "gcode": _p1("G94")})["data"]
    assert any("没有最大切削进给" in c["text"] for c in d["programs"][0]["checks"] if c["level"] == "unknown")
    m["field_sources"] = {"axes.X": {"kind": "catalog", "ref": "测试用出处"}}
    _install(tmp_path, monkeypatch, m)
    d = cam.run({"mode": "check", "machine": "EX-VMC", "gcode": _p1("G94")})["data"]
    assert any("没写 Z 轴的最大进给" in c["text"] for c in d["programs"][0]["checks"] if c["level"] == "unknown")

"""问渠CAM check 模式“不认识就报未知”（M49，P0-2；CAM 书第 2、3、9、12、27、35、37 章附录 F 的问题）。

原则：读外来程序时，读不懂的码、没有数据的规则都要出一条 unknown 条目，说清缺什么，不能静默当快移走或判 ok。
每题在断言之外用 record_verdict 记结论（验证手册 CAM-160 起）。
"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import machines, sim
from freecad_addon.core import cam_input
from tests.verification import record_verdict

VMC = machines.get("EX-VMC")
LATHE = machines.get("EX-LATHE")
HEAD = "G21 G90 G94 G17\nT1 M06\nS2000 M03\n"


def _parse(g, m=VMC):
    return sim.parse(g, m)


def _lines(p, ln):
    return [mv for mv in p["moves"] if mv["line"] == ln]


def _unk(p, ln=None):
    return [w["text"] for w in p["warnings"] if w["level"] == "unknown" and (ln is None or w["line"] == ln)]


def _check(g, **kw):
    r = cam.run({"mode": "check", "machine": kw.pop("machine", "EX-VMC"), "gcode": g, **kw})
    assert r["status"] == "ok", r["messages"]
    return r["data"]


def _levels(d, level):
    return [c["text"] for p in d["programs"] for c in p["checks"] if c["level"] == level]


def test_drill_cycles_g82_g73_and_g91():
    """3-①：G82 = G81 + 孔底暂停；G73 按 Q 分次钻、小回退；G91 下 R 从初始平面、Z 从 R 平面量（增量）"""
    p = _parse("G00 X0 Y0 Z20.\nG98 G82 X10. Y10. Z-4. R2. P500 F150.\nG80\n")
    hole = _lines(p, 2)
    downs = [mv for mv in hole if mv["t"] == "rapid" and mv["b"][2] < mv["a"][2] - 1e-9]
    assert min(mv["b"][2] for mv in downs) == pytest.approx(2.0)          # 快移只到 R 平面，不扎到孔底
    assert next(mv for mv in hole if mv["t"] == "feed")["b"] == pytest.approx((10, 10, -4))
    assert p["dwell_s"] == pytest.approx(0.5) and sim.timing(p, VMC)["dwell_s"] == pytest.approx(0.5)
    p73 = _parse("G00 X0 Y0 Z20.\nG80\nG99 G73 X10. Y10. Z-12. R2. Q4. F150.\nG80\n")
    hole = _lines(p73, 3)
    feeds = [mv for mv in hole if mv["t"] == "feed"]
    assert len(feeds) == 4 and min(mv["b"][2] for mv in feeds) == pytest.approx(-12.0)
    assert all(mv["b"][2] >= 2.0 - 1e-9 for mv in hole if mv["t"] == "rapid" and mv["b"][2] < mv["a"][2] - 1e-9)
    p91 = _parse("G00 X0 Y0 Z20.\nG91 G98 G81 X10. Y0 Z-7. R-18. F150.\nG80\n")
    hole = _lines(p91, 2)
    assert min(mv["b"][2] for mv in hole) == pytest.approx(-5.0)           # R 平面 20 − 18 = 2，孔底 2 − 7 = −5
    assert min(mv["b"][2] for mv in hole if mv["t"] == "rapid") == pytest.approx(2.0)
    record_verdict(("G82 / G73 / G91 钻孔循环按数控系统的意思展开", "G82 / G73 / G91 drilling cycles expanded as the control does"),
                   "pass", "pass")


def test_unknown_cycles_are_not_rapids():
    """9-④、12-⑧：认不了的循环（铣 G88，车 G72–G75）报未知、这一段不出运动；G85 / G86 / G89 展开。
    铣 G76 自 ADR-0288 起照走（进给到底、原地快退），偏移方向由系统参数定，仍报未知；
    铣 G87 背镗自 ADR-0293 起只在初始平面定位（料在零件底面，不去料、不查碰），仍报未知、绝不当快移扎进孔里"""
    p = _parse("G00 X0 Y0 Z20.\nG76 X10. Y10. Z-5. R2. Q0.1 F100.\nX20.\n")
    assert any(mv["t"] == "feed" and mv["b"][2] == -5.0 for mv in _lines(p, 2))
    assert _unk(p, 2)
    p = _parse("G00 X0 Y0 Z20.\nG98 G87 X10. Y10. Z-5. R-25. Q2. F100.\nX20.\n")
    for ln in (2, 3):
        assert _lines(p, ln) and all(mv["t"] == "rapid" and mv["a"][2] == mv["b"][2] == 20.0 for mv in _lines(p, ln))
    assert _unk(p, 2)
    for code in ("G88", "G150"):
        p = _parse(f"G00 X0 Y0 Z20.\n{code} X10. Y10. Z-5. R2. F100.\nX20.\n")
        assert not _lines(p, 2) and not _lines(p, 3), code
        assert _unk(p, 2) and _unk(p, 3), code                      # 之后只写坐标的段：运动方式不明，也不走
    for code in ("G72", "G73", "G74", "G75"):
        p = _parse(f"T0101\nG00 X50. Z5.\n{code} U1. R0.5\n{code} P10 Q20 U0.5 W0.1 F0.2\nX40.\n", LATHE)
        assert not _lines(p, 3) and not _lines(p, 4) and not _lines(p, 5), code
        assert _unk(p, 3) and _unk(p, 4), code
    p = _parse("G00 X0 Y0 Z20.\nG98 G85 X10. Y10. Z-5. R2. F100.\nG89 X20. P1000\nG86 X30.\nG80\n")
    g85 = [mv for mv in _lines(p, 2) if mv["t"] == "feed"]
    assert [mv["b"][2] for mv in g85] == pytest.approx([-5.0, 2.0])          # 进给进、进给退
    assert [mv["b"][2] for mv in _lines(p, 4) if mv["t"] == "feed"] == pytest.approx([-5.0])   # G86 快移退
    assert p["dwell_s"] == pytest.approx(1.0) and not _unk(p)
    record_verdict(("认不了的固定循环报未知、不当快移", "unsupported canned cycles reported unknown, not read as rapids"),
                   "unknown", "unknown")


def test_nonmotion_codes_with_axis_words():
    """3-②：G04 X 是暂停；G10 / G52 / G92 改偏置、G53 机床坐标——都不当移动，后几个报未知"""
    p = _parse("G01 X20. Y0 Z0 F100\nG04 X2.0\nG00 Z5.\n")
    assert not _lines(p, 2) and p["dwell_s"] == pytest.approx(2.0) and not _unk(p)
    assert sim.timing(p, VMC)["total_s"] == pytest.approx(sim.timing(p, VMC)["cut_s"] + sim.timing(p, VMC)["rapid_s"] + 2.0)
    assert _parse("G04 P1500\n")["dwell_s"] == pytest.approx(1.5)
    for g in ("G10 L2 P1 X50.", "G52 X10. Y10.", "G92 X0 Y0", "G53 G00 Z-10."):
        p = _parse(f"G00 X30. Y20. Z5.\n{g}\nG00 X0\n")
        assert not _lines(p, 2) and _unk(p, 2), g
        assert _lines(p, 3), g                                       # 非模态：后面的段照常读
    record_verdict(("带轴字的非运动码不读成移动", "non-motion codes with axis words are not read as moves"), "pass", "pass")


def test_arc_problems_reported():
    """3-④：终点离圆、R 太短、R 写整圆、缺 F 都要报"""
    def levels(g):
        return [(w["level"], w["text"]) for w in _parse(g)["warnings"]]

    assert any(lv == "error" and "比半弦长" in t for lv, t in levels("G1 Z-1 F100\nG02 X0 Y10 R3\n"))
    assert any(lv == "error" and "终点不在圆上" in t for lv, t in levels("G01 X0 Y0 F100\nG02 X10. Y10.5 I10. J0\n"))
    assert any(lv == "warn" and "终点不在圆上" in t for lv, t in levels("G01 X0 Y0 F100\nG02 X10. Y10.01 I10. J0\n"))
    assert not levels("G01 X0 Y0 F100\nG02 X10. Y10.001 I10. J0\n")           # 圆整误差以内不报
    assert any(lv == "error" and "G02 没有进给速度 F" in t for lv, t in levels("G01 X0 Y0\nG02 X20. Y0 I10. J0\n"))
    assert any(lv == "warn" and "整圆" in t for lv, t in levels("G01 X0 Y0 F100\nG02 X0 Y0 R10.\n"))
    # 铣床 G18 / G19 圆弧（ADR-0361 起按平面仿真，不再报“仿真按 XY 算、不可信”）：坏圆弧同样要报，好圆弧不报
    assert any(lv == "error" and "终点不在圆上" in t for lv, t in levels("G01 X0 Y0 Z0 F100\nG18 G02 X10.5 Z10. I0 K10.\n"))
    assert any(lv == "error" and "终点不在圆上" in t for lv, t in levels("G01 X0 Y0 Z0 F100\nG19 G02 Y10.5 Z10. J0 K10.\n"))
    assert not levels("G01 X0 Y0 Z0 F100\nG18 G02 X10. Z10. I0 K10.\n")
    record_verdict(("坏圆弧（离圆、R 太短、缺 F）报出", "bad arcs (off circle, short R, no F) are reported"), "pass", "pass")


def test_lexical_items_unknown():
    """3-⑧：M98 / M99、宏变量、同组 G 码冲突、重复字、读不成字的字符 → 未知"""
    for g in ("M98 P1000", "M99", "#1=5", "G00 X#1", "G00 G01 X5.", "G00 X5. X6.", "G00 X5 @"):
        p = _parse(f"G00 X1. Y1. Z5.\n{g}\nG00 X2.\n")
        assert _unk(p, 2) and not _lines(p, 2), g
    record_verdict(("子程序、宏变量、同组冲突报未知", "subprograms, macro variables and same-group conflicts reported unknown"),
                   "unknown", "unknown")


def test_check_missing_data_and_completeness():
    """27-①：只给程序时每条缺数据的规则列出 unknown；verdict 是 warn 时 complete 仍说出还有没查的"""
    d = _check(HEAD + "G00 X0 Y0 Z5.\nG01 Z-1. F200.\nX20.\nG00 Z50.\nM30\n")
    unk = _levels(d, "unknown")
    assert d["verdict"] == "unknown" and d["complete"] is False and d["unknowns"] == len(unk)
    for want in ("没给毛坯", "不比零件", "切削功率", "最大切削进给"):
        assert any(want in t for t in unk), want
    stocked = _check(HEAD + "G00 X0 Y0 Z5.\nG01 Z-1. F200.\nX20. Y20.\nG00 X0 Y0 Z50.\nM30\n",
                     stock={"box": [-20, -20, 40, 40]}, tools={"1": {"kind": "endmill", "d": 10}})
    assert any("快移方式" in t for t in _levels(stocked, "unknown")) and not any("没给毛坯" in t for t in _levels(stocked, "unknown"))
    warned = _check(HEAD + "G00 X0 Y0 Z5.\nM30\nG01 Z-5. F100.\n")
    assert warned["verdict"] == "warn" and warned["complete"] is False and warned["unknowns"] > 0
    s = cam_input.summary({"status": "ok", "data": warned})
    assert "有提醒" in s and "待确认" in s
    record_verdict(("check 缺毛坯、零件、功率数据报未知，结论不说 ok", "check lists missing stock/part/power data as unknown, never ok"),
                   "unknown", d["verdict"])


def test_tool_missing_from_tool_table():
    """27-②：程序用了 tools 里没有的刀 → 未知（原来整段静默跳过）"""
    g = HEAD + "G00 X0 Y0 Z5.\nG01 Z-1. F200.\nG00 Z20.\nT2 M06\nG00 X10. Y10. Z5.\nG00 Z-2.\nG00 Z20.\nM30\n"
    d = _check(g, stock={"box": [-20, -20, 40, 40]}, tools={"1": {"kind": "endmill", "d": 10}})
    assert any("T2 没给刀具" in t for t in _levels(d, "unknown"))
    lt = _check("T0101\nG97 S800 M03\nG00 X42. Z2.\nG01 Z-10. F0.2\nT0202\nG00 X50. Z5.\nM30\n", machine="EX-LATHE",
                stock={"d": 40, "z_right": 0, "z_left": -60}, tools={"1": {"kind": "turn"}})
    assert any("T2 没给刀具" in t and "外圆车刀" in t for t in _levels(lt, "unknown"))
    record_verdict(("刀具表里没有的刀报未知", "a tool missing from the tool table is reported unknown"), "unknown", "unknown")


def test_cutter_comp_after_m30_and_feed():
    """35-①：G41 / G42 → 未知；35-⑤：M30 之后还有段 → 提示；35-⑥：铣床 G95 F800 → 提示"""
    for c in ("G41 D01", "G42 D01"):
        d = _check(HEAD + f"G00 X-10. Y-10. Z5.\nG01 Z-2. F200.\n{c} G01 X0 Y0\nX20.\nG40 G00 X-10.\nM30\n")
        assert any(c[:3] in t and "刀具半径补偿" in t for t in _levels(d, "unknown")), c
    d = _check(HEAD + "G00 Z50.\nM30\nG01 Z-50. F100.\nX10.\n")
    assert any("M30" in t and "2 段" in t for t in _levels(d, "warn"))
    d = _check("G21 G90 G95 G17\nT1 M06\nS3000 M03\nG00 X0 Y0 Z5.\nG01 Z-3. F800.\nM30\n")
    assert any("G94 / G95" in t for t in _levels(d, "warn"))
    record_verdict(("刀补报未知、M30 后的段与不合理进给报提示", "cutter comp unknown; blocks after M30 and implausible feed warned"),
                   "pass", "pass")


@pytest.mark.parametrize("insert", ["G10 L2 P1 X-200.", "G10 L12 P1 R0.02", "#2001=0.02", "G68 X0 Y0 R0.15", "G31 X10. Y10. Z-5. F100.",
                                    "G65 P9810 X10. Y10. Z-5."])
def test_closed_loop_codes_unknown(insert):
    """37-③：程序里写零点、写刀补、坐标旋转、测量移动 → 结论至少 unknown；G31 / G65 不当快移报撞工件"""
    g = HEAD + f"G00 X-30. Y-30. Z5.\n{insert}\nG00 Z20.\nM30\n"
    d = _check(g, stock={"box": [-20, -20, 40, 40]}, tools={"1": {"kind": "endmill", "d": 10}})
    assert d["verdict"] in ("unknown", "warn", "error") and d["complete"] is False
    assert any(t.startswith("第 5 行") for t in _levels(d, "unknown")), insert
    assert not any("快移撞到工件" in t for t in _levels(d, "error")), insert
    record_verdict(("程序改零点、刀补、测量移动报未知", "in-program offset writes, rotation and probing moves reported unknown"),
                   "unknown", "unknown")


def test_travel_compared_in_program_coordinates():
    """2-①：程序坐标比机床行程，没有工件零点时报未知并说明；给了整机仿真（铣）就交给它，不再按程序坐标报"""
    g = HEAD + "G00 X0 Y0 Z5.\nG01 Z-1. F200.\nX500.\nG00 Z50.\nM30\n"
    d = _check(g)
    assert any("超程" in t and "按程序坐标比" in t for t in _levels(d, "unknown"))
    assert not any("超程" in t for t in _levels(d, "error"))
    ms = {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}
    d2 = _check(g, stock={"box": [-20, -20, 40, 40]}, tools={"1": {"kind": "endmill", "d": 10}}, machine_sim=ms)
    assert not any("按程序坐标比" in t for p in d2["programs"] for t in (c["text"] for c in p["checks"]))
    record_verdict(("超程不拿程序坐标下结论", "overtravel is not concluded from program coordinates"), "unknown", "unknown")


def test_own_programs_read_without_new_unknowns():
    """自己生成的程序（车、铣）读回来不出读码类的未知条目（不认的码、宏、刀补、圆弧、M30 之后）"""
    runs = [
        {"mode": "mill", "machine": "EX-VMC", "kienzle": "MD22", "stock": {"box": [-5, -5, 105, 65]},
         "features": [{"type": "contour", "rect": [0, 0, 100, 60], "corner_r": 5, "depth": 10},
                      {"type": "pocket", "rect": [20, 15, 60, 45], "corner_r": 6, "depth": 5},
                      {"type": "slot", "a": [75, 20], "b": [75, 45], "width": 8, "depth": 4},
                      {"type": "holes", "d": 6.6, "points": [[8, 8], [92, 8], [92, 52], [8, 52]], "depth": 12}]},
        {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60]], "chamfer_mm": 1,
         "grooves": [{"z": -30, "width": 3, "d": 26}], "threads": [{"z_start": 0, "z_end": -20, "d": 30, "pitch": 1.5}]},
    ]
    for setup in runs:
        r = cam.run(setup)
        assert r["status"] == "ok", r["messages"]
        mach = machines.get(setup["machine"])
        for prog in r["data"]["programs"]:
            p = sim.parse(prog["gcode"], mach)
            assert not [w for w in p["warnings"] if w["text"].startswith("第 ")], (setup["mode"], p["warnings"])
            assert not [c for c in prog["checks"] if c["text"].startswith("第 ") and c["level"] == "unknown"]

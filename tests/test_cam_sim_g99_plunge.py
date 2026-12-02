"""check 模式：G99 孔间路线与快移竖直扎刀的深度（M49，P0-7；CAM 书第 12 章 F.12.3 第 1、6 条）。

书里的旧结果（修之前）：G99 两个孔之间斜着快移回初始平面，路线上看不出撞凸台，结论 ok、检查表空；
竖直快移 Z-15 扎进 15 mm 的毛坯只报 0.12 mm（半个网格步长），因为每个采样点先切料再比较。
每题用 record_verdict 记结论（验证手册 CAM-170 起）。
"""

from __future__ import annotations

from analysis import cam
from analysis.cam import machines, sim
from tests.verification import record_verdict

VMC = machines.get("EX-VMC")
HDR = "%\nO1208\nG21 G17 G40 G49 G80 G90 G94\n"
TOOLS = {"1": {"kind": "endmill", "d": 10.0}, "2": {"kind": "drill", "d": 8.5}}
STOCK = {"box": [0, 0, 100, 40], "height": 30}


def _pockets():
    s = ""
    for x0 in (10.0, 70.0):                       # 两个型腔（X 5–35、65–95，Y 5–35）深 10，中间留凸台，顶面 Z0
        s += f"G00 X{x0} Y10.\nG00 Z2.\nG01 Z-10. F100.\n"
        for k, y in enumerate((10, 15, 20, 25, 30)):
            s += f"G01 X{x0 + 20 if k % 2 == 0 else x0} Y{y}.\n" + (f"G01 Y{y + 5}.\n" if y < 30 else "")
        s += "G00 Z50.\n"
    return "T1 M06\nS3000 M03\nG00 X10. Y10.\nG43 Z50. H01\n" + s


def _drill(wrap, code="G81"):
    return f"T2 M06\nS749 M03\nG00 X20. Y20.\nG43 Z50. H02\n{wrap} {code} X20. Y20. Z-20. R-8. F89.9\nX80. Y20.\nG80\nG00 Z50.\nM30\n%\n"


def _check(g, tools=TOOLS, stock=STOCK):
    r = cam.run({"mode": "check", "machine": "EX-VMC", "gcode": g, "stock": stock, "tools": tools})
    assert r["status"] == "ok", r["messages"]
    return r["data"]


def _errors(d):
    return [c["text"] for p in d["programs"] for c in p["checks"] if c["level"] == "error"]


def _depths(errs):
    return [float(t.split("切进 ")[1].split(" mm")[0]) for t in errs if "快移撞到工件" in t]


def test_g99_travels_between_holes_at_r_plane():
    """G99：第二个孔在 R 平面（Z-8）平移过去，穿过凸台（顶 Z0）撞 8 mm；G98 回初始平面（Z50）平移，不撞"""
    d99 = _check(HDR + _pockets() + _drill("G99"))
    errs = _errors(d99)
    deps = _depths(errs)                           # 修之前：verdict ok、检查表空
    assert len(deps) == 1 and abs(deps[0] - 8.0) <= 0.1, errs
    d98 = _check(HDR + _pockets() + _drill("G98"))
    assert not _errors(d98), _errors(d98)
    record_verdict(("G99 孔间在 R 平面平移，穿过凸台必须报快移撞工件", "G99 hole-to-hole traverse at the R plane through a boss must report a rapid crash"),
                   "pass" if deps and abs(deps[0] - 8.0) <= 0.1 else "fail", "pass")


def test_g99_move_geometry_and_g98_unchanged():
    """展开的路线：G99 第二孔 XY 平移发生在 Z-8；G98 在 Z50；孔数、进给段不变；第一孔从初始平面下来"""
    for wrap, z_travel in (("G99", -8.0), ("G98", 50.0)):
        p = sim.parse(HDR + _drill(wrap), VMC)
        tr = [m for m in p["moves"] if m["t"] == "rapid" and (m["a"][0], m["a"][1]) == (20.0, 20.0) and m["b"][0] == 80.0]
        assert tr, wrap
        assert all(abs(m["a"][2] - z_travel) < 1e-9 and abs(m["b"][2] - z_travel) < 1e-9 for m in tr), (wrap, tr)
        feeds = [m for m in p["moves"] if m["t"] == "feed" and m.get("cycle")]
        assert [round(m["b"][2], 6) for m in feeds] == [-20.0, -20.0]
        first = [m for m in p["moves"] if m["t"] == "rapid" and m["b"][:2] == (20.0, 20.0)]
        assert any(m["a"][2] == 50.0 and m["b"][2] == -8.0 for m in first)   # 第一孔：初始平面定位，再快移到 R


def test_g99_other_cycles_and_tap():
    """G82 / G83 / G73 / G85 / G86 / G89 / G84 一样：G99 下孔间在 R 平面平移"""
    for code, extra in (("G82", " P500"), ("G83", " Q5."), ("G73", " Q5."), ("G85", ""), ("G86", ""), ("G89", " P300"), ("G84", "")):
        g = HDR + f"T2 M06\nS500 M03\nG00 X20. Y20.\nG43 Z50. H02\nG99 {code} X20. Y20. Z-20. R-8. F89.9{extra}\nX80. Y20.\nG80\n"
        p = sim.parse(g, VMC)
        tr = [m for m in p["moves"] if m["t"] == "rapid" and (m["a"][0], m["a"][1]) == (20.0, 20.0) and m["b"][0] == 80.0]
        assert len(tr) == 1 and abs(tr[0]["a"][2] + 8.0) < 1e-9 and abs(tr[0]["b"][2] + 8.0) < 1e-9, (code, tr)


def test_vertical_rapid_plunge_reports_full_depth():
    """Ø10 立铣刀 G00 Z-15 扎进 15 mm 的毛坯：报 15 mm（修之前 0.12 mm，半个网格步长）"""
    g = "T1 M06\nS1000 M03\nG00 X50. Y20.\nG43 Z20. H01\nG00 Z-15.\nG00 Z20.\n"
    d = _check(HDR + g, {"1": {"kind": "endmill", "d": 10.0}})
    deps = _depths(_errors(d))
    assert len(deps) == 1 and abs(deps[0] - 15.0) <= 0.2, deps
    record_verdict(("竖直快移扎进工件，报的深度是真深度", "A vertical rapid plunge reports its true depth"),
                   "pass" if deps and abs(deps[0] - 15.0) <= 0.2 else "fail", "pass")


def test_rapid_withdrawal_and_cut_after_rapid_not_double_reported():
    """快移抬刀不报；快移之后的进给在已扎出的坑里不另报快移"""
    g = "T1 M06\nS1000 M03\nG00 X50. Y20.\nG43 Z20. H01\nG01 Z-5. F100.\nG00 Z20.\n"
    d = _check(HDR + g, {"1": {"kind": "endmill", "d": 10.0}})
    assert not _depths(_errors(d))

"""M49 P1 收尾批 L：不改接口的剩余各条（书 12 章⑦、21 章⑥、29 章⑤、32 章④⑨）。"""

from __future__ import annotations

import copy
import itertools
import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import fiveaxis as FA
from analysis.cam import kinematics as K
from analysis.cam import machines, paths
from tests.verification import record, record_verdict


def _cheb(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def _len(pts, start=(0.0, 0.0)):
    return sum(_cheb(a, b) for a, b in itertools.pairwise([start, *pts]))


def test_hole_order_grid_and_random_reach_optimum():
    """书 12 章⑦：5 × 4 网格（距 20）从原点出发，最优快移路程 19 × 20 = 380（每步一格）；原来照 (x, y) 排序是 540。
    8 个散点与穷举最优相同"""
    g = [(x * 20.0, y * 20.0) for y in range(4) for x in range(5)]
    got = _len(paths.order_holes(g))
    record(("5×4 网格孔序快移路程", "5×4 grid hole order rapid length"), got, 380.0, tol=1e-9, unit="mm", formula="19 × 20")
    assert got == pytest.approx(380.0) and _len(sorted(g)) == pytest.approx(540.0)
    rng = np.random.default_rng(7)
    r = [tuple(p) for p in rng.uniform([0, 0], [100, 80], (8, 2))]
    best = min(_len(list(p)) for p in itertools.permutations(r))
    assert _len(paths.order_holes(r)) == pytest.approx(best, rel=1e-9)
    mv = paths.drill(g, 10.0, 0.0, 100.0)
    assert [(m["x"], m["y"]) for m in mv if m["t"] == "drill"] == paths.order_holes(g)
    assert [(m["x"], m["y"]) for m in paths.drill(g, 10.0, 0.0, 100.0, order=False) if m["t"] == "drill"] == g


HALF, TILT, RB, H, R_TOOL = 30.0, 15.0, 40.0, 12.0, 5.0


def _incl_cone(n=120):
    """斜放圆锥台（书 21 章⑥）：半锥角 30°、底 Ø80、高 12，锥轴绕 X 倾 15°；底面中心在 (0, 0, −14)"""
    rt = RB - H * math.tan(math.radians(HALF))
    th = np.radians(np.linspace(0.0, 360.0, n + 1))
    c, s = math.cos(math.radians(TILT)), math.sin(math.radians(TILT))
    R = np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
    bot = (R @ np.c_[RB * np.cos(th), RB * np.sin(th), np.zeros(n + 1)].T).T + [0, 0, -14.0]
    top = (R @ np.c_[rt * np.cos(th), rt * np.sin(th), np.full(n + 1, H)].T).T + [0, 0, -14.0]
    return bot, top


def test_inclined_cone_swings_a_and_runs_the_whole_chain(tmp_path):
    """书 21 章⑥：正放圆锥台锥轴 = C 轴，A 不动，对回转中心偏不敏感；斜放 15° 时 A 摆 2 × 15° = 30°，
    C 轴回转中心沿 X 偏 0.01 mm 时刀尖偏差随 C 变化（不再是整体平移）；整条链出得了程序"""
    bot, top = _incl_cone()
    tips, axes = FA.swarf(bot, top, R_TOOL, below=1.0)
    m = machines.get("EX-5AX-AC")
    rots = FA.rotary_path(m["model"], axes)
    a = [r["A"] for r in rots]
    span = max(a) - min(a)
    record(("斜放圆锥台 A 摆角", "inclined cone A swing"), span, 2 * TILT, tol=0.05, unit="°", formula="2 × 倾角")
    assert span == pytest.approx(2 * TILT, abs=0.05)
    m2 = copy.deepcopy(m["model"])
    cax = next(x for x in m2["axes"] if x["id"] == "C")
    cax["point_mm"] = [float(cax.get("point_mm", [0, 0, 0])[0]) + 0.01, *list(cax.get("point_mm", [0, 0, 0]))[1:]]
    dev = []
    for p, w, r in zip(tips, axes, rots):
        pw = np.add(p, [0.0, 0.0, 100.0])                    # 工件零点同 C3a 标准题（work_offset 0, 0, 100；刀长 120）
        q = K.inverse(m["model"], pw, w, tool_length=120.0, prefer=r)
        dev.append(np.subtract(K.forward(m2, q, 120.0)[0], pw))
    dev = np.array(dev)
    spread = float(np.ptp(np.linalg.norm(dev[:, :2] - dev[:, :2].mean(axis=0), axis=1)))
    assert spread > 1e-3                                   # 偏差随位置变（正放时是整体平移，spread = 0）
    def out(p_, k=35.0):                                  # 沿水平径向往外 k
        u = np.array([p_[0], p_[1], 0.0]) / math.hypot(p_[0], p_[1])
        return np.add(p_, k * u)

    a0, ae = out(tips[0]), out(tips[-1])
    mv = [{"t": "rapid", "x": a0[0], "y": a0[1], "z": 20.0, "axis": list(axes[0])},
          {"t": "rapid", "x": a0[0], "y": a0[1], "z": a0[2], "axis": list(axes[0])}]
    mv += [{"t": "feed", "x": p_[0], "y": p_[1], "z": p_[2], "axis": list(w), "f": 600.0} for p_, w in zip(tips, axes)]
    mv += [{"t": "feed", "x": ae[0], "y": ae[1], "z": ae[2], "axis": list(axes[-1]), "f": 600.0},
           {"t": "rapid", "x": ae[0], "y": ae[1], "z": 20.0, "axis": list(axes[-1])}]
    prog = {"number": 7102, "title": "斜放圆锥台", "ops": [{"tool": {"n": 1, "d": 2 * R_TOOL, "kind": "endmill"}, "spindle": {"rpm": 6000},
                                                        "safe": 20.0, "title": "锥面侧刃", "simul5": True, "moves": mv}]}
    st = {"mode": "program", "machine": "EX-5AX-AC", "program": prog, "stock": {"box": [-46, -46, 46, 46], "height": 30},
          "post": "fanuc", "machine_sim": {"work_offset_mm": [0, 0, 100], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    # ADR-0188（书 22 章⑥）起查刀杆碰剩余材料：示例刀库 EM10 刃长 22，斜放 15° 那一侧刀轴倒 45°，刀杆蹭到没切的毛坯——报错误不出程序
    r = cam.run(st)
    assert r["status"] == "ok", r["messages"]
    assert any("刀杆碰到剩余材料" in c["text"] for c in r["data"]["programs"][0]["checks"] if c["level"] == "error")
    import json
    from pathlib import Path

    from analysis.cam import tools as T

    lib = json.loads(Path(T.EXAMPLE).read_text(encoding="utf-8"))           # 测试用：同一把刀，刃长加到 60（虚构的长刃刀）
    next(t for t in lib["tools"] if t["id"] == "EM10")["flute_length_mm"] = 60.0
    (tmp_path / "long.json").write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    st["machine_sim"]["tool_library"] = str(tmp_path / "long.json")
    r = cam.run(st)
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    record_verdict(("五轴联动：斜放圆锥台整条链出程序", "5-axis: inclined cone runs the whole chain"), "pass", "pass")


def test_ball_radius_two_percent_smaller_is_caught():
    """书 29 章⑤（变异测试）：球头半径小 2%（R5 → R4.9）时，平面上平行刀路行距 2 的残留高度
    h = R − √(R² − (s/2)²) 从 0.1010 变 0.1031——比对按公式算出的 h 能分开两者（原来标准题全用名义半径，变异不变红）"""
    h = lambda r, s: r - math.sqrt(r * r - (s / 2) ** 2)
    from freecad_addon.fc import cam_surface_eval as E

    assert E.theory_parallel(5.0, 2.0) == pytest.approx(h(5.0, 2.0), rel=1e-12)
    assert abs(E.theory_parallel(4.9, 2.0) - E.theory_parallel(5.0, 2.0)) > 1e-3


def test_continuous_axis_searches_beyond_one_turn():
    """书 29 章⑤（变异测试）：连续 C 轴走 3 圈（刀轴绕 3 周、倾 15°），C 要连续走到 1080°——“只找 ±1 圈”的实现会在第二圈甩回"""
    th = np.radians(np.linspace(0.0, 1080.0, 361))
    s = math.sin(math.radians(15.0))
    axes = np.c_[s * np.cos(th), s * np.sin(th), np.full(th.size, math.cos(math.radians(15.0)))]
    c = [r["C"] for r in FA.rotary_path(machines.get("EX-5AX-AC")["model"], axes)]
    assert max(abs(b - a) for a, b in itertools.pairwise(c)) < 3.01 and abs(c[-1] - c[0]) == pytest.approx(1080.0, abs=1e-6)


def test_tungaloy_ranges_hold_for_every_grade():
    """书 32 章④：泰珂洛一把刀片不分材质，样本按材质分行——范围取各材质的交集，TM 的 P 组中点落在 T9215、T9225 两种材质的范围里"""
    from analysis.cam import tools as T

    lib = T.load(T.Path(T.__file__).parent / "libraries/tungaloy.json")
    t = next(x for x in lib["tools"] if x["id"].endswith("-TM") and x.get("cutting"))
    p = next(c for c in t["cutting"] if c["iso_group"] == "P")
    mid = (p["vc_m_min"]["min"] + p["vc_m_min"]["max"]) / 2
    assert 150.0 <= p["vc_m_min"]["min"] and p["vc_m_min"]["max"] <= 300.0 and 150.0 <= mid <= 300.0
    assert "交集" in t["source"]["page"]


def test_zcc_d20_rows_read():
    """书 32 章⑨：株洲钻石 GM-2E、GM-3E 的 Ø20 原来读漏了（直径与数字行之间夹着侧栏文字），现在有切削参数"""
    from analysis.cam import tools as T

    lib = T.load(T.Path(T.__file__).parent / "libraries/zcc-ct.json")
    for i in ("GM-2E-D20.0", "GM-3E-D20.0"):
        assert next(x for x in lib["tools"] if x["id"] == i).get("cutting")


def _real_machines():
    import glob
    import json
    from pathlib import Path

    out = []
    for f in sorted(glob.glob(str(Path(machines.__file__).parent / "machines/*.json"))):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        if not d.get("example"):
            out.append((Path(f).stem, d["kind"]))
    return out


@pytest.mark.parametrize("name,kind", _real_machines())
def test_every_real_machine_file_runs_or_asks_for_data(name, kind):
    """书 29 章⑤：测试偏向示例机床——每个真实机床文件跑一遍：要么拒绝并说清缺哪些数据（规格页没公开的），
    要么出得了程序且缺数据处报未知；不允许缺数据却全“通过”"""
    if kind == "mill":
        r = cam.run({"mode": "mill", "machine": name, "stock": {"box": [0, 0, 100, 60], "height": 40},
                     "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8, "tool_d": 10}]})
    else:
        r = cam.run({"mode": "turn", "machine": name, "segments": [[40, 40], [24, 30]], "chamfer_mm": 1})
    if r["status"] != "ok":
        assert any("按实机填好" in m for m in r["messages"]), r["messages"]
        return
    levels = {c["level"] for p in r["data"]["programs"] for c in p["checks"]}
    assert "unknown" in levels, levels                       # 真实机床文件总有规格页没公开的数据

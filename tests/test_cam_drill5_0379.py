"""ADR-0379：五轴逐孔钻（对标清单 C2）——任意方向的孔在一道工序里逐孔转刀轴钻（安全球连接），不按方向拆装夹。
修之前：程序里的 drill5 工序不认（analysis.cam.drill5 不存在，各项红）；修之后绿。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import drill5 as D5
from tests.verification import record

RR = 3.4                                                       # Ø6.8 钻头半径
TIP_H = RR / math.tan(math.radians(59.0))                       # 118° 钻尖锥高


def _ax(tilt, az):
    t, a = math.radians(tilt), math.radians(az)
    return [math.sin(t) * math.cos(a), math.sin(t) * math.sin(a), math.cos(t)]


HOLES_TOP = [{"p": [0, 0, 0], "axis": [0, 0, 1], "depth": 10}, {"p": [25, 0, 0], "axis": _ax(30, 0), "depth": 12},
             {"p": [-25, 10, 0], "axis": _ax(40, 135), "depth": 9}, {"p": [0, -18, 0], "axis": _ax(35, -90), "depth": 11, "peck": 4}]
HOLES_RADIAL = [{"p": [10, 0, 20], "axis": [0, 0, 1], "depth": 10}, {"p": [-10, 20, 0], "axis": [0, 1, 0], "depth": 8},
                {"p": [0, -20, 0], "axis": [0, -1, 0], "depth": 9, "peck": 3}, {"p": [20, 0, -20], "axis": [0, 0, -1], "depth": 7}]


def _exact(holes):
    """钻掉的体积：孔口在平面上、孔轴过孔口中心——斜孔口两边一进一出对称抵消，等于 πr²·(深 − 锥高) + 锥体 ⅓πr²·锥高"""
    return sum(math.pi * RR * RR * (h["depth"] - TIP_H) + math.pi * RR * RR * TIP_H / 3 for h in holes)


def _setup(machine="EX-5AX-AC", post="fanuc", holes=HOLES_TOP):
    s = {"mode": "program", "machine": machine, "post": post,
         "program": {"number": 7401, "title": "五轴逐孔钻", "ops": [{"tool": {"n": 1, "d": 6.8, "kind": "drill", "tip_angle": 118}, "spindle": {"rpm": 3000},
                                                                  "safe": 5.0, "title": "逐孔钻", "drill5": {"holes": holes, "f": 200, "r_clear": 2}}]},
         "stock": {"box": [-40, -30, 40, 30], "height": 40, "top": 0},
         "machine_sim": {"work_offset_mm": [0, 0, 130], "tools": {"1": {"tool": "DR6.8", "length_mm": 120}}}}
    if machine == "EX-VMC4A":
        s["stock"] = {"box": [-40, -20, 40, 20], "height": 40, "top": 20}
        s["machine_sim"]["work_offset_mm"] = [0, 0, 125]
    return s


def test_moves_structure():
    """单元：每个孔 R 平面 → 钻到底（刀尖沿 −孔轴走孔深）→ 退 R；啄钻按 G83 展开；孔与孔之间在安全球面上连接（到球心距离 = 半径）"""
    c, R = np.zeros(3), 60.0
    mv = D5.moves(HOLES_TOP, 200.0, 2.0, c, R)
    feeds = [m for m in mv if m["t"] == "feed"]
    bottoms = [np.array([m["x"], m["y"], m["z"]]) for m in feeds]
    for h in HOLES_TOP:
        want = np.asarray(h["p"], float) - h["depth"] * np.asarray(h["axis"], float)
        assert min(float(np.linalg.norm(b - want)) for b in bottoms) < 1e-9
    assert len(feeds) == 3 + math.ceil(11 / 4)                       # 啄钻 11 深、每次 4：3 次进给
    link = [m for m in mv if m.get("link")]
    assert link and all(abs(math.dist((m["x"], m["y"], m["z"]), c) - R) < 1e-9 for m in link)
    assert all(abs(float(np.linalg.norm(m["axis"])) - 1.0) < 1e-12 for m in mv)


@pytest.mark.parametrize("machine", ["EX-5AX-AC", "EX-5AX-BC"])
def test_five_axis_drill_volume(machine):
    """顶面上直孔 + 三个 30°–40° 斜孔（一个啄钻）：一道工序出正式程序、整机仿真不报错（钻头没写刀柄，结论“待确认”）；去料与解析体积差 < 1.5%（dexel 网格 0.5 mm）"""
    p = cam.run(_setup(machine))["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert p["machine_sim"]["status"] in ("pass", "unknown")              # unknown：钻头没写刀柄外形，刀柄碰撞没查
    ex = _exact(HOLES_TOP)
    if machine == "EX-5AX-AC":
        record(("五轴逐孔钻：四个任意方向孔的去料体积", "5-axis drill: removed volume of four holes in arbitrary directions"),
               p["sim"]["removed_mm3"], ex, tol=0.015, unit="mm³", formula="Σ πr²(d − h) + ⅓πr²h，h = r / tan59°")
    assert p["sim"]["removed_mm3"] == pytest.approx(ex, rel=0.015)


@pytest.mark.parametrize("post", ["fanuc", "siemens", "heidenhain", "haas-mill", "hnc", "mitsubishi-m800-mill"])
def test_five_axis_drill_posts(post):
    """开了刀尖跟随的五轴：各家五轴联动写法都出正式程序（回读一致）"""
    p = cam.run(_setup(post=post))["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]


@pytest.mark.parametrize("post", ["fanuc", "siemens"])
def test_four_axis_radial_holes(post):
    """四轴立加（EX-VMC4A，A 轴线过工件零点）：上、下、±Y 四个径向孔一道工序钻完，转台联动写 X Y Z A（ADR-0376）；去料差 < 1.5%"""
    p = cam.run(_setup("EX-VMC4A", post, HOLES_RADIAL))["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    assert "A90.0" in t and "A180.0" in t or "A-90.0" in t
    assert p["sim"]["removed_mm3"] == pytest.approx(_exact(HOLES_RADIAL), rel=0.015)


def test_drill5_errors():
    """孔深不是正数、没有孔、没毛坯又没写安全球：报设置错误"""
    s = _setup(holes=[{"p": [0, 0, 0], "axis": [0, 0, 1], "depth": 0}])
    r = cam.run(s)
    assert r["status"] == "failed" and "深度要大于 0" in r["messages"][0]
    r = cam.run(_setup(holes=[]))
    assert r["status"] == "failed" and "没有孔" in r["messages"][0]
    s = _setup()
    s.pop("stock")
    r = cam.run(s)
    assert r["status"] == "failed" and "安全球" in r["messages"][0]

"""ADR-0372：三维开粗、五轴联动的进退刀打标记（对标清单 H4）——刀路显示上螺旋下刀、沿刀轴切入算“下刀”（红），沿刀轴退出算“退刀”（紫）。
修之前：螺旋下刀（螺旋角 2°）按 45° 规则判成“切削”；刀轴倾斜超过 45° 时沿刀轴切入 / 退出也判成“切削”——这两条红；修之后绿。"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import fiveaxis as FA
from analysis.cam import path_display as PD
from analysis.cam import rough3d as R3


def _kinds(moves):
    return [s["kind"] for s in PD.segments(moves)]


def _region():
    pts = [(30.0 + 10 * math.cos(t), 20.0 + 10 * math.sin(t)) for t in np.linspace(0, 2 * math.pi, 40)]
    return {"HelixCenterPoint": (24.0, 20.0), "StartPoint": (30.0, 20.0), "AdaptivePaths": [(R3.CUT, pts)]}


def test_rough3d_helix_entry_is_plunge():
    """三维开粗一层：螺旋下刀的每一段都显示成下刀；切削段照样是切削"""
    mv = R3.level_moves([_region()], z=-3.0, z_above=0.0, safe=10.0, f=1000.0, f_plunge=300.0, ramp="helix")
    helix = [m for m in mv if m.get("t") == "feed" and m.get("f") == 300.0]
    assert len(helix) >= 8 and all(m.get("entry") for m in helix)
    k = _kinds(mv)
    assert k.count("plunge") >= 8 and "cut" in k
    first_cut = next(i for i, x in enumerate(k) if x == "cut")
    assert all(x in ("rapid", "plunge") for x in k[:first_cut])          # 切削之前只有快移和下刀


def test_rough3d_air_entry_is_plunge():
    """空处下刀（AirEntry）：下到层高、横移、慢速进到螺旋中心、走一圈——都显示成下刀"""
    reg = {**_region(), "AirEntry": (60.0, 20.0, 40.0, 20.0)}
    mv = R3.level_moves([reg], z=-3.0, z_above=0.0, safe=10.0, f=1000.0, f_plunge=300.0, ramp="helix")
    ent = [m for m in mv if m.get("entry")]
    assert len(ent) == 3 + 36 + 1
    k = _kinds(mv)
    first_cut = next(i for i, x in enumerate(k) if x == "cut")
    assert all(x in ("rapid", "plunge") for x in k[:first_cut])


def test_fiveaxis_tilted_entry_exit_marked():
    """五轴联动：刀轴倾斜 53°（比 45° 还平）时，沿刀轴切入显示成下刀、沿刀轴退出（clear_z）显示成退刀"""
    a = np.array([0.8, 0.0, 0.6])
    tips = [np.array([x, 0.0, 0.0]) for x in np.linspace(0, 20, 11)]
    mv = FA.link_moves([(tips, [a] * len(tips))], f=800.0, safe_dist=5.0, clear_z=10.0)
    k = _kinds(mv)
    assert "plunge" in k and k[-1] == "retract"
    assert k[k.index("plunge") + 1:-1] and all(x == "cut" for x in k[k.index("plunge") + 1:-1])
    feeds = [m for m in mv if m["t"] == "feed"]
    assert feeds[0].get("entry") and feeds[-1].get("exit")
    assert sum(1 for m in feeds if m.get("entry")) == 1

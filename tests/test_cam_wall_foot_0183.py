"""墙根的两个漏判（ADR-0183）：陡缓分区的等高层排到墙根；残料开粗按刀身会碰到的料判，大刀留在角里的料从最上层起一层层铣。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import finish3d as F
from analysis.cam import rough3d as R3


def pocket(x0=-20.0, x1=20.0, y0=-15.0, y1=15.0, H=14.0):
    """方腔：底 z = 0，四面竖墙高 H，墙外顶面 z = H（外框 x ±30、y ±25），直角竖角"""
    T = []

    def quad(a, b, c, d):
        T.extend([[a, b, c], [a, c, d]])

    quad((x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0))
    quad((x0, y0, 0), (x0, y1, 0), (x0, y1, H), (x0, y0, H))
    quad((x1, y0, 0), (x1, y0, H), (x1, y1, H), (x1, y1, 0))
    quad((x0, y0, 0), (x0, y0, H), (x1, y0, H), (x1, y0, 0))
    quad((x0, y1, 0), (x1, y1, 0), (x1, y1, H), (x0, y1, H))
    X0, X1, Y0, Y1 = -30, 30, -25, 25
    quad((X0, Y0, H), (x0, Y0, H), (x0, Y1, H), (X0, Y1, H))
    quad((x1, Y0, H), (X1, Y0, H), (X1, Y1, H), (x1, Y1, H))
    quad((x0, Y0, H), (x1, Y0, H), (x1, y0, H), (x0, y0, H))
    quad((x0, y1, H), (x1, y1, H), (x1, Y1, H), (x0, Y1, H))
    return np.array(T, float)


@pytest.mark.parametrize(("d", "node_min"), [(20.0, 4.0), (10.0, 9.0)])
def test_waterline_levels_reach_wall_foot(d, node_min):
    """14 高的竖墙：球头刀贴墙时刀位在墙根是一道竖崖（陡区结点最低只到 H − R）。等高层要排到底面 0，
    墙上每个高度都有等高刀（原来只排到 H − R，墙下段留给平行走刀一刀刮掉）；整条刀路不过切"""
    M = F.Mesh(pocket())
    c = F.Cutter.from_spec({"kind": "ballend", "d": d})
    res = F.steep_shallow(M, c, (-30, -25), (30, 25), tol=0.01, cusp=0.01, floor=0.0)
    assert res["cl"]["z"][res["steep_mask"]].min() == pytest.approx(node_min, abs=0.05)
    lv = np.array(res["levels"])
    assert lv[-1] == pytest.approx(0.0) and -np.diff(lv).max() <= res["stepover"] + 1e-9
    sp = np.vstack(res["steep"])
    assert sp[:, 2].min() == pytest.approx(0.0, abs=1e-6)
    order = F.order_paths(res["steep"]) + res["shallow"]
    mv = F.path_moves(M, c, order, safe=20, f=1000, f_plunge=300, link_max=2 * res["stepover"], floor=0.0, comment="陡缓分区")
    assert F.moves_check(M, c, mv, 0.01, floor=0.0) == []


def _rough_prev(z=0.3, step=2.0):
    """φ20 平底刀在腔底（留 0.3）往复清一遍：刀心 x ∈ [−9.7, 9.7]、y ∈ [−4.7, 4.7]，直角竖角里留下料"""
    mv = [{"t": "rapid", "x": -9.7, "y": -4.7, "z": 20.0}]
    ys = np.arange(-4.7, 4.7 + 1e-9, step)
    for k, y in enumerate(ys):
        xa, xb = (-9.7, 9.7) if k % 2 == 0 else (9.7, -9.7)
        mv += [{"t": "feed", "x": xa, "y": float(y), "z": z, "f": 1000}, {"t": "feed", "x": xb, "y": float(y), "z": z, "f": 1000}]
    return mv


def test_rest_counts_material_beside_the_tool():
    """φ20 开粗后 φ10 残料开粗：角里的料不在 φ10 任何刀心正下方（φ20 已铣过那里），按刀身会碰到的料判，
    从最上面一层起四个角都有要铣的格子（原来只看刀心下方，一层都没有）"""
    tri = pocket()
    lo, hi = (-30.0, -25.0, 0.0), (30.0, 25.0, 14.0)
    r = R3.plan(tri, lo, hi, {"kind": "endmill", "d": 10}, stepdown=1.0, radial=0.3, tol=0.2,
                rest_ops=[({"kind": "endmill", "d": 20}, _rough_prev())])
    assert r["levels"] and r["levels"][0]["z"] >= 13.0 - 1e-9
    g = r["grid"]
    xs, ys = g.centers()
    top = r["levels"][0]["to_cut"]
    for sx in (-1, 1):
        for sy in (-1, 1):
            corner = ((sx * xs[:, None] > 10) & (sy * ys[None, :] > 5))
            assert (top & corner).any()
    mid = (np.abs(xs[:, None]) < 8) & (np.abs(ys[None, :]) < 3)
    assert not any((L["to_cut"] & mid).any() for L in r["levels"])      # φ20 铣到位的中间不碰

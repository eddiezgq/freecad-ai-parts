"""ADR-0337：毛坯模型用到三维开粗的料顶函数和倾斜面 / 五轴联动的 dexel 仿真——纯计算标准题"""

import numpy as np

from analysis import cam
from analysis.cam import rest5x
from analysis.cam import rough3d as R3
from tests.verification import record

LO, HI = (0.0, 0.0, -20.0), (100.0, 60.0, 0.0)


def test_stock_top_follows_model():
    half = rest5x.box_triangles((0.0, 0.0, -20.0), (50.0, 60.0, 0.0))          # 毛坯模型只占方料的左半
    I3, z3 = np.eye(3), np.zeros(3)
    g = R3.Grid.cover(LO, HI, 1.0)
    xs, ys = g.centers()
    T_model = rest5x.stock_top(LO, HI, I3, z3, stock_tri=half)(g)
    T_box = rest5x.stock_top(LO, HI, I3, z3)(g)
    inner = (xs[:, None] > 1) & (xs[:, None] < 49) & (ys[None, :] > 1) & (ys[None, :] < 59)
    outer = (xs[:, None] > 51) & (xs[:, None] < 99) & (ys[None, :] > 1) & (ys[None, :] < 59)
    assert np.all(np.isneginf(T_model[outer]))                                   # 模型外面是空气
    assert np.allclose(T_model[inner], T_box[inner]) and np.all(T_box[inner | outer] >= 0.0)  # 模型里与方料一样（只多不少：取到上一格）
    assert np.all(T_box[inner | outer] <= rest5x.DEXEL_H + 1e-9)


def test_dexel_sim_stock_volume():
    half = rest5x.box_triangles((0.0, 0.0, -20.0), (50.0, 60.0, 0.0))
    h = 0.5
    st = cam._dexel_stock(list(LO), list(HI), h, 3.0, {"top_triangles": half})
    box = cam._dexel_stock(list(LO), list(HI), h, 3.0, {})
    v, vb = st.volume(2), box.volume(2)
    assert abs(v - 60000.0) / 60000.0 < 0.02 and abs(vb - 120000.0) / 120000.0 < 0.02
    for k in range(3):                                                     # 三个方向的射线都按模型
        assert abs(st.volume(k) - 60000.0) / 60000.0 < 0.02
    record(("倾斜面 / 五轴仿真的初始毛坯体积（毛坯模型 50 × 60 × 20）", "tilted / 5-axis simulation initial stock volume (stock model 50 × 60 × 20)"),
           v, 60000.0, tol=0.02, unit="mm³")

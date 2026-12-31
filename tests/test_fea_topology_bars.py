"""刚好在最小壁厚上下的受力杆：抹匀时补厚，不许打洞（细则-F23；12-29 L 形支架查出，F21 就有）"""

from pathlib import Path

import numpy as np

from analysis.fea.topology import solid


def test_bars_at_the_limit_stay_solid():
    """真结果的截面（L 形支架留 45 %，杆粗 6–7 mm，要求 6 mm）：修之前五根斜杆都被打成一串洞，抹匀后只剩淡影，零件断成 4 块"""
    rho = np.load(Path(__file__).parent / "data/fea_topology_bracket_section.npz")["rho"] / 255.0
    n = len(rho)
    active = np.ones((n, n, 8), bool)
    active[27:, 27:] = False                                       # L 形：两臂宽 40，格子 1.49 mm
    M = {"active": active}
    v, pad = solid._extend(M, np.repeat(rho[:, :, None], 8, 2) * active)
    h = (100 / 67, 100 / 67, 1.5)
    held = np.pad(~active, pad, constant_values=True) & (v >= 0.5)
    out = solid._tidy(v, held, h, 0.36 * 6.0, 6.0, float((v >= 0.5).mean()))[:, :, pad + 4]
    was = np.pad(rho * active[:, :, 0], pad)
    from scipy.ndimage import distance_transform_edt

    core = distance_transform_edt(was >= 0.5) >= 2.0                # 原来杆的中线附近
    core &= np.pad(active[:, :, 0], pad)
    assert core.sum() > 300
    assert out[core].min() > 0.5, out[core].min()

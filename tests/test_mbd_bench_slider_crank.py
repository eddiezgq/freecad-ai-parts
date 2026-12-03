"""基准题：IFToMM 曲柄滑块（曲柄、连杆等长，10 s 里经过 11 次奇异位形）与单自由度方程参考解对比（问渠 CAD 0.7.3）"""

from analysis.mbd.benchmarks import slider_crank as S
from analysis.mbd.dae import run as R


def test_reference_solution_conserves_energy():
    import numpy as np

    t = np.linspace(0, S.T_END, 1001)
    th, thd = S.reference(t)
    e = [S.energy(a, b) for a, b in zip(th, thd, strict=True)]
    assert max(e) - min(e) < 1e-9
    assert (th[-1] - S.TH0) / (2 * np.pi) > 5            # 转 5 圈多，每圈两次奇异位形


def test_passes_the_singular_positions_and_matches_the_reference():
    d, _msgs = R.run_model(S.model())
    assert all(v["status"] == "pass" for v in d["verification"]), d["verification"]
    c = S.compare(d)
    assert c["branch_ok"]                                # 没有拐到另一条支路
    assert c["x_q_m"] < 5e-5 and c["theta_rad"] < 5e-5   # 实测 1.5e-5 m、1.2e-5 rad（MUBO 论文各方法之间差 3e-5 m）
    assert c["energy_j"] < 2e-5                          # 实测 5.3e-6 J（机械能 13.6 J）

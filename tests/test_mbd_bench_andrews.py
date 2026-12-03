"""基准题 6.2：Andrews 挤压机构与 IVP 测试集公开参考解（16 位有效数字）对比（问渠 CAD 0.7.3）"""

from analysis.mbd.benchmarks import andrews as A
from analysis.mbd.dae import run as R


def test_start_configuration_closes_the_three_loops():
    assert A.closure() < 1e-15


def _max_err(**kw):
    d, _msgs = R.run_model(A.model(output_steps=300, **kw))
    assert all(v["status"] == "pass" for v in d["verification"]), d["verification"]
    return max(abs(c["err"]) for c in A.compare(d)), d


def test_default_settings_match_the_reference_to_1e_6_rad():
    err, d = _max_err()
    assert err < 1e-6                      # 实测 4.5e-7 rad（β 转了 15.8 rad，约 2.5 圈）
    assert len(d["redundant_constraints"]) == 9      # 平面机构用空间转动副：9 条平面外重复限制


def test_tight_tolerance_matches_the_reference_to_1e_8_rad():
    err, _d = _max_err(integrator="DOP853", rtol=1e-10)
    assert err < 1e-8                      # 实测 1.7e-9 rad（相对 1e-10）

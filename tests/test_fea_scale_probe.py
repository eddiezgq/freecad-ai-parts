"""F3 查实工具 tools/fea_scale_probe.py 的纯函数部分：线程环境、逐位比对。不调用求解器。"""

from __future__ import annotations

from tools.fea_scale_probe import compare, thread_env


def test_thread_env_opens_only_one_place():
    assert thread_env("base", 4) == {"FAP_CCX_THREADS": "1", "CCX_NPROC_EQUATION_SOLVER": "1",
                                     "CCX_NPROC_STIFFNESS": "1", "CCX_NPROC_RESULTS": "1"}
    eq = thread_env("eq", 4)
    assert eq["FAP_CCX_THREADS"] == "4" and eq["CCX_NPROC_EQUATION_SOLVER"] == "4"
    assert eq["CCX_NPROC_STIFFNESS"] == eq["CCX_NPROC_RESULTS"] == "1"
    assert thread_env("all", 4) == {"FAP_CCX_THREADS": "4"}


def test_compare_is_bitwise():
    base = {"a": 1.0, "b": 2.0, "c": "pass"}
    assert compare(base, dict(base))["different"] == 0
    c = compare(base, {"a": 1.0, "b": 2.0 * (1 + 1e-12), "c": "fail", "d": 3.0})
    assert c["different"] == 2 and c["same"] == 1 and c["missing"] == ["d"]
    assert 0 < c["max_rel"] < 2e-12 and c["worst"][0]["key"] == "c"

"""ADR-0212 F9-8：验证题的变异测试。

1. 变异本身做了它说的事（改写 .inp 的 E、ν、ρ、载荷；不改别的）。
2. 验证手册每题写了“能抓住的错误”（catches），与变异测试的结果（docs/verification/mutation.json）一致；
   每种变异至少有一道题抓住；VM-68 以后的新题必须至少抓住一种（新题先在有错的版本上确认失败）。
3. 抽几道快题真跑：不变异通过、注入对应的错误失败（tools/fea_mutation.py 全跑一遍要几个小时，CI 只抽查）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "mutation"))
import ccx_mutant

sys.path.insert(0, str(ROOT / "tools"))
import fea_mutation

INP = """*NODE
1, 0, 0, 0
*MATERIAL, NAME=M1
*ELASTIC
210000, 0.3
*DENSITY
7.85e-09
*STEP
*STATIC
*CLOAD
5, 3, -100
*DLOAD
E1, P1, 10
EALL, GRAV, 9810, 0, 0, -1
*END STEP
"""


@pytest.mark.parametrize("mut,changed", [
    ("E101", ["212100, 0.3"]), ("E105", ["220500, 0.3"]), ("NU25", ["210000,0.25"]), ("RHO103", ["8.0855e-09"]),
    ("LOAD102", ["5, 3,-102", "E1, P1,10.2", "EALL, GRAV,10006.2, 0, 0, -1"]),
])
def test_solver_input_mutants_change_only_their_target(mut, changed):
    out = ccx_mutant.mutate(INP, mut).splitlines()
    diff = [b.replace(" ", "") for a, b in zip(INP.splitlines(), out, strict=True) if a != b]
    assert diff == [c.replace(" ", "") for c in changed]
    assert ccx_mutant.mutate(INP, "") == INP


@pytest.mark.parametrize("card,line,mut,want", [
    ("*HYPERELASTIC, NEO HOOKE", "0.5,0.02", "HYPER105", "0.525,0.02"), ("*HYPERELASTIC, MOONEY-RIVLIN", "0.16,0.04,0.02", "HYPER105", "0.168,0.042,0.02"),
    ("*HYPERELASTIC, OGDEN, N=2", "0.3,1.3,-0.01,-2,0.02,0", "HYPER105", "0.315,1.3,-0.0105,-2,0.02,0"), ("*CREEP, LAW=NORTON", "1e-15,5,0", "CREEP105", "1.05e-15,5,0"),
    ("*ORIENTATION, NAME=O", "1,0,0,0,1,0", "PLY5", "0.996194698,0.087155743,0.000000000,-0.087155743,0.996194698,0.000000000"),
])
def test_nonlinear_material_mutants(card, line, mut, want):
    assert ccx_mutant.mutate(f"{card}\n{line}\n", mut) == f"{card}\n{want}\n"
    assert ccx_mutant.mutate(f"{card}\n{line}\n", "E105") == f"{card}\n{line}\n"


def _cases():
    return json.loads((ROOT / "assist" / "fea_verification_cases.json").read_text(encoding="utf-8"))["cases"]


def _matrix():
    return json.loads((ROOT / "docs" / "verification" / "mutation.json").read_text(encoding="utf-8"))


def test_every_case_states_what_it_catches():
    m = _matrix()
    assert set(m["mutants"]) == set(fea_mutation.MUTANTS)
    cat = json.loads((ROOT / "assist" / "fea_verification_cases.json").read_text(encoding="utf-8"))
    assert {k: v["zh"] for k, v in cat["mutants"].items()} == {k: f"{v[0]}：{v[1]}" for k, v in fea_mutation.MUTANTS.items()}
    for c in _cases():
        assert c["id"] in m["catches"], f"{c['id']} 不在变异测试结果里：新题要先跑 tools/fea_mutation.py"
        assert c["catches"] == m["catches"][c["id"]], c["id"]
        assert set(c["catches"]) <= set(fea_mutation.MUTANTS)
        if int(c["id"].split("-")[1]) > 68:
            assert c["catches"], f"{c['id']}：新题要先在注入错误的版本上确认失败"


def test_every_mutant_is_caught_by_some_case():
    m = _matrix()
    missed = [k for k, ids in m["killed"].items() if not ids]
    assert not missed, f"没有一道验证题抓住：{missed}"


def test_baseline_passes():
    st = _matrix()["status"]["BASE"]
    assert all(v in ("pass", "skip") for v in st.values()), {k: v for k, v in st.items() if v not in ("pass", "skip")}


# ---------------------------------------------------------------- 抽查：真跑


def _run(test: str, mut: str) -> int:
    ccx = shutil.which("ccx")
    env = dict(os.environ, CCX_REAL=ccx or "", MUT=mut, FAP_CCX=str(ROOT / "tools" / "mutation" / "ccx_mutant.py"),
               PYTHONPATH=os.pathsep.join([str(ROOT / "tools" / "mutation"), str(ROOT)]))
    env.pop("FAP_VERIFICATION_OUT", None)
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "mutplugin", test], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=1800, check=False).returncode


SPOT = {"E105": "VM-05", "NU25": "VM-37", "RHO103": "VM-39", "LOAD102": "VM-41", "VMSHEAR": "VM-40", "DATAE105": "VM-19",
        "TRUSTTOL": "VM-57"}                              # 变异 → 抓住它的最快一道题（按 12-10 变异测试的用时挑）


@pytest.mark.parametrize("mut", sorted(SPOT))
def test_spot_check_case_fails_only_under_its_mutant(mut):
    from tests.test_fea_bench import _need_fea

    _need_fea()
    if not shutil.which("ccx"):
        pytest.skip("抽查要 PATH 里的 ccx（真正的求解器由包装器调用）")
    vm = SPOT[mut]
    test = next(c["test"] for c in _cases() if c["id"] == vm)
    assert mut in _matrix()["catches"][vm]
    assert _run(test, "") == 0, f"{vm} 不变异应当通过"
    assert _run(test, mut) != 0, f"{vm} 在 {mut} 下应当失败"

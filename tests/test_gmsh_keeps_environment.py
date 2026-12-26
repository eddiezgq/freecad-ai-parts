"""Gmsh 初始化不许改掉本进程传给子进程的 PATH、PYTHONPATH（2026-12-26：问渠 CAD 里先 AI 设计，再软件自检，自检进程起不来）。"""

import json
import os
import subprocess
import sys

import pytest

CODE = """
import json, os, subprocess, sys
show = [sys.executable, "-c", "import json, os; print(json.dumps([os.environ.get('PATH'), os.environ.get('PYTHONPATH')]))"]
os.environ["PATH"] = os.pathsep.join([os.environ["PATH"]] + ["/no/such/folder/%03d" % i for i in range(300)])
os.environ.pop("PYTHONPATH", None) if sys.argv[1] == "absent" else None
first = json.loads(subprocess.check_output(show))
from analysis.fea.geometry import _gmsh
_gmsh()
print(json.dumps([first, json.loads(subprocess.check_output(show))]))
"""


@pytest.mark.parametrize("pythonpath", ["present", "absent"])
def test_child_processes_get_the_same_paths_after_gmsh_starts(pythonpath):
    pytest.importorskip("gmsh")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=root)
    out = subprocess.run([sys.executable, "-c", CODE, pythonpath], env=env, cwd=root, capture_output=True, text=True, check=True).stdout
    first, after = json.loads(out.strip().splitlines()[-1])
    assert after == first and len(first[0]) > 5000

"""单元测试分份并行（.github/scripts/ci_shard.py，ADR-0067 补充）：每个测试文件恰好在一份里，不漏不重。"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ci_shard", ROOT / ".github/scripts/ci_shard.py")
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)


def _n() -> int:
    """ci.yml 里分几份：矩阵写的份数与命令里的总份数要一致"""
    yml = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    shards = [int(x) for x in re.search(r"shard: \[([\d, ]+)\]", yml)[1].split(",")]
    total = int(re.search(r"ci_shard\.py \$\{\{ matrix\.shard \}\} (\d+)", yml)[1])
    assert shards == list(range(1, total + 1))
    return total


def test_every_test_file_is_in_exactly_one_shard():
    import json

    names = S.files()
    assert len(names) > 600 and "tests/test_ci_shard.py" in names
    parts = S.split(names, json.loads(S.TABLE.read_text(encoding="utf-8")), _n())
    assert sorted(f for p in parts for f in p) == names


def test_split_is_balanced_deterministic_and_keeps_unknown_files():
    names = [f"tests/test_{i}.py" for i in range(50)]
    minutes = {names[0]: 30.0, names[1]: 20.0, names[2]: 20.0, names[3]: 10.0}
    a = S.split(names, minutes, 3)
    assert a == S.split(list(reversed(names)), minutes, 3)
    load = [sum(minutes.get(f, S.DEFAULT_MIN) for f in p) for p in a]
    assert max(load) - min(load) < 6 and sorted(f for p in a for f in p) == sorted(names)


def test_minutes_from_log(tmp_path):
    p = tmp_path / "x.log"
    p.write_text("2026-12-22T10:00:00.0000000Z tests/test_a.py::test_1 PASSED [ 1%]\n"
                 "2026-12-22T10:03:00.0000000Z tests/test_b.py::test_2[x y] SKIPPED (无) [ 2%]\n"
                 "2026-12-22T10:03:03.0000000Z tests/test_c.py::test_3 PASSED [ 3%]\n", encoding="utf-8")
    assert S.from_log(p) == {"tests/test_b.py": 3.0}

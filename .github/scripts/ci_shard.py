"""单元测试分几份并行跑（ADR-0067 补充）：按测试文件分，每份的预计用时尽量一样。

    python .github/scripts/ci_shard.py 1 3              # 打印第 1 份（共 3 份）的测试文件，一行一个
    python .github/scripts/ci_shard.py --from-log 日志…  # 用 pytest -v 的 CI 日志更新用时表（test_minutes.json）

用时表只影响分得匀不匀，不影响跑不跑：没登记的新文件按 0.1 分钟估，照样分到某一份里。
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TABLE = Path(__file__).with_name("test_minutes.json")
DEFAULT_MIN = 0.1


def files(root: Path = ROOT) -> list[str]:
    """pytest 会收集的全部测试文件（test_*.py 与 *_test.py，含子目录）"""
    t = root / "tests"
    return sorted({p.relative_to(root).as_posix() for pat in ("test_*.py", "*_test.py") for p in t.rglob(pat)})


def split(names: list[str], minutes: dict[str, float], n: int) -> list[list[str]]:
    """从最慢的文件起，依次放进当前最轻的一份；同样的输入总得同样的分法"""
    load, out = [0.0] * n, [[] for _ in range(n)]
    for f in sorted(names, key=lambda x: (-minutes.get(x, DEFAULT_MIN), x)):
        k = min(range(n), key=lambda i: (load[i], i))
        load[k] += minutes.get(f, DEFAULT_MIN)
        out[k].append(f)
    return [sorted(x) for x in out]


def from_log(path: Path) -> dict[str, float]:
    """GitHub 作业日志（每行带时间戳）→ 每个文件的分钟数"""
    rx = re.compile(r"^(\S+?)Z (tests/\S+?\.py)::.*(?:PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)")
    prev, tot = None, Counter()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = rx.match(line)
        if m:
            t = datetime.fromisoformat(m[1][:26])
            tot[m[2]] += (t - prev).total_seconds() / 60 if prev else 0.0
            prev = t
    return {f: round(v, 1) for f, v in sorted(tot.items()) if v >= 0.25}


def main(argv: list[str]) -> int:
    if argv[:1] == ["--from-log"]:
        new: dict[str, float] = {}
        for a in argv[1:]:
            new.update(from_log(Path(a)))
        TABLE.write_text(json.dumps(dict(sorted(new.items())), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{len(new)} 个文件，共 {sum(new.values()):.0f} 分钟 → {TABLE.name}")
        return 0
    i, n = int(argv[0]), int(argv[1])
    if not 1 <= i <= n:
        raise SystemExit(f"第 {i} 份 / 共 {n} 份：写法不对")
    print("\n".join(split(files(), json.loads(TABLE.read_text(encoding="utf-8")), n)[i - 1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

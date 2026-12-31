"""合并冲突没解完就提交，检查要红（12-30：STATUS.md 带着冲突标记推上了 #1507，当时没有一项检查会发现）"""

import subprocess
from pathlib import Path


def test_no_conflict_markers_committed():
    root = Path(__file__).parents[1]
    r = subprocess.run(["git", "grep", "-nIE", "^(<{7}|>{7}) "], cwd=root, capture_output=True, text=True, check=False)
    assert r.returncode in (0, 1), r.stderr
    assert not r.stdout, r.stdout[:500]

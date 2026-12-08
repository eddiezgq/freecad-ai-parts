"""决策记录编号不得重复（docs/adr/README.md）。历史重号登记在 LEGACY，不报错；新撞号由后合并的一方改号。"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

ADR = Path(__file__).resolve().parents[1] / "docs/adr"

LEGACY = {
    "0090": {"0090-manifest-eto-section.md", "0090-manifest-sampling.md"},
    "0115": {"0115-original-robot-cases.md", "0115-vendor-holder-codes.md"},
    "0125": {"0125-dialect-codes-rigid-tap.md", "0125-fea-face-signatures.md"},
    "0140": {"0140-axis-carrier-unpublished.md", "0140-hht-quaternion-mass-regularization.md"},
    "0173": {"0173-cam-3d-finishing-ui-flow.md", "0173-mbd-auto-hht-for-solid-contact.md"},
    "0174": {"0174-cam-dexel-exact-sweep.md", "0174-cam-hole-depth-reference.md"},
    "0175": {"0175-cam-machine-sim-shift-fast-path.md", "0175-mbd-animation-export-ffmpeg-lgpl.md"},
    "0184": {"0184-cam-rim-graze-and-stepdown-cap.md", "0184-f9-stiffness-schema.md"},
    "0191": {"0191-process-plan-schema.md", "0191-siemens-program-sections.md"},
}


def _by_number():
    groups = defaultdict(set)
    for f in ADR.glob("*.md"):
        m = re.match(r"^(\d{4})-", f.name)
        if m:
            groups[m.group(1)].add(f.name)
    return groups


def test_adr_numbers_unique():
    """同一编号只能有一个文件；登记过的历史重号除外，且历史重号不得再加文件"""
    bad = {n: sorted(fs) for n, fs in _by_number().items() if len(fs) > 1 and fs != LEGACY.get(n)}
    assert not bad, f"决策记录撞号，后合并的一方请改成下一个空号：{bad}"


def test_adr_legacy_table_matches_readme():
    """README 的历史重号表与 LEGACY 一致"""
    text = (ADR / "README.md").read_text(encoding="utf-8")
    for files in LEGACY.values():
        for name in files:
            assert f"]({name})" in text, name

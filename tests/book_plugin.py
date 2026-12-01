"""pytest 插件（tools/book_regress.py 用）：每个测试的结果写进环境变量 BOOK_REGRESS_REPORT 指的 JSON 文件"""

from __future__ import annotations

import json
import os
from pathlib import Path

_RESULTS: dict[str, dict] = {}


def pytest_runtest_logreport(report):
    cur = _RESULTS.setdefault(report.nodeid, {"outcome": "passed"})
    if report.when == "call":
        cur["outcome"] = "passed" if report.passed else "skipped" if report.skipped else "failed"
    elif report.failed:
        cur["outcome"] = "error"
    elif report.skipped and report.when == "setup":
        cur["outcome"] = "skipped"


def pytest_sessionfinish(session, exitstatus):
    out = os.environ.get("BOOK_REGRESS_REPORT")
    if out:
        Path(out).write_text(json.dumps(_RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")

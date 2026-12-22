"""CI 跑哪些作业（.github/scripts/ci_scope.sh，ADR-0067 / 0199 / 0292）：只改说明文档的 PR 只跑轻量检查，沾到别的文件就照旧全套。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/ci_scope.sh"
pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash") or not shutil.which("git"), reason="要 bash 与 git")


def _scope(tmp_path, change, event="pull_request", labels=""):
    """建一个小仓库，做一次改动，跑脚本，返回输出的开关"""
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def git(*a):
        return subprocess.run(["git", *a], cwd=tmp_path, env=env, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    for f in ("STATUS.md", "docs/adr/README.md", "docs/a.pdf", "examples/r/report.md", "engine/x.py"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text(f"{f}\n" * 20, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    change(tmp_path)
    git("add", "-A")
    git("commit", "-qm", "change")
    out = tmp_path / "out.txt"
    subprocess.run(["bash", str(SCRIPT)], cwd=tmp_path, check=True, capture_output=True,
                   env={**env, "GITHUB_EVENT_NAME": event, "GITHUB_OUTPUT": str(out), "GITHUB_SHA": git("rev-parse", "HEAD"),
                        "GITHUB_REPOSITORY": "a/b", "WF": "ci.yml", "BASE": base, "LABELS": labels})
    return dict(line.split("=", 1) for line in out.read_text().split())


def _touch(*names):
    def go(root):
        for n in names:
            (root / n).parent.mkdir(parents=True, exist_ok=True)
            (root / n).write_text("改了\n", encoding="utf-8")
    return go


def test_docs_only_pr_runs_only_the_light_checks(tmp_path):
    r = _scope(tmp_path, _touch("STATUS.md", "docs/adr/README.md", "docs/wenquest-fea/细则-F12.md"))
    assert r["docs"] == "true" and {r[k] for k in ("light", "factory", "deploy", "windows", "gui")} == {"false"}


@pytest.mark.parametrize("name", ["engine/x.py", "examples/r/report.md", "docs/a.pdf", "docs/verification/mutation.json",
                                  "tests/golden/README.md", ".github/workflows/ci.yml"])
def test_anything_else_still_runs_the_full_tests(tmp_path, name):
    r = _scope(tmp_path, _touch("STATUS.md", name))
    assert r["docs"] == "false" and r["light"] == "true"


def test_renaming_or_deleting_code_is_not_docs_only(tmp_path):
    r = _scope(tmp_path, lambda root: (root / "engine/x.py").rename(root / "docs/x.md"))
    assert r["docs"] == "false" and r["light"] == "true"


def test_full_ci_label_and_main_push_unchanged(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    r = _scope(tmp_path / "a", _touch("STATUS.md"), labels="full-ci")
    assert r["light"] == r["factory"] == "true" and r["docs"] == "false"
    r = _scope(tmp_path / "b", _touch("STATUS.md"), event="push")
    assert r["light"] == "false" and r["docs"] == "false"          # 推送靠 lint 作业自己的 push 条件跑

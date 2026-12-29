"""The nightly AI smoke ledger stops at 10 USD a month (自我维护第 1 期). No network, no AI."""
import json
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "ai_smoke_budget.py"


def run(*args):
    return subprocess.run([sys.executable, str(TOOL), *args], check=False, capture_output=True, text=True)


def test_ledger_adds_usage_and_stops_at_cap(tmp_path):
    led, log = tmp_path / "l.json", tmp_path / "a.log"
    assert run("check", str(led)).returncode == 0
    log.write_text('noise\nAI_USAGE {"product": "booklib", "calls": 1, "usd": 4.5}\nAI_USAGE {"calls": 2, "usd": 5.6}\n', encoding="utf-8")
    assert run("add", str(led), str(log)).returncode == 0
    d = json.loads(led.read_text(encoding="utf-8"))
    assert d["calls"] == 3 and abs(d["usd"] - 10.1) < 1e-9 and d["runs"] == 1
    assert run("check", str(led)).returncode == 3


def test_new_month_starts_from_zero(tmp_path):
    led = tmp_path / "l.json"
    led.write_text(json.dumps({"month": "2000-01", "usd": 99.0, "calls": 9, "runs": 9}), encoding="utf-8")
    assert run("check", str(led)).returncode == 0


def test_every_workflow_that_uses_the_api_keys_names_their_environment():
    """密钥放在仓库的 demo 环境里：工作流不写 environment: demo，拿到的是空的（12-26 第一次跑就是这样失败的）"""
    import re
    from pathlib import Path

    bad = []
    for p in sorted((Path(__file__).parents[1] / ".github" / "workflows").glob("*.yml")):
        s = p.read_text(encoding="utf-8")
        if re.search(r"secrets\.(ANTHROPIC|DEEPSEEK)_API_KEY", s) and not re.search(r"^\s+environment: *demo\b", s, re.MULTILINE):
            bad.append(p.name)
    assert not bad, bad

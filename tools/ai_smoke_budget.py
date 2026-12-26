"""Monthly budget ledger for the nightly real-AI smoke of the public products (ADR-free ops tool, 自我维护第 1 期 12-26).

Usage:  python tools/ai_smoke_budget.py check  <ledger.json>          -> exit 3 when this month's spend >= cap
        python tools/ai_smoke_budget.py add    <ledger.json> <log...> -> add every `AI_USAGE {"usd": x, ...}` line found
The ledger is kept in the Actions cache, one file per month. No network, no AI.
"""
import datetime as dt
import json
import re
import sys
from pathlib import Path

CAP_USD = 10.0


def month() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")


def load(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if d.get("month") != month():
        d = {"month": month(), "usd": 0.0, "calls": 0, "runs": 0}
    return d


def main(argv: list[str]) -> int:
    cmd, ledger = argv[0], Path(argv[1])
    d = load(ledger)
    if cmd == "check":
        print(f"AI smoke budget {d['month']}: {d['usd']:.4f} / {CAP_USD} USD, {d['calls']} calls, {d['runs']} runs")
        return 3 if d["usd"] >= CAP_USD else 0
    if cmd == "add":
        for log in argv[2:]:
            for line in Path(log).read_text(encoding="utf-8", errors="replace").splitlines():
                m = re.search(r"AI_USAGE (\{.*\})", line)
                if m:
                    u = json.loads(m.group(1))
                    d["usd"] += float(u.get("usd", 0))
                    d["calls"] += int(u.get("calls", 1))
        d["runs"] += 1
        ledger.write_text(json.dumps(d), encoding="utf-8")
        print(f"AI smoke budget now {d['usd']:.4f} USD this month")
        return 0
    raise SystemExit(f"unknown command {cmd}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

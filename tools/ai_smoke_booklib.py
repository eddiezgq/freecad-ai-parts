"""Real-AI smoke for the WenQuest Library (booklib): one structured call through its own LLM wrapper.

Catches the 12-25 class of problem (the model refusing the way the library asks for a tool call) the night it reappears.
Run from a checkout of eddiezgq/WenQuest with booklib on PYTHONPATH and ANTHROPIC_API_KEY set. One API call, ~$0.01.
Prints one `AI_USAGE {...}` line for the budget ledger.
"""
import json
import sqlite3
import sys

from wqbooks.ai import llm as L

con = sqlite3.connect(":memory:")
ai = L.LLM(con)
tool = {"name": "answer", "description": "Give the answer.",
        "input_schema": {"type": "object", "properties": {"subject": {"type": "string"}}, "required": ["subject"]}}
out = ai.structured("smoke", "You classify book titles by subject.", "Title: Calculus Volume 1 (OpenStax)", tool, max_tokens=200)
row = con.execute("SELECT COUNT(*), COALESCE(SUM(cost), 0) FROM ai_usage").fetchone()
print("AI_USAGE " + json.dumps({"product": "booklib", "calls": row[0], "usd": round(row[1], 6)}))
ok = isinstance(out, dict) and bool(out.get("subject"))
print("booklib structured call:", out)
sys.exit(0 if ok else 1)

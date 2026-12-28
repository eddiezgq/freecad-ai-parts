"""问渠有限元的验证覆盖表（细则-F19，对标表 10.2）：每种分析步、支承、载荷、连接至少一道对得上理论的标准题；每项核查至少一条测试。

表由程序从数据格式（有哪些类型）、验证题清单和测试源码算出来，不手填；没有题的必须在 REASONS 里写明原因，否则测试不过。
运行：python tools/fea_coverage.py   → docs/verification/coverage.json"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "verification" / "coverage.json"
GROUPS = ("steps", "supports", "loads", "connections")
# 没有标准题 / 没有测试点名的，在这里写原因
REASONS: dict[str, str] = {"drop": "格式先行（ADR-0350）；计算与标准题在细则-F20 的 PR ②，那时删掉这一行"}


def _functions(path: Path, cache: dict = {}) -> dict[str, str]:  # noqa: B006 —— 同一次运行里只读一次
    """测试文件里的函数和模块级常量 → 源码"""
    if path not in cache:
        text = path.read_text(encoding="utf-8")
        out = {}
        for n in ast.parse(text).body:
            names = [n.name] if isinstance(n, ast.FunctionDef) else [t.id for t in n.targets if isinstance(t, ast.Name)] if isinstance(n, ast.Assign) else []
            out.update(dict.fromkeys(names, ast.get_source_segment(text, n)))
        cache[path] = out
    return cache[path]


def source(test: str) -> str:
    """一道题的源码，连同它在本文件里用到的函数和常量"""
    path, name = test.split("::")
    fns, seen, todo, out = _functions(ROOT / path), set(), [name.split("[")[0]], []
    while todo:
        f = todo.pop()
        if f in seen or f not in fns:
            continue
        seen.add(f)
        out.append(fns[f])
        todo += re.findall(r"\b\w+\b", fns[f])
    return "\n".join(out)


def types() -> dict[str, list[str]]:
    """数据格式里的全部类型"""
    s = json.loads((ROOT / "schema" / "fea-study.schema.json").read_text(encoding="utf-8"))
    out = {}
    for g in GROUPS:
        out[g] = sorted(s["$defs"][r["$ref"].split("/")[-1]]["properties"]["type"]["const"] for r in s["properties"][g]["items"]["oneOf"])
    return out


def checks() -> list[str]:
    """程序里会出现在“可信度”一栏的核查项"""
    names = set()
    for p in (ROOT / "analysis" / "fea").glob("*.py"):
        names |= set(re.findall(r'(?:item|_it)\(f?"([^"{]*[\u4e00-\u9fff][^"{]*)"', p.read_text(encoding="utf-8")))
    return sorted(names)


def compute() -> dict:
    cases = json.loads((ROOT / "assist" / "fea_verification_cases.json").read_text(encoding="utf-8"))["cases"]
    src = {c["id"]: source(c["test"]) for c in cases if c["category"] != "trust"}
    out = {"about": "问渠有限元的验证覆盖表：由 tools/fea_coverage.py 生成，tests/test_fea_verification.py 核对。数字是验证手册的题号"}
    for g, ts in types().items():
        out[g] = {t: [i for i, s in src.items() if re.search(rf"""["']{t}["']""", s)] or REASONS.get(t, "") for t in ts}
    files = {p.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "tests").glob("test_*.py"))}
    out["checks"] = {n: [f for f, s in files.items() if n in s and "analysis" in s][:3] or REASONS.get(n, "") for n in checks()}
    return out


if __name__ == "__main__":
    t = compute()
    OUT.write_text(json.dumps(t, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    missing = [f"{g}/{k}" for g in (*GROUPS, "checks") for k, v in t[g].items() if not v]
    print("没有题：", missing or "无")
    sys.exit(bool(missing))

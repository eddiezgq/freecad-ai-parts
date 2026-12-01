"""书题回归关口（《多体动力学》书第 50 章线索第 89 条；问渠 CAD 0.7 细则第 4 项）。

测试文件里写了“线索第 N 条”（或“书……第 N 条”）的测试，由 tests/conftest.py 自动打上 book 标记，记下是哪本书的第几条。
这个工具把这一组当成发版前的关口，并能把两个版本的结果逐项比较（做法同书的 tools/regress.py）：

  list                                  列出各条线索对应的测试文件
  run  OUT.json [--clues 11,17] [--code COMMIT] [-- pytest 参数…]
        跑书题（或只跑指定线索），每个测试的结果写进 OUT.json 的 values；--code 给了时，
        用当前的测试去测 COMMIT 那一版的代码（临时工作树），看“有错的版本上不通过、修好后通过”
  compare A.json B.json [--json DIFF.json]
        逐项比较：相同、变了、新增、缺失；变了的要逐项对上修改，对不上的当回归错误查
  gate OUT.json --min N                  出包前的关口：失败或出错为 0、运行数不少于 N，否则退出码 1

OUT.json：{"tool", "commit", "code_commit", "summary": {run, passed, failed, error, skipped}, "values": {测试: 结果},
          "clues": {"mbd:11": [测试…]}}
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAG = re.compile(r"第\s*(\d+(?:\s*[、，,和]\s*\d+)*)\s*条")
TAG_EN = re.compile(r"\bclues?\s+(\d+(?:\s*(?:,|and)\s*\d+)*)")
BOOKS = (("《有限元", "fem"), ("《FreeCAD", "kernel"), ("《多体动力学", "mbd"))


def clue_tags(src: str) -> list[str]:
    """一个测试文件的源码 → ["mbd:11", …]。只认前 40 个字里有“线索”或“书”的“第 N 条”；书 F.x.y 这类 CAM 书条目不算；
    哪本书看前面最近的书名，没有书名时按文件是否提到“多体动力学”算 mbd"""
    out = set()
    default = "mbd" if "多体动力学" in src else None
    for m in TAG.finditer(src):
        before = src[max(0, m.start() - 40):m.start()]
        if "线索" not in before and "书" not in before:
            continue
        if re.search(r"F\.\d", before):
            continue
        near = src[max(0, m.start() - 80):m.start()]
        hits = [(near.rfind(title), b) for title, b in BOOKS if title in near]
        book = max(hits)[1] if hits else default
        if book is None:
            continue
        out |= {f"{book}:{int(x)}" for x in re.findall(r"\d+", m.group(1))}
    # 0.3.6 的几个测试用英文写出处：“the multibody dynamics book (…), chapter 4, clue 11”
    en = "mbd" if "multibody dynamics book" in src else "fem" if "finite element book" in src else None
    if en:
        out |= {f"{en}:{int(x)}" for m in TAG_EN.finditer(src) for x in re.findall(r"\d+", m.group(1))}
    return sorted(out, key=lambda s: (s.split(":")[0], int(s.split(":")[1])))


def index(tests_dir: Path = ROOT / "tests") -> dict[str, list[str]]:
    """测试文件 → 线索标签"""
    out = {}
    for f in sorted(tests_dir.glob("test_*.py")):
        tags = clue_tags(f.read_text(encoding="utf-8"))
        if tags:
            out[f.name] = tags
    return out


def _git(*args, cwd=ROOT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def run(out: Path, clues: list[str] | None = None, code: str | None = None, extra: list[str] | None = None) -> dict:
    idx = index()
    files = sorted(f for f, tags in idx.items() if not clues or any(t in clues or t.split(":")[1] in clues for t in tags))
    if not files:
        raise SystemExit("没有对应的测试")
    tmp = None
    cwd = ROOT
    if code:
        tmp = Path(tempfile.mkdtemp(prefix="book-regress-"))
        _git("worktree", "add", "--detach", str(tmp / "w"), code)
        cwd = tmp / "w"
        shutil.rmtree(cwd / "tests", ignore_errors=True)
        shutil.copytree(ROOT / "tests", cwd / "tests")
        (cwd / "tools").mkdir(exist_ok=True)                  # conftest 要用本工具打标记
        shutil.copy2(ROOT / "tools" / "book_regress.py", cwd / "tools" / "book_regress.py")
    report = (tmp or Path(tempfile.mkdtemp(prefix="book-regress-"))) / "report.json"
    try:
        env = dict(os.environ, BOOK_REGRESS_REPORT=str(report), PYTHONPATH=str(cwd))
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.book_plugin",
               *[f"tests/{f}" for f in files], *(extra or [])]
        subprocess.run(cmd, cwd=cwd, env=env, check=False)
        values = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
    finally:
        if tmp:
            _git("worktree", "remove", "--force", str(tmp / "w"))
            shutil.rmtree(tmp, ignore_errors=True)
    summ = {k: sum(1 for v in values.values() if v["outcome"] == k) for k in ("passed", "failed", "error", "skipped")}
    summ["run"] = summ["passed"] + summ["failed"] + summ["error"]
    by_clue: dict[str, list[str]] = {}
    for test in values:
        for t in idx.get(test.split("::")[0].split("/")[-1], []):
            by_clue.setdefault(t, []).append(test)
    doc = {"tool": "freecad-ai-parts tools/book_regress.py", "commit": _git("rev-parse", "HEAD"),
           "code_commit": code or None, "summary": summ, "values": {k: v["outcome"] for k, v in sorted(values.items())},
           "clues": dict(sorted(by_clue.items()))}
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return doc


def compare(a: dict, b: dict) -> dict:
    va, vb = a.get("values", {}), b.get("values", {})
    res = {"same": [], "changed": [], "added": [], "missing": []}
    for k in sorted(set(va) | set(vb)):
        if k not in vb:
            res["missing"].append(k)
        elif k not in va:
            res["added"].append(k)
        elif va[k] != vb[k]:
            res["changed"].append({"test": k, "a": va[k], "b": vb[k]})
        else:
            res["same"].append(k)
    return res


def gate(doc: dict, minimum: int) -> list[str]:
    s, bad = doc["summary"], []
    if s["failed"] or s["error"]:
        bad.append(f"失败 {s['failed']}、出错 {s['error']}：" + "、".join(k for k, v in doc["values"].items() if v in ("failed", "error"))[:2000])
    if s["run"] < minimum:
        bad.append(f"只运行了 {s['run']} 个（至少 {minimum} 个）")
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run")
    r.add_argument("out", type=Path)
    r.add_argument("--clues", help="只跑这些线索，例如 11,17 或 mbd:11")
    r.add_argument("--code", help="用当前的测试测这一版的代码（提交号）")
    c = sub.add_parser("compare")
    c.add_argument("a", type=Path)
    c.add_argument("b", type=Path)
    c.add_argument("--json", type=Path)
    g = sub.add_parser("gate")
    g.add_argument("out", type=Path)
    g.add_argument("--min", type=int, required=True)
    args, extra = ap.parse_known_args(argv)
    if args.cmd == "list":
        for f, tags in index().items():
            print(f"{f}: {'、'.join(tags)}")
        return 0
    if args.cmd == "run":
        clues = [x.strip() for x in args.clues.split(",")] if args.clues else None
        doc = run(args.out, clues, args.code, [x for x in extra if x != "--"])
        s = doc["summary"]
        print(f"书题：运行 {s['run']} 个，通过 {s['passed']}，失败 {s['failed']}，出错 {s['error']}，跳过 {s['skipped']}")
        return 0
    if args.cmd == "compare":
        res = compare(*(json.loads(p.read_text(encoding="utf-8")) for p in (args.a, args.b)))
        print(f"相同 {len(res['same'])}，变了 {len(res['changed'])}，新增 {len(res['added'])}，缺失 {len(res['missing'])}")
        for x in res["changed"]:
            print(f"  变了：{x['test']}：{x['a']} → {x['b']}")
        for k in res["missing"]:
            print(f"  缺失：{k}")
        if args.json:
            args.json.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return 0
    doc = json.loads(args.out.read_text(encoding="utf-8"))
    bad = gate(doc, args.min)
    s = doc["summary"]
    print(f"书题：运行 {s['run']} 个，失败 {s['failed']}，出错 {s['error']}，跳过 {s['skipped']}")
    if bad:
        print("书题关口没过：" + "；".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

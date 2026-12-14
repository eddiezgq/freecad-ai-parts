"""用户的问题回流成回归题（ADR-0212 F9-9 ①，对标表 A9，书第 52 章）。

用户对有限元结果提出“对不对”的疑问或报错时，程序把当时的算例、问题和结果指纹（关键量、各步可信度结论、求解器）
写成一份回归题草稿，放进待审目录。草稿**不进测试**：人核对后用 confirm 确认，才复制进 tests/regression/fea/，
由 tests/test_fea_regression.py 每次重算比对（与 golden 同样的规矩：回归题的增删改只能由人决定）。

- 草稿默认放在结果文件旁的 fea-regression/pending/（环境变量 FAP_FEA_REGRESSION_DIR 可改）：本仓库是公开的，
  企业的零件不能自动进仓库。草稿只记 STEP 文件的路径和 SHA-256，不复制零件。
- 确认时人要给出：确认人、预期（observed：当时的结果是对的，锁住它；或给出正确的关键量 / 可信度结论）、
  以及“零件可以公开”（public_ok）。确认后才复制 STEP、写进 tests/regression/fea/<编号>/case.json。
- 预期与当时结果不同（报的是真错）：状态记为 open，回归测试按“已知未修”（xfail，strict）跑；修好后测试转为意外通过而报红，
  提醒人把状态改成 closed。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from assist import fea_report as R

FORMAT = "fea-regression/1"
ROOT = Path(__file__).resolve().parents[1]
CONFIRMED = ROOT / "tests" / "regression" / "fea"
KINDS = ("question", "error")
VERDICTS = ("pass", "fail", "unknown")


class FeedbackError(ValueError):
    pass


def pending_dir(result_path: str | Path | None = None) -> Path:
    env = os.environ.get("FAP_FEA_REGRESSION_DIR")
    if env:
        return Path(env) / "pending"
    base = Path(result_path).parent if result_path else Path.cwd()
    return base / "fea-regression" / "pending"


def _verdicts(result: dict) -> dict[str, str]:
    return {str(s["id"]): (s.get("trust") or {}).get("verdict") for s in (result.get("data") or {}).get("steps") or []
            if (s.get("trust") or {}).get("verdict")}


def draft(study: dict, result: dict, question: str, *, kind: str = "question", asked_by: str | None = None,
          base_dir: Path | None = None, out_dir: Path | None = None, today: str | None = None) -> Path:
    """写一份回归题草稿（status = pending），返回文件路径。不改测试目录。"""
    if kind not in KINDS:
        raise FeedbackError(f"kind 只能是 {KINDS}")
    if not (question or "").strip():
        raise FeedbackError("没有问题原话")
    if result.get("status") != "ok":
        raise FeedbackError("结果不是算成的（status ≠ ok），没有可回流的结果")
    if R.fingerprint(result.get("setup")) != R.fingerprint(study):
        raise FeedbackError("结果文件不是用这份算例算的（算例与结果里的设置不一致）")
    base = base_dir or Path.cwd()
    steps = []
    for b in study["bodies"]:
        p = R._resolve(b["step_path"], base)
        steps.append({"body": b["id"], "path": str(p), "sha256": R.sha256_file(p) if p.is_file() else None})
    fp = R.fingerprint(result["data"])
    date = today or datetime.now(UTC).date().isoformat()
    case = {"format": FORMAT, "status": "pending", "kind": kind, "question": question.strip(), "asked_by": asked_by,
            "date": date, "study": study, "step_files": steps,
            "observed": {"result_fingerprint": fp, "key_values": R.key_values(result), "verdicts": _verdicts(result),
                         "solver": R.solver_names(result), "code_version": R.code_version()},
            "expected": None, "confirmed_by": None,
            "note": "草稿：人核对后用 python -m assist.fea regress-confirm 确认，才进测试"}
    out = Path(out_dir) if out_dir else pending_dir()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{date}-{fp[:10]}.json"
    path.write_text(json.dumps(case, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def confirm(draft_path: str | Path, *, by: str, expect: str = "observed", values: dict | None = None,
            verdicts: dict | None = None, public_ok: bool = False, tol: float | None = None, into: Path | None = None) -> Path:
    """人确认草稿：复制 STEP，写成 tests/regression/fea/<编号>/case.json。返回 case.json 路径。

    expect = "observed"：当时的结果是对的，锁住它；"corrected"：给出正确的关键量（values）和 / 或可信度结论（verdicts）"""
    if not (by or "").strip():
        raise FeedbackError("没有确认人：回归题只能由人确认后进测试")
    if not public_ok:
        raise FeedbackError("没有确认零件可以公开：本仓库是公开的，企业数据不进仓库（public_ok）")
    case = json.loads(Path(draft_path).read_text(encoding="utf-8"))
    if case.get("format") != FORMAT or case.get("status") != "pending":
        raise FeedbackError("不是待审的回归题草稿")
    obs = case["observed"]
    if expect == "observed":
        exp = {"key_values": dict(obs["key_values"]), "verdicts": dict(obs["verdicts"])}
    elif expect == "corrected":
        if not values and not verdicts:
            raise FeedbackError("预期改正时要给出正确的关键量或可信度结论")
        bad = [k for k in values or {} if k not in obs["key_values"]]
        if bad:
            raise FeedbackError(f"这些关键量当时的结果里没有：{bad}")
        bad = [k for k, v in (verdicts or {}).items() if k not in obs["verdicts"] or v not in VERDICTS]
        if bad:
            raise FeedbackError(f"这些分析步或结论不对：{bad}")
        exp = {"key_values": {**obs["key_values"], **{k: float(v) for k, v in (values or {}).items()}},
               "verdicts": {**obs["verdicts"], **(verdicts or {})}}
    else:
        raise FeedbackError("expect 只能是 observed 或 corrected")
    exp["tolerance_rel"] = float(tol if tol is not None else R.RECHECK_REL_TOL)
    same = exp["key_values"] == obs["key_values"] and exp["verdicts"] == obs["verdicts"]
    into = Path(into) if into else CONFIRMED
    cid = re.sub(r"[^0-9A-Za-z-]", "", Path(draft_path).stem)
    folder = into / cid
    if folder.exists():
        raise FeedbackError(f"已经有这道回归题：{folder}")
    folder.mkdir(parents=True)
    study = json.loads(json.dumps(case["study"]))
    for b, f in zip(study["bodies"], case["step_files"], strict=True):
        src = Path(f["path"])
        if not src.is_file() or (f["sha256"] and R.sha256_file(src) != f["sha256"]):
            shutil.rmtree(folder)
            raise FeedbackError(f"STEP 文件不在或已改动（与草稿记的 SHA-256 不同）：{src}")
        name = f"{b['id']}.step"
        shutil.copyfile(src, folder / name)
        b["step_path"] = name
    case.update(study=study, status="closed" if same else "open", expected=exp, confirmed_by=by.strip(),
                confirmed_date=datetime.now(UTC).date().isoformat(), public_ok=True,
                note="已由人确认；open：报的错还没修，测试按已知未修跑，修好后改成 closed")
    for f in case["step_files"]:
        f["path"] = f"{f['body']}.step"
    path = folder / "case.json"
    path.write_text(json.dumps(case, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def confirmed_cases(root: Path | None = None) -> list[Path]:
    """测试只收这里：已确认的（confirmed_by 非空）。待审草稿不在这个目录"""
    root = Path(root) if root else CONFIRMED
    return sorted(p for p in root.glob("*/case.json"))


def compare(case: dict, result: dict) -> dict:
    """重算结果与预期比：关键量按容差（同复算），各步可信度结论要相同。缺数据为 unknown"""
    exp = case["expected"]
    kv = R.recheck({"key_values": exp["key_values"], "tolerance_rel": exp["tolerance_rel"]}, result)
    now = _verdicts(result)
    vrows = [{"step": k, "expected": v, "now": now.get(k), "verdict": "unknown" if now.get(k) is None else
              ("pass" if now.get(k) == v else "fail")} for k, v in exp["verdicts"].items()]
    vs = {kv["verdict"], *(r["verdict"] for r in vrows)}
    verdict = "fail" if "fail" in vs else "unknown" if "unknown" in vs else "pass"
    return {"verdict": verdict, "key_values": kv, "verdicts": vrows}


def replay(case_path: Path) -> dict:
    """重算一道已确认的回归题并与预期比（要本机 gmsh、CalculiX）"""
    import analysis

    case = json.loads(Path(case_path).read_text(encoding="utf-8"))
    if not case.get("confirmed_by") or case.get("status") not in ("open", "closed"):
        raise FeedbackError("没有确认的回归题不跑")
    study = json.loads(json.dumps(case["study"]))
    for b in study["bodies"]:
        b["step_path"] = str(Path(case_path).parent / b["step_path"])
    result = analysis.run("fea", study)
    if result.get("status") != "ok":
        return {"verdict": "fail", "messages": result.get("messages")}
    return compare(case, result)


def main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m assist.fea")
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("question", help="用户对结果的疑问或报错 → 回归题草稿（待审，不进测试）")
    q.add_argument("study")
    q.add_argument("--result", required=True)
    q.add_argument("--text", required=True, help="用户的原话")
    q.add_argument("--kind", choices=KINDS, default="question")
    q.add_argument("--by", default=None, help="提问人")
    q.add_argument("--out", default=None, help="待审目录（缺省：结果旁 fea-regression/pending/）")
    c = sub.add_parser("regress-confirm", help="人确认回归题草稿，进 tests/regression/fea/")
    c.add_argument("draft")
    c.add_argument("--by", required=True, help="确认人")
    c.add_argument("--expect", choices=("observed", "corrected"), default="observed")
    c.add_argument("--value", action="append", default=[], help="正确的关键量 键=值（expect corrected）")
    c.add_argument("--verdict", action="append", default=[], help="正确的可信度结论 分析步=pass|fail|unknown")
    c.add_argument("--public", action="store_true", help="确认零件可以公开（不含企业数据）")
    c.add_argument("--tol", type=float, default=None)
    c.add_argument("--into", default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "question":
            sp = Path(a.study)
            study = json.loads(sp.read_text(encoding="utf-8"))
            result = json.loads(Path(a.result).read_text(encoding="utf-8"))
            out = Path(a.out) if a.out else pending_dir(a.result)
            path = draft(study, result, a.text, kind=a.kind, asked_by=a.by, base_dir=sp.parent, out_dir=out)
            print(json.dumps({"draft": str(path), "status": "pending"}, ensure_ascii=False))
            return 0
        vals = dict(x.split("=", 1) for x in a.value)
        vds = dict(x.split("=", 1) for x in a.verdict)
        path = confirm(a.draft, by=a.by, expect=a.expect, values=vals, verdicts=vds, public_ok=a.public, tol=a.tol,
                       into=Path(a.into) if a.into else None)
        print(json.dumps({"case": str(path), "status": json.loads(path.read_text(encoding="utf-8"))["status"]}, ensure_ascii=False))
        return 0
    except (FeedbackError, OSError, ValueError) as exc:
        print(str(exc))
        return 2

"""加工记录 cam-record/1（ADR-0163 第 6 节；字段照《CAM》书表 37.8.1，schema/cam-record.schema.json）。

一条记录写进企业目录之前，`validate` 按七条确定性规则查（书 37.8.2 节）：
① 必填与类型（schema；另查数都是有限数、日期能解析）；② 测量项自洽（下极限小于上极限）；
③ 能不能判（没有 U、量具校准过期 → 这一项只能判未知；U 超过公差带 25 % → 提醒）；
④ 按记录写的规则（iso14253-1 / simple）复算判定，与写的不一致 → 错误；规则程序不认识 → 未知；
⑤ 处置不是 none 就要有批准人；⑥ 处置改刀补时，改动不超过企业配置的单步上限（没配 → 未知，不给缺省值）；
⑦ hash 与规范形一致；链（prev）由 `validate_chain` 查。

校验是纯函数：不联网、不调用模型、不读文件。存放（`append`）只追加：企业目录里每台机床一个 .jsonl，
目录缺省 ~/.freecad-ai-parts/records/（FAP_RECORDS 可改）。企业数据不进仓库。问渠CAM 不写机床。
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

FORMAT = "cam-record/1"
SCHEMA = Path(__file__).resolve().parents[2] / "schema" / "cam-record.schema.json"
RULES = ("iso14253-1", "simple")            # 程序能复算的判定规则
U_SHARE_WARN = 0.25                          # U 占公差带的提醒线（书 37.8.2 ③；只提醒，不改结论）


class RecordError(ValueError):
    """记录校验有错误，不写入"""


@lru_cache(maxsize=1)
def _schema() -> dict:
    return json.loads(SCHEMA.read_text(encoding="utf-8"))


@lru_cache(maxsize=2)
def _validator(part: str = ""):
    from jsonschema import Draft202012Validator

    s = _schema()
    if part:
        s = {"$ref": f"#/$defs/{part}", "$defs": s["$defs"]}
    return Draft202012Validator(s)


def _f(level: str, path: str, text: str) -> dict:
    return {"level": level, "path": path, "text": text}


def get(rec, path: str):
    cur = rec
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _nonfinite(obj, path=""):
    """所有不是有限数的数（NaN、±inf）的路径——JSON Schema 的 number 拦不住它们"""
    if isinstance(obj, float) and not math.isfinite(obj):
        yield path
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _nonfinite(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _nonfinite(v, f"{path}.{i}")


# ---------------------------------------------------------------- 规范形与哈希
def canonical(rec: dict) -> bytes:
    """规范形：去掉 hash，键排序、无空格、UTF-8；浮点按 Python 最短往返表示"""
    r = {k: v for k, v in rec.items() if k != "hash"}
    return json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(rec: dict) -> str:
    return hashlib.sha256(canonical(rec)).hexdigest()


def seal(rec: dict, prev: str | None = None) -> dict:
    """填 prev 与 hash（只追加：上一条的 hash 进本条的规范形）"""
    r = {k: v for k, v in rec.items() if k != "hash"}
    r["prev"] = prev
    r["hash"] = digest(r)
    return r


def set_digest(recs) -> str:
    """一组记录的指纹（cert.fingerprint.calib_sha256 用，ADR-0163 第 1 节）：各条 hash 排序后逐行拼接的 SHA-256。
    改一条记录、增删一条，指纹都变"""
    hs = sorted(r["hash"] for r in recs)
    return hashlib.sha256("\n".join(hs).encode("ascii")).hexdigest()


# ---------------------------------------------------------------- 判定
def iso14253(value: float, lower: float, upper: float, U: float | None) -> str:
    """ISO 14253-1：落在 [lower + U, upper − U] 证明合格；落在 [lower − U, upper + U] 之外证明不合格；其余未知；没有 U → 未知"""
    if not _num(U) or U <= 0:
        return "unknown"
    if lower + U <= value <= upper - U:
        return "pass"
    if value < lower - U or value > upper + U:
        return "fail"
    return "unknown"


def simple(value: float, lower: float, upper: float) -> str:
    return "pass" if lower <= value <= upper else "fail"


def _date(s):
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def _time(s):
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def measurement_verdict(m: dict, rule: str | None, when: date | None) -> tuple[str, list[dict]]:
    """一个测量项能判成什么，以及②③的发现（复算判定用）"""
    out: list[dict] = []
    lo, hi, v = m.get("lower_mm"), m.get("upper_mm"), m.get("measured_mm")
    if not (_num(lo) and _num(hi) and _num(v)):
        return "unknown", out
    if lo >= hi:
        out.append(_f("error", "", f"下极限 {lo:g} 不小于上极限 {hi:g}"))
        return "unknown", out
    U = m.get("U_mm")
    expired = False
    due = _date(m.get("calibration_due"))
    if due is not None and when is not None and due < when:
        expired = True
        out.append(_f("unknown", "calibration_due", f"量具 {m.get('gauge')} 校准已于 {due} 过期：这一项测得值不能用来判定"))
    if U is None:
        out.append(_f("unknown", "U_mm", "没有测量不确定度：这一项只能判未知（ISO 14253-1）"))
    elif _num(U) and U > U_SHARE_WARN * (hi - lo):
        out.append(_f("warn", "U_mm", f"U 占公差带 {U / (hi - lo):.0%}，测量能力不足（提醒线 {U_SHARE_WARN:.0%}）"))
    if expired or U is None:
        return "unknown", out
    if rule == "simple":
        return simple(v, lo, hi), out
    if rule == "iso14253-1":
        return iso14253(v, lo, hi, U), out
    return "unknown", out


# ---------------------------------------------------------------- 七条校验
def validate(rec, *, max_step_mm: float | None = None) -> list[dict]:
    """逐条校验，返回发现 [{level, path, text}]，level ∈ error / unknown / warn；空表 = 通过。
    max_step_mm：企业配置的刀补单步上限（ADR-0163：没有缺省值；处置改刀补而没配 → 未知）"""
    if not isinstance(rec, dict):
        return [_f("error", "", "记录不是对象")]
    out: list[dict] = []
    # ① 必填与类型
    for e in sorted(_validator().iter_errors(rec), key=lambda e: list(map(str, e.absolute_path))):
        out.append(_f("error", ".".join(map(str, e.absolute_path)), f"必填或类型不对：{e.message}"))
    for p in _nonfinite(rec):
        out.append(_f("error", p, "不是有限数（NaN 或无穷大）"))
    when = _time(rec.get("time"))
    if isinstance(rec.get("time"), str) and when is None:
        out.append(_f("error", "time", f"时间读不出：{rec.get('time')!r}"))
    for i, m in enumerate(rec.get("measurement") or []):
        if isinstance(m, dict) and isinstance(m.get("calibration_due"), str) and _date(m["calibration_due"]) is None:
            out.append(_f("error", f"measurement.{i}.calibration_due", f"日期读不出：{m['calibration_due']!r}"))
    # ②③④ 测量项、能不能判、复算判定
    rule = get(rec, "decision.rule")
    if isinstance(rule, str) and rule not in RULES:
        out.append(_f("unknown", "decision.rule", f"判定规则 {rule} 程序不会复算（认得 {'、'.join(RULES)}）"))
    verdicts = []
    for i, m in enumerate(rec.get("measurement") or []):
        if not isinstance(m, dict):
            continue
        vd, fs = measurement_verdict(m, rule, when.date() if when else None)
        out += [_f(f["level"], f"measurement.{i}" + (f".{f['path']}" if f["path"] else ""), f["text"]) for f in fs]
        verdicts.append(vd)
    if verdicts and rule in RULES:
        want = "fail" if "fail" in verdicts else ("unknown" if "unknown" in verdicts else "pass")
        got = get(rec, "decision.verdict")
        if got in ("pass", "fail", "unknown") and got != want:
            out.append(_f("error", "decision.verdict", f"判定写的是 {got}，按记录里的数与规则 {rule} 复算是 {want}"))
    # ⑤ 处置要有人批
    act = get(rec, "decision.action")
    if isinstance(act, str) and act != "none" and not (isinstance(get(rec, "provenance.approved_by"), str)
                                                      and get(rec, "provenance.approved_by").strip()):
        out.append(_f("error", "provenance.approved_by", f"处置 {act} 没有批准人（起草：{get(rec, 'provenance.drafted_by')}）"))
    # ⑥ 改动有上限
    adj = get(rec, "decision.adjust")
    if act == "adjust" and not isinstance(adj, dict):
        out.append(_f("error", "decision.adjust", "处置是 adjust，却没写改哪个寄存器、改多少"))
    if isinstance(adj, dict) and _num(adj.get("delta_mm")):
        if max_step_mm is None:
            out.append(_f("unknown", "decision.adjust.delta_mm", "企业没配刀补单步上限：改动大小判不了"))
        elif abs(adj["delta_mm"]) > max_step_mm:
            out.append(_f("error", "decision.adjust.delta_mm", f"一次改 {adj['delta_mm']:+.4f} mm，超过上限 {max_step_mm:g} mm（单位写错？）"))
    # ⑦ 哈希
    h = rec.get("hash")
    if isinstance(h, str) and not list(_nonfinite(rec)) and h != digest(rec):
        out.append(_f("error", "hash", "hash 与规范形不符：记录被改过"))
    return out


def level(findings) -> str:
    """三值汇总：有 error → error；否则有 unknown → unknown；否则 pass（warn 只列出，不改结论）"""
    ls = {f["level"] for f in findings}
    return "error" if "error" in ls else ("unknown" if "unknown" in ls else "pass")


def validate_chain(recs) -> int | None:
    """只追加：每条的 prev 等于上一条的 hash、hash 与规范形一致。返回第一处断开的下标（从 0 数；None = 完整）"""
    prev = None
    for i, r in enumerate(recs):
        try:
            ok = r.get("prev") == prev and r.get("hash") == digest(r)
        except ValueError:                              # 有 NaN 的记录算不出规范形
            ok = False
        if not ok:
            return i
        prev = r["hash"]
    return None


# ---------------------------------------------------------------- 存放（企业目录，只追加）
def records_dir(env=None) -> Path:
    """企业的加工记录目录（FAP_RECORDS 可改）"""
    import os

    env = os.environ if env is None else env
    return Path(env["FAP_RECORDS"]) if env.get("FAP_RECORDS") else Path.home() / ".freecad-ai-parts" / "records"


def _file(machine_id: str, env=None) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in machine_id)
    return records_dir(env) / f"{safe}.jsonl"


def load(machine_id: str, env=None) -> list[dict]:
    p = _file(machine_id, env)
    if not p.is_file():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def append(rec: dict, *, env=None, max_step_mm: float | None = None) -> dict:
    """封好（prev = 这台机床上一条的 hash）、校验、追加一行；有错误不写，抛 RecordError。返回封好的记录。
    已有的链断了也不写（先查清是谁改了文件）"""
    mid = get(rec, "machine.id")
    if not isinstance(mid, str) or not mid.strip():
        raise RecordError("记录没写机床编号（machine.id），不知道存到哪台机床的记录里")
    old = load(mid, env)
    br = validate_chain(old)
    if br is not None:
        raise RecordError(f"机床 {mid} 的记录链在第 {br} 条（从 0 数）断了，先查清再写")
    if any(r.get("id") == rec.get("id") for r in old):
        raise RecordError(f"记录号 {rec.get('id')} 已经有了（记录号企业内唯一）")
    if list(_nonfinite(rec)):
        raise RecordError("记录里有不是有限数的数（NaN 或无穷大）")
    sealed = seal(rec, old[-1]["hash"] if old else None)
    fs = validate(sealed, max_step_mm=max_step_mm)
    if level(fs) == "error":
        raise RecordError("；".join(f"{f['path']}：{f['text']}" for f in fs if f["level"] == "error"))
    p = _file(mid, env)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(sealed, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    return sealed

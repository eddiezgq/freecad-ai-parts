"""组合夹具的库存台账与夹具记录（ADR-0164 第 11 节）。纯函数：不联网、不调用 AI、不读写文件；时间、操作人由调用者给。

- 台账（fixture-ledger/1）：一行一次进出，只追加、哈希成链（做法同加工记录 ADR-0163 第 6 节）。现有库存 = 逐行相加；
  加到某行有元件变负、序号不连续或链断了，整本台账判不合格。
- 夹具记录（fixture-record/1）：只有校核通过的方案能存；存了就冻结（hash），改动出新版本。状态不写进记录，由台账推出。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence

from engine.fixture import plan as P

LEDGER_FORMAT = "fixture-ledger/1"
RECORD_FORMAT = "fixture-record/1"
KINDS = ("receive", "mount", "dismount", "scrap", "count")
KIND_TEXT = {"receive": "入库", "mount": "装", "dismount": "拆", "scrap": "报废", "count": "盘点"}
STATE_TEXT = {"released": "已放行", "mounted": "在用", "dismounted": "已拆"}
SETTING_KEYS = ("slide_mm", "edge_margin_mm", "clamp_margin_mm", "clearance_mm", "pressure_mpa", "clamp_actuation",
                "work_supports", "tightening_torque_nm", "self_lock_friction", "stiffness_spread", "rigid_workpiece")
_DICT_KEYS = ("pressure_mpa", "tightening_torque_nm", "self_lock_friction", "stiffness_spread", "rigid_workpiece")  # 空的不写


class InventoryError(ValueError):
    """台账或记录不合格、或这次进出做不了（原因写在消息里）"""


# ---------------------------------------------------------------- 规范形与哈希
def canonical(obj) -> bytes:
    """规范 JSON：键排序、无空格、UTF-8；浮点按 Python 最短往返表示（同 analysis/cam/record.canonical）"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(rec: Mapping) -> str:
    return hashlib.sha256(canonical({k: v for k, v in rec.items() if k != "hash"})).hexdigest()


def seal(rec: Mapping, prev: str | None) -> dict:
    """台账一行：填 prev 与 hash"""
    r = {k: v for k, v in rec.items() if k != "hash"}
    r["prev"] = prev
    r["hash"] = digest(r)
    return r


def sealed(rec: Mapping) -> dict:
    """夹具记录：填 hash（记录之间不成链，各自冻结）"""
    r = {k: v for k, v in rec.items() if k != "hash"}
    r["hash"] = digest(r)
    return r


def intact(rec: Mapping) -> bool:
    """记录或台账行的 hash 与规范形一致（没被改过）"""
    return isinstance(rec.get("hash"), str) and rec["hash"] == digest(rec)


# ---------------------------------------------------------------- 台账
def _check_line(i: int, r: Mapping, prev: str | None) -> str:
    if not isinstance(r, Mapping) or r.get("format") != LEDGER_FORMAT:
        return f"第 {i + 1} 行不是 {LEDGER_FORMAT}"
    if r.get("seq") != i + 1:
        return f"第 {i + 1} 行的序号是 {r.get('seq')}，应为 {i + 1}（有行被删或插入）"
    if r.get("prev") != prev:
        return f"第 {i + 1} 行接不上上一行（prev 不等于上一行的 hash）：台账被改过"
    if not intact(r):
        return f"第 {i + 1} 行的 hash 与内容不符：这一行被改过"
    if r.get("kind") not in KINDS:
        return f"第 {i + 1} 行的种类 {r.get('kind')!r} 不认识"
    items = r.get("items")
    if not isinstance(items, Mapping) or not items or not all(
            isinstance(k, str) and k and isinstance(v, int) and not isinstance(v, bool) and v != 0 for k, v in items.items()):
        return f"第 {i + 1} 行的件数变化要是 {{元件 id: 不为 0 的整数}}"
    sign = {"receive": 1, "dismount": 1, "mount": -1, "scrap": -1}.get(r["kind"])
    if sign is not None and any(v * sign < 0 for v in items.values()):
        return f"第 {i + 1} 行是{KIND_TEXT[r['kind']]}，件数变化的正负不对"
    if r["kind"] in ("mount", "dismount") and not (isinstance(r.get("record"), str) and r["record"]
                                                    and isinstance(r.get("record_hash"), str) and len(r["record_hash"]) == 64):
        return f"第 {i + 1} 行是{KIND_TEXT[r['kind']]}，要写夹具记录号和记录的 hash"
    if not (isinstance(r.get("operator"), str) and r["operator"].strip()):
        return f"第 {i + 1} 行没写操作人"
    return ""


def replay(lines: Sequence[Mapping]) -> dict[str, int]:
    """逐行相加得现有库存 {元件 id: 件数}（件数为 0 的不列）；台账不合格抛 InventoryError，写明第几行、什么问题"""
    stock: Counter = Counter()
    mounted: dict[str, tuple[str, dict]] = {}          # 在用的记录号 → (记录 hash, 装的那行的件数)
    prev = None
    for i, r in enumerate(lines):
        why = _check_line(i, r, prev)
        if why:
            raise InventoryError(why)
        kind, rec = r["kind"], r.get("record")
        if kind == "mount":
            if rec in mounted:
                raise InventoryError(f"第 {i + 1} 行：夹具记录 {rec} 已经装着，又装了一次")
            mounted[rec] = (r["record_hash"], dict(r["items"]))
        elif kind == "dismount":
            if rec not in mounted:
                raise InventoryError(f"第 {i + 1} 行：夹具记录 {rec} 没装着，却拆了")
            h, took = mounted.pop(rec)
            if r["record_hash"] != h:
                raise InventoryError(f"第 {i + 1} 行：拆的夹具记录 {rec} 与装上时不是同一份（记录 hash 不同）")
            if dict(r["items"]) != {k: -v for k, v in took.items()}:
                raise InventoryError(f"第 {i + 1} 行：拆下还库的件数与装上时扣的对不上（夹具记录 {rec}）")
        if kind == "count":
            counted = r.get("counted")
            if not isinstance(counted, Mapping) or not counted:
                raise InventoryError(f"第 {i + 1} 行是盘点，要写点出来的实数")
            want = {k: v - stock[k] for k, v in counted.items() if v != stock[k]}
            if want != dict(r["items"]):
                raise InventoryError(f"第 {i + 1} 行盘点的差额与点出来的实数对不上")
        for k, v in r["items"].items():
            stock[k] += v
            if stock[k] < 0:
                raise InventoryError(f"第 {i + 1} 行（{KIND_TEXT[kind]}）以后元件 {k} 是 {stock[k]} 件：不能为负")
        prev = r["hash"]
    return {k: v for k, v in sorted(stock.items()) if v}


def check_head(lines: Sequence[Mapping], head: Mapping | None) -> None:
    """台账要接得上台账头（另存的最后一行序号和 hash）：防删掉最后几行、改了最后一行再重新封。
    没有台账头时台账要是空的"""
    if head is None:
        if lines:
            raise InventoryError("台账有内容，却没有台账头：台账头丢了，或台账被换过")
        return
    n, h = head.get("seq"), head.get("hash")
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise InventoryError("台账头格式不对")
    if len(lines) != n:
        raise InventoryError(f"台账有 {len(lines)} 行，台账头记的是 {n} 行：有行被删，或写到一半断了")
    if n and lines[-1].get("hash") != h:
        raise InventoryError("台账最后一行的 hash 与台账头对不上：最后一行被改过")


def head_of(lines: Sequence[Mapping]) -> dict:
    return {"seq": len(lines), "hash": lines[-1]["hash"] if lines else None}


def used_ids(lines: Sequence[Mapping]) -> set[str]:
    """台账里出现过的记录号（记录文件丢了也不再发这些号）"""
    return {r["record"] for r in lines if r.get("record")}


def state(lines: Sequence[Mapping], record_id: str) -> str:
    """夹具记录的状态（由台账推出）：released 已放行（没装过）、mounted 在用、dismounted 已拆"""
    last = None
    for r in lines:
        if r.get("record") == record_id and r.get("kind") in ("mount", "dismount"):
            last = r["kind"]
    return {None: "released", "mount": "mounted", "dismount": "dismounted"}[last]


def _line(lines, kind, items, operator, time, **extra) -> dict:
    if not (isinstance(operator, str) and operator.strip()):
        raise InventoryError("要写操作人")
    if not (isinstance(time, str) and time):
        raise InventoryError("要写时间")
    items = {k: v for k, v in sorted(items.items()) if v}
    if not items:
        raise InventoryError("这一行没有件数变化")
    r = {"format": LEDGER_FORMAT, "seq": len(lines) + 1, "time": time, "operator": operator.strip(), "kind": kind,
         "items": items, **{k: v for k, v in extra.items() if v not in (None, "")}}
    return seal(r, lines[-1]["hash"] if lines else None)


def _counts(items: Mapping, positive: bool = True) -> dict[str, int]:
    out = {}
    for k, v in items.items():
        if not (isinstance(k, str) and k) or not isinstance(v, int) or isinstance(v, bool) or (v < 1 if positive else v < 0):
            raise InventoryError(f"元件 {k!r} 的件数要是正整数" if positive else f"元件 {k!r} 的件数要是不小于 0 的整数")
        out[k] = v
    return out


def receive(lines, items: Mapping[str, int], operator: str, time: str, note: str = "") -> dict:
    """入库一行（件数为正）"""
    replay(lines)
    return _line(lines, "receive", _counts(items), operator, time, note=note)


def scrap(lines, items: Mapping[str, int], operator: str, time: str, note: str = "") -> dict:
    """报废一行（件数给正数，写进台账为负）；在库的不够就不写"""
    have = replay(lines)
    items = _counts(items)
    short = {k: v - have.get(k, 0) for k, v in items.items() if v > have.get(k, 0)}
    if short:
        raise InventoryError("在库的不够报废：" + "、".join(f"{k} 缺 {n} 件" for k, n in short.items()))
    return _line(lines, "scrap", {k: -v for k, v in items.items()}, operator, time, note=note)


def count(lines, counted: Mapping[str, int], operator: str, time: str, note: str = "") -> dict:
    """盘点一行：给点出来的实数，程序算差额；账实相符时不写（抛 InventoryError 说明）"""
    have = replay(lines)
    counted = _counts(counted, positive=False)
    diff = {k: v - have.get(k, 0) for k, v in counted.items() if v != have.get(k, 0)}
    if not diff:
        raise InventoryError("点出来的数与账面一致，不用写盘点")
    return _line(lines, "count", diff, operator, time, counted=dict(sorted(counted.items())), note=note)


def mount(lines, record: Mapping, operator: str, time: str, note: str = "") -> dict:
    """按记录的元件清单（含底板）扣库存；有一件不够就不写，报缺哪几件；在用的记录不能再装"""
    check_record(record)
    have = replay(lines)
    if state(lines, record["id"]) == "mounted":
        raise InventoryError(f"夹具记录 {record['id']} 已经装着")
    short = {k: v - have.get(k, 0) for k, v in record["bom"].items() if v > have.get(k, 0)}
    if short:
        raise InventoryError(f"库存不够，装不了夹具 {record['id']}：" + "、".join(f"{k} 缺 {n} 件" for k, n in short.items()))
    return _line(lines, "mount", {k: -v for k, v in record["bom"].items()}, operator, time, record=record["id"],
                 record_hash=record["hash"], note=note)


def dismount(lines, record: Mapping, operator: str, time: str, damaged: Mapping[str, int] | None = None,
             note: str = "") -> list[dict]:
    """按记录的清单还库存；拆下时坏了的件（damaged）另写一行报废。返回要追加的一行或两行"""
    check_record(record)
    replay(lines)
    if state(lines, record["id"]) != "mounted":
        raise InventoryError(f"夹具记录 {record['id']} 没装着，拆不了")
    damaged = _counts(damaged or {})
    over = [k for k, v in damaged.items() if v > record["bom"].get(k, 0)]
    if over:
        raise InventoryError("报废的件不在这套夹具里、或比清单多：" + "、".join(over))
    took = next(r for r in reversed(lines) if r.get("kind") == "mount" and r.get("record") == record["id"])
    if took["record_hash"] != record["hash"]:
        raise InventoryError(f"夹具记录 {record['id']} 与装上时的那份不一样（记录 hash 不同）：按装上时的那份拆")
    first = _line(lines, "dismount", dict(record["bom"]), operator, time, record=record["id"], record_hash=record["hash"],
                  note=note)
    if not damaged:
        return [first]
    return [first, _line([*lines, first], "scrap", {k: -v for k, v in damaged.items()}, operator, time,
                         note=f"拆夹具 {record['id']} 时损坏")]


def in_use(lines) -> list[str]:
    """在用的夹具记录号（占着的件已从库存扣掉）"""
    replay(lines)
    ids = {r["record"] for r in lines if r.get("kind") == "mount"}
    return [i for i in sorted(ids) if state(lines, i) == "mounted"]


# ---------------------------------------------------------------- 夹具记录
def _r(x: float) -> float:
    return float(f"{x:.12g}")


def part_dict(part: P.PartDef, revision: str = "", features: Sequence[Mapping] | None = None) -> dict:
    d = {"name": part.name, "revision": revision, "boxes": [[_r(v) for v in (*b.lo, *b.hi)] for b in part.boxes],
         "faces": [_face_dict(f) for f in part.faces],
         "machined": list(part.machined)}
    if part.mass_kg is not None:
        d["mass_kg"] = part.mass_kg
    if part.material_id:
        d["material_id"] = part.material_id
    if features:
        d["features"] = [dict(x) for x in features]
    d["sha256"] = shape_sha(d)
    return d


def _face_dict(f) -> dict:
    d = {"id": f.id, "origin": [_r(v) for v in f.origin], "normal": [_r(v) for v in f.normal],
         "outline": [[_r(v) for v in q] for q in f.outline]}
    if f.holes:
        d["holes"] = [[[_r(v) for v in q] for q in h] for h in f.holes]
    if f.machined:
        d["machined"] = True
    return d


def shape_sha(part: Mapping) -> str:
    """零件外形指纹：boxes、faces、machined 的规范 JSON 的 SHA-256（名称、版本、质量不算外形）"""
    return hashlib.sha256(canonical({k: part[k] for k in ("boxes", "faces", "machined")})).hexdigest()


def part_from(d: Mapping) -> P.PartDef:
    from engine.fixture.assemble import Box
    from engine.workholding.faces import Face

    return P.PartDef(d["name"], [Box(tuple(b[:3]), tuple(b[3:])) for b in d["boxes"]],
                     [Face.make(f["id"], f["origin"], f["normal"], f["outline"], f.get("holes", ()), bool(f.get("machined")))
                      for f in d["faces"]],
                     tuple(d.get("machined", ())), d.get("mass_kg"), d.get("material_id"))


def features_from(d: Mapping) -> list[dict]:
    return [dict(x) for x in d.get("features") or ()]


def candidate_dict(c: P.Candidate) -> dict:
    return {"name": c.name, "datums": list(c.datums),
            "points": [{"name": p.name, "face": p.face, "point": [_r(v) for v in p.point]} for p in c.points],
            "clamp_face": c.clamp_face, "clamp_count": c.clamp_count}


def candidate_from(d: Mapping) -> P.Candidate:
    return P.Candidate(d.get("name", ""), tuple(d["datums"]),
                       [P.CandPoint(p["name"], p["face"], tuple(float(v) for v in p["point"])) for p in d["points"]],
                       d["clamp_face"], int(d["clamp_count"]))


def settings_dict(s: P.Settings) -> dict:
    """人给的数照存（含 F3 的摩擦系数与出处、外载工况、要求的安全系数）；没给的（None、0 个液压支撑、空压力表）不写"""
    out = {}
    fr = s.friction
    if fr is not None and getattr(fr, "mu", None) is not None and getattr(fr, "source", None):
        out["friction"] = {"mu": fr.mu, "source": fr.source}
    if s.cases:
        out["cases"] = [{"name": c.name, "loads": [{"name": ld.name, "force": [_r(v) for v in ld.force],
                                                     "point": [_r(v) for v in ld.point], "scaled": bool(ld.scaled)}
                                                    for ld in c.loads]} for c in s.cases]
    if s.required_safety is not None:
        out["required_safety"] = s.required_safety
    if s.safety_factor is not None:                              # 选档、各档值和页码、K 照存（ADR-0222）
        from engine.workholding.clamp_factors import safety_factor
        k = safety_factor(s.safety_factor)
        if k.missing:
            raise InventoryError(f"安全系数没选全档，存不进记录：缺 {'、'.join(k.missing)}")
        out["safety_factor"] = k.to_dict()
    if s.friction_by_rule:
        out["friction_by_rule"] = True
    for k in SETTING_KEYS:
        v = getattr(s, k)
        if v is None or (k in _DICT_KEYS and not v) or (k == "work_supports" and not v):
            continue
        out[k] = ({a: dict(b) for a, b in v.items()} if k == "self_lock_friction" else dict(v)) if k in _DICT_KEYS else v
    return out


def assembly_dict(a) -> dict:
    cols = []
    for c in a.columns:
        d = {"target": c.target, "cell": list(c.cell), "rot": int(c.rot), "parts": [p.elem.comp_id for p in c.parts]}
        if c.press is not None:
            d["press"] = [_r(v) for v in c.press]
            if tuple(c.press_dir) != (0.0, 0.0, -1.0):          # 侧压（ADR-0215）：写明推力方向，没写的是往下压
                d["press_dir"] = [_r(v) for v in c.press_dir]
        if c.contact is not None:
            d["contact"] = [_r(v) for v in c.contact]
        cols.append(d)
    cols.sort(key=lambda d: (d["target"], d["cell"]))
    return {"plate": a.plate, "pose": [_r(v) for v in a.pose], "columns": cols, "steps": list(a.steps)}


def components_sha(bom: Mapping[str, int], comps: Mapping[str, Mapping], plates: Sequence[Mapping]) -> str:
    """所用元件（含底板）参数的规范 JSON 的 SHA-256：元件库里这些元件改过就对不上"""
    allc = {**{p["id"]: p for p in plates}, **comps}
    missing = [k for k in bom if k not in allc]
    if missing:
        raise InventoryError(f"元件库里没有：{'、'.join(missing)}")
    return hashlib.sha256(canonical({k: allc[k] for k in sorted(bom)})).hexdigest()


def settings_from(d: Mapping, base: P.Settings | None = None) -> P.Settings:
    """记录里存的设置 → Settings（复核或复用时照用）"""
    from dataclasses import replace

    from engine.workholding.clamping import Friction, Load, LoadCase

    ch = {k: d[k] for k in SETTING_KEYS if k in d}
    if "friction" in d:
        ch["friction"] = Friction(d["friction"]["mu"], d["friction"]["source"])
    if "cases" in d:
        ch["cases"] = tuple(LoadCase(c["name"], tuple(Load(x["name"], tuple(x["force"]), tuple(x["point"]), x["scaled"])
                                                       for x in c["loads"])) for c in d["cases"])
    if "required_safety" in d:
        ch["required_safety"] = d["required_safety"]
    if "safety_factor" in d:                                     # 按规则表重算核对，对不上报错（ADR-0222）
        from engine.workholding.clamp_factors import check_saved
        try:
            ch["safety_factor"] = check_saved(d["safety_factor"]).choice
        except (ValueError, TypeError, KeyError) as e:
            raise InventoryError(str(e)) from e
    if d.get("friction_by_rule"):
        ch["friction_by_rule"] = True
    return replace(base or P.Settings(), **ch)


def build_record(record_id: str, part: P.PartDef, cand: P.Candidate, settings: P.Settings, ev: P.Evaluation,
                 comps: Mapping[str, Mapping], plates: Sequence[Mapping], released_by: str, time: str, *,
                 revision: str = "", features: Sequence[Mapping] | None = None, programs: Sequence[Mapping] = (),
                 version: int = 1, supersedes: str | None = None) -> dict:
    """放行一套夹具：只有校核通过的方案能存"""
    if P.verdict(ev) != "pass" or ev.assembly is None or ev.assembly.status != "ok":
        raise InventoryError("只有校核通过的方案能存成夹具记录：" + ("；".join(ev.feedback[:3]) or "没校核或拼不出"))
    if not (isinstance(record_id, str) and record_id.strip()):
        raise InventoryError("要写记录号")
    if not (isinstance(released_by, str) and released_by.strip()):
        raise InventoryError("要写放行人")
    if version > 1 and not supersedes:
        raise InventoryError("第 2 版起要写取代哪份记录")
    checks = {k: {"status": r.status, "messages": [f.message for f in r.findings] or ([r.reason] if r.reason else [])}
              for k, r in ev.results.items()}
    rec = {"format": RECORD_FORMAT, "id": record_id.strip(), "version": version, "time": time,
           "released_by": released_by.strip(), "part": part_dict(part, revision, features),
           "candidate": candidate_dict(cand), "settings": settings_dict(settings),
           "assembly": assembly_dict(ev.assembly), "bom": dict(sorted(ev.assembly.bom.items())),
           "components_sha256": components_sha(ev.assembly.bom, comps, plates), "checks": checks}
    if supersedes:
        rec["supersedes"] = supersedes
    if programs:
        rec["programs"] = [{"name": str(x["name"]), "sha256": str(x["sha256"])} for x in programs]
    return sealed(rec)


def check_record(rec: Mapping) -> None:
    """记录没被改过、要用到的字段齐、零件外形指纹对得上；不合格抛 InventoryError（格式全查由 kb 按 schema 做）"""
    if not isinstance(rec, Mapping) or rec.get("format") != RECORD_FORMAT:
        raise InventoryError(f"不是 {RECORD_FORMAT}")
    rid = rec.get("id")
    try:
        if not intact(rec):
            raise InventoryError(f"夹具记录 {rid} 的 hash 与内容不符：记录被改过（要改只能出新版本）")
    except (TypeError, ValueError) as exc:          # 有不能写成规范 JSON 的值（如非有限数）
        raise InventoryError(f"夹具记录 {rid} 的内容不对：{exc}") from None
    bom = rec.get("bom")
    if not isinstance(bom, Mapping) or not bom or not all(
            isinstance(k, str) and k and isinstance(v, int) and not isinstance(v, bool) and v >= 1 for k, v in bom.items()):
        raise InventoryError(f"夹具记录 {rid} 的元件清单不对")
    part, asm = rec.get("part"), rec.get("assembly")
    if not isinstance(part, Mapping) or not all(k in part for k in ("name", "boxes", "faces", "machined", "sha256")):
        raise InventoryError(f"夹具记录 {rid} 的零件不全")
    if not isinstance(asm, Mapping) or not isinstance(asm.get("columns"), list) or not isinstance(asm.get("plate"), str):
        raise InventoryError(f"夹具记录 {rid} 的拼装结果不全")
    if not isinstance(rec.get("candidate"), Mapping):
        raise InventoryError(f"夹具记录 {rid} 没有候选")
    try:
        ok = part["sha256"] == shape_sha(part)
    except (TypeError, ValueError) as exc:
        raise InventoryError(f"夹具记录 {rid} 的零件几何不对：{exc}") from None
    if not ok:
        raise InventoryError(f"夹具记录 {rid} 的零件外形指纹与零件几何对不上")


def new_version(old: Mapping, record_id: str, **build_args) -> dict:
    """出新版本：version + 1、supersedes 指向旧记录；旧记录不动"""
    check_record(old)
    return build_record(record_id, **build_args, version=int(old["version"]) + 1, supersedes=old["id"])


def usable_plates(plates: Sequence[Mapping], stock: Mapping[str, int]) -> list[Mapping]:
    """在库的底板（台账里有、件数至少 1）"""
    return [p for p in plates if stock.get(p["id"], 0) >= 1]


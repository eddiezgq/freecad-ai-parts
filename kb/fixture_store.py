"""组合夹具的库存台账与夹具记录放在企业目录里（ADR-0164 第 11 节；企业私有库见 ADR-0055）。不进仓库。

结构：<企业库>/fixtures/ledger.jsonl（fixture-ledger/1，只追加）、<企业库>/fixtures/records/<记录号>.json（fixture-record/1，
写了就不再覆盖）。判定（库存加减、状态、能不能装）全在 engine/fixture/inventory.py；这里只读写文件、取当前时间、按 schema 校验。
"""

from __future__ import annotations

import datetime
import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from engine.fixture import inventory as I
from kb.validation import errors as schema_errors

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def now() -> str:
    return datetime.datetime.now(datetime.UTC).astimezone().isoformat(timespec="seconds")


class FixtureStore:
    def __init__(self, root: Path):
        self.root = Path(root) / "fixtures"
        self.ledger_path = self.root / "ledger.jsonl"
        self.records_dir = self.root / "records"

    # ---------------------------------------------------------------- 台账
    def lines(self) -> list[dict]:
        """读台账并整本核对（schema、链、序号、不为负）；不合格抛 InventoryError"""
        if not self.ledger_path.exists():
            return []
        out = []
        for n, raw in enumerate(self.ledger_path.read_text(encoding="utf-8").splitlines(), 1):
            if not raw.strip():
                continue
            try:
                r = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise I.InventoryError(f"台账第 {n} 行不是 JSON：{exc}") from None
            bad = schema_errors("fixture-ledger.schema.json", r)
            if bad:
                raise I.InventoryError(f"台账第 {n} 行格式不对：{bad[0]}")
            out.append(r)
        I.replay(out)
        return out

    def stock(self) -> dict[str, int]:
        return I.replay(self.lines())

    def _append(self, new: Sequence[Mapping]) -> list[dict]:
        lines = self.lines()
        for r in new:
            bad = schema_errors("fixture-ledger.schema.json", r)
            if bad:
                raise I.InventoryError(f"要写的台账行格式不对：{bad[0]}")
        I.replay([*lines, *new])                          # 写之前整本再核一次
        self.root.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as fh:
            for r in new:
                fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return list(new)

    def receive(self, items: Mapping[str, int], operator: str, note: str = "") -> dict:
        return self._append([I.receive(self.lines(), items, operator, now(), note)])[0]

    def scrap(self, items: Mapping[str, int], operator: str, note: str = "") -> dict:
        return self._append([I.scrap(self.lines(), items, operator, now(), note)])[0]

    def count(self, counted: Mapping[str, int], operator: str, note: str = "") -> dict:
        return self._append([I.count(self.lines(), counted, operator, now(), note)])[0]

    def mount(self, record_id: str, operator: str, note: str = "") -> dict:
        return self._append([I.mount(self.lines(), self.record(record_id), operator, now(), note)])[0]

    def dismount(self, record_id: str, operator: str, damaged: Mapping[str, int] | None = None, note: str = "") -> list[dict]:
        return self._append(I.dismount(self.lines(), self.record(record_id), operator, now(), damaged, note))

    def state(self, record_id: str) -> str:
        return I.state(self.lines(), record_id)

    # ---------------------------------------------------------------- 记录
    def _path(self, record_id: str) -> Path:
        if not isinstance(record_id, str) or not _SAFE_ID.match(record_id):
            raise I.InventoryError("记录号只用字母、数字、点、横线、下划线（不超过 64 个字符，字母或数字开头）")
        return self.records_dir / f"{record_id}.json"

    def save(self, rec: Mapping) -> Path:
        """存一份记录；同号已存在就不写（记录冻结，改动出新版本、用新号）"""
        I.check_record(rec)
        bad = schema_errors("fixture-record.schema.json", rec)
        if bad:
            raise I.InventoryError(f"夹具记录格式不对：{bad[0]}")
        p = self._path(rec["id"])
        if rec.get("supersedes") and not self._path(rec["supersedes"]).exists():
            raise I.InventoryError(f"要取代的记录 {rec['supersedes']} 不存在")
        self.records_dir.mkdir(parents=True, exist_ok=True)
        try:
            with p.open("x", encoding="utf-8") as fh:     # 只新建，不覆盖
                fh.write(json.dumps(rec, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
        except FileExistsError:
            raise I.InventoryError(f"记录 {rec['id']} 已经存在：记录冻结，要改请出新版本（新记录号）") from None
        return p

    def record(self, record_id: str) -> dict:
        p = self._path(record_id)
        if not p.exists():
            raise I.InventoryError(f"没有夹具记录 {record_id}")
        rec = json.loads(p.read_text(encoding="utf-8"))
        I.check_record(rec)
        if rec["id"] != record_id:
            raise I.InventoryError(f"文件 {p.name} 里的记录号是 {rec['id']}")
        return rec

    def records(self) -> list[dict]:
        """所有记录（按记录号排）；改过的记录不读，抛 InventoryError 写明是哪份"""
        if not self.records_dir.exists():
            return []
        return [self.record(p.stem) for p in sorted(self.records_dir.glob("*.json"))]

    def next_id(self, prefix: str = "FX-") -> str:
        """下一个记录号：前缀 + 4 位序号（前缀由企业定，默认 FX-）"""
        nums = [int(m.group(1)) for p in (self.records_dir.glob(f"{prefix}*.json") if self.records_dir.exists() else ())
                if (m := re.fullmatch(re.escape(prefix) + r"(\d+)", p.stem))]
        return f"{prefix}{max(nums, default=0) + 1:04d}"

    def superseded(self) -> set[str]:
        return {r["supersedes"] for r in self.records() if r.get("supersedes")}

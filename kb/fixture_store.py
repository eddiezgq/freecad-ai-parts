"""组合夹具的库存台账与夹具记录放在企业目录里（ADR-0164 第 11 节；企业私有库见 ADR-0055）。不进仓库。

结构：<企业库>/fixtures/ledger.jsonl（fixture-ledger/1，只追加）、ledger.head（台账头：最后一行的序号和 hash）、
<企业库>/fixtures/records/<记录号>.json（fixture-record/1，写了就不再覆盖）。判定（库存加减、状态、能不能装）全在
engine/fixture/inventory.py；这里只读写文件、加锁、取当前时间、按 schema 校验。
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path

from engine.fixture import inventory as I
from kb.validation import errors as schema_errors

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
LOCK_WAIT_S = 30.0


def now() -> str:
    return datetime.datetime.now(datetime.UTC).astimezone().isoformat(timespec="seconds")


@contextlib.contextmanager
def _locked(path: Path):
    """文件锁（POSIX 用 fcntl，Windows 用 msvcrt）：两个程序同时写台账时排队，不写出序号相同的两行"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("a+b")
    try:
        if os.name == "nt":                                   # pragma: no cover - Windows
            import msvcrt

            deadline = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise I.InventoryError("台账正被别的程序写着，等了 30 秒还没写完") from None
                    time.sleep(0.1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":                                   # pragma: no cover - Windows
            import msvcrt

            with contextlib.suppress(OSError):
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        fh.close()


class FixtureStore:
    def __init__(self, root: Path):
        self.root = Path(root) / "fixtures"
        self.ledger_path = self.root / "ledger.jsonl"
        self.head_path = self.root / "ledger.head"
        self.lock_path = self.root / "ledger.lock"
        self.records_dir = self.root / "records"

    # ---------------------------------------------------------------- 台账
    def _head(self) -> dict | None:
        if not self.head_path.exists():
            return None
        try:
            h = json.loads(self.head_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise I.InventoryError(f"台账头读不了：{exc}") from None
        if not isinstance(h, dict):
            raise I.InventoryError("台账头格式不对")
        return h

    def lines(self) -> list[dict]:
        """读台账并整本核对（schema、链、序号、不为负、装拆对得上、接得上台账头）；不合格抛 InventoryError"""
        out = []
        if self.ledger_path.exists():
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
        I.check_head(out, self._head())
        return out

    def stock(self) -> dict[str, int]:
        return I.replay(self.lines())

    def _append(self, make) -> list[dict]:
        """加锁 → 重读、整本核对 → 按最新台账算出要写的行 → 追加、更新台账头"""
        with _locked(self.lock_path):
            lines = self.lines()
            new = make(lines)
            for r in new:
                bad = schema_errors("fixture-ledger.schema.json", r)
                if bad:
                    raise I.InventoryError(f"要写的台账行格式不对：{bad[0]}")
            I.replay([*lines, *new])                          # 写之前整本再核一次
            with self.ledger_path.open("a", encoding="utf-8") as fh:
                for r in new:
                    fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            tmp = self.head_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(I.head_of([*lines, *new])), encoding="utf-8")
            os.replace(tmp, self.head_path)
        return list(new)

    def receive(self, items: Mapping[str, int], operator: str, note: str = "") -> dict:
        return self._append(lambda ls: [I.receive(ls, items, operator, now(), note)])[0]

    def scrap(self, items: Mapping[str, int], operator: str, note: str = "") -> dict:
        return self._append(lambda ls: [I.scrap(ls, items, operator, now(), note)])[0]

    def count(self, counted: Mapping[str, int], operator: str, note: str = "") -> dict:
        return self._append(lambda ls: [I.count(ls, counted, operator, now(), note)])[0]

    def mount(self, record_id: str, operator: str, note: str = "") -> dict:
        rec = self.record(record_id)
        by = self.superseded_by().get(record_id)
        if by:
            raise I.InventoryError(f"夹具记录 {record_id} 已被新版本 {by} 取代，不能再装")
        return self._append(lambda ls: [I.mount(ls, rec, operator, now(), note)])[0]

    def dismount(self, record_id: str, operator: str, damaged: Mapping[str, int] | None = None, note: str = "") -> list[dict]:
        rec = self.record(record_id)
        return self._append(lambda ls: I.dismount(ls, rec, operator, now(), damaged, note))

    def state(self, record_id: str) -> str:
        return I.state(self.lines(), record_id)

    # ---------------------------------------------------------------- 记录
    def _path(self, record_id: str) -> Path:
        if not isinstance(record_id, str) or not _SAFE_ID.match(record_id):
            raise I.InventoryError("记录号只用字母、数字、点、横线、下划线（不超过 64 个字符，字母或数字开头）")
        return self.records_dir / f"{record_id}.json"

    def save(self, rec: Mapping) -> Path:
        """存一份记录：同号已存在、或号在台账里用过就不写（记录冻结，改动出新版本、用新号）；新版本只能接在没被取代的旧版后面"""
        I.check_record(rec)
        bad = schema_errors("fixture-record.schema.json", rec)
        if bad:
            raise I.InventoryError(f"夹具记录格式不对：{bad[0]}")
        p = self._path(rec["id"])
        with _locked(self.lock_path):
            if rec["id"] in I.used_ids(self.lines()) and not p.exists():
                raise I.InventoryError(f"记录号 {rec['id']} 在台账里用过（记录文件丢了），不能再用：换一个号")
            old_id = rec.get("supersedes")
            if old_id:
                old = self.record(old_id)
                if int(rec["version"]) != int(old["version"]) + 1:
                    raise I.InventoryError(f"新版本号要是旧版 {old_id} 的版本号加 1")
                by = self.superseded_by().get(old_id)
                if by:
                    raise I.InventoryError(f"记录 {old_id} 已被 {by} 取代：新版本要接在 {by} 后面")
            elif int(rec["version"]) != 1:
                raise I.InventoryError("没写取代哪份记录的，版本号要是 1")
            self.records_dir.mkdir(parents=True, exist_ok=True)
            try:
                with p.open("x", encoding="utf-8") as fh:     # 只新建，不覆盖
                    fh.write(json.dumps(rec, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
            except FileExistsError:
                raise I.InventoryError(f"记录 {rec['id']} 已经存在：记录冻结，要改请出新版本（新记录号）") from None
        return p

    def record(self, record_id: str) -> dict:
        """读一份记录：JSON、schema、hash、零件指纹都要对"""
        p = self._path(record_id)
        if not p.exists():
            raise I.InventoryError(f"没有夹具记录 {record_id}")
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise I.InventoryError(f"夹具记录文件 {p.name} 读不了：{exc}") from None
        I.check_record(rec)
        bad = schema_errors("fixture-record.schema.json", rec)
        if bad:
            raise I.InventoryError(f"夹具记录 {record_id} 格式不对：{bad[0]}")
        if rec["id"] != record_id:
            raise I.InventoryError(f"文件 {p.name} 里的记录号是 {rec['id']}")
        return rec

    def stray_files(self) -> list[str]:
        """records/ 里文件名不是合规记录号的文件（如复制出来的“FX-0001 copy.json”）：不读，列出来给人看"""
        if not self.records_dir.exists():
            return []
        return sorted(p.name for p in self.records_dir.iterdir() if not (p.suffix == ".json" and _SAFE_ID.match(p.stem)))

    def records(self) -> list[dict]:
        """所有记录（按记录号排；文件名不合规的不读，见 stray_files）；改过的记录不读，抛 InventoryError 写明是哪份"""
        if not self.records_dir.exists():
            return []
        return [self.record(p.stem) for p in sorted(self.records_dir.glob("*.json")) if _SAFE_ID.match(p.stem)]

    def next_id(self, prefix: str = "FX-") -> str:
        """下一个记录号：前缀 + 4 位序号（前缀由企业定，默认 FX-）；记录文件和台账里出现过的号都不再发"""
        used = set(I.used_ids(self.lines()))
        if self.records_dir.exists():
            used |= {p.stem for p in self.records_dir.glob("*.json")}
        nums = [int(m.group(1)) for u in used if (m := re.fullmatch(re.escape(prefix) + r"(\d+)", u))]
        return f"{prefix}{max(nums, default=0) + 1:04d}"

    def superseded_by(self) -> dict[str, str]:
        """旧记录号 → 取代它的新记录号"""
        return {r["supersedes"]: r["id"] for r in self.records() if r.get("supersedes")}

    def superseded(self) -> set[str]:
        return set(self.superseded_by())

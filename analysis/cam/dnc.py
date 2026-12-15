"""DNC 传输的纯函数部分（ADR-0254）：按数控系统准备要送的文件、送前检查、串口字节流、XON / XOFF 流控、解析读回、读回核对。

不联网、不开串口（ADR-0056）；真正的传输在 freecad_addon/core/dnc_link.py。
"""

from __future__ import annotations

import re
import time

from . import postproc

NUL, DC1, DC2, DC3, DC4 = b"\x00", b"\x11", b"\x12", b"\x13", b"\x14"
_CTRL = bytes(range(32)).replace(b"\n", b"").replace(b"\r", b"").replace(b"\t", b"")

PERCENT_O = {"fanuc", "gsk"}            # % / O 号 / … / %
UTF8_OK = {"siemens", "heidenhain"}     # 网络 / U 盘时允许中文注释的家族（后处理就这样出）
SIEMENS_NAME = re.compile(r"^[A-Za-z]{2}[A-Za-z0-9_]{0,22}$")   # 前两个字符字母，最多 24 个字符（ADR-0254 第 2 条）
FILE_SAFE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
METHODS = ("serial", "ftp", "share")


class DncError(ValueError):
    """设置不对（不是程序的问题）"""


def family(controller: str) -> str:
    post = postproc.posts().get(controller)
    if not post:
        raise DncError(f"没有 {controller!r} 的后处理")
    return post["family"]


def _lines(text: str) -> list[str]:
    return postproc.canonical_text(text).rstrip("\n").split("\n")


def _first(lines, skip_percent=False):
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s and not (skip_percent and s == "%"):
            return i, s
    return None, ""


def _check(level, text):
    return {"level": level, "text": text}


def _number_line(fam: str, lines: list[str]):
    """程序里写的号与它的原文：(号字符串或 None, 说明)"""
    if fam in PERCENT_O:
        _, s = _first(lines, skip_percent=True)
        m = re.match(r"^O(\d+)\b", s)
        return (m.group(1) if m else None), "第二行 O 号"
    if fam == "hnc":
        _, s = _first(lines, skip_percent=True)
        m = re.match(r"^%(\d+)\b", s)
        return (m.group(1) if m else None), "第二行 %号"
    if fam in ("num", "fagor"):
        _, s = _first(lines)
        m = re.match(r"^%(\d+)\b", s)
        return (m.group(1) if m else None), "第一行 %号"
    if fam == "okuma":
        _, s = _first(lines)
        m = re.match(r"^O(\d+)\b", s)
        return (m.group(1) if m else None), "第一行 O 号"
    return None, ""


def _heidenhain_names(lines):
    b = e = None
    for ln in lines:
        m = re.match(r"^\s*\d*\s*(BEGIN|END) PGM (\S+) (MM|INCH)\s*$", ln)
        if m:
            if m.group(1) == "BEGIN" and b is None:
                b = m.group(2)
            elif m.group(1) == "END":
                e = m.group(2)
    return b, e


def prepare(release: dict, *, method: str, name: str | None = None, data_bits: int | None = None,
            memory_bytes: int | None = None) -> dict:
    """准备要送进机床的文件（ADR-0254 第 2、3 条）→ {family, name, filename, text, generic_filename, checks, ok}。
    release 是放行的程序（postproc._rel 的结果）；method 是 serial / ftp / share；data_bits 只对串口有意义（7 或 8）"""
    if method not in METHODS:
        raise DncError(f"传输方式只能是 {', '.join(METHODS)}")
    if method == "serial" and data_bits not in (7, 8):
        raise DncError("串口要写数据位（7 或 8），照机床参数填，不设缺省")
    if memory_bytes is not None and (not isinstance(memory_bytes, int) or isinstance(memory_bytes, bool) or memory_bytes <= 0):
        raise DncError("memory_bytes 要正整数（字节）")
    ctl = release["controller"]
    fam = family(ctl)
    text = postproc.canonical_text(release["text"])
    lines = _lines(text)
    number = int(release.get("number", 1))
    checks = []
    if postproc.program_sha256(text) != release.get("sha256"):
        checks.append(_check("error", "程序文本与放行记录的 SHA-256 不符：放行后被改过，要重新放行"))
    generic = fam in ("num", "fagor")

    if (fam in PERCENT_O or fam == "hnc") and (lines[0].strip() != "%" or lines[-1].strip() != "%"):
        checks.append(_check("error", "程序要以 % 开头、% 结尾（少一个机床会一直等）"))
    got, where = _number_line(fam, lines)
    if where:
        if got is None:
            checks.append(_check("error", f"程序{where}没找到"))
        elif int(got) != number:
            checks.append(_check("error", f"程序{where}是 {got}，放行记录是 {number}"))
    digits = got if got is not None else f"{number:04d}"

    if fam == "siemens":
        pname = name or f"WQ{number}"
        if not SIEMENS_NAME.match(pname):
            checks.append(_check("error", f"西门子程序名 {pname!r} 不合规矩：前两个字符要字母，其余字母、数字、下划线，最多 24 个字符"))
        filename = f"{pname}.MPF"
        if method == "serial":
            text = f"%_N_{pname}_MPF\n;$PATH=/_N_MPF_DIR\n" + text
    elif fam == "heidenhain":
        b, e = _heidenhain_names(lines)
        if b is None or e is None:
            checks.append(_check("error", "海德汉程序要有 BEGIN PGM 和 END PGM 两行"))
        elif b != e:
            checks.append(_check("error", f"BEGIN PGM {b} 与 END PGM {e} 名字不同"))
        if name and b and name != b:
            checks.append(_check("error", f"海德汉文件名要等于 BEGIN PGM 的名字 {b}，不能叫 {name}"))
        pname = b or str(number)
        filename = f"{pname}.H"
    elif fam == "okuma":
        pname = name or f"O{digits}"
        filename = f"{pname}.MIN"
    elif generic:
        pname = name or digits
        filename = f"{pname}.NC"
    else:
        pname = name or f"O{digits}"
        filename = f"{pname}.NC"
    if not FILE_SAFE.match(filename):
        checks.append(_check("error", f"文件名 {filename!r} 只能用英文字母、数字、下划线、点、减号"))

    non_ascii = sorted({ch for ch in text if ord(ch) > 126 or (ord(ch) < 32 and ch not in "\n\t")})
    if non_ascii:
        sample = "".join(non_ascii[:8])
        if method == "serial" and data_bits == 7:
            checks.append(_check("error", f"串口 7 位数据传不了非 ASCII 字符（{sample}…）：改用网络 / U 盘，或把注释改成英文"))
        elif fam not in UTF8_OK:
            checks.append(_check("warn", f"程序里有非 ASCII 字符（{sample}…），这家数控系统多半报警或显示乱码"))
    size = len(text.encode("utf-8"))
    if memory_bytes is not None and size > memory_bytes:
        checks.append(_check("error", f"程序 {size} 字节，比机床程序内存 {memory_bytes} 字节大：用边传边加工（DNC 运行）"))
    return {"controller": ctl, "family": fam, "name": pname, "filename": filename, "generic_filename": generic,
            "text": text, "bytes": size, "sha256": release.get("sha256"), "method": method, "checks": checks,
            "ok": not any(c["level"] == "error" for c in checks)}


def serial_bytes(text: str, *, eob: str, leader_nul: int = 0) -> bytes:
    """串口要发的字节（ADR-0254 第 4 条）：程序段结束符 LF 或 CRLF，前后各 leader_nul 个空字符（纸带前导）"""
    if eob not in ("LF", "CRLF"):
        raise DncError("程序段结束符只能是 LF 或 CRLF")
    if not isinstance(leader_nul, int) or leader_nul < 0:
        raise DncError("前导空字符个数要 ≥ 0 的整数")
    sep = "\r\n" if eob == "CRLF" else "\n"
    body = sep.join(postproc.canonical_text(text).rstrip("\n").split("\n")) + sep
    return NUL * leader_nul + body.encode("utf-8") + NUL * leader_nul


class DripFeed:
    """XON / XOFF 发送状态机（ADR-0254 第 4 条）：next_chunk() 给下一块要发的字节；on_receive() 吃机床发来的字节，
    DC3 停、DC1 续；停的时间超过 stall_s 判中断。时钟可注入，便于测试"""

    def __init__(self, data: bytes, *, chunk: int = 64, stall_s: float = 60.0, clock=time.monotonic, wait_start: bool = False):
        if chunk < 1 or stall_s <= 0:
            raise DncError("chunk 要 ≥ 1，stall_s 要 > 0")
        self.data, self.pos, self.chunk, self.stall_s, self.clock = data, 0, chunk, stall_s, clock
        self.paused = bool(wait_start)            # 有的机床先发 DC1 才开始收
        self.paused_at = clock() if self.paused else None
        self.pauses = 0

    def on_receive(self, raw: bytes):
        for b in raw:
            if b == DC3[0] and not self.paused:
                self.paused, self.paused_at = True, self.clock()
                self.pauses += 1
            elif b == DC1[0] and self.paused:
                self.paused, self.paused_at = False, None

    @property
    def done(self) -> bool:
        return self.pos >= len(self.data)

    def stalled(self) -> bool:
        return self.paused and self.clock() - self.paused_at > self.stall_s

    def next_chunk(self) -> bytes:
        if self.paused or self.done:
            return b""
        out = self.data[self.pos:self.pos + self.chunk]
        self.pos += len(out)
        return out

    def progress(self) -> float:
        return 1.0 if not self.data else self.pos / len(self.data)


def parse_received(raw: bytes, family_: str) -> str:
    """从机床读回的字节 → 程序文本（ADR-0254 第 5 条）：去校验位以外的控制字符（空字符、DC1–DC4 等），
    % 家族取第一个 % 到最后一个 %；西门子去掉穿孔带头两行"""
    t = bytes(b for b in raw if b not in _CTRL).decode("utf-8", errors="replace")
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    if family_ in PERCENT_O or family_ == "hnc":
        lines = t.split("\n")
        idx = [i for i, ln in enumerate(lines) if ln.strip() == "%"]
        if len(idx) >= 2:
            t = "\n".join(lines[idx[0]:idx[-1] + 1])
    if family_ == "siemens":
        lines = t.split("\n")
        while lines and (lines[0].startswith("%_N_") or lines[0].startswith(";$PATH=") or not lines[0].strip()):
            lines.pop(0)
        t = "\n".join(lines)
    return postproc.canonical_text(t)


def verify(release: dict, received_text: str) -> dict:
    """读回核对（ADR-0254 第 5 条）：规范文本的 SHA-256 与放行记录比；不同就给第一处不同的行"""
    got = postproc.canonical_text(received_text)
    sha = postproc.program_sha256(got)
    out = {"same": sha == release.get("sha256"), "sha256": sha, "expected": release.get("sha256")}
    if not out["same"]:
        a, b = _lines(release["text"]), got.rstrip("\n").split("\n")
        n = next((i for i in range(max(len(a), len(b))) if (a[i] if i < len(a) else None) != (b[i] if i < len(b) else None)), None)
        if n is not None:
            out.update(line=n + 1, sent=a[n] if n < len(a) else "（没有这一行）", got=b[n] if n < len(b) else "（没有这一行）")
    return out


def record(prep: dict, *, target: str, when: str, result: dict | None = None) -> dict:
    """一条传输记录（dnc/1，ADR-0254 第 6 条）"""
    return {"format": "dnc/1", "time": when, "method": prep["method"], "target": target, "controller": prep["controller"],
            "filename": prep["filename"], "bytes": prep["bytes"], "sha256": prep["sha256"],
            "checks": prep["checks"], "verify": result}

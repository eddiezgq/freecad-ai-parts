"""DNC 传输（ADR-0254）：串口（pyserial，可选依赖 cam-dnc）、FTP（ftplib）、网络盘 / U 盘（拷文件），读回核对，台账。

格式检查、流控、核对都在 analysis/cam/dnc.py（纯函数）；这里只管把字节送出去、收回来。

命令行：
  python -m freecad_addon.core.dnc_link send   --release 放行.json (--serial 口 --baud 9600 --format 7E2 [--xonxoff] [--drip] | --ftp 主机 | --share 目录)
  python -m freecad_addon.core.dnc_link receive --release 放行.json (--serial … | --ftp … | --share …)   # 读回核对
FTP 密码只从环境变量读（--password-env，缺省 WQ_DNC_FTP_PASSWORD）。
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import ftplib
import io
import json
import os
import sys
import time
from pathlib import Path

from analysis.cam import dnc

PARITY = {"E": "E", "O": "O", "N": "N"}


class LinkError(RuntimeError):
    """传输失败（线断了、机床不回、对方拒收）"""


def parse_format(fmt: str) -> tuple[int, str, float]:
    """'7E2' → (7, 'E', 2)；照机床参数写，不设缺省"""
    s = str(fmt).strip().upper()
    if len(s) not in (3, 5) or s[0] not in "78" or s[1] not in PARITY or s[2:] not in ("1", "2", "1.5"):
        raise dnc.DncError(f"串口格式 {fmt!r} 要写成 数据位+校验+停止位，例如 7E2、8N1")
    return int(s[0]), PARITY[s[1]], float(s[2:])


def open_serial(port: str, *, baud: int, fmt: str, rtscts: bool, timeout: float = 1.0):
    """开串口（要装 pyserial：pip install -e .[cam-dnc]）。XON / XOFF 由 send_serial 自己按 DC1 / DC3 处理（能报中断、算停了几次），
    不交给驱动"""
    try:
        import serial
    except ImportError as e:
        raise LinkError("串口要装 pyserial：pip install -e \".[cam-dnc]\"") from e
    bits, par, stop = parse_format(fmt)
    return serial.Serial(port, baudrate=int(baud), bytesize=bits, parity=par, stopbits=stop,
                         xonxoff=False, rtscts=rtscts, timeout=timeout)


def send_serial(link, data: bytes, *, drip: bool, chunk: int = 64, stall_s: float = 60.0, wait_start: bool = False,
                clock=time.monotonic, sleep=time.sleep, progress=None) -> dict:
    """往串口送字节。drip（边传边加工 / XON-XOFF）时一块一块发，按机床的 DC3 / DC1 停续；不 drip 一次写完。
    link 要有 write(bytes)、read(n)、in_waiting（pyserial 的接口）"""
    feed = dnc.DripFeed(data, chunk=chunk if drip else max(1, len(data)), stall_s=stall_s, clock=clock, wait_start=wait_start)
    t0 = clock()
    while not feed.done:
        waiting = getattr(link, "in_waiting", 0)
        if waiting:
            feed.on_receive(link.read(waiting))
        if feed.stalled():
            raise LinkError(f"机床发了 DC3（停）超过 {stall_s:g} s 没再发 DC1（续）：传输中断，已送 {feed.pos}/{len(data)} 字节")
        out = feed.next_chunk()
        if out:
            link.write(out)
            if progress:
                progress(feed.progress())
        else:
            sleep(0.01)
    if hasattr(link, "flush"):
        link.flush()
    return {"bytes": len(data), "pauses": feed.pauses, "seconds": round(clock() - t0, 3)}


def receive_serial(link, *, family: str, idle_s: float = 10.0, max_bytes: int = 64 * 1024 * 1024,
                   clock=time.monotonic, sleep=time.sleep) -> bytes:
    """从串口收（机床“输出 / 穿孔”）：% 家族收到第二个 % 就停；其他家族停 idle_s 秒没有新字节就停"""
    buf = bytearray()
    last = clock()
    pct = 0
    while len(buf) < max_bytes:
        n = getattr(link, "in_waiting", 0) or 1
        got = link.read(n)
        if got:
            buf += got
            last = clock()
            if family in dnc.PERCENT_O or family == "hnc":
                pct = sum(1 for ln in bytes(buf).replace(b"\r", b"\n").split(b"\n") if ln.strip(b"\x00\x11\x12\x13\x14 ") == b"%")
                if pct >= 2:
                    break
        elif clock() - last > idle_s:
            break
        else:
            sleep(0.01)
    if not buf:
        raise LinkError(f"{idle_s:g} s 内机床没送任何东西：查机床是否已按“输出 / 穿孔”、线和串口设置")
    return bytes(buf)


def _ftp(host, port, user, password, factory):
    f = factory()
    f.connect(host, port or 21, timeout=30)
    f.login(user or "anonymous", password or "")
    return f


def send_ftp(host: str, data: bytes, filename: str, *, remote_dir: str = "", port: int = 21, user: str = "",
             password: str = "", factory=ftplib.FTP) -> dict:
    f = _ftp(host, port, user, password, factory)
    try:
        if remote_dir:
            f.cwd(remote_dir)
        f.storbinary(f"STOR {filename}", io.BytesIO(data))
    finally:
        with contextlib.suppress(Exception):          # 关连接失败不影响已送 / 已收的结果
            f.quit()
    return {"bytes": len(data)}


def fetch_ftp(host: str, filename: str, *, remote_dir: str = "", port: int = 21, user: str = "", password: str = "",
              factory=ftplib.FTP) -> bytes:
    f = _ftp(host, port, user, password, factory)
    buf = io.BytesIO()
    try:
        if remote_dir:
            f.cwd(remote_dir)
        f.retrbinary(f"RETR {filename}", buf.write)
    finally:
        with contextlib.suppress(Exception):          # 关连接失败不影响已送 / 已收的结果
            f.quit()
    return buf.getvalue()


def send_share(folder: str, data: bytes, filename: str, *, overwrite: bool = False) -> dict:
    """拷到网络盘 / U 盘：先写临时文件再改名，拷一半断了不会留下半个程序"""
    d = Path(folder)
    if not d.is_dir():
        raise LinkError(f"{folder} 不是目录（网络盘没挂上或 U 盘没插？）")
    target = d / filename
    if target.exists() and not overwrite:
        raise LinkError(f"{target} 已经有了；确认要覆盖加 --overwrite")
    tmp = d / (filename + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return {"bytes": len(data), "path": str(target)}


def fetch_share(folder: str, filename: str) -> bytes:
    p = Path(folder) / filename
    if not p.is_file():
        raise LinkError(f"{p} 不存在")
    return p.read_bytes()


# ---------------------------------------------------------------- 命令行
def _release(path: str) -> dict:
    rel = json.loads(Path(path).read_text(encoding="utf-8"))
    rel = rel.get("release", rel) if isinstance(rel, dict) else rel
    if not isinstance(rel, dict) or not {"controller", "text", "sha256"} <= rel.keys():
        raise dnc.DncError(f"{path} 不是放行的程序（要有 controller、text、sha256）")
    return rel


def _method(a) -> tuple[str, str]:
    given = [(m, v) for m, v in (("serial", a.serial), ("ftp", a.ftp), ("share", a.share)) if v]
    if len(given) != 1:
        raise dnc.DncError("--serial、--ftp、--share 三选一")
    return given[0]


def _now():
    return _dt.datetime.now(_dt.UTC).astimezone().isoformat(timespec="seconds")


def _log(a, rec):
    if a.log:
        with open(a.log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _receive(a, rel, prep, method, target):
    if method == "serial":
        with open_serial(target, baud=a.baud, fmt=a.format, rtscts=a.rtscts) as link:
            print("请在机床上按“输出 / 穿孔”……", file=sys.stderr)
            raw = receive_serial(link, family=prep["family"], idle_s=a.idle)
    elif method == "ftp":
        raw = fetch_ftp(target, prep["filename"], remote_dir=a.remote_dir, port=a.port, user=a.user,
                        password=os.environ.get(a.password_env, ""))
    else:
        raw = fetch_share(target, prep["filename"])
    return dnc.verify(rel, dnc.parse_received(raw, prep["family"]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="dnc_link", description="问渠CAM DNC 传输（ADR-0254）")
    ap.add_argument("action", choices=["send", "receive"])
    ap.add_argument("--release", required=True, help="放行的程序 JSON（结果里 programs[i].release）")
    ap.add_argument("--name", help="程序名 / 文件名（西门子、大隈、NUM、发格可指定）")
    ap.add_argument("--serial"), ap.add_argument("--ftp"), ap.add_argument("--share")
    ap.add_argument("--baud", type=int), ap.add_argument("--format", help="7E2、8N1 等，照机床参数")
    ap.add_argument("--xonxoff", action="store_true", help="机床用 DC1 / DC3 流控")
    ap.add_argument("--rtscts", action="store_true")
    ap.add_argument("--drip", action="store_true", help="边传边加工（DNC 运行），要 --xonxoff")
    ap.add_argument("--wait-start", action="store_true", help="等机床先发 DC1 再开始送")
    ap.add_argument("--eob", default="LF", choices=["LF", "CRLF"])
    ap.add_argument("--leader", type=int, default=0, help="前后各加几个空字符（纸带前导）")
    ap.add_argument("--memory-bytes", type=int, help="机床程序内存（字节），写了就查")
    ap.add_argument("--remote-dir", default=""), ap.add_argument("--port", type=int, default=21)
    ap.add_argument("--user", default=""), ap.add_argument("--password-env", default="WQ_DNC_FTP_PASSWORD")
    ap.add_argument("--overwrite", action="store_true"), ap.add_argument("--idle", type=float, default=10.0)
    ap.add_argument("--verify", action="store_true", help="送完从机床读回核对")
    ap.add_argument("--log", help="台账文件（JSON Lines，追加）")
    a = ap.parse_args(argv)
    try:
        rel = _release(a.release)
        method, target = _method(a)
        bits = None
        if method == "serial":
            if not a.baud or not a.format:
                raise dnc.DncError("串口要写 --baud 和 --format（照机床参数，不设缺省）")
            if a.drip and not a.xonxoff:
                raise dnc.DncError("边传边加工要 --xonxoff（机床用 DC1 / DC3 控制快慢）")
            bits = parse_format(a.format)[0]
        prep = dnc.prepare(rel, method=method, name=a.name, data_bits=bits, memory_bytes=a.memory_bytes)
        for c in prep["checks"]:
            print(f"[{c['level']}] {c['text']}", file=sys.stderr)
        if a.action == "receive":
            res = _receive(a, rel, prep, method, target)
            _log(a, dnc.record(prep, target=target, when=_now(), result=res) | {"action": "receive"})
            print(json.dumps(res, ensure_ascii=False, indent=1))
            return 0 if res["same"] else 3
        if not prep["ok"]:
            print("有错误，没送。", file=sys.stderr)
            return 2
        if method == "serial":
            data = dnc.serial_bytes(prep["text"], eob=a.eob, leader_nul=a.leader)
            with open_serial(target, baud=a.baud, fmt=a.format, rtscts=a.rtscts) as link:
                sent = send_serial(link, data, drip=a.drip or a.xonxoff, wait_start=a.wait_start)
        elif method == "ftp":
            sent = send_ftp(target, prep["text"].encode("utf-8"), prep["filename"], remote_dir=a.remote_dir, port=a.port,
                            user=a.user, password=os.environ.get(a.password_env, ""))
        else:
            sent = send_share(target, prep["text"].encode("utf-8"), prep["filename"], overwrite=a.overwrite)
        res = _receive(a, rel, prep, method, target) if a.verify else None
        _log(a, dnc.record(prep, target=target, when=_now(), result=res) | {"action": "send", "sent": sent})
        print(json.dumps({"filename": prep["filename"], **sent, "verify": res}, ensure_ascii=False, indent=1))
        return 0 if res is None or res["same"] else 3
    except (dnc.DncError, LinkError, OSError, ftplib.Error) as e:
        print(f"失败：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

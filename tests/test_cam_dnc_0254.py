"""ADR-0254：DNC 传输——按数控系统准备文件、送前检查、XON / XOFF、读回按 SHA-256 核对；串口、FTP 用假对象，不联网。"""

from __future__ import annotations

import functools
import json
from typing import ClassVar

import pytest

from analysis import cam
from analysis.cam import dnc, postproc
from freecad_addon.core import dnc_link as DL
from tests.test_cam_postproc import LT, ML


@functools.cache
def _rel(ctl):
    s = LT if ctl == "gsk" else ML
    r = cam.run({**s, "post": ctl})
    assert r["status"] == "ok", r["messages"]
    rel = r["data"]["programs"][0]["release"]
    assert rel, ctl
    return rel


ALL = ["fanuc", "haas-mill", "mazak-smooth-mill", "siemens", "heidenhain", "okuma-osp-mill", "num-flexium", "fagor-8065", "hnc", "gsk"]


@pytest.mark.parametrize("ctl", ALL)
def test_released_programs_pass_and_round_trip(ctl):
    """每家后处理放行的程序：网络 / U 盘送前没有错误；原样读回核对一致"""
    rel = _rel(ctl)
    p = dnc.prepare(rel, method="share")
    assert p["ok"], p["checks"]
    v = dnc.verify(rel, dnc.parse_received(p["text"].encode("utf-8"), p["family"]))
    assert v["same"], v


def test_filenames_follow_controller_rules():
    assert dnc.prepare(_rel("fanuc"), method="share")["filename"] == "O5001.NC"
    assert dnc.prepare(_rel("haas-mill"), method="share")["filename"] == "O05001.NC"
    assert dnc.prepare(_rel("siemens"), method="share")["filename"] == "WQ5001.MPF"
    assert dnc.prepare(_rel("heidenhain"), method="share")["filename"] == "5001.H"
    assert dnc.prepare(_rel("okuma-osp-mill"), method="share")["filename"] == "O5001.MIN"
    p = dnc.prepare(_rel("num-flexium"), method="share")
    assert p["filename"] == "5001.NC" and p["generic_filename"]


def test_siemens_name_rules_and_tape_header():
    rel = _rel("siemens")
    for bad in ("5001", "W1", "AB-1", "A" * 25):
        p = dnc.prepare(rel, method="share", name=bad)
        assert not p["ok"] and any("西门子程序名" in c["text"] for c in p["checks"]), bad
    assert dnc.prepare(rel, method="share", name="A" * 24)["ok"]
    p = dnc.prepare(rel, method="serial", name="SHAFT_01", data_bits=8)
    assert p["text"].startswith("%_N_SHAFT_01_MPF\n;$PATH=/_N_MPF_DIR\n")
    assert dnc.verify(rel, dnc.parse_received(p["text"].encode("utf-8"), "siemens"))["same"]


def test_chinese_comments_block_7bit_serial():
    rel = _rel("siemens")                                      # 西门子后处理出中文注释
    p = dnc.prepare(rel, method="serial", data_bits=7)
    assert not p["ok"] and any("7 位数据" in c["text"] for c in p["checks"])
    assert dnc.prepare(rel, method="share")["ok"]
    assert dnc.prepare(_rel("fanuc"), method="serial", data_bits=7)["ok"]   # FANUC 后处理只出 ASCII


def test_tampered_or_malformed_program_is_refused():
    rel = _rel("fanuc")
    bad = {**rel, "text": rel["text"].replace("M30", "M00")}
    p = dnc.prepare(bad, method="share")
    assert not p["ok"] and any("SHA-256 不符" in c["text"] for c in p["checks"])
    t = rel["text"].rstrip("\n").rsplit("\n", 1)[0] + "\n"     # 去掉最后的 %
    p = dnc.prepare({**rel, "text": t, "sha256": postproc.program_sha256(t)}, method="share")
    assert any("% 开头、% 结尾" in c["text"] for c in p["checks"])
    p = dnc.prepare({**rel, "number": 77}, method="share")
    assert any("放行记录是 77" in c["text"] for c in p["checks"])
    h = _rel("heidenhain")
    t = h["text"].replace("END PGM 5001", "END PGM 5002")
    p = dnc.prepare({**h, "text": t, "sha256": postproc.program_sha256(t)}, method="share")
    assert any("名字不同" in c["text"] for c in p["checks"])
    assert not dnc.prepare(h, method="share", name="OTHER")["ok"]


def test_memory_limit_and_setup_errors():
    rel = _rel("fanuc")
    p = dnc.prepare(rel, method="share", memory_bytes=100)
    assert any("边传边加工" in c["text"] for c in p["checks"]) and not p["ok"]
    with pytest.raises(dnc.DncError):
        dnc.prepare(rel, method="serial")                     # 串口不写数据位
    with pytest.raises(dnc.DncError):
        dnc.prepare(rel, method="usb")
    with pytest.raises(dnc.DncError):
        DL.parse_format("9600")
    assert DL.parse_format("7e2") == (7, "E", 2.0) and DL.parse_format("8N1.5") == (8, "N", 1.5)


def test_serial_bytes_eob_and_leader():
    b = dnc.serial_bytes("%\nO1\nM30\n%\n", eob="CRLF", leader_nul=3)
    assert b == b"\x00" * 3 + b"%\r\nO1\r\nM30\r\n%\r\n" + b"\x00" * 3
    assert dnc.serial_bytes("%\nO1\n%", eob="LF") == b"%\nO1\n%\n"


def test_parse_received_strips_noise():
    raw = b"\x00\x00\x12junk\r\n%\r\nO5001\r\nM30\r\n%\r\n\x14\x00"
    assert dnc.parse_received(raw, "fanuc") == "%\nO5001\nM30\n%\n"


class FakePort:
    """假串口：机床在收到 n 字节后发 DC3，过一会儿发 DC1"""

    def __init__(self, xoff_at=None, xon_after=0.5, never_xon=False):
        self.out, self.inbox, self.clock_t = bytearray(), bytearray(), 0.0
        self.xoff_at, self.xon_after, self.never_xon, self.xoff_t = xoff_at, xon_after, never_xon, None

    def clock(self):
        return self.clock_t

    def sleep(self, s):
        self.clock_t += s
        if self.xoff_t is not None and not self.never_xon and self.clock_t - self.xoff_t >= self.xon_after:
            self.inbox += dnc.DC1
            self.xoff_t = None

    @property
    def in_waiting(self):
        return len(self.inbox)

    def read(self, n):
        got, self.inbox[:] = bytes(self.inbox[:n]), self.inbox[n:]
        return got

    def write(self, b):
        self.out += b
        if self.xoff_at is not None and len(self.out) >= self.xoff_at:
            self.inbox += dnc.DC3
            self.xoff_t, self.xoff_at = self.clock_t, None


def test_drip_feed_obeys_xon_xoff():
    data = bytes(range(32, 127)) * 20
    port = FakePort(xoff_at=640)
    r = DL.send_serial(port, data, drip=True, chunk=64, clock=port.clock, sleep=port.sleep)
    assert bytes(port.out) == data and r["pauses"] == 1 and r["seconds"] >= 0.5


def test_drip_feed_stall_is_reported():
    port = FakePort(xoff_at=128, never_xon=True)
    with pytest.raises(DL.LinkError, match="传输中断"):
        DL.send_serial(port, b"x" * 1000, drip=True, chunk=64, stall_s=2.0, clock=port.clock, sleep=port.sleep)
    assert 128 <= len(port.out) < 1000


def test_drip_wait_start():
    f = dnc.DripFeed(b"abc", wait_start=True, clock=lambda: 0.0)
    assert f.next_chunk() == b""
    f.on_receive(dnc.DC1)
    assert f.next_chunk() == b"abc" and f.done


def test_receive_serial_stops_at_second_percent():
    port = FakePort()
    port.inbox += b"\x00\x00%\nO5001\nM30\n%\nEXTRA"
    raw = DL.receive_serial(port, family="fanuc", clock=port.clock, sleep=port.sleep)
    assert dnc.parse_received(raw, "fanuc") == "%\nO5001\nM30\n%\n"
    with pytest.raises(DL.LinkError, match="没送任何东西"):
        DL.receive_serial(FakePort(), family="fanuc", idle_s=1.0, clock=port.clock, sleep=port.sleep)


class FakeFTP:
    files: ClassVar[dict] = {}

    def connect(self, host, port, timeout):
        self.host = host

    def login(self, user, pw):
        self.user = user

    def cwd(self, d):
        self.d = d

    def storbinary(self, cmd, fp):
        FakeFTP.files[(self.d, cmd.split(" ", 1)[1])] = fp.read()

    def retrbinary(self, cmd, cb):
        cb(FakeFTP.files[(self.d, cmd.split(" ", 1)[1])])

    def quit(self):
        pass


def test_ftp_round_trip_and_tamper_detected():
    rel = _rel("fanuc")
    p = dnc.prepare(rel, method="ftp")
    DL.send_ftp("cnc1", p["text"].encode(), p["filename"], remote_dir="/PRG", factory=FakeFTP)
    raw = DL.fetch_ftp("cnc1", p["filename"], remote_dir="/PRG", factory=FakeFTP)
    assert dnc.verify(rel, dnc.parse_received(raw, "fanuc"))["same"]
    FakeFTP.files[("/PRG", p["filename"])] = raw.replace(b"M30", b"M02")
    v = dnc.verify(rel, dnc.parse_received(DL.fetch_ftp("cnc1", p["filename"], remote_dir="/PRG", factory=FakeFTP), "fanuc"))
    assert not v["same"] and v["sent"] == "M30" and v["got"] == "M02" and v["line"] > 1


def test_cli_share_send_verify_and_log(tmp_path):
    rel = _rel("heidenhain")
    rp = tmp_path / "rel.json"
    rp.write_text(json.dumps({"release": rel}, ensure_ascii=False), encoding="utf-8")
    share, log = tmp_path / "tnc", tmp_path / "dnc.jsonl"
    share.mkdir()
    assert DL.main(["send", "--release", str(rp), "--share", str(share), "--verify", "--log", str(log)]) == 0
    assert (share / "5001.H").read_text(encoding="utf-8") == postproc.canonical_text(rel["text"])
    assert DL.main(["send", "--release", str(rp), "--share", str(share)]) == 1          # 已有，不覆盖
    (share / "5001.H").write_text("BEGIN PGM 5001 MM\nEND PGM 5001 MM\n", encoding="utf-8")
    assert DL.main(["receive", "--release", str(rp), "--share", str(share), "--log", str(log)]) == 3
    recs = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert recs[0]["format"] == "dnc/1" and recs[0]["verify"]["same"] and recs[0]["sha256"] == rel["sha256"]
    assert recs[1]["action"] == "receive" and not recs[1]["verify"]["same"]


def test_cli_refuses_bad_setup(tmp_path, capsys):
    rel = _rel("siemens")
    rp = tmp_path / "rel.json"
    rp.write_text(json.dumps(rel, ensure_ascii=False), encoding="utf-8")
    assert DL.main(["send", "--release", str(rp), "--serial", "/dev/null"]) == 1             # 没写波特率、格式
    assert DL.main(["send", "--release", str(rp), "--share", str(tmp_path), "--ftp", "x"]) == 1
    assert DL.main(["send", "--release", str(rp), "--serial", "/dev/null", "--baud", "9600", "--format", "7E2"]) == 2
    assert "7 位数据" in capsys.readouterr().err

"""动画导出（问渠 CAD 0.7.4，对标 Adams 3.11；ADR-0175）：挑帧、挑编码器、编码"""

import shutil
import subprocess

import pytest

from freecad_addon.core import mbd_video as MV


def test_frame_plan_follows_speed_and_ends_on_last_frame():
    times = [i * 0.001 for i in range(101)]                      # 0–0.1 s，1 ms 一帧
    plan = MV.frame_plan(times, fps=30, speed=0.1)               # 视频 1 s → 31 帧
    assert len(plan) == 31 and plan[0] == 0 and plan[-1] == 100
    assert plan == sorted(plan)
    assert plan[15] == 50                                         # 视频 0.5 s 时是仿真 0.05 s
    assert MV.frame_plan(times, fps=30, speed=1.0) == [0, 33, 67, 100]
    with pytest.raises(ValueError, match="大于 0"):
        MV.frame_plan(times, 0, 1)


def test_encoder_preference():
    assert MV.pick_encoder({"mpeg4", "libx264", "h264_mf"}) == "libx264"
    assert MV.pick_encoder({"mpeg4", "h264_mf"}) == "h264_mf"   # 安装包的 LGPL 版 ffmpeg 在 Windows 上
    assert MV.pick_encoder({"mpeg4"}) == "mpeg4"
    assert MV.pick_encoder(set()) is None
    cmd = MV.command("ffmpeg", "/tmp/f", 30, "/tmp/o.mp4", "mpeg4")
    assert cmd[cmd.index("-c:v") + 1] == "mpeg4" and "-q:v" in cmd and cmd[-1] == "/tmp/o.mp4"
    assert "pad=ceil(iw/2)*2:ceil(ih/2)*2" in cmd                # 奇数宽高补成偶数（H.264 要求）


def test_find_ffmpeg_env_override(tmp_path, monkeypatch):
    fake = tmp_path / "ffmpeg"
    fake.write_text("")
    monkeypatch.setenv("FAP_FFMPEG", str(fake))
    assert MV.find_ffmpeg() == str(fake)


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="本机没有 ffmpeg")
@pytest.mark.parametrize("enc", ["mpeg4", "libx264"])
def test_encode_real_frames(tmp_path, enc):
    ff = shutil.which("ffmpeg")
    if enc not in MV.encoders(ff):
        pytest.skip(f"这个 ffmpeg 没有 {enc}")
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=321x241:rate=10", "-frames:v", "12",
                    str(tmp_path / "f_%05d.png")], check=True)
    out = tmp_path / "o.mp4"
    MV.encode(ff, tmp_path, 30, out, enc)
    n = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames,width",
                        "-of", "csv=p=0", str(out)], capture_output=True, text=True, check=True).stdout.strip()
    assert n.split(",") == ["322", "12"]                          # 宽补成偶数、帧数不变


def test_encode_falls_back_when_an_encoder_fails(monkeypatch, tmp_path):
    """列表里有、但这台机器上用不了的编码器（Windows Server 上的 h264_mf）：自动换下一个"""
    tried = []

    def fake(ff, d, fps, out, enc):
        tried.append(enc)
        if enc != "mpeg4":
            raise RuntimeError(f"{enc} 不能用")

    monkeypatch.setattr(MV, "encode", fake)
    assert MV.encode_any("ffmpeg", tmp_path, 30, tmp_path / "o.mp4", {"h264_mf", "mpeg4"}) == "mpeg4"
    assert tried == ["h264_mf", "mpeg4"]
    with pytest.raises(RuntimeError, match="不能用"):
        MV.encode_any("ffmpeg", tmp_path, 30, tmp_path / "o.mp4", {"h264_mf"})


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="本机没有 ffmpeg")
def test_self_test_encodes_a_real_clip(tmp_path):
    enc = MV.self_test(shutil.which("ffmpeg"), tmp_path)
    assert enc in MV.ENCODERS and (tmp_path / "selftest.mp4").stat().st_size > 1000

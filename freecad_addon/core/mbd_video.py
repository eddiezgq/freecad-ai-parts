"""动画导出成视频（问渠 CAD 0.7.4，对标 Adams 3.11 导出动画；ADR-0175）。

不依赖 FreeCAD：挑帧、找 ffmpeg、挑编码器、拼命令。截图在面板里做（FreeCAD 视图 saveImage）。
- ffmpeg 找的顺序：环境变量 FAP_FFMPEG → 安装包带的（third_party/ffmpeg/bin）→ PATH 里的；都没有就只能导出 PNG 图片序列；
- 编码器顺序：libx264（用户自己装的 GPL 版 ffmpeg 才有）→ h264_mf（Windows 自带的 Media Foundation H.264）
  → libopenh264 → mpeg4（ffmpeg 自带，LGPL，什么播放器都能放的 MPEG-4 Part 2，质量参数给高）。
  安装包带的是 LGPL 版 ffmpeg（单独进程调用、不链接），没有 libx264。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENCODERS = ("libx264", "h264_mf", "libopenh264", "mpeg4")


def find_ffmpeg() -> str | None:
    env = os.environ.get("FAP_FFMPEG")
    if env and Path(env).is_file():
        return env
    exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    for d in (ROOT / "third_party" / "ffmpeg" / "bin", ROOT / "third_party" / "ffmpeg"):
        if (d / exe).is_file():
            return str(d / exe)
    return shutil.which("ffmpeg")


def encoders(ffmpeg: str) -> set[str]:
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30, check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    have = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            have.add(parts[1])
    return have


def pick_encoder(available: set[str]) -> str | None:
    return next((e for e in ENCODERS if e in available), None)


def frame_plan(times, fps: float, speed: float) -> list[int]:
    """视频每一帧对应结果的哪一帧：视频 1 s 走仿真 speed s；取时间最近的结果帧（末帧一定在）"""
    if not times:
        return []
    if fps <= 0 or speed <= 0:
        raise ValueError("帧率和速度要大于 0")
    t0, t1 = float(times[0]), float(times[-1])
    n = max(1, round((t1 - t0) / speed * fps) + 1)
    out, j = [], 0
    for i in range(n):
        target = t0 + i * speed / fps
        while j + 1 < len(times) and abs(times[j + 1] - target) <= abs(times[j] - target):
            j += 1
        out.append(j)
    if out[-1] != len(times) - 1:
        out.append(len(times) - 1)
    return out


def command(ffmpeg, frames_dir, fps, out_path, encoder) -> list[str]:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-framerate", f"{fps:g}",
           "-i", str(Path(frames_dir) / "f_%05d.png"), "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", encoder]
    if encoder == "libx264":
        cmd += ["-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    elif encoder == "h264_mf":
        cmd += ["-b:v", "12M", "-pix_fmt", "nv12"]
    elif encoder == "libopenh264":
        cmd += ["-b:v", "12M", "-pix_fmt", "yuv420p"]
    else:                                                 # mpeg4：q 2 接近无损
        cmd += ["-q:v", "2", "-pix_fmt", "yuv420p"]
    return [*cmd, str(out_path)]


def encode(ffmpeg, frames_dir, fps, out_path, encoder):
    r = subprocess.run(command(ffmpeg, frames_dir, fps, out_path, encoder), capture_output=True, text=True, timeout=3600, check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not Path(out_path).is_file():
        raise RuntimeError(f"ffmpeg 编码失败：{(r.stderr or '').strip()[-500:]}")


def encode_any(ffmpeg, frames_dir, fps, out_path, available) -> str:
    """按 ENCODERS 的顺序试：列表里有、但这台机器上用不了的（例如 Windows Server 没有 Media Foundation 的 H.264），
    换下一个；返回实际用的编码器。全失败就报最后一个的错"""
    last = None
    for enc in [e for e in ENCODERS if e in available]:
        try:
            encode(ffmpeg, frames_dir, fps, out_path, enc)
            return enc
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            last = exc
    raise RuntimeError(str(last) if last else "ffmpeg 没有可用的编码器")


def self_test(ffmpeg, work_dir) -> str:
    """冒烟检查：ffmpeg 自己生成 12 帧测试图，编成 MP4，返回实际用的编码器（安装包打包时在 Windows 上跑）"""
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=321x241:rate=10",
                    "-frames:v", "12", str(work / "f_%05d.png")], check=True, timeout=120,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return encode_any(ffmpeg, work, 30, work / "selftest.mp4", encoders(ffmpeg))

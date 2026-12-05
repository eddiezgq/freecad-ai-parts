# ADR-0175：动画导出成视频——安装包带 LGPL 版 ffmpeg，单独进程调用

- 状态：已接受（问渠 CAD 0.7.4 细则第 6 步；Eddie 2026-12-04 10:38“开工”确认的细则里写明“安装包带 ffmpeg 可执行文件（LGPL 编译版，单独进程调用、不链接，写 ADR 记许可证边界）”）
- 日期：2026-12-04

## 背景

对标 Adams 3.11：Adams 的后处理能把动画导出成 AVI / MP4。问渠多体动力学的动画是 FreeCAD 三维视图里的零件在动，要导出视频就得逐帧截图再编码。
FreeCAD 自己不带视频编码器；Qt 也没有。Python 包里能编码 H.264 的（PyAV、imageio-ffmpeg、opencv）都要再带一份 ffmpeg 或编解码库，许可证各不相同。

问渠的仓库和安装包是公开、可再分发的。ffmpeg 本身大部分是 LGPL 2.1；带上 libx264 / libx265 等组件的编译版是 GPL。

## 决策

1. **截图在问渠里做，编码交给 ffmpeg 可执行文件**：按帧率和播放速度挑帧（`freecad_addon/core/mbd_video.frame_plan`），
   逐帧调 FreeCAD 视图的 `saveImage` 存 PNG，然后用 `subprocess` 调 ffmpeg 编成 MP4。ffmpeg 是单独的进程，不链接进问渠的任何代码。
2. **找 ffmpeg 的顺序**：环境变量 `FAP_FFMPEG` → 安装包带的 `lib/third_party/ffmpeg/bin/ffmpeg(.exe)` → PATH。都没有时仍可导出 PNG 图片序列，状态栏说明原因。
3. **安装包带的版本**：[BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) 的 **LGPL 静态版** `ffmpeg-n8.1-latest-win64-lgpl-8.1.zip`。
   打包时核对同一发布里的 `checksums.sha256`，把确切文件名、SHA-256、发布名写进 `third_party/ffmpeg/SOURCE.txt`，连同 ffmpeg 的 `LICENSE.txt` 一起装；
   `NOTICES.txt` 写明许可证和源码地址。不修改 ffmpeg。问渠多体动力学版、完整版带；有限元版、CAM 版用不到，不带。
4. **编码器按顺序挑可用的**：`libx264`（只有用户自己装的 GPL 版 ffmpeg 才有）→ `h264_mf`（Windows 自带的 Media Foundation H.264 编码器）
   → `libopenh264` → `mpeg4`（ffmpeg 自带，LGPL，MPEG-4 Part 2，`-q:v 2` 接近无损）。实际用哪个写进状态栏。
   奇数宽高自动补成偶数（H.264 要求）。

## 理由

- LGPL 的 ffmpeg 作为单独程序调用、原样再分发并附许可证和源码地址，符合 LGPL；问渠自己的代码许可证不受影响。GPL 编译版（带 libx264）不带。
- 不带任何 ffmpeg、只出图片序列：用户还得自己找软件拼视频，不是 Adams 那样“导出动画”一步到位。
- 用 Python 包（imageio-ffmpeg、PyAV）：同样是带一份 ffmpeg，许可证和组件更不透明；直接带可执行文件，许可证边界最清楚。
- H.264 的专利许可：`h264_mf` 用的是 Windows 自带的编码器（随 Windows 授权）；`mpeg4` 兜底什么播放器都能放。
- 发布用的是 BtbN 的“latest”自动构建，文件名固定、内容会更新；每次打包核对校验和并记下确切的 SHA-256，可以追溯。

## 影响

- `installer/windows/build.ps1`：问渠多体动力学、完整版打包时下载并核对 ffmpeg，冒烟检查确认装好的问渠找得到它、有可用的编码器（打印用的是哪个）。
- 安装包大约多 30–40 MB（静态 ffmpeg.exe）。
- 问渠 CAD（wenquest-cad 仓库，FreeCAD 1.1.4）的安装包和 `ai-wqcad.ps1` 本机升级也要带上同一份 ffmpeg——写进双方 STATUS.md 的跨仓库需求，在那边做。
- 国内分发（阿里云）同样带这一份，等 Eddie 说“上线”时一起处理。
- 不改 schema、不动求解器。

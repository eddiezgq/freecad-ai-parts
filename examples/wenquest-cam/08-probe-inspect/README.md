# 例子 08：测头在机检测：铣完孔和型腔，测孔径、孔位 / Example 08: Probing: mill a bore and a pocket, then inspect the bore on the machine

零件 `probe-block.step`，设好的作业 `probe-block.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `probe-block.step`, ready-made job `probe-block.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建铣削作业：选零件“ProbeBlock”。
   New milling job: select the part “ProbeBlock”.
2. 新建工序 → 铣型腔，再新建工序 → 螺旋铣孔（Ø20 平底孔归孔加工，型腔工序不铣它）。
   New operation → Pocket, then New operation → Helical milling (the Ø20 flat-bottom bore counts as a hole, not a pocket).
3. 在视图里点孔的圆柱面 → 新建工序 → 测头测量：自动认出“孔 Ø20”；工序窗口“测头”页，测完做什么选“只测量”、尺寸公差填 0.05（要用测量结果改零点就选“改工件零点”）。
   Click the bore’s cylinder face in the view → New operation → Probing: recognised as “bore Ø20”; on the “Probing” page choose “measure only”, tolerance 0.05 (choose “set work offset” to use the result as G54).
4. 计算并检查：测针碰料会报错；确认后出程序——FANUC 写雷尼绍宏 G65 P9814，西门子写 CYCLE977。
   Calculate and check: the stylus touching material is an error; after confirming, FANUC gets Renishaw G65 P9814, Siemens CYCLE977.

## 结果 / Results

- 加工时间 / machining time: 84 s
- 正式程序 / released programs: `测头在机检测（示例）_O6001_fanuc_ec8b81af.nc`, `测头在机检测（示例）_O6001_siemens_91ec9116.nc`

## 限制 / Limits

- 机床要装测头与宏程序 / 测量循环，测头已标定。海德汉只测量（TCH PROBE 421 等）参数还没按手册核对，暂不出；改成“改工件零点”时海德汉写 TCH PROBE 412。
  The machine needs a probe and the macros / measuring cycles, with the probe calibrated. HEIDENHAIN measure-only (TCH PROBE 421 etc.) is not yet checked against the manual and is not written; with “set work offset” HEIDENHAIN gets TCH PROBE 412.


# 例子 11：铣螺纹：螺旋铣底孔、铣 M20 螺纹 / Example 11: Thread milling: helical-mill the bores, mill an M20 thread

零件 `thread-block.step`，设好的作业 `thread-block.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `thread-block.step`, ready-made job `thread-block.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建铣削作业：选零件“ThreadBlock”。
   New milling job: select the part “ThreadBlock”.
2. 新建工序 → 螺旋铣孔（两次：Ø16、Ø17.5）。
   New operation → Helical hole milling (twice: Ø16, Ø17.5).
3. Ø17.5 通孔推测是 M20 螺纹底孔：新建工序 → 铣螺纹（单齿螺纹铣刀，任意螺距）。
   The Ø17.5 through hole is guessed to be an M20 tap drill: New operation → Thread milling (single-tooth thread mill, any pitch).
4. 计算并检查、确认、出 FANUC、西门子程序。
   Calculate and check, confirm, write FANUC and Siemens programs.

## 结果 / Results

- 加工时间 / machining time: 209 s
- 正式程序 / released programs: `铣螺纹（示例）_O6001_fanuc_d4c03767.nc`, `铣螺纹（示例）_O6001_siemens_22963120.nc`


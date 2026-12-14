# 例子 07：铭牌：沿线刻字、V 刻 / Example 07: Nameplate: trace engraving and V-carving

零件 `nameplate.step`，设好的作业 `nameplate.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `nameplate.step`, ready-made job `nameplate.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建铣削作业：选零件“Nameplate”。
   New milling job: select the part “Nameplate”.
2. 新建工序 → 刻字 / 刻线：不选边，弹框里填“WENQUEST”；工序窗口“刻字”页：字高 8、刻深 0.2、沿线刻、位置 X6 Y24。
   New operation → Engrave: with no edge selected, type “WENQUEST”; on the “Engrave” page: height 8, depth 0.2, trace, position X6 Y24.
3. 再加一道刻字：“CAM 2026”，字高 10，方式改 V 刻，最大刻深 1（V 形刀走中轴线，笔画越宽刻得越深）。
   Add another engraving: “CAM 2026”, height 10, mode V-carve, maximum depth 1 (the V bit follows the medial axis, deeper where strokes are wider).
4. 计算并检查：刻进零件模型的部分按刻字处理，不算过切；确认后出 FANUC、西门子程序。
   Calculate and check: cuts into the part model by engraving are not overcuts; confirm and write FANUC and Siemens programs.

## 结果 / Results

- 加工时间 / machining time: 431 s
- 正式程序 / released programs: `铭牌（示例）_O6001_fanuc_791044ca.nc`, `铭牌（示例）_O6001_siemens_8e658c70.nc`


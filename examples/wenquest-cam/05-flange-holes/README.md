# 例子 05：法兰盘：钻孔、攻丝、锪孔口、螺旋铣孔 / Example 05: Flange: drilling, tapping, countersinking, helical hole milling

零件 `flange.step`，设好的作业 `flange.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `flange.step`, ready-made job `flange.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建铣削作业：选零件“Flange”，机床“示例立式加工中心”，后处理 FANUC。
   New milling job: select the part “Flange”, machine “Example VMC”, post FANUC.
2. 作业右键“起草”：规则按孔特征定出钻 Ø8.5、锪孔口 Ø15×90°、螺旋铣 Ø11（刀具库里没有 Ø11 钻头，用 Ø10 立铣刀螺旋铣）。
   Right-click the job, “Draft”: the rules pick drilling Ø8.5, countersink Ø15×90°, helical milling Ø11 (no Ø11 drill in the library, so a Ø10 end mill mills it).
3. Ø8.5 盲孔推测是 M10 螺纹底孔（模型上一般不画螺纹）：确认后“新建工序 → 攻丝”。
   The Ø8.5 blind holes are guessed to be M10 tap drills (threads are usually not modelled): after confirming, “New operation → Tapping”.
4. “计算并检查”：切削仿真、整机仿真、三维比对都通过；逐道确认工序，未知项逐条确认后出正式程序。
   “Calculate and check”: cutting simulation, machine simulation and 3D comparison pass; confirm each operation and each unknown item, then the released program is written.
5. 后处理改成西门子再算一遍：攻丝写 G331 / G332，钻孔写 CYCLE81。
   Switch the post to Siemens and calculate again: tapping becomes G331 / G332, drilling CYCLE81.

## 结果 / Results

- 加工时间 / machining time: 69 s
- 正式程序 / released programs: `法兰盘（示例）_O6001_fanuc_0c64aae5.nc`, `法兰盘（示例）_O6001_siemens_2e19554a.nc`

## 限制 / Limits

- 中心 Ø30 孔示例里当作车床上已做好（刀具库里没有能螺旋铣它的刀）。
  The Ø30 centre hole is treated as done on the lathe (no tool in the library can helix-mill it).


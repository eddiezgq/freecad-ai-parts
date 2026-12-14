# 例子 06：模具型腔：三维开粗、等残高精加工、清根 / Example 06: Mould cavity: 3D roughing, scallop finishing, pencil cleanup

零件 `mold-cavity.step`，设好的作业 `mold-cavity.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `mold-cavity.step`, ready-made job `mold-cavity.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建铣削作业：选零件“MoldCavity”（腔底是起伏曲面）。
   New milling job: select the part “MoldCavity” (a curved cavity floor).
2. 新建工序 → 三维开粗：平底刀分层开粗，留余量。
   New operation → 3D roughing: layered roughing with a flat end mill, leaving stock.
3. 新建工序 → 等残高精加工：球头刀，残留高 0.005，相邻两圈沿曲面等距；刀路按公差抽稀（ADR-0247）。
   New operation → Scallop finishing: ball end mill, cusp 0.005, rings equidistant along the surface; the toolpath is thinned within tolerance (ADR-0247).
4. 新建工序 → 清根：小球头刀清腔底与侧壁的交线。
   New operation → Pencil: a small ball cleans the floor–wall junction.
5. 计算并检查、确认、出 FANUC 与海德汉程序。
   Calculate and check, confirm, write FANUC and HEIDENHAIN programs.

## 结果 / Results

- 加工时间 / machining time: 6369 s
- 正式程序 / released programs: `模具型腔（示例）_O6001_fanuc_0b769789.nc`, `模具型腔（示例）_O6001_heidenhain_98793895.nc`


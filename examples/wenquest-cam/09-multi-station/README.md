# 例子 09：多工位：一排 4 个工位 / Example 09: Multiple stations: four vises in a row

零件 `small-block.step`，设好的作业 `small-block.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `small-block.step`, ready-made job `small-block.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建铣削作业：选零件“SmallBlock”。
   New milling job: select the part “SmallBlock”.
2. 作业设置：工位数 4、相邻工位零点间距“70, 0”、按刀具排序。
   Job settings: 4 stations, station pitch “70, 0”, order by tool.
3. 新建工序 → 铣型腔、钻孔。
   New operations → Pocket, Drilling.
4. 计算并检查：每个工位一个工件坐标 G54–G57，一把刀干完所有工位再换刀；确认后出程序。
   Calculate and check: one work offset per station (G54–G57), each tool finishes all stations before the next tool; confirm and write programs.

## 结果 / Results

- 加工时间 / machining time: 91 s
- 正式程序 / released programs: `多工位小块（示例）_O6001_fanuc_33840995.nc`, `多工位小块（示例）_O6001_siemens_a10e20c7.nc`


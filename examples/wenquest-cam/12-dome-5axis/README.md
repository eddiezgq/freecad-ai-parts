# 例子 12：五轴半球顶：曲面精加工、刀轴控制 / Example 12: 5-axis dome: surface finishing with tool axis control

零件 `dome.step`，设好的作业 `dome.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `dome.step`, ready-made job `dome.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建铣削作业：选零件“Dome”，机床“示例摇篮式五轴加工中心 AC”，后处理西门子。
   New milling job: select the part “Dome”, machine “Example trunnion 5-axis AC”, post Siemens.
2. 在视图里点球面 → 五轴工序 → 五轴曲面精加工（球头刀）。
   Click the sphere face → 5-axis operation → 5-axis surface finishing (ball end mill).
3. 工序窗口“刀轴”页：刀轴方式“背离点”，参考 [0, 0, -40]（球心），刀轴与 +Z 夹角上限 30°；应用。
   “Tool axis” page: mode “away from point”, reference [0, 0, -40] (the sphere centre), maximum angle from +Z 30°; apply.
4. 计算并检查：五轴整机仿真；确认后出西门子 TRAORI、FANUC G43.4 程序。
   Calculate and check: 5-axis machine simulation; after confirming, Siemens TRAORI and FANUC G43.4 programs.

## 结果 / Results

- 加工时间 / machining time: 266 s
- 正式程序 / released programs: `五轴半球顶（示例）_O6001_fanuc_45ad2d3b.nc`, `五轴半球顶（示例）_O6001_siemens_03e32cff.nc`

## 限制 / Limits

- 示例刀具库的 Ø6 球头刀没写钢件的样本切削参数，例子里填示例值 vc 120 m/min、fz 0.04 mm（不是厂家推荐值）。
  The example Ø6 ball end mill has no catalogue cutting data for steel; the example uses vc 120 m/min, fz 0.04 mm (not manufacturer values).


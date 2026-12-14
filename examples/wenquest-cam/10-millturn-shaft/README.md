# 例子 10：车铣轴：两头车外圆 + 动力刀铣键槽 / Example 10: Mill-turn shaft: turning plus a live-tool keyway

零件 `millturn-shaft.step`，设好的作业 `millturn-shaft.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。 / Part `millturn-shaft.step`, ready-made job `millturn-shaft.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”).

示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。 / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work.

## 步骤 / Steps

1. 新建车削作业：选零件“MillTurnShaft”，机床“示例车铣中心 C/Y 轴动力刀”。
   New turning job: select the part “MillTurnShaft”, machine “Example mill-turn with C/Y live tools”.
2. 作业右键“起草”：粗车、精车外圆。
   Right-click the job, “Draft”: roughing and finishing.
3. 在视图里点键槽底面 → 动力刀工序 → 圆柱面键槽：C 轴定位、动力铣刀沿 Z 铣。
   Click the keyway floor in the view → Live-tool operation → Keyway on a cylinder: C-axis positioning, live end mill along Z.
4. 计算并检查、确认：车削、动力刀铣键槽、整机仿真都通过（出正式程序见“限制”）。
   Calculate and check, confirm: turning, live-tool keyway and machine simulation pass (for the released program see “Limits”).

## 结果 / Results

- 加工时间 / machining time: 113 s
- 正式程序 / released programs: —（见限制 / see Limits）

## 限制 / Limits

- 只仿真、不出正式程序：车铣程序要在后处理配置里按机床说明书填动力刀、C 轴的 M 代码（ADR-0110），示例机床是虚构的，没有出处可填。
  Simulation only, no released program: a mill-turn program needs the live-tool and C-axis M codes from the machine manual in the post configuration (ADR-0110); the example machine is fictional, so there is nothing to fill in.


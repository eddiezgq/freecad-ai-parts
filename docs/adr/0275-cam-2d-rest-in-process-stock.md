# ADR-0275：问渠CAM 残料清角（2.5 轴残料加工）按在制毛坯 / 参考刀算残料（对标清单 A5）

- 状态：已接受（2026-12-18；项目负责人 12-15“好，继续”、12-18“好”：P0 的 ◐ 项往 ● 推；A14 之后做 A5）
- 日期：2026-12-18
- 补充：ADR-0106 Q3b（残料清角用 FreeCAD 的 UseRestMachining）、ADR-0167（三维残料开粗按在制毛坯）、ADR-0266（残料来源 = 参考刀）、
  ADR-0273（三维开粗的加工边界）

## 背景

对标清单 A5“残料加工（2D）”是 ◐，备注“只按小一号刀清转角，不按在制毛坯算”。主流软件的残料来源：
Fusion 2D Adaptive Clearing 的 Rest Machining 按前一把刀的直径、刀尖圆角、锥角、刀肩长算（参考刀）；Fusion 3D Adaptive Clearing
另可按前面的工序或装夹的在制毛坯算。清单要的是“按前序刀或在制毛坯”。

问渠的“残料清角”用 FreeCAD PocketShape 的 UseRestMachining。逐行看 FreeCAD 1.0 `Path/Op/Area.py`：每个分层截面只把**同一个 FreeCAD
作业里排在前面、由 FreeCAD 出刀路**的工序扫过的面积扣掉（`getClearedArea`，按刀具直径）。问渠的工序大半不由 FreeCAD 出刀路——
三维开粗 / 残料开粗（ADR-0167）、三维精加工、孔加工（问渠自己出）、前面装夹的工序都看不到，FreeCAD 把它们铣掉的料当成还在。

实测（双腔件：左腔 40 × 40 深 12、右腔 30 × 20 深 8，竖壁直角；φ10 三维开粗余量 0 → φ6 残料清角层深 2）：
FreeCAD 残料清角看不到三维开粗，**两个型腔整个再铣一遍**，切削 457.6 s。

## 决策

“残料清角”加属性“残料来源”（沿用 ADR-0266 的 `RestSource`；缺省 `ops` = 原来的 FreeCAD 做法，旧文件结果不变）：

1. **在制毛坯** `stock`：本装夹排在前面的去料工序（面铣、型腔、自适应、残料清角、外轮廓、三维开粗、三维残料开粗）的刀路，
   加上前面装夹已算出刀路的工序（ADR-0258 的 dexel 料顶），算出现在还剩的料，只铣剩下的。
2. **参考刀** `ref`：按参考刀（直径、刀尖圆角，要比本刀大）把型腔铣到位后剩的料算，不看前面的工序（零件在别处开过粗时用）。

这两种来源不再用 FreeCAD，改用问渠的三维残料开粗（ADR-0167 在制毛坯、ADR-0266 参考刀，分层 + Adaptive2d 恒负荷清料，出刀路后逐点查过切）：

- **加工边界** = 选中的型腔底面（没选就自动找的全部型腔底面）的外圈，刀心不出外圈（ADR-0273 的 curves / center）：只铣选中的型腔。
- **余量**缺省 0（清角铣到尺寸，同 FreeCAD 残料清角）；面板的侧壁 / 底面余量照用。
- 连接页（ADR-0274）的设置换成三维开粗的下刀与连接：下刀方式选直插 → 直插，其余 → 螺旋；螺旋 / 斜线角 → 螺旋角；
  螺旋直径、不抬刀距离照用。进给高度、最小抬刀这两项三维开粗本来就有（层间只抬到料面上方）。

不做的：残料清角按在制毛坯时不再走 FreeCAD 的“之字形 + 贴壁一圈”，而是 Adaptive2d 清料，转角残料走的是恒负荷摆线；按前序刀路扣料时
刀具一律按竖直刀轴（倾斜面里由 ADR-0258 的 dexel 料顶处理）。

## 验收（实测）

同一个双腔件、同一把 φ6（`tests/test_cam_rest2d_0275.py`）：

| 残料来源 | 切削时间 | 说明 |
|---|---|---|
| 前面的工序（FreeCAD） | 457.6 s | 看不到三维开粗，整个型腔再铣 |
| 在制毛坯 | 298.2 s（−35 %） | 只铣三维开粗剩下的：四角月牙 + 三维开粗贴墙没铣干净的地方 |
| 参考刀 φ10 | 127.9 s（−72 %） | 只按理想 φ10 的四角月牙算 |

- 仿真（0.1 mm 网格）与零件比没有过切；在制毛坯比“φ6 整件开粗”多留 0.05 mm 以上的格子只占型腔面积 0.13 %（参考刀因为不知道三维开粗
  实际贴墙留下的料，多留得更多）。
- 只选左腔底面时，刀心全在左腔里。
- 写 `ops` 与不写出的刀路完全一样（旧文件不变）。
- 标准题：方腔竖角里 φ10 参考刀留下的料在角平分线上离角 R(√2 − 1) = 2.071 mm 以内，φ6 碰得到它的刀心离角不超过 5 + 3 mm；
  加工边界选左腔时右腔没有残料格。

## 发现的另一个问题（另做）

同一个双腔件只用 FreeCAD“铣型腔”（两个底面深度不同）时，PocketShape 只铣到浅的那个底面（左腔只到 −8，差 4 mm 没铣）。
这是 A2（型腔）的问题，下一个 PR 按底面深度分组各建一道 FreeCAD 型腔工序。

## 出处

- Autodesk Fusion 帮助：[2D Adaptive Clearing reference](https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDA73542E9-ED9C-4BD9-A87D-3A0ECA8BEB41.htm)（Rest Machining：Tool Diameter、Corner Radius、Taper Angle、Shoulder Length）
- Autodesk Fusion 帮助：[3D Adaptive Roughing reference](https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUID09E44604-DAD8-47D6-ADC6-C100869DE724.htm)、[Activity 5: Rest machining](https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDFC1FB07B-9585-4BDF-87E7-7553D2A1D8CF.htm)
- FreeCAD 1.0 源码 `src/Mod/CAM/Path/Op/Area.py`（UseRestMachining → `section.getClearedArea` / `getRestArea`）

# ADR-0297：问渠CAM 2.5 轴工序的预钻孔下刀（Predrill）——下刀点先钻孔、铣刀在孔里直插（对标清单 A14）

- 状态：已接受（2026-12-23；项目负责人 12-15“好，继续”、12-22“好，继续”：P0 的 ◐ 项往 ● 推，自己挑下一项）
- 日期：2026-12-23
- 补充：ADR-0274（2.5 轴刀路连接）第 7 条“没做：预钻孔下刀”、ADR-0209（问渠按孔表钻孔）

## 背景

ADR-0274 给型腔、残料清角、面铣、外轮廓加了螺旋 / 斜线下刀，但有两类情况螺旋、斜线都不合适：
非中心切削的铣刀（端面中心没刃，不能往实体里扎）、硬料或深腔里斜线太长。主流软件的做法是**预钻孔**：

- PowerMill：Create Holes，Create from = Plunges，在刀路的每个下刀点建孔，再对这些孔出钻孔刀路；
- BobCAD：Drill Tip Position，铣刀在预钻的孔位直插，下刀点要离侧壁大于刀半径；
- Fusion 2D Pocket 的 Linking 页有 Predrill Positions、Entry Positions（选点把下刀挪过去）。

问渠缺这一项，清单 A14 备注里一直写着“预钻孔下刀没做”。

## 决策

1. 下刀方式加一种 `predrill`（预钻孔，`analysis/cam/links2d.py` 的 `relink(entry="predrill")`）：刀路不改，
   凡是“刀盘下面还有料”（已铣深度图在刀半径圆内高于本层深度，判法同 ADR-0274）的下刀，都记成一个预钻孔；
   同一 XY（取到 0.001 mm）只记一个，深度取这里最深的一次下刀。毛坯外、已铣掉的地方下刀不记（不钻空气）。
   进给高度、不抬刀、最小抬刀照常生效。
2. 在这道铣削工序前面自动加一道“<工序名> 预钻孔”（`cam_fc.predrill_op`）：G81 一次钻到底，给了啄钻每次进刀就 G83；
   R 平面 = 毛坯顶 + 2 mm（同问渠孔表钻孔 ADR-0209），孔序最近邻 + 2-opt。
3. **钻头直径不能大于铣刀**：下刀点是铣刀刀心能到的点，以它为圆心、半径不超过铣刀半径的孔一定不碰侧壁；
   大了报错不出刀路。工序面板的钻头下拉框只列不大于本工序铣刀的钻头。
4. **孔深**：钻尖落在“最深的下刀 z − 加深”，加深缺省 0，即钻尖刚到下刀深度，不会钻到型腔底面以下。
   代价是孔底留一个钻尖锥（高 = 钻头半径 ÷ tan(钻尖角/2)），最后一层铣刀扎进锥里——中心切削的铣刀没问题；
   **非中心切削的铣刀要求加深 ≥ 锥高**，否则报错并给出锥高（加深后会不会钻穿底面由用户判断，仿真与零件比对兜底报过切）。
   非中心切削刀而钻头没写钻尖角时报错，不猜。
5. 转速、进给：取刀具样本里本材料组钻孔条目的 vc、每转进给范围的中间值（同起草工序的做法）；样本没有就报错，不猜。
   刀号缺省自动：这把钻头在本作业里用过的刀号，没有就取下一个空号；也可以指定。
6. 工序属性：`LinkEntry = predrill`，`LinkPredrillTool`（刀具库 id）、`LinkPredrillNumber`（0 = 自动）、
   `LinkPredrillExtra`（加深 mm）、`LinkPredrillPeck`（啄钻每次进刀 mm，0 = G81）；“连接”页加对应控件，选了预钻孔才可用。
   工序的 `link` 字段写 `{"entry": "predrill", "predrill": {tool, number, rpm, feed_mm_min, extra_mm, peck_mm}}`。
7. 没做：用户自己点选预钻孔位置（Fusion Predrill Positions 那样把下刀挪到已有孔）、三维开粗的预钻孔、
   孔位按区域只留一个（FreeCAD 型腔每层下刀点不同时会钻几个孔）。

## 验收

- 标准题：两层在同一点下刀到 −3、−6，另一点下刀到 −3 → 两个孔 (0, 0, −6)、(60, 0, −3)，刀路与原来逐点相同；
  毛坯外下刀不记孔；钻尖深度 = 最深下刀 z − 加深；钻头比铣刀大、不是钻头、非中心切削刀加深小于锥高（DR9：
  4.5 ÷ tan 59° = 2.70 mm）都报错。
- FreeCAD 端到端（120×80 双型腔件，各 40×30×12，EM10 + DR9）：型腔前多一道预钻孔，钻 2 个孔到 −12；
  型腔每次往下进给都在孔的轴线上；整机仿真通过、出正式程序（G81）；仿真高度图不低于零件（无过切）。

## 实测

双型腔件：预钻孔 2 孔、钻削 3.2 s；型腔 338.2 s；全程 352.5 s（含换刀 2 次）。

## 出处

- PowerMill 帮助《To create holes from toolpath plunge points》：https://help.autodesk.com/cloudhelp/2022/ENU/PWRM-ReferenceHelp/files/GUID-8253C387-F412-4F79-8ABF-29333D2017D8.htm
- BobCAD《Pocketing - Plunge Location》：https://bobcad.com/components/webhelp/BCC/Content/TutorialsMain/CAM/Mill/2Axis/Pocketing_Plunge_Location.htm
- Fusion 2D Pocket（Linking：Predrill / Entry Positions）：https://help.autodesk.com/cloudhelp/2020/ENU/INVCAM/files/GUID-CF38A5F8-A41E-4B63-BFB1-F80941B9CBD1.htm

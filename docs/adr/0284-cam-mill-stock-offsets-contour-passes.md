# ADR-0284：问渠CAM 铣削毛坯四周、底面余量 + 外轮廓按毛坯余量自动分圈（对标清单 H8、A3）

- 状态：已接受（2026-12-20；项目负责人 12-15“好，继续”、12-18“好”：P0 的 ◐ 项往 ● 推）
- 日期：2026-12-20
- 补充：ADR-0106 Q3b（面铣余量 `StockTop`）、ADR-0106 C2a（倾斜面毛坯）、ADR-0178（平口钳）

## 背景

问渠铣削作业的毛坯原来只有一种：零件包围盒，顶面可以高出零件（“面铣余量”`StockTop`）。实际下料是锯床、
线切割切出的方料，四周、底面都比零件大几毫米。毛坯不对，后面全跟着错：面铣只铣零件那么大，
外轮廓只沿零件走一刀（四周多出的料比刀径宽时铣不干净），整机仿真、残料、平口钳夹持的都是一块假毛坯。
对标清单 H8 写着“毛坯定义 ◐：包围盒、棒料”，A3 外轮廓也没有多圈。

主流做法：
- Fusion 加工设置（Setup）的毛坯“Relative size box”：Stock Side Offset（四周）、Stock Top Offset（顶面）、
  Stock Bottom Offset（底面）；Mastercam 毛坯设置（Stock Setup）同样按零件包围盒加各向余量。
- Fusion 2D 外轮廓（2D Contour）“Passes”页“Multiple Stepovers”（几圈、行距）；
  Mastercam 外形（Contour）“Multi Passes”（粗切几次、间距）：四周多出的料一圈一圈往里铣到零件。

## 决策

1. **毛坯四周、底面余量**：铣削作业加属性“毛坯四周余量”`StockSide`（X、Y 每边，mm）、“毛坯底面余量”`StockBottom`（mm），
   缺省 0（= 原来的毛坯）。毛坯 = 零件包围盒四周各放大 `StockSide`、顶面高 `StockTop`、底面低 `StockBottom`。
   问渠里用毛坯的地方都改用同一个函数 `mill_stock(job)`：整机仿真和程序检查的毛坯、三维开粗 / 残料的在制毛坯
   （`stock_work`）、倾斜面的斜放毛坯（`plane_stock`）、平口钳夹持（夹的是毛坯）。
2. **FreeCAD 作业的毛坯同样放大**（`ExtXneg / ExtXpos / ExtYneg / ExtYpos = StockSide`、`ExtZneg = StockBottom`）：
   面铣本来就按毛坯边界走（`BoundaryShape = Stock`、再往外放一个刀半径），毛坯大了面铣自然铣满整个毛坯顶面。
3. **外轮廓按毛坯余量自动分圈**（`StockSide > 0` 时）：在零件高度中间取毛坯截面和零件投影外形（FreeCAD `getEnvelope`），
   外轮廓偏置量（`OffsetExtra`）从侧壁余量 `allow_side` 起每圈加一个行距（`step_over_pct` × 刀径，缺省 40 %），
   直到“零件外形往外放（最外一圈偏置 + 刀径）”盖住整个毛坯截面为止；刀路从最外一圈往里铣，最后一圈铣到尺寸。
   带缺口的零件（L 形）缺口里的毛坯料也按这个判断铣掉。超过 200 圈报错（毛坯余量相对刀太大，该先开粗）。
   `StockSide = 0` 时外轮廓与原来完全一样（一圈）。
4. **规则起草**：`StockSide > 0` 时起草加一道“铣外轮廓”（原来铣削起草不出外轮廓，因为毛坯就是零件大小）。
5. 作业窗口“面铣余量”下面加两行：“毛坯四周余量 mm”“毛坯底面余量 mm”。

底面余量只放大毛坯（仿真、夹持、在制毛坯）；铣掉底面那层料要翻面装夹，不在这一道工序里铣。

不在这次范围：圆柱毛坯（铣）、按模型（铸锻件）的铣削毛坯、前一装夹铣完的在制毛坯传给下一装夹做仿真起点——H8 剩下的项。

## 验证

- `tests/test_cam_stock_offsets_0284.py`：
  - 100 × 80 × 20 方块、毛坯四周余量 12、φ10 外轮廓：分 3 圈以上，仿真后毛坯范围内零件外面全部铣到零件底面高度，
    零件外形无过切（≥ −0.02），四周余量 0 时只有一圈、刀路与原来一样。登记 CAM-458。
  - L 形零件（60 × 40 去掉 30 × 20 的角）、四周余量 15：缺口里的料也铣掉。
  - `mill_stock`、`stock_work` 按四周 / 底面余量放大；面铣（顶面余量 1）铣满放大后的毛坯顶面。
- 原有铣削、倾斜面、整机仿真、平口钳测试照样通过。

## 后果

- 毛坯与实际下料一致：面铣、外轮廓、仿真、夹持都按真实毛坯算，四周比刀径宽的余量能一道外轮廓工序铣掉。
- 外轮廓圈数多时刀路变长（每圈全深分层）；余量很大的件应先用型腔 / 自适应开粗，外轮廓只留精修。
- 对标清单 H8 补上长方体毛坯的各向余量，A3 补上外轮廓多圈；两项都仍 ◐（H8 缺圆柱 / 模型毛坯和在制毛坯传递，A3 未与主流同件并排比较）。

## 出处

- Autodesk Fusion 帮助：Setup → Stock（Relative size box：Stock Side / Top / Bottom Offset）；2D Contour → Passes（Multiple Stepovers）
- Mastercam 帮助：Stock Setup；Contour → Multi Passes
- FreeCAD 源码 `src/Mod/CAM/Path/Main/Stock.py`（`ExtXneg` 等）、`Path/Op/Profile.py`（`OffsetExtra`）、`PathScripts/PathUtils.py`（`getEnvelope`）、`Path/Op/MillFace.py`（`BoundaryShape`）

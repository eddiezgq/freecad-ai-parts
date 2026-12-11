# ADR-0225：CAM 工作台外轮廓的磨损模式刀补

- 状态：已接受（2026-12-10；项目负责人 12-10“给中文，继续”）
- 日期：2026-12-10
- 补充：ADR-0223（磨损模式刀补，数控编程窗口的外轮廓）、ADR-0224（西门子、海德汉、NUM、发格写法）、ADR-0106 Q3b（外轮廓圆弧切入切出）

## 背景

ADR-0223 / 0224 的磨损模式只在数控编程窗口与接口的外轮廓（直线切入）上有。CAM 工作台里的外轮廓工序由 FreeCAD 算刀心路径，
问渠再加四分之一圆弧切入、切出（`paths.lead_arcs`）。FANUC、西门子、发格等都不许在圆弧上开关刀补（ADR-0223 第 4 条的规则也挡住），
所以不能直接在圆弧上写 G41。主流软件（Mastercam 外形的“直线 + 圆弧”进退刀）的做法是圆弧前后各加一段直线，刀补在直线上开、关。

## 决策

1. 工作台外轮廓工序加属性 **`WearComp`**（“高度与进退刀”页勾“磨损模式刀补”），工序规格写 `comp: "wear"`。
2. `paths.lead_arcs(..., comp="wear")`：每层在切入圆弧的起点 S 前加一段长 r（刀具半径）、沿圆弧切线往外的直线 S'→S，
   在切出圆弧的终点 Q 后加一段长 r 的直线 Q→Q'。刀补在 S'→S 上开、Q→Q' 上关；刀在走向哪一侧按轮廓转向定：
   顺时针绕（顺铣）→ 左 G41，逆时针 → 右 G42。刀心路径其余不变；不勾时与原来逐点相同。
3. 接口的程序模式（`mode: program`）收 `comp`：只能写在 feed 段上，值 left / right / off；五轴联动、倾斜面工序不收（那里的刀补另议）。
   程序模式的仿真、回读、提醒与 ADR-0223 相同。
4. 12 家后处理照 ADR-0223 / 0224 写。
5. 标准题 `tests/test_cam_wear_comp_bench_0225.py`：直线长 r、与圆弧相切；顺时针开 left、逆时针开 right；只多两段；12 家出程序、回读一致；
   逆时针出 G42；comp 写在快移上报错。

## 理由

- 直线 + 圆弧是主流 CAM 的通行进退刀，补偿在直线上建立，到圆弧时已经完全生效，圆弧仍然相切切入，不在轮廓上留刀痕。
- 直线长取刀具半径：磨损值只有零点几毫米，各家建立补偿要的直线长度远小于它。

## 影响

- `analysis/cam/paths.py`（lead_arcs comp）、`analysis/cam/__init__.py`（程序模式收 comp、提醒）、`freecad_addon/fc/cam_objects.py`（WearComp）、
  `freecad_addon/fc/cam_fc.py`、`freecad_addon/gui/cam_tree_panels.py`（勾选框）。
- 帮助中英、对标清单 A3、`assist/cam_verification_cases.json`、`assist/i18n/en.json`。

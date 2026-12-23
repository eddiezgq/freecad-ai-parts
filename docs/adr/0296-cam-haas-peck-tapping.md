# ADR-0296：问渠CAM 哈斯啄式攻丝（对标清单 A8）

- 状态：已接受（2026-12-23；项目负责人 12-15“好，继续”、12-21“继续”、12-22“好，继续”：P0 的 ◐ 项往 ● 推）
- 日期：2026-12-23
- 补充：ADR-0295（啄式攻丝；哈斯当时拒出）、ADR-0125（代码表、rigid_tap 方言）、ADR-0106 Q3b（刚性攻丝仿真）

## 背景

ADR-0295 做了啄式攻丝，哈斯拒出：哈斯铣床操作手册 G84 页的地址只有 E、F、J、L、R、X、Y、Z、S，没有 Q。
哈斯官方的做法（Haas《G84 Tapping》说明，例子 O00084）是**同一孔位连写几段 G84，Z 一段比一段深**，
并且“Setting 133 REPT RIGID TAP must be turned on in order to tap the same hole more than once”（设定 133 打开后每攻一孔主轴先定向，
第二次攻进同一个孔时与第一次的螺纹对得上）。哈斯是国内用得最多的进口立加之一，这一家补上。

## 决策

1. **写法**（`haas-mill` 及用户配置里方言 `rigid_tap: []`、同家族的）：刀位带 `q`（ADR-0295）时，
   ```
   G99 G84 X… Y… Z<第一刀> R<R> F<螺距×转速>
   Z<第二刀>
   …
   G98 Z<孔底>
   G80
   ```
   每刀深度与 ADR-0295 相同（`paths.tap_pecks`：R − q、R − 2q……孔底）。中间几段 G99：每刀攻完反转退回 R 平面、留在 R；
   最后一段 G98：退回 R 后回初始平面。动作与 FANUC `G84 … Q`（PCP = 1）逐段相同。左旋写 G74，格式相同。
2. **回读**（`postcfg.undo_dialect`）：只认第 1 条这种写法——`G99 G84/G74 X Y Z R F` 后面跟着只写 Z 的几段、最后一段 `G98 Z`，
   且各段深度正好是 `tap_pecks(R, 孔底, R − 第一刀)`——合并回 FANUC `G98 G84 X Y Z<孔底> R Q<R − 第一刀> F`，
   再与整机仿真逐段比对（ADR-0104）。深度不等距、中间段带别的字、没有 G98 收尾的，不合并，按字面仿真（多出快移段，比对不过就不出）。
3. **检查提示**：正式程序里出现 `G99 G84` / `G99 G74` 时加一条：“哈斯啄式攻丝要打开设定 133（REPT RIGID TAP），
   否则第二刀起螺纹对不上会乱牙；设定 130 退刀倍率按 1 时与仿真相同”。原来的啄式攻丝提示照出。
4. 其余系统（华中、凯恩帝、马扎克、三菱、新代、大隈、发格、NUM）仍拒出，原因不变（ADR-0295）。

## 标准题

M10×1.5 盲孔，R 平面 Z4.5、孔底 Z−20、每次 8：哈斯写 `G99 G84 … Z-3.5 R4.5`、`Z-11.5`、`Z-19.5`、`G98 Z-20.`（与 ADR-0295 标准题同深度，手算）。
回读合并成 `Q8`，与 FANUC `G84 … Q8` 仿真刀路逐段一致。

## 不做

- 哈斯的断屑式（只退一小段）：哈斯 G84 没有这种写法，不做。
- 设定 133 是机床上的设定，程序里改不了，只在检查里提示。

## 来源

- Haas Mill NGC Operator's Manual（2020 英文版）G84 Tapping Canned Cycle 页：地址表没有 Q；J = 退刀倍率（见设定 130）。
  https://www.haascnc.com/content/dam/haascnc/en/service/manual/operator/english---mill-ngc---operator's-manual---2020.pdf
- Haas《G84 Tapping》说明（例子 O00084：同一孔位 7 段 G84 每段深 0.25 in；设定 133 要打开才能同一孔攻多次）。
  https://www.haascnc.com/content/dam/haascnc/videos/bonus-content/ep25-tap-programming/Haas_G84_Tapping.pdf

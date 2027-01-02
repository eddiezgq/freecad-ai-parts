# 决策记录（ADR）

每份决策记录一个文件：`NNNN-简述.md`，四位编号，按 [template.md](template.md) 写。

## 编号规则

- 新建前先拉最新 `main`，取目录里最大编号加一。
- 编号不得重复：`tests/test_adr_numbers.py` 会在检查里报错。几个窗口同时开工撞了号，**后合并的那个改号**（改文件名、标题和所有引用），再合并。
- 引用决策记录时写编号加主题（例如“ADR-0191 西门子子程序”），下面这些历史重号靠主题区分。

## 历史重号（2026-12-08 登记，不改号）

下面 9 组是并行开发时撞的号，引用已遍布代码和文档，改号牵涉面太大，保留原样。检查里登记在案，不报错；以后不再新增。

| 编号 | 文件 | 主题 |
| --- | --- | --- |
| 0090 | [0090-manifest-eto-section.md](0090-manifest-eto-section.md) | 工厂清单 `eto` 一节（按单设计） |
| 0090 | [0090-manifest-sampling.md](0090-manifest-sampling.md) | 工厂清单“计量室抽检” |
| 0115 | [0115-original-robot-cases.md](0115-original-robot-cases.md) | 原创机器人案例（M44） |
| 0115 | [0115-vendor-holder-codes.md](0115-vendor-holder-codes.md) | 刀杆库收厂家代号镗杆 |
| 0125 | [0125-dialect-codes-rigid-tap.md](0125-dialect-codes-rigid-tap.md) | 手册代码表与刚性攻丝 |
| 0125 | [0125-fea-face-signatures.md](0125-fea-face-signatures.md) | 有限元面签名与 STEP 散列 |
| 0140 | [0140-axis-carrier-unpublished.md](0140-axis-carrier-unpublished.md) | 三轴机床直线轴可不写 carrier |
| 0140 | [0140-hht-quaternion-mass-regularization.md](0140-hht-quaternion-mass-regularization.md) | HHT 欧拉参数质量阵正则化 |
| 0173 | [0173-cam-3d-finishing-ui-flow.md](0173-cam-3d-finishing-ui-flow.md) | 问渠CAM 三维加工界面补齐 |
| 0173 | [0173-mbd-auto-hht-for-solid-contact.md](0173-mbd-auto-hht-for-solid-contact.md) | 实体接触自动选 HHT |
| 0174 | [0174-cam-dexel-exact-sweep.md](0174-cam-dexel-exact-sweep.md) | 材料去除提速（解析解） |
| 0174 | [0174-cam-hole-depth-reference.md](0174-cam-hole-depth-reference.md) | 孔深口径（全径深 / 钻尖深） |
| 0175 | [0175-cam-machine-sim-shift-fast-path.md](0175-cam-machine-sim-shift-fast-path.md) | 整机仿真再提速 |
| 0175 | [0175-mbd-animation-export-ffmpeg-lgpl.md](0175-mbd-animation-export-ffmpeg-lgpl.md) | 动画导出视频（LGPL ffmpeg） |
| 0184 | [0184-cam-rim-graze-and-stepdown-cap.md](0184-cam-rim-graze-and-stepdown-cap.md) | 切深量法与等高层深上限 |
| 0184 | [0184-f9-stiffness-schema.md](0184-f9-stiffness-schema.md) | F9 刚度与变形数据格式 |
| 0191 | [0191-process-plan-schema.md](0191-process-plan-schema.md) | 工序数据格式 process-plan/1 |
| 0191 | [0191-siemens-program-sections.md](0191-siemens-program-sections.md) | 西门子子程序（REPEAT） |
| 0203 | [0203-robot-cad-rigid-placement.md](0203-robot-cad-rigid-placement.md) | 整机装配刚体放置（体积算准） |
| 0204 | [0204-mbd-force-reference-body.md](0204-mbd-force-reference-body.md) | 力、力矩的参考零件 ref_body |
| 0230 | [0230-mbd-machinery-elements.md](0230-mbd-machinery-elements.md) | Machinery 五种力元（皮带、链、轴承、电机、绳索） |
| 0231 | [0231-spiral-radial-finish.md](0231-spiral-radial-finish.md) | 螺旋精加工与放射精加工（原与 0230 撞号，后合并方改号） |
| 0233 | [0233-hht-alpha-first-order.md](0233-hht-alpha-first-order.md) | HHT 缺省 α = −0.1 对高速转动、主惯量不等的零件只有一阶精度——暂行对策（提示改用 DOP853） |
| 0238 | [0238-hht-generalized-alpha.md](0238-hht-generalized-alpha.md) | HHT 改成广义 α 的加速度平均形式，根治 ADR-0233 的一阶误差（取代其暂行提示） |
| 0242 | [0242-flex-inertia-invariants.md](0242-flex-inertia-invariants.md) | 柔性构件按惯性不变量积分，每步与网格节点数无关（平缝机柔性上轴每步 1 s → 0.055 s；原写 0239、0241 都与 M43 撞号，改号） |
| 0243 | [0243-hht-stepwise-work.md](0243-hht-stepwise-work.md) | HHT 的功能平衡核查按积分步累加功，α < 0 也判（数值耗散单独列出） |
| 0244 | [0244-tool-axis-control.md](0244-tool-axis-control.md) | 五轴刀轴控制全套（原 0242 与 M48 惯性不变量撞号，后合并方改号） |
| 0250 | [0250-flex-undamped-residual-hint.md](0250-flex-undamped-residual-hint.md) | 柔性零件没有阻尼时，提示整机固有频率附近不衰减的振动（接近驱动倍频说可能共振） |
| 0251 | [0251-cam-tool-life.md](0251-cam-tool-life.md) | 问渠CAM 刀具寿命（每刃件数、批量备刃数；刀具库加 life） |
| 0252 | [0252-fea-connection-elements.md](0252-fea-connection-elements.md) | 有限元算例加弹簧、衬套、轴承、关节四种连接（零件对零件，不写 b = 接地；刚度不估） |
| 0253 | [0253-buckling-coarse-mesh.md](0253-buckling-coarse-mesh.md) | 附带屈曲核查内存不够时整体放大网格（≤ 2 倍）重算，粗网格判据 ≥ 3.3 |
| 0254 | [0254-cam-dnc-transfer.md](0254-cam-dnc-transfer.md) | 问渠CAM DNC 传输：按数控系统出文件、送前检查、串口 / FTP / 网络盘、读回按 SHA-256 核对（对标清单 G7） |
| 0255 | [0255-cam-prime-turning.md](0255-cam-prime-turning.md) | 问渠CAM 高效车削：全向反向纵车（f = hex ÷ sin κ）、粗车变切深（对标清单 D6） |
| 0256 | [0256-part-topology-families-fast-plan.md](0256-part-topology-families-fast-plan.md) | 零件拓扑（面邻接图、特征和装夹候选识别）、按装夹码分族、快速出方案流水线、AI 只提候选讲道理 |
| 0257 | [0257-cam-swiss-type.md](0257-cam-swiss-type.md) | 问渠CAM 走心机：导套、主轴箱行程、送料段（对标清单 D12） |
| 0258 | [0258-cam-indexed-rest-roughing.md](0258-cam-indexed-rest-roughing.md) | 问渠CAM 五轴残料开粗：3+2 定向开粗、跨方向残料（dexel 料顶）、按残料自动定向（对标清单 C7） |
| 0259 | [0259-cam-barrel-cutter.md](0259-cam-barrel-cutter.md) | 问渠CAM 圆弧段刀具（桶形刀）：锥形桶 / 切线形 / 透镜形定义、仿真、五轴曲面精加工切平面接触（对标清单 C9） |
| 0260 | [0260-three-families-matrices-typical-parts.md](0260-three-families-matrices-typical-parts.md) | 三族三矩阵：零件族、方案族、元件族，面邻接矩阵、接触矩阵、夹具连接矩阵，约束旋量判定位完全和力封闭；七类典型零件各一个案例跑通 |
| 0261 | [0261-cam-impeller-passage.md](0261-cam-impeller-passage.md) | 问渠CAM 叶轮流道五轴加工：流道开粗、轮毂精加工、叶片精加工、按叶片数复制（对标清单 C10） |
| 0262 | [0262-cam-3d-roughing-parity.md](0262-cam-3d-roughing-parity.md) | 问渠CAM 三维开粗对标补全：细分层只铣台阶、刀杆刀柄避让（对标清单 B1） |
| 0263 | [0263-cam-parallel-finishing.md](0263-cam-parallel-finishing.md) | 问渠CAM 平行精加工改用问渠精确刀位：角度、坡度范围、单向 / 往复、交叉行（对标清单 B3） |
| 0264 | [0264-cam-contour-finishing.md](0264-cam-contour-finishing.md) | 问渠CAM 等高精加工改用问渠精确刀位：缓处加层、平面高度加层、平缓处补刀、坡度范围、顺逆铣（对标清单 B4） |
| 0265 | [0265-cam-to-quality-server.md](0265-cam-to-quality-server.md) | 问渠CAM 推送质量服务器：放行程序、工序表与特性对应、刀补提议与首件、在机测量（质量 + CAM 的 CAM 一侧，对 wenquest-ops ADR-0043） |
| 0266 | [0266-cam-rest-roughing-parity.md](0266-cam-rest-roughing-parity.md) | 问渠CAM 三维残料开粗对标补全：残料来源可选“参考刀”（直径、刀尖圆角）；台阶残料不再整层重铣、墙上余量层不当残料（对标清单 B2） |
| 0267 | [0267-fea-hex-sweep-shell-beam.md](0267-fea-hex-sweep-shell-beam.md) | 有限元网格可选扫掠六面体（C3D20R / C3D8I），壳可选 S8R，梁加箱形截面（细则-F5） |
| 0268 | [0268-cam-3d-boundary-control.md](0268-cam-3d-boundary-control.md) | 问渠CAM 三维精加工边界控制：加工边界（外形框 / 影子 / 草图）、刀具位置、附加偏置、接触点边界、避让区域、只铣 / 避开选中面、只在接触零件处走刀（对标清单 B11） |
| 0269 | [0269-cam-steep-shallow-bench.md](0269-cam-steep-shallow-bench.md) | 问渠CAM 陡缓分区精加工对标补全：缓区等残高、陡区连续螺旋、先陡后缓 / 先缓后陡、陡区按墙加工、参数面板（对标清单 B5） |
| 0270 | [0270-cam-scallop-bench.md](0270-cam-scallop-bench.md) | 问渠CAM 等残高精加工对标补全：里外顺序、顺逆铣、限圈数、坡度范围、偏置倒圆、交汇处补刀、参数面板（对标清单 B6） |
| 0271 | [0271-cam-pencil-bench.md](0271-cam-pencil-bench.md) | 问渠CAM 清根对标补全：双切角与偏置上面板、加厚找圆角、里外顺序、顺逆铣、只下坡/只上坡（对标清单 B7） |
| 0272 | [0272-cam-rest-finish-bench.md](0272-cam-rest-finish-bench.md) | 问渠CAM 三维残料精加工对标补全：指定参考刀、检测下限、顺角 / 横角两种刀路、参数面板（对标清单 B8） |
| 0273 | [0273-cam-rough3d-bench.md](0273-cam-rough3d-bench.md) | 问渠CAM 三维开粗对标补全（二）：加工边界、按区域排序、下刀与连接参数、拐角降速、参数面板（对标清单 B1） |
| 0274 | [0274-cam-2d-linking.md](0274-cam-2d-linking.md) | 问渠CAM 2.5 轴工序的刀路连接：进给高度、螺旋 / 沿路径斜线下刀、不抬刀连接、最小抬刀、切入圆弧半径（对标清单 A14） |
| 0275 | [0275-cam-2d-rest-in-process-stock.md](0275-cam-2d-rest-in-process-stock.md) | 问渠CAM 残料清角（2.5 轴残料加工）按在制毛坯 / 参考刀算残料（对标清单 A5） |
| 0276 | [0276-cam-pocket-depth-groups.md](0276-cam-pocket-depth-groups.md) | 问渠CAM 型腔底面深浅不一时按深度分组出刀路，深腔不再只铣到浅腔深度（对标清单 A2） |
| 0277 | [0277-cam-pocket-open-edges.md](0277-cam-pocket-open-edges.md) | 问渠CAM 型腔开放边自动找、往外扩一个刀半径铣出零件（对标清单 A2） |
| 0280 | [0280-fea-ai-deterministic-fallback.md](0280-fea-ai-deterministic-fallback.md) | 有限元 AI 起草与解释的程序兜底：静力步由程序定，写错的项带理由改一次，评测另报“第一次就对” |
| 0281 | [0281-fea-bolt-temperature-fatigue.md](0281-fea-bolt-temperature-fatigue.md) | 有限元加螺栓连接（不建螺栓实体）、按面温度与温度场、材料温度表与循环性能、疲劳设置、截面合力探针（细则-F11） |
| 0282 | [0282-cam-offset-register-used-and-side.md](0282-cam-offset-register-used-and-side.md) | 刀补提议核对寄存器在程序里用上了没有，按特征内外定方向，判不了报未知（#1294） |
| 0283 | [0283-cam-pocket-finish-floor-wall.md](0283-cam-pocket-finish-floor-wall.md) | 问渠CAM 型腔底面、侧壁分开精修：开粗多留精修量，再单铣一层底面、沿壁精修一圈（对标清单 A2） |
| 0284 | [0284-cam-mill-stock-offsets-contour-passes.md](0284-cam-mill-stock-offsets-contour-passes.md) | 问渠CAM 铣削毛坯四周、底面余量，外轮廓按毛坯余量自动分圈（对标清单 H8、A3） |
| 0285 | [0285-cam-face-patterns-finish-pass.md](0285-cam-face-patterns-finish-pass.md) | 问渠CAM 面铣走刀方式（之字形 / 单向、角度）+ 最后一刀精铣（对标清单 A1） |
| 0286 | [0286-cam-mill-stock-from-model.md](0286-cam-mill-stock-from-model.md) | 问渠CAM 铣削毛坯按模型（铸锻件、上一道工序的工件、圆棒）（对标清单 H8） |
| 0287 | [0287-cam-face-spiral.md](0287-cam-face-spiral.md) | 问渠CAM 面铣回字形走刀（从外往里、顺铣）（对标清单 A1） |
| 0288 | [0288-cam-spot-ream-bore.md](0288-cam-spot-ream-bore.md) | 问渠CAM 钻孔全套：点钻、铰孔 G85、精镗 G86 / G76，铰孔路线自动排（对标清单 A7） |
| 0289 | [0289-cam-bore-cycles-complete.md](0289-cam-bore-cycles-complete.md) | 问渠CAM 钻镗循环补全：G89、西门子 CYCLE82 / 85 / 86 与断屑 CYCLE83、海德汉 201 / 202 / 203，机床文件加主轴定向角与让刀方向（对标清单 A7） |
| 0290 | [0290-fea-geometry-prep.md](0290-fea-geometry-prep.md) | 有限元几何准备：拆装配、合并碎面、修几何、去小特征、抽中面、抽梁、对称切割、切分（细则-F12） |
| 0291 | [0291-cam-rough3d-wall-stock-tolerance.md](0291-cam-rough3d-wall-stock-tolerance.md) | 问渠CAM 三维开粗墙边余量准到 ±公差（修 0266 时好时坏：Adaptive2d 自身抖动 + 墙边多留 0.175） |
| 0292 | [0292-cam-ls-walkthrough-fixes.md](0292-cam-ls-walkthrough-fixes.md) | 问渠CAM 实战修两处：车削段长量到台阶面、同轴沉孔先铣（wenquest-cad 平缝机实战，#1333） |
| 0293 | [0293-cam-back-boring.md](0293-cam-back-boring.md) | 问渠CAM 背镗：FANUC 系 G87、海德汉 CYCL DEF 204，认通孔底面沉孔、起草背镗工序，西门子等拒出（对标清单 A7） |
| 0294 | [0294-cam-left-hand-and-external-threads.md](0294-cam-left-hand-and-external-threads.md) | 问渠CAM 左旋攻丝（G74 / 西门子负螺距 / 海德汉 Q239 负）、左旋铣内螺纹、铣外螺纹（认螺柱起草，刀心半径对扫掠积分）（对标清单 A8） |
| 0295 | [0295-cam-peck-tapping.md](0295-cam-peck-tapping.md) | 问渠CAM 啄式攻丝（FANUC G84 Q、西门子 G331 / G332 逐刀、海德汉 209，其余系统拒出）（对标清单 A8） |
| 0296 | [0296-cam-haas-peck-tapping.md](0296-cam-haas-peck-tapping.md) | 问渠CAM 哈斯啄式攻丝（同一孔位连写几段 G84，中间 G99、最后 G98；回读合并成 G84 Q；提示设定 133）（对标清单 A8） |
| 0297 | [0297-cam-predrill-entry.md](0297-cam-predrill-entry.md) | 问渠CAM 2.5 轴预钻孔下刀：下刀点自动钻孔（钻头不大于铣刀、钻尖不过下刀深度），铣刀在孔里直插（对标清单 A14） |
| 0298 | [0298-cam-rough3d-predrill.md](0298-cam-rough3d-predrill.md) | 问渠CAM 三维开粗预钻孔下刀：每层每个区域的下刀点先钻孔、铣刀在孔里直插，钻孔工序沿用 ADR-0297（对标清单 B1） |
| 0299 | [0299-fea-dynamics-linearization.md](0299-fea-dynamics-linearization.md) | 有限元加响应谱、完全法瞬态、应力线性化；预应力模态放开接触与螺栓预紧（细则-F13） |
| 0300 | [0300-cam-chain-contour.md](0300-cam-chain-contour.md) | 问渠CAM 按链铣轮廓：点选一条水平边沿相连的边自动成链（遇分叉停）、开放 / 封闭链、自动判刀在没有墙的一边、顺铣、从毛坯顶面分层切到链高度（对标清单 H3、A3） |
| 0301 | [0301-cam-chain-leads.md](0301-cam-chain-leads.md) | 问渠CAM 按链铣轮廓切入切出圆弧：空的一边四分之一圆弧相切切入切出、封闭链起点挪到最长一段中点、圆弧碰零件自动减半半径、还碰就直插（对标清单 A3、A14） |
| 0302 | [0302-cam-chain-ramp.md](0302-cam-chain-ramp.md) | 问渠CAM 按链铣轮廓斜线下刀：封闭链沿轮廓螺旋一路斜下、最深处平走一圈；开放链每层来回之字斜下；斜度不超过设定角（对标清单 A3、A14） |
| 0303 | [0303-cam-face-corner-round.md](0303-cam-face-corner-round.md) | 问渠CAM 面铣回字形转角倒圆：半径自动不超过不留料上限 ((1+√2)R − √2·行距)/(√2−1)、行距最多 85.3 %（原来超过时角上留料）、面板刀具下拉框补登记（对标清单 A1） |
| 0304 | [0304-cam-pocket-finish-passes.md](0304-cam-pocket-finish-passes.md) | 问渠CAM 型腔精修多刀（侧壁精修量平均分 N 刀）、光刀（最后一刀再走一遍）、精修单独进给、侧壁精修层深上工作台（对标清单 A2） |
| 0305 | [0305-cam-face-inside-out.md](0305-cam-face-inside-out.md) | 问渠CAM 面铣回字形从里往外：先走中线、每圈逆时针（顺铣）由里往外，每层沿刀路斜线下刀（斜度 = 连接页斜线角）再原路退回铣平（对标清单 A1） |
| 0306 | [0306-cam-tap-chip-break.md](0306-cam-tap-chip-break.md) | 问渠CAM 断屑式啄攻：每刀只反转退一小段、最后一刀退回 R（西门子 G331 / G332 逐段、海德汉 209 Q256 = 退刀 / 螺距、FANUC 同程序靠参数 PCP = 0 / 5213，哈斯拒出），仿真按排屑式展开偏安全（对标清单 A8） |
| 0307 | [0307-cam-helical-interpolation.md](0307-cam-helical-interpolation.md) | 问渠CAM 螺旋插补：铣螺纹、铣沉孔 / 螺旋铣孔、螺旋下刀的真螺旋写成 G02 / G03 带 Z（每段 ≤ 180°，FANUC 写法家族、西门子；海德汉、大隈照旧直线），拟合前核对 Z 随角度线性（对标清单 A8、A14） |
| 0308 | [0308-fea-material-nonlinear-adaptive.md](0308-fea-material-nonlinear-adaptive.md) | 有限元加超弹性、蠕变、长期模量、按误差自动加密（细则-F14） |
| 0309 | [0309-cam-ls-walkthrough-fixes-2.md](0309-cam-ls-walkthrough-fixes-2.md) | 问渠CAM 实战再修四处：车削轮廓取截面真顶点、刀具库按钮、两边敞开的平面按两头墙距选刀、单条直边按链铣（wenquest-cad 平缝机实战） |
| 0310 | [0310-cam-multi-start-thread.md](0310-cam-multi-start-thread.md) | 问渠CAM 铣多头螺纹：导程 = 头数 × 螺距，单齿每头一遍（绕轴转 360° / 头数）、多齿一圈升一个导程切完所有头，刀心半径修正按导程算（对标清单 A8） |
| 0311 | [0311-cam-taper-thread-milling.md](0311-cam-taper-thread-milling.md) | 问渠CAM 铣锥螺纹与 55° 管螺纹：牙型 iso / npt / r + 锥度，大径按螺纹顶，单齿刀刀心半径随 Z 线性变、主螺旋写直线，直齿多齿刀拒算；工作台“牙型”（对标清单 A8） |
| 0312 | [0312-cam-hole-feature-threads.md](0312-cam-hole-feature-threads.md) | 问渠CAM 从零件模型的孔特征读螺纹：PartDesign 孔特征的 ISO 粗牙 / 细牙、旋向、螺纹深按轴线对上几何孔，不再推测、起草直接攻丝；英制认出未接（对标清单 A10） |
| 0313 | [0313-fea-composite-collapse.md](0313-fea-composite-collapse.md) | 问渠有限元加各向异性材料、铺层壳、带缺陷的压溃；蠕变可带接触和螺栓（细则-F15，对标表 4.6、7.4、7.2、4.5） |
| 0314 | [0314-cam-inch-hole-threads.md](0314-cam-inch-hole-threads.md) | 问渠CAM 孔特征的英制统一螺纹（UNC / UNF / UNEF）攻丝：ASME B1.1 牙数表换螺距、规格名作标题、丝锥按大径与螺距配刀（容差 1e-3）；海德汉 Q239 写 4 位（对标清单 A10 / A8） |
| 0315 | [0315-cam-solid-stock-view.md](0315-cam-solid-stock-view.md) | 问渠CAM 回放的在制毛坯画成三维实体：三向 dexel 射线交点重建封闭表面（Surface Nets），3+2 侧孔、倒扣任何角度可见；格点超 200 万隔格取（对标清单 F1） |
| 0316 | [0316-cam-solid-deviation-view.md](0316-cam-solid-deviation-view.md) | 问渠CAM 色差画在三维实体上：每个三角形取最近毛坯表面点的偏差，上色范围内按到零件三角网格的精确距离（长边对半分 + k-d 树局部搜索，与逐对算一致）；侧孔、倒扣的过切 / 残留可见（对标清单 F2） |
| 0318 | [0318-ai-shaft-drawing-tolerances.md](0318-ai-shaft-drawing-tolerances.md) | AI 设计零件的工程图标公差、形位公差、粗糙度（依据 NSK 样本），问渠 CAD 里用国标图框；没有依据的不标、列给人补 |
| 0319 | [0319-selection-verdict-and-order-drawing.md](0319-selection-verdict-and-order-drawing.md) | 选型结论分得清“通过，法兰按图订货”和“缺数据”，给订货图；没有带得动的驱动器时照样给电机与减速器，写明要什么样的驱动器 |
| 0317 | [0317-cam-deviation-scale-pick.md](0317-cam-deviation-scale-pick.md) | 问渠CAM 色差加数值色标与点选读数：7 档分段色标（公差 ×1 / 2 / 5，可改，只改颜色）、每档占表面积比例、视图里点毛坯表面读那一面的偏差（精确最近面）（对标清单 F2） |
| 0335 | [0335-ai-part-gearbox-housing.md](0335-ai-part-gearbox-housing.md) | AI 设计零件加箱体（单级平行轴，上下剖分）：两半的形状、齿轮力、半箱有限元；量壁厚提速 |
| 0331 | [0331-ai-part-motor-bracket.md](0331-ai-part-motor-bracket.md) | AI 设计零件加电机安装支架（L 形，可加筋）：底板掀起、组合截面手算、尺寸表驱动的三维 |
| 0330 | [0330-ai-part-flange-and-bolt-group.md](0330-ai-part-flange-and-bolt-group.md) | AI 设计零件加法兰盘：共同流程（手算多轮、有限元只算最后一次）、螺栓组手算、可编辑三维 |
| 0335 | [0335-ai-part-gearbox-housing.md](0335-ai-part-gearbox-housing.md) | AI 设计零件加箱体（单级平行轴，上下剖分）：两半的形状、齿轮力、半箱有限元；量壁厚提速 |
| 0334 | [0334-ai-part-bearing-housing.md](0334-ai-part-bearing-housing.md) | AI 设计零件加轴承座（整体式，带底脚）：寿命、螺栓组、灰铸铁按壁厚折减强度 |
| 0332 | [0332-cam-mill-wcs-setup.md](0332-cam-mill-wcs-setup.md) | 问渠CAM 铣削作业设工件坐标：选面朝上、绕 Z 转、原点放毛坯角点 / 中心 / 选的点，零件摆成副本，改了毛坯不出程序（对标清单 H9） | 已接受 |
| 0333 | [0333-cam-mill-flip-job.md](0333-cam-mill-flip-job.md) | 问渠CAM 铣削“建翻面作业”：底面朝上、毛坯 = 零件 ∪ 零件底面以下的毛坯，工序另起草，未知项逐条确认（对标清单 H9 / H8） | 已接受 |
| 0336 | [0336-cam-pass-result-stock.md](0336-cam-pass-result-stock.md) | 问渠CAM 铣削作业的加工结果传给下一作业当毛坯（建下一作业、翻面毛坯用加工结果）、STL 毛坯；顺带修设工件坐标后已有工序不重算刀路（对标清单 H8） | 已接受 |
| 0340 | [0340-mbd-panel-duty-cycle.md](0340-mbd-panel-duty-cycle.md) | 多体动力学窗口能填搬运节拍（起始姿态、停顿、往返），给出关节受力，补英文 |
| 0341 | [0341-ai-part-ports.md](0341-ai-part-ports.md) | AI 设计的法兰入企业库时带两面的接口（孔型取自测量），放进布局时显示真实形状 |
| 0349 | [0349-part-drawing-tolerances.md](0349-part-drawing-tolerances.md) | AI 出的法兰图自己带齐公差带、基准、几何公差、粗糙度并写明依据；库件进装配图带型号、重量、材料、厂家 | 已接受 |
| 0337 | [0337-cam-stock-model-3d.md](0337-cam-stock-model-3d.md) | 问渠CAM 毛坯模型用到三维开粗（按模型料顶分层、铸件皮铣到零件底面）和倾斜面 / 五轴联动的材料去除仿真（对标清单 H8） | 已接受 |
| 0339 | [0339-cam-chain-direction-start.md](0339-cam-chain-direction-start.md) | 问渠CAM 按链铣轮廓手改走刀方向（顺铣 / 逆铣，切入切出圆弧跟着换边）和起点（点选零件顶点：封闭链投影插点切入、开放链从近端起并注明顺逆铣改变）（对标清单 H3） | 已接受 |
| 0342 | [0342-cam-2d-boundary-avoid.md](0342-cam-2d-boundary-avoid.md) | 问渠CAM 2.5 轴工序与按链铣轮廓的加工边界和避让区（裁掉安全高度以下出界、进避让区的刀路，抬刀越过再直插；对标清单 H3） | 已接受 |
| 0343 | [0343-cam-path-dash-lead-color.md](0343-cam-path-dash-lead-color.md) | 问渠CAM 刀路线框快移画虚线、切入切出单独分色、斜线 / 螺旋下刀算下刀（只给显示的标记，程序不变）（对标清单 H4） | 已接受 |
| 0345 | [0345-cam-avoid-around.md](0345-cam-avoid-around.md) | 问渠CAM 2.5 轴避让区自动绕行（切削深度沿等距线绕、不出本工序切削范围）；刀路连接不再从避让区上方低空越过（对标清单 H3） | 已接受 |
| 0320 | [0320-live-language-switch.md](0320-live-language-switch.md) | 切换界面语言时已打开的 AI 窗口原地换字；换件换不了时写明卡在哪 |
| 0321 | [0321-cam-tool-numbers-stock-model.md](0321-cam-tool-numbers-stock-model.md) | 问渠CAM 车削工序改的刀号进程序（内部固定刀号、出程序换号）并在出程序前核对（不一致不出）；工艺卡草稿不带网格（出处账写得出）；毛坯模型进回放与三维比对（平缝机卡点 ⑥⑦⑧） |
| 0323 | [0323-tool-management-module.md](0323-tool-management-module.md) | 问渠刀具管理模块：企业版工厂枢纽“刀具管理”——刀具零件、组装、个体（条码）、库存流水、补货；接 ERPNext（库存移动单、请购单）、其他 ERP（CSV）、问渠CAM 刀具库；分三期（机床刀库 / 对刀仪 / 刀补、报工驱动寿命与成本） |
| 0319 | [0319-tool-management-module.md](0319-tool-management-module.md) | 问渠刀具管理模块：企业版工厂枢纽“刀具管理”——刀具零件、组装、个体（条码）、库存流水、补货；接 ERPNext（库存移动单、请购单）、其他 ERP（CSV）、问渠CAM 刀具库；分三期（机床刀库 / 对刀仪 / 刀补、报工驱动寿命与成本） |
| 0324 | [0324-cam-tool-holder-editor.md](0324-cam-tool-holder-editor.md) | 问渠CAM 刀具 / 刀柄图形化编辑：刀具库“外形与刀柄”页画半剖面（刃部即仿真形状）、刀柄外形点表与图上拖点、从三维模型（厂家 STEP）取刀柄外形（剖面外包络）、外形毛病提示（对标清单 E1） |
| 0326 | [0326-fea-fracture.md](0326-fea-fracture.md) | 有限元加裂纹：算例格式加平面裂纹、断裂性能、失效评定与裂纹扩展步骤，新增裂纹扩展数据格式；没写断裂韧度时结论判 unknown（细则-F16，对标 ANSYS 7.12） | 已接受 |
| 0322 | [0322-cam-lathe-job-fixes.md](0322-cam-lathe-job-fixes.md) | 问渠CAM 车削件轴线不沿 Z 自动建摆正副本、读不出不留空作业；作业面板加尾座（夹具没写套筒时逐条确认）；作业面板按钮分三行（平缝机卡点 ⑤⑨⑩） |
| 0338 | [0338-fea-design-study.md](0338-fea-design-study.md) | 有限元设计研究：改尺寸、载荷、材料后自动重建重算，列方案表或自动找最好的；推测值只决定下一个算谁，入选方案必须真算（细则-F17，对标 ANSYS 1.4） | 已接受 |
| 0325 | [0325-cam-toolpath-display.md](0325-cam-toolpath-display.md) | 问渠CAM 刀路线框按类型 / 按刀分色（快移、下刀、退刀、切削、孔加工）、起点、快移显隐、补画攻丝刀路（对标清单 H4） |
| 0344 | [0344-fea-rotordynamics.md](0344-fea-rotordynamics.md) | 有限元转子动力学：加转子分析步（转轴、最高与工作转速、附件惯量、轴承两向刚度与阻尼、不平衡量），静止振型加陀螺项求临界转速；缺刚度、缺惯量判 unknown；全靠轴承固定的算例支承可为空（细则-F18，对标 ANSYS 7.16） | 已接受 |
| 0346 | [0346-cam-chain-window-point-start.md](0346-cam-chain-window-point-start.md) | 问渠CAM 按链铣轮廓窗口框选（只用选中的水平边、不往外接、面和竖边自动丢掉）、链上任意点（坐标 X Y）当起点（对标清单 H3） | 已接受 |
| 0350 | [0350-fea-drop-impact.md](0350-fea-drop-impact.md) | 有限元跌落与冲击：用现有求解器的隐式直接积分，不引入新求解器；跌落分析步、零件起步速度、能量与冲量核查（对标表 7.8） |
| 0348 | [0348-fea-remote-point.md](0348-fea-remote-point.md) | 有限元远端点：远端载荷可选刚性 / 柔性连接、附加质量带质心位置与转动惯量、远端约束（给定位移与转角）（对标表 3.6） |
| 0347 | [0347-cam-chain-3d.md](0347-cam-chain-3d.md) | 问渠CAM 按链铣轮廓三维链：刀尖沿选中的空间边走一层（下压深度、链上 / 左右偏置），刀心在链上按刻线比对；倒角、去毛刺、刻线（对标清单 H3） | 已接受 |
| 0351 | [0351-cam-draw-boundary.md](0351-cam-draw-boundary.md) | 问渠CAM 在视图里直接画加工边界和避让区（多边形 / 矩形 / 圆，吸附零件顶点，也可输入坐标；生成可再编辑的草图）（对标清单 H3） | 已接受 |
| 0352 | [0352-cam-chain-3d-guard-layers.md](0352-cam-chain-3d-guard-layers.md) | 问渠CAM 三维链偏置刀路防过切（精确刀位抬高，注释写抬了几处）与分层下压（每层下压，封闭链起点直下、开放链抬刀回起点）（对标清单 H3） | 已接受 |
| 0353 | [0353-cam-chain-window-how.md](0353-cam-chain-window-how.md) | 问渠CAM 按链铣轮廓窗口判法：框内 / 框内 + 相交 / 相交 / 框外 + 相交 / 框外（Mastercam 串连窗口），窗口可写坐标或在视图里画多边形 / 矩形，同一轮廓只留最低的（对标清单 H3） | 已接受 |
| 0354 | [0354-cam-path-display-turn-finish3d.md](0354-cam-path-display-turn-finish3d.md) | 问渠CAM 刀路显示：车削不按方向判（纵车不是下刀）、车削和三维精加工的进退刀打标记（只给显示，程序不变）（对标清单 H4） | 已接受 |
| 0355 | [0355-fea-topology-3d.md](0355-fea-topology-3d.md) | 有限元三维拓扑优化：自写优化器找形状，变回实体后重新做有限元才给强度结论（对标表 7.13） | 已接受 |
| 0356 | [0356-cam-chain-zrange-window3d.md](0356-cam-chain-zrange-window3d.md) | 问渠CAM 按链铣轮廓按高度范围筛边（先筛再挑最低的，能挑中间那一层；自动接下报错）、三维链用窗口（不竖直的边，分叉提示写范围）（对标清单 H3） | 已接受 |
| 0357 | [0357-ai-drawing-same-tolerance-rules.md](0357-ai-drawing-same-tolerance-rules.md) | AI 出的支架、轴承座、箱体图，公差按“自动标公差”同一套规则补齐；法兰补剖切符号 | 已接受 |
| 0358 | [0358-cam-parallel-depths-updown.md](0358-cam-parallel-depths-updown.md) | 问渠CAM 平行精加工多层（最终刀路抬高 k × 层深、按层从上往下）、只下坡 / 只上坡（Z 拐点拆开）；复制工序带上平行精加工参数（对标清单 B3） | 已接受 |
| 0359 | [0359-cam-zlevel-order-by-area.md](0359-cam-zlevel-order-by-area.md) | 问渠CAM 等高精加工按岛排序（一个岛从上铣到底再换下一个，根部连起来的排在后面；只改顺序）；复制工序带上等高精加工参数（对标清单 B4） | 已接受 |
| 0360 | [0360-cam-pencil-unlimited-slope.md](0360-cam-pencil-unlimited-slope.md) | 问渠CAM 清根不限偏置（偏到加厚刀留下的残料区外为止，按接触点判）、坡度范围（按清根线本身的倾角）（对标清单 B7） | 已接受 |
| 0361 | [0361-cam-arcs-g18-g19.md](0361-cam-arcs-g18-g19.md) | 问渠CAM 程序输出 G18 / G19 平面圆弧（同 Y / 同 X 的竖直折线拟合，FANUC 家族与西门子；仿真按平面读；西门子回读 K 不再当导程）（对标清单 B12） | 已接受 |
| 0362 | [0362-fea-topology-to-cad.md](0362-fea-topology-to-cad.md) | 拓扑优化结果变成可以接着改的模型：等截面出草图加拉伸，其余出光滑曲面实体；加厚减薄按毫米记录；改过必须重新复核 | 已接受 |
| 0363 | [0363-cam-project-curves.md](0363-cam-project-curves.md) | 问渠CAM 投影精加工（草图曲线沿刀轴落到零件上，可刻入，刻入部分按刻字不算过切）（对标清单 B9） | 已接受 |
| 0364 | [0364-cam-flowline.md](0364-cam-flowline.md) | 问渠CAM 流线精加工（沿选中面的参数线走、按行距排行往复，刀位同投影逐点精确）（对标清单 B9） | 已接受 |
| 0365 | [0365-freecad-1.1-and-26.3.md](0365-freecad-1.1-and-26.3.md) | 同一套代码支持 FreeCAD 1.1 和 26.3；26.3 上残料区域先从旁边空处下刀，不在料上螺旋；粗牙螺孔的新写法 | 已接受 |
| 0366 | [0366-fea-topology-lightest.md](0366-fea-topology-lightest.md) | 拓扑优化按安全系数找最轻的形状：固定用料压低最大应力，外层按真有限元的安全系数调用料；做不到就说明原因 | 已接受 |
| 0367 | [0367-cam-scallop-spiral.md](0367-cam-scallop-spiral.md) | 问渠CAM 等残高连续螺旋（相邻两圈在 XY 里接成螺旋、刀位逐点精确，半球件 25 圈变 1 条）（对标清单 B6） | 已接受 |
| 0368 | [0368-cam-steep-shallow-spiral.md](0368-cam-steep-shallow-spiral.md) | 问渠CAM 陡缓分区缓区等残高接连续螺旋（同一个“连续螺旋”勾）；缓区偏置倒圆、交汇处补刀补几何验收（对标清单 B5、B6） | 已接受 |
| 0369 | [0369-cam-flow-3d-stepover.md](0369-cam-flow-3d-stepover.md) | 问渠CAM 流线精加工按三维行距排线（参数不匀速的面不超行距；对标清单 B9） | 已接受 |
| 0370 | [0370-cam-blend-finishing.md](0370-cam-blend-finishing.md) | 问渠CAM 混合精加工（两条引导线之间渐变 / 横跨，按三维行距排线；对标清单 B9） | 已接受 |
| 0371 | [0371-cam-project-toolpath.md](0371-cam-project-toolpath.md) | 问渠CAM 二维刀路投影（前面工序的连续切削段投影到曲面）；刻过字的零件三维比对过切按精确距离（对标清单 B9） | 已接受 |
| 0372 | [0372-cam-lead-marks-rough3d-5axis.md](0372-cam-lead-marks-rough3d-5axis.md) | 问渠CAM 三维开粗螺旋下刀、五轴沿刀轴切入退出打标记（刀路显示分色；对标清单 H4） | 已接受 |
| 0373 | [0373-cam-turning-arcs.md](0373-cam-turning-arcs.md) | 问渠CAM 车削圆弧输出 G02 / G03 X Z I K（I 半径值；10 家车床后处理，仿真与正式程序同一拟合；对标清单 B12） | 已接受 |
| 0374 | [0374-cam-rapid-screen-dash.md](0374-cam-rapid-screen-dash.md) | 问渠CAM 快移虚线改成屏幕空间线型（缩放节长不变；快移另挂一层，不进线框形状；对标清单 H4） | 已接受 |
| 0375 | [0375-cam-four-axis-indexing.md](0375-cam-four-axis-indexing.md) | 问渠CAM 四轴分度（立加 + 数控转台 A 轴，没开 G68.2 时写转台角度 + 转过以后的三轴坐标；示例机床 EX-VMC4A；对标清单 A13 第一部分） | 已接受 |
| 0376 | [0376-cam-four-axis-wrap.md](0376-cam-four-axis-wrap.md) | 问渠CAM 缠绕——四轴立加 X-A 联动（展开面刀路缠到 A 轴上；转台联动写法、F 合成速度 / G93；对标清单 A13 第二部分） | 已接受 |
| 0377 | [0377-fea-contact-stages.md](0377-fea-contact-stages.md) | 有限元接触：分步加载（系数是每步结束时的总量）与接触解法选择（自动 / 快速 / 通用） | 已接受 |
| 0378 | [0378-cam-wrap-engrave-freecad.md](0378-cam-wrap-engrave-freecad.md) | 问渠CAM FreeCAD 里的缠绕刻字（刻字工序 WrapRadius、从圆柱面取；回放带 A 轴线、三维比对按刀轴刻；对标清单 A13 第三部分） | 已接受 |
| 0379 | [0379-cam-five-axis-drilling.md](0379-cam-five-axis-drilling.md) | 问渠CAM 五轴逐孔钻（任意方向孔一道工序逐孔转刀轴、安全球连接；五轴 / 四轴同一份孔表；对标清单 C2） | 已接受 |
| 0380 | [0380-cam-five-axis-drilling-freecad.md](0380-cam-five-axis-drilling-freecad.md) | 问渠CAM FreeCAD 一键五轴逐孔钻（所有方向的孔按直径各一道工序；孔深从孔口中心量；对标清单 C2） | 已接受 |
| 0381 | [0381-siemens-english-comments.md](0381-siemens-english-comments.md) | 西门子程序能出英文注释（`comments: ascii / none` 起作用；内置 `siemens-en`；缺省仍中文、逐字不变） | 已接受 |
| 0382 | [0382-cam-deburr-sharp-edges.md](0382-cam-deburr-sharp-edges.md) | 问渠CAM 任意锐边去毛刺（倒角工序点选边 = 去毛刺，任意高度开口 / 封闭链；一键倒钝全部锐边；对标清单 A9） | 已接受 |
| 0383 | [0383-cam-five-axis-drilling-order.md](0383-cam-five-axis-drilling-order.md) | 五轴逐孔钻排孔序：按连接用时（球面快移、刀轴转角取较慢）最近邻 + 2-opt；回转轴行程 450° → 90° | 已接受 |
| 0384 | [0384-fea-fatigue-history.md](0384-fea-fatigue-history.md) | 有限元疲劳：变幅载荷（分级块、逐点历程）、平均应力方法、循环性能的出处与估算 | 已接受 |
| 0385 | [0385-cam-rotary-rapid-time.md](0385-cam-rotary-rapid-time.md) | 程序时间估算计入回转轴快移（五轴快移取直线轴与回转轴较慢的；分度 / 定位段也计时） | 已接受 |
| 0386 | [0386-cam-five-axis-deburr.md](0386-cam-five-axis-deburr.md) | 问渠CAM 五轴空间锐边去毛刺（任意方向凸锐边对称倒角，刀轴逐点定、锥面贴倒角面；一键找三轴够不着的锐边；对标清单 A9） | 已接受 |
| 0387 | [0387-cam-plane-setups.md](0387-cam-plane-setups.md) | 问渠CAM 按斜面 / 侧面自动定向（3+2）：斜面面铣、斜面与侧面上的型腔按方向建装夹，起草自动调用；装夹 1 不再把侧面型腔的壁当型腔底 | 已接受 |
| 0388 | [0388-cam-big-incline-not-chamfer.md](0388-cam-big-incline-not-chamfer.md) | 问渠CAM 大斜面不当倒角（斜长 > 10 mm 归斜面：面铣 / 曲面精铣，不再报缺倒角刀） | 已接受 |
| 0389 | [0389-cam-corner-smoothing.md](0389-cam-corner-smoothing.md) | 问渠CAM 2.5 轴刀路拐角圆滑（只圆滑不过切、不留料的拐角，按本层刀扫格子计数判；连接页加半径） | 已接受 |
| 0390 | [0390-cam-smooth-profile-ramp.md](0390-cam-smooth-profile-ramp.md) | 问渠CAM 平滑轮廓斜线下刀（沿下刀那一圈封闭轮廓一路降、不掉头；不封闭改来回斜线） | 已接受 |
| 0392 | [0392-cam-five-axis-hole-chain.md](0392-cam-five-axis-hole-chain.md) | 问渠CAM 五轴孔加工链（点钻 → 钻 / 铰前钻 → 铰孔进给退刀；攻丝走按孔方向建装夹） | 已接受 |

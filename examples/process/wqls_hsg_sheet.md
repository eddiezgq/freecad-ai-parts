# 机壳工序表（B1c 汇总，ADR-0164 第 13.2.2 节）

由 `tools/process_hsg/build_b1c4.py` 从 B1c-1–3 的记录生成，不要手改。定位误差占比 = 极值法 ΔD / 公差；“粗”表示这次装夹用铸面定位。

| 工序 | 件 | 名称 | 装夹 | 定位 | 做出的要求（定位误差占比、判定） | 余量 |
|---|---|---|---|---|---|---|
| 1010 | u | 铣结合面 Face milling | S1 | expanding_mandrel p:b40、p:b32（粗）；adjustable_support u:arm_top（粗） | 另 1 条与定位无关或只有文字 | 通过 4、判不了 12 |
| 1020 | u | 镗轴承孔 Bearing-bore boring | S1 | plane u:joint；round_pin u:proc9#1；diamond_pin u:proc9#2 | — | 通过 3、判不了 8 |
| 1040 | u | 时效 Stress relieving | — | heat_treatment | — | — |
| 1050 | u | 铣结合面 Face milling | S1 | expanding_mandrel p:b40、p:b32；adjustable_support u:arm_top（粗） | u:C6 0% 通过；u:C11 0% 通过；另 7 条与定位无关或只有文字 | 通过 8、判不了 1 |
| 1060 | u | 零件检验 Part inspection | — | inspection | — | — |
| 2010 | l | 铣结合面 Face milling | S1 | point_supports l:top（粗）；point_supports l:front（粗）；point_supports l:left（粗） | l:C12 0% 通过；另 1 条与定位无关或只有文字 | 通过 4、判不了 4 |
| 2020 | l | 铣结合面 Face milling | S1 | plane l:bottom；round_pin l:proc#1；diamond_pin l:proc#2 | 另 1 条与定位无关或只有文字 | 判不了 1 |
| 2030 | l | 镗轴承孔 Bearing-bore boring | S1 | plane l:bottom；expanding_pin l:proc#1；diamond_expanding_pin l:proc#2 | 另 1 条与定位无关或只有文字 | 通过 3、判不了 2 |
| 2040 | l | 时效 Stress relieving | — | heat_treatment | — | — |
| 2050 | l | 铣结合面 Face milling | S1 | plane l:top | 另 2 条与定位无关或只有文字 | 判不了 1 |
| 2050 | l | 铣结合面 Face milling | S2 | plane l:bottom；round_pin l:proc#1；diamond_pin l:proc#2 | l:C4 判不了；l:C6 判不了；l:C7 0% 通过；l:C9 判不了；l:C10 0% 通过；另 5 条与定位无关或只有文字 | 判不了 5 |
| 2060 | l | 零件检验 Part inspection | — | inspection | — | — |
| 3060 | p | 部件装配 Sub-assembly | S1 | plane l:bottom；round_pin l:proc#1；diamond_pin l:proc#2；aligned p:needle_lo、p:needle_up | 另 1 条与定位无关或只有文字 | — |
| 3070 | p | 镗轴承孔 Bearing-bore boring | S1 | plane l:bottom；expanding_pin l:proc#1；diamond_expanding_pin l:proc#2；probed p:needle_lo、p:needle_up | p:C15 判不了；p:C1 23% 判不了；p:C7 0% 通过；p:C8 0% 通过；p:C9 判不了；p:C2 16% 判不了；p:C22 0% 通过；p:C21 0% 通过；p:C12 0% 通过；p:C16 0% 通过；p:C17 0% 通过；p:C18 0% 通过；p:C32 0% 通过；p:C35 0% 通过；p:C38 0% 通过；p:C39 0% 通过；另 22 条与定位无关或只有文字 | 通过 13、判不了 18 |
| 3080 | p | 钻攻螺纹孔 Drilling & tapping | S1 | plane l:bottom；expanding_pin l:proc#1；diamond_expanding_pin l:proc#2 | 另 3 条与定位无关或只有文字 | — |
| 3090 | p | 零件检验 Part inspection | — | inspection | — | — |

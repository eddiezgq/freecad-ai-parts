# ADR-0265：问渠 CAM 推送质量服务器——放行程序、工序表、刀补提议与首件、在机测量

- 状态：已接受（2026-12-16，项目负责人“按建议”：补质量 + CAM 的问渠 CAM 一侧）
- 日期：2026-12-16
- 补充：ADR-0163（程序身份、`cam-record/1`、补偿提议六条检查）、ADR-0104（安全底线：问渠 CAM 不写机床）
- 对方：wenquest-ops ADR-0043（43a–43e 已合并）与 `docs/integration-api.md` 第 4 章（格式 `wqo-cam-program/1`、`wqo-cam-operations/1`、`wqo-cam-offset/1`、`first-piece`、`wqo-probe-results/1`，令牌范围 `cam:send`）

## 背景

质量一侧（问渠质量）已经能收放行程序并在机床前核对、把特性挂到工序与刀、批刀补提议、换刀换程序后卡首件、判在机测量结果。问渠 CAM 这一侧一直没做，所以“质量 + CAM”端到端走不通（wenquest-ops STATUS 12-14 的跨仓库需求）。问渠 CAD 已经用同一套接口把图纸特性清单推给质量（wenquest-cad 38c），设置“质量服务器”地址和令牌的窗口也已经有了。

## 决策

### 1. 分层

- **组包**（纯函数，不联网）：新模块 `analysis/cam/quality_link.py`，从已有的结果组出五种报文：`program()`、`operations()`、`offset()`、`first_piece()`、`probe_results()`。输入是问渠 CAM 已经算出的东西（`result["data"]["programs"][i]["release"]`、`cam_study.routing()`、`govern.check()` 的六条结果、`cam-record/1`），不另编数。
- **发送**（联网）：`freecad_addon/core/quality_client.py` 发请求、记日志，`freecad_addon/gui/` 的按钮给人看要发什么、人确认后发；用问渠 CAD 已有的“质量服务器”设置（参数组 `User parameter:BaseApp/Preferences/Mod/WenQuest` 的 `QualityServer`、`QualityToken`，环境变量 `WQO_TOKEN` 优先），同一个令牌需要带 `cam:send` 范围。没填就提示去填，不发。
- 不改 `schema/`：报文格式由 wenquest-ops 定，本仓库只组包；组包时按对方文档的必填项自查，缺了就不发并说缺什么。

### 2. 五项内容与做的顺序

| 步 | 报文 | 什么时候发 | 数从哪来 | 缺了怎么办 |
|---|---|---|---|---|
| 65a | `wqo-cam-program/1` → `POST /programs` | 人在问渠 CAM 里点“推送质量服务器” | 放行程序的规范文本与 SHA-256、程序号、后处理、问渠 CAM 版本、仿真指纹、零件号、零件图号与版本（ADR-0163 第 5 节） | 没出正式程序、零件号空、程序号是占位：不发，说哪一项 |
| 65b | `wqo-cam-operations/1` → `POST /operations` | 同上，和程序一起 | 每次装夹一道工序（`routing()` 的工序名、机床、程序号），每一步的刀号与加工的特征名 | 特征和图纸特性（气泡号）的对应**由人在面板里指定**，不猜；没指定的特性不写，质量一侧显示“未对上” |
| 65c | `wqo-cam-offset/1` → `POST /offsets`；`first-piece` | 人从实测起草刀补提议时；人在问渠 CAM 里换刀、换程序、换夹具时 | 实测值用 `GET /measurements` 取；六条检查用 `govern.check()` 原样带上（pass / fail / unknown，没算的写 unknown）；`drafted_by` 写真实起草者 | 检查没过也照发，由质量一侧拦（fail 不能批）；问渠 CAM 仍不写机床，人在机床上改完后回 `POST /offsets/{id}/applied` 带 `cam-record/1` 的号 |
| 65d | `wqo-probe-results/1` → `POST /probe-results` | 读入机床写出的测头结果文件后 | 关键特性的测头测量程序（先 FANUC，再西门子、海德汉）；结果按气泡号对应，单位 mm，`U_mm` 有就带 | 测头不确定度没给就不写 `U_mm`（质量一侧按极限判并注明）；原文 `raw` 原样带上 |

每一步单独一个 PR，按 65a → 65b → 65c → 65d 做；每一步合并后，在 wenquest-ops 的测试服务器口径上（本机起中枢、真令牌）端到端走一遍，结果写进 PR。

### 3. 规矩

- AI 不参与组包；起草刀补提议时若由 AI 起草，`drafted_by` 写 `ai`，理由按 ADR-0163 第 4 节单列，不进程序。
- 发出前给人看要发什么（零件、程序号、哈希前 16 位、工序数、对上几个特性），人点“发送”才发；每次发送的请求与回答追加到作业旁的 `<作业名>.cam-quality.jsonl`（企业数据，不进仓库）。
- 测试不联网：用假的 opener；组包函数的测试按 wenquest-ops 文档里的示例逐字段核对。
- 帮助：65a、65b 做完后，WenQuest 主仓库问渠 CAD 帮助加一课（中英文加录屏），由 WenQuest 那边按实施细则做。

## 理由

- 组包与发送分开，`analysis/` 保持不联网（实施规则）；组包可以在没有 FreeCAD 的环境里测。
- 沿用问渠 CAD 的质量服务器设置：企业只建一个令牌（`chars:send` + `cam:send`），设计和工艺共用一个设置窗口。
- 特性对应不猜：质量一侧的规矩是“没对上就显示未对上”，猜错会让 SPC 指向错误的刀；由人指定一次，存进作业，以后每次发都带上。
- 考虑过让 CAM 从图纸尺寸引用的面自动匹配特征面；能做但容易错配（同一面上多个尺寸、公差带），先人指定，自动匹配以后作为“建议”另议。

## 影响

- 新文件 `analysis/cam/quality_link.py` 及测试；`freecad_addon/gui/` 加推送面板；作业加“特性对应”与零件图号字段（存在 FreeCAD 文档里，不改 `schema/`）。
- wenquest-ops：无需改动；若对方格式有不清楚处，写进双方 STATUS 跨仓库需求再定。
- wenquest-cad：安装包下次出包时随 AI 工作台带上；问渠 CAD 帮助加一课。

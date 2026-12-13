# ADR-0234：CAM 工作台的撤销 / 重做（undo / redo）

- 状态：已接受（2026-12-12；项目负责人“不要问了，我都同意”，对标清单逐项做）
- 日期：2026-12-12
- 补充：ADR-0106 Q1（加工树：作业 → 装夹 → 工序，都是 FreeCAD 文档对象）；对标清单 H6

## 背景

主流 CAM（Mastercam、NX、Fusion、hyperMILL）每一步编辑都能撤销、重做。问渠CAM 的加工树是 FreeCAD 文档对象，
FreeCAD 本身有撤销栈，但只记录“事务”（`openTransaction` … `commitTransaction`）里的改动。问渠CAM 的命令和面板
一个事务都没开：新建作业、加工序、移动、重算刀路、起草、计算……要么撤不掉，要么被并进上一个不相干的撤销步骤
（点“撤销”把用户前面改的零件也一起撤了）。对标清单原来记“未核 FreeCAD 撤销对 CAM 对象是否可靠”。

在 FreeCAD 1.0.2 里实测（`tests/test_cam_undo_0232.py`）：事务里新建、删除带 Python 代理的 `Part::FeaturePython` / 组对象，
撤销、重做后对象、属性（包括存刀路的 JSON 隐藏属性）、组内顺序都还原，代理（`OpProxy`）可以照常调用。
所以问题只在没开事务，不需要另做一套撤销。

## 决策

1. `cam_objects.undoable(doc, name)`：上下文管理器，把一次改动包成一个撤销步骤（编辑菜单显示“撤销 <name>”，名字按界面语言翻译）。
   - 嵌套只认最外层（`add_op` 里调 `new_op`、`regenerate` 仍是一步“添加工序”）；
   - 外面已经有打开的事务（FreeCAD 自己的命令、宏、`HasPendingTransaction` 为真）就并进去，不另开；
   - 中间抛异常就 `abortTransaction`，这一步的改动全部撤回再抛出（不会留下参数改了、刀路没跟着重算的半截状态）。
2. 改加工树的函数都加 `@_undo_step(名字)`：`new_job`、`sync_machine`、`new_op`、`new_tilt_setup`、`hole_setups`、`regenerate`、
   `add_live_op`、`add_five_op`、`draft`（起草会先删旧工序，撤销能把旧工序找回来）、`confirm`、`add_op`、`copy_op`、`move`、
   `calculate`（撤销后结果、正式程序回到上一次）、`acknowledge_unknowns`。脚本、宏调用这些函数也一样能撤销。
3. 面板：作业面板“应用”是一步“修改作业设置”；工序面板“应用”（写参数 + 重算刀路）是一步“修改工序”，重算失败参数一起撤回。
4. 删除工序、改对象名用 FreeCAD 自己的命令（它们自带事务），不另包。
5. 临时文档（CI 上查出）：FreeCAD 1.0.2 带界面时，关闭任何一个文档都会提交当前打开的事务。重算刀路、读孔、算残高要开临时文档，
   一关就把“添加工序”等这一步提前提交了——之后的改动不在这一步里，取消、出错也撤不回（不带界面时没有这个问题，所以只在 CI 的界面进程里暴露）。
   `freecad_addon/fc/tempdoc.py`：撤销步骤进行中临时文档先不关（当前文档设回用户的），最外层这一步提交或撤回后再统一关；
   三处临时文档（cam_fc 刀路、cam_doc 读孔、cam_surface_eval 残高）都改用它。
   另外实测带界面时 FreeCAD CAM 建作业要建刀具，界面版刀具工厂 `ToolBitGuiFactory.Create`（Path/Tool/Gui/Bit.py）自己开、提交一个事务，
   也会把这一步提前提交；`tempdoc.opened()` 让刀路计算的临时文档设为当前文档，期间把刀具工厂换成无界面的 `ToolBitFactory`，结束后恢复；
   同一步里第二次算刀路时清空攒着的临时文档接着用（再开一个，FreeCAD CAM 按当前文档找作业会找到两个、弹窗让人选）；临时文档不能隐藏（隐藏文档在界面里设不成当前文档）。这样“重算刀路”“批量重算”在带界面时也是完整的一个撤销步骤。
6. 不做：撤销后已打开的任务面板跟着刷新（面板指着的对象被撤掉时，关掉面板重开）；刀具库、机床库文件的改动（文件，不在文档里）。

## 验收

- `tests/test_cam_undo_0232.py`：
  - 不要 FreeCAD：嵌套只开一次事务、出错撤回且深度复原、外面已有事务不另开、`doc` 为 None 不报错；15 个改加工树的函数都是撤销步骤；
  - FreeCAD 1.0.2：新建作业占一步、`add_op` 占一步；移动工序撤销 / 重做顺序还原；改作业属性撤销 / 重做；
    连续撤销到只剩零件、再重做，工序的刀路 JSON 一字不差、代理能重算刀路；`undoable` 里出错，属性改动撤回；
  - `tests/test_cam_progress_0235.py::test_cancel_rolls_back_with_gui`：带界面时取消整步撤回、正常添加的工序一次撤销整个撤掉、临时文档都关掉了。
- 对标清单 H6 由 ○ 改 ◐（撤销后面板刷新没做）。

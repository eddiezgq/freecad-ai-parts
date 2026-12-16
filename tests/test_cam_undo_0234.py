"""ADR-0234：CAM 工作台的撤销 / 重做（对标清单 H6）"""

import json
from pathlib import Path

import pytest

from freecad_addon.fc import cam_objects as CO


class FakeDoc:
    """只记事务调用的假文档：验证嵌套只认最外层、外面已有事务不另开、出错撤回"""

    def __init__(self, pending=False):
        self.Name, self.HasPendingTransaction, self.log = "fake", pending, []

    def openTransaction(self, name):
        self.log.append(("open", name))

    def commitTransaction(self):
        self.log.append(("commit",))

    def abortTransaction(self):
        self.log.append(("abort",))


def test_undoable_nesting_and_abort():
    d = FakeDoc()
    with CO.undoable(d, "添加工序"), CO.undoable(d, "重算刀路"):
        pass
    assert [x[0] for x in d.log] == ["open", "commit"]
    d.log.clear()
    with pytest.raises(RuntimeError), CO.undoable(d, "添加工序"):
        raise RuntimeError("x")
    assert [x[0] for x in d.log] == ["open", "abort"]
    with CO.undoable(d, "添加工序"):                       # 出错后深度复原，下一次照常开事务
        pass
    assert [x[0] for x in d.log] == ["open", "abort", "open", "commit"]
    p = FakeDoc(pending=True)
    with CO.undoable(p, "添加工序"):
        pass
    assert p.log == []
    with CO.undoable(None, "添加工序"):
        pass


def test_mutators_are_undo_steps():
    """改加工树的函数都是一个撤销步骤"""
    for fn in ("new_job", "sync_machine", "new_op", "new_tilt_setup", "hole_setups", "rest_setups", "regenerate", "add_live_op", "add_five_op",
               "draft", "confirm", "add_op", "copy_op", "move", "calculate", "acknowledge_unknowns"):
        assert hasattr(getattr(CO, fn), "__wrapped__"), fn


@pytest.mark.freecad
def test_undo_redo_cam_tree():
    """新建作业、加工序、移动、改属性、起草（先删旧工序）都能撤销、重做；重做回来的工序代理还能用；一次“添加工序”只占一步"""
    import FreeCAD as App

    from tests.test_cam_finish3d_ui_0173 import _cavity

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("undo0234")
    try:
        doc.UndoMode = 1
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        doc.clearUndos()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        assert doc.UndoCount == 1
        base = sorted(o.Name for o in doc.Objects)
        s = CO.setups(job)[0]
        a = CO.add_op(s, "pocket")
        assert doc.UndoCount == 2                          # add_op 里的 new_op、regenerate 并在同一步
        b = CO.add_op(s, "profile")
        names = [o.Name for o in CO.ops(s)]
        CO.move(b, -1)
        assert [o.Name for o in CO.ops(s)] == names[::-1]
        doc.undo()
        assert [o.Name for o in CO.ops(s)] == names
        doc.redo()
        assert [o.Name for o in CO.ops(s)] == names[::-1]
        with CO.undoable(doc, "修改作业设置"):
            job.FeedOpt = 1.5
        doc.undo()
        assert job.FeedOpt == 0.0
        doc.redo()
        assert job.FeedOpt == 1.5
        an, moves = a.Name, a.Moves
        doc.undo()
        doc.undo()
        doc.undo()                                         # 撤到只加了 pocket
        doc.undo()
        assert sorted(o.Name for o in doc.Objects) == base and not CO.ops(CO.setups(job)[0])
        doc.redo()
        a2 = doc.getObject(an)
        assert a2 is not None and CO.is_op(a2) and a2.Moves == moves
        CO.regenerate(a2)                                   # 代理还能用
        assert json.loads(a2.Moves)
        with pytest.raises(RuntimeError), CO.undoable(doc, "修改工序"):
            a2.Feed = 1234.0
            raise RuntimeError("重算失败")
        assert a2.Feed != 1234.0                            # 出错整步撤回
        while doc.UndoCount:
            doc.undo()
        assert [o.Name for o in doc.Objects] == ["Cavity"]
    finally:
        App.closeDocument(doc.Name)

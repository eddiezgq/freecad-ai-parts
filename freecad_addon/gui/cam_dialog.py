"""数控编程对话框（ADR-0059，M11 第二步）：车削（阶梯轴）、铣削（矩形毛坯上的外轮廓、型腔、槽、孔）生成 G 代码；或打开任意
FANUC 风格程序（包括 FreeCAD CAM 工作台输出的）检查：时间、撞料、过切 / 残留、超程、转速、切削功率。

计算在 analysis/cam，后台线程中进行。机床在 ~/.freecad-ai-parts/machines.yaml 填；示例机床是虚构的。
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

from PySide import QtCore, QtWidgets

from analysis import cam
from assist.i18n import has_cjk, lang
from assist.i18n import tr as T
from assist.i18n import tr_name as N
from freecad_addon.core import cam_input


def comment_en(text: str) -> str:
    """程序注释的英文。“T02 Ø10 四刃平底立铣刀 D10”里的刀名在刀具库的英文名表里（names_en.json），不在界面对照表里"""
    z = text.replace("[", "（").replace("]", "）")
    m = re.fullmatch(r"(T\d+) (.+?)( D[\d.]+)?", z)
    if m and has_cjk(m[2]) and not has_cjk(N(m[2])):
        return f"{m[1]} {N(m[2])}{m[3] or ''}"
    return T(z)


def shown_gcode(p: dict) -> str:
    """窗口里显示、保存的程序。放行过的一个字不改（身份是 SHA-256）；没放行的，英文界面里注释也出英文，只留 ASCII"""
    if lang() != "en" or p.get("release"):
        return p["gcode"]

    def one(m):
        t = comment_en(m.group(1)).replace("(", "[").replace(")", "]").replace("（", "[").replace("）", "]").replace("Ø", "D").replace("×", "x")
        t = " ".join(re.sub(r"[^\x20-\x7e]+", " ", t.replace("°", " deg")).split())
        return f"({t})" if t else ""

    return "\n".join(re.sub(r"\((.*)\)\s*$", one, ln) if not ln.isascii() else ln for ln in p["gcode"].split("\n"))


class CamDialog(QtWidgets.QDialog):
    done = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(T("数控编程（本机计算）"))
        self.resize(820, 680)
        self.result: dict | None = None
        self.busy = False
        from analysis.cam import machines, power

        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QFormLayout()
        self.kienzle = QtWidgets.QComboBox()
        self.kienzle.addItem(T("（不选：切削功率待确认）"), None)
        for r in power.rows():
            name = (r["material_cn"] if lang() == "zh" else "") or T(r["material"])
            self.kienzle.addItem(T("{} · {}（kc1.1 {}）").format(r["key"], name, f"{r['kc11_mpa']:g}"), r["key"])
        top.addRow(T("工件材料（Kienzle 表）"), self.kienzle)
        lay.addLayout(top)
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs)
        try:
            ms = machines.all_machines()
            self.machine_note = ""
        except machines.MachineError as exc:
            ms = [m for m in machines._read(machines.EXAMPLE)]
            self.machine_note = T(f"机床文件有误，只列示例机床：{exc}")

        def combo(kinds):
            c = QtWidgets.QComboBox()
            for m in ms:
                if m["kind"] in kinds:
                    c.addItem(N(m["name"]) + (T("（示例）") if m.get("example") else ""), m["id"])
            return c

        # 车削
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.turn_machine = combo(("lathe",))
        self.segments = QtWidgets.QLineEdit()
        self.segments.setPlaceholderText(T("各段 直径x长度 mm，从左到右，如 30x40, 40x60, 35x25, 30x30"))
        self.chamfer = QtWidgets.QLineEdit("1")
        self.stock_d = QtWidgets.QLineEdit()
        self.stock_d.setPlaceholderText(T("毛坯直径 mm（空 = 最大直径 + 4 向上取整）"))
        for label, x in (("机床", self.turn_machine), ("阶梯轴", self.segments), ("两端倒角 mm", self.chamfer), ("毛坯", self.stock_d)):
            f.addRow(T(label), x)
        self.tabs.addTab(w, T("车削（阶梯轴）"))
        # 铣削
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.mill_machine = combo(("mill",))
        self.box = QtWidgets.QLineEdit()
        self.box.setPlaceholderText(T("矩形毛坯 x0 y0 x1 y1（上表面 Z0），如 -5 -5 105 65"))
        self.features = QtWidgets.QPlainTextEdit()
        self.features.setPlaceholderText(T("每行一项：\n外轮廓 x0 y0 x1 y1 圆角 深（末尾可加 磨损补偿）\n型腔 x0 y0 x1 y1 圆角 深（末尾可加 磨损补偿）\n槽 ax ay bx by 宽 深（末尾可加 摆线 步距 1）\n孔 直径 深 x1 y1 x2 y2 … 全径深 顶角 118（或 钻尖深；通孔 破出 1）"))
        for label, x in (("机床", self.mill_machine), ("毛坯", self.box), ("特征", self.features)):
            f.addRow(T(label), x)
        self.tabs.addTab(w, T("铣削（2.5 轴）"))
        # 检查
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        row = QtWidgets.QHBoxLayout()
        self.check_machine = combo(("lathe", "mill"))
        self.open_button = QtWidgets.QPushButton(T("打开程序文件 …"))
        row.addWidget(QtWidgets.QLabel(T("机床")))
        row.addWidget(self.check_machine, 1)
        row.addWidget(self.open_button)
        v.addLayout(row)
        self.source = QtWidgets.QPlainTextEdit()
        self.source.setPlaceholderText(T("粘贴或打开 G 代码（FANUC 风格；FreeCAD CAM 工作台用 linuxcnc / fanuc 后处理输出的也可以）"))
        v.addWidget(self.source)
        self.tabs.addTab(w, T("检查 G 代码"))
        self.run_button = QtWidgets.QPushButton(T("生成 / 检查"))
        lay.addWidget(self.run_button)
        self.status = QtWidgets.QLabel(self.machine_note)
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.checks = QtWidgets.QListWidget()
        self.gcode = QtWidgets.QPlainTextEdit()
        self.gcode.setReadOnly(True)
        split.addWidget(self.checks)
        split.addWidget(self.gcode)
        lay.addWidget(split, 1)
        self.save_button = QtWidgets.QPushButton(T("保存 G 代码 …"))
        self.save_button.setEnabled(False)
        lay.addWidget(self.save_button)
        self.run_button.clicked.connect(lambda *_: self.start())
        self.open_button.clicked.connect(lambda *_: self.open_file())
        self.save_button.clicked.connect(lambda *_: self.save())
        self.done.connect(self._done, QtCore.Qt.QueuedConnection)

    def setup(self) -> dict:
        from freecad_addon.gui.optimize_dialog import parse_segments

        mode = ("turn", "mill", "check")[self.tabs.currentIndex()]
        s: dict = {"mode": mode}
        if self.kienzle.currentData():
            s["kienzle"] = self.kienzle.currentData()
        if mode == "turn":
            try:
                s["segments"] = parse_segments(self.segments.text())
            except (ValueError, IndexError) as exc:
                raise cam_input.InputError("阶梯轴请按“直径x长度, …”填") from exc
            s["machine"] = self.turn_machine.currentData()
            s["chamfer_mm"] = float(self.chamfer.text() or 0)
            if self.stock_d.text().strip():
                s["stock_d_mm"] = float(self.stock_d.text())
        elif mode == "mill":
            s["machine"] = self.mill_machine.currentData()
            s["stock"] = {"box": cam_input.parse_box(self.box.text())}
            s["features"] = cam_input.parse_features(self.features.toPlainText())
        else:
            s["machine"] = self.check_machine.currentData()
            s["gcode"] = self.source.toPlainText()
        return s

    def open_file(self, path: str | None = None) -> bool:
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("打开 G 代码"), "", T("G 代码 (*.nc *.ngc *.gcode *.tap *.cnc *.txt);;所有文件 (*)"))
        if not path:
            return False
        self.source.setPlainText(Path(path).read_text(encoding="utf-8", errors="replace"))
        self.tabs.setCurrentIndex(2)
        return True

    def start(self) -> bool:
        if self.busy:
            return False
        try:
            setup = self.setup()
        except (cam_input.InputError, ValueError) as exc:
            self.status.setText(T(str(exc)) if isinstance(exc, cam_input.InputError) else T("请填数字"))
            return False
        if not setup.get("machine"):
            self.status.setText(T("没有这类机床：在 ~/.freecad-ai-parts/machines.yaml 里加"))
            return False
        import analysis

        self.busy = True
        self.run_button.setEnabled(False)
        self.status.setText(T("正在计算 …"))

        def work() -> None:
            try:
                out = analysis.run("cam", setup)
            except Exception as exc:  # noqa: BLE001
                out = {"status": "failed", "messages": [str(exc)]}
            self.done.emit(out)

        threading.Thread(target=work, name="fap-cam", daemon=True).start()
        return True

    def _done(self, out: dict) -> None:
        self.busy = False
        self.run_button.setEnabled(True)
        self.status.setText(("；" if lang() == "zh" else "; ").join(T(x) for x in [cam_input.summary(out), *out.get("messages", [])]) if out.get("status") == "ok"
                            else T(cam_input.summary(out)))
        self.checks.clear()
        if out.get("status") != "ok":
            self.save_button.setEnabled(False)
            return
        self.result = out
        mark = {"error": "✖", "warn": "⚠", "unknown": T("？")}
        for p in out["data"]["programs"]:
            tm = p["time"]
            self.checks.addItem(T("【{}】切削 {} s，快移 {} s，换刀 {} s").format(T(p["title"]), *(f"{tm[k]:.0f}" for k in ("cut_s", "rapid_s", "tool_s"))))
            for c in p["checks"]:
                where = T("第 {} 行：").format(c["line"]) if c.get("line") else ""
                self.checks.addItem(f"  {mark.get(c['level'], '·')} {where}{T(c['text'])}")
            if not p["checks"]:
                self.checks.addItem(T("  ✔ 没有发现问题"))
        self.gcode.setPlainText("\n".join(shown_gcode(p) for p in out["data"]["programs"]))
        self.save_button.setEnabled(out["data"]["mode"] != "check")

    def save(self, folder: str | None = None) -> list[str]:
        if not self.result:
            return []
        if folder is None:
            folder = QtWidgets.QFileDialog.getExistingDirectory(self, T("保存到文件夹"))
        if not folder:
            return []
        paths = []
        for p in self.result["data"]["programs"]:
            # 放行了的程序按 ADR-0163 命名（零件号、后处理、哈希），同号不互相覆盖；没放行的仍是 O<号>.nc
            name = cam.program_filename(self.result.get("setup", {}).get("item"), p) if p.get("release") else f"O{p['number']:04d}.nc"
            path = Path(folder) / name
            path.write_text(shown_gcode(p), encoding="utf-8")
            paths.append(str(path))
        self.status.setText(T("已保存：") + ("、" if lang() == "zh" else ", ").join(paths))
        return paths

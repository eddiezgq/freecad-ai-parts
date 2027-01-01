"""“分析设置”任务面板（细则-F2.5 G1）：零件的材料与材料模型、工况、组合、分析步，手点写进分析节点。

逻辑在 `freecad_addon/fc/fem_setup.py`；这里只管表格与按钮。表格里改完点“应用”，出错就在面板里说哪里不对、分析节点不变。
"""

from __future__ import annotations

import FreeCADGui
from PySide import QtWidgets

from assist.i18n import tr as T
from freecad_addon.fc import fem_crack as CR
from freecad_addon.fc import fem_fatigue as FG
from freecad_addon.fc import fem_matl as M
from freecad_addon.fc import fem_remote as RM
from freecad_addon.fc import fem_rotor as RO
from freecad_addon.fc import fem_setup as S
from freecad_addon.fc import fem_stages as SG

_LAST = None          # 最近打开的面板（验收宏、测试用）


def _combo(items: list[tuple[str, str]], current: str | None) -> QtWidgets.QComboBox:
    c = QtWidgets.QComboBox()
    for data, text in items:
        c.addItem(text, data)
    if current is not None:
        i = c.findData(current)
        if i >= 0:
            c.setCurrentIndex(i)
    return c


def _label(text: str) -> QtWidgets.QLabel:
    lab = QtWidgets.QLabel(T(text))
    lab.setWordWrap(True)               # 不换行的长说明会把任务面板撑得比窗口还宽
    return lab


def _table(headers: list[str]) -> QtWidgets.QTableWidget:
    t = QtWidgets.QTableWidget(0, len(headers))
    t.setMinimumWidth(220)
    t.setMaximumHeight(170)             # 空表不占一大片，后面的“应力线性化”“分析步”不用翻很久（细则-F13 PR ⑥）
    t.setHorizontalHeaderLabels([T(h) for h in headers])
    t.horizontalHeader().setStretchLastSection(True)
    t.verticalHeader().setVisible(False)
    return t


def _editable_flag():
    from PySide import QtCore

    return QtCore.Qt.ItemIsEditable


def _text(t, r, c) -> str:
    it = t.item(r, c)
    return it.text().strip() if it else ""


class SetupPanel:
    def __init__(self, analysis):
        from analysis.common import materials
        from assist import i18n

        self.analysis = analysis
        self.cur = S.current(analysis)
        self.mats = materials.choices(i18n.tr)              # 按类别排、标保证值 / 典型值（细则-F6a）
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("分析设置（不用 AI，手点）"))
        lay = QtWidgets.QVBoxLayout(self.form)

        lay.addWidget(_label("零件：材料取材料库（数值有出处）；弹塑性曲线、橡胶、蠕变、长期模量的参数要写出处"))
        self.parts = _table(["零件", "材料", "材料模型", "曲线点（应力 MPa:塑性应变, …）或参数", "曲线 / 参数出处", "类型",
                             "截面（梁：箱形; 宽=; 高=; 壁厚=; 方向=x,y,z）"])
        for p in self.cur["parts"]:
            r = self.parts.rowCount()
            self.parts.insertRow(r)
            it = QtWidgets.QTableWidgetItem(p["label"])
            it.setData(256, p["name"])
            self.parts.setItem(r, 0, it)
            mc = _combo([("", T("（选材料）")), *self.mats], p.get("material") or "")
            mc.setToolTip(mc.currentText())
            mc.currentTextChanged.connect(mc.setToolTip)      # 列窄时看不全，悬停看全名（细则-F6a 验收截图）
            self.parts.setCellWidget(r, 1, mc)
            box = _combo([(k, T(v)) for k, v in S.PLASTIC_NAMES.items()], p.get("plasticity"))
            box.currentIndexChanged.connect(lambda _i, b=box: self._show_model_hint(b.currentData()))
            self.parts.setCellWidget(r, 2, box)
            c = p.get("curve") or {}
            self.parts.setItem(r, 3, QtWidgets.QTableWidgetItem(", ".join(f"{x['true_stress_mpa']:g}:{x['plastic_strain']:g}"
                                                                        for x in c.get("points") or [])))
            self.parts.setItem(r, 4, QtWidgets.QTableWidgetItem(c.get("source") or ""))
            if p.get("spec"):                                 # 细则-F14 PR ⑥：橡胶、蠕变、长期模量
                keep = p["spec"] if p["plasticity"] == "layup" else p["spec"].get("test_data")      # 写不下的铺层原样带着走
                self._set_spec(r, M.text_of(p["plasticity"], p["spec"]), keep)
                self.parts.item(r, 4).setText(M.source_of(p["plasticity"], p["spec"]))
            kind = p.get("kind", "solid")                     # 细则-F5b：壳、梁由 FEM 的壳厚度 / 梁截面定，这里只显示
            it = QtWidgets.QTableWidgetItem(T(S.KIND_NAMES[kind]))
            it.setData(256, kind)
            it.setFlags(it.flags() & ~_editable_flag())
            self.parts.setItem(r, 5, it)
            it = QtWidgets.QTableWidgetItem(p.get("section") or "")
            if kind != "beam":
                it.setFlags(it.flags() & ~_editable_flag())
            it.setToolTip(T("只给梁填：箱形写 箱形; 宽=60; 高=40; 壁厚=3; 方向=0,1,0（四边壁厚相同）；矩形只写方向（宽度所沿的方向，"
                            "与梁轴线垂直）；圆、管不用填。矩形、圆、管的尺寸在 FEM 的“梁截面”对象里改"))
            self.parts.setItem(r, 6, it)
        self.parts.setColumnWidth(1, 260)                     # 材料名带类别前缀，默认列宽只露出“工程塑料”（细则-F6a 验收截图）
        beams = [r for r in range(self.parts.rowCount()) if self.parts.item(r, 5).data(256) == "beam"]
        if beams:                                             # 细则-F5b：有梁时把“截面”一栏拉宽并滚到眼前，不用人去找
            self.parts.setColumnWidth(6, 320)
            self.parts.scrollToItem(self.parts.item(beams[0], 6))
        lay.addWidget(self.parts)
        b = QtWidgets.QPushButton(T("由试验数据拟合（橡胶、蠕变）…"))
        b.setObjectName("fapFitButton")
        b.setToolTip(T("先在零件表里选一行，把材料模型选成超弹性或蠕变"))
        b.clicked.connect(self._open_fit)
        lay.addWidget(b)

        lay.addWidget(_label("工况（没有就留空）：每个载荷指定属于哪个工况"))
        self.cases = _table(["编号", "名称", "类别"])
        for c in self.cur["load_cases"]:
            self._add_case(c)
        lay.addWidget(self.cases)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton(T("加工况"))
        b.clicked.connect(lambda: self._add_case({"id": f"lc{self.cases.rowCount() + 1}", "kind": "operating"}))
        row.addWidget(b)
        b = QtWidgets.QPushButton(T("删所选工况"))
        b.clicked.connect(lambda: self.cases.removeRow(self.cases.currentRow()))
        row.addWidget(b)
        lay.addLayout(row)
        self.loads = _table(["载荷", "工况编号"])
        for x in self.cur["loads"]:
            r = self.loads.rowCount()
            self.loads.insertRow(r)
            it = QtWidgets.QTableWidgetItem(x["label"])
            it.setData(256, x["name"])
            self.loads.setItem(r, 0, it)
            self.loads.setItem(r, 1, QtWidgets.QTableWidgetItem(x.get("case") or ""))
        lay.addWidget(self.loads)

        lay.addWidget(_label("组合：各工况乘系数后叠加；系数由人给，要写出处（标准与条款，或“用户指定”）"))
        self.combos = _table(["编号", "系数（工况=系数, …）", "出处"])
        for c in self.cur["combinations"]:
            self._add_combo(c)
        lay.addWidget(self.combos)
        b = QtWidgets.QPushButton(T("加组合"))
        b.clicked.connect(lambda: self._add_combo({"id": f"c{self.combos.rowCount() + 1}", "factors": {}}))
        lay.addWidget(b)

        # 细则-F4 PR ④：连接单元（弹簧、衬套、轴承、关节）。面在三维视图里选，点“取选中的面”；另一侧空着 = 接地
        lay.addWidget(_label("连接（弹簧、衬套、轴承、关节）：两侧各选一组面；另一侧空着 = 接地。参数写成 名字=值，用分号隔开；"
                             "刚度没有缺省值（轴承不写径向刚度 = 理想刚性）"))
        self.links = _table(["类型", "一侧", "另一侧（空 = 接地）", "参数"])
        self.links.setObjectName("fapLinks")
        for lk in self.cur.get("links") or []:
            self._add_link(lk)
        lay.addWidget(self.links)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加连接", lambda: self._add_link({"kind": "spring"})),
                         ("删所选连接", lambda: self.links.removeRow(self.links.currentRow())),
                         ("取选中的面 → 一侧", lambda: self._pick(1)), ("取选中的面 → 另一侧", lambda: self._pick(2)),
                         ("另一侧接地", lambda: self._set_side(self.links.currentRow(), 2, None))):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        # 细则-F11 PR ⑤：温度（按面温度、整体温度变化、带入热分析温度场）与参考温度
        lay.addWidget(_label("温度（没有就留空）：按面温度选面填 ℃；整体均匀温度变化选零件上任一面、填 K；温度场填热分析结果文件"
                             "（相对算例文件）和“| 分析步编号”。其余节点的温度由稳态热传导插值"))
        self.temps = _table(["类型", "零件 / 面", "数值", "工况编号"])
        self.temps.setObjectName("fapTemps")
        for t in self.cur.get("temps") or []:
            self._add_temp(t)
        lay.addWidget(self.temps)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加温度", lambda: self._add_temp({"kind": "face_temperature"})),
                         ("删所选温度", lambda: self.temps.removeRow(self.temps.currentRow())),
                         ("取选中的面 → 温度", self._pick_temp)):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addWidget(_label("参考温度（无应力，℃；空 = 20）："))
        rt = self.cur.get("reference_temperature_c")
        self.ref_temp = QtWidgets.QLineEdit("" if rt is None else f"{rt:g}")
        self.ref_temp.setObjectName("fapRefTemp")
        row.addWidget(self.ref_temp)
        lay.addLayout(row)

        # 细则-F11 PR ⑤（9.3）：截面合力探针——过这组面传过来的合力与对面形心的力矩
        lay.addWidget(_label("截面合力探针（没有就留空）：选一组面，报过这组面传过来的合力与对面形心的力矩"))
        self.probes = _table(["编号", "零件 / 面"])
        self.probes.setObjectName("fapProbes")
        for pr in self.cur.get("probes") or []:
            self._add_probe(pr)
        lay.addWidget(self.probes)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加探针", lambda: self._add_probe({"id": f"sec{self.probes.rowCount() + 1}"})),
                         ("删所选探针", lambda: self.probes.removeRow(self.probes.currentRow())),
                         ("取选中的面 → 探针", self._pick_probe)):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        # 细则-F13 PR ⑥（9.2）：应力线性化——在壁面上点一点，沿壁厚分成薄膜、弯曲、峰值
        lay.addWidget(_label("应力线性化（压力容器；没有就留空）：在三维视图里点壁面上的一点，程序沿壁厚找到对面，把应力分成薄膜、弯曲、峰值。"
                             "分类和许用应力 S 由人按所用规范给，不给就只出数值、不判"))
        self.lines = _table(["编号", "零件 / 面 / 点 mm", "应力分类", "许用应力 S（MPa）"])
        self.lines.setObjectName("fapLines")
        for ln in self.cur.get("lines") or []:
            self._add_line(ln)
        lay.addWidget(self.lines)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加线性化", lambda: self._add_line({"id": f"scl{self.lines.rowCount() + 1}"})),
                         ("删所选线性化", lambda: self.lines.removeRow(self.lines.currentRow())),
                         ("取选中的点 → 线性化", self._pick_line)):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        # 细则-F16：裂纹
        lay.addWidget(_label("裂纹（没有就留空）：在三维视图里点表面上的位置（角裂纹点棱边）。深度、半长要写依据；断裂韧度要写出处，不填就只给应力强度因子、不下结论。"
                             "裂纹面方向不写时，自动取垂直于最大拉应力"))
        self.cracks = _table(["编号", "零件 / 位置 mm", "形状", "尺寸（深 a mm=; 半长 c mm=; 尺寸依据=）", "断裂性能（断裂韧度=; 韧度出处=; 扩展数据库=）"])
        self.cracks.setObjectName("fapCracks")
        for c in self.cur.get("cracks") or []:
            self._add_crack(c)
        for c, w in ((1, 200), (2, 160), (3, 280), (4, 280)):
            self.cracks.setColumnWidth(c, w)
        lay.addWidget(self.cracks)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加裂纹", lambda: self._add_crack({"id": f"k{self.cracks.rowCount() + 1}"})),
                         ("删所选裂纹", lambda: self.cracks.removeRow(self.cracks.currentRow())),
                         ("取选中的点 → 裂纹", self._pick_crack), ("裂纹扩展数据库…", self._show_growth_library)):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        # 细则-F19：远端点、附加质量、弹性支承
        lay.addWidget(_label("远端点与附加质量：力或约束作用在面以外的一点、没有画出来的电机减速器（质量、质心、转动惯量）、弹性支承。"
                             "连接方式：刚性 = 这些面连成一整块（装着厚法兰）；柔性 = 面可以变形，不增加刚度"))
        self.remote = _table(["类型", "零件 / 面", "参数"])
        self.remote.setObjectName("fapRemote")
        for x in self.cur.get("remote") or []:
            self._add_remote(x)
        for c, w in ((0, 240), (1, 180), (2, 420)):
            self.remote.setColumnWidth(c, w)
        lay.addWidget(self.remote)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加一行远端点", lambda: self._add_remote({"kind": "remote_displacement"})),
                         ("删所选行", lambda: self.remote.removeRow(self.remote.currentRow())),
                         ("取选中的面 → 远端点表", self._pick_remote)):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        # 细则-F18：转子——装在轴上的盘、轴承的两向刚度与阻尼、不平衡量
        lay.addWidget(_label("转子（配“转子动力学”分析步；没有就留空）：轴承先在上面的“连接”表里加。没有画出来的盘、齿轮填质量和两个转动惯量；"
                             "不平衡量填了就出振幅曲线。轴承两个方向刚度不同或有阻尼时，在这里补一行，选同一个轴颈面"))
        self.rotor = _table(["类型", "零件 / 面", "参数"])
        self.rotor.setObjectName("fapRotor")
        for x in self.cur.get("rotor") or []:
            self._add_rotor(x)
        for c, w in ((0, 240), (1, 180), (2, 420)):
            self.rotor.setColumnWidth(c, w)
        lay.addWidget(self.rotor)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加一行转子参数", lambda: self._add_rotor({"kind": "attachment"})),
                         ("删所选行", lambda: self.rotor.removeRow(self.rotor.currentRow())),
                         ("取选中的面 → 转子表", self._pick_rotor)):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        # 细则-F11 PR ⑤：疲劳设置。表面、尺寸系数查表由人定，程序不给缺省值
        lay.addWidget(_label("疲劳（不算就选“不算疲劳”）：表面系数、尺寸系数查表由人定，程序不给缺省值；"
                             "正负交替、从零到最大用分析步的结果（空 = 第一个静力步），两个工况之间交替写两个工况编号；变幅写载荷块乘在哪个工况上，"
                             "次数填整组载荷块要重复多少遍"))
        fat = self.cur.get("fatigue") or {}
        row = QtWidgets.QHBoxLayout()
        self.fat_loading = _combo([(k, T(v)) for k, v in S.FATIGUE_LOADINGS.items()], fat.get("loading") or "")
        self.fat_loading.setObjectName("fapFatigueLoading")
        row.addWidget(self.fat_loading)
        self.fat_fields = {}
        for key, label, val in (("from", "分析步或两个工况（逗号隔开）", fat.get("step") or (fat.get("history") or {}).get("case") or ", ".join(fat.get("cases") or [])),
                                ("cycles_required", "要求次数", fat.get("cycles_required") or fat.get("repeats_required")),
                                ("surface_factor", "表面系数", fat.get("surface_factor")),
                                ("size_factor", "尺寸系数", fat.get("size_factor"))):
            row.addWidget(_label(T(label) + "："))
            e = QtWidgets.QLineEdit("" if val in (None, "") else (val if isinstance(val, str) else f"{val:g}"))
            e.setObjectName(f"fapFatigue_{key}")
            self.fat_fields[key] = e
            row.addWidget(e)
        lay.addLayout(row)
        self._fatigue_ui(lay, fat)

        lay.addWidget(_label("分析步：参数写成 名字=值，用分号隔开；阻尼比、频率范围、时间、谱没有缺省值，要填"))
        self.steps = _table(["编号", "类型", "参数"])
        for s in self.cur["steps"]:
            self._add_step(s)
        lay.addWidget(self.steps)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton(T("加分析步"))
        b.clicked.connect(lambda: self._add_step({"id": f"s{self.steps.rowCount() + 1}", "type": "static"}))
        row.addWidget(b)
        b = QtWidgets.QPushButton(T("删所选分析步"))
        b.clicked.connect(lambda: self.steps.removeRow(self.steps.currentRow()))
        row.addWidget(b)
        lay.addLayout(row)
        self._stages_ui(lay)

        row = QtWidgets.QHBoxLayout()                 # 细则-F3：大模型在界面里调网格；算前会估计耗时与内存，超过 1 分钟先问
        row.addWidget(_label("网格尺寸（mm，空 = 自动：包络对角线 / 30）："))
        self.mesh_size = QtWidgets.QLineEdit("" if self.cur.get("mesh_size_mm") is None else f"{self.cur['mesh_size_mm']:g}")
        self.mesh_size.setObjectName("fapMeshSize")
        row.addWidget(self.mesh_size)
        row.addWidget(_label("单元："))
        self.mesh_element = QtWidgets.QComboBox()             # 细则-F5：板、型材这类能扫掠的零件可选六面体
        self.mesh_element.setObjectName("fapMeshElement")
        for k, v in S.MESH_ELEMENTS.items():
            self.mesh_element.addItem(T(v), k)
        self.mesh_element.setCurrentIndex(max(0, self.mesh_element.findData(self.cur.get("mesh_element", "tet"))))
        self.mesh_element.setToolTip(T("扫掠六面体只用于一个截面直线拉伸出来的零件（板、型材、轴段）；不能扫掠的照旧用四面体，"
                                        "结果里写明原因。六面体这一版接线性静力、模态、屈曲"))
        row.addWidget(self.mesh_element)
        row.addWidget(_label("壳单元："))
        self.shell_element = QtWidgets.QComboBox()            # 细则-F5b 决定 1：壳可选 S8R
        self.shell_element.setObjectName("fapShellElement")
        for k, v in S.SHELL_ELEMENTS.items():
            self.shell_element.addItem(T(v), k)
        self.shell_element.setCurrentIndex(max(0, self.shell_element.findData(self.cur.get("shell_element", "S6"))))
        self.shell_element.setToolTip(T("只用于壳：S8R 四边形在规则的板上更准，结果分上、中、下三层表面"))
        self.shell_element.setEnabled(any(p.get("kind") == "shell" for p in self.cur["parts"]))
        row.addWidget(self.shell_element)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()                         # 细则-F14 决定 4：按误差自动加密
        ad = self.cur.get("mesh_adaptive")
        self.adaptive = QtWidgets.QCheckBox(T("按误差自动加密"))
        self.adaptive.setObjectName("fapAdaptive")
        self.adaptive.setChecked(ad is not None)
        self.adaptive.setToolTip(T("只用于线性静力、四面体、没有接触的模型：算完估计每处的误差，只在误差大的地方加密，直到总误差达到目标。"
                                   "代替三层网格收敛核查"))
        row.addWidget(self.adaptive)
        row.addWidget(_label("目标误差 %："))
        self.adaptive_target = QtWidgets.QLineEdit(f"{100 * (ad or {}).get('target_error_ratio', 0.05):g}")
        self.adaptive_target.setObjectName("fapAdaptiveTarget")
        row.addWidget(self.adaptive_target)
        row.addWidget(_label("最多加密几轮："))
        self.adaptive_rounds = QtWidgets.QLineEdit(str((ad or {}).get("max_rounds", 4)))
        self.adaptive_rounds.setObjectName("fapAdaptiveRounds")
        row.addWidget(self.adaptive_rounds)
        lay.addLayout(row)
        self.hint = QtWidgets.QLabel("")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        self.ok = QtWidgets.QPushButton(T("应用"))
        self.ok.clicked.connect(self.apply)
        lay.addWidget(self.ok)
        self.info = QtWidgets.QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)

    def _set_spec(self, r: int, text: str, data) -> None:
        """橡胶、蠕变、长期模量的参数写进“参数”一栏；拟合用的试验数据跟着这一格走"""
        it = QtWidgets.QTableWidgetItem(text)
        it.setData(256, data)
        it.setToolTip(text)
        self.parts.setItem(r, 3, it)
        self.parts.setColumnWidth(3, 320)                     # 参数写在这一栏：拉宽、滚到眼前
        self.parts.scrollToItem(it)

    def _show_model_hint(self, kind: str) -> None:
        if kind in M.PARAMS:
            names = [label for _k, label, _t in M.PARAMS[kind]]
            self.hint.setText(T(f"{S.PLASTIC_NAMES[kind]}可写的参数：") + T("；").join(T(n) for n in names))
            self.info.setText(T("参数写成 名字=值，用分号隔开；橡胶、蠕变也可以点“由试验数据拟合”"))
            if kind in ("orthotropic", "layup"):
                from analysis.common import ortho

                self.info.setText(T("参数写成 名字=值，用分号隔开。碳纤维库里有：") + "、".join(m["id"] for m in ortho.all_materials())
                                  + T("；选了库就不用写弹性常数和强度。角度从下层写到上层，如 0/45/-45/90"))

    def _open_fit(self) -> None:
        r = self.parts.currentRow()
        r = 0 if r < 0 and self.parts.rowCount() == 1 else r
        kind = self.parts.cellWidget(r, 2).currentData() if r >= 0 else None
        if kind not in ("hyperelastic", "creep"):
            self.info.setText(T("先在零件表里选一行，把材料模型选成超弹性或蠕变"))
            return
        from freecad_addon.gui import fem_fit_dialog

        fem_fit_dialog.open_dialog(kind, FreeCADGui.getMainWindow(), lambda text, data, r=r: self._set_spec(r, text, data))

    def _add_case(self, c: dict) -> None:
        r = self.cases.rowCount()
        self.cases.insertRow(r)
        self.cases.setItem(r, 0, QtWidgets.QTableWidgetItem(c["id"]))
        self.cases.setItem(r, 1, QtWidgets.QTableWidgetItem(c.get("name") or ""))
        self.cases.setCellWidget(r, 2, _combo([(k, T(v)) for k, v in S.CASE_NAMES.items()], c.get("kind")))

    def _add_combo(self, c: dict) -> None:
        r = self.combos.rowCount()
        self.combos.insertRow(r)
        self.combos.setItem(r, 0, QtWidgets.QTableWidgetItem(c["id"]))
        self.combos.setItem(r, 1, QtWidgets.QTableWidgetItem(", ".join(f"{k}={v:g}" for k, v in (c.get("factors") or {}).items())))
        self.combos.setItem(r, 2, QtWidgets.QTableWidgetItem(c.get("basis") or ""))

    def _fatigue_ui(self, lay, fat: dict) -> None:
        """应变寿命的选项、载荷块表、导入历程、一句话起草（细则-F25）"""
        row = QtWidgets.QHBoxLayout()
        self.fat_method = _combo([(k, T(v)) for k, v in FG.METHODS.items()], fat.get("method") or "stress_life")
        self.fat_method.setObjectName("fapFatigueMethod")
        row.addWidget(self.fat_method)
        self.fat_mean = _combo([(k, T(v)) for k, v in FG.MEANS.items()], fat.get("mean_stress") or "morrow")
        self.fat_mean.setObjectName("fapFatigueMean")
        row.addWidget(self.fat_mean)
        self.fat_estimate = QtWidgets.QCheckBox(T("材料没有循环性能时按抗拉强度估算（寿命只供参考，结论最高是“未知”）"))
        self.fat_estimate.setObjectName("fapFatigueEstimate")
        self.fat_estimate.setChecked(bool(fat.get("estimate_cyclic")))
        row.addWidget(self.fat_estimate)
        lay.addLayout(row)
        self.fat_method.currentIndexChanged.connect(lambda *_: self._fatigue_enable())
        self.fat_loading.currentIndexChanged.connect(lambda *_: self._fatigue_enable())

        self.fat_box = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(self.fat_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(_label("载荷块：每行一级，系数乘在工况的载荷上（1 = 按设好的大小，负数 = 反方向），次数是每遍里的次数。例如一遍 = 一天：启停 1 到 0 共 20 次"))
        self.fat_blocks = _table(["名称", "最大系数", "最小系数", "每遍次数"])
        self.fat_blocks.setObjectName("fapFatigueBlocks")
        for x in FG.rows(fat):
            self._add_block(x)
        box.addWidget(self.fat_blocks)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("加一级载荷", lambda: self._add_block({})), ("删所选的一级", lambda: self.fat_blocks.removeRow(self.fat_blocks.currentRow())),
                         ("导入历程（CSV）…", lambda: self._import_history()), ("不用导入的历程", lambda: self._set_channels(None))):
            b = QtWidgets.QPushButton(T(text))
            b.clicked.connect(fn)
            row.addWidget(b)
        box.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.fat_say = QtWidgets.QLineEdit()
        self.fat_say.setObjectName("fapFatigueSay")
        self.fat_say.setPlaceholderText(T("例如：每天启停 20 次，每次过载两下到 1.5 倍，要用 10 年"))
        row.addWidget(self.fat_say)
        self.fat_ai = QtWidgets.QPushButton(T("AI 排载荷谱"))
        self.fat_ai.setObjectName("fapFatigueAi")
        self.fat_ai.clicked.connect(self._draft_fatigue)
        row.addWidget(self.fat_ai)
        box.addLayout(row)
        self.fat_info = QtWidgets.QLabel("")
        self.fat_info.setWordWrap(True)
        box.addWidget(self.fat_info)
        lay.addWidget(self.fat_box)
        h = fat.get("history") or {}
        self._set_channels(h if h.get("channels") else None)
        self._fatigue_enable()

    def _fatigue_enable(self) -> None:
        strain = self.fat_method.currentData() == "strain_life"
        self.fat_mean.setEnabled(strain)
        self.fat_estimate.setEnabled(strain)
        self.fat_box.setVisible(self.fat_loading.currentData() == "history")

    def _add_block(self, x: dict) -> None:
        r = self.fat_blocks.rowCount()
        self.fat_blocks.insertRow(r)
        for c, k in enumerate(FG.COLS):
            self.fat_blocks.setItem(r, c, QtWidgets.QTableWidgetItem(x.get(k) or ""))
        self.fat_blocks.resizeColumnsToContents()

    def _block_rows(self) -> list[dict]:
        return [{k: _text(self.fat_blocks, r, c) for c, k in enumerate(FG.COLS)} for r in range(self.fat_blocks.rowCount())]

    def _case_ids(self) -> list[str]:
        return [x for x in (_text(self.cases, r, 0) for r in range(self.cases.rowCount())) if x]

    def _set_channels(self, h: dict | None) -> None:
        self.fat_channels = h
        self.fat_info.setText(FG.channel_lines(h))

    def _import_history(self, path: str | None = None) -> None:
        """选一个 CSV 导入；导入后载荷块表清空（两样只能留一样）"""
        if path is None:
            path = QtWidgets.QFileDialog.getOpenFileName(None, T("导入载荷历程"), "", "CSV (*.csv *.txt)")[0]
        if not path:
            return
        try:
            h = FG.read_csv(path, self._case_ids())
        except (FG.HistoryError, OSError) as e:
            self.fat_info.setText(T(f"没有导入：{e}"))
            return
        self.fat_blocks.setRowCount(0)
        self._set_channels(h)

    def _draft_fatigue(self) -> None:
        """一句话排载荷谱：AI 拆句子，程序读数、相乘、折算，填进表里；不应用、不计算"""
        import os

        from freecad_addon.fc import fem_flow as F
        from freecad_addon.gui.fem_commands import _in_background

        text = self.fat_say.text()
        try:
            if not text.strip():
                raise FG.HistoryError("先写一句话：平时怎么受载、每天几次、要用多久")
            cfg = self.config(fatigue=False)                  # 疲劳这一栏还没填完，不该挡住起草
            if not cfg["load_cases"]:
                raise FG.HistoryError("先在上面的工况表里分好工况，并给每个载荷指定工况：载荷块乘在工况上")
            F._pro(feature="AI 一句话起草")
            model, client = SG.model_of(self.analysis, cfg), F.llm_client()
        except Exception as e:  # noqa: BLE001 — 显示给人
            self.fat_info.setText(T(f"没有起草：{e}"))
            return
        self.fat_ai.setEnabled(False)
        self.fat_info.setText(T("正在请 AI 起草、程序核对……"))

        def done(r):
            self.fat_ai.setEnabled(True)
            if isinstance(r, Exception):
                self.fat_info.setText(T(f"没有起草：{r}"))
                return
            if r["blocks"]:
                self.fat_channels = None
                self.fat_blocks.setRowCount(0)
                for x in FG.rows({"history": {"blocks": r["blocks"]}}):
                    self._add_block(x)
                self.fat_fields["from"].setText(r["blocks"][0]["case"])
                self.fat_fields["cycles_required"].setText(f"{r['repeats']:.10g}")
            head = [T("【AI 回复来自录制回放（FAP_LLM_REPLAY），不是这次真实调用】")] if os.environ.get("FAP_LLM_REPLAY") else []
            self.fat_info.setText("\n".join(head + FG.draft_lines(r)))

        _in_background(lambda: FG.draft(text, model, client), done)

    def _stages_ui(self, lay) -> None:
        """分步加载（细则-F24）：表 + 一句话起草"""
        lay.addWidget(_label("分步加载：有接触、螺栓时，先压紧还是先推，结果不一样。每行一步，系数是这一步结束时各工况的总量（1 = 按设好的大小加足，"
                             "没写 = 撤掉）；强制位移的系数空着 = 1。螺栓在第一步之前拧好。不分步就空着"))
        self.stages = _table(["分析步", "编号", "名称", "系数（工况=系数, …）", "强制位移的系数"])
        self.stages.setObjectName("fapStages")
        for x in SG.rows(self.cur["steps"]):
            self._add_stage(x)
        lay.addWidget(self.stages)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton(T("加一步加载"))
        b.clicked.connect(lambda: self._add_stage({"id": f"p{self.stages.rowCount() + 1}"}))
        row.addWidget(b)
        b = QtWidgets.QPushButton(T("删所选的一步"))
        b.clicked.connect(lambda: self.stages.removeRow(self.stages.currentRow()))
        row.addWidget(b)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.stage_say = QtWidgets.QLineEdit()
        self.stage_say.setObjectName("fapStageSay")
        self.stage_say.setPlaceholderText(T("例如：先压紧，再横推到 1.5 倍，最后松开"))
        row.addWidget(self.stage_say)
        self.stage_ai = QtWidgets.QPushButton(T("AI 排顺序"))
        self.stage_ai.setObjectName("fapStageAi")
        self.stage_ai.clicked.connect(self._draft_stages)
        row.addWidget(self.stage_ai)
        lay.addLayout(row)
        self.stage_info = QtWidgets.QLabel("")
        self.stage_info.setWordWrap(True)
        self.stage_info.setVisible(False)
        lay.addWidget(self.stage_info)

    def _add_stage(self, x: dict) -> None:
        r = self.stages.rowCount()
        self.stages.insertRow(r)
        for c, k in enumerate(("step", "id", "name", "factors", "move")):
            self.stages.setItem(r, c, QtWidgets.QTableWidgetItem(x.get(k) or (self._static_step() if k == "step" else "")))
        self.stages.resizeColumnsToContents()                # 英文表头长，缺省列宽显示不全

    def _static_step(self) -> str:
        ids = [_text(self.steps, r, 0) for r in range(self.steps.rowCount()) if self.steps.cellWidget(r, 1).currentData() == "static"]
        return ids[0] if ids else ""

    def _stage_rows(self) -> list[dict]:
        return [{k: _text(self.stages, r, c) for c, k in enumerate(("step", "id", "name", "factors", "move"))} for r in range(self.stages.rowCount())]

    def _draft_stages(self) -> None:
        """一句话排顺序：AI 提议、程序核对、填进表里；不应用、不计算"""
        import os

        from freecad_addon.fc import fem_flow as F
        from freecad_addon.gui.fem_commands import _in_background

        self.stage_info.setVisible(True)
        text = self.stage_say.text()
        try:
            if not text.strip():
                raise SG.StageError("先写一句话：先加什么、再加什么、最后撤什么")
            rows = self._stage_rows()
            self.stages.setRowCount(0)                        # 旧的行可能写错了，不该挡住重新起草
            try:
                cfg = self.config()
            finally:
                for x in rows:
                    self._add_stage(x)
            if not cfg["load_cases"]:
                raise SG.StageError("先在上面的工况表里分好工况，并给每个载荷指定工况：分步加载按工况加、撤")
            F._pro(feature="AI 一句话起草")
            model, client = SG.model_of(self.analysis, cfg), F.llm_client()
        except Exception as e:  # noqa: BLE001 — 显示给人
            self.stage_info.setText(T(f"没有起草：{e}"))
            return
        self.stage_ai.setEnabled(False)
        self.stage_info.setText(T("正在请 AI 起草、程序核对……"))

        def done(r):
            self.stage_ai.setEnabled(True)
            if isinstance(r, Exception):
                self.stage_info.setText(T(f"没有起草：{r}"))
                return
            if r["stages"]:
                step = self._static_step()
                self.stages.setRowCount(0)
                for x in SG.rows([{"id": step, "stages": r["stages"]}]):
                    self._add_stage(x)
            head = [T("【AI 回复来自录制回放（FAP_LLM_REPLAY），不是这次真实调用】")] if os.environ.get("FAP_LLM_REPLAY") else []
            self.stage_info.setText("\n".join(head + SG.draft_lines(r)))

        _in_background(lambda: SG.draft(text, model, client), done)

    def _add_step(self, s: dict) -> None:
        r = self.steps.rowCount()
        self.steps.insertRow(r)
        self.steps.setItem(r, 0, QtWidgets.QTableWidgetItem(s["id"]))
        box = _combo([(k, T(v)) for k, v in S.STEP_NAMES.items()], S.step_kind(s))
        box.currentIndexChanged.connect(lambda _i, b=box: self._show_hint(b.currentData()))
        self.steps.setCellWidget(r, 1, box)
        self.steps.setItem(r, 2, QtWidgets.QTableWidgetItem(S.format_params(s)))

    def _add_link(self, lk: dict) -> None:
        r = self.links.rowCount()
        self.links.insertRow(r)
        box = _combo([(k, T(S.LINK_NAMES[k])) for k in S.LINK_KINDS], lk.get("kind"))
        box.setProperty("fapName", lk.get("name") or "")
        box.setProperty("fapId", lk.get("id") or "")
        box.currentIndexChanged.connect(lambda _i, b=box: self._show_link_hint(b.currentData()))
        self.links.setCellWidget(r, 0, box)
        self._set_side(r, 1, lk.get("a"))
        self._set_side(r, 2, lk.get("b"))
        self.links.setItem(r, 3, QtWidgets.QTableWidgetItem(
            S.format_params(lk.get("params") or {}, S.LINK_PARAMS, lk.get("kind") or "spring")))
        self.links.setCurrentCell(r, 3)
        self._show_link_hint(lk.get("kind") or "spring")

    def _add_temp(self, t: dict) -> None:
        r = self.temps.rowCount()
        self.temps.insertRow(r)
        box = _combo([(k, T(v)) for k, v in S.TEMP_NAMES.items()], t.get("kind"))
        box.setProperty("fapName", t.get("name") or "")
        self.temps.setCellWidget(r, 0, box)
        self._set_temp_side(r, t.get("side"))
        self.temps.setItem(r, 2, QtWidgets.QTableWidgetItem(t.get("value") or ""))
        self.temps.setItem(r, 3, QtWidgets.QTableWidgetItem(t.get("case") or ""))
        self.temps.setCurrentCell(r, 2)

    def _set_temp_side(self, r: int, side) -> None:
        if r < 0:
            return
        text = ""
        if side:
            import FreeCAD

            o = FreeCAD.ActiveDocument.getObject(side["part"]) if FreeCAD.ActiveDocument else None
            text = f"{o.Label if o else side['part']}: {', '.join(side.get('faces') or [])}"
        it = QtWidgets.QTableWidgetItem(text)
        it.setData(256, side)
        it.setFlags(it.flags() & ~_editable_flag())
        self.temps.setItem(r, 1, it)

    def _pick_temp(self) -> None:
        r = self.temps.currentRow()
        if r < 0:
            self.info.setText(T("先在温度表里选一行（或点“加温度”）"))
            return
        sel = self._selected_faces()
        if sel is None:
            return
        self._set_temp_side(r, sel)
        self.info.setText("")

    def _add_probe(self, pr: dict) -> None:
        r = self.probes.rowCount()
        self.probes.insertRow(r)
        self.probes.setItem(r, 0, QtWidgets.QTableWidgetItem(pr.get("id") or ""))
        self._set_probe_side(r, pr.get("side"))
        self.probes.setCurrentCell(r, 0)

    def _set_probe_side(self, r: int, side) -> None:
        text = ""
        if side:
            import FreeCAD

            o = FreeCAD.ActiveDocument.getObject(side["part"]) if FreeCAD.ActiveDocument else None
            text = f"{o.Label if o else side['part']}: {', '.join(side.get('faces') or [])}"
        it = QtWidgets.QTableWidgetItem(text)
        it.setData(256, side)
        it.setFlags(it.flags() & ~_editable_flag())
        self.probes.setItem(r, 1, it)

    def _pick_probe(self) -> None:
        r = self.probes.currentRow()
        if r < 0:
            self.info.setText(T("先在探针表里选一行（或点“加探针”）"))
            return
        sel = self._selected_faces()
        if sel is None:
            return
        self._set_probe_side(r, sel)
        self.info.setText("")

    def _add_line(self, ln: dict) -> None:
        r = self.lines.rowCount()
        self.lines.insertRow(r)
        self.lines.setItem(r, 0, QtWidgets.QTableWidgetItem(ln.get("id") or ""))
        self._set_line_point(r, ln.get("side"), ln.get("point_mm"), ln.get("extra"))
        self.lines.setCellWidget(r, 2, _combo([(k, T(v)) for k, v in S.LINE_CATEGORIES.items()], ln.get("category") or ""))
        v = ln.get("allowable_mpa")
        self.lines.setItem(r, 3, QtWidgets.QTableWidgetItem("" if v is None else f"{v:g}"))
        self.lines.setCurrentCell(r, 0)

    def _set_line_point(self, r: int, side, point, extra=None) -> None:
        text = ""
        if side and point:
            import FreeCAD

            o = FreeCAD.ActiveDocument.getObject(side["part"]) if FreeCAD.ActiveDocument else None
            text = f"{o.Label if o else side['part']}: {side['faces'][0]} ({', '.join(f'{x:.4g}' for x in point)})"
        it = QtWidgets.QTableWidgetItem(text)
        it.setData(256, {"side": side, "point_mm": point, "extra": extra or {}} if side and point else None)
        it.setFlags(it.flags() & ~_editable_flag())
        self.lines.setItem(r, 1, it)

    def _pick_line(self) -> None:
        r = self.lines.currentRow()
        if r < 0:
            self.info.setText(T("先在线性化表里选一行（或点“加线性化”）"))
            return
        for x in FreeCADGui.Selection.getSelectionEx():
            for name, p in zip(x.SubElementNames, x.PickedPoints, strict=False):
                if name.startswith("Face"):
                    self._set_line_point(r, {"part": x.Object.Name, "faces": [name]}, [round(float(c), 6) for c in (p.x, p.y, p.z)])
                    self.info.setText("")
                    return
        self.info.setText(T("没有取到点：在三维视图里直接点壁面上的一点（在模型树里选不带位置）"))

    def _add_crack(self, c: dict) -> None:
        r = self.cracks.rowCount()
        self.cracks.insertRow(r)
        self.cracks.setItem(r, 0, QtWidgets.QTableWidgetItem(c.get("id") or ""))
        self._set_crack_point(r, c.get("part"), c.get("point_mm"))
        box = _combo([(k, T(v)) for k, v in CR.SHAPES.items()], c.get("shape") or "surface")
        box.currentIndexChanged.connect(lambda _i: self._show_crack_hint())
        self.cracks.setCellWidget(r, 2, box)
        self.cracks.setItem(r, 3, QtWidgets.QTableWidgetItem(CR.crack_text(c.get("crack") or {})))
        self.cracks.setItem(r, 4, QtWidgets.QTableWidgetItem(CR.fracture_text(c.get("fracture"))))
        self.cracks.setCurrentCell(r, 0)

    def _show_crack_hint(self) -> None:
        self.hint.setText("\n".join(T(f"{CR.NAMES[k]}可写的参数：") + T("；").join(T(n) for _k, n, _t in CR.PARAMS[k]) for k in ("crack", "fracture")))

    def _show_growth_library(self) -> None:
        from analysis.common import crack_growth as CG

        self.hint.setText("\n".join(f"{m['id']}: {T(m['name'])}; {T(m['conditions'])}; " + T("散布带上限（偏安全）" if m["basis"] == "upper_bound" else "平均线")
                                    for m in CG.all_entries()))

    def _set_crack_point(self, r: int, part, point) -> None:
        text = ""
        if part and point:
            import FreeCAD

            o = FreeCAD.ActiveDocument.getObject(part) if FreeCAD.ActiveDocument else None
            text = f"{o.Label if o else part}: ({', '.join(f'{x:.4g}' for x in point)})"
        it = QtWidgets.QTableWidgetItem(text)
        it.setData(256, {"part": part, "point_mm": point} if part and point else None)
        it.setFlags(it.flags() & ~_editable_flag())
        self.cracks.setItem(r, 1, it)

    def _pick_crack(self) -> None:
        r = self.cracks.currentRow()
        if r < 0:
            self.info.setText(T("先在裂纹表里选一行（或点“加裂纹”）"))
            return
        want = "Edge" if self.cracks.cellWidget(r, 2).currentData() == "corner" else "Face"
        for x in FreeCADGui.Selection.getSelectionEx():
            for name, p in zip(x.SubElementNames, x.PickedPoints, strict=False):
                if name.startswith(want):
                    self._set_crack_point(r, x.Object.Name, [round(float(c), 6) for c in (p.x, p.y, p.z)])
                    self.info.setText("")
                    return
        self.info.setText(T("没有取到点：角裂纹要点棱边，其他裂纹点表面（在模型树里选不带位置）"))

    def _add_remote(self, x: dict) -> None:
        r = self.remote.rowCount()
        self.remote.insertRow(r)
        box = _combo([(k, T(v)) for k, v in RM.KINDS.items()], x.get("kind"))
        box.currentIndexChanged.connect(lambda _i, b=box: self._show_remote_hint(b.currentData()))
        self.remote.setCellWidget(r, 0, box)
        self._set_table_side(self.remote, r, x.get("side"))
        it = QtWidgets.QTableWidgetItem(RM.params_text(x["kind"], x.get("params")))
        it.setData(256, x.get("name"))
        self.remote.setItem(r, 2, it)
        self.remote.setCurrentCell(r, 2)
        self._show_remote_hint(x["kind"])

    def _show_remote_hint(self, kind: str) -> None:
        self.hint.setText(T(f"{RM.KINDS[kind]}可写的参数：") + T("；").join(T(n) for _k, n, _t in RM.PARAMS[kind]))

    def _pick_remote(self) -> None:
        r = self.remote.currentRow()
        if r < 0:
            self.info.setText(T("先在远端点表里选一行（或点“加一行远端点”）"))
            return
        sel = self._selected_faces()
        if sel is None:
            return
        self._set_table_side(self.remote, r, sel)
        self.info.setText("")

    def _add_rotor(self, x: dict) -> None:
        r = self.rotor.rowCount()
        self.rotor.insertRow(r)
        box = _combo([(k, T(v)) for k, v in RO.KINDS.items()], x.get("kind"))
        box.currentIndexChanged.connect(lambda _i, b=box: self._show_rotor_hint(b.currentData()))
        self.rotor.setCellWidget(r, 0, box)
        self._set_rotor_side(r, x.get("side"))
        self.rotor.setItem(r, 2, QtWidgets.QTableWidgetItem(RO.params_text(x["kind"], x.get("params"))))
        self.rotor.setCurrentCell(r, 2)
        self._show_rotor_hint(x["kind"])

    def _show_rotor_hint(self, kind: str) -> None:
        self.hint.setText(T(f"{RO.KINDS[kind]}可写的参数：") + T("；").join(T(n) for _k, n, _t in RO.PARAMS[kind]))

    def _set_rotor_side(self, r: int, side) -> None:
        self._set_table_side(self.rotor, r, side)

    def _set_table_side(self, table, r: int, side) -> None:
        text = ""
        if side:
            import FreeCAD

            o = FreeCAD.ActiveDocument.getObject(side["part"]) if FreeCAD.ActiveDocument else None
            text = f"{o.Label if o else side['part']}: {', '.join(side.get('faces') or [])}"
        it = QtWidgets.QTableWidgetItem(text)
        it.setData(256, side)
        it.setFlags(it.flags() & ~_editable_flag())
        table.setItem(r, 1, it)

    def _pick_rotor(self) -> None:
        r = self.rotor.currentRow()
        if r < 0:
            self.info.setText(T("先在转子表里选一行（或点“加一行转子参数”）"))
            return
        sel = self._selected_faces()
        if sel is None:
            return
        self._set_rotor_side(r, sel)
        self.info.setText("")

    def _selected_faces(self):
        sel = [(x.Object.Name, [n for n in x.SubElementNames if n.startswith("Face")]) for x in FreeCADGui.Selection.getSelectionEx()]
        sel = [(n, f) for n, f in sel if f]
        if len(sel) != 1:
            self.info.setText(T("一侧的面要在同一个零件上：在三维视图里选一个零件上的一个或几个面"))
            return None
        return {"part": sel[0][0], "faces": sel[0][1]}

    def _set_side(self, r: int, col: int, side) -> None:
        if r < 0:
            return
        if side:
            import FreeCAD

            o = FreeCAD.ActiveDocument.getObject(side["part"]) if FreeCAD.ActiveDocument else None
            text = f"{o.Label if o else side['part']}: {', '.join(side['faces'])}"
        else:
            text = T("接地") if col == 2 else ""
        it = QtWidgets.QTableWidgetItem(text)
        it.setData(256, side)
        it.setFlags(it.flags() & ~_editable_flag())
        self.links.setItem(r, col, it)

    def _pick(self, col: int) -> None:
        """三维视图里选中的面 → 当前连接行的一侧 / 另一侧（一侧只能在一个零件上）"""
        r = self.links.currentRow()
        if r < 0:
            self.info.setText(T("先在连接表里选一行（或点“加连接”）"))
            return
        sel = self._selected_faces()
        if sel is None:
            return
        self._set_side(r, col, sel)
        self.info.setText("")

    def _show_link_hint(self, kind: str) -> None:
        names = [label for _k, label, _t in S.LINK_PARAMS.get(kind, ())]
        self.hint.setText(T(f"{S.LINK_NAMES.get(kind, kind)}可写的参数：") + T("；").join(T(n) for n in names))

    def _show_hint(self, kind: str) -> None:
        names = [label for _k, label, _t in S.PARAMS.get(kind, ())]
        self.hint.setText(T(f"{S.STEP_NAMES.get(kind, kind)}可写的参数：") + T("；").join(T(n) for n in names))

    def config(self, *, fatigue: bool = True) -> dict:
        """表格 → fem_setup.apply 的输入。写错的就报 SetupError"""
        parts = []
        for r in range(self.parts.rowCount()):
            model = self.parts.cellWidget(r, 2).currentData()
            p = {"name": self.parts.item(r, 0).data(256), "label": _text(self.parts, r, 0),
                 "material": self.parts.cellWidget(r, 1).currentData() or None, "plasticity": model}
            if model == "curve":
                pts = []
                for pair in [x.strip() for x in _text(self.parts, r, 3).replace("，", ",").split(",") if x.strip()]:
                    try:
                        a, b = pair.split(":")
                        pts.append({"true_stress_mpa": float(a), "plastic_strain": float(b)})
                    except ValueError:
                        raise S.SetupError(f"曲线点“{pair}”要写成 应力:塑性应变") from None
                p["curve"] = {"points": pts, "source": _text(self.parts, r, 4)}
            if model in M.PARAMS:
                it = self.parts.item(r, 3)
                p["spec"] = M.spec_of(model, _text(self.parts, r, 3), _text(self.parts, r, 4), it.data(256) if it else None)
                if model in S.OWN:
                    p["material"] = None
                p["kind"] = self.parts.item(r, 5).data(256) if self.parts.item(r, 5) is not None else "solid"
            if self.parts.item(r, 5) is not None and self.parts.item(r, 5).data(256) == "beam":
                p["section"] = S.parse_section(_text(self.parts, r, 6))
            parts.append(p)
        cases = [{"id": _text(self.cases, r, 0), **({"name": _text(self.cases, r, 1)} if _text(self.cases, r, 1) else {}),
                  "kind": self.cases.cellWidget(r, 2).currentData()} for r in range(self.cases.rowCount()) if _text(self.cases, r, 0)]
        loads = [{"name": self.loads.item(r, 0).data(256), "label": _text(self.loads, r, 0), "case": _text(self.loads, r, 1) or None}
                 for r in range(self.loads.rowCount())]
        combos = []
        for r in range(self.combos.rowCount()):
            if not _text(self.combos, r, 0):
                continue
            f = {}
            for pair in [x.strip() for x in _text(self.combos, r, 1).replace("，", ",").split(",") if x.strip()]:
                try:
                    k, v = pair.split("=")
                    f[k.strip()] = float(v)
                except ValueError:
                    raise S.SetupError(f"组合系数“{pair}”要写成 工况=系数") from None
            combos.append({"id": _text(self.combos, r, 0), "factors": f, "basis": _text(self.combos, r, 2)})
        steps = []
        for r in range(self.steps.rowCount()):
            kind = self.steps.cellWidget(r, 1).currentData()
            steps.append({"id": _text(self.steps, r, 0), **S.step_of(kind, S.parse_params(kind, _text(self.steps, r, 2)))})
        steps = SG.to_steps(steps, self._stage_rows(), [c["id"] for c in cases])
        links = []
        for r in range(self.links.rowCount()):
            box = self.links.cellWidget(r, 0)
            kind = box.currentData()
            a, b = (self.links.item(r, c).data(256) if self.links.item(r, c) else None for c in (1, 2))
            links.append({"name": box.property("fapName") or None, "id": box.property("fapId") or None, "kind": kind,
                          "a": a, "b": b, "params": S.parse_params(kind, _text(self.links, r, 3), S.LINK_PARAMS, S.LINK_NAMES)})
        temps = []
        for r in range(self.temps.rowCount()):
            it = self.temps.item(r, 1)
            temps.append({"name": self.temps.cellWidget(r, 0).property("fapName") or None, "kind": self.temps.cellWidget(r, 0).currentData(),
                          "side": it.data(256) if it else None, "value": _text(self.temps, r, 2), "case": _text(self.temps, r, 3) or None})
        probes = [{"id": _text(self.probes, r, 0), "side": self.probes.item(r, 1).data(256) if self.probes.item(r, 1) else None}
                  for r in range(self.probes.rowCount())]
        lines = []
        for r in range(self.lines.rowCount()):
            at = (self.lines.item(r, 1).data(256) if self.lines.item(r, 1) else None) or {}
            v = _text(self.lines, r, 3)
            try:
                allow = float(v) if v else None
            except ValueError:
                raise S.SetupError(f"许用应力“{v}”不是数") from None
            lines.append({"id": _text(self.lines, r, 0), "side": at.get("side"), "point_mm": at.get("point_mm"), "extra": at.get("extra"),
                          "category": self.lines.cellWidget(r, 2).currentData(), "allowable_mpa": allow})
        cracks = []
        for r in range(self.cracks.rowCount()):
            at = (self.cracks.item(r, 1).data(256) if self.cracks.item(r, 1) else None) or {}
            shape = self.cracks.cellWidget(r, 2).currentData()
            cracks.append({"id": _text(self.cracks, r, 0), "part": at.get("part"), "point_mm": at.get("point_mm"), "shape": shape,
                           "crack": CR.crack_of(_text(self.cracks, r, 3), shape), "fracture": CR.fracture_of(_text(self.cracks, r, 4))})
        remote = []
        for r in range(self.remote.rowCount()):
            kind = self.remote.cellWidget(r, 0).currentData()
            remote.append({"name": self.remote.item(r, 2).data(256), "kind": kind,
                           "side": self.remote.item(r, 1).data(256) if self.remote.item(r, 1) else None, "params": RM.params_of(kind, _text(self.remote, r, 2))})
        rotor = []
        for r in range(self.rotor.rowCount()):
            kind = self.rotor.cellWidget(r, 0).currentData()
            rotor.append({"kind": kind, "side": self.rotor.item(r, 1).data(256) if self.rotor.item(r, 1) else None,
                          "params": RO.params_of(kind, _text(self.rotor, r, 2))})
        rt = self.ref_temp.text().strip()
        try:
            ref_temp = float(rt) if rt else None
        except ValueError:
            raise S.SetupError(f"参考温度“{rt}”不是数") from None
        loading = self.fat_loading.currentData() if fatigue else None
        fatigue = None
        if loading:
            fatigue = {"loading": loading}
            if self.fat_method.currentData() == "strain_life":      # 缺省的应力寿命不写，旧算例不变
                fatigue.update(method="strain_life", mean_stress=self.fat_mean.currentData(), **({"estimate_cyclic": True} if self.fat_estimate.isChecked() else {}))
            src = [x.strip() for x in self.fat_fields["from"].text().replace("，", ",").split(",") if x.strip()]
            if loading == "alternate_cases":
                fatigue["cases"] = src
            elif loading == "history":
                fatigue["history"] = FG.to_history(self._block_rows(), src[0] if src else "", self.fat_channels, [c["id"] for c in cases])
            elif src:
                fatigue["step"] = src[0]
            for key in ("cycles_required", "surface_factor", "size_factor"):
                v = self.fat_fields[key].text().strip()
                try:
                    fatigue["repeats_required" if loading == "history" and key == "cycles_required" else key] = float(v) if v else None
                except ValueError:
                    raise S.SetupError(f"疲劳的“{v}”不是数") from None
        ms = self.mesh_size.text().strip()
        try:
            mesh_size = float(ms) if ms else None
        except ValueError:
            raise S.SetupError(f"网格尺寸“{ms}”不是数") from None
        adaptive = None
        if self.adaptive.isChecked():
            try:
                adaptive = {"target_error_ratio": float(self.adaptive_target.text()) / 100, "max_rounds": int(self.adaptive_rounds.text())}
            except ValueError:
                raise S.SetupError("自动加密的目标误差、轮数要是数") from None
        return {"parts": parts, "load_cases": cases, "loads": loads, "combinations": combos, "steps": steps,
                "mesh_size_mm": mesh_size, "links": links, "mesh_element": self.mesh_element.currentData(),
                "mesh_adaptive": adaptive, "temps": temps, "reference_temperature_c": ref_temp, "fatigue": fatigue, "probes": probes, "lines": lines, "cracks": cracks,
                "rotor": rotor, "remote": remote,
                **({"shell_element": self.shell_element.currentData()} if self.shell_element.isEnabled() else {})}

    def apply(self) -> bool:
        try:
            study = S.apply(self.analysis, self.config())
        except Exception as exc:  # noqa: BLE001 — 显示给人
            self.info.setText(T(f"没有应用：{exc}"))
            return False
        kinds = "、".join(S.STEP_NAMES[S.step_kind(s)] for s in study["steps"])
        self.info.setText(T(f"已写进分析节点：{len(study['bodies'])} 个零件，分析步 {kinds}。下一步点“计算并核查”。"))
        return True

    def accept(self):
        FreeCADGui.Control.closeDialog()
        return True

    def reject(self):
        FreeCADGui.Control.closeDialog()
        return True

    def getStandardButtons(self):
        b = QtWidgets.QDialogButtonBox.Close           # PySide6（FreeCAD 1.1）里是枚举，int() 不认，取 .value
        return int(getattr(b, "value", b))


def show(analysis) -> SetupPanel:
    global _LAST
    _LAST = SetupPanel(analysis)
    FreeCADGui.Control.showDialog(_LAST)
    return _LAST

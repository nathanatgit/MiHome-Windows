# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""二级弹出卡片：窗口内的浮层（不是新窗口，全屏中控下不会被切走）。

同一个浮层承载「设备详情」和「排序设置」。详情按设备规格生成控件：
开关 / 数值滑块 / 枚举按钮 / 动作按钮；写入时控件置灰，云端返回后才算完成。
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSlider, QVBoxLayout, QWidget,
)

from app.core.jobs import PRIORITY_CONTROL
from app.lite.grid import touch_scroll
from app.lite.store import SORT_MODES


class Overlay(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.token = 0  # 每次打开自增，作废上一次未返回的异步回调
        self.panel = QFrame(self)
        self.panel.setObjectName("panel")
        col = QVBoxLayout(self.panel)
        col.setContentsMargins(24, 18, 24, 20)
        head = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("ptitle")
        close = QPushButton("关闭")
        close.clicked.connect(self.hide)
        head.addWidget(self.title, 1)
        head.addWidget(close)
        col.addLayout(head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        touch_scroll(scroll.viewport())
        body = QWidget()
        body.setObjectName("pbody")
        self.lay = QVBoxLayout(body)
        scroll.setWidget(body)
        col.addWidget(scroll, 1)
        self._tall = True
        self.hide()

    def open(self, title: str, tall: bool = True) -> QVBoxLayout:
        self.token += 1
        self.clear()
        self.title.setText(title)
        self._tall = tall
        self._place()
        self.show()
        self.raise_()
        return self.lay

    def clear(self) -> None:
        while self.lay.count():
            item = self.lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                _drop(item.layout())

    def _place(self) -> None:
        w, h = self.width(), self.height()
        pw = min(640, w - 60)
        ph = min(h - 60, 760) if self._tall else min(h - 60, 400)
        self.panel.setGeometry((w - pw) // 2, (h - ph) // 2, pw, ph)

    def resizeEvent(self, e) -> None:
        self._place()

    def mousePressEvent(self, e) -> None:
        if not self.panel.geometry().contains(e.position().toPoint()):
            self.hide()


def _drop(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            _drop(item.layout())


def _opt(text: str, checkable: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setObjectName("opt")
    b.setCheckable(checkable)
    return b


# ---------- 排序 ----------

def open_sort(ov: Overlay, settings: dict, apply) -> None:
    lay = ov.open("排序", tall=False)
    group = QButtonGroup(ov)
    for mode, name in SORT_MODES:
        b = _opt(name, True)
        b.setChecked(settings["sort"] == mode)
        b.clicked.connect(lambda _c=False, m=mode: (settings.__setitem__("sort", m), apply()))
        group.addButton(b)
        lay.addWidget(b)
    desc = _opt("降序", True)
    desc.setChecked(settings["desc"])
    desc.clicked.connect(lambda c: (settings.__setitem__("desc", c), apply()))
    lay.addWidget(desc)
    lay.addStretch(1)


# ---------- 设备详情 ----------

def open_detail(ov: Overlay, svc, jobs, dev) -> None:
    lay = ov.open(dev.name)
    token = ov.token
    note = QLabel("加载中…")
    lay.addWidget(note)

    def alive() -> bool:
        return ov.isVisible() and ov.token == token

    def fail(exc):
        if alive():
            note.setText(str(exc))

    def got_detail(detail):
        if not alive():
            return
        props = [p for p in detail.props if p.writable and
                 (p.value_list or p.type in ("bool", "int", "uint", "float"))]
        names = [p.name for p in props]
        jobs.submit(lambda: svc.read_props(dev.did, names),
                    lambda vals: build(detail, props, vals), fail, priority=PRIORITY_CONTROL)

    def write(widget, name, value, on_error=None):
        """写入期间控件置灰；云端返回后才恢复。"""
        widget.setEnabled(False)

        def done(exc=None):
            widget.setEnabled(True)
            if exc is not None:
                if on_error:
                    on_error()
                note.setText(str(exc))
            else:
                note.setText("")

        jobs.submit(lambda: svc.write_prop(dev.did, name, value),
                    lambda _r: done(), done, priority=PRIORITY_CONTROL)

    def build(detail, props, vals):
        if not alive():
            return
        ov.clear()
        lay.addWidget(note)
        note.setText("" if props or detail.actions else "没有可控制的属性")
        for p in props:
            v = vals.get(p.name)
            if p.value_list:
                lay.addWidget(_enum_row(p, v, write))
            elif p.type == "bool":
                lay.addWidget(_bool_row(p, v, write))
            elif p.range:
                lay.addWidget(_range_row(p, v, write))
        for a in detail.actions:
            b = _opt(f"执行：{a.desc}")
            b.clicked.connect(lambda _c=False, a=a, b=b: _run(a, b))
            lay.addWidget(b)
        lay.addStretch(1)

    def _run(action, btn):
        btn.setEnabled(False)

        def done(exc=None):
            btn.setEnabled(True)
            note.setText(str(exc) if exc is not None else f"已执行：{action.desc}")

        jobs.submit(lambda: svc.run_action(dev.did, action.name),
                    lambda _r: done(), done, priority=PRIORITY_CONTROL)

    jobs.submit(lambda: svc.device_detail(dev.did), got_detail, fail, priority=PRIORITY_CONTROL)


def _bool_row(p, value, write) -> QPushButton:
    b = _opt(p.desc, True)
    b.setChecked(bool(value))
    b.clicked.connect(lambda c: write(b, p.name, c, on_error=lambda: b.setChecked(not c)))
    return b


def _range_row(p, value, write) -> QWidget:
    lo, hi, step = p.range
    step = step or 1
    n = max(1, round((hi - lo) / step))
    val = lambda i: (lo + i * step) if p.type == "float" else int(lo + i * step)  # noqa: E731
    w = QWidget()
    v = QVBoxLayout(w)
    label = QLabel()
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, n)
    slider.setMinimumHeight(44)
    slider.setValue(round((value - lo) / step) if value is not None else 0)
    label.setText(f"{p.desc}：{val(slider.value())}")
    slider.valueChanged.connect(lambda i: label.setText(f"{p.desc}：{val(i)}"))
    slider.sliderReleased.connect(lambda: write(slider, p.name, val(slider.value())))
    v.addWidget(label)
    v.addWidget(slider)
    return w


def _enum_row(p, value, write) -> QWidget:
    w = QWidget()
    v = QVBoxLayout(w)
    v.addWidget(QLabel(p.desc))
    grid = QGridLayout()
    group = QButtonGroup(w)
    cur = [value]
    for k, item in enumerate(p.value_list):
        b = _opt(item.get("desc_zh_cn") or item.get("description") or str(item["value"]), True)
        b.setChecked(item["value"] == value)
        group.addButton(b)

        def pick(_c=False, item=item):
            prev = cur[0]
            cur[0] = item["value"]
            write(w, p.name, item["value"], on_error=lambda: _restore(group, p.value_list, prev, cur))

        b.clicked.connect(pick)
        grid.addWidget(b, k // 3, k % 3)
    v.addLayout(grid)
    return w


def _restore(group, value_list, prev, cur) -> None:
    cur[0] = prev
    for b, item in zip(group.buttons(), value_list):
        b.setChecked(item["value"] == prev)

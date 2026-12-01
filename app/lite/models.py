# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""列表模型与委托：整张列表只由一个 QListView 绘制，行是画出来的而非控件。"""

import math

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QListView, QStyledItemDelegate

ROW_H = 76
RowRole = Qt.ItemDataRole.UserRole

ROW_BG = QColor("#2a2e33")
ROW_PRESSED = QColor("#3d434a")
TEXT = QColor("#f0f0f0")
SUB = QColor("#9aa0a6")
ON = QColor("#3ddc84")
OFF = QColor("#6b7178")
BUSY = QColor("#f5b942")

_AL = Qt.AlignmentFlag


def _item_id(it) -> str:
    return it.did if hasattr(it, "did") else it.scene_id


def _set_pressed(model, row: int) -> None:
    """按下反馈：只重绘变化的两行。"""
    old = model.pressed_row
    if old == row:
        return
    model.pressed_row = row
    for r in (old, row):
        if 0 <= r < model.rowCount():
            ix = model.index(r)
            model.dataChanged.emit(ix, ix)


class TouchListView(QListView):
    """手指一按就高亮，不等松手；滚动开始或离开时取消。"""

    def mousePressEvent(self, e) -> None:
        ix = self.indexAt(e.position().toPoint())
        self.model().set_pressed(ix.row() if ix.isValid() else -1)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        self.model().set_pressed(-1)
        super().mouseReleaseEvent(e)

    def scrollContentsBy(self, dx, dy) -> None:
        self.model().set_pressed(-1)
        super().scrollContentsBy(dx, dy)


class DeviceModel(QAbstractListModel):
    """_all 是全量；_rows 是当前房间过滤后的可见子集。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all: list = []
        self._rows: list = []
        self._room: str | None = None
        self.power: dict[str, bool | None] = {}
        self.busy: set[str] = set()
        self.pressed_row = -1
        self.phase = 0  # 转圈动画相位，由窗口的动画定时器推进

    @staticmethod
    def room_key(dev) -> str:
        return f"{dev.home_name}/{dev.room_name}"

    def set_devices(self, devices: list) -> None:
        self._all = list(devices)
        self._refilter()

    def rooms(self) -> list[tuple[str, str]]:
        """[(key, 显示名)]；只有一个家庭时省略家庭前缀。"""
        homes = {d.home_name for d in self._all}
        seen: dict[str, str] = {}
        for d in self._all:
            k = self.room_key(d)
            if k not in seen:
                seen[k] = d.room_name if len(homes) == 1 else f"{d.home_name} {d.room_name}"
        return list(seen.items())

    def set_room(self, key: str | None) -> None:
        self._room = key
        self._refilter()

    def _refilter(self) -> None:
        self.beginResetModel()
        self._rows = [d for d in self._all
                      if self._room is None or self.room_key(d) == self._room]
        self.endResetModel()

    def set_pressed(self, row: int) -> None:
        _set_pressed(self, row)

    def all_devices(self) -> list:
        return self._all

    def online_dids(self) -> list[str]:
        return [d.did for d in self._all if d.online]

    def set_power(self, states: dict) -> None:
        self.power.update(states)
        if self._rows:
            self.dataChanged.emit(self.index(0), self.index(len(self._rows) - 1))

    def set_busy(self, did: str, flag: bool) -> None:
        (self.busy.add if flag else self.busy.discard)(did)
        for i, d in enumerate(self._rows):
            if d.did == did:
                ix = self.index(i)
                self.dataChanged.emit(ix, ix)
                return


    def tick(self) -> None:
        """推进转圈动画，只重绘忙碌的行。"""
        self.phase += 1
        for i, it in enumerate(self._rows):
            if _item_id(it) in self.busy:
                ix = self.index(i)
                self.dataChanged.emit(ix, ix)

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        dev = self._rows[index.row()]
        if role == RowRole:
            return dev
        if role == Qt.ItemDataRole.DisplayRole:
            return dev.name
        return None

    def item_at(self, index):
        return self._rows[index.row()] if index.isValid() else None


class SceneModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list = []
        self.busy: set[str] = set()
        self.pressed_row = -1
        self.phase = 0  # 转圈动画相位，由窗口的动画定时器推进

    def set_scenes(self, scenes: list) -> None:
        self.beginResetModel()
        self._rows = list(scenes)
        self.endResetModel()

    def set_pressed(self, row: int) -> None:
        _set_pressed(self, row)

    def set_busy(self, scene_id: str, flag: bool) -> None:
        (self.busy.add if flag else self.busy.discard)(scene_id)
        for i, s in enumerate(self._rows):
            if s.scene_id == scene_id:
                ix = self.index(i)
                self.dataChanged.emit(ix, ix)
                return


    def tick(self) -> None:
        """推进转圈动画，只重绘忙碌的行。"""
        self.phase += 1
        for i, it in enumerate(self._rows):
            if _item_id(it) in self.busy:
                ix = self.index(i)
                self.dataChanged.emit(ix, ix)

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        s = self._rows[index.row()]
        if role == RowRole:
            return s
        if role == Qt.ItemDataRole.DisplayRole:
            return s.name
        return None

    def item_at(self, index):
        return self._rows[index.row()] if index.isValid() else None


class RowDelegate(QStyledItemDelegate):
    """纯 QPainter 绘制：无抗锯齿圆角、无阴影，成本最低。"""

    def __init__(self, parent=None, devices: DeviceModel | None = None,
                 scenes: SceneModel | None = None):
        super().__init__(parent)
        self._dm = devices
        self._sm = scenes
        self._title = QFont("Microsoft YaHei UI", 14)
        self._sub = QFont("Microsoft YaHei UI", 10)

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), ROW_H)

    def paint(self, painter, option, index) -> None:
        item = index.data(RowRole)
        if item is None:
            return
        r = option.rect.adjusted(8, 4, -8, -4)
        model = self._dm if self._dm is not None else self._sm
        painter.fillRect(r, ROW_PRESSED if model is not None and index.row() == model.pressed_row
                         else ROW_BG)

        if hasattr(item, "did"):
            title, sub, color, tag = self._device_cells(item)
        else:
            busy = self._sm is not None and item.scene_id in self._sm.busy
            title = item.name
            sub = item.home_name or "手动场景"
            color = BUSY if busy else ON
            tag = "" if busy else "执行"

        painter.fillRect(QRect(r.left(), r.top(), 6, r.height()), color)
        painter.setPen(SUB if color is OFF else TEXT)
        painter.setFont(self._title)
        painter.drawText(QRect(r.left() + 22, r.top() + 6, r.width() - 150, 34),
                         _AL.AlignVCenter | _AL.AlignLeft, title)
        painter.setPen(SUB)
        painter.setFont(self._sub)
        painter.drawText(QRect(r.left() + 22, r.top() + 40, r.width() - 150, 24),
                         _AL.AlignVCenter | _AL.AlignLeft, sub)
        if color is BUSY:
            self._spinner(painter, QRect(r.right() - 130, r.top(), 116, r.height()),
                          model.phase if model is not None else 0)
            return
        painter.setPen(color)
        painter.setFont(self._title)
        painter.drawText(QRect(r.right() - 130, r.top(), 116, r.height()),
                         _AL.AlignVCenter | _AL.AlignRight, tag)

    @staticmethod
    def _spinner(painter, rect: QRect, phase: int) -> None:
        """8 个渐隐圆点绕圈，右对齐；等云端结果期间的等待提示。"""
        n, radius, dot = 8, 14, 3.5
        cx, cy = rect.right() - 24, rect.center().y()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        for k in range(n):
            ang = 2 * math.pi * k / n
            c = QColor(BUSY)
            c.setAlphaF(0.2 + 0.8 * (((k - phase) % n) / (n - 1)))
            painter.setBrush(c)
            painter.drawEllipse(QPointF(cx + radius * math.cos(ang),
                                        cy + radius * math.sin(ang)), dot, dot)
        painter.restore()

    def _device_cells(self, dev):
        dm = self._dm
        if not dev.online:
            return dev.name, f"{dev.room_name} · 离线", OFF, "离线"
        if dm is not None and dev.did in dm.busy:
            return dev.name, dev.room_name, BUSY, ""
        state = dm.power.get(dev.did) if dm is not None else None
        if state is None:
            return dev.name, f"{dev.room_name} · 无开关", OFF, "—"
        return dev.name, dev.room_name, (ON if state else OFF), ("开" if state else "关")

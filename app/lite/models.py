# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""设备卡片网格：整张网格由一个 QListView(IconMode) 绘制，卡片是画出来的而非控件。"""

import math

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QListView, QStyledItemDelegate

CARD_H = 190
CARD_MIN_W = 190
ICON = 72
RowRole = Qt.ItemDataRole.UserRole

INK = QColor("#1d2b22")
INK_DIM = QColor("#6b786f")
CARD_ON = QColor("#ffffff")
CARD_ON_PRESSED = QColor("#e9efe6")
CARD_OFF = QColor(255, 255, 255, 120)
CARD_OFF_PRESSED = QColor(255, 255, 255, 190)
CARD_OFFLINE = QColor(255, 255, 255, 80)
GREEN = QColor("#2fc08a")
BUSY = QColor("#f5a623")


class DeviceModel(QAbstractListModel):
    """_all 是全量；_rows 是当前房间过滤后的可见子集。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all: list = []
        self._rows: list = []
        self._room: str | None = None
        self.power: dict[str, bool | None] = {}
        self.busy: set[str] = set()
        self.icons: dict[str, QPixmap] = {}
        self.pressed_row = -1
        self.phase = 0  # 转圈动画相位，由窗口的动画定时器推进

    @staticmethod
    def room_key(dev) -> str:
        return f"{dev.home_name}/{dev.room_name}"

    def set_devices(self, devices: list) -> None:
        self._all = list(devices)
        self._refilter()

    def all_devices(self) -> list:
        return self._all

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

    def online_dids(self) -> list[str]:
        return [d.did for d in self._all if d.online]

    def _emit_all(self) -> None:
        if self._rows:
            self.dataChanged.emit(self.index(0), self.index(len(self._rows) - 1))

    def set_power(self, states: dict) -> None:
        self.power.update(states)
        self._emit_all()

    def set_icon(self, model: str, pix: QPixmap) -> None:
        self.icons[model] = pix.scaled(ICON, ICON, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
        self._emit_all()

    def _emit_row(self, row: int) -> None:
        if 0 <= row < len(self._rows):
            ix = self.index(row)
            self.dataChanged.emit(ix, ix)

    def set_busy(self, did: str, flag: bool) -> None:
        (self.busy.add if flag else self.busy.discard)(did)
        for i, d in enumerate(self._rows):
            if d.did == did:
                self._emit_row(i)
                return

    def tick(self) -> None:
        """推进转圈动画，只重绘忙碌的卡片。"""
        self.phase += 1
        for i, d in enumerate(self._rows):
            if d.did in self.busy:
                self._emit_row(i)

    def set_pressed(self, row: int) -> None:
        old, self.pressed_row = self.pressed_row, row
        if old != row:
            self._emit_row(old)
            self._emit_row(row)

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


class CardView(QListView):
    """卡片网格；按宽度自动分列，手指一按就高亮，滚动开始时取消。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.cell = QSize(CARD_MIN_W, CARD_H)

    def _relayout(self) -> None:
        w = self.viewport().width()
        cols = max(2, w // CARD_MIN_W)
        self.cell = QSize(w // cols, CARD_H)
        self.setGridSize(self.cell)
        self.scheduleDelayedItemsLayout()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._relayout()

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


class CardDelegate(QStyledItemDelegate):
    """米家风格卡片：左上图标，右上圆形电源键，底部名称与「房间 | 状态」。"""

    def __init__(self, view: CardView, model: DeviceModel):
        super().__init__(view)
        self._view = view
        self._m = model
        self._title = QFont("Microsoft YaHei UI", 12, QFont.Weight.DemiBold)
        self._sub = QFont("Microsoft YaHei UI", 9)

    def sizeHint(self, option, index) -> QSize:
        return self._view.cell

    def paint(self, painter, option, index) -> None:
        dev = index.data(RowRole)
        if dev is None:
            return
        m = self._m
        state = m.power.get(dev.did)
        busy = dev.did in m.busy
        pressed = index.row() == m.pressed_row
        is_on = dev.online and bool(state)

        r = QRectF(option.rect).adjusted(6, 6, -6, -6)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        if is_on:
            painter.setBrush(CARD_ON_PRESSED if pressed else CARD_ON)
        elif dev.online:
            painter.setBrush(CARD_OFF_PRESSED if pressed else CARD_OFF)
        else:
            painter.setBrush(CARD_OFFLINE)
        painter.drawRoundedRect(r, 22, 22)

        pix = m.icons.get(dev.model)
        if pix is not None:
            if not dev.online:
                painter.setOpacity(0.45)
            painter.drawPixmap(int(r.left() + 16), int(r.top() + 16), pix)
            painter.setOpacity(1.0)

        # 右上角：电源键 / 转圈
        c = QPointF(r.right() - 38, r.top() + 38)
        if busy:
            self._spinner(painter, c, m.phase)
        elif dev.online and state is not None:
            painter.setBrush(GREEN if is_on else QColor(0, 0, 0, 24))
            painter.drawEllipse(c, 22, 22)
            self._power_glyph(painter, c, QColor("white") if is_on else INK)

        # 底部文字
        text_w = int(r.width() - 32)
        painter.setPen(INK if dev.online else INK_DIM)
        painter.setFont(self._title)
        painter.drawText(QRectF(r.left() + 16, r.bottom() - 62, text_w, 26),
                         Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(self._title).elidedText(
                             dev.name, Qt.TextElideMode.ElideRight, text_w))
        if not dev.online:
            status = "离线"
        elif state is None:
            status = ""
        else:
            status = "已开" if state else "已关"
        sub = f"{dev.room_name} | {status}" if status else dev.room_name
        painter.setPen(INK_DIM)
        painter.setFont(self._sub)
        painter.drawText(QRectF(r.left() + 16, r.bottom() - 36, text_w, 22),
                         Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(self._sub).elidedText(
                             sub, Qt.TextElideMode.ElideRight, text_w))
        painter.restore()

    @staticmethod
    def _power_glyph(painter, c: QPointF, color: QColor) -> None:
        pen = QPen(color, 2.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(c.x() - 9, c.y() - 8, 18, 18), 130 * 16, 280 * 16)
        painter.drawLine(QPointF(c.x(), c.y() - 11), QPointF(c.x(), c.y() - 1))

    @staticmethod
    def _spinner(painter, c: QPointF, phase: int) -> None:
        """8 个渐隐圆点绕圈；等云端结果期间的等待提示。"""
        n = 8
        painter.setPen(Qt.PenStyle.NoPen)
        for k in range(n):
            ang = 2 * math.pi * k / n
            col = QColor(BUSY)
            col.setAlphaF(0.2 + 0.8 * (((k - phase) % n) / (n - 1)))
            painter.setBrush(col)
            painter.drawEllipse(QPointF(c.x() + 14 * math.cos(ang),
                                        c.y() + 14 * math.sin(ang)), 3.5, 3.5)

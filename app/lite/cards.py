# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""卡片绘制：米家风格，左上图标，右上圆形电源键，底部名称与「房间 | 状态」。"""

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap

from app.lite.i18n import tr
from app.lite.theme import ACCENT, BUSY, DIM_ON, INK_ON

CARD_H = 190
CARD_MIN_W = 190
ICON = 72        # 卡片里显示的图标边长
ICON_STORE = 96  # 缓存的图标边长（详情弹层里按原尺寸用）
POWER_HIT = 34  # 电源键点击半径（视觉半径 22，留出手指余量）


def power_center(cell_w: float) -> QPointF:
    """电源键圆心（卡片局部坐标）。"""
    return QPointF(cell_w - 44, 44)


def power_hit(pos: QPointF, cell_w: float) -> bool:
    c = power_center(cell_w)
    return math.hypot(pos.x() - c.x(), pos.y() - c.y()) <= POWER_HIT


class CardPainter:
    """持有绘制所需的状态（主题、开关、忙碌、图标），按卡片类型提供绘制函数。"""

    def __init__(self, theme: dict):
        self.theme = theme
        self.power: dict[str, bool | None] = {}
        self.busy: set[str] = set()
        self.icons: dict[str, QPixmap] = {}
        self.phase = 0
        self._title = QFont("Microsoft YaHei UI", 12, QFont.Weight.DemiBold)
        self._sub = QFont("Microsoft YaHei UI", 9)

    def set_icon(self, model: str, pix: QPixmap) -> None:
        self.icons[model] = pix.scaled(ICON_STORE, ICON_STORE, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)

    # ---------- 设备卡片 ----------

    def draw_device(self, p: QPainter, r: QRectF, dev, pressed: bool) -> None:
        t = self.theme
        state = self.power.get(dev.did)
        is_on = dev.online and bool(state)
        if is_on:
            fill, ink, dim = t["card_on_press" if pressed else "card_on"], INK_ON, DIM_ON
        elif dev.online:
            fill, ink, dim = t["card_off_press" if pressed else "card_off"], t["ink_off"], t["dim"]
        else:
            fill, ink, dim = t["card_offline"], t["ink_offline"], t["ink_offline"]

        card = r.adjusted(6, 6, -6, -6)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(fill))
        p.drawRoundedRect(card, 22, 22)

        pix = self.icons.get(dev.model)
        if pix is not None:
            p.setOpacity(1.0 if dev.online else 0.45)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            k = ICON / ICON_STORE
            p.drawPixmap(QRectF(card.left() + 16, card.top() + 16, pix.width() * k, pix.height() * k),
                         pix, QRectF(pix.rect()))
            p.setOpacity(1.0)

        c = power_center(r.width())
        if dev.did in self.busy:
            self._spinner(p, c)
        elif dev.online and state is not None:
            p.setBrush(QColor(ACCENT if is_on else t["glyph_off"]))
            p.drawEllipse(c, 22, 22)
            self._power_glyph(p, c, QColor("white") if is_on else QColor(ink))

        if not dev.online:
            status = tr("离线")
        elif state is None:
            status = ""
        else:
            status = tr("已开" if state else "已关")
        sub = f"{dev.room_name} | {status}" if status else dev.room_name
        self._texts(p, card, dev.name, sub, ink, dim)

    # ---------- 自动化（场景）卡片 ----------

    def draw_scene(self, p: QPainter, r: QRectF, sc, pressed: bool) -> None:
        t = self.theme
        card = r.adjusted(6, 6, -6, -6)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["card_off_press" if pressed else "card_off"]))
        p.drawRoundedRect(card, 22, 22)
        c = power_center(r.width())
        if sc.scene_id in self.busy:
            self._spinner(p, c)
        else:
            p.setBrush(QColor(ACCENT))
            p.drawEllipse(c, 22, 22)
            p.setBrush(QColor("white"))
            p.drawPolygon([QPointF(c.x() - 6, c.y() - 9), QPointF(c.x() - 6, c.y() + 9),
                           QPointF(c.x() + 10, c.y())])
        self._texts(p, card, sc.name, sc.home_name or tr("手动场景"), t["ink_off"], t["dim"])

    # ---------- 公共部件 ----------

    def _texts(self, p, card: QRectF, title: str, sub: str, ink: str, dim: str) -> None:
        w = int(card.width() - 32)
        p.setPen(QColor(ink))
        p.setFont(self._title)
        p.drawText(QRectF(card.left() + 16, card.bottom() - 62, w, 26),
                   Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(self._title).elidedText(title, Qt.TextElideMode.ElideRight, w))
        p.setPen(QColor(dim))
        p.setFont(self._sub)
        p.drawText(QRectF(card.left() + 16, card.bottom() - 36, w, 22),
                   Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(self._sub).elidedText(sub, Qt.TextElideMode.ElideRight, w))

    @staticmethod
    def _power_glyph(p, c: QPointF, color: QColor) -> None:
        pen = QPen(color, 2.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(c.x() - 9, c.y() - 8, 18, 18), 130 * 16, 280 * 16)
        p.drawLine(QPointF(c.x(), c.y() - 11), QPointF(c.x(), c.y() - 1))

    def _spinner(self, p, c: QPointF) -> None:
        """8 个渐隐圆点绕圈：等云端结果期间的等待提示。"""
        n = 8
        p.setPen(Qt.PenStyle.NoPen)
        for k in range(n):
            ang = 2 * math.pi * k / n
            col = QColor(BUSY)
            col.setAlphaF(0.2 + 0.8 * (((k - self.phase) % n) / (n - 1)))
            p.setBrush(col)
            p.drawEllipse(QPointF(c.x() + 14 * math.cos(ang), c.y() + 14 * math.sin(ang)), 3.5, 3.5)

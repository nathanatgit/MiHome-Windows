# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""卡片绘制：米家风格，左上图标，右上圆形电源键，底部名称与「房间 | 状态」。"""

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap

from app.touch.i18n import opt_label, pick, tr
from app.touch.theme import ACCENT, BUSY, DIM_ON, INK_ON, LIGHT, SHEET_ACCENT

CARD_H = 190
CARD_MIN_W = 190
ICON = 72        # 卡片里显示的图标边长
ICON_STORE = 96  # 缓存的图标边长（详情弹层里按原尺寸用）
POWER_HIT = 34  # 电源键点击半径（视觉半径 22，留出手指余量）
SIZES = {"small": (1, 1), "wide": (2, 1), "large": (2, 2)}  # 卡片大小 -> (占几列, 占几行)
_Q_TOP = 106     # 大卡片里控件区起始（卡片局部坐标）
_Q_ROW, _Q_GAP = 48, 8
_QMAX = 8        # 每台设备最多取几个快捷控件


@dataclass
class Quick:
    """大卡片上直接显示的一个控件：range 滑块 / enum 胶囊组 / bool 单个胶囊。"""

    name: str
    desc: str
    kind: str
    ptype: str = ""
    lo: float = 0
    hi: float = 100
    step: float = 1
    items: list = field(default_factory=list)
    value: object = None


def build_quick(detail) -> list[Quick]:
    """从设备规格挑可直接放在卡片上的控件：先滑块（音量、亮度…），再枚举（模式…），最后开关。
    名为 on 的开关是主电源，卡片右上角已经有了，不重复。"""
    ranges, enums, bools = [], [], []
    for p in detail.props:
        if not p.writable:
            continue
        if p.value_list:
            enums.append(Quick(p.name, p.desc, "enum", items=p.value_list))
        elif p.type == "bool":
            if p.name != "on" and not p.name.startswith("on-"):
                bools.append(Quick(p.name, p.desc, "bool"))
        elif p.type in ("int", "uint", "float") and p.range:
            lo, hi, step = p.range
            ranges.append(Quick(p.name, p.desc, "range", p.type, lo, hi, step or 1))
    return (ranges + enums + bools)[:_QMAX]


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
        self.sizes: dict[str, str] = {}              # did -> small/wide/large（与设置共用同一个 dict）
        self.quick: dict[str, list[Quick]] = {}      # did -> 大卡片上的控件
        self.ctl_busy: set[tuple[str, str]] = set()  # 正在等云端返回的 (did, 属性名)
        self.phase = 0
        self._title = QFont("Microsoft YaHei UI", 12, QFont.Weight.DemiBold)
        self._sub = QFont("Microsoft YaHei UI", 9)
        self._chip = QFont("Microsoft YaHei UI", 10)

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
        if self.sizes.get(dev.did, "small") == "small":
            self._texts(p, card, dev.name, sub, ink, dim)
            return
        # 大卡片：标题在图标右侧，下面是直接可操作的控件
        x = card.left() + 16 + ICON + 14
        w = int(r.width() - 74 - x)
        p.setPen(QColor(ink))
        p.setFont(self._title)
        p.drawText(QRectF(x, card.top() + 22, w, 26), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(self._title).elidedText(dev.name, Qt.TextElideMode.ElideRight, w))
        p.setPen(QColor(dim))
        p.setFont(self._sub)
        p.drawText(QRectF(x, card.top() + 52, w, 22), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(self._sub).elidedText(sub, Qt.TextElideMode.ElideRight, w))
        self._draw_quick(p, dev, r, ink, dim, is_on)

    # ---------- 大卡片上的控件 ----------

    def quick_rows(self, dev, w: float, h: float) -> list[tuple[Quick, QRectF]]:
        """按卡片高度能放几行就放几行；返回 (控件, 行矩形，卡片局部坐标)。"""
        n = max(0, int((h - 6 - 12 - _Q_TOP) // (_Q_ROW + _Q_GAP)))
        rows, y = [], _Q_TOP
        for q in (self.quick.get(dev.did) or [])[:n]:
            rows.append((q, QRectF(22, y, w - 44, _Q_ROW)))
            y += _Q_ROW + _Q_GAP
        return rows

    @staticmethod
    def _slider_geom(row: QRectF) -> tuple[QRectF, QRectF, QRectF]:
        """(标签区, 轨道区, 数值区)。轨道区取整行高，方便手指按。"""
        label = QRectF(row.left(), row.top(), 84, row.height())
        track = QRectF(row.left() + 92, row.top(), row.width() - 92 - 52, row.height())
        value = QRectF(track.right() + 8, row.top(), 44, row.height())
        return label, track, value

    def chips(self, q: Quick, row: QRectF) -> list[tuple[QRectF, str, bool, object]]:
        """胶囊布局：(矩形, 文字, 是否选中, 点击后要写入的值)；一行放不下的选项不显示。"""
        fm = QFontMetrics(self._chip)
        if q.kind == "enum":
            opts = [(it["value"], opt_label(it), it["value"] == q.value) for it in q.items]
        else:
            opts = [(not q.value, pick(q.desc), bool(q.value))]
        out, x = [], row.left()
        for val, label, selected in opts:
            w = fm.horizontalAdvance(label) + 32
            if x + w > row.right():
                break
            out.append((QRectF(x, row.top() + 2, w, row.height() - 4), label, selected, val))
            x += w + 8
        return out

    def chip_at(self, dev, w, h, pos: QPointF):
        """点在某个胶囊上：返回 (控件, 要写入的值)。"""
        for q, row in self.quick_rows(dev, w, h):
            if q.kind != "range":
                for rect, _label, _sel, val in self.chips(q, row):
                    if rect.contains(pos):
                        return q, val
        return None

    def slider_at(self, dev, w, h, pos: QPointF):
        """按在某个滑块的轨道上：返回 (控件, 轨道矩形)。"""
        for q, row in self.quick_rows(dev, w, h):
            if q.kind == "range":
                track = self._slider_geom(row)[1]
                if QRectF(track.left() - 14, track.top(), track.width() + 28, track.height()).contains(pos):
                    return q, track
        return None

    def _draw_quick(self, p, dev, r: QRectF, ink: str, dim: str, on: bool) -> None:
        # 开着的卡片底色是浅色（夜间模式下也是），控件要用浅色配色，否则深色文字落在深色胶囊上看不清
        t = LIGHT if on else self.theme
        for q, row in self.quick_rows(dev, r.width(), r.height()):
            p.setOpacity(0.5 if (dev.did, q.name) in self.ctl_busy else 1.0)
            if q.kind == "range":
                label, track, value = self._slider_geom(row)
                span = (q.hi - q.lo) or 1
                ratio = 0.0 if q.value is None else min(max((q.value - q.lo) / span, 0.0), 1.0)
                cy = track.center().y()
                p.setPen(QColor(ink))
                p.setFont(self._chip)
                p.drawText(label, Qt.AlignmentFlag.AlignVCenter,
                           QFontMetrics(self._chip).elidedText(pick(q.desc), Qt.TextElideMode.ElideRight, 80))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(t["sheet_track"]))
                p.drawRoundedRect(QRectF(track.left(), cy - 5, track.width(), 10), 5, 5)
                p.setBrush(QColor(SHEET_ACCENT))
                p.drawRoundedRect(QRectF(track.left(), cy - 5, track.width() * ratio, 10), 5, 5)
                p.setPen(QPen(QColor("#c9cfca"), 1))
                p.setBrush(QColor("white"))
                p.drawEllipse(QPointF(track.left() + track.width() * ratio, cy), 13, 13)
                p.setPen(QColor(dim))
                if q.value is None:
                    shown = "--"
                elif isinstance(q.value, float):
                    shown = f"{q.value:.1f}".rstrip("0").rstrip(".")
                else:
                    shown = str(q.value)
                p.drawText(value, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, shown)
            else:
                for rect, label, selected, _val in self.chips(q, row):
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(SHEET_ACCENT if selected else t["sheet_chip"]))
                    p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
                    p.setPen(QColor("white") if selected else QColor(ink))
                    p.setFont(self._chip)
                    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
            p.setOpacity(1.0)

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

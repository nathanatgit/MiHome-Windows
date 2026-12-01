# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""日间/夜间配色。卡片色都是预先混合好的不透明色，便于缓存成不透明位图。"""

LIGHT = dict(
    bg="#9ab88e", ink="#1d2b22", dim="#6b786f", tab="#5a7852", status="#4d6a45",
    chip="#e6ede3", chip_press="#cfd9cb", panel="#f3f6f1",
    card_on="#ffffff", card_on_press="#e9efe6",
    card_off="#c9d9c3", card_off_press="#e5ede2", card_offline="#b9ceb1",
    ink_off="#1d2b22", ink_offline="#6b786f", glyph_off="#b6c5b1",
)

DARK = dict(
    bg="#141916", ink="#e6ece7", dim="#8a958d", tab="#6f7d73", status="#8a958d",
    chip="#2a312c", chip_press="#363f38", panel="#222924",
    card_on="#e9efe9", card_on_press="#d3dcd4",
    card_off="#232a25", card_off_press="#2f3831", card_offline="#1b211d",
    ink_off="#e6ece7", ink_offline="#6a756d", glyph_off="#343d36",
)

ACCENT = "#2fc08a"
BUSY = "#f5a623"
INK_ON = "#1d2b22"      # 白色（开）卡片上的文字
DIM_ON = "#6b786f"


def stylesheet(t: dict) -> str:
    return f"""
QWidget {{ background: {t['bg']}; color: {t['ink']}; font-family: "Microsoft YaHei UI"; font-size: 15px; }}
QLabel#home {{ font-size: 28px; padding-left: 12px; }}
QLabel#status {{ color: {t['status']}; font-size: 13px; padding: 4px 16px; }}
QPushButton {{ background: transparent; border: none; padding: 0 16px; min-height: 48px; }}
QPushButton:pressed {{ background: rgba(128,128,128,50); }}
QPushButton#ptab {{ color: {t['tab']}; font-size: 20px; border-bottom: 3px solid transparent; }}
QPushButton#tab {{ color: {t['tab']}; font-size: 16px; min-height: 40px; border-bottom: 3px solid transparent; }}
QPushButton#ptab:checked, QPushButton#tab:checked {{ color: {t['ink']}; font-weight: bold; border-bottom: 3px solid {t['ink']}; }}
QWidget#overlay {{ background: rgba(0,0,0,140); }}
QFrame#panel {{ background: {t['panel']}; border-radius: 24px; }}
QFrame#panel QLabel, QFrame#panel QWidget#pbody, QFrame#panel QScrollArea {{ background: transparent; }}
QFrame#panel QLabel#ptitle {{ font-size: 22px; font-weight: bold; }}
QFrame#panel QPushButton#opt {{ background: {t['chip']}; border-radius: 22px; padding: 0 20px; min-height: 44px; margin: 3px; }}
QFrame#panel QPushButton#opt:checked {{ background: {ACCENT}; color: white; }}
QFrame#panel QPushButton#opt:disabled {{ color: {t['dim']}; }}
QFrame#panel QSlider {{ background: transparent; }}
QSlider::groove:horizontal {{ height: 8px; background: {t['chip']}; border-radius: 4px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 4px; }}
QSlider::handle:horizontal {{ background: white; width: 28px; margin: -10px 0; border-radius: 14px; }}
"""

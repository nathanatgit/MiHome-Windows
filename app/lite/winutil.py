# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""中控模式下阻止熄屏与睡眠（仅 Windows）。"""

import ctypes

# ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
_ON = 0x80000000 | 0x00000001 | 0x00000002
_OFF = 0x80000000


def keep_awake(on: bool) -> None:
    if hasattr(ctypes, "windll"):
        ctypes.windll.kernel32.SetThreadExecutionState(_ON if on else _OFF)

# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Touch 的设置与缓存持久化，以及设备排序。"""

import dataclasses
import json

from app.core import _json_store
from app.core.models import DeviceInfo

SORT_MODES = [("online", "在线优先"), ("type", "设备类型"), ("state", "设备状态"), ("custom", "自定义")]

_SETTINGS = "touch_settings.json"
_CACHE = "touch_cache.json"
_DEFAULTS = {"lang": "zh", "dark": False, "sort": "online", "desc": False, "order": [], "sizes": {}}


def _read(name: str):
    try:
        return json.loads(_json_store.data_file(name).read_text(encoding="utf-8"))
    except Exception:  # 不存在或损坏：当作没有
        return None


def _write(name: str, data) -> None:
    _json_store.data_file(name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load_settings() -> dict:
    s = {**_DEFAULTS, **(_read(_SETTINGS) or {})}
    s["order"], s["sizes"] = list(s["order"]), dict(s["sizes"])  # 不与默认值共用同一个对象
    return s


def save_settings(s: dict) -> None:
    _write(_SETTINGS, s)


def load_cache():
    raw = _read(_CACHE)
    if not raw:
        return [], {}
    return [DeviceInfo(**d) for d in raw["devices"]], raw["power"]


def save_cache(devices, power) -> None:
    _write(_CACHE, {"devices": [dataclasses.asdict(d) for d in devices], "power": power})


def device_type(dev) -> str:
    """spec_type 形如 urn:miot-spec-v2:device:light:...，取第 4 段；无规格时取 model 的第二段。"""
    parts = (dev.spec_type or "").split(":")
    if len(parts) > 3 and parts[3]:
        return parts[3]
    m = dev.model.split(".")
    return m[1] if len(m) > 1 else dev.model


def sort_devices(devs, power: dict, mode: str, desc: bool, order: list[str]) -> list:
    """在线优先 / 类型 / 状态 排序；同级内保持自定义顺序（无记录的排在最后，保持原序）。"""
    idx = {did: i for i, did in enumerate(order)}
    far = len(order)

    def pos(d):
        return idx.get(d.did, far)

    def state_rank(d):
        if not d.online:
            return 3
        s = power.get(d.did)
        return 2 if s is None else (0 if s else 1)

    keys = {
        "custom": pos,
        "online": lambda d: (not d.online, pos(d)),
        "type": lambda d: (device_type(d), pos(d)),
        "state": lambda d: (state_rank(d), pos(d)),
    }
    return sorted(devs, key=keys[mode], reverse=desc and mode != "custom")


def reslot(base: list[str], visible_new: list[str]) -> list[str]:
    """把可见子集的新顺序放回它们在全量顺序中原来占的位置，其余设备不动。"""
    vis = set(visible_new)
    slots = [i for i, did in enumerate(base) if did in vis]
    out = list(base)
    for i, did in zip(slots, visible_new):
        out[i] = did
    return out

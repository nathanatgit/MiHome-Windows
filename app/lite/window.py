# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Lite 主窗口：登录页 + 设备页 + 场景页，全部为普通 QWidget，无动画与特效。

service 为鸭子类型（MijiaService 或 FakeService），便于离线测试。

响应性设计（目标设备：常接电源的壁挂中控，不考虑省电）：
- 开关不做乐观更新：点下后该行转圈，云端真正返回后才改状态（失败则保持原状并提示）；
- 状态刷新切成小块，用户操作走更高优先级队列，可在块与块之间插队；
- 设备列表与开关状态缓存到磁盘，启动即显示，后台再校正；
- 按下即高亮，触屏拖动判定距离与按压延迟调到最小。
"""

import dataclasses
import json
import logging
import time

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QHBoxLayout, QLabel,
    QMainWindow, QPushButton, QScrollArea, QScroller, QScrollerProperties,
    QStackedWidget, QVBoxLayout, QWidget,
)

from app.core import _json_store
from app.core.jobs import PRIORITY_CONTROL, PRIORITY_DATA, JobExecutor
from app.core.models import DeviceInfo
from app.lite.models import DeviceModel, RowDelegate, SceneModel, TouchListView
from app.lite.qr import render_qr
from app.lite.winutil import keep_awake

logger = logging.getLogger(__name__)

# 开关状态刷新间隔 / 设备列表（含场景）刷新间隔；0 关闭自动刷新
STATE_REFRESH_MS = 15_000
LIST_REFRESH_MS = 300_000
# 每个后台任务读取的设备数。小块让用户操作能在块间插队，
# 代价是请求数略增，对常接电源的中控无所谓
STATE_CHUNK = 8
# 用户刚操作过的设备，这段时间内忽略云端回读（云端状态常有一两秒滞后，
# 否则刚翻转的开关会被旧值弹回去）
_RECENT_S = 4.0

_CACHE_FILE = "lite_cache.json"

STYLE = """
QWidget { background: #1e2125; color: #f0f0f0; font-family: "Microsoft YaHei UI"; font-size: 15px; }
QPushButton { background: #2a2e33; border: none; padding: 0 18px; min-height: 52px; min-width: 64px; }
QPushButton:checked { background: #3a6ea5; }
QPushButton:pressed { background: #4a5057; }
QLabel#status { color: #9aa0a6; font-size: 13px; padding: 4px 12px; }
QListView { border: none; }
QScrollBar:vertical { width: 6px; background: transparent; }
QScrollBar::handle:vertical { background: #4a5057; min-height: 40px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""

PAGE_LOGIN, PAGE_DEVICES, PAGE_SCENES = 0, 1, 2


def _touch_scroll(widget, viewport) -> None:
    """手指滚动；拖动判定距离与按压延迟压到最小，轻点即响应。"""
    QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.TouchGesture)
    sc = QScroller.scroller(viewport)
    props = sc.scrollerProperties()
    props.setScrollMetric(QScrollerProperties.ScrollMetric.DragStartDistance, 0.002)
    props.setScrollMetric(QScrollerProperties.ScrollMetric.MousePressEventDelay, 0.0)
    sc.setScrollerProperties(props)


def _load_cache() -> tuple[list[DeviceInfo], dict]:
    try:
        raw = json.loads(_json_store.data_file(_CACHE_FILE).read_text(encoding="utf-8"))
        devices = [DeviceInfo(**d) for d in raw.get("devices", [])]
        return devices, dict(raw.get("power", {}))
    except Exception:
        return [], {}


def _save_cache(devices: list, power: dict) -> None:
    try:
        payload = {"devices": [dataclasses.asdict(d) for d in devices], "power": power}
        _json_store.data_file(_CACHE_FILE).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        logger.debug("写入 Lite 缓存失败", exc_info=True)


class LiteWindow(QMainWindow):
    def __init__(self, service, state_refresh_ms: int = STATE_REFRESH_MS,
                 list_refresh_ms: int = LIST_REFRESH_MS, use_cache: bool = True):
        super().__init__()
        self.setWindowTitle("米家 Lite")
        self.setStyleSheet(STYLE)
        self._svc = service
        self._use_cache = use_cache
        # 懒定时器：空闲时不唤醒 CPU（投递延迟不变，仍为 16ms 一拍）
        self._jobs = JobExecutor(self, lazy_timer=True)
        self._list_loading = False
        self._state_loading = False
        self._login_gen = 0
        self._room_key = ""
        self._in_main = False
        self._recent: dict[str, float] = {}
        self._quit_armed = False

        self.devices = DeviceModel(self)
        self.scenes = SceneModel(self)

        root = QWidget()
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # 顶栏：页签 + 刷新 + 全屏 + 退出
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 8, 8, 4)
        self.tab_dev = QPushButton("设备")
        self.tab_scn = QPushButton("场景")
        for b in (self.tab_dev, self.tab_scn):
            b.setCheckable(True)
        self.tab_dev.setChecked(True)
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        grp.addButton(self.tab_dev)
        grp.addButton(self.tab_scn)
        self.tab_dev.clicked.connect(lambda: self._show_page(PAGE_DEVICES))
        self.tab_scn.clicked.connect(lambda: self._show_page(PAGE_SCENES))
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_full = QPushButton("全屏")
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        self.btn_quit = QPushButton("退出")
        self.btn_quit.clicked.connect(self._quit_tap)
        bar.addWidget(self.tab_dev)
        bar.addWidget(self.tab_scn)
        bar.addStretch(1)
        bar.addWidget(self.btn_refresh)
        bar.addWidget(self.btn_full)
        bar.addWidget(self.btn_quit)
        col.addLayout(bar)

        # 房间筛选条（横向滚动）
        self.room_scroll = QScrollArea()
        self.room_scroll.setFixedHeight(66)
        self.room_scroll.setWidgetResizable(True)
        self.room_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.room_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.room_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        _touch_scroll(self.room_scroll, self.room_scroll.viewport())
        self._room_host = QWidget()
        self._room_lay = QHBoxLayout(self._room_host)
        self._room_lay.setContentsMargins(8, 4, 8, 4)
        self._room_lay.setSpacing(6)
        self.room_scroll.setWidget(self._room_host)
        self._room_group = QButtonGroup(self)
        self._room_group.setExclusive(True)
        col.addWidget(self.room_scroll)

        # 页面
        self.stack = QStackedWidget()
        col.addWidget(self.stack, 1)

        self.login_info = QLabel("正在检查登录状态…")
        self.login_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.login_qr = QLabel()
        self.login_qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.login_retry = QPushButton("重新获取二维码")
        self.login_retry.clicked.connect(self._begin_login)
        self.login_retry.hide()
        login = QWidget()
        lv = QVBoxLayout(login)
        lv.addStretch(1)
        lv.addWidget(self.login_qr)
        lv.addWidget(self.login_info)
        lv.addWidget(self.login_retry, 0, Qt.AlignmentFlag.AlignHCenter)
        lv.addStretch(1)
        self.stack.addWidget(login)

        self.dev_view = self._make_view(self.devices, RowDelegate)
        self.dev_view.setItemDelegate(RowDelegate(self.dev_view, devices=self.devices))
        self.dev_view.clicked.connect(self._on_device_clicked)
        self.stack.addWidget(self.dev_view)

        self.scn_view = self._make_view(self.scenes, RowDelegate)
        self.scn_view.setItemDelegate(RowDelegate(self.scn_view, scenes=self.scenes))
        self.scn_view.clicked.connect(self._on_scene_clicked)
        self.stack.addWidget(self.scn_view)

        self.status = QLabel("")
        self.status.setObjectName("status")
        col.addWidget(self.status)

        self._set_chrome_visible(False)
        self._update_full_buttons()

        # 自动刷新：只在窗口可见且未最小化时执行
        self._state_timer = QTimer(self)
        self._state_timer.setInterval(state_refresh_ms or 15_000)
        self._state_timer.timeout.connect(self._state_tick)
        self._list_timer = QTimer(self)
        self._list_timer.setInterval(list_refresh_ms or 300_000)
        self._list_timer.timeout.connect(self._list_tick)
        self._auto_enabled = bool(state_refresh_ms)

        # 转圈动画：仅在有忙碌行时运行，每次只重绘忙碌的行
        self._anim = QTimer(self)
        self._anim.setInterval(80)
        self._anim.timeout.connect(self._anim_tick)

    def _anim_tick(self) -> None:
        self.devices.tick()
        self.scenes.tick()
        if not self.devices.busy and not self.scenes.busy:
            self._anim.stop()

    def _set_busy(self, model, key: str, flag: bool) -> None:
        model.set_busy(key, flag)
        if flag and not self._anim.isActive():
            self._anim.start()

    def _make_view(self, model, _delegate_cls) -> TouchListView:
        v = TouchListView()
        v.setModel(model)
        v.setUniformItemSizes(True)
        v.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        v.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        v.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        v.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        _touch_scroll(v, v.viewport())
        return v

    # ---------- 生命周期 ----------

    def start(self) -> None:
        # 有缓存就先画出来，登录检查与刷新在后台并行
        if self._use_cache:
            devices, power = _load_cache()
            if devices:
                self.devices.set_devices(devices)
                self.devices.power.update(power)
                self._rebuild_rooms()
                self._enter_main(refresh=False)
        self._jobs.submit(self._svc.login_status, self._on_login_status, self._on_error)

    def closeEvent(self, event) -> None:
        self._state_timer.stop()
        self._list_timer.stop()
        keep_awake(False)
        self._jobs.shutdown()
        super().closeEvent(event)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
        elif e.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.set_fullscreen(False)
        else:
            super().keyPressEvent(e)

    # ---------- 全屏中控 ----------

    def set_fullscreen(self, on: bool) -> None:
        if on:
            self.showFullScreen()
        else:
            self.showNormal()
        keep_awake(on)
        self._update_full_buttons()

    def toggle_fullscreen(self) -> None:
        self.set_fullscreen(not self.isFullScreen())

    def _update_full_buttons(self) -> None:
        full = self.isFullScreen()
        self.btn_full.setText("退出全屏" if full else "全屏")
        # 退出按钮只在中控全屏时出现（窗口模式有标题栏关闭键）
        self.btn_quit.setVisible(full and self._in_main)

    def _quit_tap(self) -> None:
        """防误触：第一次点击变成确认，3 秒内再点才真正退出。"""
        if self._quit_armed:
            self.close()
            QApplication.quit()
            return
        self._quit_armed = True
        self.btn_quit.setText("再点退出")
        QTimer.singleShot(3000, self._quit_disarm)

    def _quit_disarm(self) -> None:
        self._quit_armed = False
        self.btn_quit.setText("退出")

    # ---------- 登录 ----------

    def _on_login_status(self, ok: bool) -> None:
        if ok:
            if self._in_main:
                self.refresh()  # 缓存已先行显示，这里只补刷新
            else:
                self._enter_main()
        else:
            self._begin_login()

    def _begin_login(self) -> None:
        self._login_gen += 1
        gen = self._login_gen
        self._in_main = False
        self._state_timer.stop()
        self._list_timer.stop()
        self._set_chrome_visible(False)
        self.stack.setCurrentIndex(PAGE_LOGIN)
        self.login_retry.hide()
        self.login_qr.clear()
        self.login_info.setText("正在获取登录二维码…")

        def got(data):
            if gen != self._login_gen:
                return
            if data is None:  # 本地凭据已自动刷新
                self._enter_main()
                return
            self.login_qr.setPixmap(render_qr(data["loginUrl"], 320))
            self.login_info.setText("请用米家 App 扫码登录")
            self._jobs.submit(lambda: self._svc.qr_login_wait(data),
                              lambda _r: gen == self._login_gen and self._enter_main(),
                              lambda e: self._login_failed(gen, e))

        self._jobs.submit(self._svc.qr_login_begin, got, lambda e: self._login_failed(gen, e))

    def _login_failed(self, gen: int, exc: Exception) -> None:
        if gen != self._login_gen:
            return
        self.login_qr.clear()
        self.login_info.setText(str(exc) or "登录失败")
        self.login_retry.show()

    # ---------- 数据 ----------

    def _enter_main(self, refresh: bool = True) -> None:
        self._login_gen += 1  # 作废在途的登录回调
        self._in_main = True
        self._set_chrome_visible(True)
        self._show_page(PAGE_DEVICES)
        self._update_full_buttons()
        if refresh:
            self.refresh()
        if self._auto_enabled:
            self._state_timer.start()
            self._list_timer.start()

    def _set_chrome_visible(self, on: bool) -> None:
        for w in (self.tab_dev, self.tab_scn, self.btn_refresh):
            w.setVisible(on)
        self.room_scroll.setVisible(on and self.stack.currentIndex() == PAGE_DEVICES)
        self.btn_quit.setVisible(on and self.isFullScreen())

    def _show_page(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        self.room_scroll.setVisible(page == PAGE_DEVICES)
        (self.tab_dev if page == PAGE_DEVICES else self.tab_scn).setChecked(True)

    def _auto_ok(self) -> bool:
        return self.isVisible() and not self.isMinimized() and self._in_main

    def _state_tick(self) -> None:
        if self._auto_ok():
            self._refresh_states()

    def _list_tick(self) -> None:
        if self._auto_ok():
            self.refresh()

    def refresh(self) -> None:
        """完整刷新：设备列表 + 场景 + 开关状态（手动刷新按钮与周期刷新用）。"""
        if self._list_loading:
            return
        self._list_loading = True
        self.btn_refresh.setEnabled(False)
        self.status.setText("正在加载…")
        self._jobs.submit(self._svc.list_devices, self._on_devices, self._on_list_error)
        self._jobs.submit(self._svc.scene_list, self._on_scenes, self._on_error)

    def _on_devices(self, devices: list) -> None:
        self.devices.set_devices(devices)
        self._rebuild_rooms()
        self._list_loading = False
        self.btn_refresh.setEnabled(True)
        self.status.setText("")
        self._refresh_states(save_devices=devices)

    def _on_list_error(self, exc: Exception) -> None:
        self._list_loading = False
        self.btn_refresh.setEnabled(True)
        self.status.setText(f"加载失败：{exc}")

    def _refresh_states(self, save_devices: list | None = None) -> None:
        """只刷新开关状态，切成小块提交；用户操作可在块间插队。"""
        if self._state_loading:
            return
        dids = self.devices.online_dids()
        if not dids:
            if save_devices is not None:
                _save_cache(save_devices, self.devices.power)
            return
        self._state_loading = True
        chunks = [dids[i:i + STATE_CHUNK] for i in range(0, len(dids), STATE_CHUNK)]
        remaining = [len(chunks)]

        def finish_one():
            remaining[0] -= 1
            if remaining[0] <= 0:
                self._state_loading = False
                _save_cache(save_devices if save_devices is not None else self.devices._all,
                            self.devices.power)

        def ok(states: dict):
            now = time.monotonic()
            fresh = {k: v for k, v in states.items()
                     if k not in self.devices.busy
                     and now - self._recent.get(k, -1e9) > _RECENT_S}
            self.devices.set_power(fresh)
            finish_one()

        def err(exc: Exception):
            self.status.setText(f"状态刷新失败：{exc}")
            finish_one()

        for chunk in chunks:
            self._jobs.submit(lambda c=chunk: self._svc.power_states(c), ok, err,
                              priority=PRIORITY_DATA)

    def _on_scenes(self, scenes: list) -> None:
        self.scenes.set_scenes(scenes)

    def _on_error(self, exc: Exception) -> None:
        self.status.setText(str(exc))

    def _rebuild_rooms(self) -> None:
        for b in self._room_group.buttons():
            self._room_group.removeButton(b)
        while self._room_lay.count():
            item = self._room_lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        entries = [("", "全部")] + self.devices.rooms()
        current = self._room_key
        if current not in {k for k, _ in entries}:
            current = ""
            self._room_key = ""
            self.devices.set_room(None)
        for key, name in entries:
            b = QPushButton(name)
            b.setCheckable(True)
            b.setChecked(key == current)
            b.clicked.connect(lambda _c=False, k=key: self._select_room(k))
            self._room_group.addButton(b)
            self._room_lay.addWidget(b)
        self._room_lay.addStretch(1)

    def _select_room(self, key: str) -> None:
        self._room_key = key
        self.devices.set_room(key or None)

    # ---------- 操作 ----------

    def _on_device_clicked(self, index) -> None:
        dev = self.devices.item_at(index)
        if dev is None or not dev.online or dev.did in self.devices.busy:
            return
        current = self.devices.power.get(dev.did)
        if current is None:
            return
        did = dev.did
        # 等云端真正返回才更新显示；期间该行转圈并忽略重复点击
        self._set_busy(self.devices, did, True)

        def ok(new_state):
            self.devices.set_power({did: new_state})
            self._recent[did] = time.monotonic()
            self.devices.set_busy(did, False)
            self.status.setText("")

        def err(exc):
            self.devices.set_busy(did, False)
            self.status.setText(f"{dev.name}：{exc}")

        self._jobs.submit(lambda: self._svc.toggle_power(did, current),
                          ok, err, priority=PRIORITY_CONTROL)

    def _on_scene_clicked(self, index) -> None:
        sc = self.scenes.item_at(index)
        if sc is None or sc.scene_id in self.scenes.busy:
            return
        self._set_busy(self.scenes, sc.scene_id, True)

        def ok(_r):
            self.scenes.set_busy(sc.scene_id, False)
            self.status.setText(f"已执行：{sc.name}")

        def err(exc):
            self.scenes.set_busy(sc.scene_id, False)
            self.status.setText(str(exc))

        self._jobs.submit(lambda: self._svc.run_scene(sc), ok, err,
                          priority=PRIORITY_CONTROL)

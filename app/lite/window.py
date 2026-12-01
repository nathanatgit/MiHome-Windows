# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Lite 主窗口：登录页 + 设备页 + 场景页，全部为普通 QWidget，无特效。

service 为鸭子类型（MijiaService 或 FakeService）。
开关不做乐观更新：点下后该行转圈，云端返回后才改状态。
"""

import dataclasses
import json

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QHBoxLayout, QLabel,
    QMainWindow, QPushButton, QScrollArea, QScroller, QScrollerProperties,
    QStackedWidget, QVBoxLayout, QWidget,
)

from app.core import _json_store
from app.core.jobs import PRIORITY_CONTROL, JobExecutor
from app.core.models import DeviceInfo
from app.lite.models import DeviceModel, RowDelegate, SceneModel, TouchListView
from app.lite.qr import render_qr
from app.lite.winutil import keep_awake

STATE_REFRESH_MS = 15_000   # 开关状态
LIST_REFRESH_MS = 300_000   # 设备列表 + 场景
STATE_CHUNK = 8             # 小块提交，用户操作可在块间插队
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


def _touch_scroll(viewport) -> None:
    QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.TouchGesture)
    sc = QScroller.scroller(viewport)
    props = sc.scrollerProperties()
    props.setScrollMetric(QScrollerProperties.ScrollMetric.DragStartDistance, 0.002)
    props.setScrollMetric(QScrollerProperties.ScrollMetric.MousePressEventDelay, 0.0)
    sc.setScrollerProperties(props)


def _load_cache():
    try:
        raw = json.loads(_json_store.data_file(_CACHE_FILE).read_text(encoding="utf-8"))
        return [DeviceInfo(**d) for d in raw["devices"]], raw["power"]
    except Exception:  # 无缓存或损坏：当作没有
        return [], {}


def _save_cache(devices, power) -> None:
    _json_store.data_file(_CACHE_FILE).write_text(json.dumps(
        {"devices": [dataclasses.asdict(d) for d in devices], "power": power},
        ensure_ascii=False), encoding="utf-8")


class LiteWindow(QMainWindow):
    def __init__(self, service, state_refresh_ms: int = STATE_REFRESH_MS,
                 list_refresh_ms: int = LIST_REFRESH_MS, use_cache: bool = True):
        super().__init__()
        self.setWindowTitle("米家 Lite")
        self.setStyleSheet(STYLE)
        self._svc = service
        self._use_cache = use_cache
        self._jobs = JobExecutor(self)
        self._state_loading = False
        self._room_key = ""
        self._in_main = False

        self.devices = DeviceModel(self)
        self.scenes = SceneModel(self)

        root = QWidget()
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # 顶栏
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 8, 8, 4)
        self.tab_dev = QPushButton("设备")
        self.tab_scn = QPushButton("场景")
        grp = QButtonGroup(self)
        for b in (self.tab_dev, self.tab_scn):
            b.setCheckable(True)
            grp.addButton(b)
        self.tab_dev.setChecked(True)
        self.tab_dev.clicked.connect(lambda: self._show_page(PAGE_DEVICES))
        self.tab_scn.clicked.connect(lambda: self._show_page(PAGE_SCENES))
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_full = QPushButton("全屏")
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        self.btn_quit = QPushButton("退出")
        self.btn_quit.clicked.connect(self.close)
        for w in (self.tab_dev, self.tab_scn):
            bar.addWidget(w)
        bar.addStretch(1)
        for w in (self.btn_refresh, self.btn_full, self.btn_quit):
            bar.addWidget(w)
        col.addLayout(bar)

        # 房间筛选条（横向滚动）
        self.room_scroll = QScrollArea()
        self.room_scroll.setFixedHeight(66)
        self.room_scroll.setWidgetResizable(True)
        self.room_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.room_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.room_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        _touch_scroll(self.room_scroll.viewport())
        host = QWidget()
        self._room_lay = QHBoxLayout(host)
        self._room_lay.setContentsMargins(8, 4, 8, 4)
        self._room_lay.setSpacing(6)
        self.room_scroll.setWidget(host)
        self._room_group = QButtonGroup(self)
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

        self.dev_view = self._make_view(self.devices, RowDelegate(devices=self.devices))
        self.dev_view.clicked.connect(self._on_device_clicked)
        self.scn_view = self._make_view(self.scenes, RowDelegate(scenes=self.scenes))
        self.scn_view.clicked.connect(self._on_scene_clicked)

        self.status = QLabel("")
        self.status.setObjectName("status")
        col.addWidget(self.status)

        self._set_chrome(False)

        # 自动刷新
        if state_refresh_ms:
            self._state_timer = QTimer(self, interval=state_refresh_ms)
            self._state_timer.timeout.connect(self._refresh_states)
            self._state_timer.start()
        if list_refresh_ms:
            self._list_timer = QTimer(self, interval=list_refresh_ms)
            self._list_timer.timeout.connect(self.refresh)
            self._list_timer.start()

        # 转圈动画：只重绘忙碌的行，无忙碌行时停止
        self._anim = QTimer(self, interval=80)
        self._anim.timeout.connect(self._anim_tick)

    def _make_view(self, model, delegate) -> TouchListView:
        v = TouchListView()
        v.setModel(model)
        v.setItemDelegate(delegate)
        v.setUniformItemSizes(True)
        v.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        v.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        v.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        v.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        _touch_scroll(v.viewport())
        self.stack.addWidget(v)
        return v

    # ---------- 生命周期 / 全屏 ----------

    def start(self) -> None:
        # 有缓存先画出来，登录检查与刷新在后台进行
        if self._use_cache:
            devices, power = _load_cache()
            if devices:
                self.devices.set_devices(devices)
                self.devices.power.update(power)
                self._rebuild_rooms()
                self._enter_main(refresh=False)
        self._jobs.submit(self._svc.login_status, self._on_login_status, self._on_error)

    def closeEvent(self, event) -> None:
        keep_awake(False)
        self._jobs.shutdown()
        super().closeEvent(event)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
        elif e.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.set_fullscreen(False)

    def set_fullscreen(self, on: bool) -> None:
        self.showFullScreen() if on else self.showNormal()
        keep_awake(on)
        self.btn_full.setText("退出全屏" if on else "全屏")
        self.btn_quit.setVisible(on and self._in_main)

    def toggle_fullscreen(self) -> None:
        self.set_fullscreen(not self.isFullScreen())

    # ---------- 登录 ----------

    def _on_login_status(self, ok: bool) -> None:
        if not ok:
            self._begin_login()
        elif self._in_main:
            self.refresh()
        else:
            self._enter_main()

    def _begin_login(self) -> None:
        self._in_main = False
        self._set_chrome(False)
        self.stack.setCurrentIndex(PAGE_LOGIN)
        self.login_retry.hide()
        self.login_qr.clear()
        self.login_info.setText("正在获取登录二维码…")

        def got(data):
            if data is None:  # 本地凭据已自动刷新
                self._enter_main()
                return
            self.login_qr.setPixmap(render_qr(data["loginUrl"], 320))
            self.login_info.setText("请用米家 App 扫码登录")
            self._jobs.submit(lambda: self._svc.qr_login_wait(data),
                              lambda _r: self._enter_main(), self._login_failed)

        self._jobs.submit(self._svc.qr_login_begin, got, self._login_failed)

    def _login_failed(self, exc: Exception) -> None:
        self.login_qr.clear()
        self.login_info.setText(str(exc) or "登录失败")
        self.login_retry.show()

    # ---------- 数据 ----------

    def _enter_main(self, refresh: bool = True) -> None:
        self._in_main = True
        self._set_chrome(True)
        self._show_page(PAGE_DEVICES)
        if refresh:
            self.refresh()

    def _set_chrome(self, on: bool) -> None:
        for w in (self.tab_dev, self.tab_scn, self.btn_refresh):
            w.setVisible(on)
        self.room_scroll.setVisible(on and self.stack.currentWidget() is self.dev_view)
        self.btn_quit.setVisible(on and self.isFullScreen())

    def _show_page(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        self.room_scroll.setVisible(page == PAGE_DEVICES)
        (self.tab_dev if page == PAGE_DEVICES else self.tab_scn).setChecked(True)

    def refresh(self) -> None:
        """设备列表 + 场景 + 开关状态。"""
        self.status.setText("正在加载…")
        self._jobs.submit(self._svc.list_devices, self._on_devices, self._on_error)
        self._jobs.submit(self._svc.scene_list, self.scenes.set_scenes, self._on_error)

    def _on_devices(self, devices: list) -> None:
        self.devices.set_devices(devices)
        self._rebuild_rooms()
        self.status.setText("")
        self._refresh_states()

    def _refresh_states(self) -> None:
        """只刷开关状态，切小块提交；正在等写结果的设备不被回读覆盖。"""
        if self._state_loading or not self._in_main:
            return
        dids = self.devices.online_dids()
        chunks = [dids[i:i + STATE_CHUNK] for i in range(0, len(dids), STATE_CHUNK)]
        if not chunks:
            return
        self._state_loading = True
        left = [len(chunks)]

        def done():
            left[0] -= 1
            if left[0] == 0:
                self._state_loading = False
                _save_cache(self.devices.all_devices(), self.devices.power)

        def ok(states: dict):
            self.devices.set_power({k: v for k, v in states.items()
                                    if k not in self.devices.busy})
            done()

        def err(exc: Exception):
            self._on_error(exc)
            done()

        for c in chunks:
            self._jobs.submit(lambda c=c: self._svc.power_states(c), ok, err)

    def _on_error(self, exc: Exception) -> None:
        self.status.setText(str(exc))

    def _rebuild_rooms(self) -> None:
        for b in self._room_group.buttons():
            self._room_group.removeButton(b)
        while self._room_lay.count():
            item = self._room_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        entries = [("", "全部")] + self.devices.rooms()
        if self._room_key not in {k for k, _ in entries}:
            self._room_key = ""
            self.devices.set_room(None)
        for key, name in entries:
            b = QPushButton(name)
            b.setCheckable(True)
            b.setChecked(key == self._room_key)
            b.clicked.connect(lambda _c=False, k=key: self._select_room(k))
            self._room_group.addButton(b)
            self._room_lay.addWidget(b)
        self._room_lay.addStretch(1)

    def _select_room(self, key: str) -> None:
        self._room_key = key
        self.devices.set_room(key or None)

    # ---------- 操作 ----------

    def _set_busy(self, model, key: str, flag: bool) -> None:
        model.set_busy(key, flag)
        if flag and not self._anim.isActive():
            self._anim.start()

    def _anim_tick(self) -> None:
        self.devices.tick()
        self.scenes.tick()
        if not (self.devices.busy or self.scenes.busy):
            self._anim.stop()

    def _on_device_clicked(self, index) -> None:
        dev = self.devices.item_at(index)
        if dev is None or not dev.online or dev.did in self.devices.busy:
            return
        current = self.devices.power.get(dev.did)
        if current is None:
            return
        did = dev.did
        self._set_busy(self.devices, did, True)

        def ok(new_state):
            self.devices.set_power({did: new_state})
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

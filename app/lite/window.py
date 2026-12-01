# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Lite 主窗口：登录页 + 设备页 + 场景页，全部为普通 QWidget，无动画与特效。

service 为鸭子类型（MijiaService 或 FakeService），便于离线测试。
"""

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QHBoxLayout, QLabel, QListView,
    QMainWindow, QPushButton, QScrollArea, QScroller, QStackedWidget,
    QVBoxLayout, QWidget,
)

from app.core.jobs import PRIORITY_CONTROL, JobExecutor
from app.lite.models import DeviceModel, RowDelegate, SceneModel
from app.lite.qr import render_qr

# 窗口可见且处于前台时的自动刷新间隔；0 关闭。中控场景下 60s 足够，
# 上游客户端是 3s，这是主要的后台开销来源之一。
AUTO_REFRESH_MS = 60_000

STYLE = """
QWidget { background: #1e2125; color: #f0f0f0; font-family: "Microsoft YaHei UI"; font-size: 15px; }
QPushButton { background: #2a2e33; border: none; padding: 0 18px; min-height: 52px; min-width: 64px; }
QPushButton:checked { background: #3a6ea5; }
QPushButton:pressed { background: #363b41; }
QLabel#status { color: #9aa0a6; font-size: 13px; padding: 4px 12px; }
QListView { border: none; }
QScrollBar:vertical { width: 6px; background: transparent; }
QScrollBar::handle:vertical { background: #4a5057; min-height: 40px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""

PAGE_LOGIN, PAGE_DEVICES, PAGE_SCENES = 0, 1, 2


def _touch_scroll(view: QAbstractItemView) -> None:
    view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    QScroller.grabGesture(view.viewport(), QScroller.ScrollerGestureType.TouchGesture)


class LiteWindow(QMainWindow):
    def __init__(self, service, auto_refresh_ms: int = AUTO_REFRESH_MS):
        super().__init__()
        self.setWindowTitle("米家 Lite")
        self.setStyleSheet(STYLE)
        self._svc = service
        # 懒定时器：空闲时不唤醒 CPU
        self._jobs = JobExecutor(self, lazy_timer=True)
        self._loading = False
        self._login_gen = 0
        self._room_key = ""

        self.devices = DeviceModel(self)
        self.scenes = SceneModel(self)

        root = QWidget()
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # 顶栏：页签 + 刷新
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
        bar.addWidget(self.tab_dev)
        bar.addWidget(self.tab_scn)
        bar.addStretch(1)
        bar.addWidget(self.btn_refresh)
        col.addLayout(bar)

        # 房间筛选条（横向滚动）
        self.room_scroll = QScrollArea()
        self.room_scroll.setFixedHeight(66)
        self.room_scroll.setWidgetResizable(True)
        self.room_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.room_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.room_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        QScroller.grabGesture(self.room_scroll.viewport(),
                              QScroller.ScrollerGestureType.TouchGesture)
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

        self.dev_view = QListView()
        self.dev_view.setModel(self.devices)
        self.dev_view.setItemDelegate(RowDelegate(self.dev_view, devices=self.devices))
        self.dev_view.setUniformItemSizes(True)
        self.dev_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.dev_view.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        _touch_scroll(self.dev_view)
        self.dev_view.clicked.connect(self._on_device_clicked)
        self.stack.addWidget(self.dev_view)

        self.scn_view = QListView()
        self.scn_view.setModel(self.scenes)
        self.scn_view.setItemDelegate(RowDelegate(self.scn_view, scenes=self.scenes))
        self.scn_view.setUniformItemSizes(True)
        self.scn_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.scn_view.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        _touch_scroll(self.scn_view)
        self.scn_view.clicked.connect(self._on_scene_clicked)
        self.stack.addWidget(self.scn_view)

        self.status = QLabel("")
        self.status.setObjectName("status")
        col.addWidget(self.status)

        self._set_chrome_visible(False)

        self._auto = QTimer(self)
        self._auto.setInterval(auto_refresh_ms or 60_000)
        self._auto.timeout.connect(self._auto_tick)
        self._auto_ms = auto_refresh_ms

    # ---------- 生命周期 ----------

    def start(self) -> None:
        self._jobs.submit(self._svc.login_status, self._on_login_status, self._on_error)

    def closeEvent(self, event) -> None:
        self._auto.stop()
        self._jobs.shutdown()
        super().closeEvent(event)

    def event(self, e) -> bool:
        # 最小化/切走时不刷新；回到前台时若数据已旧则补一次
        if e.type() == QEvent.Type.WindowActivate and self._auto_ms and self.stack.currentIndex() != PAGE_LOGIN:
            self._auto.start()
        elif e.type() == QEvent.Type.WindowDeactivate:
            self._auto.stop()
        return super().event(e)

    # ---------- 登录 ----------

    def _on_login_status(self, ok: bool) -> None:
        if ok:
            self._enter_main()
        else:
            self._begin_login()

    def _begin_login(self) -> None:
        self._login_gen += 1
        gen = self._login_gen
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

    def _enter_main(self) -> None:
        self._login_gen += 1  # 作废在途的登录回调
        self._set_chrome_visible(True)
        self._show_page(PAGE_DEVICES)
        self.refresh()
        if self._auto_ms and self.isActiveWindow():
            self._auto.start()

    def _set_chrome_visible(self, on: bool) -> None:
        for w in (self.tab_dev, self.tab_scn, self.btn_refresh):
            w.setVisible(on)
        self.room_scroll.setVisible(on and self.stack.currentIndex() == PAGE_DEVICES)

    def _show_page(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        self.room_scroll.setVisible(page == PAGE_DEVICES)
        (self.tab_dev if page == PAGE_DEVICES else self.tab_scn).setChecked(True)

    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        self.btn_refresh.setEnabled(False)
        self.status.setText("正在加载…")
        self._jobs.submit(self._svc.list_devices, self._on_devices, self._on_load_error)
        self._jobs.submit(self._svc.scene_list, self._on_scenes, self._on_error)

    def _auto_tick(self) -> None:
        if self.isVisible() and self.isActiveWindow() and not self.isMinimized():
            self.refresh()

    def _on_devices(self, devices: list) -> None:
        self.devices.set_devices(devices)
        self._rebuild_rooms()
        dids = self.devices.online_dids()
        if not dids:
            self._done_loading("没有在线设备")
            return
        self._jobs.submit(lambda: self._svc.power_states(dids),
                          self._on_power, self._on_load_error)

    def _on_power(self, states: dict) -> None:
        self.devices.set_power(states)
        self._done_loading("")

    def _on_scenes(self, scenes: list) -> None:
        self.scenes.set_scenes(scenes)

    def _on_load_error(self, exc: Exception) -> None:
        self._done_loading(f"加载失败：{exc}")

    def _done_loading(self, msg: str) -> None:
        self._loading = False
        self.btn_refresh.setEnabled(True)
        self.status.setText(msg)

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
        self.devices.set_busy(did, True)

        def ok(new_state):
            self.devices.power[did] = new_state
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
        self.scenes.set_busy(sc.scene_id, True)

        def ok(_r):
            self.scenes.set_busy(sc.scene_id, False)
            self.status.setText(f"已执行：{sc.name}")

        def err(exc):
            self.scenes.set_busy(sc.scene_id, False)
            self.status.setText(str(exc))

        self._jobs.submit(lambda: self._svc.run_scene(sc), ok, err,
                          priority=PRIORITY_CONTROL)

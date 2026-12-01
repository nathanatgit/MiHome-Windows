# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Lite 主窗口：参照米家平板版的布局——顶部家庭名与操作、房间标签、场景胶囊、设备卡片网格。

service 为鸭子类型（MijiaService 或 FakeService）。
开关不做乐观更新：点下后该卡片电源键位置转圈，云端返回后才改状态。
"""

import dataclasses
import json

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QHBoxLayout, QLabel, QMainWindow, QPushButton,
    QScrollArea, QScroller, QScrollerProperties, QStackedWidget, QVBoxLayout,
    QWidget,
)

from app.core import _json_store
from app.core.jobs import PRIORITY_CONTROL, PRIORITY_IDLE, JobExecutor
from app.core.models import DeviceInfo
from app.lite.models import CardDelegate, CardView, DeviceModel
from app.lite.qr import render_qr
from app.lite.winutil import keep_awake

STATE_REFRESH_MS = 15_000   # 开关状态
LIST_REFRESH_MS = 300_000   # 设备列表 + 场景
STATE_CHUNK = 8             # 小块提交，用户操作可在块间插队
_CACHE_FILE = "lite_cache.json"

STYLE = """
QWidget { background: #9ab88e; color: #1d2b22; font-family: "Microsoft YaHei UI"; font-size: 15px; }
QLabel#home { font-size: 28px; padding-left: 12px; }
QLabel#status { color: #4d6a45; font-size: 13px; padding: 4px 16px; }
QPushButton { background: transparent; border: none; padding: 0 16px; min-height: 48px; }
QPushButton:pressed { background: rgba(0,0,0,30); }
QPushButton#tab { color: #5a7852; font-size: 17px; border-bottom: 3px solid transparent; }
QPushButton#tab:checked { color: #1d2b22; font-weight: bold; border-bottom: 3px solid #1d2b22; }
QPushButton#chip { background: #e6ede3; border-radius: 24px; padding: 0 22px; margin: 4px 4px; }
QPushButton#chip:pressed { background: #cfd9cb; }
QPushButton#chip:disabled { color: #6b786f; }
QAbstractScrollArea { background: transparent; }
"""

PAGE_LOGIN, PAGE_DEVICES = 0, 1


def _touch_scroll(viewport) -> None:
    QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.TouchGesture)
    sc = QScroller.scroller(viewport)
    props = sc.scrollerProperties()
    props.setScrollMetric(QScrollerProperties.ScrollMetric.DragStartDistance, 0.002)
    props.setScrollMetric(QScrollerProperties.ScrollMetric.MousePressEventDelay, 0.0)
    sc.setScrollerProperties(props)


def _strip(height: int):
    """横向可触摸滚动的按钮条，返回 (滚动区, 布局)。"""
    sa = QScrollArea()
    sa.setFixedHeight(height)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QScrollArea.Shape.NoFrame)
    sa.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    _touch_scroll(sa.viewport())
    host = QWidget()
    lay = QHBoxLayout(host)
    lay.setContentsMargins(12, 0, 12, 0)
    lay.setSpacing(4)
    sa.setWidget(host)
    return sa, lay


def _clear(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().deleteLater()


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
        self.scenes: list = []
        self.scene_busy: set[str] = set()
        self.devices = DeviceModel(self)

        root = QWidget()
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # 顶部：家庭名 + 操作
        self.header = QWidget()
        bar = QHBoxLayout(self.header)
        bar.setContentsMargins(8, 10, 8, 0)
        self.home_label = QLabel("米家")
        self.home_label.setObjectName("home")
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_full = QPushButton("全屏")
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        self.btn_quit = QPushButton("退出")
        self.btn_quit.clicked.connect(self.close)
        bar.addWidget(self.home_label)
        bar.addStretch(1)
        for b in (self.btn_refresh, self.btn_full, self.btn_quit):
            bar.addWidget(b)
        col.addWidget(self.header)

        # 房间标签、场景胶囊
        self.room_scroll, self._room_lay = _strip(56)
        self._room_group = QButtonGroup(self)
        col.addWidget(self.room_scroll)
        self.scene_scroll, self._scene_lay = _strip(60)
        col.addWidget(self.scene_scroll)

        # 页面：登录 / 设备卡片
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

        self.dev_view = CardView()
        self.dev_view.setModel(self.devices)
        self.dev_view.setItemDelegate(CardDelegate(self.dev_view, self.devices))
        _touch_scroll(self.dev_view.viewport())
        self.dev_view.clicked.connect(self._on_device_clicked)
        self.stack.addWidget(self.dev_view)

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

        # 转圈动画：只重绘忙碌的卡片，无忙碌项时停止
        self._anim = QTimer(self, interval=80)
        self._anim.timeout.connect(self._anim_tick)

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
        self.stack.setCurrentIndex(PAGE_DEVICES)
        if refresh:
            self.refresh()

    def _set_chrome(self, on: bool) -> None:
        self.btn_refresh.setVisible(on)
        self.room_scroll.setVisible(on)
        self.scene_scroll.setVisible(on and bool(self.scenes))
        self.btn_quit.setVisible(on and self.isFullScreen())

    def refresh(self) -> None:
        """设备列表 + 场景 + 开关状态 + 图标。"""
        self.status.setText("正在加载…")
        self._jobs.submit(self._svc.list_devices, self._on_devices, self._on_error)
        self._jobs.submit(self._svc.scene_list, self._on_scenes, self._on_error)

    def _on_devices(self, devices: list) -> None:
        self.devices.set_devices(devices)
        if devices:
            self.home_label.setText(devices[0].home_name)
        self._rebuild_rooms()
        self.status.setText("")
        self._refresh_states()
        self._load_icons(devices)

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

    def _load_icons(self, devices: list) -> None:
        """图标走后台低优先级；core 层已有磁盘缓存，之后启动只读本地文件。"""
        models = sorted({d.model for d in devices if d.model} - set(self.devices.icons))
        if not models:
            return

        def got_urls(urls: dict):
            for model, url in urls.items():
                if url:
                    self._jobs.submit(
                        lambda m=model, u=url: self._svc.icon_file(m, u),
                        lambda path, m=model: path and self.devices.set_icon(m, QPixmap(str(path))),
                        priority=PRIORITY_IDLE)

        self._jobs.submit(lambda: self._svc.icon_urls(models), got_urls,
                          priority=PRIORITY_IDLE)

    def _on_error(self, exc: Exception) -> None:
        self.status.setText(str(exc))

    def _rebuild_rooms(self) -> None:
        for b in self._room_group.buttons():
            self._room_group.removeButton(b)
        _clear(self._room_lay)
        entries = [("", "全屋")] + self.devices.rooms()
        if self._room_key not in {k for k, _ in entries}:
            self._room_key = ""
            self.devices.set_room(None)
        for key, name in entries:
            b = QPushButton(name)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.setChecked(key == self._room_key)
            b.clicked.connect(lambda _c=False, k=key: self._select_room(k))
            self._room_group.addButton(b)
            self._room_lay.addWidget(b)
        self._room_lay.addStretch(1)

    def _select_room(self, key: str) -> None:
        self._room_key = key
        self.devices.set_room(key or None)

    def _on_scenes(self, scenes: list) -> None:
        self.scenes = scenes
        _clear(self._scene_lay)
        for sc in scenes:
            b = QPushButton(sc.name)
            b.setObjectName("chip")
            b.clicked.connect(lambda _c=False, s=sc, btn=b: self._run_scene(s, btn))
            self._scene_lay.addWidget(b)
        self._scene_lay.addStretch(1)
        self.scene_scroll.setVisible(self._in_main and bool(scenes))

    # ---------- 操作 ----------

    def _anim_tick(self) -> None:
        self.devices.tick()
        if not self.devices.busy:
            self._anim.stop()

    def _on_device_clicked(self, index) -> None:
        dev = self.devices.item_at(index)
        if dev is None or not dev.online or dev.did in self.devices.busy:
            return
        current = self.devices.power.get(dev.did)
        if current is None:
            return
        did = dev.did
        self.devices.set_busy(did, True)
        if not self._anim.isActive():
            self._anim.start()

        def ok(new_state):
            self.devices.set_power({did: new_state})
            self.devices.set_busy(did, False)
            self.status.setText("")

        def err(exc):
            self.devices.set_busy(did, False)
            self.status.setText(f"{dev.name}：{exc}")

        self._jobs.submit(lambda: self._svc.toggle_power(did, current),
                          ok, err, priority=PRIORITY_CONTROL)

    def _run_scene(self, sc, btn) -> None:
        if sc.scene_id in self.scene_busy:
            return
        self.scene_busy.add(sc.scene_id)
        name = btn.text()
        btn.setText(name + " …")

        def finish(msg):
            self.scene_busy.discard(sc.scene_id)
            btn.setText(name)
            self.status.setText(msg)

        self._jobs.submit(lambda: self._svc.run_scene(sc),
                          lambda _r: finish(f"已执行：{sc.name}"),
                          lambda exc: finish(str(exc)),
                          priority=PRIORITY_CONTROL)

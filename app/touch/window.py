# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Touch 主窗口：参照米家平板版——顶部家庭名与操作、页签（设备 / 自动化）、房间标签、卡片网格。

service 为鸭子类型（MijiaService 或 FakeService）。
开关不做乐观更新：点电源键后该卡片转圈，云端返回后才改状态；点卡片其余部分弹出详情。
"""

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QMainWindow, QPushButton, QScrollArea,
    QStackedWidget, QVBoxLayout, QWidget,
)

from app.core.jobs import PRIORITY_CONTROL, PRIORITY_IDLE, JobExecutor
from app.touch import i18n, store
from app.touch.cards import SIZES, CardPainter, build_quick, power_hit
from app.touch.i18n import tr
from app.touch.grid import CardGrid, touch_scroll
from app.touch.qr import render_qr
from app.touch.sheet import Overlay, open_detail, open_sort
from app.touch.theme import DARK, LIGHT, stylesheet
from app.touch.winutil import keep_awake

STATE_REFRESH_MS = 15_000   # 开关状态
LIST_REFRESH_MS = 300_000   # 设备列表 + 场景
STATE_CHUNK = 8             # 小块提交，用户操作可在块间插队

PAGE_LOGIN, PAGE_DEVICES, PAGE_SCENES = 0, 1, 2


def _strip(height: int):
    """横向可触摸滚动的按钮条，返回 (滚动区, 布局)。"""
    sa = QScrollArea()
    sa.setFixedHeight(height)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QScrollArea.Shape.NoFrame)
    sa.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    touch_scroll(sa.viewport())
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


class TouchWindow(QMainWindow):
    def __init__(self, service, state_refresh_ms: int = STATE_REFRESH_MS,
                 list_refresh_ms: int = LIST_REFRESH_MS, use_cache: bool = True):
        super().__init__()
        self.setWindowTitle("米家 Touch")
        self._svc = service
        self._use_cache = use_cache
        self._jobs = JobExecutor(self)
        self._state_loading = False
        self._room_key = ""
        self._in_main = False
        self.settings = store.load_settings()
        self.all_devices: list = []
        self.scenes: list = []
        i18n.lang = self.settings["lang"]
        self.cp = CardPainter(DARK if self.settings["dark"] else LIGHT)
        self.cp.sizes = self.settings["sizes"]  # 与设置共用同一个 dict，改一处两边同步
        self._sliding = None       # 正在拖滑块的设备 did（该卡片要实时重绘）
        self._slide_old = None
        self._quick_req: set[str] = set()  # 已请求过快捷控件的设备

        root = QWidget()
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # 顶部：家庭名 + 操作
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 10, 8, 0)
        self.home_label = QLabel()
        self.home_label.setObjectName("home")
        self.btn_sort = QPushButton()
        self.btn_sort.clicked.connect(lambda: open_sort(self.overlay, self.settings, self._sort_changed))
        self.btn_theme = QPushButton()
        self.btn_theme.clicked.connect(self.toggle_dark)
        self.btn_refresh = QPushButton()
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_full = QPushButton()
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        self.btn_quit = QPushButton()
        self.btn_quit.clicked.connect(self.close)
        self.btn_lang = QPushButton()
        self.btn_lang.clicked.connect(self.toggle_lang)
        bar.addWidget(self.home_label)
        bar.addStretch(1)
        self._bar_buttons = (self.btn_sort, self.btn_theme, self.btn_refresh)
        for b in (*self._bar_buttons, self.btn_full, self.btn_quit, self.btn_lang):
            bar.addWidget(b)
        col.addLayout(bar)

        # 页签：设备 / 自动化
        tabs = QHBoxLayout()
        tabs.setContentsMargins(12, 0, 12, 0)
        self.tab_dev = QPushButton()
        self.tab_scn = QPushButton()
        grp = QButtonGroup(self)
        for b in (self.tab_dev, self.tab_scn):
            b.setObjectName("ptab")
            b.setCheckable(True)
            grp.addButton(b)
            tabs.addWidget(b)
        tabs.addStretch(1)
        self.tab_dev.setChecked(True)
        self.tab_dev.clicked.connect(lambda: self._show_page(PAGE_DEVICES))
        self.tab_scn.clicked.connect(lambda: self._show_page(PAGE_SCENES))
        self.tabs_host = QWidget()
        self.tabs_host.setLayout(tabs)
        col.addWidget(self.tabs_host)

        # 房间标签（仅设备页）
        self.room_scroll, self._room_lay = _strip(52)
        self._room_group = QButtonGroup(self)
        col.addWidget(self.room_scroll)

        # 页面：登录 / 设备网格 / 自动化网格
        self.stack = QStackedWidget()
        col.addWidget(self.stack, 1)

        self.login_info = QLabel(tr("正在检查登录状态…"))
        self.login_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.login_qr = QLabel()
        self.login_qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.login_retry = QPushButton()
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

        busy = self.cp.busy
        self.dev_grid = CardGrid(
            lambda d: d.did, self.cp.draw_device, lambda d: d.did in busy or d.did == self._sliding,
            span_of=lambda d: SIZES[self.cp.sizes.get(d.did, "small")], slider_at=self._slider_at)
        self.dev_grid.tapped.connect(self._on_device_tap)
        self.dev_grid.slider_changed.connect(self._on_slider)
        self.dev_grid.reordered.connect(self._on_reordered)
        self.stack.addWidget(self.dev_grid)
        self.scn_grid = CardGrid(lambda s: s.scene_id, self.cp.draw_scene,
                                 lambda s: s.scene_id in busy, reorderable=False)
        self.scn_grid.tapped.connect(self._on_scene_tap)
        self.stack.addWidget(self.scn_grid)

        self.status = QLabel("")
        self.status.setObjectName("status")
        col.addWidget(self.status)

        self.overlay = Overlay(root)
        self.overlay.setGeometry(root.rect())
        self._root = root
        self._apply_theme()
        self._retranslate()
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

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.overlay.setGeometry(self._root.rect())

    # ---------- 语言 ----------

    def _set_home_label(self) -> None:
        self.home_label.setText(self.all_devices[0].home_name if self.all_devices else tr("米家"))

    def _retranslate(self) -> None:
        """按当前语言重设所有界面文字，并让卡片缓存失效重绘。"""
        self.btn_sort.setText(tr("排序"))
        self.btn_refresh.setText(tr("刷新"))
        self.btn_quit.setText(tr("退出"))
        self.btn_full.setText(tr("退出全屏" if self.isFullScreen() else "全屏"))
        self.btn_theme.setText(tr("日间" if self.settings["dark"] else "夜间"))
        self.btn_lang.setText("EN" if i18n.lang == "zh" else "中")
        self.tab_dev.setText(tr("设备"))
        self.tab_scn.setText(tr("自动化"))
        self.login_retry.setText(tr("重新获取二维码"))
        self._set_home_label()
        self._rebuild_rooms()
        self.dev_grid.invalidate()
        self.scn_grid.invalidate()

    def toggle_lang(self) -> None:
        i18n.lang = self.settings["lang"] = "en" if i18n.lang == "zh" else "zh"
        store.save_settings(self.settings)
        self.overlay.hide()
        self.status.setText("")
        self._retranslate()

    # ---------- 主题 ----------

    def _apply_theme(self) -> None:
        dark = self.settings["dark"]
        self.cp.theme = DARK if dark else LIGHT
        self.setStyleSheet(stylesheet(self.cp.theme))
        self.btn_theme.setText(tr("日间" if dark else "夜间"))
        self.overlay.set_theme(self.cp.theme)
        for g in (self.dev_grid, self.scn_grid):
            g.set_bg(self.cp.theme["bg"])

    def toggle_dark(self) -> None:
        self.settings["dark"] = not self.settings["dark"]
        store.save_settings(self.settings)
        self._apply_theme()

    # ---------- 生命周期 / 全屏 ----------

    def start(self) -> None:
        # 有缓存先画出来，登录检查与刷新在后台进行
        if self._use_cache:
            devices, power = store.load_cache()
            if devices:
                self.all_devices = devices
                self.cp.power.update(power)
                self._devices_changed()
                self._enter_main(refresh=False)
        self._jobs.submit(self._svc.login_status, self._on_login_status, self._on_error)

    def closeEvent(self, event) -> None:
        keep_awake(False)
        self._jobs.shutdown()
        super().closeEvent(event)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
        elif e.key() == Qt.Key.Key_Escape:
            if self.overlay.isVisible():
                self.overlay.hide()
            elif self.isFullScreen():
                self.set_fullscreen(False)

    def set_fullscreen(self, on: bool) -> None:
        self.showFullScreen() if on else self.showNormal()
        keep_awake(on)
        self.btn_full.setText(tr("退出全屏" if on else "全屏"))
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
        self.login_info.setText(tr("正在获取登录二维码…"))

        def got(data):
            if data is None:  # 本地凭据已自动刷新
                self._enter_main()
                return
            self.login_qr.setPixmap(render_qr(data["loginUrl"], 320))
            self.login_info.setText(tr("请用米家 App 扫码登录"))
            self._jobs.submit(lambda: self._svc.qr_login_wait(data),
                              lambda _r: self._enter_main(), self._login_failed)

        self._jobs.submit(self._svc.qr_login_begin, got, self._login_failed)

    def _login_failed(self, exc: Exception) -> None:
        self.login_qr.clear()
        self.login_info.setText(str(exc) or tr("登录失败"))
        self.login_retry.show()

    # ---------- 页面 / 数据 ----------

    def _enter_main(self, refresh: bool = True) -> None:
        self._in_main = True
        self._set_chrome(True)
        self._show_page(PAGE_DEVICES)
        if refresh:
            self.refresh()

    def _set_chrome(self, on: bool) -> None:
        for b in self._bar_buttons:
            b.setVisible(on)
        self.tabs_host.setVisible(on)
        self.room_scroll.setVisible(on and self.stack.currentIndex() == PAGE_DEVICES)
        self.btn_quit.setVisible(on and self.isFullScreen())

    def _show_page(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        self.room_scroll.setVisible(page == PAGE_DEVICES)
        self.btn_sort.setVisible(page == PAGE_DEVICES)
        (self.tab_dev if page == PAGE_DEVICES else self.tab_scn).setChecked(True)

    def refresh(self) -> None:
        """设备列表 + 场景 + 开关状态 + 图标。"""
        self.status.setText(tr("正在加载…"))
        self._jobs.submit(self._svc.list_devices, self._on_devices, self._on_error)
        self._jobs.submit(self._svc.scene_list, self._on_scenes, self._on_error)

    def _on_devices(self, devices: list) -> None:
        self.all_devices = devices
        self._set_home_label()
        self._devices_changed()
        self.status.setText("")
        self._refresh_states()
        self._load_icons(devices)

    def _devices_changed(self) -> None:
        self._rebuild_rooms()
        self._apply_view()

    def _apply_view(self) -> None:
        """按房间过滤 + 排序，刷新设备网格。"""
        s = self.settings
        rows = [d for d in self.all_devices
                if not self._room_key or f"{d.home_name}/{d.room_name}" == self._room_key]
        self.dev_grid.set_items(store.sort_devices(rows, self.cp.power, s["sort"], s["desc"], s["order"]))
        if self._in_main:
            for d in rows:
                if d.online and self.cp.sizes.get(d.did, "small") != "small":
                    self._load_quick(d)

    def _refresh_states(self) -> None:
        """只刷开关状态，切小块提交；正在等写结果的设备不被回读覆盖。"""
        if self._state_loading or not self._in_main:
            return
        dids = [d.did for d in self.all_devices if d.online]
        chunks = [dids[i:i + STATE_CHUNK] for i in range(0, len(dids), STATE_CHUNK)]
        if not chunks:
            return
        self._state_loading = True
        left = [len(chunks)]

        def done():
            left[0] -= 1
            if left[0] == 0:
                self._state_loading = False
                store.save_cache(self.all_devices, self.cp.power)
                self.dev_grid.invalidate()
                self._apply_view()
                self._refresh_quick()

        def ok(states: dict):
            self.cp.power.update({k: v for k, v in states.items() if k not in self.cp.busy})
            done()

        def err(exc: Exception):
            self._on_error(exc)
            done()

        for c in chunks:
            self._jobs.submit(lambda c=c: self._svc.power_states(c), ok, err)

    def _load_icons(self, devices: list) -> None:
        """图标走后台低优先级；core 层已有磁盘缓存，之后启动只读本地文件。"""
        models = sorted({d.model for d in devices if d.model} - set(self.cp.icons))
        if not models:
            return

        def loaded(path, m):
            if path:
                self.cp.set_icon(m, QPixmap(str(path)))
                self.dev_grid.invalidate()

        def got_urls(urls: dict):
            for model, url in urls.items():
                if url:
                    self._jobs.submit(lambda m=model, u=url: self._svc.icon_file(m, u),
                                      lambda path, m=model: loaded(path, m), priority=PRIORITY_IDLE)

        self._jobs.submit(lambda: self._svc.icon_urls(models), got_urls, priority=PRIORITY_IDLE)

    def _on_error(self, exc: Exception) -> None:
        self.status.setText(str(exc))

    def _rebuild_rooms(self) -> None:
        homes = {d.home_name for d in self.all_devices}
        seen: dict[str, str] = {}
        for d in self.all_devices:
            k = f"{d.home_name}/{d.room_name}"
            seen.setdefault(k, d.room_name if len(homes) == 1 else f"{d.home_name} {d.room_name}")
        entries = [("", tr("全屋"))] + list(seen.items())
        if self._room_key not in seen:
            self._room_key = ""
        for b in self._room_group.buttons():
            self._room_group.removeButton(b)
        _clear(self._room_lay)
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
        self._apply_view()

    def _on_scenes(self, scenes: list) -> None:
        self.scenes = scenes
        self.scn_grid.set_items(scenes)

    # ---------- 排序 ----------

    def _sort_changed(self) -> None:
        store.save_settings(self.settings)
        self._apply_view()

    def _on_reordered(self, keys: list) -> None:
        """拖动排序完成：把可见子集的新顺序写回全量顺序，并切到「自定义」。"""
        s = self.settings
        base = [d.did for d in store.sort_devices(self.all_devices, self.cp.power,
                                                  s["sort"], s["desc"], s["order"])]
        s["order"] = store.reslot(base, keys)
        s["sort"] = "custom"
        store.save_settings(s)
        self.status.setText(tr("已切换为自定义排序"))
        self._apply_view()

    # ---------- 操作 ----------

    def _anim_tick(self) -> None:
        self.cp.phase += 1
        for grid in (self.dev_grid, self.scn_grid):
            for it in grid.items:
                k = grid._key_of(it)
                if k in self.cp.busy:
                    grid.update_key(k)
        if not self.cp.busy:
            self._anim.stop()

    def _set_busy(self, grid, key: str, flag: bool) -> None:
        (self.cp.busy.add if flag else self.cp.busy.discard)(key)
        grid.invalidate(key)
        if flag and not self._anim.isActive():
            self._anim.start()

    def _on_device_tap(self, index: int, pos) -> None:
        dev = self.dev_grid.items[index]
        if not dev.online:
            return
        r = self.dev_grid._card_rect(index)
        if self.cp.sizes.get(dev.did, "small") != "small":
            hit = self.cp.chip_at(dev, r.width(), r.height(), pos)
            if hit:
                self._quick_write(dev, *hit)
                return
        current = self.cp.power.get(dev.did)
        if current is not None and power_hit(pos, r.width()):
            self._toggle(dev, current)
        else:
            open_detail(self.overlay, self._svc, self._jobs, dev,
                        self.cp.icons.get(dev.model), current, self._sheet_power,
                        self.cp.sizes.get(dev.did, "small"), lambda k, did=dev.did: self._on_size(did, k))

    # ---------- 大卡片：卡片上的快捷控件 ----------

    def _on_size(self, did: str, size: str) -> None:
        """详情里改卡片大小：按设备保存，重排网格，需要时加载快捷控件。"""
        if size == "small":
            self.cp.sizes.pop(did, None)
        else:
            self.cp.sizes[did] = size
        store.save_settings(self.settings)
        self._apply_view()
        self.dev_grid.invalidate(did)

    def _load_quick(self, dev) -> None:
        """后台读一次设备规格和当前值，得到大卡片上要显示的控件。"""
        if dev.did in self._quick_req:
            return
        self._quick_req.add(dev.did)

        def job():
            qs = build_quick(self._svc.device_detail(dev.did))
            vals = self._svc.read_props(dev.did, [q.name for q in qs]) if qs else {}
            for q in qs:
                q.value = vals.get(q.name)
            return qs

        def ok(qs):
            self.cp.quick[dev.did] = qs
            self.dev_grid.invalidate(dev.did)

        def err(exc):
            self._quick_req.discard(dev.did)  # 下次视图刷新时重试
            self._on_error(exc)

        self._jobs.submit(job, ok, err)

    def _refresh_quick(self) -> None:
        for d in self.all_devices:
            qs = self.cp.quick.get(d.did)
            if not qs or not d.online or self.cp.sizes.get(d.did, "small") == "small":
                continue

            def ok(vals, did=d.did, qs=qs):
                if self._sliding == did:
                    return
                for q in qs:
                    if (did, q.name) not in self.cp.ctl_busy:
                        q.value = vals.get(q.name)
                self.dev_grid.invalidate(did)

            self._jobs.submit(lambda did=d.did, qs=qs: self._svc.read_props(did, [q.name for q in qs]), ok)

    def _slider_at(self, index: int, pos):
        dev = self.dev_grid.items[index]
        if not dev.online or self.cp.sizes.get(dev.did, "small") == "small":
            return None
        r = self.dev_grid._card_rect(index)
        hit = self.cp.slider_at(dev, r.width(), r.height(), pos)
        return None if hit is None or (dev.did, hit[0].name) in self.cp.ctl_busy else hit

    def _on_slider(self, index: int, q, ratio: float, final: bool) -> None:
        """拖卡片里的滑块：过程中实时显示，松手后才写入云端（写入期间该控件变淡）。"""
        dev = self.dev_grid.items[index]
        n = max(1, round((q.hi - q.lo) / q.step))
        val = q.lo + round(ratio * n) * q.step
        if q.ptype != "float":
            val = int(val)
        if self._sliding is None:
            self._sliding, self._slide_old = dev.did, q.value
        q.value = val
        if not final:
            self.dev_grid.update_key(dev.did)
            return
        self._sliding = None
        self._quick_write(dev, q, val, old=self._slide_old)

    def _quick_write(self, dev, q, value, old=None) -> None:
        key = (dev.did, q.name)
        if key in self.cp.ctl_busy:
            return
        old = q.value if old is None else old
        self.cp.ctl_busy.add(key)
        self.dev_grid.invalidate(dev.did)

        def done():
            self.cp.ctl_busy.discard(key)
            self.dev_grid.invalidate(dev.did)

        def ok(_r):
            q.value = value
            done()

        def err(exc):
            q.value = old
            done()
            self.status.setText(f"{dev.name}：{exc}")

        self._jobs.submit(lambda: self._svc.write_prop(dev.did, q.name, value),
                          ok, err, priority=PRIORITY_CONTROL)

    def _sheet_power(self, did: str, new_state: bool) -> None:
        """详情里的电源键写入成功后，同步卡片。"""
        self.cp.power[did] = new_state
        self.dev_grid.invalidate(did)

    def _toggle(self, dev, current: bool) -> None:
        did = dev.did
        if did in self.cp.busy:
            return
        # 等云端真正返回才更新显示；期间该卡片转圈并忽略重复点击
        self._set_busy(self.dev_grid, did, True)

        def ok(new_state):
            self.cp.power[did] = new_state
            self._set_busy(self.dev_grid, did, False)
            self.status.setText("")

        def err(exc):
            self._set_busy(self.dev_grid, did, False)
            self.status.setText(f"{dev.name}：{exc}")

        self._jobs.submit(lambda: self._svc.toggle_power(did, current),
                          ok, err, priority=PRIORITY_CONTROL)

    def _on_scene_tap(self, index: int, pos) -> None:
        sc = self.scn_grid.items[index]
        if sc.scene_id in self.cp.busy:
            return
        self._set_busy(self.scn_grid, sc.scene_id, True)

        def finish(msg):
            self._set_busy(self.scn_grid, sc.scene_id, False)
            self.status.setText(msg)

        self._jobs.submit(lambda: self._svc.run_scene(sc),
                          lambda _r: finish(tr("已执行：") + sc.name),
                          lambda exc: finish(str(exc)), priority=PRIORITY_CONTROL)

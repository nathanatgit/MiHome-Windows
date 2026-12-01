# SPDX-License-Identifier: GPL-3.0-or-later
"""Touch 离线回归：假服务驱动登录、加载、排序、开关、详情、自动化、拖动、滚动、夜间模式。"""

import os
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from tests._isolate import isolate

isolate()

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QSlider

app = QApplication([])

from app.touch import store
from app.touch.cards import power_center
from app.touch.fake import FakeService
from app.touch.sheet import Switch
from app.touch.window import PAGE_DEVICES, PAGE_LOGIN, PAGE_SCENES, TouchWindow


def pump(until, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def wait(sec):
    pump(lambda: False, sec)


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def new_window(svc, **kw):
    w = TouchWindow(svc, state_refresh_ms=0, list_refresh_ms=0, use_cache=False, **kw)
    w.resize(1000, 700)
    w.show()
    w.start()
    return w


def card_center(grid, i):
    return grid._card_rect(i).center().toPoint()


# ---- 存储层单元：排序与重排 ----
svc0 = FakeService()
power0 = {d.did: svc0.state[d.did] for d in svc0.devices}
by_online = store.sort_devices(svc0.devices, power0, "online", False, [])
check(all(d.online for d in by_online[:30]) and not by_online[-1].online is True, "在线优先：在线设备排在前面")
check(store.sort_devices(svc0.devices, power0, "online", True, [])[0].online is False, "降序：离线在前")
by_state = store.sort_devices(svc0.devices, power0, "state", False, [])
check(by_state[0].online and power0[by_state[0].did] is True, "按状态：开的在最前")
check(store.reslot(["a", "b", "c", "d"], ["c", "a"]) == ["c", "b", "a", "d"], "reslot 只重排可见子集的位置")

# ---- 登录 → 加载 ----
svc = FakeService(logged_in=False, delay=0.05)
w = new_window(svc)
check(pump(lambda: w.login_qr.pixmap() is not None and not w.login_qr.pixmap().isNull()), "显示登录二维码")
check(w.stack.currentIndex() == PAGE_LOGIN, "停在登录页")
check(pump(lambda: w.stack.currentIndex() == PAGE_DEVICES), "扫码后进入设备页")
check(pump(lambda: w.cp.power and not w._state_loading), "设备与开关状态加载完成")
check(len(w.dev_grid.items) == 40, "40 台设备")
check(all(d.online for d in w.dev_grid.items[:5]), "默认在线优先")

# ---- 房间过滤 ----
rooms = {f"{d.home_name}/{d.room_name}" for d in w.all_devices}
w._select_room(sorted(rooms)[0])
n = len(w.dev_grid.items)
check(0 < n < 40, f"房间过滤生效（{n} 台）")
w._select_room("")
check(len(w.dev_grid.items) == 40, "切回全屋")

# ---- 开关：点电源键 → 转圈 → 云端返回后才变化 ----
i = next(i for i, d in enumerate(w.dev_grid.items) if d.online and w.cp.power.get(d.did) is not None)
dev = w.dev_grid.items[i]
before = svc.state[dev.did]
c = power_center(w.dev_grid.cell_w) + w.dev_grid._card_rect(i).topLeft()
QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c.toPoint())
check(dev.did in w.cp.busy and w._anim.isActive(), "点电源键后进入忙碌态（转圈）")
check(w.cp.power[dev.did] == before, "云端返回前显示状态不变（无乐观更新）")
check(pump(lambda: dev.did not in w.cp.busy), "操作完成，忙碌态清除")
check(svc.state[dev.did] == (not before) and w.cp.power[dev.did] == (not before), "状态翻转")
check(pump(lambda: not w._anim.isActive()), "忙碌结束后动画定时器停止")

# ---- 点卡片主体：二级弹出详情 ----
i = next(i for i, d in enumerate(w.dev_grid.items) if d.online)
p = w.dev_grid._card_rect(i).topLeft().toPoint() + QPointF(30, 120).toPoint()
QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p)
check(w.overlay.isVisible(), "点卡片主体弹出详情")
check(pump(lambda: any(isinstance(x, QSlider) for x in w.overlay.findChildren(QSlider))), "详情生成了数值滑块")
pills = [x for x in w.overlay.findChildren(QPushButton) if x.objectName() == "pill"]
tiles = [x for x in w.overlay.findChildren(QPushButton) if x.objectName() == "tile"]
check(len(pills) == 5 and len(tiles) == 1, f"枚举胶囊 2 + 卡片大小 3 = {len(pills)} 个、动作瓷砖 {len(tiles)} 个")
sw = w.overlay.findChildren(Switch)[0]
sw.click()
check(not sw.isEnabled(), "写入期间开关置灰")
check("亮度" in " ".join(x.text() for x in w.overlay.findChildren(QLabel)) and "Brightness" not in " ".join(
    x.text() for x in w.overlay.findChildren(QLabel)), "中文模式下详情只显示中文")
check(pump(lambda: sw.isEnabled()) and ("on", sw.isChecked()) in svc.writes, "云端返回后恢复并写入成功")
pills[3].click()
check(pump(lambda: ("mode", 0) in svc.writes), "枚举胶囊写入")
tiles[0].click()
check(pump(lambda: ("action", "toggle") in svc.writes), "动作瓷砖执行")
from app.touch.sheet import PowerButton
hero = w.overlay.findChildren(PowerButton)
check(len(hero) == 1, "详情顶部有大电源键")
w.overlay.hide()

# ---- 弹层宽度：在最小值与最大值之间随内容自适应，不需要左右滑动 ----
from app.core.models import DeviceDetail, PropInfo

def open_with(detail):
    svc.device_detail = lambda did: detail
    w.overlay.hide()
    j = next(j for j, d in enumerate(w.dev_grid.items) if d.online)
    QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     w.dev_grid._card_rect(j).topLeft().toPoint() + QPointF(30, 120).toPoint())
    pump(lambda: False, 0.4)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(lambda: False, 0.1)

def wide(label, n_opts=6):
    enum = [{"value": k, "description": f"Option {k}", "desc_zh_cn": "名称比较长的选项" + str(k)} for k in range(n_opts)]
    props = [PropInfo(f"sw{k}", f"{label}{k}", "bool", True, True) for k in range(3)]
    props.append(PropInfo("m", "模式", "uint", True, True, value_list=enum))
    return DeviceDetail("1", "x", "m", props, [])

hbar = w.overlay.scroll.horizontalScrollBar
open_with(wide("开关", 2))
check(w.overlay.panel.width() == 520 and hbar().maximum() == 0, f"内容窄：用最小宽度 520（{w.overlay.panel.width()}）")
open_with(wide("这是一个名字比较长的指示灯开关设置项", 6))
pw = w.overlay.panel.width()
check(520 < pw <= w.overlay.max_width() and hbar().maximum() == 0, f"内容较宽：弹层自动变宽（{pw}），无需左右滑动")
open_with(wide("这是一个名字特别特别特别长的指示灯亮度渐变开关设置项目名称" * 3, 6))
check(w.overlay.panel.width() == w.overlay.max_width() and hbar().maximum() == 0,
      f"内容超宽：用满最大宽度并折行（{w.overlay.panel.width()}），无需左右滑动")
w.resize(700, 700)
pump(lambda: False, 0.2)
check(w.overlay.panel.width() <= 660 and hbar().maximum() == 0, "窗口变窄时弹层不超出窗口")
w.resize(1000, 700)
del svc.device_detail
w.overlay.hide()

# ---- 大卡片：更大的网格，卡片里直接显示控件 ----
from app.touch.cards import CARD_H, SIZES

w.overlay.hide()
g = w.dev_grid
g._set_offset(0)
dev = next(d for d in g.items if d.online)


def idx_of(did):
    return next(i for i, d in enumerate(g.items) if d.did == did)


def no_overlap():
    rects = [g._card_rect(i) for i in range(len(g.items))]
    inside = all(r.left() >= 0 and r.right() <= g.width() + 1 for r in rects)
    clash = any(a.intersects(b.adjusted(2, 2, -2, -2)) for i, a in enumerate(rects) for b in rects[i + 1:])
    return inside and not clash


check(g._card_rect(idx_of(dev.did)).width() == g.cell_w, "默认是标准卡片")
w._on_size(dev.did, "wide")
r = g._card_rect(idx_of(dev.did))
check(r.width() == 2 * g.cell_w and r.height() == CARD_H, "宽卡片占 2 列 1 行")
check(no_overlap(), "宽卡片与其它卡片不重叠，都在网格范围内")
w._on_size(dev.did, "large")
r = g._card_rect(idx_of(dev.did))
check(r.width() == 2 * g.cell_w and r.height() == 2 * CARD_H, "大卡片占 2 列 2 行")
check(no_overlap(), "大卡片与其它卡片不重叠")
check(store.load_settings()["sizes"].get(dev.did) == "large", "卡片大小已持久化")
check(pump(lambda: dev.did in w.cp.quick), "大卡片后台加载了快捷控件")
check([q.kind for q in w.cp.quick[dev.did]] == ["range", "enum"], "快捷控件：滑块 + 枚举（主电源开关不重复）")
check(len(w.cp.quick_rows(dev, r.width(), r.height())) == 2, "大卡片能放下 2 行控件")
w._on_size(dev.did, "wide")
r = g._card_rect(idx_of(dev.did))
check(len(w.cp.quick_rows(dev, r.width(), r.height())) == 1, "宽卡片只放 1 行控件")
w._on_size(dev.did, "large")
r = g._card_rect(idx_of(dev.did))
rows = w.cp.quick_rows(dev, r.width(), r.height())
top = g._card_rect(idx_of(dev.did)).topLeft().toPoint()

# 点卡片里的枚举胶囊：写入属性
q_enum, row = rows[1]
chip = next(c for c in w.cp.chips(q_enum, row) if not c[2])  # 未选中的那个
QTest.mouseClick(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                 top + chip[0].center().toPoint())
check((dev.did, q_enum.name) in w.cp.ctl_busy, "点胶囊后该控件进入等待（变淡）")
check(q_enum.value != chip[3], "云端返回前胶囊选中状态不变")
check(pump(lambda: ("mode", chip[3]) in svc.writes and not w.cp.ctl_busy), "胶囊写入完成")
check(q_enum.value == chip[3], "云端返回后选中状态更新")

# 在卡片里拖滑块：过程中不滚动，松手才写入
q_rng, row = rows[0]
track = w.cp._slider_geom(row)[1]
off0 = g._off
y = int(top.y() + track.center().y())
x1, x2 = int(top.x() + track.left() + track.width() * 0.25), int(top.x() + track.left() + track.width() * 0.75)
n_writes = len(svc.writes)
QTest.mousePress(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(x1, y).toPoint())
QTest.mouseMove(g, QPointF(x2, y - 30).toPoint())
check(g._state == "slider" and w._sliding == dev.did, "按在滑块上进入拖滑块状态")
check(len(svc.writes) == n_writes, "拖动过程中不写云端")
QTest.mouseRelease(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(x2, y - 30).toPoint())
check(pump(lambda: len(svc.writes) > n_writes and not w.cp.ctl_busy), "松手后写入一次")
name, val = svc.writes[-1]
check(name == "brightness" and 74 <= val <= 76, f"滑块值约 75（{val}）")
check(g._off == off0 and q_rng.value == val, "拖滑块没有滚动卡片，数值已更新")

# 恢复标准大小
w._on_size(dev.did, "small")
check(g._card_rect(idx_of(dev.did)).width() == g.cell_w and no_overlap(), "改回标准后恢复布局")
check(dev.did not in store.load_settings()["sizes"], "标准大小不占设置")

# ---- 自动化页 ----
w.tab_scn.click()
check(w.stack.currentIndex() == PAGE_SCENES and len(w.scn_grid.items) == 4, "自动化页显示 4 个场景")
check(w.room_scroll.isHidden() and w.btn_sort.isHidden(), "自动化页隐藏房间标签与排序")
c = power_center(w.scn_grid.cell_w) + w.scn_grid._card_rect(1).topLeft()
QTest.mouseClick(w.scn_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c.toPoint())
check("s1" in w.cp.busy, "场景执行中")
check(pump(lambda: svc.scene_runs == ["s1"] and not w.cp.busy), "场景已执行")
w.tab_dev.click()

# ---- 排序设置 ----
w.settings["sort"], w.settings["desc"] = "type", False
w._sort_changed()
check(len(w.dev_grid.items) == 40, "切换排序后设备数不变")
w.settings["sort"], w.settings["desc"] = "online", False
w._sort_changed()

# ---- 滚动：拖动 + 惯性 ----
g = w.dev_grid
check(g._max_off() > 0, "内容高于视口，可滚动")
QTest.mousePress(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(300, 500).toPoint())
for y in (460, 420, 380, 340):
    QTest.mouseMove(g, QPointF(300, y).toPoint())
    wait(0.01)
QTest.mouseRelease(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(300, 340).toPoint())
check(g._off > 100, f"拖动后内容上移（offset={g._off:.0f}）")
off1 = g._off
wait(0.3)
check(g._off >= off1, "松手后继续惯性滚动")
g._set_offset(0)

# ---- 长按拖动排序 ----
keys0 = [d.did for d in g.items]
a = card_center(g, 0)
b = card_center(g, 2)
QTest.mousePress(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
wait(0.6)
check(g._state == "drag", "长按进入拖动")
QTest.mouseMove(g, b)
wait(0.05)
QTest.mouseRelease(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)
keys1 = [d.did for d in g.items]
check(keys1[2] == keys0[0] and keys1 != keys0, "拖到第 3 张的位置后换位")
check(w.settings["sort"] == "custom" and w.settings["order"][:3] == keys1[:3], "自动切到自定义排序并记录顺序")
check(store.load_settings()["sort"] == "custom", "排序设置已持久化")

# ---- 夜间模式 ----
bg_before = w.dev_grid.bg.name()
w.btn_theme.click()
check(w.settings["dark"] and w.dev_grid.bg.name() != bg_before and w.btn_theme.text() == "日间", "切换到夜间模式")
check(store.load_settings()["dark"] is True, "夜间模式已持久化")
w.btn_theme.click()

# ---- 语言：英文 / 中文 ----
from app.touch import i18n
check(i18n.pick("Switch Status / 开关状态") == "开关状态", "中文模式只取中文")
w.btn_lang.click()
check(i18n.lang == "en" and w.btn_lang.text() == "中", "切到英文，按钮变为「中」")
check(i18n.pick("Switch Status / 开关状态") == "Switch Status", "英文模式只取英文")
check(w.tab_dev.text() == "Devices" and w.btn_refresh.text() == "Refresh", "界面文字已翻译")
check(w._room_group.buttons()[0].text() == "All", "房间标签已翻译")
i = next(i for i, d in enumerate(w.dev_grid.items) if d.online)
QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                 w.dev_grid._card_rect(i).topLeft().toPoint() + QPointF(30, 120).toPoint())
check(pump(lambda: any("Brightness" in x.text() for x in w.overlay.findChildren(QLabel))), "英文模式下打开详情")
QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
texts = " ".join(x.text() for x in w.overlay.findChildren(QLabel)) + " ".join(
    x.text() for x in w.overlay.findChildren(QPushButton))
check("Brightness" in texts and "亮度" not in texts and "Toggle" in texts and "Auto" in texts and "自动" not in texts,
      "详情只显示英文（无中文标注）")
w.overlay.hide()
check(store.load_settings()["lang"] == "en", "语言已持久化")
w.btn_lang.click()
check(i18n.lang == "zh" and w.tab_dev.text() == "设备", "切回中文")

# ---- 全屏中控 ----
w.set_fullscreen(True)
app.processEvents()
check(w.isFullScreen() and w.btn_full.text() == "退出全屏", "进入全屏")
check(not w.btn_quit.isHidden(), "全屏下显示退出按钮")
w.set_fullscreen(False)
app.processEvents()
check(not w.isFullScreen() and w.btn_quit.isHidden(), "退出全屏后隐藏退出按钮")

# ---- 缓存：新窗口不等网络即可显示上次的设备列表 ----
w.close()
app.processEvents()
slow = FakeService(delay=0.5)
w2 = TouchWindow(slow, state_refresh_ms=0, list_refresh_ms=0, use_cache=True)
w2.resize(1000, 700)
w2.show()
w2.start()
check(len(w2.dev_grid.items) == 40 and w2.stack.currentIndex() == PAGE_DEVICES, "启动即显示缓存的设备")
w2.close()
app.processEvents()
print("ALL PASS")

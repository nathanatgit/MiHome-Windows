# SPDX-License-Identifier: GPL-3.0-or-later
"""Lite 离线回归：假服务驱动登录、加载、房间过滤、开关、场景与懒定时器。"""

import os
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from tests._isolate import isolate

isolate()

from PySide6.QtWidgets import QApplication

app = QApplication([])

from app.lite.fake import FakeService
from app.lite.window import PAGE_DEVICES, PAGE_LOGIN, LiteWindow


def pump(until, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


# 1. 未登录 → 二维码页 → 扫码完成 → 进入设备页并加载
svc = FakeService(logged_in=False, delay=0.05)
w = LiteWindow(svc, state_refresh_ms=0, list_refresh_ms=0, use_cache=False)
w.show()
w.start()
check(pump(lambda: w.login_qr.pixmap() is not None and not w.login_qr.pixmap().isNull()), "显示登录二维码")
check(w.stack.currentIndex() == PAGE_LOGIN, "停在登录页")
check(pump(lambda: w.stack.currentIndex() == PAGE_DEVICES), "扫码后进入设备页")
check(pump(lambda: w.devices.power and not w._state_loading and not w._list_loading), "设备与开关状态加载完成")
check(w.devices.rowCount() == 40, "列表 40 台设备")

# 2. 房间过滤
rooms = w.devices.rooms()
check(len(rooms) == 3, "三个房间")
w._select_room(rooms[0][0])
n = w.devices.rowCount()
check(0 < n < 40, f"房间过滤生效（{n} 台）")
w._select_room("")
check(w.devices.rowCount() == 40, "切回全部")

# 3. 开关：在线且有开关的设备点击后翻转；离线设备点击无效
dev = next(d for d in svc.devices if d.online and svc.state[d.did] is not None)
before = svc.state[dev.did]
row = [i for i in range(w.devices.rowCount()) if w.devices.item_at(w.devices.index(i)).did == dev.did][0]
w._on_device_clicked(w.devices.index(row))
check(dev.did in w.devices.busy, "点击后进入忙碌态（转圈）")
check(w.devices.power[dev.did] == before, "云端返回前显示状态不变（无乐观更新）")
check(w._anim.isActive(), "动画定时器运行")
w._on_device_clicked(w.devices.index(row))
check(len([1 for _ in w._jobs._queue.queue]) <= 1, "忙碌期间重复点击被忽略")
check(pump(lambda: dev.did not in w.devices.busy), "操作完成，忙碌态清除")
check(svc.state[dev.did] == (not before) and w.devices.power[dev.did] == (not before), "状态翻转")
off = next(d for d in svc.devices if not d.online)
orow = [i for i in range(w.devices.rowCount()) if w.devices.item_at(w.devices.index(i)).did == off.did][0]
w._on_device_clicked(w.devices.index(orow))
check(off.did not in w.devices.busy, "离线设备不可点")

# 4. 场景
check(w.scenes.rowCount() == 4, "4 个场景")
w._on_scene_clicked(w.scenes.index(1))
check(pump(lambda: svc.scene_runs == ["s1"]), "场景已执行")
check(pump(lambda: not w.scenes.busy and not w._anim.isActive()), "忙碌结束后动画定时器停止")

# 5. 懒定时器：全部完成后停表
check(pump(lambda: not w._jobs._timer.isActive()), "空闲时投递定时器已停止")

# 6. 全屏中控：切换与退出按钮的两次点击确认
w.set_fullscreen(True)
app.processEvents()
check(w.isFullScreen() and w.btn_full.text() == "退出全屏", "进入全屏")
check(not w.btn_quit.isHidden(), "全屏下显示退出按钮")
w._quit_tap()
check(w.btn_quit.text() == "再点退出" and w.isVisible(), "第一次点击只进入确认态，不退出")
w._quit_disarm()
w.set_fullscreen(False)
check(not w.isFullScreen() and w.btn_quit.isHidden(), "退出全屏后隐藏退出按钮")

# 7. 缓存：新窗口不等网络即可显示上次的设备列表
w.close()
app.processEvents()
slow = FakeService(delay=0.5)
w2 = LiteWindow(slow, state_refresh_ms=0, list_refresh_ms=0, use_cache=True)
w2.show()
w2.start()
check(w2.devices.rowCount() == 40 and w2.stack.currentIndex() == PAGE_DEVICES, "启动即显示缓存的设备")
w2.close()

# 8. 关闭不崩
w.close()
app.processEvents()
print("ALL PASS")

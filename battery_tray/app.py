import ctypes
import json
import logging
import logging.handlers
import os
import sys
import threading
import time
import winreg
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QProgressBar,
                               QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget)

from . import bluetooth, ghub, logitech
from .model import Device

APP_NAME = "BatteryTray"
DATA_DIR = Path(os.environ.get("APPDATA", ".")) / APP_NAME
SETTINGS_PATH = DATA_DIR / "settings.json"
LAST_DEVICES_PATH = DATA_DIR / "last_devices.json"  # survives restarts: sleeping devices don't answer
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
DEFAULTS = {"icon_device": "auto", "show_offline": True, "low_threshold": 20, "interval": 60,
            "hidden": []}

DATA_DIR.mkdir(parents=True, exist_ok=True)
log = logging.getLogger(APP_NAME)
log.setLevel(logging.INFO)
_handler = logging.handlers.RotatingFileHandler(DATA_DIR / "battery-tray.log", maxBytes=300_000,
                                                backupCount=1, encoding="utf-8")
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_handler)

KIND_LABEL = {"mouse": "Мышь", "keyboard": "Клавиатура", "headset": "Наушники",
              "phone": "Телефон", "presenter": "Презентер", "remote": "Пульт", "device": "Устройство"}
# Segoe MDL2 Assets glyphs
KIND_GLYPH = {"mouse": "", "keyboard": "", "headset": "",
              "phone": "", "device": ""}


# ---------- settings / autostart / theme ----------

def load_settings():
    s = json.loads(json.dumps(DEFAULTS))  # deep copy: "hidden" is a list we mutate
    try:
        s.update(json.loads(SETTINGS_PATH.read_text("utf-8")))
    except Exception:
        pass
    return s


def save_settings(s):
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(s, ensure_ascii=False, indent=2), "utf-8")
    except Exception:
        pass


def _launch_cmd():
    # the real interpreter, not a venv launcher stub (those spawn a child process)
    exe = Path(getattr(sys, "_base_executable", sys.executable))
    pyw = exe.with_name("pythonw.exe")
    if pyw.exists():
        exe = pyw
    main = Path(__file__).resolve().parent.parent / "main.pyw"
    return f'"{exe}" "{main}"'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, _launch_cmd())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


def light_theme():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return False


# ---------- drawing ----------

def level_color(level, charging=False):
    # Tailwind-style palette: emerald / amber / rose, sky for charging, slate when unknown
    if level is None:
        return QColor("#64748B")
    if charging:
        return QColor("#0EA5E9")
    if level <= 10:
        return QColor("#F43F5E")
    if level <= 30:
        return QColor("#F59E0B")
    return QColor("#059669")


def render_icon(dev: Device | None) -> QIcon:
    # Rounded tile with a white number, same look as the EcoFlow widget next to it
    size = 64
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    if dev is None or dev.level is None:
        text, color = "–", level_color(None)
    else:
        text = str(dev.level)
        color = level_color(dev.level, dev.charging) if dev.connected else level_color(None)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawRoundedRect(QRect(0, 0, size, size), 14, 14)
    font = QFont("Segoe UI", 10, QFont.Bold)
    font.setPixelSize(40 if len(text) <= 2 else 30)  # same sizes as the EcoFlow widget
    path = QPainterPath()
    path.addText(0, 0, font, text)
    br = path.boundingRect()
    dy = -4 if dev is not None and dev.charging else 0
    path.translate((size - br.width()) / 2 - br.x(), (size - br.height()) / 2 - br.y() + dy)
    p.fillPath(path, QColor("white"))
    if dev is not None and dev.charging:  # white line under the number = charging
        p.setBrush(QColor("white"))
        p.drawRoundedRect(QRect(16, size - 8, size - 32, 4), 2, 2)
    p.end()
    return QIcon(pm)


def sort_devices(devs):
    return sorted(devs, key=lambda d: (not d.connected, d.level if d.level is not None else 999, d.name))


# ---------- popup ----------

class Popup(QWidget):
    WIDTH = 360

    def __init__(self, app):
        super().__init__(None, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(self.WIDTH)

    def build(self):
        if self.layout():
            QWidget().setLayout(self.layout())  # drop the old layout and its children

        light = light_theme()
        bg = "#f3f3f3" if light else "#202020"
        card = "#ffffff" if light else "#2b2b2b"
        fg = "#1a1a1a" if light else "#f0f0f0"
        sub = "#6b6b6b" if light else "#9a9a9a"
        track = "#e3e3e3" if light else "#3b3b3b"
        border = "#d0d0d0" if light else "#3f3f3f"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = QFrame()
        frame.setObjectName("frame")
        frame.setStyleSheet(f"#frame {{ background:{bg}; border:1px solid {border}; border-radius:10px; }}")
        outer.addWidget(frame)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(6)

        head = QHBoxLayout()
        title = QLabel("Заряд устройств")
        title.setStyleSheet(f"color:{fg}; font: 600 11pt 'Segoe UI';")
        upd = self.app.last_update
        busy = self.app.refreshing or not upd
        when = QLabel("обновление…" if busy else "обновлено " + time.strftime("%H:%M", time.localtime(upd)))
        when.setStyleSheet(f"color:{sub}; font: 9pt 'Segoe UI';")
        hover = "#e5e5e5" if light else "#3a3a3a"
        btn = QToolButton()
        btn.setText("")  # Segoe MDL2 "Refresh"
        btn.setToolTip("Обновить сейчас")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFixedSize(28, 28)
        btn.setEnabled(not busy)
        btn.setStyleSheet(f"QToolButton {{ color:{fg}; background:transparent; border:none; border-radius:6px;"
                          f" font: 11pt 'Segoe MDL2 Assets'; }}"
                          f"QToolButton:hover {{ background:{hover}; }}"
                          f"QToolButton:disabled {{ color:{sub}; }}")
        btn.clicked.connect(self.app.refresh_now)
        self.when_label, self.refresh_btn = when, btn
        head.addWidget(title)
        head.addStretch()
        head.addWidget(when)
        head.addSpacing(4)
        head.addWidget(btn)
        lay.addLayout(head)

        devs = self.app.visible_devices()
        if not devs:
            empty = QLabel("Нет устройств с данными о заряде")
            empty.setStyleSheet(f"color:{sub}; font: 10pt 'Segoe UI'; padding: 12px;")
            lay.addWidget(empty)

        for dev in devs:
            row = QFrame()
            row.setObjectName("row")
            row.setStyleSheet(f"#row {{ background:{card}; border-radius:8px; }}")
            h = QHBoxLayout(row)
            h.setContentsMargins(10, 8, 12, 8)
            h.setSpacing(10)

            col = level_color(dev.level, dev.charging)
            col_css = col.name() if dev.connected else sub

            glyph = QLabel(KIND_GLYPH.get(dev.kind, KIND_GLYPH["device"]))
            glyph.setStyleSheet(f"color:{fg if dev.connected else sub}; font: 16pt 'Segoe MDL2 Assets';")
            glyph.setFixedWidth(28)
            glyph.setAlignment(Qt.AlignCenter)
            h.addWidget(glyph)

            mid = QVBoxLayout()
            mid.setSpacing(2)
            name = QLabel(dev.name)
            name.setStyleSheet(f"color:{fg if dev.connected else sub}; font: 10pt 'Segoe UI';")
            info = [dev.source]
            if dev.charging:
                info.append("заряжается")
            if not dev.connected:
                if dev.key.startswith("bt:"):
                    info.append("нет связи")
                else:  # Logitech devices drop off the receiver while asleep
                    when = time.strftime("%H:%M", time.localtime(dev.seen)) if dev.seen else "?"
                    if dev.seen and time.time() - dev.seen > 20 * 3600:
                        when = time.strftime("%d.%m %H:%M", time.localtime(dev.seen))
                    info.append(f"спит, данные от {when}")
            if dev.approx:
                info.append("примерно")
            meta = QLabel(" · ".join(info))
            meta.setStyleSheet(f"color:{sub}; font: 8pt 'Segoe UI';")
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(dev.level or 0)
            bar.setTextVisible(False)
            bar.setFixedHeight(4)
            bar.setStyleSheet(f"QProgressBar {{ background:{track}; border:none; border-radius:2px; }}"
                              f"QProgressBar::chunk {{ background:{col_css}; border-radius:2px; }}")
            mid.addWidget(name)
            mid.addWidget(meta)
            mid.addSpacing(3)
            mid.addWidget(bar)
            h.addLayout(mid, 1)

            pct = QLabel("?" if dev.level is None else f"{'~' if dev.approx else ''}{dev.level}%")
            pct.setStyleSheet(f"color:{col_css}; font: 600 13pt 'Segoe UI';")
            pct.setMinimumWidth(52)
            pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            h.addWidget(pct)
            lay.addWidget(row)

        # On a rebuild of an open popup Qt shows new children only later (queued),
        # so the size hint would be 0. Show them now.
        frame.show()

    def set_busy(self):
        # Update in place: rebuilding here would delete the button that is being clicked
        if self.layout():
            self.when_label.setText("обновление…")
            self.refresh_btn.setEnabled(False)

    def show_near_tray(self, tray_geom: QRect):
        self.build()
        # A freshly built layout isn't applied yet, so height() would still be 0 on a rebuild
        self.layout().activate()
        self.resize(self.WIDTH, self.sizeHint().height())
        screen = QApplication.screenAt(tray_geom.center() if tray_geom.isValid() else QCursor.pos()) \
            or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        x = avail.right() - self.width() - 8
        y = avail.bottom() - self.height() - 8
        if tray_geom.isValid():
            x = min(max(avail.left() + 8, tray_geom.center().x() - self.width() // 2), x)
            if tray_geom.top() < avail.top() + 50:  # taskbar at the top
                y = avail.top() + 8
        self.move(QPoint(x, y))
        self.show()
        self.activateWindow()


# ---------- app ----------

class Bridge(QObject):
    updated = Signal()


class App:
    def __init__(self, qapp: QApplication):
        self.qapp = qapp
        self.settings = load_settings()
        self.devices: dict[str, Device] = self._load_last()
        self.last_update = 0.0
        self.low_notified: set[str] = set()
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.refreshing = False
        self.stopping = False

        self.bridge = Bridge()
        self.bridge.updated.connect(self.refresh_ui)

        self.popup = Popup(self)
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self._build_menu)

        self.tray = QSystemTrayIcon(render_icon(None))
        self.tray.setToolTip("Battery Tray — обновление…")
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()

        threading.Thread(target=self._worker, daemon=True).start()

    # --- data ---
    def all_devices(self):
        with self.lock:
            return sort_devices(self.devices.values())

    def visible_devices(self):
        hidden = set(self.settings["hidden"])
        with self.lock:
            devs = [d for d in self.devices.values() if d.key not in hidden]
        if not self.settings["show_offline"]:
            devs = [d for d in devs if d.connected]
        return sort_devices(devs)

    def icon_device(self):
        devs = self.visible_devices()
        sel = self.settings["icon_device"]
        if sel != "auto":
            for d in devs:
                if d.key == sel:
                    return d
        online = [d for d in devs if d.connected and d.level is not None]
        if online:
            return min(online, key=lambda d: d.level)
        return devs[0] if devs else None

    def scan(self):
        found: list[Device] = []
        for scanner in (bluetooth.scan, ghub.scan, logitech.scan):
            try:
                found.extend(scanner())
            except Exception:  # one broken source shouldn't kill the others
                log.exception("%s scan failed", scanner.__module__)
        seen, unique = set(), []  # G HUB and raw HID++ may report the same device
        for d in found:
            if d.name.lower() not in seen:
                seen.add(d.name.lower())
                unique.append(d)
        now = time.time()
        for d in unique:
            d.seen = now
        with self.lock:
            new = {d.key: d for d in unique}
            # Logitech/G HUB devices vanish when asleep: keep the last value, marked offline
            for k, old in self.devices.items():
                if k not in new and not k.startswith("bt:"):
                    old.connected = False
                    new[k] = old
            self.devices = new
            self.last_update = now
            # Windows keeps Bluetooth levels itself; remember the rest across restarts
            keep = [vars(d) for d in new.values() if not d.key.startswith("bt:")]
        try:
            LAST_DEVICES_PATH.write_text(json.dumps(keep, ensure_ascii=False, indent=1), "utf-8")
        except Exception:
            log.exception("could not save last devices")

    @staticmethod
    def _load_last():
        try:
            items = json.loads(LAST_DEVICES_PATH.read_text("utf-8"))
            devs = [Device(**{**i, "connected": False}) for i in items]
            return {d.key: d for d in devs}
        except FileNotFoundError:
            return {}
        except Exception:
            log.exception("could not read last devices")
            return {}

    def _worker(self):
        while not self.stopping:
            self.scan()
            self.refreshing = False
            self.bridge.updated.emit()
            self.wake.wait(self.settings["interval"])
            self.wake.clear()

    # --- UI (main thread) ---
    def refresh_now(self):
        self.refreshing = True
        self.popup.set_busy()
        self.wake.set()

    def refresh_ui(self):
        self.tray.setIcon(render_icon(self.icon_device()))
        parts = [f"{d.name}: {d.level}%" + ("" if d.connected else " (офлайн)")
                 for d in self.visible_devices() if d.level is not None]
        tip = "\n".join(parts) or "Нет данных о заряде"
        self.tray.setToolTip(tip if len(tip) <= 127 else tip[:124] + "...")
        if self.popup.isVisible():
            self.popup.show_near_tray(self.tray.geometry())
        self._check_low()

    def _check_low(self):
        th = self.settings["low_threshold"]
        for d in self.visible_devices():
            if d.level is None or not d.connected:
                continue
            if d.level <= th and not d.charging and d.key not in self.low_notified:
                self.low_notified.add(d.key)
                self.tray.showMessage("Низкий заряд", f"{d.name}: осталось {d.level}%",
                                      QSystemTrayIcon.Warning, 8000)
            elif d.level > th + 5 or d.charging:
                self.low_notified.discard(d.key)

    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.popup.isVisible():
                self.popup.hide()
            else:
                self.popup.show_near_tray(self.tray.geometry())

    def _build_menu(self):
        m = self.menu
        m.clear()
        m.addAction("Показать окно", lambda: self.popup.show_near_tray(self.tray.geometry()))
        m.addSeparator()
        m.addSection("Что показывать в иконке")
        group = QActionGroup(m)
        auto = QAction("Самый низкий заряд (авто)", m, checkable=True)
        auto.setChecked(self.settings["icon_device"] == "auto")
        auto.triggered.connect(lambda: self._select("auto"))
        group.addAction(auto)
        m.addAction(auto)
        for d in self.visible_devices():
            lvl = "?" if d.level is None else f"{d.level}%"
            label = f"{KIND_LABEL.get(d.kind, 'Устройство')}: {d.name} — {lvl}"
            if not d.connected:
                label += " (офлайн)"
            a = QAction(label, m, checkable=True)
            a.setChecked(self.settings["icon_device"] == d.key)
            a.triggered.connect(lambda _=False, key=d.key: self._select(key))
            group.addAction(a)
            m.addAction(a)
        m.addSeparator()
        shown = m.addMenu("Показывать устройства")
        hidden = set(self.settings["hidden"])
        for d in self.all_devices():
            a = shown.addAction(d.name, lambda _=False, key=d.key: self._toggle_hidden(key))
            a.setCheckable(True)
            a.setChecked(d.key not in hidden)
        if shown.isEmpty():
            shown.addAction("(пока нет устройств)").setEnabled(False)
        m.addAction("Обновить сейчас", self.refresh_now)
        off = m.addAction("Показывать отключённые", self._toggle_offline)
        off.setCheckable(True)
        off.setChecked(self.settings["show_offline"])
        auto_run = m.addAction("Запускать вместе с Windows", self._toggle_autostart)
        auto_run.setCheckable(True)
        auto_run.setChecked(autostart_enabled())
        m.addAction("Открыть папку с настройками и логом", lambda: os.startfile(DATA_DIR))
        m.addSeparator()
        m.addAction("Выход", self.quit)

    def _select(self, key):
        self.settings["icon_device"] = key
        save_settings(self.settings)
        self.refresh_ui()

    def _toggle_hidden(self, key):
        hidden = self.settings["hidden"]
        if key in hidden:
            hidden.remove(key)
        else:
            hidden.append(key)
            if self.settings["icon_device"] == key:
                self.settings["icon_device"] = "auto"
        save_settings(self.settings)
        self.refresh_ui()

    def _toggle_offline(self):
        self.settings["show_offline"] = not self.settings["show_offline"]
        save_settings(self.settings)
        self.refresh_ui()

    def _toggle_autostart(self):
        set_autostart(not autostart_enabled())

    def quit(self):
        self.stopping = True
        self.wake.set()
        self.tray.hide()
        self.qapp.quit()


def _single_instance():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW(None, False, "Local\\BatteryTray.SingleInstance")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def main():
    if "--enable-autostart" in sys.argv:
        set_autostart(True)
    if not _single_instance():
        return
    log.info("started")
    # pythonw has no console: send anything unexpected to the log file instead of losing it
    sys.excepthook = lambda *exc: log.error("unhandled error", exc_info=exc)
    threading.excepthook = lambda a: log.error("unhandled error in %s", a.thread,
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    qapp = QApplication(sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    qapp.setApplicationName(APP_NAME)
    app = App(qapp)  # noqa: F841 (keeps references alive)
    sys.exit(qapp.exec())

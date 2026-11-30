"""Logitech 2.4 GHz devices (Unifying / Bolt / Lightspeed receivers) via HID++ 2.0.

Talks directly to the receiver over its vendor HID collections, the same way
Solaar does. Works alongside Logi Options+ / G HUB (Windows lets several apps
open the same HID interface).
"""
import time

from .model import Device

try:
    import hid
except ImportError:  # hidapi not installed
    hid = None

LOGITECH_VID = 0x046D

F_ROOT = 0x0000
F_NAME = 0x0005
F_BATTERY_STATUS = 0x1000
F_BATTERY_VOLTAGE = 0x1001
F_UNIFIED_BATTERY = 0x1004

KINDS = {0: "keyboard", 1: "remote", 2: "keyboard", 3: "mouse", 4: "mouse", 5: "mouse",
         6: "presenter", 8: "headset"}


class _Channel:
    def __init__(self, short_path, long_path):
        self.short = hid.device()
        self.short.open_path(short_path)
        self.short.set_nonblocking(True)
        self.long = None
        if long_path:
            self.long = hid.device()
            self.long.open_path(long_path)
            self.long.set_nonblocking(True)

    def close(self):
        for h in (self.short, self.long):
            if h:
                try:
                    h.close()
                except Exception:
                    pass

    def _drain(self):
        for h in (self.short, self.long):
            if h:
                while h.read(64):
                    pass

    _swid = 0

    def request(self, idx, feat_index, fn, params=b"", timeout=0.6):
        """Send a short HID++ request; return the response params, or None on error/timeout.

        Each request gets its own software id (low nibble of byte 3) so a late reply to an
        earlier, timed-out request (or traffic from G HUB / Options+) is never mistaken for ours.
        """
        self._drain()
        _Channel._swid = _Channel._swid % 15 + 1
        fnsw = (fn << 4) | _Channel._swid
        pkt = bytes([0x10, idx, feat_index, fnsw]) + bytes(params)
        self.short.write(pkt.ljust(7, b"\0")[:7])
        end = time.time() + timeout
        while time.time() < end:
            got = False
            for h in (self.long, self.short):
                if not h:
                    continue
                r = h.read(64)
                if not r:
                    continue
                got = True
                r = bytes(r)
                if len(r) < 5 or r[1] != idx:
                    continue
                if r[2] in (0x8F, 0xFF) and r[3] == feat_index and r[4] == fnsw:
                    return None  # HID++ error
                if r[2] == feat_index and r[3] == fnsw:
                    return r[4:]
            if not got:
                time.sleep(0.005)
        return None

    def feature_index(self, idx, feature):
        r = self.request(idx, 0x00, 0, bytes([feature >> 8, feature & 0xFF]))
        if r and r[0]:
            return r[0]
        return None


def _name(ch, idx):
    fi = ch.feature_index(idx, F_NAME)
    if not fi:
        return None, None
    r = ch.request(idx, fi, 0)
    if not r:
        return None, None
    length = r[0]
    name = b""
    while len(name) < length:
        chunk = ch.request(idx, fi, 1, bytes([len(name)]))
        if not chunk:
            break
        name += chunk[: length - len(name)]
    t = ch.request(idx, fi, 2)
    kind = KINDS.get(t[0], "device") if t else "device"
    return name.decode("utf-8", "replace").strip("\0 ") or None, kind


# Li-ion discharge curve (mV -> %) used for HID++ 0x1001 voltage reports, from Solaar.
_VOLT_CURVE = [(4186, 100), (4067, 90), (3989, 80), (3922, 70), (3859, 60), (3811, 50),
               (3778, 40), (3751, 30), (3717, 20), (3671, 10), (3646, 5), (3579, 2), (3500, 0)]


def _volt_to_pct(mv):
    if mv >= _VOLT_CURVE[0][0]:
        return 100
    for (v1, p1), (v2, p2) in zip(_VOLT_CURVE, _VOLT_CURVE[1:]):
        if v2 <= mv <= v1:
            return round(p2 + (p1 - p2) * (mv - v2) / (v1 - v2))
    return 0


def _battery(ch, idx):
    """Return (level, charging, approx) or None."""
    fi = ch.feature_index(idx, F_UNIFIED_BATTERY)
    if fi:
        r = ch.request(idx, fi, 1)
        if r:
            soc, flags, status = r[0], r[1], r[2]
            charging = status in (1, 2)
            if soc:
                return soc, charging, False
            # Device only reports coarse levels (typical for AA/AAA powered devices).
            for bit, pct in ((8, 100), (4, 60), (2, 20), (1, 5)):
                if flags & bit:
                    return pct, charging, True
    fi = ch.feature_index(idx, F_BATTERY_STATUS)
    if fi:
        r = ch.request(idx, fi, 0)
        if r:
            level, status = r[0], r[2]
            # status: 0 discharging, 1 recharging, 2 almost full, 3 full, 4 slow recharge
            if status == 3 and level == 0:
                level = 100  # e.g. MX Keys on cable reports 0% + "full"
            return level, status in (1, 2, 4), False
    fi = ch.feature_index(idx, F_BATTERY_VOLTAGE)
    if fi:
        r = ch.request(idx, fi, 0)
        if r:
            mv = (r[0] << 8) | r[1]
            return _volt_to_pct(mv), bool(r[2] & 0x80), True
    return None


def _endpoints():
    """Group Logitech HID++ collections (usage page 0xFF00 usage 1=short, 2=long) by interface."""
    groups = {}
    for d in hid.enumerate(LOGITECH_VID):
        if d["usage_page"] != 0xFF00 or d["usage"] not in (1, 2):
            continue
        k = (d["product_id"], d["serial_number"], d["interface_number"])
        g = groups.setdefault(k, {"product": d["product_string"] or "", "pid": d["product_id"]})
        g["short" if d["usage"] == 1 else "long"] = d["path"]
    return [g for g in groups.values() if "short" in g]


def scan():
    if hid is None:
        return []
    devices = []
    for ep in _endpoints():
        is_receiver = "receiver" in ep["product"].lower()
        try:
            ch = _Channel(ep["short"], ep.get("long"))
        except Exception:
            continue
        try:
            for idx in (range(1, 7) if is_receiver else (0xFF,)):
                ping = ch.request(idx, 0x00, 1, b"\0\0\xAA", timeout=0.4)
                if not ping:  # slot empty, device asleep, or HID++ 1.0 only
                    continue
                name, kind = _name(ch, idx)
                bat = _battery(ch, idx)
                if not name or not bat:  # partial answer (device busy/asleep): keep last value
                    continue
                level, charging, approx = bat
                devices.append(Device(
                    key=f"lg:{ep['pid']:04x}:{idx}",
                    name=name,
                    level=max(0, min(100, level)),
                    connected=True,
                    source="Logitech 2.4 GHz",
                    kind=kind or "device",
                    charging=charging,
                    approx=approx,
                ))
        finally:
            ch.close()
    return devices


if __name__ == "__main__":
    for d in scan():
        print(d)

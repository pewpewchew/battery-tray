"""Bluetooth (classic + LE) battery levels as Windows itself sees them.

Windows stores the battery level it reads from devices (LE Battery Service 0x180F,
or the HFP hands-free AT commands for headsets) in the PnP property
DEVPKEY_Bluetooth_Battery on one of the device's nodes. We read it via SetupAPI,
so no admin rights and no extra packages are needed.
"""
import ctypes
import re
from ctypes import wintypes

from .model import Device

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)

DIGCF_PRESENT = 0x02
DIGCF_ALLCLASSES = 0x04
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s):
        s = s.strip("{}")
        a, b, c, d, e = s.split("-")
        tail = bytes.fromhex(d + e)
        return cls(int(a, 16), int(b, 16), int(c, 16), (ctypes.c_ubyte * 8)(*tail))


class DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.ULONG)]


def _key(guid, pid):
    return DEVPROPKEY(GUID.parse(guid), pid)


KEY_BATTERY = _key("104EA319-6EE2-4701-BD47-8DDBF425BBE5", 2)
KEY_CONNECTED = _key("83DA6326-97A6-4088-9453-A1923F573B29", 15)
KEY_FRIENDLY = _key("A45C254E-DF1C-4EFD-8020-67D146A850E0", 14)
KEY_DEVDESC = _key("A45C254E-DF1C-4EFD-8020-67D146A850E0", 2)
KEY_COD = _key("2BD67D8B-8BEB-48D5-87E0-6CDA3428040A", 10)  # class of device (classic)


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID),
                ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(SP_DEVINFO_DATA)]
setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                                  wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
setupapi.SetupDiGetDevicePropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                                ctypes.POINTER(DEVPROPKEY), ctypes.POINTER(wintypes.ULONG),
                                                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                                wintypes.DWORD]
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]


def _prop(hdev, info, key):
    ptype = wintypes.ULONG()
    buf = (ctypes.c_ubyte * 512)()
    need = wintypes.DWORD()
    if not setupapi.SetupDiGetDevicePropertyW(hdev, ctypes.byref(info), ctypes.byref(key),
                                              ctypes.byref(ptype), buf, ctypes.sizeof(buf),
                                              ctypes.byref(need), 0):
        return None
    t = ptype.value
    raw = bytes(buf[:need.value])
    if t == 0x12:  # DEVPROP_TYPE_STRING
        return raw.decode("utf-16-le").rstrip("\0")
    if t == 0x11:  # DEVPROP_TYPE_BOOLEAN
        return raw[0] != 0
    if t in (0x03, 0x02):  # BYTE / SBYTE
        return raw[0]
    if t == 0x07:  # UINT32
        return int.from_bytes(raw[:4], "little")
    return raw


def _nodes(enumerator):
    hdev = setupapi.SetupDiGetClassDevsW(None, enumerator, None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if not hdev or hdev == INVALID_HANDLE_VALUE:
        return
    try:
        i = 0
        while True:
            info = SP_DEVINFO_DATA()
            info.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(hdev, i, ctypes.byref(info)):
                break
            i += 1
            idbuf = ctypes.create_unicode_buffer(512)
            if not setupapi.SetupDiGetDeviceInstanceIdW(hdev, ctypes.byref(info), idbuf, 512, None):
                continue
            yield idbuf.value.upper(), (lambda key, h=hdev, inf=info: _prop(h, inf, key))
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)


_ROOT_RE = re.compile(r"^(BTHENUM|BTHLE)\\DEV_([0-9A-F]{12})\\")
_ADDR_RE = re.compile(r"(?<![0-9A-F])([0-9A-F]{12})(?![0-9A-F])")


def _kind(name, cod, services):
    n = name.lower()
    if cod:
        major = (cod >> 8) & 0x1F
        if major == 2:
            return "phone"
        if major == 4:
            return "headset"
        if major == 5:
            minor = (cod >> 6) & 0x03
            return {1: "keyboard", 2: "mouse"}.get(minor, "mouse")
    if any(w in n for w in ("iphone", "galaxy", "pixel", "phone", "redmi", "xiaomi")):
        return "phone"
    if any(w in n for w in ("airpods", "buds", "headset", "headphone", "arctis", "wh-", "wf-")):
        return "headset"
    if "keyboard" in n or " keys" in n or n.startswith("mx keys"):
        return "keyboard"
    if "1812" in services or any(w in n for w in ("mouse", "mx ", " m6", " m7", "logi m", "trackball")):
        return "mouse"
    if "110B" in services or "111E" in services:
        return "headset"
    return "device"


def scan():
    roots = {}   # addr -> dict(name, connected, cod)
    battery = {}  # addr -> level (first node that has it; LE root preferred)
    services = {}  # addr -> set of short service uuids

    for enum in ("BTHLE", "BTHENUM", "BTHLEDEVICE"):
        for inst, get in _nodes(enum):
            m = _ROOT_RE.match(inst)
            if m:
                addr = m.group(2)
                roots[addr] = {
                    "name": get(KEY_FRIENDLY) or get(KEY_DEVDESC) or addr,
                    "connected": bool(get(KEY_CONNECTED)),
                    "cod": get(KEY_COD) if inst.startswith("BTHENUM") else None,
                    "le": inst.startswith("BTHLE"),
                }
                addrs = [addr]
            else:
                addrs = _ADDR_RE.findall(inst)
                svc = re.match(r"^\w+\\\{0000([0-9A-F]{4})-", inst)
                if svc:
                    for a in addrs:
                        services.setdefault(a, set()).add(svc.group(1))
            lvl = get(KEY_BATTERY)
            if isinstance(lvl, int) and 0 <= lvl <= 100:
                for a in addrs:
                    battery.setdefault(a, lvl)

    devices = []
    for addr, r in roots.items():
        if addr not in battery:
            continue
        devices.append(Device(
            key=f"bt:{addr}",
            name=r["name"],
            level=battery[addr],
            connected=r["connected"],
            source="Bluetooth LE" if r["le"] else "Bluetooth",
            kind=_kind(r["name"], r["cod"], services.get(addr, set())),
        ))

    # Phones show up twice (classic + LE with a different address): keep the best one per name.
    best = {}
    for d in devices:
        cur = best.get(d.name)
        if cur is None or (d.connected and not cur.connected):
            best[d.name] = d
    return list(best.values())


if __name__ == "__main__":
    for d in scan():
        print(d)

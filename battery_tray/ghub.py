"""Logitech G HUB local API (ws://localhost:9010).

Newer Logitech G headsets (e.g. G522 LIGHTSPEED) don't speak plain HID++ over
a receiver, but G HUB exposes their battery state on a local websocket. Used
only if G HUB is running.
"""
import json

from .model import Device

try:
    import websocket
except ImportError:
    websocket = None

URL = "ws://127.0.0.1:9010"  # not "localhost": ::1 isn't served and the connect just times out

_KINDS = {"HEADSET": "headset", "MOUSE": "mouse", "KEYBOARD": "keyboard"}


def _call(ws, path):
    ws.send(json.dumps({"msgId": "", "verb": "GET", "path": path}))
    for _ in range(20):
        m = json.loads(ws.recv())
        if m.get("path") == path:
            return m
    return None


def scan():
    if websocket is None:
        return []
    try:
        ws = websocket.create_connection(URL, subprotocols=["json"], suppress_origin=True, timeout=2)
    except Exception:
        return []  # G HUB not running
    devices = []
    try:
        lst = _call(ws, "/devices/list")
        infos = ((lst or {}).get("payload") or {}).get("deviceInfos", [])
        for info in infos:
            if info.get("state") != "ACTIVE":
                continue
            st = _call(ws, f"/battery/{info['id']}/state")
            if not st or (st.get("result") or {}).get("code") != "SUCCESS":
                continue
            p = st.get("payload") or {}
            if "percentage" not in p:
                continue
            devices.append(Device(
                key=f"ghub:{info.get('deviceSignature') or info['id']}",
                name=info.get("displayName") or info.get("extendedDisplayName") or "Logitech G",
                level=int(p["percentage"]),
                connected=True,
                source="G HUB",
                kind=_KINDS.get(info.get("deviceType", ""), "device"),
                charging=bool(p.get("charging")),
            ))
    except Exception:
        pass
    finally:
        try:
            ws.close()
        except Exception:
            pass
    return devices


if __name__ == "__main__":
    for d in scan():
        print(d)

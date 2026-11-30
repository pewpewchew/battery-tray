from dataclasses import dataclass


@dataclass
class Device:
    key: str            # stable id, e.g. "bt:AABBCCDDEEFF"
    name: str
    level: int | None   # 0..100, None if unknown
    connected: bool
    source: str         # "Bluetooth", "Logitech", "G HUB"
    kind: str = "device"  # mouse / keyboard / headset / phone / audio / device
    charging: bool = False
    approx: bool = False  # level is a rough estimate (e.g. AA cells, coarse levels)
    seen: float = 0.0     # unix time the level was last read from the device

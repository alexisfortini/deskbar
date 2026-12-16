"""USB HID Lighting and Illumination (usage page 0x59) for verified Razer layouts.

Report layouts are validated against the device descriptor before sending data.
See USB HUTRR84, LampArray reports. All frame chunks commit together.
"""
from __future__ import annotations

import struct
import time


def feature_lengths(descriptor: bytes) -> dict[int, int]:
    size = count = report = 0
    bits = {}
    offset = 0
    while offset < len(descriptor):
        prefix = descriptor[offset]
        offset += 1
        if prefix == 0xFE:
            if offset + 2 > len(descriptor):
                raise ValueError("Truncated HID descriptor")
            offset += descriptor[offset] + 2
            continue
        length = (0, 1, 2, 4)[prefix & 3]
        value = int.from_bytes(descriptor[offset:offset+length], "little")
        offset += length
        tag = prefix & 0xFC
        if tag == 0x74:
            size = value
        elif tag == 0x94:
            count = value
        elif tag == 0x84:
            report = value
        elif tag == 0xB0:
            bits[report] = bits.get(report, 0) + size * count
        elif tag in (0xA4, 0xB4):
            raise ValueError("Unsupported HID global stack")
    return {key: (value + 7) // 8 + 1 for key, value in bits.items()}


class LampArray:
    def __init__(self, device, expected_kind: int):
        self.device = device
        self.controlled = False
        self.last_sent = 0.0
        self.last_control = 0.0
        self.control_refresh_interval = 2.0
        lengths = feature_lengths(bytes(device.get_report_descriptor()))
        if any(lengths.get(key) != size for key, size in {1: 23, 2: 3, 3: 29, 4: 51, 5: 10, 6: 2}.items()):
            raise ValueError("Unsupported LampArray report layout")
        raw = bytes(device.get_feature_report(1, 23))
        if len(raw) != 23 or raw[0] != 1:
            raise ValueError("Invalid LampArray attributes")
        _, self.count, width, height, depth, kind, interval = struct.unpack("<BHIIIII", raw)
        if kind != expected_kind or not 1 <= self.count <= 256:
            raise ValueError("LampArray belongs to a different device type")
        self.min_interval = max(1/30, interval / 1_000_000)
        control = bytes(device.get_feature_report(6, 2))
        # These Razer firmwares return cached report 1 for a read of report 6.
        # When control is write-only, release to the HID-defined autonomous state.
        self.original_control = control if len(control) == 2 and control[0] == 6 else bytes((6, 1))
        self.positions = []
        self.levels = []
        for index in range(self.count):
            self._send(struct.pack("<BH", 2, index))
            attrs = bytes(device.get_feature_report(3, 29))
            if len(attrs) != 29 or attrs[0] != 3 or struct.unpack_from("<H", attrs, 1)[0] != index:
                raise ValueError("LampArray attributes did not match the requested lamp")
            x, y = struct.unpack_from("<II", attrs, 3)
            self.positions.append((x, y))
            self.levels.append(tuple(attrs[23:27]))
        xs, ys = zip(*self.positions)
        self.positions = [((x-min(xs))/max(1, max(xs)-min(xs)), (y-min(ys))/max(1, max(ys)-min(ys))) for x, y in self.positions]

    def _send(self, report):
        if self.device.send_feature_report(report) != len(report):
            raise OSError("Incomplete LampArray report")

    def send(self, colors):
        if len(colors) != self.count:
            raise ValueError("Frame does not match lamp count")
        now = time.monotonic()
        delay = self.min_interval - (now - self.last_sent)
        if delay > 0:
            time.sleep(delay)
        if not self.controlled:
            self._send(bytes((6, 0)))
            self.controlled = True
            self.last_control = time.monotonic()
            time.sleep(self.min_interval)
        else:
            last_control = getattr(self, "last_control", None)
            refresh_interval = getattr(self, "control_refresh_interval", 2.0)
            if last_control is not None and (time.monotonic() - last_control) >= refresh_interval:
                self._send(bytes((6, 0)))
                self.last_control = time.monotonic()
        self.last_sent = time.monotonic()
        if all(color == colors[0] for color in colors):
            red, green, blue = colors[0]
            # A uniform frame can use one range report if channel levels match.
            if all(level == self.levels[0] for level in self.levels):
                levels = self.levels[0]
                self._send(struct.pack("<BBHHBBBB", 5, 1, 0, self.count-1,
                                       round(red*levels[0]/255), round(green*levels[1]/255), round(blue*levels[2]/255), levels[3]))
                return
        for start in range(0, self.count, 8):
            chunk = colors[start:start+8]
            report = bytearray(51)
            report[0:3] = bytes((4, len(chunk), int(start + len(chunk) == self.count)))
            for offset, (red, green, blue) in enumerate(chunk):
                struct.pack_into("<H", report, 3 + offset * 2, start + offset)
                levels = self.levels[start+offset]
                report[19+offset*4:23+offset*4] = bytes((round(red*levels[0]/255), round(green*levels[1]/255), round(blue*levels[2]/255), levels[3]))
            self._send(bytes(report))

    def close(self):
        try:
            if self.controlled:
                self._send(self.original_control)
        finally:
            self.device.close()
            self.controlled = False

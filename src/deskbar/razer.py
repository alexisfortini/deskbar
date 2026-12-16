"""Acknowledged, volatile lighting for native Razer USB HID devices.

Protocol references: OpenRazer's razercommon, razerchromacommon,
razerkbd_driver, and razermouse_driver. Packet construction here is
independent; no driver code is imported.
"""
from __future__ import annotations

import time


def packet(command_class: int, command: int, size: int, args, transaction=0x1F) -> bytes:
    if not 0 <= size <= 80 or len(args) > size:
        raise ValueError("Invalid Razer command size")
    data = bytearray(91)  # HID report ID 0 followed by the 90-byte vendor report.
    data[2] = transaction
    data[6:9] = bytes((size, command_class, command))
    data[9:9+len(args)] = bytes(args)
    for value in data[3:89]:
        data[89] ^= value
    return bytes(data)


class RazerTimeoutError(OSError):
    """Raised when a wireless Razer device times out (for example, while asleep)."""


class RazerBusyError(RazerTimeoutError):
    """Raised when a Razer wireless dongle is momentarily busy or out of sync."""


class _RazerDevice:
    wait_s = 0.001
    transaction = 0x1F

    def __init__(self, device):
        self.device = device
        self.last_frame = None

    def command(self, command_class, command, size, args):
        request = packet(command_class, command, size, args, transaction=self.transaction)
        reason = "No matching response"
        saw_transient = False
        for _ in range(4):
            if self.device.send_feature_report(request) != len(request):
                raise OSError("Incomplete Razer command")
            time.sleep(self.wait_s)
            response = bytes(self.device.get_feature_report(0, 91))
            if len(response) != 91 or response[0] != 0:
                reason = "Invalid Razer response length"
                saw_transient = True
                time.sleep(max(0.012, self.wait_s))
                continue
            checksum = 0
            for value in response[3:89]:
                checksum ^= value
            if checksum != response[89] or response[2:6] != request[2:6] or response[7:9] != request[7:9]:
                reason = "Razer response did not match the command"
                saw_transient = True
                time.sleep(max(0.012, self.wait_s))
                continue
            if response[1] == 2:
                return response
            if response[1] == 1:
                reason = f"Razer busy {command_class:02x}:{command:02x} (status 01)"
                saw_transient = True
                time.sleep(max(0.015, self.wait_s))
                continue
            if response[1] == 4:
                raise RazerTimeoutError(f"Razer timed out {command_class:02x}:{command:02x} (status 04)")
            if response[1] == 3:
                saw_transient = True
            reason = f"Razer rejected {command_class:02x}:{command:02x} (status {response[1]:02x})"
            time.sleep(.005)
        if saw_transient:
            raise RazerBusyError(reason)
        raise OSError(reason)


class RazerKeyboard(_RazerDevice):
    rows = 5
    columns = 16
    wait_s = 0.001

    def __init__(self, device):
        super().__init__(device)
        self.command(0, 0x84, 2, [])  # Validate firmware response before marking ready.

    def send(self, grid):
        if len(grid) != self.rows or any(len(row) != self.columns for row in grid):
            raise ValueError("Keyboard frame must be 5 by 16")
        frame = tuple(tuple(row) for row in grid)
        # Always drive every row of the 5x16 matrix so all 69 keys (including the rightmost
        # 65% column) match the requested color without single-zone firmware drift.
        for index, row in enumerate(frame):
            rgb = [channel for color in row for channel in color]
            self.command(0x0F, 0x03, 0x47, [0, 0, index, 0, self.columns - 1, *rgb])
        self.command(0x0F, 0x02, 0x0C, [0, 0, 8])
        self.last_frame = frame

    def release(self):
        # Volatile spectrum; no profile/flash storage is written.
        self.command(0x0F, 0x02, 6, [0, 5, 3])


class RazerMouse(_RazerDevice):
    """Acknowledged volatile lighting for Basilisk V3 Pro 35K (1532:00CD)."""

    led_count = 13
    wait_s = 0.008
    min_interval = 1.0 / 15.0

    def __init__(self, device, *, allow_asleep: bool = False):
        super().__init__(device)
        self._last_sent = 0.0
        self.asleep = False
        try:
            self.command(0, 0x81, 2, [])  # Validate firmware version response before marking ready.
        except RazerTimeoutError:
            if not allow_asleep:
                raise
            self.asleep = True

    def send(self, leds, *, force: bool = False):
        if len(leds) != self.led_count:
            raise ValueError("Mouse frame must have 13 LEDs")
        now = time.monotonic()
        if not force and self._last_sent and (now - self._last_sent) < self.min_interval:
            return False
        frame = tuple(tuple(c) for c in leds)
        rgb = [channel for color in frame for channel in color]
        self.command(0x0F, 0x03, 0x47, [0, 0, 0, 0, self.led_count - 1, *rgb])
        self.command(0x0F, 0x02, 0x0C, [0, 0, 8])
        self.asleep = False
        self._last_sent = time.monotonic()
        self.last_frame = frame
        return True

    def release(self):
        self.command(0x0F, 0x02, 6, [0, 0, 3])

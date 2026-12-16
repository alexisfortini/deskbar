"""Zero-dependency OpenRGB SDK TCP client (127.0.0.1:6742)."""

from __future__ import annotations

from dataclasses import dataclass
import socket
import struct
from typing import Iterable, List, Optional, Sequence, Tuple

RGBTuple = Tuple[int, int, int]

OPENRGB_HOST = "127.0.0.1"
OPENRGB_PORT = 6742

_MAGIC = b"ORGB"
_HEADER_FMT = "<4sIII"
_HEADER_SIZE = struct.calcsize(_HEADER_FMT)
_MAX_PAYLOAD_BYTES = 4 * 1024 * 1024

_PKT_CONTROLLER_COUNT = 0
_PKT_CONTROLLER_DATA = 1
_PKT_PROTOCOL_VERSION = 40
_PKT_SET_CLIENT_NAME = 50
_PKT_UPDATE_LEDS = 1050
_PKT_SET_CUSTOM_MODE = 1100

DEVICE_TYPE_MOTHERBOARD = 0
DEVICE_TYPE_KEYBOARD = 5
DEVICE_TYPE_MOUSE = 6


@dataclass(frozen=True)
class OpenRGBDevice:
    """Minimal controller metadata needed for synchronized RGB frame streaming."""

    index: int
    name: str
    vendor: str
    device_type: int
    led_count: int
    matrix_rows: int = 0
    matrix_cols: int = 0


class _PayloadReader:
    """Bounds-checked little-endian binary reader for OpenRGB packets."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def _require(self, n: int) -> None:
        if n < 0 or self._pos + n > len(self._data):
            raise ValueError("Truncated OpenRGB packet")

    def u8(self) -> int:
        self._require(1)
        val = self._data[self._pos]
        self._pos += 1
        return val

    def u16(self) -> int:
        self._require(2)
        val = struct.unpack_from("<H", self._data, self._pos)[0]
        self._pos += 2
        return val

    def u32(self) -> int:
        self._require(4)
        val = struct.unpack_from("<I", self._data, self._pos)[0]
        self._pos += 4
        return val

    def i32(self) -> int:
        self._require(4)
        val = struct.unpack_from("<i", self._data, self._pos)[0]
        self._pos += 4
        return val

    def skip(self, n: int) -> None:
        self._require(n)
        self._pos += n

    def bstring(self) -> str:
        length = self.u16()
        self._require(length)
        raw = self._data[self._pos : self._pos + length]
        self._pos += length
        return raw.rstrip(b"\x00").decode("utf-8", errors="replace")


def parse_controller_data(
    payload: bytes,
    index: int,
    protocol_version: int = 2,
) -> Optional[OpenRGBDevice]:
    """Parse an OpenRGB NET_PACKET_ID_REQUEST_CONTROLLER_DATA payload."""
    if len(payload) < 8:
        return None
    r = _PayloadReader(payload)
    try:
        _data_size = r.u32()
        device_type = r.i32()
        name = r.bstring()
        vendor = r.bstring() if protocol_version >= 1 else ""
        _description = r.bstring()
        _version = r.bstring()
        _serial = r.bstring()
        _location = r.bstring()

        num_modes = r.u16()
        _active_mode = r.i32()
        for _ in range(num_modes):
            _m_name = r.bstring()
            _m_value = r.i32()
            _m_flags = r.u32()
            _m_speed_min = r.u32()
            _m_speed_max = r.u32()
            if protocol_version >= 3:
                _m_bright_min = r.u32()
                _m_bright_max = r.u32()
            _m_colors_min = r.u32()
            _m_colors_max = r.u32()
            _m_speed = r.u32()
            if protocol_version >= 3:
                _m_bright = r.u32()
            _m_dir = r.u32()
            _m_color_mode = r.u32()
            num_mode_colors = r.u16()
            r.skip(num_mode_colors * 4)

        num_zones = r.u16()
        zone_leds = 0
        matrix_rows = 0
        matrix_cols = 0
        for _ in range(num_zones):
            _z_name = r.bstring()
            _z_type = r.i32()
            _leds_min = r.u32()
            _leds_max = r.u32()
            leds_count = r.u32()
            zone_leds += leds_count
            matrix_len = r.u16()
            if matrix_len > 0:
                if matrix_len >= 8 and matrix_rows == 0 and matrix_cols == 0:
                    start = r._pos
                    h = r.u32()
                    w = r.u32()
                    if 0 < h <= 32 and 0 < w <= 128 and 8 + h * w * 4 <= matrix_len:
                        matrix_rows, matrix_cols = h, w
                    remaining = matrix_len - (r._pos - start)
                    if remaining > 0:
                        r.skip(remaining)
                else:
                    r.skip(matrix_len)
            if protocol_version >= 4:
                num_segments = r.u16()
                for _ in range(num_segments):
                    _seg_name = r.bstring()
                    _seg_type = r.i32()
                    _seg_start = r.u32()
                    _seg_count = r.u32()
            if protocol_version >= 5:
                _z_flags = r.u32()

        led_count = r.u16() if len(payload) - r._pos >= 2 else zone_leds
        if led_count <= 0:
            led_count = zone_leds
        if led_count <= 0:
            return None
        return OpenRGBDevice(
            index=index,
            name=name,
            vendor=vendor,
            device_type=device_type,
            led_count=led_count,
            matrix_rows=matrix_rows,
            matrix_cols=matrix_cols,
        )
    except ValueError:
        return None


def _resample(colors: Sequence[RGBTuple], count: int) -> List[RGBTuple]:
    if count <= 0:
        return []
    if not colors:
        return [(0, 0, 0)] * count
    if len(colors) == count:
        return list(colors)
    if len(colors) == 1:
        return [colors[0]] * count
    n_src = len(colors)
    return [colors[(i * n_src) // count] for i in range(count)]


def _map_device_colors(
    device: OpenRGBDevice,
    fans: Sequence[RGBTuple],
    kb_grid: Sequence[Sequence[RGBTuple]],
    mouse: Sequence[RGBTuple],
) -> List[RGBTuple]:
    if device.device_type == DEVICE_TYPE_KEYBOARD and kb_grid:
        flat_kb = [cell for row in kb_grid for cell in row]
        return _resample(flat_kb, device.led_count)
    if device.device_type == DEVICE_TYPE_MOUSE and mouse:
        return _resample(mouse, device.led_count)
    return _resample(fans, device.led_count)


def _should_skip_device(
    device: OpenRGBDevice,
    *,
    skip_kb: bool,
    skip_mouse: bool,
    skip_msi: bool,
) -> bool:
    if skip_kb and device.device_type == DEVICE_TYPE_KEYBOARD:
        return True
    if skip_mouse and device.device_type == DEVICE_TYPE_MOUSE:
        return True
    if skip_msi and device.device_type == DEVICE_TYPE_MOTHERBOARD:
        vendor = device.vendor.lower()
        name = device.name.lower()
        if "msi" in vendor or "mystic" in name or "ms-7" in name or "mpg" in name or "meg" in name or "mag" in name:
            return True
    return False


class OpenRGBClient:
    """Optional localhost TCP client for OpenRGB's SDK server (port 6742)."""

    def __init__(self, host: str = OPENRGB_HOST, port: int = OPENRGB_PORT) -> None:
        self.host = host
        self.port = port
        self._sock: Optional[socket.socket] = None
        self.devices: List[OpenRGBDevice] = []
        self.protocol_version = 2

    @property
    def connected(self) -> bool:
        return self._sock is not None and bool(self.devices)

    def _recv_exact(self, sock: socket.socket, n: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < n:
            part = sock.recv(n - len(chunks))
            if not part:
                raise ConnectionError("OpenRGB server closed connection")
            chunks.extend(part)
        return bytes(chunks)

    def _send_packet(self, sock: socket.socket, dev_idx: int, pkt_id: int, payload: bytes = b"") -> None:
        header = struct.pack(_HEADER_FMT, _MAGIC, dev_idx, pkt_id, len(payload))
        sock.sendall(header + payload)

    def _recv_packet(self, sock: socket.socket) -> tuple[int, int, bytes]:
        header = self._recv_exact(sock, _HEADER_SIZE)
        magic, dev_idx, pkt_id, length = struct.unpack(_HEADER_FMT, header)
        if magic != _MAGIC or length > _MAX_PAYLOAD_BYTES:
            raise ValueError("Invalid OpenRGB packet header")
        payload = self._recv_exact(sock, length) if length else b""
        return dev_idx, pkt_id, payload

    def connect(self, timeout: float = 0.05) -> bool:
        """Connect to OpenRGB on localhost; returns False immediately if not listening."""
        self.close()
        sock: Optional[socket.socket] = None
        try:
            sock = socket.create_connection((self.host, self.port), timeout=timeout)
            sock.settimeout(0.25)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

            # Negotiate protocol v2 (universal across OpenRGB 0.7+).
            proto = 2
            try:
                self._send_packet(sock, 0, _PKT_PROTOCOL_VERSION, struct.pack("<I", 2))
                _, resp_id, resp_payload = self._recv_packet(sock)
                if resp_id == _PKT_PROTOCOL_VERSION and len(resp_payload) >= 4:
                    proto = max(0, min(2, struct.unpack_from("<I", resp_payload, 0)[0]))
            except (OSError, ValueError, ConnectionError):
                proto = 0
            self.protocol_version = proto

            self._send_packet(sock, 0, _PKT_SET_CLIENT_NAME, b"Deskbar\x00")
            self._send_packet(sock, 0, _PKT_CONTROLLER_COUNT)
            _, count_id, count_payload = self._recv_packet(sock)
            if count_id != _PKT_CONTROLLER_COUNT or len(count_payload) < 4:
                sock.close()
                return False
            count = struct.unpack_from("<I", count_payload, 0)[0]
            if count <= 0 or count > 128:
                sock.close()
                return False

            devices: List[OpenRGBDevice] = []
            req_payload = struct.pack("<I", self.protocol_version)
            for idx in range(count):
                self._send_packet(sock, idx, _PKT_CONTROLLER_DATA, req_payload)
                _, data_id, data_payload = self._recv_packet(sock)
                if data_id != _PKT_CONTROLLER_DATA:
                    continue
                dev = parse_controller_data(data_payload, idx, self.protocol_version)
                if dev is not None:
                    devices.append(dev)

            if not devices:
                sock.close()
                return False

            for dev in devices:
                self._send_packet(sock, dev.index, _PKT_SET_CUSTOM_MODE)

            self._sock = sock
            self.devices = devices
            return True
        except (OSError, ValueError, ConnectionError):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self._sock = None
            self.devices = []
            return False

    def send_frame(
        self,
        fans: Sequence[RGBTuple],
        kb_grid: Sequence[Sequence[RGBTuple]],
        mouse: Sequence[RGBTuple],
        *,
        skip_kb: bool = False,
        skip_mouse: bool = False,
        skip_msi: bool = False,
    ) -> bool:
        """Stream one synchronized RGB frame to non-overlapping OpenRGB devices."""
        sock = self._sock
        if sock is None or not self.devices:
            return False
        sent_any = False
        try:
            for dev in self.devices:
                if _should_skip_device(dev, skip_kb=skip_kb, skip_mouse=skip_mouse, skip_msi=skip_msi):
                    continue
                colors = _map_device_colors(dev, fans, kb_grid, mouse)
                total_size = 4 + 2 + 4 * len(colors)
                body = bytearray(total_size)
                struct.pack_into("<IH", body, 0, total_size, len(colors))
                off = 6
                for r, g, b in colors:
                    body[off] = r & 0xFF
                    body[off + 1] = g & 0xFF
                    body[off + 2] = b & 0xFF
                    body[off + 3] = 0
                    off += 4
                self._send_packet(sock, dev.index, _PKT_UPDATE_LEDS, bytes(body))
                sent_any = True
            return sent_any
        except (OSError, ConnectionError):
            self.close()
            return False

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        self.devices = []
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

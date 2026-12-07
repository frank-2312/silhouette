"""二维码渲染（终端 + PNG）。

让扫码登录能在同一块终端里出码（不依赖 WebUI、也不引 Pillow）。
PNG 自己拼：8-bit 灰度 + zlib + CRC，不引 Pillow。
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import qrcode
import qrcode.constants


def build_qr(data: str, *, border: int = 2) -> qrcode.QRCode:
    qr = qrcode.QRCode(border=border, error_correction=qrcode.constants.ERROR_CORRECT_L)
    qr.add_data(data)
    qr.make(fit=True)
    return qr


def render_terminal(qr: qrcode.QRCode) -> str:
    """用半块字符把二维码压进终端。

    两个像素并成一行：▀ / ▄ / █ / 空格。深色终端直接能扫；
    浅色终端看起来是反的，那就用同时存下来的 PNG。
    """
    matrix = [list(row) for row in qr.get_matrix()]
    if len(matrix) % 2:
        matrix.append([False] * len(matrix[0]))

    lines: list[str] = []
    for row in range(0, len(matrix), 2):
        chars: list[str] = []
        for col in range(len(matrix[0])):
            top_white = not matrix[row][col]
            bottom_white = not matrix[row + 1][col]
            if top_white and bottom_white:
                chars.append("█")
            elif top_white:
                chars.append("▀")
            elif bottom_white:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars).rstrip())
    return "\n".join(lines)


def to_png_bytes(qr: qrcode.QRCode, *, scale: int = 6) -> bytes:
    matrix = qr.get_matrix()
    size = len(matrix) * scale
    raw = bytearray()
    for row in matrix:
        line = bytearray()
        for cell in row:
            line.extend(b"\x00" if cell else b"\xff")
        scaled = bytes(line) * scale
        for _ in range(scale):
            raw.append(0)  # filter type: None
            raw.extend(scaled)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def save_png(qr: qrcode.QRCode, path: Path, *, scale: int = 6) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(to_png_bytes(qr, scale=scale))
    return path

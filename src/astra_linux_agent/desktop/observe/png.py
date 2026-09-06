"""A tiny pure-Python PNG decoder — enough to compare two screenshots.

Handles 8-bit RGB/RGBA/greyscale, non-interlaced images (what ``grim``
emits).  We only need it to answer "did the screen change?", so it favours
simplicity over speed; call it on small (``-s 0.1``) captures.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PngImage:
    width: int
    height: int
    channels: int
    pixels: bytes  # row-major, no filter bytes


def decode_png(data: bytes) -> PngImage:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos = 8
    width = height = 0
    bit_depth = color_type = interlace = 0
    idat = bytearray()
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or interlace != 0:
        raise ValueError(f"unsupported PNG (depth={bit_depth}, interlace={interlace})")
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        raise ValueError(f"unsupported colour type {color_type}")
    raw = zlib.decompress(bytes(idat))
    stride = width * channels
    out = bytearray(height * stride)
    prev = bytearray(stride)
    src = 0
    for row in range(height):
        f = raw[src]
        src += 1
        cur = bytearray(raw[src : src + stride])
        src += stride
        if f == 1:
            for i in range(channels, stride):
                cur[i] = (cur[i] + cur[i - channels]) & 0xFF
        elif f == 2:
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif f == 3:
            for i in range(stride):
                left = cur[i - channels] if i >= channels else 0
                cur[i] = (cur[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = cur[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (cur[i] + pred) & 0xFF
        elif f != 0:
            raise ValueError(f"bad PNG filter {f}")
        out[row * stride : (row + 1) * stride] = cur
        prev = cur
    return PngImage(width, height, channels, bytes(out))


def frame_difference(a: PngImage, b: PngImage) -> float:
    """Mean absolute per-channel difference in [0, 1]; 1.0 if shapes differ."""
    if (a.width, a.height, a.channels) != (b.width, b.height, b.channels) or not a.pixels:
        return 1.0
    total = 0
    pa, pb = a.pixels, b.pixels
    for i in range(0, len(pa)):
        total += abs(pa[i] - pb[i])
    return total / (len(pa) * 255.0)

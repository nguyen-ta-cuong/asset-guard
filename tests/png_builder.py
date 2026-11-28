"""Build small PNG files in memory for tests (never used by the package)."""

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

Pixel = tuple[int, int, int, int]
Image = list[list[Pixel]]

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CLEAR: Pixel = (0, 0, 0, 0)
BLACK: Pixel = (0, 0, 0, 255)
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


@dataclass(frozen=True)
class Encoding:
    """How to write the pixels: the same pixels can be stored in many different ways."""

    color_type: int = 6
    bit_depth: int = 8
    filters: Sequence[int] = (0,)  # filter type per row, cycled
    level: int = 6
    extra_chunks: Sequence[bytes] = ()  # written between IHDR and the image data
    transparent: Pixel | None = None  # tRNS colour key for colour types 0 and 2
    interlace: int = 0  # only sets the header flag
    idat_size: int = 0  # split the compressed data into IDAT chunks of this size


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def make_png(pixels: Image, encoding: Encoding | None = None) -> bytes:
    enc = encoding or Encoding()
    height, width = len(pixels), len(pixels[0])
    header = struct.pack(
        ">IIBBBBB", width, height, enc.bit_depth, enc.color_type, 0, 0, enc.interlace
    )
    parts = [SIGNATURE, chunk(b"IHDR", header), *enc.extra_chunks]
    if enc.color_type == 3:
        colors = list(dict.fromkeys(pixel for row in pixels for pixel in row))
        parts.append(chunk(b"PLTE", b"".join(bytes(color[:3]) for color in colors)))
        if any(color[3] != 255 for color in colors):
            parts.append(chunk(b"tRNS", bytes(color[3] for color in colors)))
        lines = [_pack([colors.index(pixel) for pixel in row], enc.bit_depth) for row in pixels]
    else:
        if enc.transparent is not None:
            key = [
                sample * 257 if enc.bit_depth == 16 else sample >> (8 - min(enc.bit_depth, 8))
                for sample in enc.transparent[: _CHANNELS[enc.color_type]]
            ]
            parts.append(chunk(b"tRNS", b"".join(struct.pack(">H", sample) for sample in key)))
        lines = [_samples(row, enc.color_type, enc.bit_depth) for row in pixels]
    step = max(1, _CHANNELS[enc.color_type] * enc.bit_depth // 8)
    raw = bytearray()
    previous = bytes(len(lines[0]))
    for index, line in enumerate(lines):
        filter_type = enc.filters[index % len(enc.filters)]
        raw.append(filter_type)
        raw += _filter(filter_type, line, previous, step)
        previous = line
    compressed = zlib.compress(bytes(raw), enc.level)
    size = enc.idat_size or len(compressed)
    parts += [
        chunk(b"IDAT", compressed[start : start + size])
        for start in range(0, len(compressed), size)
    ]
    parts.append(chunk(b"IEND", b""))
    return b"".join(parts)


def _samples(row: list[Pixel], color_type: int, bit_depth: int) -> bytes:
    picks = {0: (0,), 2: (0, 1, 2), 4: (0, 3), 6: (0, 1, 2, 3)}[color_type]
    values = [pixel[pick] for pixel in row for pick in picks]
    if bit_depth == 16:
        return b"".join(struct.pack(">H", value * 257) for value in values)
    return _pack([value >> (8 - bit_depth) for value in values], bit_depth)


def _pack(values: list[int], bit_depth: int) -> bytes:
    if bit_depth == 8:
        return bytes(values)
    per_byte = 8 // bit_depth
    padded = values + [0] * (-len(values) % per_byte)
    out = bytearray()
    for start in range(0, len(padded), per_byte):
        byte = 0
        for value in padded[start : start + per_byte]:
            byte = byte << bit_depth | value
        out.append(byte)
    return bytes(out)


def _filter(filter_type: int, line: bytes, previous: bytes, step: int) -> bytes:
    out = bytearray()
    for index, value in enumerate(line):
        left = line[index - step] if index >= step else 0
        up = previous[index]
        up_left = previous[index - step] if index >= step else 0
        out.append((value - _predict(filter_type, left, up, up_left)) & 255)
    return bytes(out)


def _predict(filter_type: int, left: int, up: int, up_left: int) -> int:
    if filter_type == 4:
        estimate = left + up - up_left
        return min((left, up, up_left), key=lambda option: abs(estimate - option))
    return (0, left, up, (left + up) // 2)[filter_type]


def solid(width: int, height: int, color: Pixel) -> Image:
    return [[color] * width for _ in range(height)]


def disc(size: int, color: Pixel = BLACK) -> Image:
    """A hard-edged filled circle (radius 0.4 x size) on a transparent square."""
    limit = (4 * size // 5) ** 2
    return [
        [
            color if (2 * x + 1 - size) ** 2 + (2 * y + 1 - size) ** 2 <= limit else CLEAR
            for x in range(size)
        ]
        for y in range(size)
    ]


def ring(size: int, color: Pixel = BLACK) -> Image:
    """The same circle with a transparent hole (radius 0.25 x size)."""
    hole = (size // 2) ** 2
    return [
        [
            CLEAR if (2 * x + 1 - size) ** 2 + (2 * y + 1 - size) ** 2 < hole else pixel
            for x, pixel in enumerate(row)
        ]
        for y, row in enumerate(disc(size, color))
    ]


def bars(size: int, color: Pixel = BLACK) -> Image:
    """Two horizontal bars with a side margin."""
    margin = size // 8
    return [
        [
            color if (y * 5 // size) % 2 and margin <= x < size - margin else CLEAR
            for x in range(size)
        ]
        for y in range(size)
    ]


def gradient(width: int, height: int) -> Image:
    """An opaque two-axis colour gradient."""
    return [
        [(x * 255 // (width - 1), y * 255 // (height - 1), 128, 255) for x in range(width)]
        for y in range(height)
    ]


def upscale(pixels: Image, factor: int) -> Image:
    """Repeat every pixel `factor` times in both directions (an exact rescale)."""
    return [
        [pixel for pixel in row for _ in range(factor)] for row in pixels for _ in range(factor)
    ]

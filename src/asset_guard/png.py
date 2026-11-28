"""Decode PNG files with the standard library only (zlib + struct), for similarity checks.

Supports every colour type and bit depth, palettes, and tRNS transparency. Interlaced
(Adam7) files, oversized images, and anything malformed decode to `None`.
"""

import struct
import zlib
from collections.abc import Callable, Iterator
from itertools import accumulate
from pathlib import Path
from typing import NamedTuple

# Limits checked from the header alone, before anything is inflated:
MAX_RAW_BYTES = 16 * 1024 * 1024  # inflated scanline bytes (packed samples + filter bytes)
MAX_PIXELS = MAX_RAW_BYTES // 4  # width * height: 16 MiB as 8-bit RGBA, about 4.2 megapixels
MAX_FILE_BYTES = 2 * MAX_RAW_BYTES
MAX_SIDE = 16384

_IHDR_PREFIX = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
_HEADER_SIZE = 33
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_BIT_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_GRAY, _RGB, _PALETTE, _GRAY_ALPHA = 0, 2, 3, 4
_FILTER_SUB, _FILTER_UP, _FILTER_AVERAGE, _FILTER_PAETH = 1, 2, 3, 4
_BYTE_BITS = 8
_DEEP_BITS = 16
_PALETTE_MAX_BYTES = 768
_CHECKED_CHUNKS = frozenset({b"IHDR", b"PLTE", b"tRNS", b"IDAT"})
_MATCH_TO_ALPHA = bytes([255, 0]) + bytes([255]) * 254
_AND_255 = (255).__and__

# One decoded row: red, green, blue, alpha as 8-bit planes; alpha is None when opaque.
# Use `PngImage.gray`, never object identity, to tell that the three colour planes are equal:
# `bytes.translate` returns its input object when a palette maps a row onto itself.
Planes = tuple[bytes, bytes, bytes, bytes | None]
PlaneReader = Callable[[bytes], Planes]


class PngHeader(NamedTuple):
    width: int
    height: int
    bit_depth: int
    color_type: int
    interlaced: bool

    @property
    def row_bytes(self) -> int:
        return (self.width * _CHANNELS[self.color_type] * self.bit_depth + 7) // _BYTE_BITS

    @property
    def raw_size(self) -> int:
        return self.height * (self.row_bytes + 1)


class PngImage(NamedTuple):
    width: int
    height: int
    rows: list[Planes]
    gray: bool = False  # colour types 0 and 4: red, green, and blue hold the same values


class _InvalidPngError(ValueError):
    pass


def parse_header(data: bytes) -> PngHeader | None:
    """Read the signature and IHDR from the first 33 bytes; `None` if it is not a valid PNG."""
    if len(data) < _HEADER_SIZE or not data.startswith(_IHDR_PREFIX):
        return None
    width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(
        ">IIBBBBB", data[16:29]
    )
    if (
        width == 0
        or height == 0
        or compression
        or filtering
        or interlace > 1
        or bit_depth not in _BIT_DEPTHS.get(color_type, ())
    ):
        return None
    return PngHeader(width, height, bit_depth, color_type, interlaced=bool(interlace))


def read_header(path: Path) -> PngHeader | None:
    """Read only the header of a file (cheap); `OSError` propagates."""
    with path.open("rb") as handle:
        return parse_header(handle.read(_HEADER_SIZE))


def is_decodable(header: PngHeader, *, max_raw_bytes: int = MAX_RAW_BYTES) -> bool:
    """Tell from the header alone whether `decode` would attempt this image.

    Both caps matter: packed 1-bit rows are tiny, but every pixel becomes four bytes of
    planes, so scanline bytes alone do not bound memory or time.
    """
    return (
        not header.interlaced
        and header.width <= MAX_SIDE
        and header.height <= MAX_SIDE
        and header.width * header.height <= MAX_PIXELS
        and header.raw_size <= max_raw_bytes
    )


def decode(data: bytes, *, max_raw_bytes: int = MAX_RAW_BYTES) -> PngImage | None:
    """Decode a whole PNG file; `None` for unsupported, oversized, or malformed data."""
    header = parse_header(data)
    if header is None or not is_decodable(header, max_raw_bytes=max_raw_bytes):
        return None
    try:
        rows = _decode_rows(data, header)
    except (_InvalidPngError, zlib.error):
        return None
    gray = header.color_type in {_GRAY, _GRAY_ALPHA}
    return PngImage(header.width, header.height, rows, gray=gray)


def load(path: Path, *, max_raw_bytes: int = MAX_RAW_BYTES) -> PngImage | None:
    """Decode a PNG file from disk; `OSError` propagates, bad content returns `None`."""
    if path.stat().st_size > MAX_FILE_BYTES:
        return None
    return decode(path.read_bytes(), max_raw_bytes=max_raw_bytes)


def _decode_rows(data: bytes, header: PngHeader) -> list[Planes]:
    palette = transparency = None
    compressed: list[bytes] = []
    for kind, body in _iter_chunks(data):
        if kind == b"IDAT":
            compressed.append(body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            transparency = body
    # One byte over the expected size is enough to tell "too much data" apart, and reaching
    # the end of the stream is what verifies its checksum; the cap still stops zip bombs.
    inflater = zlib.decompressobj()
    raw = inflater.decompress(b"".join(compressed), header.raw_size + 1)
    if len(raw) != header.raw_size or not inflater.eof:
        raise _InvalidPngError
    read = _plane_reader(header, palette, transparency)
    return [read(line) for line in _unfilter(raw, header)]


def _iter_chunks(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    position = 8
    while position + 12 <= len(data):
        end = position + 8 + int.from_bytes(data[position : position + 4], "big")
        if end + 4 > len(data):
            raise _InvalidPngError
        kind = data[position + 4 : position + 8]
        if kind == b"IEND":
            return
        if kind in _CHECKED_CHUNKS and zlib.crc32(data[position + 4 : end]) != int.from_bytes(
            data[end : end + 4], "big"
        ):
            raise _InvalidPngError
        yield kind, data[position + 8 : end]
        position = end + 4


def _unfilter(raw: bytes, header: PngHeader) -> Iterator[bytes]:
    row_bytes = header.row_bytes
    step = max(1, _CHANNELS[header.color_type] * header.bit_depth // _BYTE_BITS)
    low_bits = int.from_bytes(b"\x7f" * row_bytes, "little")
    high_bits = int.from_bytes(b"\x80" * row_bytes, "little")
    previous = bytes(row_bytes)
    for start in range(0, len(raw), row_bytes + 1):
        filter_type = raw[start]
        line = raw[start + 1 : start + 1 + row_bytes]
        if filter_type == _FILTER_SUB:
            line = _sub(line, step)
        elif filter_type == _FILTER_UP:
            line = _up(line, previous, low_bits, high_bits)
        elif filter_type == _FILTER_AVERAGE:
            line = _by_lane(_average_lane, line, previous, step)
        elif filter_type == _FILTER_PAETH:
            line = _by_lane(_paeth_lane, line, previous, step)
        elif filter_type:
            raise _InvalidPngError
        yield line
        previous = line


def _sub(line: bytes, step: int) -> bytes:
    out = bytearray(len(line))
    for lane in range(step):
        out[lane::step] = bytes(map(_AND_255, accumulate(line[lane::step])))
    return bytes(out)


def _up(line: bytes, previous: bytes, low_bits: int, high_bits: int) -> bytes:
    # Byte-wise (a + b) mod 256 over the whole row: add the low 7 bits, then fix each top bit.
    current = int.from_bytes(line, "little")
    above = int.from_bytes(previous, "little")
    total = ((current & low_bits) + (above & low_bits)) ^ ((current ^ above) & high_bits)
    return total.to_bytes(len(line), "little")


def _by_lane(
    lane_filter: Callable[[bytes, bytes], bytes], line: bytes, previous: bytes, step: int
) -> bytes:
    out = bytearray(len(line))
    for lane in range(step):
        out[lane::step] = lane_filter(line[lane::step], previous[lane::step])
    return bytes(out)


def _average_lane(line: bytes, above: bytes) -> bytes:
    out: list[int] = []
    left = 0
    for value, up in zip(line, above, strict=True):
        left = (value + ((left + up) >> 1)) & 255
        out.append(left)
    return bytes(out)


def _paeth_lane(line: bytes, above: bytes) -> bytes:
    # Hot loop (about 120 ns per byte): keep it free of function calls.
    out: list[int] = []
    left = up_left = 0
    for value, up in zip(line, above, strict=True):
        to_left = up - up_left
        to_up = left - up_left
        to_up_left = to_left + to_up
        if to_left < 0:
            to_left = -to_left
        if to_up < 0:
            to_up = -to_up
        if to_up_left < 0:
            to_up_left = -to_up_left
        if to_left <= to_up and to_left <= to_up_left:
            left = (value + left) & 255
        elif to_up <= to_up_left:
            left = (value + up) & 255
        else:
            left = (value + up_left) & 255
        out.append(left)
        up_left = up
    return bytes(out)


def _plane_reader(
    header: PngHeader, palette: bytes | None, transparency: bytes | None
) -> PlaneReader:
    if header.color_type == _PALETTE:
        return _palette_reader(header, palette, transparency)
    if header.color_type == _GRAY:
        return _gray_reader(header, transparency)
    width = header.width
    wide = header.bit_depth // _BYTE_BITS
    step = _CHANNELS[header.color_type] * wide
    if header.color_type == _GRAY_ALPHA:

        def read_gray_alpha(line: bytes) -> Planes:
            gray = line[0::step]
            return gray, gray, gray, line[wide::step]

        return read_gray_alpha
    key = _color_key(header, transparency) if header.color_type == _RGB else None
    has_alpha = header.color_type != _RGB

    def read_color(line: bytes) -> Planes:
        alpha: bytes | None = None
        if has_alpha:
            alpha = line[3 * wide :: step]
        elif key:
            alpha = _key_alpha(line, key, width)
        return line[0::step], line[wide::step], line[2 * wide :: step], alpha

    return read_color


def _gray_reader(header: PngHeader, transparency: bytes | None) -> PlaneReader:
    key = _color_key(header, transparency)
    width = header.width
    if header.bit_depth < _BYTE_BITS:
        unpack = _unpacker(header.bit_depth, width)
        top = (1 << header.bit_depth) - 1
        scale = bytes(value * 255 // top if value <= top else 0 for value in range(256))

        def read_packed(line: bytes) -> Planes:
            samples = unpack(line)
            gray = samples.translate(scale)
            return gray, gray, gray, _key_alpha(samples, key, width) if key else None

        return read_packed
    wide = header.bit_depth // _BYTE_BITS

    def read_gray(line: bytes) -> Planes:
        gray = line[0::wide]
        return gray, gray, gray, _key_alpha(line, key, width) if key else None

    return read_gray


def _palette_reader(
    header: PngHeader, palette: bytes | None, transparency: bytes | None
) -> PlaneReader:
    if not palette or len(palette) % 3 or len(palette) > _PALETTE_MAX_BYTES:
        raise _InvalidPngError
    padding = bytes(256 - len(palette) // 3)
    red, green, blue = (palette[channel::3] + padding for channel in range(3))
    # tRNS entries beyond the palette describe no colour: those indices stay opaque.
    alpha = transparency[: len(palette) // 3].ljust(256, b"\xff") if transparency else None
    unpack = _unpacker(header.bit_depth, header.width) if header.bit_depth < _BYTE_BITS else None

    def read_palette(line: bytes) -> Planes:
        index = unpack(line) if unpack else line
        return (
            index.translate(red),
            index.translate(green),
            index.translate(blue),
            index.translate(alpha) if alpha else None,
        )

    return read_palette


def _unpacker(bit_depth: int, width: int) -> Callable[[bytes], bytes]:
    # One 256-byte table per sample slot of a packed byte, most significant slot first.
    top = (1 << bit_depth) - 1
    tables = [
        bytes((byte >> shift) & top for byte in range(256))
        for shift in range(_BYTE_BITS - bit_depth, -1, -bit_depth)
    ]

    def unpack(line: bytes) -> bytes:
        out = bytearray(len(line) * len(tables))
        for slot, table in enumerate(tables):
            out[slot :: len(tables)] = line.translate(table)
        return bytes(out[:width])

    return unpack


def _color_key(header: PngHeader, transparency: bytes | None) -> list[bytes] | None:
    # tRNS for grey/RGB names one fully transparent colour: one match table per pixel byte.
    if transparency is None:
        return None
    gray = header.color_type == _GRAY
    needed = 2 if gray else 6
    if len(transparency) < needed:
        raise _InvalidPngError
    if header.bit_depth == _DEEP_BITS:
        values = transparency[:needed]
    else:
        samples = struct.unpack(f">{needed // 2}H", transparency[:needed])
        if any(sample >> header.bit_depth for sample in samples):
            return None  # a sample wider than the bit depth can match no pixel
        values = bytes(samples)
    tables = []
    for value in values:
        table = bytearray(256)
        table[value] = 1
        tables.append(bytes(table))
    return tables


def _key_alpha(pixels: bytes, key: list[bytes], width: int) -> bytes:
    step = len(key)
    matches = -1
    for lane, table in enumerate(key):
        matches &= int.from_bytes(pixels[lane::step].translate(table), "big")
    return matches.to_bytes(width, "big").translate(_MATCH_TO_ALPHA)

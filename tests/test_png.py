import struct
import zlib

import pytest

from asset_guard import png
from tests.png_builder import (
    SIGNATURE,
    Encoding,
    Image,
    chunk,
    disc,
    gradient,
    make_png,
)

_HEADER_FIELDS = {
    "width": 4,
    "height": 3,
    "bit_depth": 8,
    "color_type": 6,
    "compression": 0,
    "filtering": 0,
    "interlace": 0,
}
_IEND = chunk(b"IEND", b"")


def _header(**changes: int) -> bytes:
    """Signature plus an IHDR chunk (correct CRC) built from the default fields."""
    fields = {**_HEADER_FIELDS, **changes}
    return SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", *fields.values()))


def _pixels(image: png.PngImage | None) -> Image:
    assert image is not None
    rows: Image = []
    for red, green, blue, alpha in image.rows:
        alpha_row = alpha if alpha is not None else bytes([255]) * image.width
        rows.append(list(zip(red, green, blue, alpha_row, strict=True)))
    return rows


def _pattern(color_type: int, bit_depth: int, width: int = 13, height: int = 11) -> Image:
    """Varied pixels that the given format can store exactly (odd sizes pad packed rows)."""
    if color_type == 3:
        count = min(256, 1 << bit_depth)
        palette = [
            ((i * 37) % 256, (i * 91) % 256, (i * 53) % 256, 255 - (i * 29) % 256)
            for i in range(count)
        ]
        return [[palette[(x * 3 + y * 5) % count] for x in range(width)] for y in range(height)]
    levels = 1 << min(bit_depth, 8)
    step = 255 // (levels - 1)

    def value(seed: int) -> int:
        return (seed % levels) * step

    rows: Image = []
    for y in range(height):
        row = []
        for x in range(width):
            alpha = value(x * 5 + y * 7) if color_type in {4, 6} else 255
            if color_type in {0, 4}:
                gray = value(x * 7 + y * 3)
                row.append((gray, gray, gray, alpha))
            else:
                row.append((value(x * 7 + y), value(x * 3 + y * 5), value(x + y * 11), alpha))
        rows.append(row)
    return rows


def _idat_offset(data: bytes) -> int:
    return data.index(b"IDAT") + 4  # first byte of the IDAT body


# --- header ----------------------------------------------------------------------


def test_parse_header_reads_fields():
    header = png.parse_header(make_png(gradient(13, 11), Encoding(color_type=2, bit_depth=16)))

    assert header == png.PngHeader(13, 11, 16, 2, interlaced=False)
    assert header.row_bytes == 13 * 6
    assert header.raw_size == 11 * (13 * 6 + 1)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        _header()[:20],
        b"\x89PNX" + _header()[4:],
        _header(width=0),
        _header(height=0),
        _header(color_type=6, bit_depth=4),
        _header(color_type=5),
        _header(compression=1),
        _header(filtering=1),
        _header(interlace=2),
    ],
    ids=[
        "empty",
        "20_bytes",
        "wrong_signature",
        "zero_width",
        "zero_height",
        "rgba_depth_4",
        "color_type_5",
        "compression_1",
        "filter_method_1",
        "interlace_2",
    ],
)
def test_parse_header_rejects_invalid(data):
    assert png.parse_header(data) is None


# --- decoding --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("color_type", "bit_depth"),
    [
        (6, 8),
        (6, 16),
        (2, 8),
        (2, 16),
        (4, 8),
        (4, 16),
        (0, 1),
        (0, 2),
        (0, 4),
        (0, 8),
        (0, 16),
        (3, 1),
        (3, 2),
        (3, 4),
        (3, 8),
    ],
)
def test_round_trip_every_color_type_and_depth(color_type, bit_depth):
    pixels = _pattern(color_type, bit_depth)
    data = make_png(pixels, Encoding(color_type=color_type, bit_depth=bit_depth))

    assert _pixels(png.decode(data)) == pixels


@pytest.mark.parametrize("filters", [(0,), (1,), (2,), (3,), (4,), (4, 3, 2, 1, 0)])
@pytest.mark.parametrize(
    ("color_type", "bit_depth"),
    [(0, 1), (4, 8), (0, 16), (2, 8), (6, 8), (2, 16), (6, 16)],
    ids=["bpp_1_packed", "bpp_2_gray_alpha", "bpp_2_gray16", "bpp_3", "bpp_4", "bpp_6", "bpp_8"],
)
def test_every_filter_type(filters, color_type, bit_depth):
    pixels = _pattern(color_type, bit_depth)
    encoding = Encoding(color_type=color_type, bit_depth=bit_depth, filters=filters)

    assert _pixels(png.decode(make_png(pixels, encoding))) == pixels


def test_paeth_uses_each_predictor():
    # Bottom right: left 0, up 200, up-left 100 picks up-left; the rest pick left or up.
    pixels = [[(v, v, v, 255) for v in row] for row in [[100, 200, 7], [0, 50, 9], [3, 250, 1]]]

    data = make_png(pixels, Encoding(color_type=0, filters=(4,)))

    assert _pixels(png.decode(data)) == pixels


def test_split_idat_decodes_like_a_single_chunk():
    pixels = _pattern(6, 8)

    split = png.decode(make_png(pixels, Encoding(idat_size=7)))

    assert split == png.decode(make_png(pixels))
    assert _pixels(split) == pixels


@pytest.mark.parametrize(("color_type", "gray"), [(0, True), (4, True), (2, False), (6, False)])
def test_gray_color_types_are_flagged(color_type, gray):
    image = png.decode(make_png(_pattern(0, 8), Encoding(color_type=color_type)))

    assert image is not None
    assert image.gray is gray
    red, green, blue, _alpha = image.rows[0]
    assert red == green == blue


def test_gray_looking_palette_is_not_flagged_gray():
    # Equal channels by value are not enough: only the colour type sets the flag.
    image = png.decode(make_png(_pattern(0, 8), Encoding(color_type=3)))

    assert image is not None
    assert image.gray is False


def test_opaque_palette_has_no_alpha_plane():
    pixels = gradient(13, 11)

    image = png.decode(make_png(pixels, Encoding(color_type=3)))

    assert image is not None
    assert all(row[3] is None for row in image.rows)
    assert _pixels(image) == pixels


# --- transparency ----------------------------------------------------------------


def test_palette_transparency():
    pixels = disc(16)

    assert _pixels(png.decode(make_png(pixels, Encoding(color_type=3)))) == pixels


def test_palette_short_trns_means_opaque_for_the_rest():
    raw = b"\x00" + bytes([0, 1, 2])
    data = (
        _header(width=3, height=1, color_type=3)
        + chunk(b"PLTE", bytes([10, 20, 30, 40, 50, 60, 70, 80, 90]))
        + chunk(b"tRNS", b"\x00")
        + chunk(b"IDAT", zlib.compress(raw))
        + _IEND
    )

    assert _pixels(png.decode(data)) == [[(10, 20, 30, 0), (40, 50, 60, 255), (70, 80, 90, 255)]]


@pytest.mark.parametrize("bit_depth", [2, 4, 8, 16])
def test_gray_color_key(bit_depth):
    step = 255 // ((1 << min(bit_depth, 8)) - 1)
    levels = [[(x + y) % 4 * step for x in range(7)] for y in range(3)]
    pixels = [[(value, value, value, 255) for value in row] for row in levels]
    key = pixels[0][1]
    expected = [[(*pixel[:3], 0 if pixel == key else 255) for pixel in row] for row in pixels]

    data = make_png(pixels, Encoding(color_type=0, bit_depth=bit_depth, transparent=key))

    assert _pixels(png.decode(data)) == expected
    assert 0 < sum(pixel[3] == 0 for row in expected for pixel in row) < 21


@pytest.mark.parametrize("bit_depth", [8, 16])
def test_rgb_color_key(bit_depth):
    pixels = gradient(9, 5)
    key = pixels[2][4]
    expected = [[(*pixel[:3], 0 if pixel == key else 255) for pixel in row] for row in pixels]

    data = make_png(pixels, Encoding(color_type=2, bit_depth=bit_depth, transparent=key))

    assert _pixels(png.decode(data)) == expected
    assert sum(pixel[3] == 0 for row in expected for pixel in row) == 1


def test_rgb_trns_too_short_is_rejected():
    encoding = Encoding(color_type=2, extra_chunks=(chunk(b"tRNS", b"\x01"),))

    assert png.decode(make_png(gradient(9, 5), encoding)) is None


@pytest.mark.parametrize(
    ("color_type", "exact", "high_bytes_only", "decoded"),
    [
        (2, (0x1234, 0x5678, 0x9ABC), (0x12FF, 0x56FF, 0x9AFF), (0x12, 0x56, 0x9A)),
        (0, (0x1234,), (0x12FF,), (0x12, 0x12, 0x12)),
    ],
    ids=["rgb", "gray"],
)
def test_16_bit_color_key_must_match_both_bytes(color_type, exact, high_bytes_only, decoded):
    # Planes keep only the high byte, but the key is compared on the full 16-bit sample.
    samples = struct.pack(f">{2 * len(exact)}H", *exact, *high_bytes_only)
    data = (
        _header(width=2, height=1, bit_depth=16, color_type=color_type)
        + chunk(b"tRNS", struct.pack(f">{len(exact)}H", *exact))
        + chunk(b"IDAT", zlib.compress(b"\x00" + samples))
        + _IEND
    )

    assert _pixels(png.decode(data)) == [[(*decoded, 0), (*decoded, 255)]]


@pytest.mark.parametrize(
    ("color_type", "bit_depth", "key", "raw", "decoded"),
    [
        (0, 8, (0x0100,), b"\x00\x05", [(0, 0, 0, 255), (5, 5, 5, 255)]),
        (0, 4, (0x0010,), b"\x05", [(0, 0, 0, 255), (85, 85, 85, 255)]),
        (2, 8, (0x0100, 0, 0), bytes(3) + b"\x05\x06\x07", [(0, 0, 0, 255), (5, 6, 7, 255)]),
        (0, 8, (0x0005,), b"\x00\x05", [(0, 0, 0, 255), (5, 5, 5, 0)]),
    ],
    ids=["gray8_wide", "gray4_wide", "rgb8_wide", "gray8_in_range"],
)
def test_color_key_wider_than_the_bit_depth_matches_nothing(
    color_type, bit_depth, key, raw, decoded
):
    # Only the low byte of each tRNS sample is meaningful below 16 bits; a set high bit
    # means no pixel can equal it (libpng agrees), so a pixel of 0 must stay opaque.
    data = (
        _header(width=2, height=1, bit_depth=bit_depth, color_type=color_type)
        + chunk(b"tRNS", struct.pack(f">{len(key)}H", *key))
        + chunk(b"IDAT", zlib.compress(b"\x00" + raw))
        + _IEND
    )

    assert _pixels(png.decode(data)) == [decoded]


def _palette_png(indices: bytes, transparency: bytes | None = None) -> bytes:
    # Two palette entries; any index of 2 or more is out of range.
    trns = chunk(b"tRNS", transparency) if transparency is not None else b""
    return (
        _header(width=len(indices), height=1, color_type=3)
        + chunk(b"PLTE", bytes([10, 20, 30, 40, 50, 60]))
        + trns
        + chunk(b"IDAT", zlib.compress(b"\x00" + indices))
        + _IEND
    )


@pytest.mark.parametrize("transparency", [None, b"\x00\x80"], ids=["opaque", "with_trns"])
def test_palette_index_out_of_range_decodes_as_opaque_black(transparency):
    pixels = _pixels(png.decode(_palette_png(bytes([0, 1, 5, 255]), transparency)))

    first_alpha, second_alpha = (255, 255) if transparency is None else (0, 128)
    assert pixels == [
        [(10, 20, 30, first_alpha), (40, 50, 60, second_alpha), (0, 0, 0, 255), (0, 0, 0, 255)]
    ]


def test_trns_longer_than_the_palette_is_tolerated():
    pixels = _pixels(png.decode(_palette_png(bytes([0, 1]), b"\x00\x80\x07\x07")))

    assert pixels == [[(10, 20, 30, 0), (40, 50, 60, 128)]]


# --- malformed data --------------------------------------------------------------


def _valid() -> bytes:
    return make_png(disc(16))


def _flip_idat_byte() -> bytes:
    data = bytearray(_valid())
    data[_idat_offset(data) + 3] ^= 0xFF
    return bytes(data)


def _with_idat(body: bytes, **header: int) -> bytes:
    return _header(**header) + chunk(b"IDAT", body) + _IEND


@pytest.mark.parametrize(
    "data",
    [
        b"definitely not a png file, just some text" * 2,
        _valid()[: _idat_offset(_valid()) + 10],
        _flip_idat_byte(),
        _with_idat(b"not zlib data"),
        _with_idat(zlib.compress(b"\x00" * 5)),
        _with_idat(zlib.compress((b"\x09" + bytes(16)) * 3)),
        _with_idat(zlib.compress((b"\x00" + bytes(4)) * 3), color_type=3),
        _header(color_type=3)
        + chunk(b"PLTE", bytes(4))
        + chunk(b"IDAT", zlib.compress((b"\x00" + bytes(4)) * 3))
        + _IEND,
        _header() + _IEND,
        make_png(disc(16), Encoding(interlace=1)),
        _header(height=20_000) + _IEND,
    ],
    ids=[
        "not_png",
        "truncated_in_idat",
        "idat_crc_mismatch",
        "invalid_zlib",
        "too_few_scanline_bytes",
        "filter_byte_9",
        "palette_without_plte",
        "plte_of_4_bytes",
        "no_idat",
        "interlaced",
        "height_20000",
    ],
)
def test_malformed_data_returns_none(data):
    assert png.decode(data) is None


def test_raw_size_limit_returns_none():
    assert png.decode(_valid(), max_raw_bytes=100) is None
    assert png.decode(_valid(), max_raw_bytes=16 * 65) is not None


def test_missing_iend_is_tolerated():
    data = _valid()

    assert _pixels(png.decode(data[: -len(_IEND)])) == disc(16)


def test_unknown_chunk_with_wrong_crc_is_ignored():
    broken = chunk(b"teSt", b"hello")[:-4] + b"\x00\x00\x00\x00"

    data = make_png(disc(16), Encoding(extra_chunks=(broken,)))

    assert _pixels(png.decode(data)) == disc(16)


def _corrupt_crc(data: bytes, kind: bytes) -> bytes:
    start = data.index(kind)
    crc = start + 4 + int.from_bytes(data[start - 4 : start], "big")
    return data[:crc] + bytes([data[crc] ^ 0xFF]) + data[crc + 1 :]


@pytest.mark.parametrize("kind", [b"IHDR", b"PLTE", b"tRNS", b"IDAT"])
def test_bad_crc_on_a_checked_chunk_returns_none(kind):
    data = make_png(disc(16), Encoding(color_type=3))  # has PLTE and tRNS
    assert png.decode(data) is not None

    assert png.decode(_corrupt_crc(data, kind)) is None


def test_empty_idat_chunks_add_nothing():
    pixels = disc(16)
    data = make_png(pixels, Encoding(extra_chunks=(chunk(b"IDAT", b""),)))

    assert _pixels(png.decode(data)) == pixels
    assert png.decode(_with_idat(b"")) is None  # an empty IDAT alone has no image data


def test_trns_beyond_the_palette_does_not_apply_to_out_of_range_indices():
    # Index 2 has no palette entry: it is opaque black with or without a third tRNS byte.
    pixels = _pixels(png.decode(_palette_png(bytes([1, 2]), b"\x00\x80\x07\x07")))

    assert pixels == [[(40, 50, 60, 128), (0, 0, 0, 255)]]


def test_image_data_must_end_exactly_where_the_header_says():
    raw = (b"\x00" + bytes(16)) * 3  # the default 4x3 RGBA header
    stream = zlib.compress(raw)

    assert png.decode(_with_idat(stream)) is not None
    assert png.decode(_with_idat(zlib.compress(raw + b"\x00"))) is None  # one byte too many
    assert png.decode(_with_idat(stream[:-4])) is None  # checksum missing
    assert png.decode(_with_idat(stream[:-1] + bytes([stream[-1] ^ 1]))) is None  # and wrong


def test_trailing_bytes_after_the_zlib_stream_or_iend_are_ignored():
    raw = (b"\x00" + bytes(16)) * 3  # the default 4x3 RGBA header: transparent black

    data = _with_idat(zlib.compress(raw) + b"trailing junk") + b"more junk after IEND"

    assert _pixels(png.decode(data)) == [[(0, 0, 0, 0)] * 4] * 3


# --- header-only checks and disk -------------------------------------------------


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (png.PngHeader(512, 512, 8, 6, interlaced=False), True),
        (png.PngHeader(512, 512, 8, 6, interlaced=True), False),
        (png.PngHeader(5000, 5000, 8, 6, interlaced=False), False),
        (png.PngHeader(20_000, 1, 8, 0, interlaced=False), False),
        (png.PngHeader(1, 20_000, 8, 0, interlaced=False), False),
        # 1-bit rows are tiny, so only the pixel cap stops 134 megapixels of planes.
        (png.PngHeader(16384, 8188, 1, 3, interlaced=False), False),
        (png.PngHeader(4096, 1024, 1, 0, interlaced=False), True),
        (png.PngHeader(4096, 1025, 1, 0, interlaced=False), False),
        (png.PngHeader(2048, 2047, 8, 6, interlaced=False), True),
        # Exactly the pixel cap, but one filter byte per row puts it over the byte cap.
        (png.PngHeader(2048, 2048, 8, 6, interlaced=False), False),
    ],
    ids=[
        "normal",
        "interlaced",
        "oversized",
        "too_wide",
        "too_tall",
        "packed_134_megapixels",
        "packed_at_pixel_limit",
        "packed_one_row_over",
        "rgba_just_under_both_limits",
        "rgba_2048_square_just_over",
    ],
)
def test_is_decodable(header, expected):
    assert png.is_decodable(header) is expected


def test_tiny_file_claiming_huge_packed_image_is_not_decoded():
    # 16384x8188 at 1 bit: a 16 KiB file, 16 MiB of scanlines, 134 megapixels unpacked.
    raw = (b"\x00" + bytes(2048)) * 8188
    data = (
        _header(width=16384, height=8188, bit_depth=1, color_type=3)
        + chunk(b"PLTE", bytes([255, 0, 0, 0, 0, 255]))
        + chunk(b"tRNS", bytes([10, 200]))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + _IEND
    )
    header = png.parse_header(data)

    assert header is not None
    assert header.raw_size <= png.MAX_RAW_BYTES
    assert header.width * header.height > png.MAX_PIXELS
    assert png.decode(data) is None


def test_pixel_cap_matches_the_rgba_byte_budget():
    assert png.MAX_PIXELS * 4 == png.MAX_RAW_BYTES


def test_read_header_and_load_from_disk(tmp_path):
    path = tmp_path / "icon.png"
    path.write_bytes(make_png(disc(16)))

    assert png.read_header(path) == png.PngHeader(16, 16, 8, 6, interlaced=False)
    assert _pixels(png.load(path)) == disc(16)


def test_read_header_of_tiny_file_is_none(tmp_path):
    path = tmp_path / "tiny.png"
    path.write_bytes(SIGNATURE[:5])

    assert png.read_header(path) is None


def test_load_skips_files_over_the_size_limit(tmp_path, monkeypatch):
    path = tmp_path / "icon.png"
    path.write_bytes(make_png(disc(16)))
    monkeypatch.setattr(png, "MAX_FILE_BYTES", 10)

    assert png.load(path) is None


def test_load_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        png.load(tmp_path / "missing.png")

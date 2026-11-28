import json
import struct
from pathlib import Path

import pytest

from asset_guard import catalog, png, similarity
from asset_guard.config import DEFAULT_SIMILAR_THRESHOLD, ScannerConfig
from asset_guard.duplicates import find_duplicate_images
from asset_guard.models import DuplicateImage, ImagesetFiles
from asset_guard.scanner import AssetScanner
from asset_guard.similarity import Fingerprint, comparable, distance, find_similar_images
from tests.png_builder import (
    BLACK,
    CLEAR,
    SIGNATURE,
    Encoding,
    Image,
    bars,
    chunk,
    disc,
    gradient,
    make_png,
    ring,
    solid,
    upscale,
)

RED = (255, 59, 48, 255)
BLUE = (0, 122, 255, 255)
THRESHOLD = DEFAULT_SIMILAR_THRESHOLD


def _mark(pixels: Image, encoding: Encoding | None = None) -> Fingerprint | None:
    image = png.decode(make_png(pixels, encoding))
    assert image is not None
    return similarity.fingerprint(image)


def _fingerprint(pixels: Image, encoding: Encoding | None = None) -> Fingerprint:
    mark = _mark(pixels, encoding)
    assert mark is not None
    return mark


def _marked_disc() -> Image:
    """`disc(48)` with a 6x6 opaque square in the top-right corner."""
    pixels = [list(row) for row in disc(48)]
    for y in range(6):
        for x in range(42, 48):
            pixels[y][x] = BLACK
    return pixels


def _blue_banner() -> Image:
    """A pure blue (0, 0, 255) field with a white bar; blue comes first, so palette index 0."""
    white = (255, 255, 255, 255)
    return [
        [white if 20 <= y < 28 and 8 <= x < 40 else (0, 0, 255, 255) for x in range(48)]
        for y in range(48)
    ]


def _scale(filename: str) -> str:
    for scale in ("3x", "2x"):
        if f"@{scale}" in filename.lower():
            return scale
    return "1x"


def _write_set(
    root: Path,
    name: str,
    files: dict[str, bytes],
    entries: list[object] | None = None,
) -> Path:
    imageset = root / f"{name}.imageset"
    imageset.mkdir(parents=True, exist_ok=True)
    for filename, data in files.items():
        (imageset / filename).write_bytes(data)
    if entries is None:
        entries = [
            {"filename": filename, "idiom": "universal", "scale": _scale(filename)}
            for filename in files
        ]
    (imageset / "Contents.json").write_text(json.dumps({"images": entries}), encoding="utf-8")
    return imageset


def _image_set(
    root: Path,
    name: str,
    files: dict[str, bytes],
    entries: list[object] | None = None,
) -> ImagesetFiles:
    imageset = _write_set(root, name, files, entries)
    return ImagesetFiles(name, imageset, catalog.imageset_variants(imageset))


def _find(image_sets: list[ImagesetFiles], duplicates: list[DuplicateImage] | None = None):
    return find_similar_images(image_sets, duplicates or [], threshold=THRESHOLD)


def _names(pairs) -> list[tuple[int, str, str]]:
    return [(pair.distance, pair.first.asset_name, pair.second.asset_name) for pair in pairs]


def _dark(filename: str) -> dict[str, object]:
    return {
        "filename": filename,
        "idiom": "universal",
        "scale": _scale(filename),
        "appearances": [{"appearance": "luminosity", "value": "dark"}],
    }


# --- fingerprint -----------------------------------------------------------------


@pytest.mark.parametrize("bit_depth", [8, 1])
def test_palette_rows_that_match_their_own_indices_keep_every_channel(bit_depth):
    # A blue row is all index 0, so its red and green planes come out unchanged by
    # bytes.translate (the very same object): only an explicit grey flag is safe.
    palette = _fingerprint(_blue_banner(), Encoding(color_type=3, bit_depth=bit_depth))
    rgb = _fingerprint(_blue_banner(), Encoding(color_type=2))

    assert palette == rgb
    assert rgb.color[2] > 200
    assert comparable(palette, rgb)


def test_rgb_and_palette_re_export_pair_end_to_end(tmp_path):
    original = _image_set(
        tmp_path, "banner", {"banner@2x.png": make_png(_blue_banner(), Encoding(color_type=2))}
    )
    optimised = _image_set(
        tmp_path,
        "banner_optimised",
        {"banner_optimised@2x.png": make_png(_blue_banner(), Encoding(color_type=3))},
    )

    assert _names(_find([original, optimised])[0]) == [(0, "banner", "banner_optimised")]


def test_gray_images_use_one_plane_for_all_channels():
    image = png.decode(make_png(gradient(16, 16), Encoding(color_type=0)))
    colour = png.decode(make_png(gradient(16, 16), Encoding(color_type=2)))

    assert image is not None
    assert colour is not None
    assert image.gray
    assert not colour.gray
    mark = similarity.fingerprint(image)
    assert mark is not None
    assert mark.color[0] == mark.color[1] == mark.color[2]


@pytest.mark.parametrize(
    "encoding",
    [
        Encoding(filters=(4,), level=1),
        Encoding(color_type=3),
        Encoding(color_type=4),
        Encoding(bit_depth=16),
        Encoding(extra_chunks=(chunk(b"tEXt", b"Software\x00re-export"),)),
        Encoding(filters=(4, 3, 2, 1, 0), idat_size=50),
    ],
    ids=["paeth_level_1", "palette", "gray_alpha", "16_bit", "extra_chunk", "mixed_split"],
)
def test_same_pixels_in_another_encoding_give_an_equal_fingerprint(encoding):
    assert _fingerprint(disc(48), encoding) == _fingerprint(disc(48))


@pytest.mark.parametrize("factor", [2, 3])
def test_exact_upscale_gives_equal_bits(factor):
    original = _fingerprint(disc(48))
    scaled = _fingerprint(upscale(disc(48), factor))

    assert scaled.bits == original.bits
    assert distance(original, scaled) == 0
    assert comparable(original, scaled)


def test_different_shapes_are_far_apart():
    shapes = [_fingerprint(shape(48)) for shape in (disc, ring, bars)]

    for index, first in enumerate(shapes):
        for second in shapes[index + 1 :]:
            # Several times the default threshold (disc vs ring, the closest, is 48).
            assert distance(first, second) > 4 * DEFAULT_SIMILAR_THRESHOLD
            assert comparable(first, second)


def test_black_template_shapes_differ_through_alpha():
    # All-black template icons have no brightness structure; alpha tells them apart.
    filled, hollow = _fingerprint(disc(48)), _fingerprint(ring(48))

    assert filled.color == hollow.color == (0, 0, 0)
    assert distance(filled, hollow) > THRESHOLD


def test_color_hidden_under_zero_alpha_is_ignored():
    hidden = [[(255, 0, 255, 0) if pixel == CLEAR else pixel for pixel in row] for row in disc(48)]

    assert _fingerprint(hidden) == _fingerprint(disc(48))


def test_opaque_rgba_equals_rgb():
    pixels = gradient(40, 40)

    assert _fingerprint(pixels) == _fingerprint(pixels, Encoding(color_type=2))


def test_color_variants_have_the_same_shape_but_are_not_comparable():
    red, blue = _fingerprint(disc(48, RED)), _fingerprint(disc(48, BLUE))

    assert distance(red, blue) == 0
    assert not comparable(red, blue)
    assert comparable(red, _fingerprint(disc(48, RED), Encoding(color_type=3)))


def test_aspect_ratio_must_match():
    wide, square = _fingerprint(gradient(64, 32)), _fingerprint(gradient(64, 64))
    wide_scaled = _fingerprint(upscale(gradient(64, 32), 2))

    assert distance(wide, square) == 0
    assert not comparable(wide, square)
    assert distance(wide, wide_scaled) == 0
    assert comparable(wide, wide_scaled)


@pytest.mark.parametrize(
    "pixels",
    [solid(16, 16, BLACK), solid(16, 16, CLEAR), solid(1, 1, RED)],
    ids=["opaque", "transparent", "single_pixel"],
)
def test_flat_images_have_no_fingerprint(pixels):
    assert _mark(pixels) is None


def test_gradient_has_a_fingerprint():
    assert _mark(gradient(16, 16)) is not None


@pytest.mark.parametrize(
    "pixels",
    [
        [[BLACK if (x + y) % 2 else CLEAR for x in range(4)] for y in range(3)],
        [[BLACK, CLEAR]],
        [[BLACK], [CLEAR]],
    ],
    ids=["checker_4x3", "2x1", "1x2"],
)
def test_images_smaller_than_the_grid(pixels):
    mark = _fingerprint(pixels)

    assert (mark.width, mark.height) == (len(pixels[0]), len(pixels))
    assert mark.color == (0, 0, 0)


def test_small_change_is_near_but_not_equal():
    gap = distance(_fingerprint(disc(48)), _fingerprint(_marked_disc()))

    assert 0 < gap <= THRESHOLD


# --- pairing ---------------------------------------------------------------------


def test_reexported_pair_is_reported_once(tmp_path):
    first = _image_set(
        tmp_path,
        "logo",
        {
            "logo@2x.png": make_png(disc(32), Encoding(level=9)),
            "logo@3x.png": make_png(disc(48), Encoding(level=9)),
        },
    )
    second = _image_set(
        tmp_path,
        "logo_new",
        {
            "logo_new@2x.png": make_png(disc(32), Encoding(color_type=3)),
            "logo_new@3x.png": make_png(disc(48), Encoding(filters=(4,), level=1)),
        },
    )

    pairs, compared = _find([second, first])

    assert compared == 2
    assert _names(pairs) == [(0, "logo", "logo_new")]
    pair = pairs[0]
    assert pair.first.path == first.path
    assert pair.first.file == first.path / "logo@2x.png"
    assert pair.second.file == second.path / "logo_new@2x.png"
    assert (pair.first.width, pair.first.height) == (32, 32)
    assert (pair.second.width, pair.second.height) == (32, 32)


def test_scales_of_one_set_are_not_paired(tmp_path):
    only = _image_set(
        tmp_path,
        "icon",
        {"icon@2x.png": make_png(disc(32)), "icon@3x.png": make_png(disc(48))},
    )

    assert _find([only]) == ([], 1)


def test_the_smallest_png_represents_the_set(tmp_path):
    big = _image_set(
        tmp_path,
        "big",
        {
            "big@3x.png": make_png(upscale(disc(24), 3)),
            "big.png": make_png(disc(24)),
            "big@2x.png": make_png(upscale(disc(24), 2)),
        },
    )
    other = _image_set(tmp_path, "other", {"other.png": make_png(disc(24), Encoding(color_type=3))})

    pairs, _ = _find([big, other])

    assert [pair.first.file for pair in pairs] == [big.path / "big.png"]


def test_mixed_scale_lists_compare_files_of_equal_size(tmp_path):
    # disc(24) and disc(48) are drawn separately, not upscaled: across scales they are
    # too far apart, so only the files of equal size can match.
    assert distance(_fingerprint(disc(24)), _fingerprint(disc(48))) > THRESHOLD
    old = _image_set(
        tmp_path,
        "icon",
        {
            "icon.png": make_png(disc(24)),
            "icon@2x.png": make_png(disc(48)),
            "icon@3x.png": make_png(disc(72)),
        },
    )
    new = _image_set(
        tmp_path,
        "icon_new",
        {
            "icon_new@2x.png": make_png(disc(48), Encoding(color_type=3)),
            "icon_new@3x.png": make_png(disc(72), Encoding(filters=(4,), level=1)),
        },
    )

    pairs, compared = _find([new, old])

    assert compared == 2
    assert _names(pairs) == [(0, "icon", "icon_new")]
    pair = pairs[0]
    assert (pair.first.file, pair.second.file) == (
        old.path / "icon@2x.png",
        new.path / "icon_new@2x.png",
    )
    assert (pair.first.width, pair.second.width) == (48, 48)


def test_a_flat_placeholder_falls_through_to_the_next_size(tmp_path):
    placeholder = _image_set(
        tmp_path,
        "logo",
        {"logo.png": make_png(solid(16, 16, CLEAR)), "logo@2x.png": make_png(disc(48))},
    )
    # 96 px: no size in common with `logo`, so only the fall-through gives it a fingerprint.
    other = _image_set(tmp_path, "logo_big", {"logo_big@2x.png": make_png(upscale(disc(48), 2))})

    pairs, compared = _find([placeholder, other])

    assert _find([placeholder]) == ([], 1)
    assert compared == 2
    assert [pair.first.file for pair in pairs] == [placeholder.path / "logo@2x.png"]


def test_larger_files_of_a_unique_size_are_not_decoded(tmp_path, monkeypatch):
    big = _image_set(
        tmp_path,
        "big",
        {
            "big.png": make_png(disc(24)),
            "big@2x.png": make_png(upscale(disc(24), 2)),
            "big@3x.png": make_png(upscale(disc(24), 3)),
        },
    )
    other = _image_set(tmp_path, "other", {"other.png": make_png(disc(24), Encoding(level=1))})
    loaded: list[str] = []
    real_load = png.load

    def _spy(path: Path) -> png.PngImage | None:
        loaded.append(path.name)
        return real_load(path)

    monkeypatch.setattr(png, "load", _spy)

    pairs, _ = _find([big, other])

    assert sorted(loaded) == ["big.png", "other.png"]
    assert len(pairs) == 1


def test_files_of_a_size_shared_with_another_set_are_decoded(tmp_path, monkeypatch):
    first = _image_set(tmp_path, "a", {"a.png": make_png(disc(24)), "a@3x.png": make_png(disc(72))})
    second = _image_set(tmp_path, "b", {"b@3x.png": make_png(disc(72), Encoding(level=1))})
    loaded: list[str] = []
    real_load = png.load

    def _spy(path: Path) -> png.PngImage | None:
        loaded.append(path.name)
        return real_load(path)

    monkeypatch.setattr(png, "load", _spy)

    pairs, _ = _find([first, second])

    assert sorted(loaded) == ["a.png", "a@3x.png", "b@3x.png"]
    assert [pair.first.file for pair in pairs] == [first.path / "a@3x.png"]


def test_appearance_variants_are_compared_separately(tmp_path):
    themed = _image_set(
        tmp_path,
        "themed",
        {"light@2x.png": make_png(bars(48)), "dark@2x.png": make_png(ring(48))},
        entries=[
            {"filename": "light@2x.png", "idiom": "universal", "scale": "2x"},
            _dark("dark@2x.png"),
        ],
    )
    plain = _image_set(tmp_path, "ring", {"ring@2x.png": make_png(ring(48), Encoding(level=1))})

    pairs, compared = _find([themed, plain])

    assert compared == 2
    assert _names(pairs) == [(0, "ring", "themed")]
    assert pairs[0].second.file == themed.path / "dark@2x.png"


@pytest.mark.parametrize("best_first", [True, False])
def test_each_set_pair_reports_its_closest_match(tmp_path, best_first):
    exact, near = (
        ("a_light@2x.png", "b_dark@2x.png") if best_first else ("b_light@2x.png", "a_dark@2x.png")
    )
    themed = _image_set(
        tmp_path,
        "themed",
        {exact: make_png(disc(48)), near: make_png(_marked_disc())},
        entries=[{"filename": exact, "idiom": "universal", "scale": "2x"}, _dark(near)],
    )
    plain = _image_set(tmp_path, "plain", {"plain@2x.png": make_png(disc(48), Encoding(level=1))})

    pairs, _ = _find([themed, plain])

    assert _names(pairs) == [(0, "plain", "themed")]
    assert pairs[0].second.file == themed.path / exact


def test_a_set_never_pairs_with_itself(tmp_path):
    same = _image_set(
        tmp_path,
        "same",
        {"light@2x.png": make_png(disc(48)), "dark@2x.png": make_png(disc(48), Encoding(level=1))},
        entries=[
            {"filename": "light@2x.png", "idiom": "universal", "scale": "2x"},
            _dark("dark@2x.png"),
        ],
    )

    assert len(same.variants) == 2
    assert _find([same]) == ([], 1)


def test_byte_identical_sets_are_left_to_the_duplicates_report(tmp_path):
    data = make_png(disc(32))
    first = _image_set(tmp_path, "a", {"a@2x.png": data})
    second = _image_set(tmp_path, "b", {"b@2x.png": data})
    groups = find_duplicate_images([first.path / "a@2x.png", second.path / "b@2x.png"])

    assert len(groups) == 1
    assert _find([first, second], groups) == ([], 2)
    assert _names(_find([first, second])[0]) == [(0, "a", "b")]  # control: not linked


def test_sets_sharing_any_identical_file_are_linked(tmp_path):
    shared = make_png(disc(32))
    first = _image_set(
        tmp_path, "a", {"a@2x.png": shared, "a@3x.png": make_png(disc(48), Encoding(level=1))}
    )
    second = _image_set(
        tmp_path, "b", {"b@2x.png": shared, "b@3x.png": make_png(disc(48), Encoding(level=9))}
    )
    groups = find_duplicate_images([*first.variants[0], *second.variants[0]])

    assert _find([first, second], groups) == ([], 2)


def test_a_set_pointing_at_another_sets_file_is_linked(tmp_path):
    owner = _image_set(tmp_path, "a", {"a@2x.png": make_png(disc(32))})
    borrower = _image_set(
        tmp_path,
        "b",
        {},
        entries=[{"filename": "../a.imageset/a@2x.png", "idiom": "universal", "scale": "2x"}],
    )

    assert len(borrower.variants) == 1
    assert _find([owner, borrower]) == ([], 2)


def test_unrelated_images_are_not_paired(tmp_path):
    images = {
        "disc": disc(48),
        "ring": ring(48),
        "bars": bars(48),
        "red": disc(48, RED),
        "blue": disc(48, BLUE),
        "wide": gradient(64, 32),
        "square": gradient(64, 64),
        "flat_black": solid(32, 32, BLACK),
        "flat_clear": solid(32, 32, CLEAR),
    }
    image_sets = [
        _image_set(tmp_path, name, {f"{name}@2x.png": make_png(pixels)})
        for name, pixels in images.items()
    ]

    pairs, compared = _find(image_sets)

    assert pairs == []
    assert compared == len(images) - 2  # flat images are not compared


def test_unusable_files_are_skipped(tmp_path):
    png_bytes = make_png(disc(32))  # other formats get real PNG bytes: the suffix decides
    huge = SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 5000, 5000, 8, 6, 0, 0, 0))
    files = {
        "truncated": ("truncated@2x.png", png_bytes[:60]),
        "text": ("text@2x.png", b"this is not an image"),
        "photo": ("photo@2x.jpg", png_bytes),
        "pdf": ("vector.pdf", png_bytes),
        "svg": ("vector.svg", png_bytes),
        "interlaced": ("interlaced@2x.png", make_png(disc(32), Encoding(interlace=1))),
        "huge": ("huge@2x.png", huge),
    }
    image_sets = [
        _image_set(tmp_path, name, {filename: data}) for name, (filename, data) in files.items()
    ]
    control = _image_set(tmp_path, "zz_control", {"zz@2x.png": png_bytes})

    assert _find(image_sets) == ([], 0)
    assert _find([*image_sets, control]) == ([], 1)


def test_png_suffix_is_case_insensitive(tmp_path):
    upper = _image_set(tmp_path, "upper", {"UPPER@2X.PNG": make_png(disc(32))})
    lower = _image_set(tmp_path, "lower", {"lower@2x.png": make_png(disc(32), Encoding(level=1))})

    assert _names(_find([upper, lower])[0]) == [(0, "lower", "upper")]


def test_next_size_is_used_when_the_smallest_is_corrupt(tmp_path):
    corrupt = bytearray(make_png(disc(32)))
    corrupt[corrupt.index(b"IDAT") + 6] ^= 0xFF
    broken = _image_set(
        tmp_path,
        "broken",
        {"broken@2x.png": bytes(corrupt), "broken@3x.png": make_png(disc(48))},
    )
    other = _image_set(tmp_path, "other", {"other@3x.png": make_png(disc(48), Encoding(level=1))})

    pairs, compared = _find([broken, other])

    assert compared == 2
    assert [pair.first.file for pair in pairs] == [broken.path / "broken@3x.png"]


def test_threshold_controls_near_matches(tmp_path):
    original = _image_set(tmp_path, "a", {"a@2x.png": make_png(disc(48))})
    edited = _image_set(tmp_path, "b", {"b@2x.png": make_png(_marked_disc())})
    expected = distance(_fingerprint(disc(48)), _fingerprint(_marked_disc()))

    strict, _ = find_similar_images([original, edited], [], threshold=0)
    default, _ = _find([original, edited])

    assert strict == []
    assert _names(default) == [(expected, "a", "b")]


def test_output_order_is_stable(tmp_path):
    image_sets = [
        _image_set(tmp_path, "c", {"c@2x.png": make_png(_marked_disc())}),
        _image_set(tmp_path, "b", {"b@2x.png": make_png(disc(48), Encoding(level=1))}),
        _image_set(tmp_path, "a", {"a@2x.png": make_png(disc(48))}),
    ]
    gap = distance(_fingerprint(disc(48)), _fingerprint(_marked_disc()))

    forward, _ = _find(image_sets)
    backward, _ = _find(image_sets[::-1])

    assert forward == backward
    assert _names(forward) == [(0, "a", "b"), (gap, "a", "c"), (gap, "b", "c")]


def test_same_name_in_two_catalogs_is_reported_with_both_paths(tmp_path):
    app = _image_set(tmp_path / "App.xcassets", "icon", {"icon@2x.png": make_png(disc(32))})
    widget = _image_set(
        tmp_path / "Widget.xcassets", "icon", {"icon@2x.png": make_png(disc(32), Encoding(level=1))}
    )

    pairs, _ = _find([widget, app])

    assert _names(pairs) == [(0, "icon", "icon")]
    assert (pairs[0].first.path, pairs[0].second.path) == (app.path, widget.path)


def test_read_errors_propagate(tmp_path, monkeypatch):
    image_set = _image_set(tmp_path, "a", {"a@2x.png": make_png(disc(32))})

    def _deny(path: Path) -> png.PngImage:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(png, "load", _deny)

    with pytest.raises(PermissionError):
        _find([image_set])


# --- catalog.imageset_variants ---------------------------------------------------


def test_imageset_variants_group_by_every_trait_but_scale(tmp_path):
    names = ["a@2x.png", "a@3x.png", "dark@2x.png", "dark@3x.png", "pad@2x.png", "a.pdf"]
    imageset = _write_set(
        tmp_path,
        "a",
        dict.fromkeys(names, b"x"),
        entries=[
            {"filename": "a@3x.png", "idiom": "universal", "scale": "3x"},
            {"filename": "a@2x.png", "idiom": "universal", "scale": "2x"},
            _dark("dark@2x.png"),
            _dark("dark@3x.png"),
            {"filename": "pad@2x.png", "idiom": "ipad", "scale": "2x"},
            {"filename": "a.pdf", "idiom": "universal"},  # no scale: joins the default variant
        ],
    )

    variants = catalog.imageset_variants(imageset)

    assert sorted(variants) == sorted(
        [
            [imageset / "a.pdf", imageset / "a@2x.png", imageset / "a@3x.png"],
            [imageset / "dark@2x.png", imageset / "dark@3x.png"],
            [imageset / "pad@2x.png"],
        ]
    )
    assert variants == catalog.imageset_variants(imageset)  # deterministic


def test_imageset_variants_dedupe_and_skip_unusable_entries(tmp_path):
    imageset = _write_set(
        tmp_path,
        "a",
        {"a.png": b"x"},
        entries=[
            {"filename": "a.png", "idiom": "universal", "scale": "2x"},
            {"filename": "a.png", "idiom": "universal", "scale": "3x"},
            {"idiom": "universal", "scale": "1x"},
            {"filename": "   ", "idiom": "universal"},
            {"filename": 7, "idiom": "universal"},
            {"filename": "missing.png", "idiom": "universal"},
        ],
    )

    assert catalog.imageset_variants(imageset) == [[imageset / "a.png"]]


def test_imageset_variants_reject_non_object_entries_like_parse_imageset(tmp_path):
    # `parse_imageset` reports such a set as invalid and gives its files to nobody, so the
    # duplicates check never sees them: comparing them here could list a byte-identical
    # copy as "similar".
    entries = [{"filename": "a.png", "idiom": "universal", "scale": "2x"}, "not-a-dict"]
    imageset = _write_set(tmp_path, "a", {"a.png": b"x"}, entries=entries)

    assert catalog.imageset_variants(imageset) == []
    assert catalog.parse_imageset(imageset).existing_files == []


@pytest.mark.parametrize(
    "contents",
    [None, "{invalid", '["not", "an", "object"]', '{"images": "wrong"}', "{}"],
    ids=["missing", "invalid_json", "non_object", "non_list_images", "no_images"],
)
def test_imageset_variants_without_usable_contents(tmp_path, contents):
    imageset = tmp_path / "a.imageset"
    imageset.mkdir()
    (imageset / "a.png").write_bytes(b"x")
    if contents is not None:
        (imageset / "Contents.json").write_text(contents, encoding="utf-8")

    assert catalog.imageset_variants(imageset) == []


# --- scanner ---------------------------------------------------------------------


@pytest.fixture
def similar_project(tmp_path: Path) -> tuple[Path, Path]:
    xcassets = tmp_path / "Assets.xcassets"
    sources = tmp_path / "Sources"
    sources.mkdir()
    _write_set(
        xcassets,
        "logo",
        {"logo@2x.png": make_png(disc(32)), "logo@3x.png": make_png(disc(48))},
    )
    _write_set(
        xcassets,
        "logo_new",
        {
            "logo_new@2x.png": make_png(disc(32), Encoding(color_type=3)),
            "logo_new@3x.png": make_png(disc(48), Encoding(level=1)),
        },
    )
    _write_set(xcassets, "promo", {"promo@2x.png": make_png(bars(32)), "promo@3x.png": b"x"})
    _write_set(xcassets, "badge", {"badge.svg": b"<svg/>"}, entries=[{"filename": "badge.svg"}])
    (sources / "View.swift").write_text('Image("logo")\nImage(.badge)\n', encoding="utf-8")
    return xcassets, sources


def test_scanner_reports_similar_pairs_without_changing_other_findings(similar_project):
    xcassets, sources = similar_project

    plain = AssetScanner().scan(xcassets, sources)
    report = AssetScanner(ScannerConfig(similar_images=True)).scan(xcassets, sources)

    assert _names(report.similar_images) == [(0, "logo", "logo_new")]
    assert report.similar_compared_count == 3
    assert report.issues == plain.issues
    assert report.used_assets_count == plain.used_assets_count
    assert report.ignored_assets == plain.ignored_assets
    assert report.duplicate_images == plain.duplicate_images
    assert report.count_by_category() == plain.count_by_category()
    assert sorted(report.unused_assets) == ["logo_new", "promo"]


def test_scanner_skips_similarity_when_off(similar_project, monkeypatch):
    xcassets, sources = similar_project

    def _must_not_run(*_args: object, **_kwargs: object) -> object:
        raise AssertionError

    monkeypatch.setattr(catalog, "imageset_variants", _must_not_run)
    monkeypatch.setattr(similarity, "find_similar_images", _must_not_run)

    report = AssetScanner().scan(xcassets, sources)

    assert report.similar_images == []
    assert report.similar_compared_count is None


def test_scanner_uses_the_configured_threshold(tmp_path):
    xcassets = tmp_path / "Assets.xcassets"
    _write_set(xcassets, "a", {"a@2x.png": make_png(disc(48))})
    _write_set(xcassets, "b", {"b@2x.png": make_png(_marked_disc())})

    strict = AssetScanner(ScannerConfig(similar_images=True, similar_threshold=0))
    default = AssetScanner(ScannerConfig(similar_images=True))

    assert strict.scan(xcassets, tmp_path).similar_images == []
    assert len(default.scan(xcassets, tmp_path).similar_images) == 1

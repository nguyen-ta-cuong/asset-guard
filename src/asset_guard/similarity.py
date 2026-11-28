"""Find visually similar PNGs in different image sets (opt-in, for human review).

Each image is reduced to a 9x9 grid of premultiplied brightness and of alpha. The
fingerprint records, for every pair of neighbouring cells, whether the value falls,
rises, or stays flat. Two fingerprints are compared by counting differing bits.

Separately drawn scales of antialiased art are often beyond the threshold, so files of
equal pixel size are compared whenever two image sets both have one; a variant's
smallest usable PNG is always compared too (best-effort across scales).
"""

from collections import defaultdict
from collections.abc import Sequence
from itertools import combinations
from math import sumprod
from operator import mul
from pathlib import Path
from typing import NamedTuple

from asset_guard import png
from asset_guard.models import DuplicateImage, ImagesetFiles, SimilarImage, SimilarImagePair
from asset_guard.png import PngImage

GRID = 9
MIN_EDGES = 8  # fewer set bits than this: too flat to compare
COLOR_TOLERANCE = 32  # per channel, on the 0-255 mean visible colour
ASPECT_TOLERANCE = 10  # aspect ratios may differ by 1/10
_DEAD_ZONE = 32  # a cell difference under 1/32 of full scale counts as flat
_OPAQUE = 255
_RED, _GREEN, _BLUE = 299, 587, 114
_LUMA_SCALE = (_RED + _GREEN + _BLUE) * _OPAQUE * _OPAQUE
_PNG_SUFFIX = ".png"

Grid = list[list[int]]


class Fingerprint(NamedTuple):
    bits: int
    color: tuple[int, int, int]
    width: int
    height: int


class _Entry(NamedTuple):
    owner: int
    file: Path
    mark: Fingerprint


class _Candidate(NamedTuple):
    file: Path
    size: tuple[int, int]


def find_similar_images(
    image_sets: Sequence[ImagesetFiles],
    duplicate_images: Sequence[DuplicateImage],
    *,
    threshold: int,
) -> tuple[list[SimilarImagePair], int]:
    """Pair image sets whose PNGs look alike; also return how many sets were compared."""
    ordered = sorted(image_sets, key=lambda item: (item.asset_name, str(item.path)))
    entries = _fingerprinted_entries(ordered)
    linked = _linked_owners(ordered, duplicate_images)
    best: dict[tuple[int, int], tuple[int, str, str, _Entry, _Entry]] = {}
    for position, first in enumerate(entries):
        bits = first.mark.bits
        for second in entries[position + 1 :]:
            # Hot loop (n² / 2 pairs): `distance` inlined, cheap rejections first.
            gap = (bits ^ second.mark.bits).bit_count()
            if gap > threshold or first.owner == second.owner:
                continue
            pair = (first.owner, second.owner)
            if pair in linked or not comparable(first.mark, second.mark):
                continue
            candidate = (gap, str(first.file), str(second.file), first, second)
            if pair not in best or candidate[:3] < best[pair][:3]:
                best[pair] = candidate
    pairs = [
        SimilarImagePair(_describe(ordered[a.owner], a), _describe(ordered[b.owner], b), gap)
        for gap, _, _, a, b in best.values()
    ]
    pairs.sort(
        key=lambda pair: (
            pair.distance,
            pair.first.asset_name,
            pair.second.asset_name,
            str(pair.first.path),
            str(pair.second.path),
        )
    )
    return pairs, len({entry.owner for entry in entries})


def _describe(image_set: ImagesetFiles, entry: _Entry) -> SimilarImage:
    return SimilarImage(
        asset_name=image_set.asset_name,
        path=image_set.path,
        file=entry.file,
        width=entry.mark.width,
        height=entry.mark.height,
    )


def _fingerprinted_entries(ordered: Sequence[ImagesetFiles]) -> list[_Entry]:
    """Fingerprint the PNGs worth comparing, at most once per file on disk.

    Per variant: the smallest PNG that has a fingerprint (flat or broken files fall through
    to the next size), plus every PNG whose exact size another image set also has, so a
    re-export is compared like with like even when the two scale lists differ. Larger
    files of a size no other set has are never decoded.
    """
    candidates = [[_candidates(files) for files in item.variants] for item in ordered]
    shared = _sizes_in_several_sets(candidates)
    cache: dict[Path, Fingerprint | None] = {}
    entries: list[_Entry] = []
    for owner, variants in enumerate(candidates):
        found: dict[Path, Fingerprint] = {}
        for variant in variants:
            found.update(_variant_marks(variant, shared, cache))
        entries.extend(_Entry(owner, file, found[file]) for file in sorted(found, key=str))
    return entries


def _candidates(files: Sequence[Path]) -> list[_Candidate]:
    # Headers only (33 bytes each); smallest first, then by path for a stable order.
    found: list[_Candidate] = []
    for file in files:
        if file.suffix.lower() != _PNG_SUFFIX:
            continue
        header = png.read_header(file)
        if header is not None and png.is_decodable(header):
            found.append(_Candidate(file, (header.width, header.height)))
    return sorted(found, key=lambda item: (item.size[0] * item.size[1], str(item.file)))


def _sizes_in_several_sets(candidates: list[list[list[_Candidate]]]) -> set[tuple[int, int]]:
    owners: dict[tuple[int, int], set[int]] = defaultdict(set)
    for owner, variants in enumerate(candidates):
        for variant in variants:
            for candidate in variant:
                owners[candidate.size].add(owner)
    return {size for size, group in owners.items() if len(group) > 1}


def _variant_marks(
    variant: list[_Candidate],
    shared: set[tuple[int, int]],
    cache: dict[Path, Fingerprint | None],
) -> dict[Path, Fingerprint]:
    marks: dict[Path, Fingerprint] = {}
    for candidate in variant:
        if marks and candidate.size not in shared:
            continue  # the variant is represented; this size has no partner elsewhere
        key = candidate.file.resolve()
        if key not in cache:
            image = png.load(candidate.file)
            cache[key] = None if image is None else fingerprint(image)
        mark = cache[key]
        if mark is not None:
            marks[candidate.file] = mark
    return marks


def _linked_owners(
    ordered: Sequence[ImagesetFiles], duplicate_images: Sequence[DuplicateImage]
) -> set[tuple[int, int]]:
    # Sets that share a file, or hold byte-identical files, are already reported together.
    owners: dict[Path, set[int]] = defaultdict(set)
    for owner, image_set in enumerate(ordered):
        for files in image_set.variants:
            for file in files:
                owners[file.resolve()].add(owner)
    groups = list(owners.values())
    for duplicate in duplicate_images:
        group: set[int] = set()
        for file in duplicate.files:
            group |= owners.get(file.resolve(), set())
        groups.append(group)
    return {pair for group in groups for pair in combinations(sorted(group), 2)}


def fingerprint(image: PngImage) -> Fingerprint | None:
    """Fingerprint a decoded image; `None` when it has too little structure to compare."""
    luma, alpha, totals = _cell_sums(image)
    area = image.width * image.height
    bits = _gradient_bits(luma, _LUMA_SCALE * area) << (4 * GRID * (GRID - 1))
    bits |= _gradient_bits(alpha, _OPAQUE * area)
    red, green, blue, coverage = totals
    if bits.bit_count() < MIN_EDGES or coverage == 0:
        return None
    color = (red // coverage, green // coverage, blue // coverage)
    return Fingerprint(bits, color, image.width, image.height)


def distance(first: Fingerprint, second: Fingerprint) -> int:
    """Count differing fingerprint bits (0 = same structure, at most 576)."""
    return (first.bits ^ second.bits).bit_count()


def comparable(first: Fingerprint, second: Fingerprint) -> bool:
    """Require a similar aspect ratio and a similar mean visible colour."""
    cross_a = first.width * second.height
    cross_b = second.width * first.height
    if abs(cross_a - cross_b) * ASPECT_TOLERANCE > max(cross_a, cross_b):
        return False
    return all(
        abs(mine - theirs) <= COLOR_TOLERANCE
        for mine, theirs in zip(first.color, second.color, strict=True)
    )


def _bands(size: int) -> list[tuple[int, list[int]]]:
    # Split `size` pixels into GRID equal bands; a pixel on a boundary is shared.
    # Weights are in 1/GRID pixel units: every band sums to `size`, every pixel to GRID.
    bands = []
    for band in range(GRID):
        low, high = band * size, (band + 1) * size
        first, last = low // GRID, (high - 1) // GRID
        weights = [
            min(high, (pixel + 1) * GRID) - max(low, pixel * GRID)
            for pixel in range(first, last + 1)
        ]
        bands.append((first, weights))
    return bands


def _cell_sums(image: PngImage) -> tuple[Grid, Grid, tuple[int, int, int, int]]:
    columns = _bands(image.width)
    opaque_weights = [[weight * _OPAQUE for weight in weights] for _, weights in columns]
    shares: list[list[tuple[int, int]]] = [[] for _ in range(image.height)]
    for band, (first, weights) in enumerate(_bands(image.height)):
        for offset, weight in enumerate(weights):
            shares[first + offset].append((band, weight))
    luma = [[0] * GRID for _ in range(GRID)]
    alpha = [[0] * GRID for _ in range(GRID)]
    totals = [0, 0, 0, 0]
    for (red, green, blue, alpha_row), row_shares in zip(image.rows, shares, strict=True):
        opaque = alpha_row is None or alpha_row.count(_OPAQUE) == image.width
        for column, (first, weights) in enumerate(columns):
            stop = first + len(weights)
            if opaque or alpha_row is None:
                weighted = opaque_weights[column]
            else:
                weighted = list(map(mul, weights, alpha_row[first:stop]))
            red_sum = int(sumprod(red[first:stop], weighted))
            if image.gray:
                green_sum = blue_sum = red_sum
            else:
                green_sum = int(sumprod(green[first:stop], weighted))
                blue_sum = int(sumprod(blue[first:stop], weighted))
            alpha_sum = sum(weighted)
            totals[0] += red_sum
            totals[1] += green_sum
            totals[2] += blue_sum
            totals[3] += alpha_sum
            luma_sum = _RED * red_sum + _GREEN * green_sum + _BLUE * blue_sum
            for band, share in row_shares:
                luma[band][column] += share * luma_sum
                alpha[band][column] += share * alpha_sum
    return luma, alpha, (totals[0], totals[1], totals[2], totals[3])


def _gradient_bits(grid: Grid, full_scale: int) -> int:
    differences = [row[col] - row[col + 1] for row in grid for col in range(GRID - 1)]
    differences += [
        grid[row][col] - grid[row + 1][col] for row in range(GRID - 1) for col in range(GRID)
    ]
    bits = 0
    for difference in differences:
        falling = difference * _DEAD_ZONE > full_scale
        rising = -difference * _DEAD_ZONE > full_scale
        bits = bits << 2 | falling << 1 | rising
    return bits

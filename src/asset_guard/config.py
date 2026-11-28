"""Scanner configuration and `.asset-guard.toml` loading."""

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

CONFIG_FILENAME = ".asset-guard.toml"

MODERN_IOS_SCALES: frozenset[str] = frozenset({"2x", "3x"})
VECTOR_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".svg"})
DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {".git", ".build", ".swiftpm", "DerivedData", "Pods", "Carthage"}
)
DEFAULT_SIMILAR_THRESHOLD = 10  # fingerprint bits that may differ (of 576)
MAX_SIMILAR_THRESHOLD = 64


class ConfigError(ValueError):
    """Raised when `.asset-guard.toml` is unreadable or has invalid values."""


@dataclass(frozen=True)
class ScannerConfig:
    """Configuration controlling Xcode asset catalog scanning rules."""

    expected_scales: frozenset[str] = MODERN_IOS_SCALES
    vector_extensions: frozenset[str] = VECTOR_EXTENSIONS
    excluded_dirs: frozenset[str] = DEFAULT_EXCLUDED_DIRS
    ignore_patterns: tuple[str, ...] = ()
    scan_interface_builder: bool = True
    similar_images: bool = False
    similar_threshold: int = DEFAULT_SIMILAR_THRESHOLD

    def is_ignored(self, asset_name: str) -> bool:
        """Return True when the asset matches an ignore glob (never unused, never removed)."""
        return any(fnmatchcase(asset_name, pattern) for pattern in self.ignore_patterns)


def _string_list(data: dict[str, object], key: str, source: Path) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        msg = f"{source}: '{key}' must be a list of strings"
        raise ConfigError(msg)
    return tuple(str(item) for item in value)


def _boolean(data: dict[str, object], key: str, source: Path, *, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        msg = f"{source}: '{key}' must be true or false"
        raise ConfigError(msg)
    return value


def _similar_threshold(data: dict[str, object], source: Path) -> int:
    value = data.get("similar-threshold", DEFAULT_SIMILAR_THRESHOLD)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= MAX_SIMILAR_THRESHOLD
    ):
        msg = f"{source}: 'similar-threshold' must be an integer from 0 to {MAX_SIMILAR_THRESHOLD}"
        raise ConfigError(msg)
    return value


CONFIG_KEYS = frozenset(
    {
        "ignore",
        "exclude-dirs",
        "expected-scales",
        "scan-interface-builder",
        "similar-images",
        "similar-threshold",
    }
)


def load_scanner_config(
    config_path: Path | None,
    *,
    extra_ignores: Iterable[str] = (),
    similar_images: bool = False,
) -> ScannerConfig:
    """Build a `ScannerConfig` from an optional TOML file plus CLI `--ignore` globs.

    Supported keys: `ignore`, `exclude-dirs` (added to the defaults), `expected-scales`,
    `scan-interface-builder`, `similar-images` (ORed with the CLI flag), and
    `similar-threshold`. Unknown keys are rejected so typos do not silently pass.
    """
    data: dict[str, object] = {}
    if config_path is not None:
        try:
            data = tomllib.loads(config_path.read_text(encoding="utf-8"))
        except OSError as exc:
            msg = f"Cannot read config file {config_path}: {exc.strerror or exc}"
            raise ConfigError(msg) from exc
        except tomllib.TOMLDecodeError as exc:
            msg = f"Invalid TOML in {config_path}: {exc}"
            raise ConfigError(msg) from exc

        unknown = sorted(set(data) - CONFIG_KEYS)
        if unknown:
            msg = f"{config_path}: unknown key(s): {', '.join(unknown)}"
            raise ConfigError(msg)

    source = config_path or Path(CONFIG_FILENAME)
    ignore = (*_string_list(data, "ignore", source), *extra_ignores)
    excluded = DEFAULT_EXCLUDED_DIRS | frozenset(_string_list(data, "exclude-dirs", source))
    scales = _string_list(data, "expected-scales", source) or tuple(MODERN_IOS_SCALES)
    # Validated even when the CLI flag is set, so a bad value never passes silently.
    similar_in_config = _boolean(data, "similar-images", source, default=False)

    return ScannerConfig(
        expected_scales=frozenset(scales),
        excluded_dirs=excluded,
        ignore_patterns=tuple(dict.fromkeys(ignore)),
        scan_interface_builder=_boolean(data, "scan-interface-builder", source, default=True),
        similar_images=similar_images or similar_in_config,
        similar_threshold=_similar_threshold(data, source),
    )

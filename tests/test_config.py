from pathlib import Path

import pytest

from asset_guard.config import (
    DEFAULT_EXCLUDED_DIRS,
    DEFAULT_SIMILAR_THRESHOLD,
    ConfigError,
    ScannerConfig,
    load_scanner_config,
)


def _write_config(tmp_path: Path, content: str) -> Path:
    path = tmp_path / ".asset-guard.toml"
    path.write_text(content, encoding="utf-8")
    return path


def test_defaults_without_file():
    config = load_scanner_config(None)

    assert config == ScannerConfig()
    assert config.similar_images is False
    assert config.similar_threshold == DEFAULT_SIMILAR_THRESHOLD == 10


def test_loads_all_keys_and_merges_cli_ignores(tmp_path):
    path = _write_config(
        tmp_path,
        """
        ignore = ["AppIcon*", "onboarding_*"]
        exclude-dirs = ["Generated"]
        expected-scales = ["3x"]
        scan-interface-builder = false
        similar-images = true
        similar-threshold = 0
        """,
    )

    config = load_scanner_config(path, extra_ignores=["promo_*", "AppIcon*"])

    assert config.ignore_patterns == ("AppIcon*", "onboarding_*", "promo_*")
    assert config.excluded_dirs == DEFAULT_EXCLUDED_DIRS | {"Generated"}
    assert config.expected_scales == frozenset({"3x"})
    assert config.scan_interface_builder is False
    assert config.similar_images is True
    assert config.similar_threshold == 0
    assert config.is_ignored("onboarding_2")
    assert not config.is_ignored("logo")


@pytest.mark.parametrize(
    ("content", "flag", "expected"),
    [
        (None, True, True),
        ("similar-images = true", False, True),
        ("similar-images = false", True, True),
        ("similar-images = false", False, False),
        ("", False, False),
    ],
)
def test_similar_images_flag_is_ored_with_config(tmp_path, content, flag, expected):
    path = None if content is None else _write_config(tmp_path, content)

    config = load_scanner_config(path, similar_images=flag)

    assert config.similar_images is expected


def test_similar_threshold_accepts_the_maximum(tmp_path):
    path = _write_config(tmp_path, "similar-threshold = 64")

    assert load_scanner_config(path).similar_threshold == 64


def test_bad_similar_images_value_is_rejected_even_with_the_flag(tmp_path):
    path = _write_config(tmp_path, 'similar-images = "yes"')

    with pytest.raises(ConfigError, match="'similar-images' must be true or false"):
        load_scanner_config(path, similar_images=True)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("ignore = [", "Invalid TOML"),
        ('ignore = "logo"', "'ignore' must be a list of strings"),
        ("exclude-dirs = [1]", "'exclude-dirs' must be a list of strings"),
        ('scan-interface-builder = "yes"', "must be true or false"),
        ('ignroe = ["typo"]', "unknown key"),
        ('similar-images = "yes"', "'similar-images' must be true or false"),
        ("similar-threshold = true", "must be an integer from 0 to 64"),
        ("similar-threshold = -1", "must be an integer from 0 to 64"),
        ("similar-threshold = 65", "must be an integer from 0 to 64"),
        ('similar-threshold = "3"', "must be an integer from 0 to 64"),
        ("similar-threshold = 1.5", "must be an integer from 0 to 64"),
    ],
)
def test_invalid_config_raises(tmp_path, content, message):
    path = _write_config(tmp_path, content)

    with pytest.raises(ConfigError, match=message):
        load_scanner_config(path)


def test_unreadable_config_raises(tmp_path):
    with pytest.raises(ConfigError, match="Cannot read config file"):
        load_scanner_config(tmp_path / "missing.toml")

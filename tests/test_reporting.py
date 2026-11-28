import io
from pathlib import Path

import pytest
from rich.console import Console

from asset_guard import reporting
from asset_guard.models import (
    AssetIssue,
    AuditReport,
    DuplicateImage,
    IssueType,
    RemovalCandidate,
    RemovalPlan,
    SimilarImage,
    SimilarImagePair,
)
from asset_guard.reporting import (
    display_path,
    render_clean_report,
    render_markdown_summary,
    render_text_report,
)


def _report(root: Path) -> AuditReport:
    catalog = root / "Assets.xcassets"
    return AuditReport(
        xcassets_paths=[catalog],
        source_path=root,
        total_assets=3,
        used_assets_count=1,
        issues=[
            AssetIssue("old", IssueType.UNUSED, "unused", catalog / "old.imageset"),
            AssetIssue("bad", IssueType.MISSING_FILE, "a.png missing", catalog / "bad.imageset"),
        ],
        duplicate_images=[
            DuplicateImage(
                "abc", 2048, [catalog / "x.imageset/a.png", catalog / "y.imageset/a.png"]
            )
        ],
        ignored_assets=["promo"],
    )


def test_display_path_relative_and_fallback(tmp_path):
    assert display_path(tmp_path / "A" / "b.png", tmp_path) == str(Path("A/b.png"))
    assert display_path(Path("/elsewhere/x"), tmp_path) == "/elsewhere/x"


def test_markdown_audit_summary(tmp_path):
    markdown = render_markdown_summary(_report(tmp_path))

    assert markdown.startswith("## Asset Guard\n")
    assert "| Unused assets | 1 |" in markdown
    assert "| Ignored assets | 1 |" in markdown
    assert "| Duplicate findings | 1 |" in markdown
    assert "### Unused assets" in markdown
    assert "2.0 KB wasted: `Assets.xcassets/x.imageset/a.png`" in markdown
    assert "`bad` (missing_file): a.png missing" in markdown


def test_markdown_clean_summary_lists_plan_instead_of_unused(tmp_path):
    report = _report(tmp_path)
    plan = RemovalPlan([RemovalCandidate("old", report.issues[0].path, 1024)])

    dry_run = render_markdown_summary(report, plan=plan, applied=False)
    applied = render_markdown_summary(report, plan=plan, applied=True)

    assert "### Would remove (dry run): 1 unused image set(s), 1.0 KB" in dry_run
    assert "### Unused assets" not in dry_run
    assert "### Removed: 1 unused image set(s)" in applied


def test_markdown_lists_are_truncated(tmp_path, monkeypatch):
    monkeypatch.setattr(reporting, "MARKDOWN_LIST_LIMIT", 1)
    report = _report(tmp_path)
    report.issues.append(AssetIssue("old2", IssueType.UNUSED, "", tmp_path / "old2.imageset"))

    markdown = render_markdown_summary(report)

    assert "…and 1 more (see the JSON report)" in markdown


# --- similar images --------------------------------------------------------------


def _side(root: Path, name: str) -> SimilarImage:
    imageset = root / "Assets.xcassets" / f"{name}.imageset"
    return SimilarImage(name, imageset, imageset / f"{name}@2x.png", 32, 32)


def _similar_report(root: Path, *, pairs: int, compared: int | None) -> AuditReport:
    report = _report(root)
    report.similar_images = [
        SimilarImagePair(_side(root, f"logo{index}"), _side(root, f"logo{index}_new"), index)
        for index in range(pairs)
    ]
    report.similar_compared_count = compared
    return report


def _text(render, *args, **kwargs) -> str:
    stream = io.StringIO()
    render(*args, Console(file=stream, width=200, color_system=None), **kwargs)
    return stream.getvalue()


def test_text_report_lists_similar_pairs(tmp_path):
    report = _similar_report(tmp_path, pairs=1, compared=2)

    text = _text(render_text_report, report)

    assert "Similar pairs: 1 (2 PNG image sets compared)" in text
    assert "Similar Images (review manually)" in text
    assert "logo0" in text
    assert "logo0_new" in text
    assert str(Path("Assets.xcassets/logo0.imageset/logo0@2x.png")) in text
    assert "32x32" in text
    assert "never fails --fail-on" in text


def test_text_report_with_the_check_on_and_no_pairs(tmp_path):
    text = _text(render_text_report, _similar_report(tmp_path, pairs=0, compared=0))

    assert "Similar pairs: 0 (0 PNG image sets compared)" in text
    assert "Similar Images" not in text


def test_text_report_with_the_check_off(tmp_path):
    text = _text(render_text_report, _similar_report(tmp_path, pairs=0, compared=None))

    assert "Similar" not in text


@pytest.mark.parametrize(
    ("pairs", "compared", "row", "section"),
    [(1, 2, True, True), (0, 3, True, False), (0, None, False, False)],
    ids=["on_with_pairs", "on_without_pairs", "off"],
)
def test_markdown_similar_images(tmp_path, pairs, compared, row, section):
    markdown = render_markdown_summary(_similar_report(tmp_path, pairs=pairs, compared=compared))

    assert (f"| Similar image pairs (review) | {pairs} |" in markdown) is row
    assert ("### Similar images (review manually)" in markdown) is section
    if section:
        assert (
            "- distance 0: `logo0` (`Assets.xcassets/logo0.imageset/logo0@2x.png`, 32x32) and "
            "`logo0_new` (`Assets.xcassets/logo0_new.imageset/logo0_new@2x.png`, 32x32)"
        ) in markdown


def test_markdown_similar_images_are_truncated(tmp_path, monkeypatch):
    monkeypatch.setattr(reporting, "MARKDOWN_LIST_LIMIT", 1)

    markdown = render_markdown_summary(_similar_report(tmp_path, pairs=3, compared=6))

    assert "- distance 0: `logo0`" in markdown
    assert "`logo1`" not in markdown
    assert markdown.endswith("- …and 2 more (see the JSON report)\n")


def _bracketed_report(root: Path) -> tuple[AuditReport, RemovalPlan]:
    # A `provides-namespace` folder `x[` holding `]y.imageset` is the asset `x[/]y`;
    # unescaped, Rich reads `[/]` as a closing tag and raises MarkupError.
    catalog = root / "[bold]" / "Assets.xcassets"
    imageset = catalog / "x[" / "]y.imageset"
    other = catalog / "[i]z.imageset"
    report = AuditReport(
        xcassets_paths=[catalog],
        source_path=root,
        total_assets=2,
        used_assets_count=0,
        issues=[AssetIssue("x[/]y", IssueType.MISSING_FILE, "missing [red]a.png", imageset)],
        duplicate_images=[DuplicateImage("abc", 10, [imageset / "]y.png", other / "z.png"])],
        similar_images=[
            SimilarImagePair(
                SimilarImage("x[/]y", imageset, imageset / "]y@2x.png", 8, 8),
                SimilarImage("[i]z", other, other / "z@2x.png", 8, 8),
                1,
            )
        ],
        similar_compared_count=2,
    )
    return report, RemovalPlan([RemovalCandidate("x[/]y", imageset, 10)])


def test_text_report_prints_bracketed_names_and_paths_literally(tmp_path):
    report, _plan = _bracketed_report(tmp_path)

    text = _text(render_text_report, report)

    assert "x[/]y" in text  # issues and similar tables
    assert "[i]z" in text
    assert "missing [red]a.png" in text
    assert str(Path("[bold]/Assets.xcassets")) in text  # summary panel
    assert str(Path("x[/]y.imageset/]y.png")) in text  # duplicates table
    assert str(Path("x[/]y.imageset/]y@2x.png")) in text  # similar table


def test_clean_report_prints_bracketed_names_and_paths_literally(tmp_path):
    report, plan = _bracketed_report(tmp_path)

    text = _text(render_clean_report, plan, report, applied=False)

    assert "x[/]y" in text
    assert str(Path("[bold]/Assets.xcassets/x[/]y.imageset")) in text


@pytest.mark.parametrize(("pairs", "shown"), [(2, True), (0, False)])
def test_clean_report_mentions_similar_pairs_only_when_found(tmp_path, pairs, shown):
    report = _similar_report(tmp_path, pairs=pairs, compared=4)

    text = _text(render_clean_report, RemovalPlan([]), report, applied=False)

    assert ("2 similar image pair(s) to review" in text) is shown
    assert ("asset-guard audit --similar-images" in text) is shown

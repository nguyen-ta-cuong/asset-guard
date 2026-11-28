# asset-guard

A Python (3.12+) CLI that keeps Xcode asset catalogs (`.xcassets`) lean. It finds
**unused**, **duplicate**, and **broken** image assets, and can **remove unused image sets
before you build**. It is designed to run in GitHub Actions, Jenkins, or any other CI.

---

## Features

- **Unused assets:** finds image sets that nothing references. Detection is
  conservative, so `clean` does not delete images that are in use. It checks:
  - every string literal in Swift and Objective-C (`UIImage(named:)`, `Image("…")`,
    enums, constants, SwiftGen, R.swift),
  - dynamic names (`"icon_\(i)"`, `@"icon_%d"`),
  - Xcode 15+ generated symbols (`Image(.logo)`, `UIImage.logo`, `ImageResource.logo`),
  - folders with **Provides Namespace** ticked: the asset is named `onboarding/hero`, and
    `Image("onboarding/hero")`, a concatenated prefix (`folder + "/hero"`), and the
    generated symbol (`Image(.Onboarding.hero)` or `Image(.onboardingHero)`) all count,
  - storyboard/XIB attributes and plist strings.
- **Remove unused assets:** `asset-guard clean` shows what it would delete; `--apply`
  deletes whole `.imageset` folders. It refuses to run when the catalogs have
  uncommitted git changes, so every deletion can be reverted.
- **Duplicate images:** finds byte-identical files across image sets and reports the
  wasted space. Duplicates are reported, never auto-deleted.
- **Similar images (opt-in):** `--similar-images` lists PNGs in different image sets that
  look the same but are not byte-identical. The target is a re-export at the same pixel
  size (exported twice, re-compressed, or converted to a palette); matches across scales
  are best-effort. It is a review list: it never fails `--fail-on` and nothing is
  removed. Added after v0.1.0.
- **Broken image sets:** invalid or missing `Contents.json`, missing files, missing
  `@2x`/`@3x`, vectors with an explicit scale, and duplicate asset names.
- **Built for CI:** `--fail-on unused,duplicates,broken`, `--report-json`,
  `--summary-file` (GitHub step summary), meaningful exit codes, a GitHub Action, and a
  Jenkins example. See **[docs/ci.md](https://github.com/nguyen-ta-cuong/asset-guard/blob/main/docs/ci.md)**.
- **Multiple catalogs:** discovers every `.xcassets` in the project (app, widgets,
  local packages) and skips `Pods`, `.build`, `DerivedData`, and `Carthage`.

---

## Quick start

```bash
# Run directly without installing (requires uv)
uvx asset-guard audit /path/to/MyApp

# Or install globally
uv tool install asset-guard   # or: pip install asset-guard

# Dry run: list unused image sets that would be removed
asset-guard clean /path/to/MyApp

# Delete them (requires committed, clean catalogs, or pass --force)
asset-guard clean /path/to/MyApp --apply

# CI gate: exit 1 if unused or duplicate images exist, and save a JSON report
asset-guard audit . --fail-on unused,duplicates --report-json asset-guard.json

# Also list look-alike PNGs (re-exports) for a human to review (after v0.1.0)
asset-guard audit /path/to/MyApp --similar-images
```

Try it on the bundled sample project:
`uv run asset-guard audit examples/SampleApp --similar-images`.

### Configuration (optional)

`.asset-guard.toml` in the project root:

```toml
ignore = ["seasonal_*"]        # asset-name globs that are never reported or removed
                               # (namespaced assets need the folder: "onboarding/*")
exclude-dirs = ["Generated"]   # extra source dirs to skip
expected-scales = ["2x", "3x"] # required bitmap scales
scan-interface-builder = true
similar-images = false         # true = always run --similar-images (review-only)
similar-threshold = 10         # differing fingerprint bits allowed: 0 strictest, 64 max
```

### CI

```yaml
# GitHub Actions
- uses: nguyen-ta-cuong/asset-guard@v0.1.0
  with:
    command: clean
    apply: "true"
```

See [docs/ci.md](https://github.com/nguyen-ta-cuong/asset-guard/blob/main/docs/ci.md) for PR checks, release builds, the Jenkins pipeline, exit
codes, and the git safety check.

---

## Development

Requirements: **Python** `>= 3.12` and **[uv](https://docs.astral.sh/uv/)**.

```bash
git clone https://github.com/nguyen-ta-cuong/asset-guard.git
cd asset-guard
make dev      # create .venv with pytest, ruff, ty
make lint     # ruff format check + ruff check + ty
make test     # pytest with coverage gate
uv run asset-guard --help
```

See [AGENTS.md](https://github.com/nguyen-ta-cuong/asset-guard/blob/main/AGENTS.md) for the module layout, conventions, and safety rules.

---

## Roadmap

1. **Asset-level duplicate grouping & local-only `dedupe`** — Group duplicates where all
   scales of set A match set B, with an opt-in local command that safely rewrites references.
2. **Richer CI report formats** — SARIF (for GitHub Code Scanning annotations on PRs) and
   JUnit XML (for Jenkins test reports), wired through `reporting.py` and `_write_outputs`.
3. **Broader catalog coverage** — Extend `catalog.py` to `.colorset` and `.symbolset`.

---

## License

MIT — see [LICENSE](https://github.com/nguyen-ta-cuong/asset-guard/blob/main/LICENSE).

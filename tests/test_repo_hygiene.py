"""Repository hygiene: privacy guardrails, license line, README disclaimer, runtime deps."""

import re
import sys
from pathlib import Path

from conftest import FORBIDDEN_WORDS

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}
TEXT_SUFFIXES = {".py", ".md", ".toml", ".csv", ".json", ".txt", ".html", ".cfg", ".ini", ""}


def repo_files():
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or any(part in SKIP_DIRS or part.endswith(".egg-info") for part in path.parts):
            continue
        yield path


def test_no_forbidden_words_anywhere_in_repo():
    hits = []
    for path in repo_files():
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in {".gitignore", "LICENSE"}:
            continue
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        for word in FORBIDDEN_WORDS:
            if word in text:
                hits.append((str(path.relative_to(ROOT)), word))
    assert hits == []


def test_license_copyright_line():
    text = (ROOT / "LICENSE").read_text()
    assert text.startswith("MIT License")
    assert "Copyright (c) 2026 Discussions LLC" in text


def test_readme_disclaimer_and_sections():
    text = (ROOT / "README.md").read_text()
    assert ("All sample logs and station names in this repository are 100% synthetically "
            "generated for demonstration and testing.") in text
    for heading in ("## Quickstart", "## Design principles", "## Roadmap", "## Sample output"):
        assert heading in text
    assert "docs/report-preview.png" in text and (ROOT / "docs" / "report-preview.png").is_file()


def test_no_runtime_dependencies_declared():
    text = (ROOT / "pyproject.toml").read_text()
    assert re.search(r"^dependencies = \[\]$", text, re.M)
    assert 'dev = ["pytest>=7"]' in text
    assert 'requires-python = ">=3.10"' in text
    assert 'plc-alarm-triage = "plc_alarm_triage.cli:main"' in text


def test_package_imports_only_stdlib():
    stdlib = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None
    imported = set()
    for path in (ROOT / "src" / "plc_alarm_triage").glob("*.py"):
        for line in path.read_text().splitlines():
            m = re.match(r"^\s*(?:from|import)\s+([A-Za-z_][\w]*)", line)
            if m and not line.lstrip().startswith("from ."):
                imported.add(m.group(1))
    imported.discard("plc_alarm_triage")
    if stdlib is not None:
        assert imported <= stdlib, imported - stdlib
    assert imported  # sanity: the scan found imports


def test_sample_output_dir_is_concise():
    names = sorted(p.name for p in (ROOT / "examples" / "sample_output").iterdir())
    assert names == ["summary.md"]

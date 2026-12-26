"""CI's dependency audit passes over CVE-2026-137940 (Pillow's ImageMath can crash the process)
because nothing here uses ImageMath. Remove the exception there, and this file, once a Pillow
release fixes it.
"""

from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_nothing_uses_imagemath():
    found = [
        str(path.relative_to(ROOT))
        for folder in ("apps", "config", "chatengine")
        for path in (ROOT / folder).rglob("*.py")
        if "ImageMath" in path.read_text(encoding="utf-8")
    ]
    assert found == []

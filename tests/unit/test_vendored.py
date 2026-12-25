"""S5: vendored browser files match their hashes, and no page loads anything from a CDN."""

import hashlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LISTED = dict(
    (path, digest)
    for digest, path in re.findall(
        r"^([0-9a-f]{64})  (\S+)$", (ROOT / "VENDORED.md").read_text(), re.MULTILINE
    )
)
# An element that makes the browser fetch something from another host.
EXTERNAL = re.compile(
    r"""<(?:script|link|img|iframe|source)\b[^>]*?\b(?:src|href)\s*=\s*["']?\s*(?:https?:)?//""",
    re.IGNORECASE,
)


def test_every_vendored_file_is_listed_with_its_hash():
    on_disk = {
        file.relative_to(ROOT).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
        for pattern in ("apps/*/static/*/vendor/*", "static/*/vendor/*")
        for file in ROOT.glob(pattern)
    }
    assert on_disk == LISTED


def test_the_expected_libraries_and_their_licences_are_there():
    names = {Path(path).name for path in LISTED}
    assert names >= {
        "vue.runtime.global.prod.js",
        "vue-flow-core.iife.js",
        "style.css",
        "theme-default.css",
        "htmx.min.js",
        "LICENSE.vue",
        "LICENSE.vue-flow",
        "LICENSE.htmx",
    }


def test_no_template_loads_from_another_host():
    templates = [*ROOT.glob("apps/**/templates/**/*.html"), *ROOT.glob("templates/**/*.html")]
    offenders = [str(t.relative_to(ROOT)) for t in templates if EXTERNAL.search(t.read_text())]
    assert offenders == []


@pytest.mark.parametrize(
    "tag",
    [
        '<script src="https://unpkg.com/vue"></script>',
        '<link rel="stylesheet" href="//cdn.jsdelivr.net/x.css">',
        "<img\n  alt='' src=http://example.com/pixel.gif>",
    ],
)
def test_the_template_scan_catches_a_cdn(tag):
    assert EXTERNAL.search(tag)


def test_the_template_scan_allows_static_files_and_links():
    assert not EXTERNAL.search("<script src=\"{% static 'flows/editor.js' %}\"></script>")
    assert not EXTERNAL.search('<a href="https://kingheavyequipment.com/privacy">Privacy</a>')

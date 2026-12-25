"""S3: each import-linter contract really fails on the import it forbids."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LINT_IMPORTS = str(Path(sys.executable).with_name("lint-imports"))


@pytest.fixture
def tree(tmp_path):
    for name in ("apps", "chatengine", "config"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    return tmp_path


def lint(tree):
    return subprocess.run(  # noqa: S603
        [LINT_IMPORTS, "--no-cache"], cwd=tree, capture_output=True, text=True
    )


def test_the_contracts_hold(tree):
    run = lint(tree)
    assert run.returncode == 0, run.stdout


@pytest.mark.parametrize(
    ("module", "line"),
    [
        ("chatengine/bad.py", "import django"),
        ("chatengine/bad.py", "from apps.accounts import models"),
        ("apps/leads/bad.py", "from apps.messaging import providers"),
        ("apps/imports/bad.py", "from apps.consent import services"),
        ("apps/core/normalize.py", "from django.utils import timezone"),
    ],
)
def test_a_forbidden_import_breaks_the_build(tree, module, line):
    (tree / module).write_text(line + "\n")
    run = lint(tree)
    assert run.returncode != 0
    assert "Broken contracts" in run.stdout, run.stdout + run.stderr

"""Spec: pyproject.toml's [project].version and agent_cost.__version__ must
agree, and both must read "0.6.0" for this change (Python 3.9 and 3.10
support is dropped -- requires-python becomes >=3.11, so it bumps the minor
version). A broken implementation would bump one file but not the other, or
forget the bump entirely.

Uses a plain regex instead of tomllib/tomli: this repo is dependency-free
by design (pyproject.toml's own dependencies = []) and the regex
keeps this test independent of the TOML parser.
"""

import re
from pathlib import Path

import agent_cost

PYPROJECT_PATH = Path(__file__).resolve().parent.parent / "pyproject.toml"


def _pyproject_version() -> str:
    text = PYPROJECT_PATH.read_text()
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"\s*$', text)
    assert match, "pyproject.toml must declare a top-level version = \"...\""
    return match.group(1)


def test_pyproject_version_matches_package_version():
    assert _pyproject_version() == agent_cost.__version__


def test_version_is_0_5_2():
    assert agent_cost.__version__ == "0.6.0"
    assert _pyproject_version() == "0.6.0"

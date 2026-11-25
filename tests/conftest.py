from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
HOUSES = ROOT / "houses"
EXAMPLE = HOUSES / "example.yaml"


@pytest.fixture
def home_raw():
    """The example configuration as a plain dict, to change in a test."""
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


@pytest.fixture
def write_config(tmp_path):
    """Write a configuration dict to a temporary file and return its path."""

    def write(raw):
        path = tmp_path / "home.yaml"
        path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        return path

    return write

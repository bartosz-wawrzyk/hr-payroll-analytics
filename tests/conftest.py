"""Fixtures for every test."""

import pytest

from src.etl import command


@pytest.fixture(autouse=True)
def log_dir(tmp_path, monkeypatch):
    """Tests of the commands must not write to the real logs/ folder."""
    folder = tmp_path / "logs"
    monkeypatch.setattr(command, "LOG_DIR", folder)
    return folder

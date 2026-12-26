"""Keep every test away from the real home folder, rules, history and environment settings."""
import os

import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def isolated_user_data(tmp_path_factory, monkeypatch):
    data = tmp_path_factory.mktemp("sortsense_home")
    monkeypatch.setattr(settings, "rules_file", data / "rules.json")
    monkeypatch.setattr(settings, "history_file", data / "history.json")
    monkeypatch.setattr(settings, "enable_ai", False)
    if "SORTSENSE_WATCHED_DIR" not in os.environ:
        (data / "Downloads").mkdir()
        monkeypatch.setenv("SORTSENSE_WATCHED_DIR", str(data / "Downloads"))

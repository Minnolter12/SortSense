"""Keep every test away from the real home folder, rules, history and environment settings."""
import os
import tempfile

import pytest

# Before app.config is imported: the developer's own saved settings must not reach the tests
os.environ["SORTSENSE_SETTINGS_FILE"] = os.path.join(tempfile.mkdtemp(prefix="sortsense_tests_"), "settings.json")

from app.config import ENV_NAMES, settings  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_user_data(tmp_path_factory, monkeypatch):
    data = tmp_path_factory.mktemp("sortsense_home")
    monkeypatch.setattr(settings, "rules_file", data / "rules.json")
    monkeypatch.setattr(settings, "history_file", data / "history.json")
    monkeypatch.setattr(settings, "state_file", data / "state.json")
    monkeypatch.setenv("SORTSENSE_SETTINGS_FILE", str(data / "settings.json"))
    monkeypatch.setattr(settings, "enable_ai", False)
    saved = {name: getattr(settings, name) for name in ENV_NAMES}
    if "SORTSENSE_WATCHED_DIR" not in os.environ:
        (data / "Downloads").mkdir()
        monkeypatch.setenv("SORTSENSE_WATCHED_DIR", str(data / "Downloads"))
    yield
    for name, value in saved.items():  # undo whatever settings.save() changed
        setattr(settings, name, value)
    settings._chosen.clear()

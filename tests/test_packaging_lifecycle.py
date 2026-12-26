"""
Tests for packaging lifecycle, shutdown reliability, resource paths, and first-run dialog.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from app.resources import get_base_dir, get_resource_path


class TestPackagingLifecycle:
    def test_icon_assets_exist_and_are_valid(self):
        ico = get_resource_path("assets/icon.ico")
        png = get_resource_path("assets/icon.png")

        assert ico.exists(), f"Missing {ico}"
        assert png.exists(), f"Missing {png}"

        with Image.open(png) as img:
            assert img.size == (512, 512)
            assert img.format == "PNG"

        with Image.open(ico) as img:
            assert img.format == "ICO"

    def test_resource_path_resolution_dev_vs_frozen(self, monkeypatch, tmp_path):
        # 1. Dev mode (not frozen)
        monkeypatch.delattr(sys, "frozen", raising=False)
        monkeypatch.delattr(sys, "_MEIPASS", raising=False)
        base_dev = get_base_dir()
        assert (base_dev / "app").exists()

        # 2. Frozen mode (PyInstaller simulation)
        fake_meipass = tmp_path.resolve()
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(fake_meipass), raising=False)

        frozen_path = get_resource_path("assets/icon.ico")
        assert frozen_path == fake_meipass / "assets" / "icon.ico"

    def test_on_closing_protocol_stops_engine_cleanly(self):
        from app.gui import SortSenseApp

        app = SortSenseApp.__new__(SortSenseApp)
        app._is_shutting_down = False
        app.engine = MagicMock()
        mock_destroy = MagicMock()
        app.destroy = mock_destroy

        assert app._is_shutting_down is False
        app._on_closing()

        assert app._is_shutting_down is True
        app.engine.stop.assert_called_once_with(timeout=1.0)
        mock_destroy.assert_called_once()

    def test_first_run_marker_creation(self, tmp_path):
        marker = tmp_path / ".first_run_completed"
        assert not marker.exists()

        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("SortSense first run completed", encoding="utf-8")

        assert marker.exists()
        assert "first run completed" in marker.read_text(encoding="utf-8")

    def test_smoke_test_does_not_modify_user_home_sortsense(self, tmp_path, monkeypatch):
        from sortsense import run_smoke_test

        fake_home = tmp_path / "fake_user_home"
        fake_home.mkdir()
        fake_sortsense = fake_home / ".sortsense"
        fake_sortsense.mkdir()
        canary_rule = fake_sortsense / "rules.json"
        canary_rule.write_text('[{"canary": true}]', encoding="utf-8")

        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.setenv("HOME", str(fake_home))

        exit_code = run_smoke_test()
        assert exit_code == 0
        assert canary_rule.read_text(encoding="utf-8") == '[{"canary": true}]', "Smoke test modified user rules.json!"

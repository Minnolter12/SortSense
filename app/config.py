"""
SortSense configuration.

Each value comes from the first of these that provides one:
  1. a SORTSENSE_* environment variable (or its legacy FILEMIND_* name)
  2. the settings file written by the app (~/.sortsense/settings.json)
  3. the built-in default
"""

import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from app.storage import read_json_object, write_json

_TRUE, _FALSE = ("1", "true", "yes", "on"), ("0", "false", "no", "off")


def _env(*names: str) -> str | None:
    """First non-blank environment variable among *names*."""
    for name in names:
        if value := os.getenv(name, "").strip():
            return value
    return None


def _data_file(variable: str, name: str) -> Path:
    return Path(_env(variable) or Path.home() / ".sortsense" / name).expanduser()


def settings_file() -> Path:
    return _data_file("SORTSENSE_SETTINGS_FILE", "settings.json")


# What the app may save, and the environment variables that take precedence.
ENV_NAMES: dict[str, tuple[str, ...]] = {
    "enable_ai": ("SORTSENSE_ENABLE_AI",),
    "auto_organize": ("SORTSENSE_AUTO_ORGANIZE",),
    "ocr": ("SORTSENSE_OCR",),
    "ollama_host": ("SORTSENSE_OLLAMA_HOST", "FILEMIND_OLLAMA_HOST"),
    "gemma_model": ("SORTSENSE_GEMMA_MODEL", "FILEMIND_GEMMA_MODEL"),
    "confidence_threshold": ("SORTSENSE_CONFIDENCE_THRESHOLD", "FILEMIND_CONFIDENCE_THRESHOLD"),
    "sorted_base_dir": ("SORTSENSE_SORTED_DIR", "FILEMIND_SORTED_DIR"),
    "watch_dirs": ("SORTSENSE_WATCHED_DIR", "FILEMIND_WATCHED_DIR"),
}


def _resolve_env_bool(name: str, default: bool) -> bool:
    raw = (_env(name) or "").lower()
    return True if raw in _TRUE else False if raw in _FALSE else default


def _resolve_env_float(primary: str, fallback: str, default: float) -> float:
    try:
        return float(_env(primary, fallback) or default)
    except ValueError:
        return default


def _resolve_start_month() -> int:
    raw = _env("SORTSENSE_ACADEMIC_YEAR_START_MONTH") or ""
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= 12 else 8


def _absolute(value: Any) -> Path:
    path = Path(str(value).strip()).expanduser()
    if not str(value).strip() or not path.is_absolute():
        raise ValueError(f"'{value}' is not a full folder path")
    return path


class Settings(BaseModel):
    model_config = ConfigDict(validate_assignment=False)

    # Optional local AI (Ollama/Gemma). Off by default: nothing AI-related is imported,
    # contacted or shown as missing unless the user turns this on.
    enable_ai: bool = Field(default_factory=lambda: _resolve_env_bool("SORTSENSE_ENABLE_AI", False))

    # Move confidently classified files automatically. False sends everything to review.
    auto_organize: bool = Field(default_factory=lambda: _resolve_env_bool("SORTSENSE_AUTO_ORGANIZE", True))

    # Read scanned PDFs and photos of documents (offline)
    ocr: bool = Field(default_factory=lambda: _resolve_env_bool("SORTSENSE_OCR", True))

    # Base URL of the local Ollama instance
    ollama_host: str = Field(default_factory=lambda: _env(*ENV_NAMES["ollama_host"]) or "http://localhost:11434")

    # Ollama model tag used for classification
    gemma_model: str = Field(default_factory=lambda: _env(*ENV_NAMES["gemma_model"]) or "gemma4:e4b")

    # Seconds to wait for a Gemma response before falling back to deterministic mode
    ollama_timeout: float = Field(
        default_factory=lambda: _resolve_env_float("SORTSENSE_OLLAMA_TIMEOUT", "FILEMIND_OLLAMA_TIMEOUT", 120.0))

    # Minimum score to accept a classification result
    confidence_threshold: float = Field(
        default_factory=lambda: _resolve_env_float(*ENV_NAMES["confidence_threshold"], 0.85))

    # Default output folder for sorted files
    sorted_base_dir: Path = Field(
        default_factory=lambda: Path(_env(*ENV_NAMES["sorted_base_dir"]) or Path.home() / "Documents" / "Sorted"))

    # Folders to watch. None: SORTSENSE_WATCHED_DIR, or the browsers' download folders.
    watch_dirs: list[Path] | None = None

    # Academic year configuration (default starts in August, month 8)
    academic_year_start_month: int = Field(default_factory=_resolve_start_month)

    # Where rules, history and the review queue are kept
    rules_file: Path = Field(default_factory=lambda: _data_file("SORTSENSE_RULES_FILE", "rules.json"))
    history_file: Path = Field(default_factory=lambda: _data_file("SORTSENSE_HISTORY_FILE", "history.json"))
    state_file: Path = Field(default_factory=lambda: _data_file("SORTSENSE_STATE_FILE", "state.json"))

    # Default organization mode: "hybrid", "ai_directed", or "manual_destination"
    default_organization_mode: str = Field(default_factory=lambda: os.getenv("SORTSENSE_DEFAULT_MODE", "hybrid"))

    _chosen: set[str] = PrivateAttr(default_factory=set)  # changed by the user since launch

    @field_validator("confidence_threshold")
    @classmethod
    def _in_range(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("confidence_threshold must be between 0 and 1")
        return value

    @field_validator("ollama_host")
    @classmethod
    def _is_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("ollama_host must start with http:// or https://")
        return value

    @field_validator("gemma_model")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("gemma_model must not be empty")
        return value.strip()

    @classmethod
    def load(cls) -> "Settings":
        """Environment, then the settings file, then defaults. An invalid saved value is ignored."""
        values: dict[str, Any] = {}
        for name, value in read_json_object(settings_file()).items():
            if name not in ENV_NAMES or value is None or _env(*ENV_NAMES[name]):
                continue
            try:
                values[name] = cls._checked(name, value)
            except ValueError:
                continue
        try:
            return cls(**values)
        except ValueError:  # an unusable environment value must not stop the app from opening
            return cls(**{**values, "confidence_threshold": 0.85, "ollama_host": "http://localhost:11434"})

    @classmethod
    def _checked(cls, name: str, value: Any) -> Any:
        if name == "sorted_base_dir":
            value = _absolute(value)
        elif name == "watch_dirs" and value is not None:
            if isinstance(value, (str, Path)) or not value:
                raise ValueError("watch_dirs must be a list of folders")
            value = list(dict.fromkeys(_absolute(v) for v in value))
        return getattr(cls(**{name: value}), name)

    def save(self, **changes: Any) -> None:
        """
        Validate and apply *changes*, and remember them for the next launch.
        Raises ValueError without changing anything when a value is not acceptable.
        """
        if unknown := set(changes) - set(ENV_NAMES):
            raise ValueError(f"Unknown setting: {', '.join(sorted(unknown))}")
        checked = {name: self._checked(name, value) for name, value in changes.items()}
        path = settings_file()
        saved = read_json_object(path)
        for name, value in checked.items():
            saved[name] = (str(value) if isinstance(value, Path)
                           else [str(v) for v in value] if isinstance(value, list) else value)
        write_json(path, saved)
        for name, value in checked.items():
            setattr(self, name, value)
            self._chosen.add(name)

    @staticmethod
    def env_override(name: str) -> str | None:
        """The environment variable that will replace this setting at the next launch, if any."""
        return next((n for n in ENV_NAMES[name] if _env(n)), None)

    @property
    def folder_roots(self) -> list[Path]:
        """
        Places searched for the user's existing folders.

        SORTSENSE_FOLDER_ROOTS (separated by ';' on Windows, ':' elsewhere) replaces the
        defaults. The sorted output directory is always included.
        """
        raw = _env("SORTSENSE_FOLDER_ROOTS")
        if raw:
            roots = [Path(p.strip()).expanduser() for p in raw.split(os.pathsep) if p.strip()]
        else:
            home = Path.home()
            roots = [home / "Documents", home / "Desktop",
                     home / "OneDrive" / "Documents", home / "OneDrive" / "Desktop"]
        return [self.sorted_base_dir, *roots]

    @property
    def watched_dirs(self) -> set[Path]:
        """The user's choice, else the environment variable, else every browser's download folder."""
        override = None if "watch_dirs" in self._chosen else _env(*ENV_NAMES["watch_dirs"])
        if override:
            return {Path(p.strip()).expanduser().resolve() for p in override.split(os.pathsep) if p.strip()}
        if self.watch_dirs:
            return {p.expanduser().resolve() for p in self.watch_dirs}
        from app.browser_paths import get_browser_download_dirs

        return get_browser_download_dirs()


# Singleton — import this everywhere instead of instantiating Settings directly
settings = Settings.load()

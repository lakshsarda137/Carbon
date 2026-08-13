"""Settings, read from the environment and an optional .env file."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The frontier tier of the current generation. Layout adjudication is the one
# judgement in the pipeline that geometry cannot make, it runs at most a handful
# of times per capture, and a wrong answer restructures the user's document --
# so it is worth the best model available. Override with OPENAI_VLM_MODEL.
DEFAULT_MODEL = "gpt-5.6-sol"


# Where a packaged copy looks for its credentials. The bundle deliberately does
# not carry a `.env` -- it is built from a checkout that has the builder's own
# API key in it, and an app is a thing you hand to someone else. A checkout still
# reads its own `.env`, so running from source is unchanged.
USER_ENV = Path.home() / "Library/Application Support/Switch/.env"


def load_env(path: Path | None = None) -> None:
    """Populate os.environ from a .env file, without overriding real env vars.

    The user's own file wins over anything beside the code, so a packaged copy
    and a checkout can hold different keys on one machine.
    """
    for candidate in ([path] if path else [USER_ENV, ROOT / ".env"]):
        if candidate.exists():
            _read_env(candidate)


def _read_env(path: Path) -> None:
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        load_env()
        self.api_key = os.environ.get("OPENAI_API_KEY", "")
        self.base_url = os.environ.get("OPENAI_BASE_URL") or None
        self.model = os.environ.get("OPENAI_VLM_MODEL") or DEFAULT_MODEL
        # gpt-4o is the value the example file shipped with and predates the
        # models this uses; treat it as unset rather than silently downgrading.
        if self.model.startswith("gpt-4"):
            self.model = DEFAULT_MODEL
        self.max_calls = _int("SWITCH_VLM_MAX_CALLS", 4)
        self.timeout = float(os.environ.get("SWITCH_VLM_TIMEOUT", "12"))
        self.log_path = Path(
            os.environ.get("SWITCH_LOG", str(Path.home() / "Library/Logs/switch.log"))
        )
        # How many recent copies the menu bar item offers. See `history.py`:
        # kept in memory, and only for captures the user asked for.
        self.history = _int("SWITCH_HISTORY", 15)
        # How wide a padded table may be in the message form. Measured
        # 2026-08-13 by sending a ruler inside a same-width block: WhatsApp on
        # a Mac wrapped after 90 characters, so 88 leaves a character or two of
        # margin. It is the *bubble's* maximum, which scales with the window,
        # so a much narrower window needs a lower value -- hence the override.
        # Being under costs a table some height; being over costs it its
        # alignment, which is the only thing the block is for.
        self.message_width = _int("SWITCH_MESSAGE_WIDTH", 88)

    @property
    def can_infer(self) -> bool:
        return bool(self.api_key)


SETTINGS = Settings()

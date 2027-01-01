"""Settings read from the environment. Secrets never live in the code."""
import os
from pathlib import Path

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ravenhall:ravenhall@localhost:5432/ravenhall")
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"
AI_MODEL = os.environ.get("AI_MODEL", "claude-opus-5-6")


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))  # uploads and previews
INBOX_DIR = Path(os.environ.get("INBOX_DIR", "/inbox"))  # the "footage" folder on the person's computer, read only
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")


def ai_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))

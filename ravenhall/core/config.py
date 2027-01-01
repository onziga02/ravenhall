"""Settings read from the environment. Secrets never live in the code."""
import hashlib
import hmac
import os
from pathlib import Path

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ravenhall:ravenhall@localhost:5432/ravenhall")
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
LINK_KEY = hmac.new(SECRET_KEY.encode(), b"browser-link", hashlib.sha256).hexdigest()  # link.ps1 works out the same key
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"
AI_MODEL = os.environ.get("AI_MODEL", "claude-opus-5-6")


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))  # uploads and previews
INBOX_DIR = Path(os.environ.get("INBOX_DIR", "/inbox"))  # the "footage" folder on the person's computer, read only
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")


def ai_available() -> bool:
    from . import db
    with db.tx() as c:
        return bool(db.secret(c, "ANTHROPIC_API_KEY"))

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
GOOGLE_LIGHT = os.environ.get("GOOGLE_LIGHT", "gemini-3.5-flash-lite")  # reads rules, picks moments, writes captions
GOOGLE_STRONG = os.environ.get("GOOGLE_STRONG", "gemini-3.8-flash")  # the final check of each clip
GOOGLE_BACKUP = os.environ.get("GOOGLE_BACKUP", "gemini-3.6-flash")  # takes over when that one is overloaded
GOOGLE_LIGHT_A_DAY, GOOGLE_STRONG_A_DAY = 500, 20  # free requests a day, as seen in December 2026


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))  # uploads and previews
INBOX_DIR = Path(os.environ.get("INBOX_DIR", "/inbox"))  # the "footage" folder on the person's computer, read only
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")


def ai_key(c):
    """Which AI does the thinking, and its key. Google's free one is used when both are set."""
    from . import db
    for who, name in (("google", "GEMINI_API_KEY"), ("claude", "ANTHROPIC_API_KEY")):
        if key := db.secret(c, name):
            return who, key
    return None, ""


def ai_available() -> bool:
    from . import db
    with db.tx() as c:
        return bool(ai_key(c)[0])

"""Settings read from the environment. Secrets never live in the code."""
import os

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ravenhall:ravenhall@localhost:5432/ravenhall")
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"
AI_MODEL = os.environ.get("AI_MODEL", "claude-opus-5-6")


def ai_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))

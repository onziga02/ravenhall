import os
import subprocess

os.environ.setdefault("DATABASE_URL", "postgresql://postgres@localhost:5544/rh_test")
os.environ["DASHBOARD_PASSWORD"] = "correct-horse-battery"
os.environ["SECRET_KEY"] = "t" * 40
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("GEMINI_API_KEY", None)

import pytest
from ravenhall.core import db
from ravenhall.media import ff


@pytest.fixture(autouse=True)
def clean():
    assert "test" in os.environ["DATABASE_URL"], "tests erase the database"
    with db.tx() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db.init()


def pytest_sessionfinish():
    db.close()


@pytest.fixture(scope="session")
def tall(tmp_path_factory):
    p = tmp_path_factory.mktemp("t") / "tall.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=1080x1920:r=5:d=40", "-f", "lavfi", "-i", "sine=d=40", "-g", "5",
                    "-c:v", "libx264", "-preset", "ultrafast", str(p)], check=True)
    return p


@pytest.fixture(autouse=True)
def quick(request, monkeypatch, tall):
    """One test renders for real. The others cut a ready-made vertical video to length, which is far quicker."""
    if "real" in request.keywords:
        return
    monkeypatch.setattr(ff, "vertical", lambda src, dst, start, end, ass, layout: subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-t", str(end - start), "-i", str(tall), "-c", "copy", str(dst)], check=True))

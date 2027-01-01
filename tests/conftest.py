import os

os.environ.setdefault("DATABASE_URL", "postgresql://postgres@localhost:5544/rh_test")
os.environ["DASHBOARD_PASSWORD"] = "correct-horse-battery"
os.environ["SECRET_KEY"] = "t" * 40
os.environ.pop("ANTHROPIC_API_KEY", None)

import pytest
from ravenhall.core import db


@pytest.fixture(autouse=True)
def clean():
    assert "test" in os.environ["DATABASE_URL"], "tests erase the database"
    with db.tx() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db.init()


def pytest_sessionfinish():
    db.close()

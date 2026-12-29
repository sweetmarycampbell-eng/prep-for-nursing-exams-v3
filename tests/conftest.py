import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


@pytest.fixture
def app(tmp_path):
    os.environ["FLASK_ENV"] = "development"
    from app import create_app

    application = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret-key-with-at-least-32-characters",
        "DATABASE": str(tmp_path / "test.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "FLASK_ENV": "development",
        "RATELIMIT_ENABLED": False,
        "WTF_CSRF_ENABLED": False,
    })
    yield application


@pytest.fixture
def client(app):
    return app.test_client()

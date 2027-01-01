import os
import secrets
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


def _secret():
    if os.getenv("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = BASE / "config" / "secret.key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()


class Config:
    SECRET_KEY = _secret()
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL", f"sqlite:///{BASE/'database'/'nvm.db'}")
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"timeout": 30}} \
        if SQLALCHEMY_DATABASE_URI.startswith("sqlite") else {}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
    MAX_CONTENT_LENGTH = 1024 * 1024
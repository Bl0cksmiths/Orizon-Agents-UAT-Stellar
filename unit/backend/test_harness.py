"""The specs run against the backend checkout, offline."""

from app.config import settings


def test_the_backend_under_test_is_the_named_checkout():
    import app

    from pathlib import Path

    assert (Path(next(iter(app.__path__))) / "main.py").is_file()


def test_settings_are_neutralised():
    assert settings.stellar_signing_key == ""
    assert settings.chain_ingest_enabled is False

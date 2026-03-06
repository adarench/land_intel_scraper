import os
from pathlib import Path

import pytest

from zoning.config.settings import get_settings


@pytest.fixture(autouse=True)
def test_env(tmp_path, monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("ZONING_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("ZONING_STORAGE_BACKEND", "local")
    monkeypatch.setenv("ZONING_LOCAL_STORAGE_ROOT", str(tmp_path / "data"))
    yield
    get_settings.cache_clear()

import asyncio

import pytest


@pytest.fixture(autouse=True)
def _real_asyncio_sleep(monkeypatch):
    """tests/conftest.py fakes asyncio.sleep; these timing tests need the real one."""
    real = getattr(asyncio, "_real_sleep", None)
    if real is not None:
        monkeypatch.setattr(asyncio, "sleep", real)


@pytest.fixture(autouse=True)
def _no_real_grok_webhook(monkeypatch):
    """Tests must not wake the real Grok Bot: the URL is otherwise read from the installed launchd job."""
    from mac_app import ctrl_backend
    monkeypatch.setattr(ctrl_backend, "_grok_webhook", lambda: ("", ""))

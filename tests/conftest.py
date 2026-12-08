import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu")   # CI containers run as root

from PySide6.QtCore import QCoreApplication, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
try:
    import PySide6.QtWebEngineWidgets  # noqa: F401,E402
except ImportError:
    pass

# one QApplication for the whole session (widgets need QApplication, not QGuiApplication)
_app = QApplication.instance() or QApplication([])


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_network_outside_online_tests(request, monkeypatch):
    """Regular tests must never reach the internet: a real reply (e.g. MusicBrainz finding several
    albums) would open a dialog that waits for a click and hang the run. Only tests/test_online.py
    talks to the live services."""
    if request.node.fspath.basename == "test_online.py":
        return
    import requests

    def blocked(self, method, url, *a, **k):
        raise requests.ConnectionError(f"network disabled in tests: {url}")
    monkeypatch.setattr(requests.Session, "request", blocked)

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


def pytest_sessionfinish(session, exitstatus):
    """Destroy leftover windows while the QApplication still exists. Otherwise Python's final garbage
    collection deletes Qt widgets after the application object and the interpreter crashes on exit
    (segfault on Linux, exit code 1 on Windows) even though every test passed."""
    import gc

    from PySide6.QtCore import QCoreApplication, QEvent
    app = QApplication.instance()
    if app is None:
        return
    for w in app.topLevelWidgets():
        try:
            player = getattr(w, "player", None)
            if player is not None:
                player.stop()
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    for _ in range(3):
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
        gc.collect()
    session.config._cdripper_exitstatus = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """Everything is reported by now. Leave without running the interpreter's teardown, where PySide /
    QtWebEngine / QtMultimedia objects are destroyed in an undefined order and can crash the process."""
    import os
    import sys
    status = getattr(config, "_cdripper_exitstatus", None)
    if status is None:
        return
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)

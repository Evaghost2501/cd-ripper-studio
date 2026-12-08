"""CD playback: reading a track from the drive and feeding it to the audio output."""
import pytest
from PySide6.QtWidgets import QApplication

from cdripper.core.drive import FakeDrive
from cdripper.gui import cd_player
from cdripper.gui.cd_player import CdPlayer, TrackReader


def test_reader_reads_the_whole_track_in_order():
    d = FakeDrive()
    t = d.read_toc().track(2)
    r = TrackReader(d, t.start, t.length)
    r.start()
    chunks = []
    while True:
        c = r.q.get(timeout=5)
        if c is None:
            break
        chunks.append(c)
    assert b"".join(chunks) == d.read_sectors(t.start, t.length)
    assert not r.error


class FakeIO:
    def __init__(self): self.data = bytearray()
    def write(self, b): self.data += b; return len(b)


class FakeSink:
    """Plays instantly: everything written counts as played."""
    def __init__(self, io): self.io, self.stopped = io, False
    def bytesFree(self): return 44100 * 4
    def processedUSecs(self): return int(len(self.io.data) / (44100 * 4) * 1e6)
    def state(self):
        from PySide6.QtMultimedia import QAudio
        return QAudio.ActiveState
    def error(self):
        from PySide6.QtMultimedia import QAudio
        return QAudio.NoError
    def stop(self): self.stopped = True
    def deleteLater(self): pass


def test_feed_plays_whole_track_then_stops():
    d = FakeDrive()
    toc = d.read_toc()
    t = toc.track(3)
    p = CdPlayer()
    events = []
    p.stopped.connect(lambda: events.append("stopped"))
    # start like play() does, but with a fake audio output
    p._reader = TrackReader(d, t.start, t.length)
    p._reader.start()
    io = FakeIO()
    p._sink, p._io, p._total, p.track = FakeSink(io), io, t.length / 75, 3
    for _ in range(400):
        if not p.playing:
            break
        p._feed()
        QApplication.processEvents()
        import time
        time.sleep(0.005)
    assert not p.playing and events == ["stopped"]
    assert bytes(io.data) == d.read_sectors(t.start, t.length)          # bit-exact CD audio


def test_no_audio_device_reports_instead_of_crashing(monkeypatch):
    from PySide6.QtMultimedia import QAudioDevice, QMediaDevices
    monkeypatch.setattr(QMediaDevices, "defaultAudioOutput", staticmethod(lambda: QAudioDevice()))
    d = FakeDrive()
    p = CdPlayer()
    msgs = []
    p.failed.connect(msgs.append)
    p.play(d, d.read_toc(), 1)
    assert not p.playing and msgs and "오디오 출력 장치" in msgs[0]


@pytest.fixture
def win(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("CDRIPPER_FAKE", "1")
    from cdripper.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "lookup_disc", lambda self, manual=False: None)
    monkeypatch.setattr(mw.MainWindow, "load_disc", lambda self: None)
    calls = []

    def fake_play(self, drive, toc, n):            # no sound card in tests
        self.stop()
        self.track = n
        calls.append(n)
        self.started.emit(n)
    monkeypatch.setattr(CdPlayer, "play", fake_play)
    w = mw.MainWindow()
    yield w, mw, calls
    w.close()


def test_play_buttons_in_track_list(win):
    w, mw, calls = win
    col = mw.COL["play"]
    assert w.table.item(0, col).text() == ""                       # no CD: nothing to play
    d = w.drive()
    w._disc_loaded((d.read_toc(), {}))
    assert w.table.item(1, col).text() == mw.PLAY
    w._cell_clicked(1, col)                                        # ▶ track 2
    assert calls == [2] and w.player.track == 2
    assert w.table.item(1, col).text() == mw.STOP and w.table.item(0, col).text() == mw.PLAY
    w._cell_clicked(1, col)                                        # ■ stops
    assert not w.player.playing and w.table.item(1, col).text() == mw.PLAY
    w._cell_clicked(3, col)
    w.eject()                                                      # eject stops playback
    assert not w.player.playing


def test_ripping_stops_playback(win, tmp_path):
    w, mw, calls = win
    from PySide6.QtWidgets import QMessageBox
    d = w.drive()
    w._disc_loaded((d.read_toc(), d.read_cdtext()))
    w._cell_clicked(0, mw.COL["play"])
    assert w.player.playing
    w.s.output_dir = str(tmp_path / "out"); w.s.accuraterip = False; w.s.eject_when_done = False
    w.album.album = "A"
    import unittest.mock as um
    with um.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
            um.patch.object(QMessageBox, "exec", return_value=0):
        w.start_or_cancel()
        assert not w.player.playing                                # stopped before the drive is read
        w.rip_thread.wait(30000)
        from PySide6.QtTest import QTest
        for _ in range(100):                                       # let the "리핑 완료" box be handled
            QApplication.processEvents()                           # while pop-ups are still patched
            if w.rip_btn.text() == "리핑 시작" and w.rip_btn.isEnabled():
                break
            QTest.qWait(20)


def test_disc_check_is_skipped_while_playing(monkeypatch, tmp_path):
    """The 2-second "is a disc in the drive?" check must not touch the drive during playback."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("CDRIPPER_FAKE", "1")
    from cdripper.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "lookup_disc", lambda self, manual=False: None)
    monkeypatch.setattr(MainWindow, "load_disc", lambda self: None)
    w = MainWindow()
    try:
        calls = []
        d = w.drive()
        monkeypatch.setattr(type(d), "media_present", lambda self: calls.append(1) or True)
        w._poll_media()
        assert calls == [1]
        w.player.track = 1                       # playing
        w._poll_media()
        assert calls == [1]
    finally:
        w.player.track = 0
        w.close()


# ---- starting the audio output (the real device is replaced by a scripted one) -----------------
def _fake_audio(monkeypatch, open_errors, preferred=(48000, 2, "Float")):
    """open_errors: error reported right after start() for each sink created, in order."""
    from PySide6 import QtMultimedia as qm
    made = []

    class Dev:
        def isNull(self): return False
        def description(self): return "Fake Speakers"
        def isFormatSupported(self, f): return True
        def preferredFormat(self):
            f = qm.QAudioFormat()
            f.setSampleRate(preferred[0]); f.setChannelCount(preferred[1])
            f.setSampleFormat(getattr(qm.QAudioFormat, preferred[2]))
            return f

    class Sink:
        def __init__(self, dev, fmt, parent=None):
            self.fmt, self.io, self._err = fmt, FakeIO(), open_errors[len(made)]
            made.append(self)
        def setBufferSize(self, n): self.buf = n
        def setVolume(self, v): pass
        def start(self): return self.io
        def error(self): return self._err
        def bytesFree(self): return self.buf
        def processedUSecs(self): return 0
        def state(self): return qm.QAudio.ActiveState
        def stop(self): pass
        def deleteLater(self): pass

    monkeypatch.setattr(qm.QMediaDevices, "defaultAudioOutput", staticmethod(lambda: Dev()))
    monkeypatch.setattr(qm, "QAudioSink", Sink)
    return made


def _play(p, track=1):
    d = FakeDrive()
    msgs = {"failed": [], "note": [], "started": []}
    p.failed.connect(msgs["failed"].append)
    p.note.connect(msgs["note"].append)
    p.started.connect(msgs["started"].append)
    p.play(d, d.read_toc(), track)
    return d, msgs


def test_underrun_right_after_start_is_not_a_failure(monkeypatch):
    """Windows reports "underrun" as soon as the output is started with nothing written yet."""
    from PySide6.QtMultimedia import QAudio
    made = _fake_audio(monkeypatch, [QAudio.UnderrunError])
    p = CdPlayer()
    d, msgs = _play(p)
    assert msgs["failed"] == [] and msgs["started"] == [1] and p.playing
    import time
    for _ in range(100):
        p._feed()
        if made[0].io.data:
            break
        time.sleep(0.01)
    t = d.read_toc().track(1)
    assert bytes(made[0].io.data[:2352]) == d.read_sectors(t.start, 1)     # CD audio, unchanged
    assert msgs["failed"] == []
    p.stop()


def test_falls_back_to_the_devices_own_format(monkeypatch):
    from PySide6.QtMultimedia import QAudio
    made = _fake_audio(monkeypatch, [QAudio.OpenError, QAudio.NoError])
    p = CdPlayer()
    d, msgs = _play(p)
    assert msgs["failed"] == [] and p.playing and len(made) == 2
    assert "48000Hz 2ch float" in msgs["note"][0]
    import time
    for _ in range(200):
        p._feed()
        if len(made[1].io.data) > 48000 * 8:
            break
        time.sleep(0.01)
    assert len(made[1].io.data) > 48000 * 8 and len(made[1].io.data) % 8 == 0
    p.stop()


def test_reports_device_and_reason_when_nothing_opens(monkeypatch):
    from PySide6.QtMultimedia import QAudio
    _fake_audio(monkeypatch, [QAudio.OpenError, QAudio.OpenError])
    p = CdPlayer()
    _, msgs = _play(p)
    assert not p.playing and len(msgs["failed"]) == 1
    assert "Fake Speakers" in msgs["failed"][0] and "OpenError" in msgs["failed"][0]


def test_converter_keeps_length_and_level():
    import numpy as np
    from cdripper.gui.cd_player import Converter
    tone = (np.sin(np.arange(44100) * 2 * np.pi * 440 / 44100) * 16000).astype("<i2")
    pcm = np.repeat(tone[:, None], 2, axis=1).tobytes()
    c = Converter(48000, 2, "float")
    out = np.frombuffer(c.convert(pcm) + c.convert(pcm, last=True), "<f4").reshape(-1, 2)
    assert abs(len(out) - 96000) < 200
    assert 0.45 < np.abs(out).max() < 0.52
    mono16 = np.frombuffer(Converter(44100, 1, "int16").convert(pcm), "<i2")
    assert len(mono16) == 44100 and abs(int(np.abs(mono16).max()) - 16000) < 10

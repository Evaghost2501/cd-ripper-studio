"""Play a CD track straight from the drive.

A background thread reads the track's sectors (about a second at a time) into a small queue; a timer
on the GUI thread feeds them to a QAudioSink (44.1 kHz, 16-bit, stereo = CD audio, no decoding).
"""
from __future__ import annotations

import queue
import threading

from PySide6.QtCore import QObject, QTimer, Signal

from ..core.toc import SAMPLES_PER_SECTOR, SECTOR_BYTES

CHUNK_SECTORS = 75            # 1 second of audio per read
QUEUE_SECONDS = 4             # read ahead at most this much


class TrackReader(threading.Thread):
    """Reads one track's PCM in 1-second chunks into a bounded queue (None marks the end)."""

    def __init__(self, drive, start_lba: int, length: int):
        super().__init__(daemon=True)
        self.drive, self.start_lba, self.length = drive, start_lba, length
        self.q: queue.Queue = queue.Queue(maxsize=QUEUE_SECONDS)
        self.stop_flag = threading.Event()
        self.error: str = ""

    def run(self):
        lba, end = self.start_lba, self.start_lba + self.length
        try:
            while lba < end and not self.stop_flag.is_set():
                n = min(CHUNK_SECTORS, end - lba)
                data = self.drive.read_sectors(lba, n)
                lba += n
                while not self.stop_flag.is_set():
                    try:
                        self.q.put(data, timeout=0.2)
                        break
                    except queue.Full:
                        continue
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
        finally:
            # the end marker must not be dropped when the queue is full (the player would then
            # never notice the end of the track): wait for room like the audio chunks do
            while not self.stop_flag.is_set():
                try:
                    self.q.put(None, timeout=0.2)
                    break
                except queue.Full:
                    continue


class CdPlayer(QObject):
    """started(track) / stopped() / progress(track, seconds, total_seconds) / failed(message)."""
    started = Signal(int)
    stopped = Signal()
    progress = Signal(int, float, float)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.track = 0
        self._sink = self._io = self._reader = None
        self._pending = b""
        self._done_reading = False
        self._total = 0.0
        self._timer = QTimer(self, interval=40, timeout=self._feed)

    @property
    def playing(self) -> bool:
        return self.track != 0

    def play(self, drive, toc, track_no: int):
        self.stop()
        from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            return self.failed.emit("오디오 출력 장치를 찾을 수 없습니다 (스피커·헤드폰 연결을 확인하세요)")
        fmt = QAudioFormat()
        fmt.setSampleRate(44100)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.Int16)
        if not device.isFormatSupported(fmt):
            return self.failed.emit("이 오디오 장치는 CD 음질(44.1kHz 16비트 스테레오)을 재생할 수 없습니다")
        t = toc.track(track_no)
        self._total = t.length / 75
        self._reader = TrackReader(drive, t.start, t.length)
        self._reader.start()
        self._sink = QAudioSink(device, fmt, self)
        self._sink.setBufferSize(44100 * 4)                  # ~1 s of audio
        self._io = self._sink.start()
        if self._io is None or self._sink.error() != QAudio.NoError:
            self.stop()
            return self.failed.emit("오디오 출력을 시작할 수 없습니다")
        self.track = track_no
        self._pending, self._done_reading = b"", False
        self._timer.start()
        self.started.emit(track_no)

    def stop(self):
        was = self.playing
        self._timer.stop()
        if self._reader:
            self._reader.stop_flag.set()
            self._reader = None
        if self._sink:
            self._sink.stop()
            self._sink.deleteLater()
            self._sink = self._io = None
        self._pending = b""
        self.track = 0
        if was:
            self.stopped.emit()

    def _feed(self):
        if not self._sink:
            return
        free = self._sink.bytesFree()
        while free >= SECTOR_BYTES and not self._done_reading:
            if not self._pending:
                try:
                    chunk = self._reader.q.get_nowait() if self._reader else None
                except queue.Empty:
                    break
                if chunk is None:
                    self._done_reading = True
                    if self._reader and self._reader.error:
                        err = self._reader.error
                        self.stop()
                        return self.failed.emit("CD를 읽을 수 없습니다: " + err)
                    break
                self._pending = chunk
            n = min(free - free % 4, len(self._pending))
            written = self._io.write(self._pending[:n])
            if written <= 0:
                break
            self._pending = self._pending[written:]
            free -= written
        played = self._sink.processedUSecs() / 1e6 if self._sink else 0
        self.progress.emit(self.track, min(played, self._total), self._total)
        # finished: everything read and written, and the device has played it (or ran dry)
        if self._done_reading and not self._pending:
            from PySide6.QtMultimedia import QAudio
            if played >= self._total - 0.1 or self._sink.state() == QAudio.IdleState:
                self.stop()


def pcm_seconds(nbytes: int) -> float:
    return nbytes / (SAMPLES_PER_SECTOR * 4 * 75)

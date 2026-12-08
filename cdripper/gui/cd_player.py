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


class Converter:
    """CD audio (44.1 kHz, 16-bit, stereo) → the format an audio device asks for, chunk by chunk.
    Used only when the device does not take CD audio as it is."""

    def __init__(self, rate: int, channels: int, sample_format: str):
        import numpy as np
        self.np, self.rate, self.channels, self.sample_format = np, rate, channels, sample_format
        self._rs = None
        if rate != 44100:
            import soxr
            self._rs = soxr.ResampleStream(44100, rate, 2, dtype="float32")

    @property
    def frame_bytes(self) -> int:
        return self.channels * {"u8": 1, "int16": 2, "int32": 4, "float": 4}[self.sample_format]

    def convert(self, pcm: bytes, last: bool = False) -> bytes:
        np = self.np
        a = np.frombuffer(pcm, dtype="<i2").reshape(-1, 2).astype(np.float32) / 32768.0
        if self._rs is not None:
            a = self._rs.resample_chunk(a, last=last)
        if self.channels == 1:
            a = a.mean(axis=1, keepdims=True)
        elif self.channels > 2:                              # front left/right, the rest silent
            a = np.concatenate([a, np.zeros((len(a), self.channels - 2), np.float32)], axis=1)
        a = np.clip(a, -1.0, 1.0)
        if self.sample_format == "float":
            return a.astype("<f4").tobytes()
        if self.sample_format == "int32":
            return (a * 2147483647.0).astype("<i4").tobytes()
        if self.sample_format == "u8":
            return (a * 127.0 + 128.0).astype(np.uint8).tobytes()
        return (a * 32767.0).astype("<i2").tobytes()


def _open_failed(sink, io) -> bool:
    """True if the device could not be opened. An "underrun" right after start is normal: nothing
    has been written yet."""
    from PySide6.QtMultimedia import QAudio
    return io is None or sink.error() in (QAudio.OpenError, QAudio.FatalError)


class CdPlayer(QObject):
    """started(track) / stopped() / progress(track, seconds, total_seconds) / failed(message)."""
    started = Signal(int)
    stopped = Signal()
    progress = Signal(int, float, float)
    failed = Signal(str)
    note = Signal(str)            # shown in the log: which device is used, and anything unusual

    def __init__(self, parent=None):
        super().__init__(parent)
        self.track = 0
        self._sink = self._io = self._reader = None
        self._pending = b""
        self._done_reading = False
        self._total = 0.0
        self._conv = None             # set when the device needs another format than CD audio
        self._frame = 4               # bytes per audio frame sent to the device
        self._fmt_desc = ""
        self._written = 0             # bytes handed to the audio device
        self._ticks_silent = 0        # timer ticks with data written but nothing played yet
        self._warned = False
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
        t = toc.track(track_no)
        self._total = t.length / 75
        cd = QAudioFormat()
        cd.setSampleRate(44100)
        cd.setChannelCount(2)
        cd.setSampleFormat(QAudioFormat.Int16)
        # 1st choice: CD audio as it is. 2nd: the device's own format (converted on the fly).
        names = {QAudioFormat.UInt8: "u8", QAudioFormat.Int16: "int16", QAudioFormat.Int32: "int32",
                 QAudioFormat.Float: "float"}
        tried = []
        self._conv = None
        for fmt in (cd, device.preferredFormat()):
            if fmt.sampleFormat() not in names or fmt.sampleRate() <= 0 or fmt.channelCount() <= 0:
                continue
            is_cd = fmt.sampleRate() == 44100 and fmt.channelCount() == 2 and fmt.sampleFormat() == QAudioFormat.Int16
            if tried and is_cd:
                continue
            desc = f"{fmt.sampleRate()}Hz {fmt.channelCount()}ch {names[fmt.sampleFormat()]}"
            sink = QAudioSink(device, fmt, self)
            self._frame = 4 if is_cd else fmt.channelCount() * fmt.bytesPerSample()
            sink.setBufferSize(fmt.sampleRate() * self._frame)        # ~1 s of audio
            sink.setVolume(1.0)
            io = sink.start()
            if not _open_failed(sink, io):
                self._sink, self._io = sink, io
                if not is_cd:
                    try:
                        self._conv = Converter(fmt.sampleRate(), fmt.channelCount(), names[fmt.sampleFormat()])
                    except Exception as e:  # noqa: BLE001
                        self._sink = self._io = None
                        sink.stop()
                        sink.deleteLater()
                        tried.append(f"{desc}: 변환 불가 ({e})")
                        continue
                self._fmt_desc = desc
                break
            err = sink.error()
            tried.append(f"{desc}: {getattr(err, 'name', err)}")
            sink.stop()
            sink.deleteLater()
        if not self._sink:
            self.stop()
            return self.failed.emit(f"오디오 출력을 시작할 수 없습니다 · 장치: {device.description()} · "
                                    + " / ".join(tried))
        self._reader = TrackReader(drive, t.start, t.length)
        self._reader.start()
        self.track = track_no
        self._pending, self._done_reading = b"", False
        self._written = self._ticks_silent = 0
        self._warned = False
        self.note.emit(f"트랙 {track_no:02d} 재생 · 출력 장치: {device.description()} ({self._fmt_desc})")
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
        from PySide6.QtMultimedia import QAudio
        if self._sink.error() in (QAudio.OpenError, QAudio.FatalError, QAudio.IOError):
            err = self._sink.error()
            self.stop()
            return self.failed.emit(f"오디오 출력 오류 ({getattr(err, 'name', err)})")
        free = self._sink.bytesFree()
        while free >= self._frame and not self._done_reading:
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
                self._pending = self._conv.convert(chunk) if self._conv else chunk
                if not self._pending:
                    continue
            n = min(free - free % self._frame, len(self._pending))
            written = self._io.write(self._pending[:n])
            if written <= 0:
                break
            self._pending = self._pending[written:]
            free -= written
            self._written += written
        played = self._sink.processedUSecs() / 1e6 if self._sink else 0
        self.progress.emit(self.track, min(played, self._total), self._total)
        # data was handed to the device but nothing has been played for ~3 s: say so in the log
        if self._written and played <= 0 and not self._warned:
            self._ticks_silent += 1
            if self._ticks_silent > 75:
                self._warned = True
                st = self._sink.state()
                self.note.emit(f"소리가 출력되지 않고 있습니다 (장치 상태: {getattr(st, 'name', st)}, "
                               f"보낸 데이터 {self._written // 1024}KB). Windows 소리 설정의 출력 장치와 "
                               "앱별 볼륨(볼륨 믹서)을 확인하세요.")
        # finished: everything read and written, and the device has played it (or ran dry)
        if self._done_reading and not self._pending:
            if played >= self._total - 0.1 or self._sink.state() == QAudio.IdleState:
                self.stop()


def pcm_seconds(nbytes: int) -> float:
    return nbytes / (SAMPLES_PER_SECTOR * 4 * 75)

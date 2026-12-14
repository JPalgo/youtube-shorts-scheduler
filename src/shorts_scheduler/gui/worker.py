"""Qt thread that runs the (Qt-free) upload pipeline and forwards its events as signals."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..db import Database
from ..pipeline import PipelineListener, UploadPipeline
from ..uploaders import UploaderProvider


class _SignalListener(PipelineListener):
    def __init__(self, worker: UploadWorker):
        self._w = worker

    def log(self, level, message):
        self._w.log.emit(level, message)

    def phase(self, video_id, phase):
        self._w.phase.emit(video_id, phase)

    def progress(self, video_id, fraction):
        self._w.progress.emit(video_id, fraction)

    def video_finished(self, video_id, ok):
        self._w.video_finished.emit(video_id, ok)

    def overall(self, done, total):
        self._w.overall.emit(done, total)


class UploadWorker(QThread):
    log = Signal(str, str)              # level, message
    phase = Signal(int, str)            # video_id, phase (download / upload)
    progress = Signal(int, float)       # video_id, 0..1 within the current phase
    video_finished = Signal(int, bool)  # video_id, success
    overall = Signal(int, int)          # done, total

    def __init__(self, db: Database, provider: UploaderProvider | None, dry_run: bool, parent=None):
        super().__init__(parent)
        self.pipeline = UploadPipeline(db, provider, dry_run=dry_run, listener=_SignalListener(self))

    def request_stop(self) -> None:
        self.pipeline.request_stop()

    def run(self) -> None:
        self.pipeline.run()

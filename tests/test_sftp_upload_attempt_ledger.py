"""SFTP retries persist per target with backoff and no permanent cap.

Phase-1 dataloss fix: the former MAX_UPLOAD_ATTEMPTS cap permanently
abandoned undelivered captures; failures now only space retries out.
"""

from datetime import datetime, timezone
from pathlib import Path

from edge.upload.sftp import SFTPTarget, UploadManager
from edge.utils.database import EdgeDatabase


class RetryDb:
    def __init__(self, filepath: Path):
        self.filepath = filepath
        self.attempts = 0
        self.completed = False
        self.backed_off = False
        self.marked = []

    def get_pending_uploads(self, target: str, limit: int = 50, exclude_ids=None):
        if self.completed or self.backed_off or (exclude_ids and 1 in exclude_ids):
            return []
        return [{"id": 1, "filepath": str(self.filepath), "upload_attempts": self.attempts}]

    def record_upload_failure(self, capture_id: int, target: str, error: str = "", **kw):
        assert capture_id == 1
        self.attempts += 1
        self.backed_off = True  # not due again until backoff expires
        return {"attempts": self.attempts, "next_retry_at": "2999-01-01T00:00:00Z"}

    def is_uploaded(self, capture_id: int, target: str) -> bool:
        return self.completed

    def mark_uploaded(self, capture_id: int, target: str):
        self.completed = True
        self.marked.append((capture_id, target))

    def log_event(self, *args, **kwargs):
        return None


def _manager(db: RetryDb) -> UploadManager:
    manager = UploadManager({"device": {"device_id": "TL-RETRY"}, "sftp": {}}, db)
    manager._targets = [
        SFTPTarget(
            name="customer_sftp",
            host="sftp.invalid",
            port=22,
            username="camera",
            remote_base="/incoming",
            key_file=Path("/tmp/test-key"),
        )
    ]
    return manager


def test_retry_pending_backs_off_but_never_abandons(tmp_path: Path):
    image = tmp_path / "capture.jpg"
    image.write_bytes(b"jpeg")
    db = RetryDb(image)
    manager = _manager(db)
    calls = []
    manager._upload_to_target = lambda *args, **kwargs: calls.append(args) or False

    # Each due retry is attempted once, then backed off (not re-attempted
    # in a tight loop), but there is no attempt count at which the
    # undelivered capture is permanently abandoned.
    for _ in range(25):
        manager.retry_pending("camera-1")
        manager.retry_pending("camera-1")  # backed off: no extra attempt
        db.backed_off = False             # simulate backoff expiry

    assert db.attempts == 25
    assert len(calls) == 25
    assert not db.completed


def test_successful_retry_marks_delivered(tmp_path: Path):
    image = tmp_path / "capture.jpg"
    image.write_bytes(b"jpeg")
    db = RetryDb(image)
    manager = _manager(db)
    manager._upload_to_target = lambda *args, **kwargs: True

    result = manager.retry_pending("camera-1")

    assert db.attempts == 0
    assert db.marked == [(1, "customer_sftp")]
    assert result["customer_sftp"] == 1


def test_edge_database_persists_upload_attempt_count(tmp_path: Path):
    db = EdgeDatabase({"storage": {"db_path": str(tmp_path / "edge.db")}})
    image = tmp_path / "capture.jpg"
    image.write_bytes(b"jpeg")
    capture_id = db.insert_capture(
        device_id="TL-RETRY",
        filepath=image,
        sha256="0" * 64,
        captured_at=datetime.now(timezone.utc),
    )

    assert db.increment_upload_attempts(capture_id) == 1
    assert db.increment_upload_attempts(capture_id) == 2
    assert db.get_capture(capture_id)["upload_attempts"] == 2

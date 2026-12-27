"""Storage must never resolve to a stale directory on the system disk.

Regression for 2026-12-27: an empty /Volumes/TimelapsePRO-backup directory was
left on the internal disk, the SMB share was mounted as "...-1", and anything
writing to the original path would silently have filled the system disk.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

import storage_registry
from storage_registry import binding_status, mount_problem, require_existing_dir, resolve_storage


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def filter_by(self, **_):
        return self

    def filter(self, *_):
        return self

    def order_by(self, *_):
        return self

    def all(self):
        return self._rows


def _db(rows):
    return SimpleNamespace(query=lambda _model: _Query(rows))


def _row(path, backend="local"):
    return SimpleNamespace(id=1, logical_name="backups-primary", backend_type=backend, path=str(path),
                           access_mode="read_write", priority=10, active=True,
                           expected_volume_uuid=None, description=None)


def test_darwin_volume_path_must_be_a_real_mountpoint(monkeypatch):
    monkeypatch.setattr(storage_registry.os.path, "ismount", lambda p: False)
    problem = mount_problem("/Volumes/TimelapsePRO-backup/headend", platform="darwin")
    assert problem and "/Volumes/TimelapsePRO-backup" in problem


def test_darwin_mounted_volume_is_accepted(monkeypatch):
    monkeypatch.setattr(storage_registry.os.path, "ismount", lambda p: str(p) == "/Volumes/data-fast")
    assert mount_problem("/Volumes/data-fast/backup", platform="darwin") is None


def test_smb_binding_requires_smbfs_mount(monkeypatch):
    monkeypatch.setattr(storage_registry.os.path, "ismount",
                        lambda p: str(p) in {"/", "/Volumes/TimelapsePRO-backup"})
    ok = mount_problem("/Volumes/TimelapsePRO-backup/x", "smb", platform="darwin",
                       mounts={"/Volumes/TimelapsePRO-backup": "smbfs"})
    wrong = mount_problem("/Volumes/TimelapsePRO-backup/x", "smb", platform="darwin",
                          mounts={"/Volumes/TimelapsePRO-backup": "apfs"})
    assert ok is None
    assert wrong and "smb" in wrong


def test_smb_binding_on_system_disk_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(storage_registry.os.path, "ismount", lambda p: str(p) == "/")
    assert "systemdisken" in mount_problem(tmp_path, "smb", platform="linux", mounts={"/": "ext4"})


def test_resolve_skips_unmounted_binding_and_fails_closed(tmp_path, monkeypatch):
    stale = tmp_path / "stale"
    stale.mkdir()
    monkeypatch.setattr(storage_registry, "mount_problem", lambda *a, **k: "ikke mountet")
    with pytest.raises(RuntimeError, match="Ingen mountet"):
        resolve_storage(_db([_row(stale)]), "backups-primary", str(stale), writable=True, require_mounted=True)


def test_resolve_without_require_mounted_keeps_legacy_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(storage_registry, "mount_problem", lambda *a, **k: "ikke mountet")
    fallback = tmp_path / "fallback"
    assert resolve_storage(_db([]), "captures-primary", str(fallback), writable=True) == fallback


def test_resolve_returns_healthy_mounted_binding(tmp_path):
    assert resolve_storage(_db([_row(tmp_path)]), "backups-primary", None, writable=True,
                           require_mounted=True) == tmp_path


def test_binding_status_reports_mount_problem(tmp_path, monkeypatch):
    monkeypatch.setattr(storage_registry, "mount_problem", lambda *a, **k: "ikke mountet")
    status = binding_status(_row(tmp_path, "smb"))
    assert status["healthy"] is False
    assert status["error"] == "ikke mountet"


def test_require_existing_dir_fails_closed(tmp_path):
    assert require_existing_dir(str(tmp_path), "x") == str(tmp_path)
    with pytest.raises(RuntimeError):
        require_existing_dir(None, "Backup-mål")
    with pytest.raises(RuntimeError):
        require_existing_dir(str(tmp_path / "missing"), "Backup-mål")


def test_backup_archive_no_longer_falls_back_to_tmp():
    source = (Path(__file__).resolve().parents[1] / "main.py").read_text()
    start = source.index("def _run_backup_archive(")
    body = source[start:source.index("\ndef ", start + 10)]
    assert 'else "/tmp"' not in body
    assert "require_existing_dir(nas_path" in body
    assert "require_mounted=True" in source[source.index("def _get_nas_path("):][:900]

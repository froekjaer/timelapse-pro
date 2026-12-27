"""Logical storage resolution and health checks for local disks and NAS mounts."""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy.orm import Session

from database import StorageBinding

CAPTURES = "captures-primary"
BACKUPS = "backups-primary"
EDGE_ARTIFACTS = "edge-artifacts"
VALID_ROLES = {CAPTURES, BACKUPS, EDGE_ARTIFACTS, "application-data", "ai-models"}
VALID_BACKENDS = {"local", "smb", "nfs"}
VALID_MODES = {"read_write", "read_only", "replica"}

# A path must never silently resolve to an empty directory left behind on the
# system disk when its volume or NAS share is not mounted (seen 2026-12-27: a
# stale /Volumes/TimelapsePRO-backup directory pushed the SMB share to "-1").
SYSTEM_MOUNTPOINTS = {"/", "/System/Volumes/Data"}
NETWORK_FSTYPES = {"smb": {"smbfs", "cifs", "smb3"}, "nfs": {"nfs", "nfs4"}}
_MOUNT_CACHE: dict = {"at": 0.0, "table": {}}


def _mount_table(max_age: float = 5.0) -> dict[str, str]:
    """Return {mountpoint: fstype}. Only used for smb/nfs bindings (rare)."""
    now = time.monotonic()
    if now - _MOUNT_CACHE["at"] < max_age:
        return _MOUNT_CACHE["table"]
    table: dict[str, str] = {}
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=5, check=False).stdout
            for line in out.splitlines():
                # "//user@host/share on /Volumes/share (smbfs, nodev, ...)"
                head, sep, rest = line.rpartition(" (")
                if not sep or " on " not in head:
                    continue
                table[head.split(" on ", 1)[1]] = rest.split(",", 1)[0].rstrip(")").strip()
        else:
            for line in Path("/proc/mounts").read_text().splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    table[parts[1]] = parts[2]
    except (OSError, subprocess.SubprocessError):
        table = {}
    _MOUNT_CACHE.update(at=now, table=table)
    return table


def _mountpoint_of(path: Path) -> Path:
    current = path.absolute()
    while not os.path.ismount(current) and current != current.parent:
        current = current.parent
    return current


def mount_problem(path: Path | str, backend_type: str = "local", *, platform: str | None = None,
                  mounts: dict[str, str] | None = None) -> str | None:
    """Return why *path* is not on its intended mounted volume, or None if it is."""
    path = Path(path).expanduser()
    platform = platform or sys.platform
    parts = path.absolute().parts
    if platform == "darwin" and len(parts) >= 3 and parts[1] == "Volumes":
        volume_root = Path("/Volumes", parts[2])
        if not os.path.ismount(volume_root):
            return f"{volume_root} er ikke mountet (kun en mappe på systemdisken)"
    expected = NETWORK_FSTYPES.get(backend_type)
    if expected:
        mountpoint = _mountpoint_of(path)
        if str(mountpoint) in SYSTEM_MOUNTPOINTS:
            return f"{path} ligger på systemdisken, ikke på et {backend_type}-mount"
        fstype = (mounts if mounts is not None else _mount_table()).get(str(mountpoint))
        if fstype not in expected:
            return f"{mountpoint} er mountet som {fstype or 'ukendt'}, forventede {backend_type}"
    return None


def require_existing_dir(path: str | None, what: str) -> str:
    """Return *path* if it is an existing directory, else raise (no silent fallback)."""
    if not path or not os.path.isdir(path):
        raise RuntimeError(f"{what} er ikke mountet/tilgængeligt — handlingen er afbrudt")
    return path


def resolve_storage(db: Session, logical_name: str, fallback: str | None = None, *, writable: bool = False,
                    require_mounted: bool = False) -> Path:
    """Resolve a logical storage role to a usable path.

    Bindings whose volume/share is not actually mounted are skipped. With
    ``require_mounted`` the call fails closed instead of handing back an
    unverified fallback or first row (used where writing to the system disk by
    mistake is worse than failing, e.g. backups).
    """
    query = db.query(StorageBinding).filter_by(logical_name=logical_name, active=True)
    if writable:
        query = query.filter(StorageBinding.access_mode == "read_write")
    rows = query.order_by(StorageBinding.priority, StorageBinding.id).all()
    for row in rows:
        path = Path(row.path).expanduser()
        if (path.is_dir() and (not writable or os.access(path, os.W_OK))
                and mount_problem(path, getattr(row, "backend_type", "local") or "local") is None):
            return path
    if require_mounted:
        candidate = Path(fallback).expanduser() if fallback else None
        problem = mount_problem(candidate) if candidate else "ingen fallback"
        if candidate and candidate.is_dir() and problem is None and (not writable or os.access(candidate, os.W_OK)):
            return candidate
        raise RuntimeError(f"Ingen mountet og skrivbar lagerplacering for {logical_name}: {problem or 'utilgængelig'}")
    if fallback:
        return Path(fallback).expanduser()
    if rows:
        return Path(rows[0].path).expanduser()
    raise RuntimeError(f"Ingen aktiv lagerbinding for {logical_name}")


def binding_status(row: StorageBinding) -> dict:
    path = Path(row.path).expanduser()
    result = {
        "id": row.id, "logical_name": row.logical_name, "backend_type": row.backend_type,
        "path": str(path), "access_mode": row.access_mode, "priority": row.priority,
        "active": row.active, "expected_volume_uuid": row.expected_volume_uuid,
        "actual_volume_uuid": None, "uuid_matches": None,
        "description": row.description, "exists": False, "is_dir": False,
        "readable": False, "writable": False, "free_bytes": None, "total_bytes": None,
        "healthy": False, "error": "",
    }
    try:
        result["exists"] = path.exists()
        result["is_dir"] = path.is_dir()
        result["readable"] = result["is_dir"] and os.access(path, os.R_OK)
        result["writable"] = result["is_dir"] and os.access(path, os.W_OK)
        if result["is_dir"]:
            usage = shutil.disk_usage(path)
            result["free_bytes"], result["total_bytes"] = usage.free, usage.total
            if sys.platform == "darwin" and row.expected_volume_uuid:
                df = subprocess.run(["/bin/df", "-P", str(path)], capture_output=True, text=True,
                                    timeout=5, check=False)
                device = df.stdout.strip().splitlines()[-1].split()[0] if df.returncode == 0 else str(path)
                proc = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", device],
                                      capture_output=True, timeout=5, check=False)
                if proc.returncode == 0:
                    result["actual_volume_uuid"] = plistlib.loads(proc.stdout).get("VolumeUUID")
                    result["uuid_matches"] = result["actual_volume_uuid"] == row.expected_volume_uuid
        needs_write = row.access_mode == "read_write"
        identity_ok = result["uuid_matches"] is not False
        problem = mount_problem(path, row.backend_type or "local") if result["is_dir"] else None
        if problem:
            result["error"] = problem
        result["healthy"] = (result["readable"] and (result["writable"] or not needs_write) and identity_ok
                             and problem is None)
    except OSError as exc:
        result["error"] = str(exc)
    return result

# ═══════════════════════════════════════════════════════════════════════════
# TimeLapse Pro — sftp.py (Upload Manager)
# ───────────────────────────────────────────────────────────────────────────
# Version  : 1.1.0
# Dato     : 13. april 2026
# ───────────────────────────────────────────────────────────────────────────
# Changelog:
#   1.1.0  13-apr-2026  Sidecar JSON uploades automatisk med billedet
#                       Samme remote mappe og filnavn men .json extension
#   1.0.0  09-apr-2026  Initial SFTP upload med hierarkisk mappestruktur
# ═══════════════════════════════════════════════════════════════════════════
"""
TimeLapse Pro — SFTP Upload Manager
=====================================
Handles optional SFTP copy destinations after the primary Headend API
upload. Creates remote directory structure automatically.
Implements a persistent retry queue backed by the local SQLite DB.

SABSA: Availability  — store-and-forward, never loses an image
       Integrity     — remote size verified post-upload before the
                       capture is marked delivered for this target
       Accountability — every upload attempt logged
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Optional

import paramiko

log = logging.getLogger(__name__)

# No permanent attempt cap: a capture stays pending (and locally retained)
# until a size-verified SFTP receipt marks it delivered. Failures only
# space retries out via per-target exponential backoff in the Edge DB
# (record_upload_failure), so a poison item cannot block the queue and a
# long outage cannot permanently abandon undelivered captures.
RETRY_BASE_DELAY_S  = 60
RETRY_MAX_DELAY_S   = 3600
ESCALATE_EVERY      = 10   # log an escalation event every N failed attempts
CONNECT_TIMEOUT_S   = 15
TRANSFER_TIMEOUT_S  = 120


@dataclass
class SFTPTarget:
    name:        str        # customer_sftp or backup_sftp
    host:        str
    port:        int
    username:    str
    remote_base: str        # e.g. '/incoming'
    key_file:    Path = field(default_factory=lambda: Path(""))
    password:    str  = ""  # use password OR key_file, not both


class UploadManager:
    """
    Manages optional SFTP uploads to customer and backup destinations.
    Supports both SSH key and password authentication.

    Config keys (from config.yaml sftp section):
        host, port, username, remote_base   — required
        password                            — for password auth (test)
        key_file                            — for key auth (production)
        backup_sftp:
          enabled, host, port, username, remote_base, password/key_file
    """

    def __init__(self, config: dict, db):
        self._db            = db
        device              = config.get("device", {})
        self._device_id     = device.get("device_id", "unknown")
        self._customer_name = device.get("customer_name", "")
        self._site_name     = device.get("site_name", "")
        self._camera_name   = device.get("camera_name", "")
        self._targets       = self._build_targets(config)

    def _build_targets(self, config: dict) -> list[SFTPTarget]:
        targets = []
        sftp    = config.get("sftp", {})

        def is_complete(target: dict, name: str) -> bool:
            if not target.get("enabled", True):
                return False
            required = ("host", "username", "remote_base")
            missing = [key for key in required if not str(target.get(key) or "").strip()]
            if not str(target.get("password") or "").strip() and not str(target.get("key_file") or "").strip():
                missing.append("password/key_file")
            if missing:
                if target.get("host") or target.get("enabled"):
                    log.warning("Ignoring incomplete %s configuration; missing %s", name, ", ".join(missing))
                return False
            return True

        if is_complete(sftp, sftp.get("role") or "customer_sftp"):
            targets.append(SFTPTarget(
                name        = sftp.get("role") or "customer_sftp",
                host        = sftp["host"],
                port        = int(sftp.get("port", 22)),
                username    = sftp["username"],
                remote_base = sftp.get("remote_base", "/incoming"),
                key_file    = Path(sftp.get("key_file", "")),
                password    = sftp.get("password", ""),
            ))

        secondary = sftp.get("secondary_sftp", {})
        if is_complete(secondary, secondary.get("role") or "secondary_sftp"):
            targets.append(SFTPTarget(
                name        = secondary.get("role") or "backup_sftp",
                host        = secondary["host"],
                port        = int(secondary.get("port", 22)),
                username    = secondary["username"],
                remote_base = secondary.get("remote_base", "/incoming"),
                key_file    = Path(secondary.get("key_file", "")),
                password    = secondary.get("password", ""),
            ))

        backup = sftp.get("backup_sftp", {})
        if is_complete(backup, backup.get("role") or "backup_sftp"):
            targets.append(SFTPTarget(
                name        = backup.get("role") or "backup_sftp",
                host        = backup["host"],
                port        = int(backup.get("port", 22)),
                username    = backup["username"],
                remote_base = backup.get("remote_base", "/backup/timelapse"),
                key_file    = Path(backup.get("key_file", "")),
                password    = backup.get("password", ""),
            ))

        if not targets:
            log.info("No optional SFTP targets configured")
        return targets

    def update_config(self, config: dict) -> None:
        """Rebuild SFTP targets from updated config."""
        device              = config.get("device", {})
        self._device_id     = device.get("device_id", self._device_id)
        self._customer_name = device.get("customer_name", "")
        self._site_name     = device.get("site_name", "")
        self._camera_name   = device.get("camera_name", "")
        self._targets       = self._build_targets(config)

    def upload_capture(
        self,
        capture_id: int,
        filepath:   Path,
        camera_id:  str,
    ) -> dict[str, bool]:
        """
        Upload a captured image to all configured targets.
        Returns dict mapping target name to success bool.
        """
        results = {}
        for target in self._targets:
            # Duplicate guard: a target that already has a verified receipt
            # (e.g. upload re-triggered after a restart) is not re-sent.
            if capture_id and self._db.is_uploaded(capture_id, target.name):
                results[target.name] = True
                continue
            success = self._upload_to_target(target, capture_id, filepath, camera_id)
            results[target.name] = success
            if success:
                self._db.mark_uploaded(capture_id, target.name)
            elif capture_id:
                self._record_failure(capture_id, target.name, "upload_capture failed")
        return results

    def _record_failure(self, capture_id: int, target_name: str, error: str) -> None:
        try:
            state = self._db.record_upload_failure(
                capture_id, target_name, error,
                base_delay_s=RETRY_BASE_DELAY_S, max_delay_s=RETRY_MAX_DELAY_S,
            )
        except Exception as exc:  # never let bookkeeping mask the failure
            log.warning("Could not record SFTP retry state for %s/%s: %s",
                        capture_id, target_name, exc)
            return
        if state["attempts"] % ESCALATE_EVERY == 0:
            log.error(
                "SFTP delivery still failing after %d attempts: capture=%s "
                "target=%s next_retry_at=%s (capture preserved locally)",
                state["attempts"], capture_id, target_name,
                state["next_retry_at"],
            )
            self._db.log_event(
                self._device_id, "ERROR", "upload",
                f"SFTP delivery escalated after {state['attempts']} attempts "
                f"to {target_name}; capture preserved locally",
                {"capture_id": capture_id, "target": target_name,
                 "attempts": state["attempts"],
                 "next_retry_at": state["next_retry_at"]},
            )

    def retry_pending(self, camera_id: str, limit_per_target: int = 50) -> dict[str, int]:
        """Retry due pending uploads per target, oldest first.

        Head-of-line isolation: a failing or missing-file capture is put
        into per-target backoff and later captures in the same run are
        still attempted; batches keep being fetched (excluding ids already
        tried in this run) until `limit_per_target` deliveries succeed or
        no due captures remain. Nothing is ever dropped for exceeding an
        attempt count.
        """
        counts = {t.name: 0 for t in self._targets}
        for target in self._targets:
            tried: list[int] = []
            while counts[target.name] < limit_per_target:
                pending = self._db.get_pending_uploads(
                    target.name,
                    limit=max(1, limit_per_target - counts[target.name]),
                    exclude_ids=tried,
                )
                if not pending:
                    break
                log.info("Retrying %d pending uploads to %s",
                         len(pending), target.name)
                for row in pending:
                    tried.append(row["id"])
                    filepath = Path(row["filepath"])
                    if not filepath.exists():
                        # Preserve the row (never mark delivered); back it
                        # off so it cannot head-of-line block the queue.
                        log.warning(
                            "Pending SFTP capture %s missing locally: %s "
                            "(kept pending, not marked delivered)",
                            row["id"], filepath,
                        )
                        self._record_failure(row["id"], target.name,
                                             f"local file missing: {filepath}")
                        continue
                    success = self._upload_to_target(
                        target, row["id"], filepath, camera_id)
                    if success:
                        self._db.mark_uploaded(row["id"], target.name)
                        counts[target.name] += 1
                    else:
                        self._record_failure(row["id"], target.name,
                                             "SFTP retry failed")
        return counts

    # ── Internal ───────────────────────────────────────────────────────────

    def _upload_to_target(
        self,
        target:     SFTPTarget,
        capture_id: int,
        filepath:   Path,
        camera_id:  str,
    ) -> bool:
        remote_dir = self._build_remote_dir(target.remote_base, camera_id, filepath.name)
        remote_path = str(PurePosixPath(remote_dir) / filepath.name)

        try:
            with _SFTPContext(target) as sftp:
                self._mkdir_p(sftp, remote_dir)
                log.info(
                    "Uploading %s → %s@%s:%s",
                    filepath.name, target.username, target.host, remote_path
                )
                sftp.put(str(filepath), remote_path)
                # Verified receipt: only a remote file of exactly the local
                # size counts as delivered. A truncated/failed transfer
                # raises here and the capture stays pending for retry; the
                # deterministic remote path makes a retry overwrite the
                # same object rather than create a duplicate.
                remote_size = sftp.stat(remote_path).st_size
                local_size = filepath.stat().st_size
                if remote_size != local_size:
                    raise IOError(
                        f"SFTP size mismatch for {filepath.name}: "
                        f"remote={remote_size} local={local_size}"
                    )

                sidecar_local  = filepath.with_suffix('.json')
                sidecar_remote = str(PurePosixPath(remote_dir) / sidecar_local.name)
                if sidecar_local.exists():
                    sftp.put(str(sidecar_local), sidecar_remote)
                    log.info("Sidecar uploaded: %s", sidecar_local.name)
                else:
                    log.debug("Ingen sidecar fundet for %s", filepath.name)

                thumb_local = self._ensure_thumbnail(filepath)
                if thumb_local and thumb_local.exists():
                    thumb_remote_dir = str(PurePosixPath(remote_dir) / ".thumbs")
                    self._mkdir_p(sftp, thumb_remote_dir)
                    sftp.put(str(thumb_local), str(PurePosixPath(thumb_remote_dir) / filepath.name))
                    log.info("Thumbnail uploaded: %s", thumb_local.name)

            log.info("Upload complete: %s → %s", filepath.name, target.name)
            self._db.log_event(
                self._device_id, "INFO", "upload",
                f"Uploaded {filepath.name} to {target.name}",
                {"capture_id": capture_id, "remote_path": remote_path}
            )
            return True

        except Exception as exc:
            log.error("Upload FAILED: %s → %s: %s", filepath.name, target.name, exc)
            self._db.log_event(
                self._device_id, "ERROR", "upload",
                f"Upload failed: {filepath.name} to {target.name}: {exc}",
                {"capture_id": capture_id}
            )
            return False

    def _build_remote_dir(
        self,
        remote_base: str,
        camera_id:   str,
        filename:    str,
    ) -> str:
        """
        Build hierarchical remote directory:
          remote_base/customer/site/camera-location/YYYY/MM/DD/
        Date extracted from filename: ..._YYYYMMDD_HHMMSS.jpg
        Customer and site from config (stored at init time).
        Falls back to: remote_base/camera_id/YYYY/MM/DD/ if names missing.
        """
        import re
        m = re.search(r"_(\d{4})(\d{2})(\d{2})_\d{6}\.\w+$", filename)
        if not m:
            return str(PurePosixPath(remote_base) / camera_id)

        yyyy, mm, dd = m.group(1), m.group(2), m.group(3)

        customer = self._customer_name
        site     = self._site_name

        import re as _re
        def _safe(s):
            return _re.sub(r"[^A-Za-z0-9æøåÆØÅ_-]", "_", s).strip("_")
        camera = _safe(camera_id)
        try:
            camera = _safe(getattr(self, "_camera_name", "") or camera_id)
        except Exception:
            camera = _safe(camera_id)

        if customer and site:
            return str(PurePosixPath(remote_base) / _safe(customer) / _safe(site) / camera / yyyy / mm / dd)
        elif customer:
            return str(PurePosixPath(remote_base) / _safe(customer) / camera / yyyy / mm / dd)
        else:
            return str(PurePosixPath(remote_base) / camera_id / yyyy / mm / dd)

    @staticmethod
    def _ensure_thumbnail(filepath: Path) -> Optional[Path]:
        """Create a small JPEG thumbnail next to the image if it does not exist."""
        thumb_dir = filepath.parent / ".thumbs"
        thumb_path = thumb_dir / filepath.name
        if thumb_path.exists():
            return thumb_path
        try:
            import cv2
            import numpy as np

            img = cv2.imread(str(filepath))
            if img is None:
                return None
            height, width = img.shape[:2]
            if width <= 0 or height <= 0:
                return None
            max_w, max_h = 320, 180
            scale = min(max_w / width, max_h / height)
            new_w = max(1, int(width * scale))
            new_h = max(1, int(height * scale))
            resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)
            canvas = np.zeros((max_h, max_w, 3), dtype=np.uint8)
            x = (max_w - new_w) // 2
            y = (max_h - new_h) // 2
            canvas[y:y + new_h, x:x + new_w] = resized
            thumb_dir.mkdir(parents=True, exist_ok=True)
            tmp = thumb_dir / f".{filepath.stem}.tmp{filepath.suffix}"
            if not cv2.imwrite(str(tmp), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 78]):
                return None
            tmp.replace(thumb_path)
            return thumb_path
        except Exception as exc:
            log.warning("Kunne ikke generere thumbnail for %s: %s", filepath.name, exc)
            return None

    @staticmethod
    def _mkdir_p(sftp: paramiko.SFTPClient, remote_dir: str) -> None:
        """Create remote directory hierarchy, ignore if exists."""
        path = PurePosixPath(remote_dir)
        current = PurePosixPath("/")
        for part in path.parts[1:]:
            current = current / part
            try:
                sftp.stat(str(current))
            except FileNotFoundError:
                try:
                    sftp.mkdir(str(current))
                    log.debug("Created remote dir: %s", current)
                except Exception:
                    pass


class _SFTPContext:
    """Context manager that opens and closes a paramiko SFTP connection.
    Supports both password and SSH key authentication."""

    def __init__(self, target: SFTPTarget):
        self._target = target
        self._ssh    = None
        self._sftp   = None

    def __enter__(self) -> paramiko.SFTPClient:
        t = self._target
        self._ssh = paramiko.SSHClient()

        known_hosts = Path(os.getenv(
            "TIMELAPSE_SFTP_KNOWN_HOSTS",
            "/opt/timelapse/edge/ssh/known_hosts",
        ))
        if not known_hosts.is_file():
            raise RuntimeError(
                f"SFTP known_hosts file missing: {known_hosts}. "
                "SFTP host identity must be provisioned before upload; automatic host-key trust is forbidden."
            )
        self._ssh.load_host_keys(str(known_hosts))
        self._ssh.set_missing_host_key_policy(paramiko.RejectPolicy())

        connect_kwargs = dict(
            hostname       = t.host,
            port           = t.port,
            username       = t.username,
            timeout        = CONNECT_TIMEOUT_S,
            banner_timeout = CONNECT_TIMEOUT_S,
            look_for_keys  = False,
            allow_agent    = False,
        )

        if t.password:
            connect_kwargs["password"] = t.password
        elif t.key_file and str(t.key_file).strip():
            connect_kwargs["key_filename"] = str(t.key_file)

        self._ssh.connect(**connect_kwargs)
        self._sftp = self._ssh.open_sftp()
        self._sftp.get_channel().settimeout(TRANSFER_TIMEOUT_S)
        return self._sftp

    def __exit__(self, *args):
        if self._sftp:
            try:
                self._sftp.close()
            except Exception:
                pass
        if self._ssh:
            try:
                self._ssh.close()
            except Exception:
                pass

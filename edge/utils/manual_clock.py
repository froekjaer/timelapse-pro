"""Temporarily put the Edge clock in manual mode without changing boot policy.

Only callers that have already authorized a clock correction may use this
helper. Stop the actual running time daemons, rather than disable/enable NTP
globally (which may select a different daemon or change its boot policy).

The whole correction runs under the same cross-process ``flock`` that
``edge/scripts/sync-time.sh`` takes, so the periodic GPS/NTP/Headend sync can
neither step the clock nor touch chrony while daemons are temporarily stopped.
A busy or unusable lock refuses the manual change before any mutation.
"""
from __future__ import annotations

import fcntl
import logging
import os
import stat
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
# Bound separately so tests that freeze ``time.monotonic`` cannot stall the
# lock wait loop, and the wait is never driven by a stepped wall clock.
from time import monotonic as _lock_clock, sleep as _lock_sleep

log = logging.getLogger("totp")
_TIME_LOCK = threading.Lock()
_TIME_UNITS = ("chrony.service", "systemd-timesyncd.service")
_READBACK_TOLERANCE_S = 5.0
# Shared with edge/scripts/sync-time.sh (same path, same env override).
# /run is root-only writable on the Edge, so the default cannot be pre-created
# or redirected by an unprivileged account.
TIME_LOCK_ENV = "TIMELAPSE_TIME_LOCK"
DEFAULT_TIME_LOCK = "/run/timelapse-time.lock"
_LOCK_WAIT_S = 30.0


class TimeLockBusy(RuntimeError):
    """Another time-setting process holds the shared lock."""


def time_lock_path() -> str:
    return os.environ.get(TIME_LOCK_ENV) or DEFAULT_TIME_LOCK


@contextmanager
def exclusive_time_lock(wait_s: float | None = None):
    """Hold the cross-process time lock; raise instead of waiting forever."""
    path = time_lock_path()
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode):
            raise RuntimeError(f"Time lock is not a regular file: {path}")
        if os.geteuid() == 0 and meta.st_uid != 0:
            raise RuntimeError(f"Time lock is not root-owned: {path}")
        deadline = _lock_clock() + (_LOCK_WAIT_S if wait_s is None else wait_s)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if _lock_clock() >= deadline:
                    raise TimeLockBusy("Automatic time sync is running") from None
                _lock_sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _command(*args: str) -> str:
    result = subprocess.run(list(args), capture_output=True, text=True,
                            timeout=15, check=False)
    if result.returncode:
        raise RuntimeError(f"{args[0]} {args[1]}: {result.stderr.strip() or 'failed'}")
    return result.stdout.strip()


def _unit_state(unit: str) -> tuple[str, str]:
    # The optional daemon may not be installed. An unknown or transitional
    # state is not silently interpreted as stopped.
    result = subprocess.run(
        ["systemctl", "show", unit, "--property=LoadState", "--property=ActiveState"],
        capture_output=True, text=True, timeout=5, check=False)
    props = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    load, active = props.get("LoadState"), props.get("ActiveState")
    if load in ("not-found", "masked") and active == "inactive":
        return load, active
    if result.returncode or load != "loaded" or active not in ("active", "inactive", "failed"):
        raise RuntimeError(f"Unable to establish stable time service state for {unit}")
    return load, active


_TIMEDATE = ("org.freedesktop.timedate1", "/org/freedesktop/timedate1",
             "org.freedesktop.timedate1")


def _ntp_active() -> bool:
    # NTP is active/enabled at runtime, whereas NTPSynchronized describes
    # whether the clock has actually acquired synchronization.
    #
    # Read the single D-Bus property.  ``timedatectl show`` fetches *all*
    # timedate1 properties, including the RTC time; on Edge boards whose RTC
    # read fails (Edge2, 2026-12-26: "Failed to read RTC: Invalid argument")
    # it exits 1 even for --property=NTP, which made every correction fail.
    value = _command("busctl", "get-property", *_TIMEDATE, "NTP")
    if value not in ("b true", "b false"):
        raise RuntimeError("Unable to establish automatic time state")
    return value == "b true"


def _set_clock(epoch: float) -> None:
    # Set the system clock directly (clock_settime via coreutils), as
    # sync-time.sh does.  ``timedatectl set-time`` goes through timedated,
    # which also touches the RTC and fails on boards with an unreadable RTC.
    # The automatic-time guard above still applies: daemons are stopped and
    # NTP verified inactive before this runs, and restored afterwards.
    _command("date", "-u", "-s", f"@{epoch:.6f}")


def set_manual_clock(epoch: float) -> tuple[bool, str]:
    """Set UTC, read it back, and restore only the services we stopped.

    No persistent enable/disable, changes to time-source configuration, or
    authentication/session changes. Unknown automatic time services fail
    closed. A failure to restore an original time daemon is not success.
    """
    try:
        value = datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (ValueError, OverflowError, OSError) as exc:
        return False, f"Ugyldig tid: {exc}"

    with _TIME_LOCK:
        try:
            lock = exclusive_time_lock()
            lock.__enter__()
        except TimeLockBusy:
            log.warning("Manual Edge clock correction refused: automatic time sync holds the lock")
            return False, "Automatisk tidssynkronisering kører netop nu; prøv igen om et øjeblik"
        except (OSError, RuntimeError) as exc:
            log.error("Manual Edge clock correction refused: time lock unavailable: %s", exc)
            return False, f"Tidslås kunne ikke etableres: {exc}"
        try:
            return _set_manual_clock_locked(epoch, value)
        finally:
            lock.__exit__(None, None, None)


def _set_manual_clock_locked(epoch: float, value: str) -> tuple[bool, str]:
    """Caller holds both the thread lock and the cross-process time lock."""
    restore = []
    errors = []
    original_ntp = None
    clock_set_at = None
    try:
        original_ntp = _ntp_active()
        # Inspect every known daemon before making any change. Never stop
        # an unknown unit based solely on a user's request.
        states = {unit: _unit_state(unit) for unit in _TIME_UNITS}
        for unit, (_, active) in states.items():
            if active == "active":
                # Register restoration before stop: a command can time
                # out after systemd has already accepted the operation.
                restore.append(unit)
                _command("systemctl", "stop", unit)
                if _unit_state(unit)[1] != "inactive":
                    raise RuntimeError(f"Time service did not stop: {unit}")
        if _ntp_active():
            raise RuntimeError("Automatic time remains active; manual clock change refused")
        clock_set_at = time.monotonic()
        _set_clock(epoch)
        if abs(time.time() - (epoch + time.monotonic() - clock_set_at)) > _READBACK_TOLERANCE_S:
            raise RuntimeError("Clock read-back does not match requested UTC")
    except Exception as exc:
        errors.append(str(exc))
    finally:
        # Attempt every restoration, even if an earlier one failed.
        for unit in reversed(restore):
            try:
                _command("systemctl", "start", unit)
                if _unit_state(unit)[1] != "active":
                    raise RuntimeError(f"Time service did not restart: {unit}")
            except Exception as exc:
                errors.append(f"Restoration failed for {unit}: {exc}")
        if original_ntp is not None:
            try:
                if _ntp_active() != original_ntp:
                    errors.append("Original automatic time state was not restored")
            except Exception as exc:
                errors.append(f"Cannot verify restored automatic time state: {exc}")
    if not errors and clock_set_at is not None:
        # A stale source could undo the new clock immediately on restart.
        if abs(time.time() - (epoch + time.monotonic() - clock_set_at)) > _READBACK_TOLERANCE_S:
            errors.append("Clock no longer matches requested UTC after restoration")
    if errors:
        detail = "; ".join(errors)
        log.error("Manual Edge clock correction failed: %s", detail)
        return False, detail
    log.info("Manual Edge clock correction verified; restored time services: %s",
             ", ".join(restore) or "none")
    return True, value

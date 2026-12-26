"""Isolated manual-clock regression tests. No real clock or service mutation."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from edge.utils import manual_clock as clock

TARGET = 1798243200.0
_LOCK_DIR = None
_OLD_LOCK_ENV = None


def setUpModule():
    # The shared cross-process time lock defaults to /run (root-only); use a
    # private temporary lock so these command-model tests stay isolated.
    global _LOCK_DIR, _OLD_LOCK_ENV
    import os
    import tempfile
    _LOCK_DIR = tempfile.mkdtemp(prefix="tl-manual-clock-")
    _OLD_LOCK_ENV = os.environ.get(clock.TIME_LOCK_ENV)
    os.environ[clock.TIME_LOCK_ENV] = os.path.join(_LOCK_DIR, "timelapse-time.lock")


def tearDownModule():
    import os
    import shutil
    if _OLD_LOCK_ENV is None:
        os.environ.pop(clock.TIME_LOCK_ENV, None)
    else:
        os.environ[clock.TIME_LOCK_ENV] = _OLD_LOCK_ENV
    shutil.rmtree(_LOCK_DIR, ignore_errors=True)
CHRONY, TIMESYNCD = clock._TIME_UNITS


class FakeSystem:
    """Systemd/timedatectl model: enabled isn't equivalent to synchronized."""

    def __init__(self, active=(), unknown_ntp=False):
        self.states = {unit: "active" if unit in active else "inactive"
                       for unit in clock._TIME_UNITS}
        self.loads = {unit: "loaded" for unit in clock._TIME_UNITS}
        self.unknown_ntp = unknown_ntp
        self.calls = []
        self.now = TARGET - 3600
        self.fail_on = None
        self.timeout_on = None
        self.bad_readback = False
        self.undo_on_start = False

    def run(self, args, **kwargs):
        self.calls.append(tuple(args))
        result = lambda stdout="", stderr="", code=0: subprocess.CompletedProcess(args, code, stdout, stderr)
        if tuple(args[:2]) == self.fail_on or tuple(args[:3]) == self.fail_on:
            return result(stderr="operation denied", code=1)
        if args[:2] == ["timedatectl", "show"]:
            return result("yes" if self.unknown_ntp or "active" in self.states.values() else "no")
        if args[:2] == ["systemctl", "show"]:
            return result(f"LoadState={self.loads[args[2]]}\nActiveState={self.states[args[2]]}\n")
        if args[:2] == ["systemctl", "stop"]:
            self.states[args[2]] = "inactive"
            if tuple(args[:3]) == self.timeout_on:
                raise subprocess.TimeoutExpired(args, timeout=15)
            return result()
        if args[:2] == ["systemctl", "start"]:
            self.states[args[2]] = "active"
            if self.undo_on_start:
                self.now = TARGET - 3600
            return result()
        if args[:2] == ["timedatectl", "set-time"]:
            if self.unknown_ntp or "active" in self.states.values():
                return result(stderr="Automatic time synchronization is enabled", code=1)
            if not self.bad_readback:
                self.now = TARGET
            return result()
        raise AssertionError(f"Unexpected command: {args}")

    def execute(self):
        with patch.object(clock.subprocess, "run", self.run), \
                patch.object(clock.time, "time", lambda: self.now), \
                patch.object(clock.time, "monotonic", lambda: 10.0):
            return clock.set_manual_clock(TARGET)

    def mutations(self):
        return [args[:3] if args[0] == "systemctl" else args[:2] for args in self.calls
                if args[1] in ("stop", "start", "set-time")]


class TestManualClock(unittest.TestCase):
    def test_chrony_active_but_unsynced_offline_gross_skew(self):
        fake = FakeSystem([CHRONY])
        self.assertTrue(fake.execute()[0])
        self.assertEqual(fake.mutations(), [
            ("systemctl", "stop", CHRONY), ("timedatectl", "set-time"),
            ("systemctl", "start", CHRONY)])
        self.assertEqual(fake.states[CHRONY], "active")

    def test_timesyncd_restored_not_chrony(self):
        fake = FakeSystem([TIMESYNCD])
        self.assertTrue(fake.execute()[0])
        self.assertEqual(fake.mutations(), [
            ("systemctl", "stop", TIMESYNCD), ("timedatectl", "set-time"),
            ("systemctl", "start", TIMESYNCD)])
        self.assertEqual(fake.states[CHRONY], "inactive")

    def test_manual_mode_left_manual(self):
        fake = FakeSystem()
        self.assertTrue(fake.execute()[0])
        self.assertEqual(fake.mutations(), [("timedatectl", "set-time")])

    def test_missing_and_masked_optional_units(self):
        fake = FakeSystem()
        fake.loads = {CHRONY: "not-found", TIMESYNCD: "masked"}
        self.assertTrue(fake.execute()[0])

    def test_both_active_services_restored(self):
        fake = FakeSystem([CHRONY, TIMESYNCD])
        self.assertTrue(fake.execute()[0])
        self.assertEqual(fake.states, {CHRONY: "active", TIMESYNCD: "active"})
        self.assertEqual(fake.mutations(), [
            ("systemctl", "stop", CHRONY), ("systemctl", "stop", TIMESYNCD),
            ("timedatectl", "set-time"), ("systemctl", "start", TIMESYNCD),
            ("systemctl", "start", CHRONY)])

    def test_unknown_auto_service_no_clock_mutation(self):
        fake = FakeSystem([CHRONY], unknown_ntp=True)
        self.assertFalse(fake.execute()[0])
        self.assertNotIn(("timedatectl", "set-time"), fake.mutations())
        self.assertEqual(fake.states[CHRONY], "active")

    def test_set_time_failure_restores_original_service(self):
        fake = FakeSystem([CHRONY])
        fake.fail_on = ("timedatectl", "set-time")
        self.assertFalse(fake.execute()[0])
        self.assertEqual(fake.states[CHRONY], "active")

    def test_stop_timeout_after_side_effect_restored(self):
        fake = FakeSystem([CHRONY])
        fake.timeout_on = ("systemctl", "stop", CHRONY)
        self.assertFalse(fake.execute()[0])
        self.assertNotIn(("timedatectl", "set-time"), fake.mutations())
        self.assertEqual(fake.states[CHRONY], "active")

    def test_restore_failure_not_success_and_other_daemon_restored(self):
        fake = FakeSystem([CHRONY, TIMESYNCD])
        fake.fail_on = ("systemctl", "start", TIMESYNCD)
        success, detail = fake.execute()
        self.assertFalse(success)
        self.assertIn("Restoration failed", detail)
        self.assertEqual(fake.states[CHRONY], "active")

    def test_readback_failure_restores_original_daemon(self):
        fake = FakeSystem([CHRONY])
        fake.bad_readback = True
        self.assertFalse(fake.execute()[0])
        self.assertEqual(fake.states[CHRONY], "active")

    def test_stale_source_undoing_time_not_reported_success(self):
        fake = FakeSystem([CHRONY])
        fake.undo_on_start = True
        success, detail = fake.execute()
        self.assertFalse(success)
        self.assertIn("after restoration", detail)

    def test_unknown_service_state_rejected_before_change(self):
        fake = FakeSystem([CHRONY])
        fake.states[TIMESYNCD] = "activating"
        self.assertFalse(fake.execute()[0])
        self.assertEqual(fake.mutations(), [])


if __name__ == "__main__":
    unittest.main()

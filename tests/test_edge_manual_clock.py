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
SET_CLOCK = ("date", "-u", "-s")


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
        # Edge2 2026-12-26: timedated cannot read the RTC, so every
        # ``timedatectl show``/``set-time`` fails while D-Bus properties work.
        self.rtc_broken = False

    def run(self, args, **kwargs):
        self.calls.append(tuple(args))
        result = lambda stdout="", stderr="", code=0: subprocess.CompletedProcess(args, code, stdout, stderr)
        if tuple(args[:2]) == self.fail_on or tuple(args[:3]) == self.fail_on:
            return result(stderr="operation denied", code=1)
        ntp_on = self.unknown_ntp or "active" in self.states.values()
        if args[:2] == ["timedatectl", "show"]:
            if self.rtc_broken:
                return result(stderr="Failed to parse bus message: Invalid argument", code=1)
            return result("yes" if ntp_on else "no")
        if args[:2] == ["busctl", "get-property"]:
            assert args[2:] == ["org.freedesktop.timedate1", "/org/freedesktop/timedate1",
                                "org.freedesktop.timedate1", "NTP"], args
            return result("b true" if ntp_on else "b false")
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
            if self.rtc_broken:
                return result(stderr="Failed to set time: Failed to read RTC: Invalid argument", code=1)
            if ntp_on:
                return result(stderr="Automatic time synchronization is enabled", code=1)
            if not self.bad_readback:
                self.now = TARGET
            return result()
        if args[:3] == ["date", "-u", "-s"]:
            assert args[3].startswith("@") and abs(float(args[3][1:]) - TARGET) < 1e-3, args
            if not self.bad_readback:
                self.now = TARGET
            return result(stdout="set")
        raise AssertionError(f"Unexpected command: {args}")

    def execute(self):
        with patch.object(clock.subprocess, "run", self.run), \
                patch.object(clock.time, "time", lambda: self.now), \
                patch.object(clock.time, "monotonic", lambda: 10.0):
            return clock.set_manual_clock(TARGET)

    def mutations(self):
        return [args[:3] if args[0] in ("systemctl", "date") else args[:2] for args in self.calls
                if args[1] in ("stop", "start", "set-time") or args[:3] == ("date", "-u", "-s")]


class TestManualClock(unittest.TestCase):
    def test_chrony_active_but_unsynced_offline_gross_skew(self):
        fake = FakeSystem([CHRONY])
        self.assertTrue(fake.execute()[0])
        self.assertEqual(fake.mutations(), [
            ("systemctl", "stop", CHRONY), SET_CLOCK,
            ("systemctl", "start", CHRONY)])
        self.assertEqual(fake.states[CHRONY], "active")

    def test_timesyncd_restored_not_chrony(self):
        fake = FakeSystem([TIMESYNCD])
        self.assertTrue(fake.execute()[0])
        self.assertEqual(fake.mutations(), [
            ("systemctl", "stop", TIMESYNCD), SET_CLOCK,
            ("systemctl", "start", TIMESYNCD)])
        self.assertEqual(fake.states[CHRONY], "inactive")

    def test_manual_mode_left_manual(self):
        fake = FakeSystem()
        self.assertTrue(fake.execute()[0])
        self.assertEqual(fake.mutations(), [SET_CLOCK])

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
            SET_CLOCK, ("systemctl", "start", TIMESYNCD),
            ("systemctl", "start", CHRONY)])

    def test_unknown_auto_service_no_clock_mutation(self):
        fake = FakeSystem([CHRONY], unknown_ntp=True)
        self.assertFalse(fake.execute()[0])
        self.assertNotIn(SET_CLOCK, fake.mutations())
        self.assertEqual(fake.states[CHRONY], "active")

    def test_set_time_failure_restores_original_service(self):
        fake = FakeSystem([CHRONY])
        fake.fail_on = SET_CLOCK
        self.assertFalse(fake.execute()[0])
        self.assertEqual(fake.states[CHRONY], "active")

    def test_stop_timeout_after_side_effect_restored(self):
        fake = FakeSystem([CHRONY])
        fake.timeout_on = ("systemctl", "stop", CHRONY)
        self.assertFalse(fake.execute()[0])
        self.assertNotIn(SET_CLOCK, fake.mutations())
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


class TestBrokenRtcEdge2(unittest.TestCase):
    """Regression for Edge2 2026-12-26: timedated cannot read the RTC.

    ``timedatectl show --property=NTP --value`` exited 1 ("Failed to parse bus
    message: Invalid argument") and ``timedatectl status`` reported "Failed to
    read RTC", while ``busctl get-property ... NTP`` returned ``b true``.
    """

    def test_correction_succeeds_without_timedatectl(self):
        fake = FakeSystem([CHRONY])
        fake.rtc_broken = True
        success, detail = fake.execute()
        self.assertTrue(success, detail)
        self.assertEqual(fake.mutations(), [
            ("systemctl", "stop", CHRONY), SET_CLOCK, ("systemctl", "start", CHRONY)])
        self.assertFalse([c for c in fake.calls if c[0] == "timedatectl"],
                         "timedatectl must not be used: it fails on an unreadable RTC")
        self.assertEqual(fake.states[CHRONY], "active")

    def test_ntp_state_read_via_single_dbus_property(self):
        fake = FakeSystem([CHRONY])
        fake.rtc_broken = True
        fake.execute()
        reads = [c for c in fake.calls if c[:2] == ("busctl", "get-property")]
        # before change, after stopping daemons, after restoration
        self.assertEqual(len(reads), 3)

    def test_unknown_dbus_answer_fails_closed_before_mutation(self):
        fake = FakeSystem([CHRONY])
        original = fake.run

        def run(args, **kwargs):
            if args[:2] == ["busctl", "get-property"]:
                return subprocess.CompletedProcess(args, 0, "s \"maybe\"", "")
            return original(args, **kwargs)
        fake.run = run
        success, detail = fake.execute()
        self.assertFalse(success)
        self.assertIn("automatic time state", detail)
        self.assertEqual(fake.mutations(), [])

    def test_busctl_failure_fails_closed_before_mutation(self):
        fake = FakeSystem([CHRONY])
        fake.fail_on = ("busctl", "get-property")
        self.assertFalse(fake.execute()[0])
        self.assertEqual(fake.mutations(), [])
        self.assertEqual(fake.states[CHRONY], "active")

    def test_automatic_time_still_active_refuses_date_set(self):
        # Policy preserved: if NTP stays active after stopping known daemons
        # (an unknown time service), the clock is never stepped by hand.
        fake = FakeSystem([CHRONY], unknown_ntp=True)
        fake.rtc_broken = True
        self.assertFalse(fake.execute()[0])
        self.assertNotIn(SET_CLOCK, fake.mutations())
        self.assertEqual(fake.states[CHRONY], "active")

    def test_set_clock_failure_restores_daemon_and_reports(self):
        fake = FakeSystem([CHRONY])
        fake.rtc_broken = True
        fake.fail_on = SET_CLOCK
        success, detail = fake.execute()
        self.assertFalse(success)
        self.assertIn("date -u", detail)
        self.assertEqual(fake.states[CHRONY], "active")

    def test_readback_still_enforced_with_date_setter(self):
        fake = FakeSystem([CHRONY])
        fake.rtc_broken = True
        fake.bad_readback = True
        success, detail = fake.execute()
        self.assertFalse(success)
        self.assertIn("read-back", detail)


if __name__ == "__main__":
    unittest.main()

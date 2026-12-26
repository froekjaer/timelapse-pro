"""Shared process lock between manual clock correction and sync-time.sh.

PR #332 / Edge2 P0: the technician's phone/browser clock correction (TOTP
service, edge/utils/manual_clock.py) temporarily stops chrony/timesyncd. The
periodic timesync timer (edge/scripts/sync-time.sh) must not step the clock or
touch chrony in that window, and neither may block the other permanently.

Everything here is isolated: a temporary lock file, fake gpspipe/chronyc/curl/
date binaries on PATH and the existing FakeSystem command model. No real clock,
systemd unit or network is touched.
"""
from __future__ import annotations

import ast
import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from edge.utils import manual_clock as clock  # noqa: E402
from tests.test_edge_manual_clock import CHRONY, TARGET, FakeSystem  # noqa: E402

SYNC_TIME = ROOT / "edge" / "scripts" / "sync-time.sh"
HEADEND_EPOCH = 1798243200
FLOCK = shutil.which("flock")


def _hold_lock(path: str, seconds: float) -> subprocess.Popen:
    """Hold the lock from a separate process, as the timer would."""
    proc = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(f"""
            import fcntl, os, sys, time
            fd = os.open({path!r}, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            sys.stdout.write("locked\\n"); sys.stdout.flush()
            time.sleep({seconds})
        """)],
        stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "locked"
    return proc


def _lock_is_held(path: str) -> bool:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


class LockEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tl-timelock-"))
        self.lock = str(self.tmp / "timelapse-time.lock")
        self._old_env = os.environ.get(clock.TIME_LOCK_ENV)
        os.environ[clock.TIME_LOCK_ENV] = self.lock
        self._old_wait = clock._LOCK_WAIT_S
        clock._LOCK_WAIT_S = 0.3

    def tearDown(self):
        clock._LOCK_WAIT_S = self._old_wait
        if self._old_env is None:
            os.environ.pop(clock.TIME_LOCK_ENV, None)
        else:
            os.environ[clock.TIME_LOCK_ENV] = self._old_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ── sync-time.sh harness ─────────────────────────────────────────────
    def run_sync(self, *, gps=False, headend=True, wait_s="1", flock_bin=None,
                 extra_env=None, curl_body=None) -> tuple[subprocess.CompletedProcess, list[str]]:
        fake = self.tmp / "bin"
        fake.mkdir(exist_ok=True)
        sets = self.tmp / "date-sets.log"
        sets.write_text("")
        scripts = {
            # Record clock steps instead of performing them; delegate reads.
            "date": f"""#!/bin/bash
                for a in "$@"; do if [[ "$a" == "-s" ]]; then echo "$*" >> {sets}; exit 0; fi; done
                exec /bin/date "$@"
            """,
            "curl": ("#!/bin/bash\necho '{\"unix\": %d}'\n" % HEADEND_EPOCH) if headend
                    else "#!/bin/bash\nexit 7\n",
        }
        if curl_body is not None:
            scripts["curl"] = curl_body
        if gps:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(HEADEND_EPOCH))
            line = '{"class":"TPV","mode":3,"time":"%s"}' % stamp
            scripts["gpspipe"] = f"#!/bin/bash\necho '{line}'\necho '{line}'\n"
        for name, body in scripts.items():
            path = fake / name
            path.write_text(textwrap.dedent(body))
            path.chmod(0o755)
        # A PATH without chronyc/chronyd/gpspipe unless faked above.
        sysbin = self.tmp / "sysbin"
        sysbin.mkdir(exist_ok=True)
        for tool in ("bash", "python3", "mkdir", "dirname", "tee", "awk", "grep", "tr",
                     "timeout", "flock", "cat"):
            src = shutil.which(tool)
            if src and not (sysbin / tool).exists():
                (sysbin / tool).symlink_to(src)
        env = {
            "PATH": f"{fake}:{sysbin}",
            "TIMELAPSE_TIME_LOCK": self.lock,
            "TIMELAPSE_TIME_LOCK_WAIT_S": wait_s,
            "TIMELAPSE_TIME_SYNC_LOG": str(self.tmp / "time-sync.log"),
            "TIMELAPSE_HEADEND_URL": "https://headend.invalid",
            "TIMELAPSE_BOOTSTRAP_CONFIG": str(self.tmp / "absent.yaml"),
        }
        if flock_bin:
            env["TIMELAPSE_FLOCK_BIN"] = flock_bin
        env.update(extra_env or {})
        result = subprocess.run(["bash", str(SYNC_TIME)], env=env, capture_output=True,
                                text=True, timeout=60)
        return result, [l for l in sets.read_text().splitlines() if l]

    def log_text(self) -> str:
        path = self.tmp / "time-sync.log"
        return path.read_text() if path.exists() else ""


@unittest.skipUnless(FLOCK, "util-linux flock not installed")
class TestSyncTimeHonoursManualCorrection(LockEnv):
    def test_timer_skips_without_stepping_clock_while_manual_correction_holds_lock(self):
        with clock.exclusive_time_lock(wait_s=0):
            result, sets = self.run_sync(wait_s="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sets, [], "timer stepped the clock during manual correction")
        self.assertIn("springer denne kørsel over", self.log_text())

    def test_timer_waits_for_short_manual_correction_then_syncs(self):
        holder = _hold_lock(self.lock, 1.0)
        try:
            result, sets = self.run_sync(wait_s="10")
        finally:
            holder.wait(timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(sets), 1)
        self.assertIn(f"@{HEADEND_EPOCH}", sets[0])

    def test_timer_holds_lock_while_it_runs_and_releases_it(self):
        probe = self.tmp / "held.txt"
        # The fake Headend probes the shared lock from inside the timer run.
        curl = textwrap.dedent(f"""\
            #!/bin/bash
            {sys.executable} -c 'import fcntl,os
            fd=os.open("{self.lock}", os.O_RDWR)
            try: fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB); print("free")
            except BlockingIOError: print("held")' > {probe}
            echo '{{"unix": {HEADEND_EPOCH}}}'
        """)
        result, sets = self.run_sync(curl_body=curl)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(probe.read_text().strip(), "held")
        self.assertEqual(len(sets), 1)
        self.assertFalse(_lock_is_held(self.lock), "lock not released when timer exited")

    def test_offline_keeps_manually_corrected_clock(self):
        # No GPS, no NTP, no Headend: the timer must not invent a time.
        result, sets = self.run_sync(gps=False, headend=False)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(sets, [])
        self.assertIn("ikke tilgængelige", self.log_text())

    def test_sync_reestablished_from_headend_after_offline_period(self):
        self.run_sync(headend=False)
        result, sets = self.run_sync(headend=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sets, [f"-s @{HEADEND_EPOCH}"])

    def test_validated_gps_still_has_priority_over_headend(self):
        result, sets = self.run_sync(gps=True, headend=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sets, [f"-u -s @{HEADEND_EPOCH}"])
        self.assertIn("GPS-fix", self.log_text())

    def test_symlinked_lock_path_refused_without_clock_change(self):
        target = self.tmp / "elsewhere"
        target.write_text("")
        os.symlink(target, self.lock)
        result, sets = self.run_sync()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(sets, [])
        self.assertIn("symlink", self.log_text())

    def test_missing_flock_keeps_time_sync_available_and_says_so(self):
        result, sets = self.run_sync(flock_bin="flock-not-installed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sets, [f"-s @{HEADEND_EPOCH}"])
        self.assertIn("uden fælles proceslås", self.log_text())


class TestManualCorrectionHonoursTimer(LockEnv):
    def test_manual_correction_refused_without_mutation_while_timer_holds_lock(self):
        holder = _hold_lock(self.lock, 3.0)
        try:
            fake = FakeSystem([CHRONY])
            success, detail = fake.execute()
        finally:
            holder.kill()
            holder.wait(timeout=10)
        self.assertFalse(success)
        self.assertIn("prøv igen", detail)
        self.assertEqual(fake.calls, [], "no systemctl/timedatectl call may happen while locked out")
        self.assertEqual(fake.states[CHRONY], "active")

    def test_lock_held_across_whole_stop_set_restore_sequence(self):
        fake = FakeSystem([CHRONY])
        observed = []
        original_run = fake.run

        def run(args, **kwargs):
            if args[:2] in (["systemctl", "stop"], ["timedatectl", "set-time"],
                            ["systemctl", "start"]):
                observed.append((tuple(args[:2]), _lock_is_held(self.lock)))
            return original_run(args, **kwargs)

        fake.run = run
        self.assertTrue(fake.execute()[0])
        self.assertEqual([held for _, held in observed], [True, True, True])
        self.assertFalse(_lock_is_held(self.lock))

    def test_lock_released_after_failed_correction_so_sync_can_recover(self):
        fake = FakeSystem([CHRONY])
        fake.fail_on = ("timedatectl", "set-time")
        self.assertFalse(fake.execute()[0])
        self.assertEqual(fake.states[CHRONY], "active")
        self.assertFalse(_lock_is_held(self.lock))
        # A later correction is not blocked by the failed one.
        self.assertTrue(FakeSystem([CHRONY]).execute()[0])

    def test_concurrent_corrections_in_one_process_are_serialised(self):
        # One patch for both threads (nested per-thread patches would leak);
        # each thread is routed to its own command model.
        from unittest.mock import patch
        local = threading.local()
        fakes = [FakeSystem([CHRONY]) for _ in range(2)]
        in_window = []
        overlap = []

        def dispatch(args, **kwargs):
            fake = local.fake
            if args[:2] == ["systemctl", "stop"]:
                in_window.append(fake)
                if len(in_window) > 1:
                    overlap.append(True)
                time.sleep(0.05)
            result = fake.run(args, **kwargs)
            if args[:2] == ["systemctl", "start"]:
                in_window.remove(fake)
            return result

        results = []

        def worker(fake):
            local.fake = fake
            results.append(clock.set_manual_clock(TARGET))

        with patch.object(clock.subprocess, "run", dispatch), \
                patch.object(clock.time, "time", lambda: local.fake.now), \
                patch.object(clock.time, "monotonic", lambda: 10.0), \
                patch.object(clock, "_LOCK_WAIT_S", 10.0):
            threads = [threading.Thread(target=worker, args=(f,)) for f in fakes]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
        self.assertEqual(overlap, [])
        self.assertEqual([ok for ok, _ in results], [True, True])

    def test_symlinked_lock_path_refused_before_any_mutation(self):
        target = self.tmp / "elsewhere"
        target.write_text("")
        os.symlink(target, self.lock)
        fake = FakeSystem([CHRONY])
        success, detail = fake.execute()
        self.assertFalse(success)
        self.assertIn("Tidslås", detail)
        self.assertEqual(fake.calls, [])

    def test_unwritable_lock_location_fails_closed(self):
        os.environ[clock.TIME_LOCK_ENV] = str(self.tmp / "missing-dir" / "lock")
        fake = FakeSystem([CHRONY])
        self.assertFalse(fake.execute()[0])
        self.assertEqual(fake.calls, [])


class TestPackagingAndImport(unittest.TestCase):
    def test_both_sides_use_the_same_lock_path(self):
        script = SYNC_TIME.read_text()
        self.assertIn(f'TIME_LOCK="${{{clock.TIME_LOCK_ENV}:-{clock.DEFAULT_TIME_LOCK}}}"', script)
        self.assertTrue(clock.DEFAULT_TIME_LOCK.startswith("/run/"))
        # Lock is taken before any clock-changing command (comments ignored).
        code = "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
        lock_pos = code.index('"$FLOCK_BIN" -w')
        for cmd in ('date -u -s', 'date -s', 'chronyc offline', 'chronyc online',
                    'chronyc makestep', 'chronyd -q'):
            self.assertLess(lock_pos, code.index(cmd), cmd)

    def test_totp_service_edge_imports_are_shipped_in_release_artifact(self):
        main = (ROOT / "headend" / "main.py").read_text()
        collector = main.split("def _collect_release_outputs", 1)[1].split("\ndef ", 1)[0]
        shipped_dirs = {seg for seg in ("utils", "camera") if f'root / "edge" / "{seg}"' in collector}
        self.assertIn("utils", shipped_dirs)
        tree = ast.parse((ROOT / "edge" / "scripts" / "totp-service.py").read_text())
        edge_imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                top = node.module.split(".")[0]
                if (ROOT / "edge" / top).is_dir() or (ROOT / "edge" / f"{top}.py").is_file():
                    edge_imports.add(node.module)
        self.assertIn("utils.manual_clock", edge_imports)
        for module in edge_imports:
            parts = module.split(".")
            path = ROOT / "edge" / Path(*parts)
            self.assertTrue(path.with_suffix(".py").is_file() or (path / "__init__.py").is_file(), module)
            if len(parts) > 1:
                self.assertIn(parts[0], shipped_dirs | {"camera"}, module)
                self.assertTrue((ROOT / "edge" / parts[0] / "__init__.py").is_file(), module)
            else:
                # Top-level edge/*.py is globbed by the collector.
                self.assertIn('(root / "edge").glob("*.py")', collector)

    def test_manual_clock_is_root_owned_runtime_file_restarting_totp(self):
        agent = (ROOT / "edge" / "agent.py").read_text()
        block = agent.split("management_runtime_paths = {", 1)[1].split("}", 1)[0]
        self.assertIn('"edge/utils/manual_clock.py"', block)
        self.assertIn('"edge/scripts/sync-time.sh"', block)
        self.assertIn('"edge/scripts/totp-service.py"', block)

    def test_module_imports_like_the_totp_service_with_stdlib_only(self):
        # Same sys.path shape as totp-service.py: EDGE_ROOT first, isolated
        # interpreter, no repository root and no third-party packages needed.
        code = textwrap.dedent(f"""
            import sys
            sys.path.insert(0, {str(ROOT / 'edge')!r})
            from utils.manual_clock import set_manual_clock, exclusive_time_lock, DEFAULT_TIME_LOCK
            import utils.manual_clock as m
            assert m.__file__.startswith({str(ROOT / 'edge')!r}), m.__file__
            print(DEFAULT_TIME_LOCK)
        """)
        result = subprocess.run([sys.executable, "-I", "-S", "-c", code], capture_output=True,
                                text=True, timeout=30, cwd=tempfile.gettempdir())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "/run/timelapse-time.lock")


if __name__ == "__main__":
    unittest.main()

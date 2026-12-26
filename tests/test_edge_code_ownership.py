"""Root-executed Edge code must be root-owned (Edge2 finding 2026-12-26).

The legacy image injection chowned /opt/timelapse recursively to `timelapse`
(uid 1001) although every Edge service runs as root.  The system-baseline step
``code_ownership`` fixes this in a targeted way.  Tests run unprivileged: the
legacy owner is simulated through ``lstat`` and chown/chmod are recorded.
"""
import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "timelapse_system_baseline", ROOT / "edge" / "scripts" / "timelapse_system_baseline.py")
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)

LEGACY_UID = 1001


class Tree:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="tl-own-"))
        r = self.root
        edge = r / "opt/timelapse/edge"
        for d in ("utils", "scripts", "ssh"):
            (edge / d).mkdir(parents=True)
        self.files = {
            "manual_clock": (edge / "utils/manual_clock.py", 0o664),
            "script": (edge / "scripts/sync-time.sh", 0o775),
            "tunnel_key": (edge / "ssh/tunnel_key", 0o600),
            "config": (edge / "config.yaml", 0o644),
            "venv_py": (r / "opt/timelapse/venv/bin/python3", 0o755),
            "data": (r / "data/timelapse_edge.db", 0o666),
            "etc": (r / "etc/timelapse/bt-config.yaml", 0o660),
            "run": (r / "run/timelapse/agent-features.json", 0o666),
        }
        for path, mode in self.files.values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
            path.chmod(mode)
        (edge / "utils").chmod(0o775)
        os.symlink("/etc/passwd", edge / "utils/evil_link")
        os.mkfifo(edge / "scripts/a_fifo")
        self.legacy = {str(r / "opt/timelapse")}  # everything under it is legacy-owned
        self.chowns, self.chmods = [], []

    def lstat(self, path, *a, **k):
        # Simulate ownership independently of who runs the tests: code under
        # opt/timelapse starts legacy-owned; a recorded chown makes it root.
        st = os_lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return st
        values = list(st)
        if str(path) in getattr(self, "fixed", set()):
            values[stat.ST_UID] = values[stat.ST_GID] = 0
        elif str(path).startswith(str(self.root / "opt/timelapse")):
            values[stat.ST_UID] = values[stat.ST_GID] = LEGACY_UID
        return os.stat_result(values)

    def chown(self, path, uid, gid, follow_symlinks=True):
        self.chowns.append((str(path), uid, gid, follow_symlinks))
        self.fixed = getattr(self, "fixed", set()) | {str(path)}

    def chmod(self, path, mode, *a, **k):
        self.chmods.append((str(path), mode))
        os_chmod(path, mode)

    def run(self, apply=True):
        with patch.object(baseline.os, "lstat", self.lstat), \
                patch.object(baseline.os, "chown", self.chown), \
                patch.object(baseline.os, "chmod", self.chmod):
            return baseline.code_ownership(self.root, apply)


os_lstat = os.lstat
os_chmod = os.chmod


class TestCodeOwnership(unittest.TestCase):
    def setUp(self):
        self.t = Tree()

    def p(self, key):
        return str(self.t.files[key][0])

    def test_root_imported_code_becomes_root_owned_without_following_links(self):
        result = self.t.run()
        chowned = {c[0] for c in self.t.chowns}
        for key in ("manual_clock", "script", "tunnel_key", "config", "venv_py"):
            self.assertIn(self.p(key), chowned, key)
        self.assertIn(str(self.t.root / "opt/timelapse/edge/utils"), chowned)
        self.assertIn(str(self.t.root / "opt/timelapse"), chowned)
        self.assertTrue(all(c[1:] == (0, 0, False) for c in self.t.chowns))
        self.assertNotIn(str(self.t.root / "opt/timelapse/edge/utils/evil_link"), chowned)
        self.assertNotIn(str(self.t.root / "opt/timelapse/edge/scripts/a_fifo"), chowned)
        self.assertEqual(result["skipped_symlinks"], 1)
        self.assertEqual(result["skipped_special"], 1)
        self.assertEqual(result["status"], "changed")

    def test_only_group_other_write_bits_removed_read_kept(self):
        self.t.run()
        modes = {path: mode for path, mode in self.t.chmods}
        self.assertEqual(modes[self.p("manual_clock")], 0o644)
        self.assertEqual(modes[self.p("script")], 0o755)
        self.assertEqual(modes[str(self.t.root / "opt/timelapse/edge/utils")], 0o755)
        # Already safe modes are never touched (no widening, no narrowing).
        self.assertNotIn(self.p("tunnel_key"), modes)
        self.assertNotIn(self.p("config"), modes)
        self.assertEqual(stat.S_IMODE(os_lstat(self.p("tunnel_key")).st_mode), 0o600)

    def test_data_config_and_runtime_paths_untouched(self):
        self.t.run()
        touched = {c[0] for c in self.t.chowns} | {m[0] for m in self.t.chmods}
        for key in ("data", "etc", "run"):
            self.assertNotIn(self.p(key), touched, key)
        self.assertEqual(stat.S_IMODE(os_lstat(self.p("data")).st_mode), 0o666)

    def test_dry_run_reports_without_changing(self):
        result = self.t.run(apply=False)
        self.assertEqual(self.t.chowns, [])
        self.assertEqual(self.t.chmods, [])
        self.assertGreater(result["owner_fixed"], 0)
        self.assertTrue(result["examples"])

    def test_idempotent_second_run_is_ok(self):
        self.t.run()
        self.t.chowns.clear()
        self.t.chmods.clear()
        result = self.t.run()
        self.assertEqual((self.t.chowns, self.t.chmods), ([], []))
        self.assertEqual(result["status"], "ok")

    def test_symlinked_code_root_is_not_followed(self):
        venv = self.t.root / "opt/timelapse/venv"
        os.rename(venv, self.t.root / "elsewhere")
        os.symlink(self.t.root / "elsewhere", venv)
        self.t.run()
        self.assertFalse([c for c in self.t.chowns if "elsewhere" in c[0] or c[0].startswith(str(venv))])


class TestActivationOrder(unittest.TestCase):
    def test_code_ownership_runs_first_in_baseline(self):
        self.assertEqual(baseline.STEPS[0][0], "code_ownership")

    def test_updater_runs_baseline_before_restarting_root_totp(self):
        # Holds for the current agent and, as checked on 2026-12-26, for the
        # installed v2.8.1-lab.68 agent that performs the next update.
        agent = (ROOT / "edge" / "agent.py").read_text()
        block = agent.split("def _run_artifact_app_update", 1)[1]
        baseline_restart = block.index('"timelapse-system-baseline.service"')
        totp_restart = block.index('for service in ("timelapse-totp.service",):')
        self.assertLess(baseline_restart, totp_restart)
        self.assertIn('"edge/scripts/timelapse_system_baseline.py"',
                      agent.split("management_runtime_paths = {", 1)[1].split("}", 1)[0])


if __name__ == "__main__":
    unittest.main()

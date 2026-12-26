"""Phase-1 dataloss/queue regression tests (Edge NO-GO review 2026-12-13).

Covers: restart must not mark customer-SFTP delivered, per-target retry
with backoff and no permanent cap, head-of-line isolation, SFTP
independence from the Headend API timeslot, duplicate-delivery guards,
size-verified SFTP receipt, and retention preserving undelivered files.

Stdlib unittest only; paramiko and agent imports are stubbed so the suite
runs in an isolated checkout without device dependencies.
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# --- stubs for device-only dependencies -------------------------------------
_paramiko = types.ModuleType("paramiko")
_paramiko.SFTPClient = object
_paramiko.SSHClient = object
_paramiko.RejectPolicy = object
sys.modules.setdefault("paramiko", _paramiko)
sys.modules.setdefault("yaml", types.ModuleType("yaml"))

db_mod = _load("phase1_database", "edge/utils/database.py")
sftp_mod = _load("phase1_sftp", "edge/upload/sftp.py")
buffer_mod = _load("phase1_buffer", "edge/capture/buffer.py")
EdgeDatabase = db_mod.EdgeDatabase


_STUB_SAVED: dict = {}


def _stub_module(name: str, **attrs):
    # Remember what was there so the stubs can be removed again once the
    # agent module has bound its imports; leaving non-package stubs such as
    # ``utils`` in sys.modules breaks later test modules that import real
    # submodules (e.g. ``utils.manual_clock``).
    _STUB_SAVED.setdefault(name, sys.modules.get(name))
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


for _pkg in ("camera", "diagnostics", "capture", "config", "upload",
             "tunnel", "utils"):
    _stub_module(_pkg)
_stub_module("camera.registry", get_driver=lambda *a, **k: None)
_stub_module("diagnostics.camera_diagnostics",
             collect_camera_diagnostics=lambda *a, **k: {})
_stub_module("camera.relay", RelayController=object)
_stub_module("capture.quality", QualityChecker=object)
_stub_module("capture.buffer", CircularBuffer=buffer_mod.CircularBuffer)
_stub_module("config.manager", ConfigManager=object)
_stub_module("diagnostics.collector", DiagnosticsCollector=object)
_stub_module("upload.sftp", UploadManager=sftp_mod.UploadManager)
_stub_module("upload.headend_client", HeadendClient=object)
_stub_module("headend_maintenance", HeadendMaintenanceWindow=object)
_stub_module("security", verify_update_artifact=lambda *a, **k: None)
_stub_module(
    "update_lifecycle",
    cleanup_pending_app_update=lambda *a, **k: None,
    load_pending_app_update=lambda *a, **k: None,
    mark_pending_app_update_awaiting_restart=lambda *a, **k: None,
    mark_pending_app_update_health_confirmed=lambda *a, **k: None,
    pending_app_update_path=lambda *a, **k: None,
    release_receipt_matches_artifact=lambda *a, **k: None,
    restore_previous_app_release=lambda *a, **k: None,
    write_pending_app_update=lambda *a, **k: None,
    write_post_restart_guard=lambda *a, **k: None,
)
_stub_module("tunnel.ssh_manager", SshTunnelManager=object)
_stub_module("utils.database", EdgeDatabase=EdgeDatabase)
agent_mod = _load("phase1_agent", "edge/agent.py")
for _name, _orig in _STUB_SAVED.items():
    if _orig is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _orig


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.cfg = {"storage": {"db_path": str(self.dir / "edge.db"),
                                "local_path": str(self.dir)}}
        self.db = EdgeDatabase(self.cfg)
        self._seq = 0

    def tearDown(self):
        self._tmp.cleanup()

    def add_capture(self, name=None, content=b"image-bytes"):
        self._seq += 1
        path = self.dir / (name or f"cap_{self._seq:03d}.jpg")
        path.write_bytes(content)
        cid = self.db.insert_capture(
            device_id="TL-TEST", filepath=path, sha256="a" * 64,
            captured_at=datetime(2026, 12, 1, tzinfo=timezone.utc)
            + timedelta(hours=self._seq))
        return cid, path

    def pending_ids(self, target, **kw):
        return [r["id"] for r in self.db.get_pending_uploads(target, **kw)]


class RestartDatalossTest(_Base):
    def test_restart_does_not_mark_customer_sftp_delivered(self):
        cid, _ = self.add_capture()
        self.db.mark_uploaded(cid, "primary")
        # Simulated agent/DB restart (the old migration ran on every init).
        db2 = EdgeDatabase(self.cfg)
        self.assertEqual(db2.get_capture(cid)["uploaded_secondary"], 0)
        self.assertEqual(
            [r["id"] for r in db2.get_pending_uploads("customer_sftp")], [cid])

    def test_unknown_target_fails_loudly_not_as_customer_sftp(self):
        cid, _ = self.add_capture()
        with self.assertRaises(ValueError):
            self.db.mark_uploaded(cid, "some_typo_target")
        self.assertEqual(self.db.get_capture(cid)["uploaded_secondary"], 0)

    def test_retention_preserves_undelivered_after_restart(self):
        cid, path = self.add_capture(content=b"x" * 100)
        self.db.mark_uploaded(cid, "primary")  # SFTP still undelivered
        db2 = EdgeDatabase(self.cfg)           # restart
        buf = buffer_mod.CircularBuffer({
            "storage": {"local_path": str(self.dir),
                        "circular_buffer_bytes": 10},
            "sftp": {"enabled": True, "host": "h", "username": "u",
                     "remote_base": "/in", "password": "p"},
        })
        self.assertEqual(buf.enforce(db2), 0)
        self.assertTrue(path.exists())


class RetryBackoffTest(_Base):
    def test_no_permanent_cap_and_backoff_expires(self):
        cid, _ = self.add_capture()
        now = datetime(2026, 12, 13, tzinfo=timezone.utc)
        state = None
        for _ in range(25):  # far beyond the old cap of 10
            state = self.db.record_upload_failure(
                cid, "customer_sftp", "down", now=now)
        self.assertEqual(state["attempts"], 25)
        # Not due during backoff, due again afterwards: never abandoned.
        self.assertEqual(self.pending_ids("customer_sftp", now=now), [])
        later = now + timedelta(hours=2)
        self.assertEqual(self.pending_ids("customer_sftp", now=later), [cid])
        self.assertEqual(self.db.get_capture(cid)["uploaded_secondary"], 0)

    def test_backoff_is_per_target(self):
        cid, _ = self.add_capture()
        now = datetime(2026, 12, 13, tzinfo=timezone.utc)
        self.db.record_upload_failure(cid, "customer_sftp", "down", now=now)
        self.assertEqual(self.pending_ids("customer_sftp", now=now), [])
        self.assertEqual(self.pending_ids("backup_sftp", now=now), [cid])
        self.assertEqual(self.pending_ids("primary", now=now), [cid])

    def test_mark_uploaded_clears_retry_state(self):
        cid, _ = self.add_capture()
        self.db.record_upload_failure(cid, "customer_sftp", "down")
        self.db.mark_uploaded(cid, "customer_sftp")
        self.assertTrue(self.db.is_uploaded(cid, "customer_sftp"))
        self.assertEqual(self.pending_ids("customer_sftp"), [])


class _FakeSFTP:
    """In-memory SFTP endpoint; `fail_names` raise, `truncate_names` store
    a short file so the size-verified receipt must reject it."""

    def __init__(self, store, fail_names=(), truncate_names=()):
        self.store, self.fail = store, set(fail_names)
        self.truncate = set(truncate_names)

    def stat(self, path):
        if path not in self.store:
            raise FileNotFoundError(path)
        return types.SimpleNamespace(st_size=len(self.store[path]))

    def mkdir(self, path):
        self.store.setdefault(path, b"")

    def put(self, local, remote):
        if Path(local).name in self.fail:
            raise OSError("simulated SFTP failure")
        data = Path(local).read_bytes()
        if Path(local).name in self.truncate:
            data = data[:1]
        self.store[remote] = data


def _manager(db, store, fail=(), truncate=()):
    cfg = {"device": {"device_id": "TL-TEST"},
           "sftp": {"enabled": True, "host": "h", "username": "u",
                    "remote_base": "/in", "password": "p"}}
    mgr = sftp_mod.UploadManager(cfg, db)

    class _Ctx:
        def __enter__(self_inner):
            return _FakeSFTP(store, fail, truncate)

        def __exit__(self_inner, *a):
            return False

    sftp_mod._SFTPContext = lambda target: _Ctx()
    return mgr


class SftpQueueTest(_Base):
    def test_poison_file_does_not_block_later_captures(self):
        poison, _ = self.add_capture("poison.jpg")
        good, _ = self.add_capture("good.jpg")
        store = {}
        mgr = _manager(self.db, store, fail={"poison.jpg"})
        counts = mgr.retry_pending("cam1")
        self.assertEqual(counts["customer_sftp"], 1)
        self.assertTrue(self.db.is_uploaded(good, "customer_sftp"))
        self.assertFalse(self.db.is_uploaded(poison, "customer_sftp"))
        # Poison is backed off (not due now) but preserved, not dropped.
        self.assertEqual(self.pending_ids("customer_sftp"), [])

    def test_missing_file_preserved_and_does_not_block(self):
        missing, path = self.add_capture("gone.jpg")
        good, _ = self.add_capture("good.jpg")
        path.unlink()
        mgr = _manager(self.db, {})
        self.assertEqual(mgr.retry_pending("cam1")["customer_sftp"], 1)
        self.assertFalse(self.db.is_uploaded(missing, "customer_sftp"))
        self.assertTrue(self.db.is_uploaded(good, "customer_sftp"))

    def test_truncated_transfer_not_marked_delivered(self):
        cid, _ = self.add_capture("trunc.jpg", content=b"0123456789")
        mgr = _manager(self.db, {}, truncate={"trunc.jpg"})
        self.assertEqual(mgr.retry_pending("cam1")["customer_sftp"], 0)
        self.assertFalse(self.db.is_uploaded(cid, "customer_sftp"))

    def test_duplicate_delivery_guard_and_deterministic_path(self):
        cid, path = self.add_capture("dup.jpg")
        store = {}
        mgr = _manager(self.db, store)
        self.assertTrue(mgr.upload_capture(cid, path, "cam1")["customer_sftp"])
        puts_after_first = dict(store)
        # Re-trigger after a simulated restart: already delivered, no re-send.
        mgr2 = _manager(EdgeDatabase(self.cfg), store)
        self.assertTrue(mgr2.upload_capture(cid, path, "cam1")["customer_sftp"])
        self.assertEqual(store, puts_after_first)

    def test_offline_backlog_drains_without_loss_or_duplicates(self):
        ids = [self.add_capture(f"cap_{i}.jpg")[0] for i in range(5)]
        store = {}
        down = _manager(self.db, store,
                        fail={f"cap_{i}.jpg" for i in range(5)})
        self.assertEqual(down.retry_pending("cam1")["customer_sftp"], 0)
        # Connectivity returns after backoff expiry: drain in order.
        with self.db._connect() as conn:
            conn.execute("UPDATE upload_retry_state SET next_retry_at=NULL")
        up = _manager(self.db, store)
        self.assertEqual(up.retry_pending("cam1")["customer_sftp"], 5)
        delivered = [k for k in store if k.endswith(".jpg")]
        self.assertEqual(len(delivered), 5)
        self.assertEqual(len(set(delivered)), 5)
        for cid in ids:
            self.assertTrue(self.db.is_uploaded(cid, "customer_sftp"))


class AgentQueueTest(_Base):
    def _agent(self, api_results=None, slot_allowed=True):
        agent = object.__new__(agent_mod.EdgeAgent)
        agent._cfg = {"device": {"device_id": "cam1"},
                      "upload": {"api": {"timeslot": {
                          "max_pending_per_window": 3}}}}
        agent._db = self.db
        agent._upload_slot_state = lambda now=None: (
            (True, 0, 60) if slot_allowed else (False, 120, 0))
        results = dict(api_results or {})
        agent._api = types.SimpleNamespace(
            upload_capture_files=lambda row, fp: (
                results.get(Path(fp).name, True), None),
            sync_capture=lambda row: (
                results.get(f"sync:{row['id']}", True), None),
        )
        store = {}
        agent._uploader = _manager(self.db, store)
        agent._store = store
        agent._enforce_local_retention = lambda: None
        return agent

    def test_sftp_not_gated_by_api_timeslot(self):
        cid, path = self.add_capture("slot.jpg")
        agent = self._agent(slot_allowed=False)
        results = agent._upload_capture_transports(cid, path, "cam1")
        self.assertFalse(results["primary"])            # API deferred
        self.assertTrue(results["customer_sftp"])       # SFTP still sent
        self.assertFalse(self.db.is_uploaded(cid, "primary"))
        self.assertTrue(self.db.is_uploaded(cid, "customer_sftp"))

    def test_periodic_retry_runs_sftp_outside_slot(self):
        cid, _ = self.add_capture("pending.jpg")
        agent = self._agent(slot_allowed=False)
        agent._retry_pending_uploads_if_slot()
        self.assertTrue(self.db.is_uploaded(cid, "customer_sftp"))
        self.assertFalse(self.db.is_uploaded(cid, "primary"))

    def test_api_poison_does_not_block_later_captures(self):
        poison, _ = self.add_capture("poison.jpg")
        good, _ = self.add_capture("good.jpg")
        agent = self._agent(api_results={"poison.jpg": False})
        self.assertEqual(agent._retry_pending_api_uploads(), 1)
        self.assertFalse(self.db.is_uploaded(poison, "primary"))
        self.assertTrue(self.db.is_uploaded(good, "primary"))

    def test_metadata_sync_poison_does_not_block_later_rows(self):
        first, _ = self.add_capture("a.jpg")
        second, _ = self.add_capture("b.jpg")
        agent = self._agent(api_results={f"sync:{first}": False})
        agent._sync_captures()
        self.assertEqual(self.db.get_capture(first)["synced_to_headend"], 0)
        self.assertEqual(self.db.get_capture(second)["synced_to_headend"], 1)

    def test_primary_duplicate_guard(self):
        cid, path = self.add_capture("done.jpg")
        self.db.mark_uploaded(cid, "primary")
        agent = self._agent(api_results={"done.jpg": False})
        results = agent._upload_capture_transports(cid, path, "cam1")
        self.assertTrue(results["primary"])


if __name__ == "__main__":
    unittest.main()

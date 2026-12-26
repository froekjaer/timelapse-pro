"""Regression contracts for Edge release completeness and local management."""

from pathlib import Path
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "edge"))
from utils import inventory


ROOT = Path(__file__).resolve().parents[1]


# The unit list moved to edge/managed_units.py (shared with agent startup, 2026-10-05).
MANAGED_UNITS_SRC = (Path(__file__).resolve().parents[1] / "edge" / "managed_units.py").read_text(encoding="utf-8")

def _source(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_edge_release_artifact_contains_all_active_runtime_paths():
    source = _source("headend/main.py")
    collector = source.split("def _collect_release_outputs", 1)[1].split("def _find_artifact_for_update", 1)[0]

    assert '(root / "edge").glob("*.py")' in collector
    for runtime_path in (
        'root / "edge" / "ai"',
        'root / "edge" / "hal"',
        'root / "edge" / "scripts"',
        'root / "edge" / "tools"',
        'root / "edge" / "utils"',
    ):
        assert runtime_path in collector


def test_edge_release_artifact_contains_vendored_terminal_assets():
    """The direct-Edge terminal must not regress to a textarea after update.

    Execute the real collector and require every offline xterm asset, rather
    than relying only on the broad ``edge/scripts`` source contract.
    """
    import ast
    import hashlib

    source = _source("headend/main.py")
    tree = ast.parse(source)
    func = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_collect_release_outputs"
    )
    namespace = {
        "Path": Path,
        "list": list,
        "_file_sha256": lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    exec(compile(ast.Module(body=[func], type_ignores=[]), "<collector>", "exec"), namespace)
    outputs = {item["path"] for item in namespace["_collect_release_outputs"](ROOT)}

    expected = {
        f"edge/scripts/static/xterm/{name}"
        for name in ("xterm.js", "xterm.css", "addon-fit.js", "LICENSE")
    }
    assert expected <= outputs


def test_edge_release_artifact_globs_top_level_edge_modules_not_a_hand_list():
    """Regression: a hand-listed top-level module set went stale on 2026-08-16 —
    edge/update_lifecycle.py shipped in agent.py's hard-required imports without
    ever being added to the artifact manifest, crash-looping TL-043EB9E72EFD on
    its first artifact-based update. Executes the real collector against the
    real tree so any *future* top-level edge/*.py module is caught the same way.
    """
    import ast
    import hashlib

    source = _source("headend/main.py")
    tree = ast.parse(source)
    func = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_collect_release_outputs"
    )
    code = compile(ast.Module(body=[func], type_ignores=[]), "<collector>", "exec")
    ns = {
        "Path": Path,
        "list": list,
        "_file_sha256": lambda p: hashlib.sha256(p.read_bytes()).hexdigest(),
    }
    exec(code, ns)
    outputs = {o["path"] for o in ns["_collect_release_outputs"](ROOT)}

    expected_top_level = {
        f"edge/{p.name}" for p in (ROOT / "edge").glob("*.py")
    }
    missing = expected_top_level - outputs
    assert not missing, f"top-level edge/*.py modules missing from release artifact: {missing}"


def test_edge_release_artifact_includes_all_of_edge_tools_not_a_hand_list():
    """Regression: edge/tools was hand-listed down to a single file
    (bootstrap_cli.py) while every sibling runtime directory (edge/ai,
    edge/scripts, ...) was a full directory candidate. edge_qa_npu_runner.py
    lived in edge/tools/ but was never in that hand-list, so it never shipped
    in a release artifact — NPU QA silently never ran on TL-043EB9E72EFD,
    found 2026-08-19. Executes the real collector against the real tree so
    any *future* edge/tools/*.py script is caught the same way.
    """
    import ast
    import hashlib

    source = _source("headend/main.py")
    tree = ast.parse(source)
    func = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_collect_release_outputs"
    )
    code = compile(ast.Module(body=[func], type_ignores=[]), "<collector>", "exec")
    ns = {
        "Path": Path,
        "list": list,
        "_file_sha256": lambda p: hashlib.sha256(p.read_bytes()).hexdigest(),
    }
    exec(code, ns)
    outputs = {o["path"] for o in ns["_collect_release_outputs"](ROOT)}

    expected_tools = {
        f"edge/tools/{p.name}" for p in (ROOT / "edge" / "tools").glob("*.py")
    }
    missing = expected_tools - outputs
    assert not missing, f"edge/tools/*.py scripts missing from release artifact: {missing}"


def test_release_artifacts_use_immutable_artifact_scoped_storage():
    source = _source("headend/main.py")
    snapshot = source.split("def _materialize_release_snapshot", 1)[1].split("\n\ndef ", 1)[0]
    tag_builder = source.split("def _build_artifact_from_git_tag", 1)[1].split("def _git_tag_poller_loop", 1)[0]

    assert 'storage_root / artifact_id' in snapshot
    assert '_verify_snapshot(staging_root)' in snapshot
    assert '0o550 if snapshot_file.is_dir() else 0o440' in snapshot
    assert 'staging_root.rename(final_root)' in snapshot
    assert '_materialize_release_snapshot(tmp_path, artifact_id, outputs)' in tag_builder
    assert 'storage_path=str(snapshot_root)' in tag_builder


def test_dirty_worktree_artifacts_are_fail_closed_everywhere():
    source = _source("headend/main.py")
    current_catalog = source.split("def catalog_current_release_artifact", 1)[1].split("\n\n@app.", 1)[0]
    finder = source.split("def _find_artifact_for_update", 1)[1].split("\n\ndef ", 1)[0]
    binder = source.split("def bind_artifact_to_update", 1)[1].split("\n\n@app.", 1)[0]

    assert 'if _release_worktree_dirty():' in current_catalog
    assert 'status_code=409' in current_catalog
    assert finder.count('is_deployable_artifact(') >= 3
    assert 'if not is_deployable_artifact(artifact):' in binder


def test_os_bundle_install_preserves_execute_bit_on_staged_shell_scripts():
    # Regression for the same class of bug that broke update #271's Python
    # bundle (2026-09-09): dest.write_bytes() doesn't preserve the 0o755 the
    # Headend set when building a bundle's install-offline.sh/verify-installed.sh
    # — without re-applying it after download, install-offline.sh's own
    # "./verify-installed.sh" call fails with "Permission denied". Fixed for
    # both the OS and Python bundle download loops in the same PR.
    source = _source("edge/agent.py")
    block = source.split("def _run_artifact_os_update(", 1)[1].split("\n    def _run_artifact_python_update(", 1)[0]
    assert "dest.write_bytes(content)" in block
    assert 'if dest.suffix == ".sh":' in block
    assert "dest.chmod(dest.stat().st_mode | 0o111)" in block


def test_updates_ui_catalogs_only_from_signed_git_tags():
    source = _source("timelapse-ui/src/pages/UpdatesPage.tsx")

    assert "Registrer seneste signerede tag" in source
    assert "'/api/updates/artifacts/catalog-from-git-tag'" in source


def test_edge_artifact_download_is_scoped_to_the_authenticated_device():
    source = _source("headend/main.py")
    endpoint = source.split("def download_update_artifact_file", 1)[1].split('@app.get("/api/updates/artifacts")', 1)[0]

    assert "_update_applies_to_device(candidate, device, inventory)" in endpoint
    assert 'detail="Artifact er ikke godkendt til denne Edge"' in endpoint


def test_headend_matches_full_gpg_fingerprint_and_64_bit_key_id():
    source = _source("headend/main.py")
    matcher = source.split("def _release_signer_matches", 1)[1].split("\n\ndef ", 1)[0]

    assert "len(key_id) >= 16" in matcher
    assert "fingerprint.endswith(key_id)" in matcher
    assert "_release_signer_matches(artifact.signed_by, signer)" in source


def test_site_look_configuration_router_is_not_public():
    source = _source("headend/main.py")

    assert 'app.include_router(site_look_router, dependencies=[require_role("super_admin")])' in source


def test_site_look_edge_policy_uses_device_auth_and_active_camera_binding():
    source = _source("headend/main.py")
    endpoint = source.split("def get_edge_site_look_config", 1)[1].split('@app.get("/api/admin/devices/{device_id}/config")', 1)[0]

    assert 'Depends(_verify_device_token)' in endpoint
    assert 'camera = _active_camera_for_device(db, device_id)' in endpoint
    assert 'service.get_config(' in endpoint
    assert 'for_edge_node=device_id' in endpoint


def test_site_look_edge_client_is_signed_and_uses_an_atomic_private_cache():
    source = _source("edge/ai/site_look_config_client.py")

    assert 'path = f"/edge/site-look/{self._edge_node_id}/config"' in source
    assert 'request_signature_headers(self._api_token, "GET", path)' in source
    assert 'edge_attestation_headers(' in source
    assert 'os.replace(temp_path, self._cache_path)' in source
    assert 'os.chmod(self._cache_path, 0o600)' in source


def test_edge_agent_starts_and_stops_the_site_look_policy_client():
    source = _source("edge/agent.py")

    assert 'self._site_look_config_client = self._init_site_look_config_client()' in source
    shutdown = source.split('def _shutdown(self)', 1)[1].split('# ── Helpers', 1)[0]
    assert 'self._site_look_config_client.stop_polling()' in shutdown


def test_timesync_timer_is_installed_and_re_armed_by_app_updates():
    # Regression for 2026-09-09: timelapse-timesync.service/.timer weren't in
    # managed_units at all, so a fix to the unit file (e.g. removing a stale
    # RemainAfterExit=yes that stopped the timer from ever repeating) would
    # only land in the repo checkout, never get installed to
    # /etc/systemd/system, and never get the timer restarted to pick it up —
    # leaving a live device silently broken until its next reboot.
    source = _source("edge/agent.py")
    install_block = source.split("def _run_artifact_app_update", 1)[1].split("def _run_artifact_os_update", 1)[0]

    assert '"timelapse-timesync.service"' in install_block + MANAGED_UNITS_SRC
    assert '"timelapse-timesync.timer"' in install_block + MANAGED_UNITS_SRC
    assert '"edge/scripts/sync-time.sh"' in install_block
    # Restarting the *timer* (not just the oneshot service) is required for
    # a unit-file fix to actually re-arm the schedule.
    assert '"timelapse-timesync.timer"' in install_block.split('for service in ("timelapse-totp.service",):', 1)[1]


def test_lab_mode_keeps_signed_update_poll_active():
    source = _source("edge/agent.py")
    lab_tick = source.split("def _lab_tick", 1)[1].split("\n    def ", 1)[0]

    assert "self._check_and_apply_updates_if_due()" in lab_tick


def test_artifact_install_activates_and_verifies_local_management_services():
    source = _source("edge/agent.py")
    install_block = source.split("def _run_artifact_app_update", 1)[1].split("def _run_artifact_os_update", 1)[0]
    unit = _source("edge/scripts/timelapse-edge.service")

    assert '"timelapse-bt-pan.service"' in install_block + MANAGED_UNITS_SRC
    assert '"timelapse-bt-agent.service"' in install_block + MANAGED_UNITS_SRC
    assert '"timelapse-ble-technician.service"' in install_block + MANAGED_UNITS_SRC
    assert '"timelapse-captive.service"' in install_block + MANAGED_UNITS_SRC
    assert '"timelapse-totp.service"' in install_block + MANAGED_UNITS_SRC
    assert 'managed_unit_files = (*managed_units, "timelapse-edge.service")' in install_block
    assert 'from managed_units import MANAGED_UNITS, TIMER_DRIVEN_UNITS' in install_block
    assert '["systemctl", "daemon-reload"]' in install_block
    assert '["systemctl", "restart", service]' in install_block
    assert '["systemctl", "is-active", "--quiet", service]' in install_block
    assert '["systemctl", "try-restart", service]' in install_block
    assert "bt_pan_active" in install_block
    assert "captive firewall afventer PAN-recovery" in install_block
    assert "User=root" in unit
    assert "Type=simple" in unit
    assert "WatchdogSec=" not in unit
    # 2026-08-25: the narrow per-unit-file grant was folded into a broader
    # /etc ReadWritePaths grant (useradd/chpasswd need write access to the
    # containing directory for their atomic-rename temp files, not just
    # specific filenames — see edge/scripts/timelapse-edge.service's own
    # comment). The self-update capability this line originally guarded is
    # still covered: /etc/systemd/system/timelapse-edge.service is a
    # subpath of /etc.
    assert "ReadWritePaths=/data /opt/timelapse /opt/timelapse/edge /run/timelapse /etc" in unit


def test_rolled_back_update_can_be_explicitly_reapproved():
    source = _source("headend/main.py")
    approve_block = source[source.index("def approve_update("):source.index("def _user_can_approve_update(")]
    target_block = source[source.index("def _ensure_update_targets("):source.index("def _update_flow_stage(")]

    assert '"rolled_back"' in approve_block
    assert 'existing.status in {"pending", "failed", "rolled_back"}' in target_block
    assert "existing.completed_at = None" in target_block


def test_already_current_update_target_cannot_remain_queued():
    source = _source("headend/main.py")
    supersession_source = _source("headend/services/update_supersession.py")
    target_block = source[source.index("def _ensure_update_targets("):source.index("def _update_flow_stage(")]

    assert "from services.update_supersession import device_already_at_update_version" in source
    assert "def device_already_at_update_version" in supersession_source
    assert "already_current = device_already_at_update_version(device, update)" in target_block
    assert 'existing.status in {"pending", "queued", "approved", "authorized"}' in target_block
    assert 'existing.status = "deployed"' in target_block
    assert 'status="deployed" if already_current else' in target_block
    assert 'update.status = "deployed"' in target_block


def test_legacy_edge_update_and_time_scripts_cannot_use_direct_internet_channels():
    legacy_executor = _source("edge/cmdb/executor.py")
    direct_deploy = _source("edge/scripts/deploy-totp.sh")
    gps_setup = _source("edge/scripts/setup-gps-time.sh")
    time_sync = _source("edge/scripts/sync-time.sh")

    assert "apt-get" not in legacy_executor
    assert "import subprocess" not in legacy_executor
    assert "_apply_git" not in legacy_executor
    assert "scp " not in direct_deploy
    assert "apt-get" not in gps_setup
    assert "pool pool.ntp.org" not in gps_setup
    assert "http://192.168.86.125" not in time_sync
    assert '[[ ! "$HEADEND_URL" =~ ^https:// ]]' in time_sync


def test_time_sync_prioritizes_validated_gps_and_rejects_large_chrony_offset():
    time_sync = _source("edge/scripts/sync-time.sh")
    assert 'gpspipe -w -n 20' in time_sync
    assert 'message.get("class") != "TPV"' in time_sync
    assert 'int(message.get("mode", 0)) < 2' in time_sync
    assert 'date -u -s "@$GPS_UNIX"' in time_sync
    assert 'SYSTEM_OFFSET <= 5' in time_sync
    assert 'chronyc offline' in time_sync


def test_time_sync_requires_two_consistent_gps_readings_before_stepping_clock():
    # Peter, 2026-09-09: the camera and GPS module share a power rail, so
    # GPS loses power (and needs to reacquire) on every capture. gpsd's
    # first reading right after power returns, before the fix has settled,
    # can be a transient bad value — a single TPV read isn't enough to
    # trust. Deliberately does not remove chrony's SHM refclock "trust"
    # flag (setup-gps-time.sh): these devices have no RTC, so GPS is the
    # only time source to fall back on.
    time_sync = _source("edge/scripts/sync-time.sh")
    assert "STABILITY_TOLERANCE_S = 2" in time_sync
    assert "readings.append((time.monotonic(), candidate))" in time_sync
    assert "len(readings) >= 2" in time_sync
    assert "(t_prev, g_prev), (t_now, g_now) = readings[-2], readings[-1]" in time_sync


def test_time_sync_falls_back_to_configured_ntp_server_before_headend():
    # Peter, 2026-09-09: add an NTP fallback, but only if an operator
    # explicitly configures one (e.g. a reachable LAN server) — off by
    # default, never a hardcoded public pool, preserving "no direct
    # Internet unless explicitly configured" for these devices.
    time_sync = _source("edge/scripts/sync-time.sh")
    assert 'NTP_SERVER="${TIMELAPSE_NTP_SERVER:-${NTP_SERVER:-}}"' in time_sync
    assert '[[ -n "$NTP_SERVER" ]]' in time_sync
    assert 'chronyd -q "server ${NTP_SERVER} iburst"' in time_sync
    assert "pool.ntp.org" not in time_sync
    # Must be tried before the Headend HTTPS fallback, not after.
    ntp_pos = time_sync.index('chronyd -q "server ${NTP_SERVER} iburst"')
    headend_pos = time_sync.index('TIME_URL="${HEADEND_URL}/api/time"')
    assert ntp_pos < headend_pos


def test_time_sync_discovers_headend_url_from_root_protected_bootstrap():
    time_sync = _source("edge/scripts/sync-time.sh")
    assert 'BOOTSTRAP_CONFIG="${TIMELAPSE_BOOTSTRAP_CONFIG:-/opt/timelapse/edge/bootstrap.yaml}"' in time_sync
    assert 'meta.st_uid != 0 or meta.st_mode & 0o022' in time_sync
    assert 'get("headend_url")' in time_sync
    assert 'getattr(os, "O_NOFOLLOW", 0)' in time_sync


def test_root_service_runtime_files_are_chowned_after_artifact_copy():
    agent = _source("edge/agent.py")
    install = agent.split("def _run_artifact_app_update", 1)[1].split("def _run_artifact_os_update", 1)[0]
    assert '_os.chown(scripts_dir, 0, 0)' in install
    assert 'scripts_dir.chmod(0o755)' in install
    assert "if str(rel) in management_runtime_paths:" in install
    assert "_os.chown(dest, 0, 0)" in install


def test_gps_image_setup_uses_actual_usb_receiver_as_authoritative_clock():
    setup = _source("edge/scripts/setup-gps-time.sh")
    injector = _source("headend/tools/inject_edge_image.py")
    assert 'GPS_DEVICE="${GPS_DEVICE:-/dev/ttyACM0}"' in setup
    assert 'refclock SHM 0 offset 0.0 delay 0.2 refid GPS prefer trust' in setup
    assert 'local stratum 10' not in setup
    assert 'DEVICES="/dev/ttyACM0"' in injector
    assert 'DEVICES="/dev/ttyUSB0"' not in injector


def test_artifact_receipt_is_cmdb_version_source_of_truth(tmp_path, monkeypatch):
    receipt = tmp_path / ".timelapse-release.json"
    receipt.write_text(
        '{"schema":"timelapse.edge.release.v1","artifact_id":"TL-ART-1",'
        '"source_commit":"deadbeef","version":"v2.8.1-lab.4",'
        '"installed_at":"2026-07-14T12:00:00+00:00"}',
        encoding="utf-8",
    )
    monkeypatch.setattr(inventory, "RELEASE_METADATA_FILE", receipt)

    assert inventory._artifact_release_metadata()["source_commit"] == "deadbeef"


def test_edge_installer_writes_verified_receipt_before_post_restart_health_gate():
    source = _source("edge/agent.py")
    install_block = source.split("def _run_artifact_app_update", 1)[1].split("def _run_artifact_os_update", 1)[0]
    reconcile_block = source.split("def _reconcile_pending_app_update", 1)[1].split("def _finalize_pending_app_update_health", 1)[0]

    assert '"schema": "timelapse.edge.release.v1"' in install_block
    assert 'receipt_path = repo / "edge" / ".timelapse-release.json"' in install_block
    assert '_os.fsync(handle.fileno())' in install_block
    assert '_os.replace(receipt_tmp, receipt_path)' in install_block
    assert 'persisted_receipt != release_receipt' in install_block
    assert 'release_receipt_readback_mismatch' in install_block
    assert "backup_receipt = backup / \"edge\" / receipt_path.name" in install_block
    assert 'restore_previous_app_release(repo, artifact)' in install_block

    # Durable rollback (GO review 2026-12-13, fund 10): backup, pending
    # marker and trusted guard must exist BEFORE any candidate file is
    # installed, so a power loss mid-install is recovered at boot. The
    # verified receipt is then read back, the marker is promoted to
    # awaiting-restart, and only then is the agent restarted.
    backup_i = install_block.index('rollback_ready = True')
    pending_i = install_block.index('write_pending_app_update(')
    guard_i = install_block.index('write_post_restart_guard(')
    install_i = install_block.index('_shutil.copy2(source, dest)')
    receipt_i = install_block.index('persisted_receipt =')
    awaiting_i = install_block.index('mark_pending_app_update_awaiting_restart(pending_path)')
    restart_i = install_block.index('_sp.Popen(["systemctl", "restart", "timelapse-edge"])')
    assert backup_i < pending_i < guard_i < install_i < receipt_i < awaiting_i < restart_i
    assert 'state="installing"' in install_block
    assert 'self._report_update(update_id, "deployed")' not in install_block
    assert 'awaiting_post_restart_health' in install_block
    assert 'self._report_update(update_id, "deployed", "post_restart_health_confirmed")' in reconcile_block
    assert reconcile_block.index('post_restart_health_confirmed') < reconcile_block.index('cleanup_pending_app_update(pending_path)')


def test_local_management_is_totp_https_only_and_has_no_interactive_shell_by_default():
    service = _source("edge/scripts/totp-service.py")
    captive = _source("edge/scripts/timelapse-captive.sh")

    assert '"https_port": 8443' in service
    assert '"enable_interactive_shell": False' in service
    assert '"sid": "unprovisioned"' in service
    assert '"secret": "JBSWY3DPEHPK3PXP"' not in service
    assert 'if not load_config()["management"].get("enable_interactive_shell", False):' in service
    assert "HTTPServer" not in service
    assert 'http_port = 8080' not in service

    start_block = captive.split("start)", 1)[1].split("stop)", 1)[0]
    assert "-t nat -A PREROUTING" not in start_block
    assert '--dport "$HTTPS_PORT"' in start_block


def test_flashable_edge_rejects_a_mac_that_does_not_match_its_bound_identity() -> None:
    bootstrap = _source("edge/scripts/bootstrap_agent.py")

    assert "expected_device_id" in bootstrap
    assert "MAC-binding afvist" in bootstrap
    assert "Enrollment stoppes" in bootstrap


def test_broad_local_totp_tolerance_has_a_bruteforce_lockout() -> None:
    service = _source("edge/scripts/totp-service.py")

    assert "AUTH_FAILURE_LIMIT = 5" in service
    assert "AUTH_LOCKOUT_S = 15 * 60" in service
    assert "_totp_login_allowed(client_ip)" in service
    assert "_record_totp_failure(client_ip)" in service
    assert "max(0, min(int(totp_valid_window), 10))" in service


def test_authenticated_local_portal_can_set_date_and_time() -> None:
    service = _source("edge/scripts/totp-service.py")

    assert 'async def mgmt_time_set' in service
    assert '"/mgmt/time/set"' in service
    assert "def _set_local_time" in service
    # Both original entry points now delegate to the same guarded setter.
    helper = _source("edge/utils/manual_clock.py")
    assert "from utils.manual_clock import set_manual_clock" in service
    assert "return set_manual_clock(epoch)" in service
    assert "ok, detail = _set_system_time_utc(utc_value.timestamp())" in service
    assert "ok_set, detail = _set_system_time_utc(browser_epoch)" in service
    assert 'ok, message = _set_local_time(local_time, timezone_name)' in service
    # timedatectl fails on boards with an unreadable RTC (Edge2 2026-12-26).
    assert '_command("date", "-u", "-s", f"@{epoch:.6f}")' in helper
    assert '_command("busctl", "get-property", *_TIMEDATE, "NTP")' in helper
    assert '"timedatectl", "set-time"' not in helper
    assert 'if _ntp_active():' in helper
    assert '_command("systemctl", "start", unit)' in helper
    assert "Ret dato og tid manuelt" in service


def test_service_shell_is_explicitly_centrally_controllable() -> None:
    router = _source("headend/api/service_access_api.py")
    admin_ui = _source("timelapse-ui/src/pages/SystemAdminPage.tsx")
    portal = _source("edge/scripts/totp-service.py")

    assert '"interactive_shell_enabled"' in router
    assert "interactive_shell_enabled: interactiveShellEnabled" in admin_ui
    assert 'cfg["management"]["enable_interactive_shell"]' in portal
    shell_handler = portal.split('async def mgmt_cli_bash_ws', 1)[1].split('@app.get("/mgmt/technician/image', 1)[0]
    assert shell_handler.count("await websocket.accept()") == 1


def test_local_management_portal_serves_bluetooth_wifi_and_ethernet_interfaces() -> None:
    service = _source("edge/scripts/totp-service.py")
    captive = _source("edge/scripts/timelapse-captive.sh")

    assert 'host="0.0.0.0"' in service
    assert 'HTTPS_PORT="8443"' in captive
    assert 'BT_BRIDGE="br-bt"' in captive
    assert "Terminal og SSH-klient" in service


def test_on_site_service_is_a_capability_not_a_new_role() -> None:
    # 2026-08-19: on_site_service (boolean) replaced by field_role (tag:
    # none|installer|technician) — same orthogonal-capability intent, more
    # granular. See headend.database.User.field_role and
    # tenant_scope._has_field_access.
    # 2026-08-27: FIELD_ROLES moved from main.py to tenant_scope.py (Phase 2
    # of the main.py modularization plan).
    database = _source("headend/database.py")
    headend = _source("headend/main.py")
    tenant_scope = _source("headend/tenant_scope.py")
    users_ui = _source("timelapse-ui/src/pages/UsersPage.tsx")

    assert "field_role = Column(String(20)" in database
    assert "field_role:  Optional[str]" in headend
    assert 'FIELD_ROLES = ("none", "installer", "technician")' in tenant_scope
    assert "Felt-rolle (on-site adgang)" in users_ui
    # This exact message lives at an unrelated call site in main.py, not in
    # cameras_api.py's own "On-site idriftsættelse og service kræves" string.
    assert "Brugeren mangler capability: On-site idriftsættelse og service" in headend


def test_local_totp_qr_never_returns_a_shared_factory_secret() -> None:
    # get_camera_bt_totp_qr/regenerate_camera_bt_totp moved to
    # headend/api/cameras_api.py (2026-08-27, Phase 2 of the main.py
    # modularization plan).
    headend = _source("headend/api/cameras_api.py")
    camera_ui = _source("timelapse-ui/src/pages/CameraPage.tsx")
    endpoint = headend.split("def get_camera_bt_totp_qr", 1)[1].split("def regenerate_camera_bt_totp", 1)[0]

    assert 'secret = "JBSWY3DPEHPK3PXP"' not in endpoint
    assert "Lokal adgang er ikke provisioneret" in endpoint
    assert "_has_field_access(current_user)" in endpoint  # 2026-08-19: replaces the old on_site_service check
    assert "account_name = f\"{device_label} - {camera_label}\"" in endpoint
    assert "Åbn i Apple Adgangskoder" in camera_ui
    assert "Kopiér opsætningsnøgle" in camera_ui
    assert "window.location.assign(btTotp.uri)" in camera_ui


def test_bt_totp_qr_response_includes_a_live_rotating_code() -> None:
    """Regression: a live, computed 6-digit code (not the raw secret text)
    used to sit next to the QR code and was lost in an undocumented refactor
    (a51ee8b4, 2026-08-03). Rebuilt 2026-08-19 per Peter. Must be a *computed*
    code (pyotp.TOTP(secret).now()), never the raw secret itself.
    """
    headend = _source("headend/api/cameras_api.py")
    endpoint = headend.split("def get_camera_bt_totp_qr", 1)[1].split("def regenerate_camera_bt_totp", 1)[0]
    camera_ui = _source("timelapse-ui/src/pages/CameraPage.tsx")

    assert '"current_code": totp.now()' in endpoint
    assert '"seconds_remaining"' in endpoint
    assert "btTotp.current_code" in camera_ui
    assert "btTotpCountdown" in camera_ui


def test_local_access_overview_lists_all_visible_cameras_with_rbac() -> None:
    """The admin submenu Peter asked for: all cameras a user can see, with
    their resolved BT-TOTP source layer — never the secret/QR/code itself
    (those stay behind the per-camera endpoint, fetched on demand)."""
    local_access = _source("headend/local_access.py")
    nav = _source("timelapse-ui/src/components/Navbar.tsx")
    app_routes = _source("timelapse-ui/src/App.tsx")

    assert '@router.get("/local-access")' in local_access
    assert "_visible_camera_query" in local_access
    assert '"secret"' not in local_access
    assert '"qr_code"' not in local_access
    assert "/local-access" in nav
    assert "/local-access" in app_routes
    # Ratchet guard: this must live on its own APIRouter, not @app. directly —
    # see tests/test_architecture_ratchet.py.
    assert "@router.get" in local_access
    assert "@app.get" not in local_access


def test_legacy_local_http_technician_surfaces_cannot_be_started():
    cli = _source("edge/tools/bootstrap_cli.py")
    legacy_ui = _source("edge/technician_ui.py")

    assert "ThreadingHTTPServer" not in cli
    assert "erstattet af TOTP-portalen" in cli
    retired_block = legacy_ui.split("def serve_technician_ui", 1)[1].split('if __name__ == "__main__"', 1)[0]
    assert "HTTPServer(" not in retired_block
    assert "retired; use TOTP HTTPS on port 8443" in retired_block


def test_totp_configuration_writes_are_atomic_and_root_only():
    service = _source("edge/scripts/totp-service.py")
    helper = service.split("def save_config", 1)[1].split("# ── Session", 1)[0]

    assert "os.replace(temp_path, config_path)" in helper
    assert "os.chmod(config_path, 0o600)" in helper
    assert "yaml.safe_dump" in helper


def test_thumbnail_display_paths_never_generate_images_synchronously():
    source = _source("headend/main.py")
    thumbnail_endpoint = source.split("def get_thumbnail", 1)[1].split("def request_thumbnail_generation", 1)[0]
    preview_endpoint = source.split("def get_preview_thumb", 1)[1].split("@app.post(\"/api/admin/devices/{device_id}/lab-clear-command\")", 1)[0]

    assert "_lazy_generate_thumbnail" not in thumbnail_endpoint
    assert "_generate_edge_thumbnail" not in thumbnail_endpoint
    assert "Image.open" not in preview_endpoint
    assert '"X-Thumbnail-Source": "lab-preview-fallback"' in preview_endpoint

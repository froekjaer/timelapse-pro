"""GO-gate regression tests (Edge review/GO plan 2026-12-13).

Covers: SFTP delivery flag, flashable manifest/SBOM binding, cache and
rootfs verification, secrets handling, clone/HTTPS provisioning,
watchdog progress recovery and rollback durability. Synthetic/isolated
only -- no hardware, Headend or production state.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


inject = _load("inject_edge_image_go", "headend/tools/inject_edge_image.py")
bootstrap = _load("bootstrap_agent_go", "edge/scripts/bootstrap_agent.py")
lifecycle = _load("update_lifecycle_go", "edge/update_lifecycle.py")
database = _load("edge_database_go", "edge/utils/database.py")


# ── Fund 1: SFTP flag ────────────────────────────────────────────────────────

def test_restart_does_not_mark_customer_sftp_delivered(tmp_path):
    db_path = tmp_path / "edge.db"
    cfg = {"storage": {"db_path": str(db_path)}}
    database.EdgeDatabase(cfg)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO captures (device_id, filepath, filename, sha256, captured_at,"
        " uploaded_primary, uploaded_secondary) VALUES ('TL-X','/data/a.jpg','a.jpg','x',"
        " '2026-12-13T00:00:00Z', 1, 0)")
    conn.commit(); conn.close()
    # Simulate agent/DB restart (migration runs on every init).
    database.EdgeDatabase(cfg)
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT uploaded_secondary FROM captures").fetchone()
    conn.close()
    assert row[0] == 0, "undelivered SFTP capture must stay queued after restart"


# ── Fund 2/3/4: manifest binding, cache, rootfs, packages ───────────────────

def test_api_registers_flashable_manifest_not_rootfs():
    api = (ROOT / "headend/api/edge_disk_image_api.py").read_text(encoding="utf-8")
    merge = api.split("Merge injection-resultater", 1)[1].split("else:", 1)[0]
    assert '"manifest_path":     inject_result["manifest_path"]' in merge
    assert '"signature":         inject_result["signature"]' in merge
    assert '"artifact_id":       inject_result["artifact_id"]' in merge
    assert "expected_rootfs_sha256=result[\"sha256\"]" in api


def test_inject_manifest_covers_flashable_image_and_sbom():
    src = (ROOT / "headend/tools/inject_edge_image.py").read_text(encoding="utf-8")
    assert '"sbom": {' in src and "inject_sbom[\"os_packages\"]" in src
    assert "dpkg-query --admindir=/mnt/root/var/lib/dpkg" in src
    assert "extra_packages mangler i det flashbare image" in src
    assert '"version": version or source_commit' in src
    assert '"credential_package": True' in src


def test_cached_extracted_image_is_never_trusted():
    src = (ROOT / "headend/tools/inject_edge_image.py").read_text(encoding="utf-8")
    assert "Base-image cachet:" not in src
    assert src.count("cached_img.unlink()") >= 2


def test_rootfs_input_target_and_sha_verified(tmp_path):
    rootfs = tmp_path / "timelapse-edge-orangepi4pro-20261213.rootfs.tar.gz"
    rootfs.write_bytes(b"rootfs")
    sha = inject._verify_rootfs_input(rootfs, target="orangepi4pro")
    assert inject._verify_rootfs_input(
        rootfs, target="orangepi4pro", expected_sha256=sha,
        expected_target="orangepi4pro") == sha
    with pytest.raises(ValueError):
        inject._verify_rootfs_input(rootfs, target="rpi4")
    with pytest.raises(ValueError):
        inject._verify_rootfs_input(
            rootfs, target="orangepi4pro", expected_sha256="0" * 64)


def test_unsupported_targets_fail_closed():
    build = (ROOT / "headend/tools/build_edge_disk_image.py").read_text(encoding="utf-8")
    assert 'target in {"orangepi-pc-plus", "rpi5"}' in build
    assert "Allwinner A733" in build and "RK3399" not in build


# ── Fund 6/12: clone, HTTPS, secrets ─────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://headend.example.dk/api",
    "ftp://headend.example.dk",
    "",
])
def test_enrollment_requires_https(url):
    with pytest.raises(ValueError):
        bootstrap._validate_headend_url(url)
    with pytest.raises(ValueError):
        inject._validate_headend_url(url)


def test_https_and_loopback_lab_allowed():
    assert bootstrap._validate_headend_url("https://headend.example.dk/api")
    assert bootstrap._validate_headend_url("http://127.0.0.1:8000/api")


def test_clone_and_secret_hardening_present():
    boot = (ROOT / "edge/scripts/bootstrap_agent.py").read_text(encoding="utf-8")
    assert "Klon-afvisning" in boot
    assert "device_id-override i bootstrap.yaml afvist" in boot
    assert "Bootstrap-token slettet" in boot
    src = (ROOT / "headend/tools/inject_edge_image.py").read_text(encoding="utf-8")
    assert "ssh_host_*_key" in src
    assert "Vendor-konto" in src
    # Secrets must not travel as Docker env values or argv / log prefixes.
    assert '"-e", f"WIFI_PASSWORD=' not in src
    assert '"-e", f"BT_TOTP_SECRET=' not in src
    assert '"-e", f"DEVICE_SSH_PRIVATE_KEY=' not in src
    assert "bootstrap_token[:12]" not in src
    assert "--bootstrap-token\"" not in src
    with pytest.raises(RuntimeError):
        inject.patch_token_in_image(Path("x.img.gz"), "token12345")


def test_ssh_key_regenerated_when_bound_to_other_device(tmp_path, monkeypatch):
    keys = tmp_path / "device_keys"; keys.mkdir()
    monkeypatch.setattr(bootstrap, "DEVICE_KEYS_DIR", keys)
    monkeypatch.setattr(bootstrap, "SSH_ID_KEY", keys / "id_ed25519")
    monkeypatch.setattr(bootstrap, "SSH_ID_KEY_PUB", keys / "id_ed25519.pub")
    pub1 = bootstrap._generate_ssh_keypair("TL-AAAAAAAAAAAA")
    pub2 = bootstrap._generate_ssh_keypair("TL-BBBBBBBBBBBB")  # cloned medium
    assert pub1 != pub2
    pub3 = bootstrap._generate_ssh_keypair("TL-BBBBBBBBBBBB")  # same device: reuse
    assert pub2 == pub3


# ── Fund 7: watchdog progress + relay pin ────────────────────────────────────

def _fake_systemctl(tmp_path):
    calls = tmp_path / "calls"; active = tmp_path / "active"; active.touch()
    script = tmp_path / "systemctl"
    script.write_text(
        "#!/bin/bash\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_CALLS\"\n"
        "case \"${1:-}\" in\n"
        "  is-active) echo active ;;\n"
        "  show) echo 0 ;;\n"
        "esac\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, calls


def test_watchdog_restarts_active_but_hung_agent(tmp_path):
    systemctl, calls = _fake_systemctl(tmp_path)
    progress = tmp_path / "agent-progress"; progress.write_text("old\n")
    os.utime(progress, (100, 100))
    env = {**os.environ, "SYSTEMCTL_BIN": str(systemctl),
           "FAKE_CALLS": str(calls), "WATCHDOG_ONCE": "1",
           "WATCHDOG_NOW_EPOCH": "100000", "WATCHDOG_STATE_DIR": str(tmp_path / "s"),
           "WATCHDOG_MAINTENANCE_UNTIL_FILE": str(tmp_path / "none"),
           "AGENT_PROGRESS_FILE": str(progress),
           "MAX_AGENT_PROGRESS_STALE_SECONDS": "900",
           "TIMELAPSE_RELAY_PIN": "999999"}
    result = subprocess.run(["bash", str(ROOT / "edge/scripts/watchdog.sh")],
                            env=env, text=True, capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr
    assert "restart timelapse-edge.service" in calls.read_text()
    assert "uden progress" in result.stdout


def test_watchdog_relay_pin_per_hardware(tmp_path):
    model = tmp_path / "model"
    for text, pin in [("Orange Pi 4 Pro\0", "356"), ("Raspberry Pi 5\0", "18")]:
        model.write_bytes(text.encode())
        env = {**os.environ, "WATCHDOG_DEVICE_TREE_MODEL": str(model)}
        env.pop("TIMELAPSE_RELAY_PIN", None)
        out = subprocess.run(
            ["bash", "-c",
             f'source <(sed -n "/^detect_relay_pin/,/^}}/p" "{ROOT}/edge/scripts/watchdog.sh"); detect_relay_pin'],
            env=env, text=True, capture_output=True, timeout=5)
        assert out.stdout.strip() == pin, (text, out.stdout, out.stderr)


def test_agent_writes_progress_heartbeat():
    agent = (ROOT / "edge/agent.py").read_text(encoding="utf-8")
    assert "_write_progress_heartbeat" in agent
    assert "agent-progress" in agent


# ── Fund 10: rollback durability ─────────────────────────────────────────────

def test_marker_written_before_candidate_install():
    agent = (ROOT / "edge/agent.py").read_text(encoding="utf-8")
    block = agent.split("rollback_ready = True", 1)[1]
    assert block.index('state="installing"') < block.index("for item in outputs:")
    assert "mark_pending_app_update_awaiting_restart(pending_path)" in agent


def test_persistent_guard_unit_exists_and_does_not_block_agent():
    unit = (ROOT / "edge/scripts/timelapse-app-update-guard.service").read_text()
    assert "WantedBy=multi-user.target" in unit
    assert "\nBefore=timelapse-edge.service" not in unit
    managed = (ROOT / "edge/managed_units.py").read_text()
    assert "timelapse-app-update-guard.service" in managed


def test_guard_rolls_back_installing_state_after_power_loss(tmp_path):
    repo = tmp_path / "timelapse"; (repo / "edge").mkdir(parents=True)
    (repo / "prev" / "edge").mkdir(parents=True)
    (repo / "edge" / "agent.py").write_text("candidate-mixed")
    (repo / "prev" / "edge" / "agent.py").write_text("known-good")
    recovery = tmp_path / "timelapse_update_recovery" / "app-7-TL-X"
    recovery.mkdir(parents=True)
    pending = lifecycle.pending_app_update_path(repo)
    lifecycle.write_pending_app_update(
        pending, update_id=7,
        artifact={"artifact_id": "TL-X", "manifest": {"outputs": [{"path": "edge/agent.py"}]}},
        recovery_dir=recovery, repo=repo, state="installing", health_timeout_s=10)
    result = lifecycle.guard_pending_app_update(
        pending, timeout_s=0.01, poll_s=0.01,
        systemd_dir=tmp_path / "systemd", systemctl_runner=lambda argv: None,
        restart_service=False, report_rollback=False)
    assert result["state"] == "rolled_back_by_guard"
    assert (repo / "edge" / "agent.py").read_text() == "known-good"


def test_restore_refuses_symlink_and_verifies_bytes(tmp_path):
    repo = tmp_path / "timelapse"; (repo / "prev" / "edge").mkdir(parents=True)
    (repo / "edge").mkdir()
    (repo / "prev" / "edge" / "a.py").write_text("good")
    result = lifecycle.restore_previous_app_release(repo, {"manifest": {"outputs": []}})
    assert result["restored_files"] == 1
    assert (repo / "edge" / "a.py").read_text() == "good"
    (repo / "prev" / "edge" / "link.py").symlink_to("/etc/passwd")
    with pytest.raises(RuntimeError):
        lifecycle.restore_previous_app_release(repo, {"manifest": {"outputs": []}})

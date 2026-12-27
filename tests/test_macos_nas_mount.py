"""Behaviour + contract tests for deploy/macos/timelapse-mount-nas.

The script runs as root from a LaunchDaemon on the macOS Headend.  Here it is
exercised with stubbed mount/mount_smbfs/sudo so the safety rules are tested on
any CI runner that has zsh (skipped otherwise).
"""

from __future__ import annotations

import getpass
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/macos/timelapse-mount-nas"
PLIST = ROOT / "deploy/launchd/macos/dk.froekjaer.timelapse-mount-nas.plist"
PASSWORD = "s3cr:et/Pw@x"

zsh = shutil.which("zsh")
needs_zsh = pytest.mark.skipif(zsh is None, reason="zsh not installed")


def _stub(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


@pytest.fixture
def env(tmp_path: Path):
    vol = tmp_path / "Volumes"
    vol.mkdir()
    mounts = tmp_path / "mounts.txt"
    mounts.write_text("/dev/disk3s5 on / (apfs, local, journaled)\n")
    calls = tmp_path / "smbfs-calls.txt"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake_mount = _stub(bindir / "mount", f'cat "{mounts}"\n')
    fake_smbfs = _stub(bindir / "mount_smbfs", f"""
echo "$@" >> "{calls}"
url="$4"; mp="$5"
if [ "${{TL_FAKE_SMBFS_RC:-0}}" != 0 ]; then echo "mount_smbfs: server connection failed for $url"; exit "$TL_FAKE_SMBFS_RC"; fi
share="${{url##*/}}"
echo "//TIMELAPSE-PRO@LHF-NAS._smb._tcp.local/$share on $mp (smbfs, nodev, nosuid, mounted by test)" >> "{mounts}"
""")
    fake_sudo = _stub(bindir / "sudo", 'shift 3\nexec "$@"\n')
    pw = tmp_path / "nas.password"
    pw.write_text(PASSWORD + "\n")
    pw.chmod(0o600)
    cfg = tmp_path / "nas-mounts.env"
    cfg.write_text(
        "TIMELAPSE_NAS_SERVER=LHF-NAS._smb._tcp.local\n"
        "TIMELAPSE_NAS_USER=TIMELAPSE-PRO\n"
        f"TIMELAPSE_NAS_MOUNT_USER={getpass.getuser()}\n"
        f'TIMELAPSE_NAS_SHARES="timelapsePRO-DATA={vol}/timelapsePRO-DATA TimelapsePRO-backup={vol}/TimelapsePRO-backup"\n'
        f"TIMELAPSE_NAS_PASSWORD_FILE={pw}\n"
    )
    cfg.chmod(0o600)
    run_env = dict(os.environ,
                   TIMELAPSE_NAS_CONFIG=str(cfg), TIMELAPSE_NAS_MOUNT_BIN=str(fake_mount),
                   TIMELAPSE_NAS_MOUNT_SMBFS_BIN=str(fake_smbfs), TIMELAPSE_NAS_SUDO_BIN=str(fake_sudo),
                   TIMELAPSE_NAS_REQUIRED_OWNER_UID=str(os.getuid()), TIMELAPSE_NAS_VOLUMES_ROOT=str(vol))
    return dict(vol=vol, mounts=mounts, calls=calls, cfg=cfg, pw=pw, env=run_env)


def _run(env, **extra):
    proc = subprocess.run([zsh, str(SCRIPT)], env=dict(env["env"], **extra),
                          capture_output=True, text=True, timeout=30)
    return proc.returncode, proc.stdout + proc.stderr


@needs_zsh
def test_mounts_missing_shares_and_never_logs_password(env):
    rc, out = _run(env)
    assert rc == 0, out
    table = env["mounts"].read_text()
    assert f"on {env['vol']}/timelapsePRO-DATA (smbfs" in table
    assert f"on {env['vol']}/TimelapsePRO-backup (smbfs" in table
    assert PASSWORD not in out and "s3cr%3Aet" not in out
    # password reaches mount_smbfs URL-encoded, and only there
    assert "s3cr%3Aet%2FPw%40x@LHF-NAS" in env["calls"].read_text()
    assert oct((env["vol"] / "TimelapsePRO-backup").stat().st_mode)[-3:] == "700"


@needs_zsh
def test_idempotent_when_already_mounted(env):
    assert _run(env)[0] == 0
    env["calls"].write_text("")
    rc, out = _run(env)
    assert rc == 0, out
    assert env["calls"].read_text() == ""
    assert out.count("OK:") == 2


@needs_zsh
def test_refuses_to_mount_over_files_written_to_system_disk(env):
    stale = env["vol"] / "TimelapsePRO-backup"
    stale.mkdir()
    (stale / "timelapse-backup-headend-20261227.tar.gz").write_text("local")
    rc, out = _run(env)
    assert rc == 1
    assert "Mounter IKKE ovenpå" in out
    assert "TimelapsePRO-backup" not in env["calls"].read_text()
    assert (stale / "timelapse-backup-headend-20261227.tar.gz").exists()


@needs_zsh
def test_mounts_into_existing_empty_directory(env):
    (env["vol"] / "TimelapsePRO-backup").mkdir()
    rc, out = _run(env)
    assert rc == 0, out


@needs_zsh
def test_reports_share_mounted_at_dash_one_path(env):
    with env["mounts"].open("a") as fh:
        fh.write(f"//TIMELAPSE-PRO@LHF-NAS._smb._tcp.local/TimelapsePRO-backup on "
                 f"{env['vol']}/TimelapsePRO-backup-1 (smbfs, nodev, nosuid, mounted by peter)\n")
    rc, out = _run(env)
    assert rc == 1
    assert "TimelapsePRO-backup-1" in out
    assert "TimelapsePRO-backup " not in env["calls"].read_text()


@needs_zsh
def test_rejects_world_readable_config_or_password(env):
    env["pw"].chmod(0o644)
    rc, out = _run(env)
    assert rc == 1 and "mode 600" in out
    env["pw"].chmod(0o600)
    env["cfg"].chmod(0o640)
    rc, out = _run(env)
    assert rc == 1 and "mode 600" in out
    assert env["calls"].read_text() == "" if env["calls"].exists() else True


@needs_zsh
def test_failed_mount_output_is_redacted_and_nonzero(env):
    rc, out = _run(env, TL_FAKE_SMBFS_RC="68")
    assert rc == 1
    assert "server connection failed" in out
    assert PASSWORD not in out and "s3cr%3Aet%2FPw%40x" not in out


def test_launchd_contract():
    plist = plistlib.loads(PLIST.read_bytes())
    assert plist["UserName"] == "root"
    assert plist["RunAtLoad"] is True
    assert "KeepAlive" not in plist
    assert plist["StartInterval"] <= 60
    assert plist["ProgramArguments"] == ["/bin/zsh", "/usr/local/sbin/timelapse-mount-nas"]
    assert plist["EnvironmentVariables"]["TIMELAPSE_NAS_CONFIG"] == "/etc/timelapse/nas-mounts.env"
    # test-only overrides must never be set in production
    assert not any(k.endswith("_BIN") or "OWNER_UID" in k or "VOLUMES_ROOT" in k
                   for k in plist["EnvironmentVariables"])


def test_script_uses_soft_mount_and_noninteractive_sudo():
    source = SCRIPT.read_text()
    assert "-o soft" in source
    assert '-n -u "$TIMELAPSE_NAS_MOUNT_USER"' in source
    assert "redact" in source

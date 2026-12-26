"""Edge image injector must not give the service account root-used code/config.

Edge2 (2026-12-26): /opt/timelapse was owned by `timelapse` (1001) because
inject_edge_image.py ran `chown -R 1001:1001` on it, while every Edge unit runs
as root and the servicetekniker sudo rule executes code from /opt/timelapse.
"""
import os
import pathlib
import re
import shutil
import stat
import subprocess
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "headend" / "tools" / "inject_edge_image.py").read_text()


def _ownership_block() -> str:
    start = SRC.index('echo "[inject] Sætter rettigheder..."')
    end = SRC.index("# ── Unmount", start)
    return SRC[start:end]


def test_code_and_config_trees_are_root_owned():
    block = _ownership_block()
    root_chown = re.search(r"chown -R root:root \\\n(.*?)2>/dev/null", block, re.S).group(1)
    assert "/mnt/root/opt/timelapse" in root_chown
    assert "/mnt/root/etc/timelapse" in root_chown
    svc_chown = re.search(r"chown -R 1001:1001 \\\n(.*?)2>/dev/null", block, re.S).group(1)
    for path in ("/mnt/root/opt/timelapse", "/mnt/root/etc/timelapse"):
        assert path not in svc_chown, path
    for path in ("/mnt/root/data", "/mnt/root/run/timelapse", "/mnt/root/home/timelapse"):
        assert path in svc_chown, path
    assert "-perm /022" in block and "chmod go-w" in block and "! -type l" in block


def test_sudo_rule_executes_code_from_root_owned_tree():
    # The reason the tree must be root-owned: keep both facts linked.
    assert "NOPASSWD: /opt/timelapse/venv/bin/python3 /opt/timelapse/edge/tools/bootstrap_cli.py" in SRC


@pytest.mark.skipif(os.geteuid() != 0, reason="chown to root/1001 needs root")
def test_ownership_block_behaviour_on_temp_root():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="tl-inject-"))
    try:
        r = tmp / "mnt" / "root"
        files = {
            "code": r / "opt/timelapse/edge/agent.py",
            "venv": r / "opt/timelapse/venv/bin/python3",
            "secret": r / "etc/timelapse/bootstrap.yaml",
            "key": r / "etc/timelapse/device_keys/id_ed25519",
            "cache": r / "etc/timelapse/technician_keys.cache",
            "data": r / "data/capture.jpg",
            "home": r / "home/timelapse/.profile",
        }
        modes = {"code": 0o664, "venv": 0o775, "secret": 0o600, "key": 0o600,
                 "cache": 0o644, "data": 0o664, "home": 0o644}
        for key, path in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
            os.chown(path, 1001, 1001)
            path.chmod(modes[key])
        (r / "run/timelapse").mkdir(parents=True)
        (r / "home/servicetekniker").mkdir(parents=True)
        (r / "etc").joinpath("passwd").write_text("")
        outside = tmp / "outside"
        outside.write_text("x")
        os.chown(outside, 1001, 1001)
        os.symlink(outside, r / "opt/timelapse/edge/link_out")
        script = _ownership_block().replace("/mnt/root", str(r))
        subprocess.run(["bash", "-c", script], check=True, capture_output=True)

        def owner(p):
            st = os.lstat(p)
            return st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)
        assert owner(files["code"]) == (0, 0, 0o644)
        assert owner(files["venv"]) == (0, 0, 0o755)
        assert owner(files["secret"]) == (0, 0, 0o600)
        assert owner(files["key"]) == (0, 0, 0o600)
        assert owner(files["cache"]) == (0, 0, 0o644)  # nobody keeps read
        assert owner(files["data"])[:2] == (1001, 1001)
        assert owner(files["home"])[:2] == (1001, 1001)
        assert owner(outside)[:2] == (1001, 1001), "symlink target outside tree changed"
        assert stat.S_IMODE(os.lstat(r / "etc/timelapse/device_keys").st_mode) == 0o700
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

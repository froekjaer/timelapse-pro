"""Tunnel reconnect must ride out a planned headend reboot window.

Nightly evidence (Dec 2026): headend reloads ~03:06:30, the edge tunnel
then logged "alle endpoints fejlede" (SIEM log_tunnel WARNING) and once
hit "remote port forwarding failed for listen port 2201" from a stale
half-open forward.  _connect() must retry with backoff and only report
failure after every round is exhausted.
"""
import edge.tunnel.ssh_manager as ssh_manager
from edge.tunnel.ssh_manager import SshTunnelManager


class _Api:
    _device_id = "TL-TEST"

    def ping(self):
        return True

    def _post(self, *_args, **_kwargs):
        return True, {}


def _manager(monkeypatch, outcomes):
    manager = SshTunnelManager(
        {"ssh_tunnel": {
            "primary": "tunnel@headend.example:22",
            "reconnect_retry_delays_s": [5, 15, 30, 60],
        }},
        _Api(),
    )
    sleeps = []
    monkeypatch.setattr(ssh_manager.time, "sleep", sleeps.append)
    calls = []

    def fake_try(endpoint):
        calls.append(endpoint)
        outcome = outcomes.pop(0)
        if outcome is not True:
            manager._last_connect_error = outcome
            return False
        manager._last_connect_error = ""
        return True

    monkeypatch.setattr(manager, "_try_connect", fake_try)
    monkeypatch.setattr(manager, "_notify_connected", lambda: None)
    monkeypatch.setattr(manager, "_notify_failed", lambda: None)
    return manager, sleeps, calls


def test_connect_retries_across_reboot_window_then_succeeds(monkeypatch):
    manager, sleeps, calls = _manager(
        monkeypatch,
        ["Connection refused", "Connection timed out", True],
    )
    manager._connect()
    assert manager.is_connected is True
    assert sleeps == [5, 15]
    assert len(calls) == 3


def test_connect_retries_stale_remote_port_until_forward_expires(monkeypatch):
    stale = "Warning: remote port forwarding failed for listen port 2201"
    manager, sleeps, _calls = _manager(monkeypatch, [stale, stale, True])
    manager._connect()
    assert manager.is_connected is True
    assert sleeps == [5, 15]
    assert SshTunnelManager._is_stale_remote_port_error(stale) is True
    assert SshTunnelManager._is_stale_remote_port_error("refused") is False


def test_connect_reports_failure_only_after_all_rounds(monkeypatch):
    manager, sleeps, calls = _manager(monkeypatch, ["refused"] * 5)
    manager._connect()
    assert manager.is_connected is False
    assert sleeps == [5, 15, 30, 60]
    assert len(calls) == 5


def test_invalid_retry_config_falls_back_to_defaults():
    manager = SshTunnelManager(
        {"ssh_tunnel": {"reconnect_retry_delays_s": "not-a-list"}}, _Api()
    )
    assert manager._reconnect_retry_delays_s() == (5, 15, 30, 60)

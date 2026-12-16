"""_check_unit: a unit's own state is up or down; a probe that never reached systemctl is unknown."""
import subprocess

import pytest


@pytest.fixture
def status(monkeypatch):
    import brain_status as status
    monkeypatch.setattr(status, "BRAIN_HOST", "h2")
    return status


def answer(monkeypatch, status, stdout, returncode):
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(status.subprocess, "run", run)
    return seen


@pytest.mark.parametrize("host", ["h2", "h"])
def test_active_is_up_and_inactive_or_failed_is_down(monkeypatch, status, host):
    answer(monkeypatch, status, "active\n", 0)
    assert status._check_unit(host, "root", "1.2.3.4", "u") == ("up", "systemctl: active")
    for state in ("inactive", "failed"):
        answer(monkeypatch, status, state + "\n", 3)
        assert status._check_unit(host, "root", "1.2.3.4", "u") == ("down", f"systemctl: {state}")


def test_an_ssh_failure_is_unknown_not_down(monkeypatch, status):
    seen = answer(monkeypatch, status, "", 255)
    state, detail = status._check_unit("h", "root", "1.2.3.4", "g-studio-sandbox")
    assert seen[0][0] == "ssh" and state == "unknown" and "255" in detail


def test_no_answer_at_all_is_unknown(monkeypatch, status):
    answer(monkeypatch, status, "", 1)
    assert status._check_unit("h2", "root", "1.2.3.4", "u")[0] == "unknown"


def test_a_probe_that_cannot_run_is_unknown(monkeypatch, status):
    def boom(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 20)

    monkeypatch.setattr(status.subprocess, "run", boom)
    assert status._check_unit("h", "root", "1.2.3.4", "u")[0] == "unknown"

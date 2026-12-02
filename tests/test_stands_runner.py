"""Tests for airlock.stands.runner: subprocess execution, timeout, run log,
env allowlist."""

import pytest

from airlock.stands.models import BackendError, StandInstance, StandProfile, StandState
from airlock.stands.runner import build_env, run_command


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def _profile(**kwargs) -> StandProfile:
    defaults = dict(
        name="prof",
        backend="local",
        timeout_seconds=60,
        keep_artifacts="on-failure",
        source_path=None,
        source_exclude=(),
        seed_command=None,
        test_command=("true",),
    )
    defaults.update(kwargs)
    return StandProfile(**defaults)


def _instance(workdir: Path) -> StandInstance:
    return StandInstance(
        id="prof-20261201_120000-ab12",
        profile="prof",
        backend="local",
        state=StandState.READY,
        created_at="2026-12-01T12:00:00+00:00",
        updated_at="2026-12-01T12:00:00+00:00",
        workdir=str(workdir),
    )


def _run(cmd, workdir: Path, env=None, timeout=60):
    log = workdir / "logs" / "run.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    return run_command(cmd, cwd=workdir, env=env or {}, timeout=timeout, log_path=log)


# --- run_command --------------------------------------------------------------------

def test_run_command_success_and_log(tmp_path):
    result = _run(["bash", "-c", "echo ok"], tmp_path)
    assert result.exit_code == 0
    assert not result.timed_out
    assert "ok" in result.log_path.read_text(encoding="utf-8")
    assert result.seconds >= 0


def test_run_command_stderr_goes_to_log(tmp_path):
    result = _run(["bash", "-c", "echo boom >&2"], tmp_path)
    assert result.exit_code == 0
    assert "boom" in result.log_path.read_text(encoding="utf-8")


def test_run_command_failure_exit_code_passthrough(tmp_path):
    result = _run(["bash", "-c", "exit 7"], tmp_path)
    assert result.exit_code == 7


def test_run_command_missing_binary_raises_backend_error(tmp_path):
    with pytest.raises(BackendError, match="command not found"):
        _run(["definitely-not-a-real-tool-xyz"], tmp_path)


def test_run_command_timeout_kills_process(tmp_path):
    result = _run(["bash", "-c", "sleep 30"], tmp_path, timeout=1)
    assert result.timed_out
    assert result.exit_code == 124
    assert result.seconds < 30


def test_run_command_timeout_kills_children(tmp_path):
    # A background child spawned by the command must not survive the group
    # kill: it would write the proof file after its sleep — it never gets to.
    proof = tmp_path / "survivor-proof"
    cmd = ["bash", "-c", "( sleep 20; touch survivor-proof ) & wait"]
    result = _run(cmd, tmp_path, timeout=1)
    assert result.timed_out
    assert result.exit_code == 124
    assert not proof.exists()


# --- build_env ----------------------------------------------------------------------

def test_build_env_home_inside_workdir(tmp_path):
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    assert env["HOME"] == str(tmp_path / "home")


def test_build_env_never_copies_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("AIRLOCK_SECRET_TOKEN", "super-secret")
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    assert "AIRLOCK_SECRET_TOKEN" not in env
    assert "super-secret" not in env.values()


def test_build_env_stand_variables(tmp_path):
    instance = _instance(tmp_path)
    env = build_env(_profile(), instance, tmp_path)
    assert env["AIRLOCK_STAND_ID"] == instance.id
    assert env["AIRLOCK_STAND_PROFILE"] == "prof"
    assert env["AIRLOCK_STAND_BACKEND"] == "local"
    assert env["AIRLOCK_STAND_DIR"] == str(tmp_path)
    assert "AIRLOCK_STAND_ARTIFACTS" in env


def test_build_env_url_only_when_present(tmp_path):
    instance = _instance(tmp_path)
    env = build_env(_profile(), instance, tmp_path)
    assert "AIRLOCK_STAND_URL" not in env
    instance.url = "https://wp.ddev.site"
    env = build_env(_profile(), instance, tmp_path)
    assert env["AIRLOCK_STAND_URL"] == "https://wp.ddev.site"


def test_build_env_profile_env_applied(tmp_path):
    env = build_env(_profile(test_env={"WP_DEBUG": "1"}), _instance(tmp_path), tmp_path)
    assert env["WP_DEBUG"] == "1"


def test_build_env_passthrough_reads_invocation_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_TEST_TOKEN", "abc123")
    env = build_env(
        _profile(env_passthrough=("MY_TEST_TOKEN",)), _instance(tmp_path), tmp_path
    )
    assert env["MY_TEST_TOKEN"] == "abc123"


def test_build_env_allowlist_passes_path_and_term(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/custom/bin")
    monkeypatch.setenv("TERM", "dumb")
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    assert env["PATH"] == "/custom/bin"
    assert env["TERM"] == "dumb"


def test_build_env_inherited_variables_dont_leak(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_RANDOM_VAR", "leak?")
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    assert "SOME_RANDOM_VAR" not in env

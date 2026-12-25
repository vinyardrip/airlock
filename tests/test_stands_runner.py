"""Tests for airlock.stands.runner: subprocess execution, timeout, run log,
env allowlist."""

import os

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


# --- mise shims under the stand-local HOME ------------------------------------------


def test_build_env_trusts_real_mise_config(tmp_path, fake_home):
    mise_config = fake_home / ".config" / "mise"
    mise_config.mkdir(parents=True)
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    paths = env["MISE_TRUSTED_CONFIG_PATHS"].split(os.pathsep)
    assert str(mise_config) in paths
    assert env["HOME"] == str(tmp_path / "home")


def test_build_env_mise_env_absent_without_mise_config(tmp_path):
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    assert "MISE_TRUSTED_CONFIG_PATHS" not in env
    assert "MISE_DATA_DIR" not in env


def test_build_env_merges_existing_mise_trusted_paths(tmp_path, fake_home, monkeypatch):
    mise_config = fake_home / ".config" / "mise"
    mise_config.mkdir(parents=True)
    monkeypatch.setenv("MISE_TRUSTED_CONFIG_PATHS", "/opt/custom/mise")
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    paths = env["MISE_TRUSTED_CONFIG_PATHS"].split(os.pathsep)
    assert "/opt/custom/mise" in paths
    assert str(mise_config) in paths


def test_build_env_respects_xdg_mise_dirs(tmp_path, fake_home, monkeypatch):
    xdg_config = fake_home / "xdg-config"
    xdg_data = fake_home / "xdg-data"
    (xdg_config / "mise").mkdir(parents=True)
    (xdg_data / "mise").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_config))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    assert str(xdg_config / "mise") in env["MISE_TRUSTED_CONFIG_PATHS"].split(os.pathsep)
    assert env["MISE_DATA_DIR"] == str(xdg_data / "mise")


def test_build_env_shares_mise_data_dir(tmp_path, fake_home):
    data = fake_home / ".local" / "share" / "mise"
    data.mkdir(parents=True)
    env = build_env(_profile(), _instance(tmp_path), tmp_path)
    assert env["MISE_DATA_DIR"] == str(data)


def test_build_env_profile_env_overrides_mise(tmp_path, fake_home):
    (fake_home / ".config" / "mise").mkdir(parents=True)
    env = build_env(
        _profile(test_env={"MISE_TRUSTED_CONFIG_PATHS": "/explicit"}),
        _instance(tmp_path),
        tmp_path,
    )
    assert env["MISE_TRUSTED_CONFIG_PATHS"] == "/explicit"


def test_mise_shim_fails_without_trust_and_works_with_stand_env(
    tmp_path, fake_home, monkeypatch
):
    """Break-simulation: a mise shim rejects the stand-local HOME.

    The shim reproduces the real failure ("Config files ... are not trusted")
    unless the stand env carries MISE_TRUSTED_CONFIG_PATHS and MISE_DATA_DIR.
    """
    from airlock.stands.profiles import resolve_profile

    mise_config = fake_home / ".config" / "mise"
    mise_config.mkdir(parents=True)
    data = fake_home / ".local" / "share" / "mise"
    data.mkdir(parents=True)

    shim_dir = tmp_path / "shims"
    shim_dir.mkdir()
    shim = shim_dir / "node"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'if [ -z "$MISE_TRUSTED_CONFIG_PATHS" ]; then\n'
        f'  echo "mise ERROR Config files in {mise_config} are not trusted." >&2\n'
        "  exit 1\n"
        "fi\n"
        f'if [ "$MISE_DATA_DIR" != "{data}" ]; then\n'
        '  echo "mise ERROR tools are not installed in the stand home" >&2\n'
        "  exit 1\n"
        "fi\n"
        "echo shim-ok\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shim_dir) + os.pathsep + os.environ.get("PATH", ""))
    profile = resolve_profile("node")
    workdir = tmp_path / "stand"
    (workdir / "home").mkdir(parents=True)
    (workdir / "logs").mkdir()
    workdir_bin = workdir / "bin"
    workdir_bin.mkdir()

    env = build_env(profile, _instance(workdir), workdir)
    assert env["PATH"].split(os.pathsep)[0] == str(workdir_bin)
    good = run_command(
        list(profile.test_command),
        cwd=workdir,
        env=env,
        timeout=30,
        log_path=workdir / "logs" / "good.log",
    )
    assert good.exit_code == 0
    assert "shim-ok" in good.log_path.read_text(encoding="utf-8")

    # Without the mise support the same command fails — the weak spot this guards.
    broken_env = {key: value for key, value in env.items() if not key.startswith("MISE_")}
    bad = run_command(
        list(profile.test_command),
        cwd=workdir,
        env=broken_env,
        timeout=30,
        log_path=workdir / "logs" / "bad.log",
    )
    assert bad.exit_code == 1
    assert "not trusted" in bad.log_path.read_text(encoding="utf-8")

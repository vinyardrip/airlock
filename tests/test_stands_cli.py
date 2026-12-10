"""Tests for the `airlock stand` CLI group: the Phase 0 contract in --help,
planned-command errors, exit-code mapping and end-to-end runs."""

import argparse
import io
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

import airlock.cli as cli
from airlock.stands.cli import add_stand_parser

MINIMAL = '[stand]\nbackend = "local"\n\n[test]\ncommand = ["bash", "-c", "echo ok"]\n'


@pytest.fixture
def fake_paths(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AIRLOCK_STAND_ROOT", str(tmp_path / "stands"))
    monkeypatch.setenv("AIRLOCK_STAND_MIN_FREE_GB", "0")
    return home


def _run_cli(*argv):
    """Run airlock.cli.main with argv; return (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    old_argv = sys.argv
    sys.argv = list(argv)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main()
    finally:
        sys.argv = old_argv
    return code, out.getvalue(), err.getvalue()


# --- Phase 0 contract -----------------------------------------------------------------

def _stand_help_text():
    parser = argparse.ArgumentParser(prog="airlock")
    subs = parser.add_subparsers()
    stand = subs.add_parser("stand")
    add_stand_parser(stand)
    out = io.StringIO()
    with redirect_stdout(out):
        try:
            parser.parse_args(["stand", "--help"])
        except SystemExit as exc:
            assert exc.code == 0
    return out.getvalue()


def test_stand_help_lists_full_contract():
    help_text = _stand_help_text()
    for command in ("list", "up", "run", "test", "down", "shell", "status",
                    "logs", "doctor", "prune", "fixture"):
        assert command in help_text


def test_stand_help_documents_exit_codes_and_lifecycle():
    help_text = _stand_help_text()
    assert "exit codes" in help_text
    assert "creating -> starting" in help_text
    assert "ROADMAP-STANDS.md" in help_text


def test_main_help_mentions_stand():
    out = io.StringIO()
    old_argv = sys.argv
    sys.argv = ["airlock", "--help"]
    try:
        with redirect_stdout(out), pytest.raises(SystemExit) as excinfo:
            cli.main()
    finally:
        sys.argv = old_argv
    assert excinfo.value.code == 0
    assert "stand" in out.getvalue()


# --- dispatch --------------------------------------------------------------------------

def test_bare_stand_prints_help(fake_paths):
    code, out, _err = _run_cli("airlock", "stand")
    assert code == 0
    assert "list" in out


def test_shell_missing_stand(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "shell", "some-id")
    assert code == 2
    assert "no stand matches" in err


def test_fixture_build_requires_ddev_profile(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "fixture", "build", "bash")
    assert code == 2
    assert "requires the ddev backend" in err


def test_test_json_summary(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(MINIMAL, encoding="utf-8")
    code, out, _err = _run_cli("airlock", "stand", "test", str(profile), "--json")
    assert code == 0
    data = json.loads(out)
    assert data["v"] == 1
    assert data["exit_code"] == 0
    assert data["state"] == "destroyed"
    assert data["timed_out"] is False
    assert data["kept"] is False
    assert data["cleanup_failed"] is False
    assert data["ci"] is False
    assert data["workdir"] is None
    assert data["artifacts"] is None
    assert data["url"] is None


def test_test_ci_implies_json_and_sets_ci_env(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(
        '[stand]\nbackend = "local"\n\n'
        '[test]\ncommand = ["bash", "-c", "test \\"$CI\\" = 1"]\n',
        encoding="utf-8",
    )
    code, out, err = _run_cli("airlock", "stand", "test", str(profile), "--ci")
    assert code == 0, err
    data = json.loads(out)
    assert data["ci"] is True


def test_test_json_failure_reports_artifacts(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["bash", "-c", "exit 7"]\n',
        encoding="utf-8",
    )
    code, out, _err = _run_cli("airlock", "stand", "test", str(profile), "--json")
    assert code == 7
    data = json.loads(out)
    assert data["exit_code"] == 7
    assert data["artifacts"] and Path(data["artifacts"], "run.log").is_file()
    assert data["log"] and Path(data["log"]).is_file()


def test_test_json_keep_reports_workdir(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(MINIMAL, encoding="utf-8")
    code, out, _err = _run_cli("airlock", "stand", "test", str(profile), "--json", "--keep")
    assert code == 0
    data = json.loads(out)
    assert data["kept"] is True
    assert Path(data["workdir"]).is_dir()
    _code, _out, _err = _run_cli("airlock", "stand", "down", data["id"])


def test_test_help_lists_ci_and_json(fake_paths):
    out = io.StringIO()
    old_argv = sys.argv
    sys.argv = ["airlock", "stand", "test", "--help"]
    try:
        with redirect_stdout(out), pytest.raises(SystemExit) as excinfo:
            cli.main()
    finally:
        sys.argv = old_argv
    assert excinfo.value.code == 0
    assert "--ci" in out.getvalue()
    assert "--json" in out.getvalue()


# --- exit-code contract ------------------------------------------------------------------

def test_unknown_profile_is_usage_error(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "test", "no-such-profile")
    assert code == 2
    assert "[err]" in err


def test_down_unknown_stand_is_usage_error(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "down", "absent-id")
    assert code == 2
    assert "no stand matches" in err


def test_ephemeral_test_via_cli(fake_paths):
    code, out, _err = _run_cli("airlock", "stand", "test", "bash")
    assert code == 0
    assert "destroyed" in out
    assert "Test command passed" in out


def test_failing_test_exit_code_passthrough(fake_paths, tmp_path):
    profile = tmp_path / "fail.toml"
    profile.write_text(
        '[stand]\nbackend = "local"\ntimeout = "10s"\n\n[test]\n'
        'command = ["bash", "-c", "exit 7"]\n',
        encoding="utf-8",
    )
    code, out, _err = _run_cli("airlock", "stand", "test", str(profile))
    assert code == 7
    assert "failed (exit 7)" in out


def test_up_run_down_cycle_via_cli(fake_paths, tmp_path):
    profile = tmp_path / "cycle.toml"
    profile.write_text(
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["bash", "-c", "echo hi"]\n',
        encoding="utf-8",
    )
    code, out, _err = _run_cli("airlock", "stand", "up", str(profile))
    assert code == 0
    assert "ready" in out

    code, out, _err = _run_cli("airlock", "stand", "run", "cycle")
    assert code == 0
    assert "passed" in out

    code, out, _err = _run_cli("airlock", "stand", "down", "cycle")
    assert code == 0
    assert "Destroyed stand" in out


def test_shell_opens_in_stand_workdir(fake_paths, tmp_path):
    from airlock.stands.registry import list_records

    profile = tmp_path / "shell.toml"
    profile.write_text(MINIMAL, encoding="utf-8")
    code, _out, _err = _run_cli("airlock", "stand", "up", str(profile))
    assert code == 0
    stand_id = list_records()[0].id

    env = dict(
        os.environ,
        HOME=str(fake_paths),
        AIRLOCK_STAND_ROOT=str(tmp_path / "stands"),
        SHELL="/bin/bash",
    )
    repo = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "-m", "airlock", "stand", "shell", stand_id],
        cwd=repo,
        env=env,
        text=True,
        input='printf "id=%s\\ndir=%s\\n" "$AIRLOCK_STAND_ID" "$AIRLOCK_STAND_DIR"; exit\n',
        capture_output=True,
        timeout=30,
    )

    assert proc.returncode == 0, proc.stderr
    assert f"id={stand_id}" in proc.stdout
    assert f"dir={tmp_path / 'stands' / stand_id}" in proc.stdout
    assert "Shell in stand" in proc.stdout


def test_doctor_empty_registry_ok(fake_paths):
    code, out, _err = _run_cli("airlock", "stand", "doctor")
    assert code == 0
    assert "Registry" in out


def test_doctor_flags_low_disk(fake_paths, monkeypatch):
    monkeypatch.setenv("AIRLOCK_STAND_MIN_FREE_GB", "1000000")
    code, out, _err = _run_cli("airlock", "stand", "doctor")
    assert code == 3
    assert "[low]" in out


def test_doctor_flags_stale_record(fake_paths):
    from airlock.stands.models import StandInstance, StandState
    from airlock.stands.registry import write_record

    write_record(
        StandInstance(
            id="bash-stale",
            profile="bash",
            backend="local",
            state=StandState.RUNNING,
            created_at="2026-12-01T12:00:00+00:00",
            updated_at="2026-12-01T12:00:00+00:00",
            workdir="/nowhere/bash-stale",
        )
    )
    code, _out, _err = _run_cli("airlock", "stand", "doctor")
    assert code == 3


# --- Phase 2: status / logs ---------------------------------------------------------------


def _up_and_run(*argv):
    code, out, _err = _run_cli("airlock", "stand", *argv)
    assert code == 0, (code, out)
    return out


def test_status_shows_state_and_lock(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(MINIMAL, encoding="utf-8")
    out = _up_and_run("up", str(profile))
    stand_id = next(
        line.split()[2] for line in out.splitlines() if line.startswith("[i] Stand ")
    )

    code, out, _err = _run_cli("airlock", "stand", "status", stand_id)
    assert code == 0
    for needle in ("State:      ready", "Lock:       free", "Runs:       0",
                   "Workdir:", "stand.json"):
        assert needle in out

    _run_cli("airlock", "stand", "down", stand_id)


def test_status_ambiguous_substring_is_usage_error(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "status", "zzz")
    assert code == 2
    assert "no stand matches" in err


def test_logs_prints_run_output_after_run(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(MINIMAL, encoding="utf-8")
    out = _up_and_run("up", str(profile))
    stand_id = next(
        line.split()[2] for line in out.splitlines() if line.startswith("[i] Stand ")
    )
    _up_and_run("run", stand_id)

    code, out, _err = _run_cli("airlock", "stand", "logs", stand_id)
    assert code == 0
    assert "ok" in out

    _run_cli("airlock", "stand", "down", stand_id)


def test_logs_survive_destroy_when_artifacts_kept(fake_paths, tmp_path):
    profile = tmp_path / "keep.toml"
    profile.write_text(
        '[stand]\nbackend = "local"\nkeep_artifacts = "always"\n\n'
        '[test]\ncommand = ["bash", "-c", "echo kept-line"]\n',
        encoding="utf-8",
    )
    out = _up_and_run("up", str(profile))
    stand_id = next(
        line.split()[2] for line in out.splitlines() if line.startswith("[i] Stand ")
    )
    _up_and_run("run", stand_id)
    _run_cli("airlock", "stand", "down", stand_id)

    code, out, _err = _run_cli("airlock", "stand", "logs", stand_id)
    assert code == 0
    assert "kept-line" in out


def test_logs_missing_log_is_usage_error(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "logs", "absent-id")
    assert code == 2
    assert "no stand matches" in err


# --- Phase 2: test --keep -------------------------------------------------------------


def test_test_keep_leaves_stand_ready_for_rerun(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(MINIMAL, encoding="utf-8")

    code, out, _err = _run_cli("airlock", "stand", "test", str(profile), "--keep")
    assert code == 0
    assert "kept for debugging" in out
    stand_id = next(
        line.split()[2] for line in out.splitlines() if line.startswith("[i] Stand ")
    )

    # Re-run on the kept stand, then destroy it.
    code, out, _err = _run_cli("airlock", "stand", "run", stand_id)
    assert code == 0 and "passed" in out
    code, out, _err = _run_cli("airlock", "stand", "down", stand_id)
    assert code == 0 and "Destroyed" in out


# --- Phase 2: doctor --orphans / prune ------------------------------------------------


def _write_record(state, stand_id="bash-crash", workdir="/nowhere/x"):
    from airlock.stands.models import StandInstance, StandState
    from airlock.stands.registry import write_record

    write_record(
        StandInstance(
            id=stand_id,
            profile="bash",
            backend="local",
            state=StandState[state.upper()],
            created_at="2026-12-01T12:00:00+00:00",
            updated_at="2026-12-01T12:00:00+00:00",
            workdir=workdir,
        )
    )


def test_shell_requires_ready_stand(fake_paths):
    _write_record("DESTROYED")
    code, _out, err = _run_cli("airlock", "stand", "shell", "bash-crash")
    assert code == 2
    assert "not ready" in err


def test_shell_missing_workdir_is_backend_error(fake_paths):
    _write_record("READY")
    code, _out, err = _run_cli("airlock", "stand", "shell", "bash-crash")
    assert code == 3
    assert "working directory is missing" in err


def test_doctor_orphans_flags_unrecorded_workdir(fake_paths, tmp_path):
    stray = tmp_path / "stands" / "bash-stray"
    stray.mkdir(parents=True)

    code, out, _err = _run_cli("airlock", "stand", "doctor", "--orphans")
    assert code == 3
    assert "[orphan-dir]" in out and "bash-stray" in out

    # Without the flag the work root is not scanned.
    code, out, _err = _run_cli("airlock", "stand", "doctor")
    assert code == 0
    assert "[orphan-dir]" not in out


def test_prune_dry_run_lists_without_executing(fake_paths, tmp_path):
    _write_record("RUNNING")  # crashed: no live lock holder
    stray = tmp_path / "stands" / "bash-stray"
    stray.mkdir(parents=True)

    code, out, _err = _run_cli("airlock", "stand", "prune", "--dry-run")
    assert code == 0
    assert "repair bash-crash" in out
    assert "bash-stray" in out
    assert stray.is_dir()  # dry run touched nothing


def test_prune_repairs_crashed_stand_and_keeps_healthy_one(fake_paths, tmp_path):
    from airlock.stands.lifecycle import create_stand
    from airlock.stands.models import StandProfile, StandState
    from airlock.stands.registry import read_record

    _write_record("RUNNING")  # crashed mid-run: workdir /nowhere/x is gone

    profile = StandProfile(
        name="prof", backend="local", timeout_seconds=60,
        keep_artifacts="on-failure", source_path=None, source_exclude=(),
        seed_command=None, test_command=("bash", "-c", "echo ok"),
    )
    healthy = create_stand(profile)

    code, out, _err = _run_cli("airlock", "stand", "prune")
    assert code == 0
    assert "repair bash-crash" in out

    crashed = read_record("bash-crash")
    assert crashed.state is StandState.DESTROYED
    # The healthy stand is untouched.
    still = read_record(healthy.id)
    assert still.state is StandState.READY
    assert Path(healthy.workdir).is_dir()

    _run_cli("airlock", "stand", "down", healthy.id)


def test_prune_removes_corrupt_record_and_leftovers(fake_paths, tmp_path):
    from airlock.stands.registry import read_record, record_path, write_record

    corrupt = record_path("broken")
    corrupt.parent.mkdir(parents=True)
    corrupt.write_text("{not json", encoding="utf-8")

    destroyed_with_leftover = Path(tmp_path / "stands" / "bash-left")
    destroyed_with_leftover.mkdir(parents=True)
    _write_record("DESTROYED", stand_id="bash-left", workdir=str(destroyed_with_leftover))

    stray = tmp_path / "stands" / "bash-stray"
    stray.mkdir()

    code, out, _err = _run_cli("airlock", "stand", "prune")
    assert code == 0
    assert "corrupt record broken" in out
    assert "bash-left" in out and "bash-stray" in out
    assert not destroyed_with_leftover.exists()
    assert not stray.exists()
    # Corrupt record's metadata is gone entirely.
    assert not corrupt.parent.exists()
    assert read_record("broken") is None


def test_prune_skips_stand_with_live_lock(fake_paths):
    import fcntl as fcntl_mod
    from airlock.stands.registry import meta_root, read_record

    _write_record("RUNNING")
    lock_path = meta_root() / "bash-crash" / "lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl_mod.flock(fd, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
    try:
        code, out, _err = _run_cli("airlock", "stand", "prune")
        assert code == 0
        assert "Nothing to prune" in out  # lock held → not crashed → skipped
        assert read_record("bash-crash").state.value == "running"
    finally:
        fcntl_mod.flock(fd, fcntl_mod.LOCK_UN)
        os.close(fd)


def test_prune_retains_only_newest_terminal_records(fake_paths):
    from airlock.stands.models import StandInstance, StandState
    from airlock.stands.registry import read_record, write_record

    for day in range(1, 6):
        write_record(
            StandInstance(
                id=f"bash-old-{day}",
                profile="bash",
                backend="local",
                state=StandState.DESTROYED,
                created_at=f"2026-12-{day:02d}T12:00:00+00:00",
                updated_at=f"2026-12-{day:02d}T12:00:00+00:00",
                workdir=f"/nowhere/old-{day}",
            )
        )
    write_record(
        StandInstance(
            id="bash-kept",
            profile="bash",
            backend="local",
            state=StandState.READY,
            created_at="2026-12-06T12:00:00+00:00",
            updated_at="2026-12-06T12:00:00+00:00",
            workdir="/nowhere/kept",
        )
    )

    code, out, _err = _run_cli("airlock", "stand", "prune", "--dry-run")
    assert code == 0
    assert "remove old record bash-old-1" in out
    assert "remove old record bash-old-2" in out
    assert "remove old record bash-old-3" not in out
    assert read_record("bash-old-1") is not None  # dry run touched nothing

    code, out, _err = _run_cli("airlock", "stand", "prune")
    assert code == 0
    assert "remove old record bash-old-1" in out
    assert "remove old record bash-old-2" in out
    for day in (1, 2):
        assert read_record(f"bash-old-{day}") is None
    for day in (3, 4, 5):
        assert read_record(f"bash-old-{day}").state is StandState.DESTROYED
    # Ready (including --keep debugging sessions) is never rotated.
    assert read_record("bash-kept").state is StandState.READY


# --- Phase 2 acceptance: kill -9 mid-run → doctor → prune ------------------------------


def test_kill9_acceptance_doctor_reports_and_prune_repairs(fake_paths, tmp_path):
    """ROADMAP-STANDS.md §11 Phase 2 acceptance, via a real subprocess.

    `airlock stand test <slow-profile>` is SIGKILLed mid-run; afterwards
    `doctor` reports the crashed stand (exit 3) and `prune` repairs it
    while a healthy stand is left untouched.
    """
    slow = tmp_path / "slow.toml"
    slow.write_text(
        '[stand]\nbackend = "local"\ntimeout = "60s"\n\n'
        '[test]\ncommand = ["bash", "-c", "sleep 60"]\n',
        encoding="utf-8",
    )

    env = dict(os.environ, HOME=str(fake_paths), AIRLOCK_STAND_ROOT=str(tmp_path / "stands"))
    repo = Path(__file__).resolve().parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "airlock", "stand", "test", str(slow)],
        cwd=repo, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    # Wait until the run is actually in flight (state=running).
    meta = fake_paths / ".local" / "share" / "airlock" / "stands"
    deadline = time.monotonic() + 15
    stand_id = None
    while time.monotonic() < deadline:
        if meta.is_dir():
            for entry in meta.iterdir():
                record = entry / "stand.json"
                if record.is_file() and json.loads(record.read_text())["state"] == "running":
                    stand_id = entry.name
                    break
        if stand_id:
            break
        time.sleep(0.05)
    assert stand_id, "slow run never reached state=running"

    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    proc.wait(timeout=10)

    # A healthy stand the prune must not touch.
    from airlock.stands.lifecycle import create_stand
    from airlock.stands.models import StandProfile, StandState
    from airlock.stands.registry import read_record

    profile = StandProfile(
        name="prof", backend="local", timeout_seconds=60,
        keep_artifacts="on-failure", source_path=None, source_exclude=(),
        seed_command=None, test_command=("bash", "-c", "echo ok"),
    )
    healthy = create_stand(profile)

    code, out, _err = _run_cli("airlock", "stand", "doctor", "--orphans")
    assert code == 3
    assert f"[stale] {stand_id} state=running" in out
    assert "no live process holds the lock" in out

    code, out, _err = _run_cli("airlock", "stand", "prune")
    assert code == 0
    assert f"repair {stand_id}" in out
    assert read_record(stand_id).state is StandState.DESTROYED

    still = read_record(healthy.id)
    assert still.state is StandState.READY
    assert Path(healthy.workdir).is_dir()

    _run_cli("airlock", "stand", "down", healthy.id)

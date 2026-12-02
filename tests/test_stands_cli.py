"""Tests for the `airlock stand` CLI group: the Phase 0 contract in --help,
planned-command errors, exit-code mapping and end-to-end runs."""

import argparse
import io
import sys
from contextlib import redirect_stderr, redirect_stdout

import pytest

import airlock.cli as cli
from airlock.stands.cli import add_stand_parser


@pytest.fixture
def fake_paths(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AIRLOCK_STAND_ROOT", str(tmp_path / "stands"))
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


@pytest.mark.parametrize(
    ("argv", "phase"),
    [
        (("shell", "some-id"), 2),
        (("status", "some-id"), 2),
        (("logs", "some-id"), 2),
        (("prune",), 2),
    ],
)
def test_planned_commands_fail_with_phase_pointers(fake_paths, argv, phase):
    code, _out, err = _run_cli("airlock", "stand", *argv)
    assert code == 2
    assert f"phase {phase}" in err


def test_planned_fixture_build(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "fixture", "build", "bash")
    assert code == 2
    assert "phase 4" in err


def test_planned_keep_flag(fake_paths, tmp_path):
    profile = tmp_path / "p.toml"
    profile.write_text(
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\n', encoding="utf-8"
    )
    code, _out, err = _run_cli("airlock", "stand", "test", str(profile), "--keep")
    assert code == 2
    assert "phase 2" in err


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


def test_doctor_empty_registry_ok(fake_paths):
    code, out, _err = _run_cli("airlock", "stand", "doctor")
    assert code == 0
    assert "Registry" in out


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

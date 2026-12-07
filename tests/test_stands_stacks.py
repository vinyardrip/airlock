"""Tests for the stack map (airlock.stands.stacks): the two-flag shorthand
for picking a stack — `-php -wordpress` is sugar for the `wordpress` profile,
resolved through the same merge chain as a typed profile name."""

import argparse
import io
import sys
from contextlib import redirect_stderr, redirect_stdout

import pytest

import airlock.cli as cli
from airlock.stands.models import ProfileError
from airlock.stands.stacks import (
    STACKS,
    add_stack_flags,
    resolve_stack,
    stack_help,
)

from tests.test_stands_cli import _run_cli, fake_paths  # noqa: F401 (fixture reuse)


# --- resolve_stack -------------------------------------------------------------------


def test_bare_runtime_maps_to_its_profile():
    assert resolve_stack("bash", None) == "bash"
    assert resolve_stack("py", None) == "python"
    assert resolve_stack("node", None) == "node"


def test_runtime_plus_framework_maps_to_profile():
    assert resolve_stack("php", "wordpress") == "wordpress"


def test_node_and_python_builtins_are_shipped(tmp_path, monkeypatch):
    from airlock.stands.profiles import resolve_profile

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    node = resolve_profile("node")
    python = resolve_profile("python")
    assert node.backend == python.backend == "local"
    assert node.test_command[:2] == ("node", "-e")
    assert python.test_command[:2] == ("python3", "-c")


@pytest.mark.parametrize(
    ("runtime", "framework", "match"),
    [
        (None, None, "no profile or stack given"),
        (None, "wordpress", r"-wordpress refines a runtime; add -php"),
        ("php", "magento", "unknown framework -magento"),
        ("bash", "wordpress", "does not pair with -bash"),
        ("php", None, "planned for phase 7"),
        ("php", "laravel", r"stack -php -laravel \(profile php-laravel\) is planned"),
    ],
)
def test_invalid_combinations_are_profile_errors(runtime, framework, match):
    with pytest.raises(ProfileError, match=match):
        resolve_stack(runtime, framework)


def test_every_stack_has_a_unique_flags_pair():
    seen = set()
    for stack in STACKS:
        key = (stack.runtime, stack.framework)
        assert key not in seen
        seen.add(key)


# --- help table ------------------------------------------------------------------------


def test_stack_help_lists_all_combos():
    text = stack_help()
    for needle in ("-bash", "-py", "-php", "-node", "-php -wordpress", "-> wordpress",
                   "-> python", "-> node"):
        assert needle in text
    assert "(planned, phase 7)" in text
    assert "-> python (planned" not in text
    assert "-> node (planned" not in text


def test_stand_epilog_contains_the_stack_table():
    parser = argparse.ArgumentParser(prog="airlock")
    subs = parser.add_subparsers()
    stand = subs.add_parser("stand")
    from airlock.stands.cli import add_stand_parser

    add_stand_parser(stand)
    out = io.StringIO()
    with redirect_stdout(out):
        try:
            parser.parse_args(["stand", "--help"])
        except SystemExit as exc:
            assert exc.code == 0
    assert "-php -wordpress" in out.getvalue()
    assert "-> bash" in out.getvalue()


def test_add_stack_flags_are_mutually_exclusive_per_group():
    parser = argparse.ArgumentParser()
    add_stack_flags(parser)
    args = parser.parse_args(["-php", "-wordpress"])
    assert args.stack_runtime == "php" and args.stack_framework == "wordpress"
    with pytest.raises(SystemExit):
        parser.parse_args(["-php", "-node"])  # two runtimes
    with pytest.raises(SystemExit):
        parser.parse_args(["-wordpress", "-laravel"])  # two frameworks


# --- CLI wiring --------------------------------------------------------------------------


def test_cli_test_bash_stack_runs_end_to_end(fake_paths):
    code, out, _err = _run_cli("airlock", "stand", "test", "-bash")
    assert code == 0
    assert "Test command passed" in out
    assert "destroyed" in out


def test_cli_framework_without_runtime_is_a_usage_error(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "test", "-wordpress")
    assert code == 2
    assert "refines a runtime" in err


def test_cli_planned_stack_points_at_the_roadmap(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "test", "-php", "-laravel")
    assert code == 2
    assert "planned for phase 7" in err


def test_cli_flags_and_positional_are_exclusive(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "test", "bash", "-php")
    assert code == 2
    assert "not both" in err


def test_cli_missing_profile_hint_mentions_stack_flags(fake_paths):
    code, _out, err = _run_cli("airlock", "stand", "test")
    assert code == 2
    assert "stack flags" in err


def test_cli_up_accepts_stack_flags(fake_paths):
    code, out, _err = _run_cli("airlock", "stand", "up", "-bash")
    assert code == 0
    assert "ready" in out
    stand_id = next(
        line.split()[2] for line in out.splitlines() if line.startswith("[i] Stand ")
    )
    _run_cli("airlock", "stand", "down", stand_id)


def test_cli_fixture_build_stack_resolves_before_ddev_check(fake_paths):
    # -bash resolves to the bash profile; the fixture build refuses it
    # because the profile is not ddev — the stack layer sits below that.
    code, _out, err = _run_cli("airlock", "stand", "fixture", "build", "-bash")
    assert code == 2
    assert "requires the ddev backend" in err


def test_stack_flags_do_not_leak_into_other_commands(fake_paths, capsys):
    # `run` takes a stand id, not stack flags: argparse must reject them.
    out, err = io.StringIO(), io.StringIO()
    old_argv = sys.argv
    sys.argv = ["airlock", "stand", "run", "-bash"]
    try:
        with redirect_stdout(out), redirect_stderr(err), pytest.raises(SystemExit) as exc:
            cli.main()
    finally:
        sys.argv = old_argv
    assert exc.value.code == 2

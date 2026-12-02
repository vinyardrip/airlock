"""Tests for airlock.stands.profiles: duration parsing, strict TOML validation,
resolution of built-in and file-based profiles."""

from pathlib import Path

import pytest

from airlock.stands.models import ProfileError
from airlock.stands.profiles import (
    built_in_profile_names,
    load_profile_file,
    parse_duration,
    resolve_profile,
    validate_profile_name,
)


def _write_profile(tmp_path: Path, body: str, name: str = "prof.toml") -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


MINIMAL = '[stand]\nbackend = "local"\n\n[test]\ncommand = ["bash", "-c", "echo ok"]\n'


# --- parse_duration ----------------------------------------------------------------

@pytest.mark.parametrize(
    ("text", "expected"),
    [("2m", 120), ("45s", 45), ("1h", 3600), ("1h30m", 5400), ("1h2m3s", 3723)],
)
def test_parse_duration_valid(text, expected):
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["", "10", "m", "2x", "1.5h", None, ["30m"]])
def test_parse_duration_invalid(text):
    with pytest.raises(ProfileError):
        parse_duration(text)


# --- profile name ------------------------------------------------------------------

def test_validate_profile_name_lowercases_and_accepts():
    assert validate_profile_name("My_Profile") == "my_profile"
    assert validate_profile_name("wp-e2e") == "wp-e2e"


@pytest.mark.parametrize("name", ["-lead", "a b", "верблюд", "9" * 41, ""])
def test_validate_profile_name_rejects_unsafe(name):
    with pytest.raises(ProfileError):
        validate_profile_name(name)


# --- validation --------------------------------------------------------------------

def test_minimal_profile_defaults(tmp_path):
    path = _write_profile(tmp_path, MINIMAL)
    profile = load_profile_file(path)
    assert profile.name == "prof"
    assert profile.backend == "local"
    assert profile.timeout_seconds == 600  # default 10m
    assert profile.keep_artifacts == "on-failure"
    assert profile.test_command == ("bash", "-c", "echo ok")
    assert profile.seed_command is None
    assert profile.source_path is None
    assert profile.origin == path


def test_full_profile_roundtrip(tmp_path, monkeypatch):
    body = """\
[stand]
backend = "local"
timeout = "90s"
keep_artifacts = "always"

[source]
path = "src"
exclude = ["ignored-dir"]

[seed]
command = ["bash", "-c", "seed"]

[test]
command = ["pytest", "-q"]
env = { WP_DEBUG = "1" }
env_passthrough = ["API_TOKEN"]
"""
    src = tmp_path / "src"
    src.mkdir()
    monkeypatch.chdir(tmp_path)
    profile = load_profile_file(_write_profile(tmp_path, body))
    assert profile.timeout_seconds == 90
    assert profile.keep_artifacts == "always"
    assert profile.source_path == src.resolve()
    assert profile.source_exclude == ("ignored-dir",)
    assert profile.seed_command == ("bash", "-c", "seed")
    assert profile.test_command == ("pytest", "-q")
    assert profile.test_env == {"WP_DEBUG": "1"}
    assert profile.env_passthrough == ("API_TOKEN",)


def test_relative_source_resolves_against_cwd(tmp_path, monkeypatch):
    (tmp_path / "tree").mkdir()
    monkeypatch.chdir(tmp_path)
    body = MINIMAL.replace(
        "[test]", '[source]\npath = "tree"\n\n[test]'
    )
    profile = load_profile_file(_write_profile(tmp_path, body))
    assert profile.source_path == (tmp_path / "tree").resolve()


def test_home_relative_source_expands(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    body = MINIMAL.replace("[test]", '[source]\npath = "~/tree"\n\n[test]')
    profile = load_profile_file(_write_profile(tmp_path, body))
    assert profile.source_path == (tmp_path / "home" / "tree").resolve()


@pytest.mark.parametrize(
    "body",
    [
        # no [test] at all
        '[stand]\nbackend = "local"\n',
        # empty command
        '[stand]\nbackend = "local"\n\n[test]\ncommand = []\n',
        # backend required
        '[test]\ncommand = ["true"]\n',
        # unknown backend
        '[stand]\nbackend = "wp-env"\n\n[test]\ncommand = ["true"]\n',
        # planned backend
        '[stand]\nbackend = "ddev"\n\n[test]\ncommand = ["true"]\n',
        # unknown section
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\n\n[deploy]\nx = 1\n',
        # fixture section reserved for a later phase
        '[stand]\nbackend = "local"\n\n[fixture]\ndb = "db.sql.gz"\n\n[test]\ncommand = ["true"]\n',
        # unknown keys
        '[stand]\nbackend = "local"\nparallel = true\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[source]\nsymlink = true\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[seed]\ncommand = ["true"]\nretries = 2\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\nnoop = "x"\n',
        # bad enum
        '[stand]\nbackend = "local"\nkeep_artifacts = "sometimes"\n\n[test]\ncommand = ["true"]\n',
        # bad duration
        '[stand]\nbackend = "local"\ntimeout = "soon"\n\n[test]\ncommand = ["true"]\n',
        # non-string env value
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\nenv = { WP_DEBUG = 1 }\n',
        # non-list env_passthrough
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\nenv_passthrough = "TOKEN"\n',
    ],
)
def test_invalid_profiles_rejected(tmp_path, body):
    path = _write_profile(tmp_path, body)
    with pytest.raises(ProfileError):
        load_profile_file(path)


def test_unknown_backend_error_points_at_roadmap(tmp_path):
    path = _write_profile(
        tmp_path, '[stand]\nbackend = "ddev"\n\n[test]\ncommand = ["true"]\n'
    )
    with pytest.raises(ProfileError, match="planned for a later phase"):
        load_profile_file(path)


def test_fixture_section_error_names_the_fixtures_phase(tmp_path):
    path = _write_profile(
        tmp_path,
        '[stand]\nbackend = "local"\n\n[fixture]\ndb = "x"\n\n[test]\ncommand = ["true"]\n',
    )
    with pytest.raises(ProfileError, match="fixtures phase"):
        load_profile_file(path)


def test_invalid_toml_reported(tmp_path):
    path = _write_profile(tmp_path, "[stand\nbackend ==")
    with pytest.raises(ProfileError, match="not valid TOML"):
        load_profile_file(path)


def test_missing_file(tmp_path):
    with pytest.raises(ProfileError, match="not found"):
        load_profile_file(tmp_path / "absent.toml")


# --- resolution --------------------------------------------------------------------

def test_resolve_builtin_bash():
    profile = resolve_profile("bash")
    assert profile.name == "bash"
    assert profile.backend == "local"
    assert profile.test_command == ("bash", "-c", "echo ok")
    assert profile.origin is not None and profile.origin.is_file()


def test_resolve_unknown_lists_builtins():
    with pytest.raises(ProfileError, match="bash"):
        resolve_profile("no-such-profile")
    assert "bash" in built_in_profile_names()


def test_resolve_file_path(tmp_path):
    path = _write_profile(tmp_path, MINIMAL, name="My_Custom.toml")
    profile = resolve_profile(str(path))
    assert profile.name == "my_custom"


def test_resolve_bare_existing_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_profile(tmp_path, MINIMAL, name="local.toml")
    profile = resolve_profile("local.toml")
    assert profile.name == "local"

"""Tests for airlock.stands.profiles: duration parsing, strict TOML validation,
resolution of built-in and file-based profiles."""

from pathlib import Path

import pytest

from airlock.stands.models import ProfileError
from airlock.stands.profiles import (
    available_profile_names,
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

[artifacts]
paths = ["test-results", "playwright-report"]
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
    assert profile.artifact_paths == ("test-results", "playwright-report")
    assert profile.dump_db == "never"


def test_backend_ddev_php_is_parsed(tmp_path):
    body = (
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nphp = "8.5"\n\n'
        '[test]\ncommand = ["true"]\n'
    )
    profile = load_profile_file(_write_profile(tmp_path, body))
    assert profile.ddev_php == "8.5"
    assert profile.ddev_project_type == "wordpress"
    assert profile.ddev_docroot == ""


def test_backend_ddev_project_type_and_docroot_defaults(tmp_path):
    laravel = load_profile_file(
        _write_profile(
            tmp_path,
            '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nproject_type = "laravel"\n\n'
            '[test]\ncommand = ["true"]\n',
            name="lara.toml",
        )
    )
    assert laravel.ddev_project_type == "laravel"
    assert laravel.ddev_docroot == "public"

    drupal = load_profile_file(
        _write_profile(
            tmp_path,
            '[stand]\nbackend = "ddev"\n\n[backend.ddev]\ncms = "drupal11"\ndocroot = "htdocs/"\n\n'
            '[test]\ncommand = ["true"]\n',
            name="drupal.toml",
        )
    )
    assert drupal.ddev_project_type == "drupal11"
    assert drupal.ddev_docroot == "htdocs"

    opencart = load_profile_file(
        _write_profile(
            tmp_path,
            '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nproject_type = "opencart"\n\n'
            '[test]\ncommand = ["true"]\n',
            name="oc.toml",
        )
    )
    assert opencart.ddev_project_type == "opencart"
    assert opencart.ddev_docroot == ""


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
        # unknown section
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\n\n[deploy]\nx = 1\n',
        # unknown keys
        '[stand]\nbackend = "local"\nparallel = true\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[source]\nsymlink = true\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[seed]\ncommand = ["true"]\nretries = 2\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\nnoop = "x"\n',
        # plugins are ddev-only
        '[stand]\nbackend = "local"\n\n[source]\nplugins = ["/tmp/some-plugin"]\n\n[test]\ncommand = ["true"]\n',
        # plugins entries must be strings
        '[stand]\nbackend = "ddev"\n\n[source]\nplugins = [42]\n\n[test]\ncommand = ["true"]\n',
        # fixture paths must be strings
        '[stand]\nbackend = "ddev"\n\n[fixture]\ndb = 5\n\n[test]\ncommand = ["true"]\n',
        # bad enum
        '[stand]\nbackend = "local"\nkeep_artifacts = "sometimes"\n\n[test]\ncommand = ["true"]\n',
        # bad duration
        '[stand]\nbackend = "local"\ntimeout = "soon"\n\n[test]\ncommand = ["true"]\n',
        # non-string env value
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\nenv = { WP_DEBUG = 1 }\n',
        # non-list env_passthrough
        '[stand]\nbackend = "local"\n\n[test]\ncommand = ["true"]\nenv_passthrough = "TOKEN"\n',
        # artifacts paths must be a list of strings
        '[stand]\nbackend = "local"\n\n[artifacts]\npaths = "test-results"\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[artifacts]\npaths = [42]\n\n[test]\ncommand = ["true"]\n',
        # artifact paths must stay inside the stand
        '[stand]\nbackend = "local"\n\n[artifacts]\npaths = ["/tmp/out"]\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[artifacts]\npaths = ["../out"]\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[artifacts]\npaths = ["."]\n\n[test]\ncommand = ["true"]\n',
        # bad dump policy
        '[stand]\nbackend = "ddev"\n\n[artifacts]\ndump_db = "sometimes"\n\n[test]\ncommand = ["true"]\n',
        # DB dumps are a ddev feature
        '[stand]\nbackend = "local"\n\n[artifacts]\ndump_db = "on-failure"\n\n[test]\ncommand = ["true"]\n',
        # backend overrides only accept known keys
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nnodejs = "22"\n\n[test]\ncommand = ["true"]\n',
        # backend overrides must be tables
        '[stand]\nbackend = "ddev"\n\n[backend]\nddev = "8.5"\n\n[test]\ncommand = ["true"]\n',
        # php must be a major.minor string
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nphp = 8.5\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nphp = "8"\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nphp = "8.5.1"\n\n[test]\ncommand = ["true"]\n',
        # ddev overrides require the ddev backend
        '[stand]\nbackend = "local"\n\n[backend.ddev]\nphp = "8.5"\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "local"\n\n[backend.ddev]\nproject_type = "laravel"\n\n[test]\ncommand = ["true"]\n',
        # invalid ddev project_type / cms mismatch / unsafe docroot
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nproject_type = "rails"\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nproject_type = "laravel"\ncms = "joomla"\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\ndocroot = "../outside"\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\ndocroot = "/var/www"\n\n[test]\ncommand = ["true"]\n',
        # source.plugins and [fixture] require WordPress project_type
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nproject_type = "laravel"\n\n[source]\nplugins = ["/tmp/p"]\n\n[test]\ncommand = ["true"]\n',
        '[stand]\nbackend = "ddev"\n\n[backend.ddev]\nproject_type = "laravel"\n\n[fixture]\ndb = "x.sql.gz"\n\n[test]\ncommand = ["true"]\n',
    ],
)
def test_invalid_profiles_rejected(tmp_path, body):
    path = _write_profile(tmp_path, body)
    with pytest.raises(ProfileError):
        load_profile_file(path)


def test_unknown_backend_error_lists_available(tmp_path):
    path = _write_profile(
        tmp_path, '[stand]\nbackend = "wp-env"\n\n[test]\ncommand = ["true"]\n'
    )
    with pytest.raises(ProfileError, match=r"available: local, ddev"):
        load_profile_file(path)


def test_ddev_backend_is_accepted(tmp_path):
    path = _write_profile(
        tmp_path, '[stand]\nbackend = "ddev"\n\n[test]\ncommand = ["true"]\n'
    )
    profile = load_profile_file(path)
    assert profile.backend == "ddev"


def test_fixture_section_now_supported(tmp_path):
    path = _write_profile(
        tmp_path,
        '[stand]\nbackend = "ddev"\n\n[fixture]\ndb = "x.sql.gz"\n\n[test]\ncommand = ["true"]\n',
    )
    profile = load_profile_file(path)
    assert profile.fixture is not None
    assert profile.fixture.db.name == "x.sql.gz"


def test_dump_db_policy_supported_on_ddev(tmp_path):
    path = _write_profile(
        tmp_path,
        '[stand]\nbackend = "ddev"\n\n[artifacts]\ndump_db = "on-failure"\n\n[test]\ncommand = ["true"]\n',
    )
    profile = load_profile_file(path)
    assert profile.dump_db == "on-failure"


def test_builtin_wordpress_dumps_failed_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    profile = resolve_profile("wordpress")
    assert profile.backend == "ddev"
    assert profile.dump_db == "on-failure"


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
    # Name-based profiles re-resolve through the merge chain on later runs,
    # so no origin file is pinned (records store the name, not the path).
    assert profile.origin is None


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


# --- merge chain: built-in < user < project --------------------------------------------

USER_OVERRIDE = '[stand]\nbackend = "local"\ntimeout = "5m"\nkeep_artifacts = "always"\n'
PROJECT_OVERRIDE = '[stand]\ntimeout = "90s"\n'

BUILTIN_BASH_TIMEOUT = 120  # bash.toml ships timeout = "2m"


def _merge_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (user_dir := home / ".config" / "airlock" / "stands").mkdir(parents=True)
    (user_dir / "bash.toml").write_text(USER_OVERRIDE, encoding="utf-8")
    project = tmp_path / "proj"
    (proj_dir := project / ".airlock" / "stands").mkdir(parents=True)
    (proj_dir / "bash.toml").write_text(PROJECT_OVERRIDE, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    return user_dir, proj_dir


def test_merge_project_overrides_user_and_builtin(tmp_path, monkeypatch):
    _merge_env(tmp_path, monkeypatch)

    profile = resolve_profile("bash", project_root=tmp_path / "proj")

    # Scalar fields replace; everything the project layer omits survives.
    assert profile.timeout_seconds == 90
    assert profile.keep_artifacts == "always"  # from the user layer
    assert profile.test_command == ("bash", "-c", "echo ok")  # built-in


def test_merge_user_overrides_builtin_when_no_project_layer(tmp_path, monkeypatch):
    _merge_env(tmp_path, monkeypatch)

    profile = resolve_profile("bash", project_root=tmp_path / "absent")

    assert profile.timeout_seconds == 300
    assert profile.keep_artifacts == "always"


def test_merge_without_layers_is_builtin(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    (tmp_path / "empty-home").mkdir()
    monkeypatch.chdir(tmp_path)  # no project root either

    profile = resolve_profile("bash")

    assert profile.timeout_seconds == BUILTIN_BASH_TIMEOUT
    assert profile.keep_artifacts == "on-failure"


def test_merge_typo_in_any_layer_is_rejected(tmp_path, monkeypatch):
    _merge_env(tmp_path, monkeypatch)
    user_dir = tmp_path / "home" / ".config" / "airlock" / "stands"
    (user_dir / "bash.toml").write_text(
        '[stand]\ntimeout = "5m"\nkeep_artifacts = "always"\nparallel = true\n',
        encoding="utf-8",
    )

    with pytest.raises(ProfileError, match="unknown key stand.parallel"):
        resolve_profile("bash", project_root=tmp_path / "proj")


def test_available_names_includes_user_and_project(tmp_path, monkeypatch):
    _merge_env(tmp_path, monkeypatch)
    (tmp_path / "home" / ".config" / "airlock" / "stands" / "mine.toml").write_text(
        MINIMAL, encoding="utf-8"
    )
    (tmp_path / "proj" / ".airlock" / "stands" / "shared.toml").write_text(
        MINIMAL, encoding="utf-8"
    )

    names = available_profile_names(
        home=tmp_path / "home", project_root=tmp_path / "proj"
    )

    assert {"bash", "mine", "shared"} <= set(names)


def test_include_git_default_and_validation(tmp_path):
    minimal = load_profile_file(_write_profile(tmp_path, MINIMAL))
    assert minimal.source_include_git is False

    enabled = load_profile_file(
        _write_profile(
            tmp_path,
            '[stand]\nbackend = "local"\n\n[source]\ninclude_git = true\n\n[test]\ncommand = ["true"]\n',
            name="with_git.toml",
        )
    )
    assert enabled.source_include_git is True

    bad = _write_profile(
        tmp_path,
        '[stand]\nbackend = "local"\n\n[source]\ninclude_git = "yes"\n\n[test]\ncommand = ["true"]\n',
        name="bad_git.toml",
    )
    with pytest.raises(ProfileError, match="source.include_git must be a boolean"):
        load_profile_file(bad)


def test_include_git_merges_across_layers(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (user_dir := home / ".config" / "airlock" / "stands").mkdir(parents=True)
    (user_dir / "bash.toml").write_text(
        "[source]\ninclude_git = true\n", encoding="utf-8"
    )
    project = tmp_path / "proj"
    (proj_dir := project / ".airlock" / "stands").mkdir(parents=True)
    (proj_dir / "bash.toml").write_text(
        "[source]\ninclude_git = false\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))

    assert resolve_profile("bash", project_root=tmp_path / "absent").source_include_git is True
    assert resolve_profile("bash", project_root=project).source_include_git is False


def test_unknown_name_error_lists_project_names(tmp_path, monkeypatch):
    _merge_env(tmp_path, monkeypatch)

    with pytest.raises(ProfileError, match="bash"):
        resolve_profile("nope", project_root=tmp_path / "proj")

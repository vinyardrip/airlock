"""Tests for the DDEV backend (Phase 3) with stubbed `dpx`/`ddev` executables.

The stubs record every invocation to a log file and emulate just enough of
DDEV (config/start/describe/wp/delete) to exercise the backend's sequence,
name derivation, URL handling and teardown paths — no Docker involved.
The real acceptance run (WordPress installs, HTTP reachable) is done
manually against the real dpx/ddev.
"""

import os
import stat
from pathlib import Path

import pytest

import airlock.stands.lifecycle as lifecycle
from airlock.stands.backends import get_backend
from airlock.stands.backends.ddev import DdevBackend, project_name_for
from airlock.stands.lifecycle import create_stand, destroy_stand
from airlock.stands.models import BackendError, StandProfile, StandState
from airlock.stands.registry import read_record
from airlock.stands.runner import build_env


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AIRLOCK_STAND_ROOT", str(tmp_path / "stands"))
    monkeypatch.setenv("AIRLOCK_STAND_MIN_FREE_GB", "0")
    return home


@pytest.fixture
def stub_log(tmp_path, monkeypatch):
    """Stub dpx/ddev on PATH; return the path of the invocation log."""
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()

    ddev_stub = """\
#!/usr/bin/env bash
echo "ddev $*" >> "$DDEV_STUB_LOG"
prev=""
for a in "$@"; do
  [[ "$prev" == "--project-name" ]] && name="$a"
  prev="$a"
done
case "$1" in
  config)
    if [[ -n "$DDEV_STUB_FAIL_CONFIG" ]]; then
      echo "ddev config exploded" >&2
      exit 1
    fi
    mkdir -p .ddev
    printf 'name: %s\\n' "$name" > .ddev/config.yaml
    ;;
  start)
    touch .ddev/started
    echo "env DDEV_NONINTERACTIVE=$DDEV_NONINTERACTIVE" >> "$DDEV_STUB_LOG"
    ;;
  describe)
    name=$(sed -n 's/^name: //p' .ddev/config.yaml)
    if [[ -n "$DDEV_STUB_DESCRIBE_GARBAGE" ]]; then
      echo "not json at all"
      exit 0
    fi
    printf '{"raw":{"name":"%s","primary_url":"https://%s.ddev.site","status":"running"}}\\n' "$name" "$name"
    ;;
  exec)
    if [[ -n "$DDEV_STUB_EXEC_FAIL" ]]; then
      echo "container cannot write to the workdir" >&2
      exit 1
    fi
    ;;
  wp)
    echo "HOME=$HOME" >> "$DDEV_STUB_LOG"
    if [[ "$2" == "db" && "$3" == "export" ]]; then
      printf 'SQL DUMP\\n' > "$4"
    fi
    ;;
  delete)
    if [[ -n "$DDEV_STUB_DELETE_NOTFOUND" ]]; then
      echo "Could not find project $name"
      exit 1
    fi
    if [[ -n "$DDEV_STUB_DELETE_FAIL" ]]; then
      echo "$DDEV_STUB_DELETE_FAIL"
      exit 1
    fi
    rm -rf .ddev
    ;;
esac
exit 0
"""

    dpx_stub = """\
#!/usr/bin/env bash
echo "dpx $*" >> "$DDEV_STUB_LOG"
if [[ "$1" == "ddev" ]]; then
  shift
  args=()
  for a in "$@"; do
    [[ "$a" == "--here" ]] || args+=("$a")
  done
  exec ddev "${args[@]}"
fi
echo "unexpected dpx invocation: $*" >&2
exit 97
"""

    docker_stub = """\
#!/usr/bin/env bash
echo "docker $*" >> "$DDEV_STUB_LOG"
case "$1" in
  ps) echo "container-abc123" ;;
  volume)
    if [[ "$2" == "ls" ]]; then
      echo "volume-def456"
    fi
    ;;
esac
exit 0
"""

    for name, body in (("ddev", ddev_stub), ("dpx", dpx_stub), ("docker", docker_stub)):
        path = stub_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    log = tmp_path / "calls.log"
    monkeypatch.setenv("PATH", f"{stub_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("DDEV_STUB_LOG", str(log))
    return log


def _ddev_profile(tmp_path=None, **kwargs):
    defaults = dict(
        name="wp",
        backend="ddev",
        timeout_seconds=120,
        keep_artifacts="on-failure",
        source_path=None,
        source_exclude=(),
        seed_command=None,
        test_command=("wp", "core", "is-installed"),
    )
    defaults.update(kwargs)
    return StandProfile(**defaults)


def _calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines()


# --- prepare -----------------------------------------------------------------------

def test_project_name_derivation_replaces_underscores():
    assert project_name_for("wp-20261202_053700-ab12") == "wp-20261202-053700-ab12"
    assert project_name_for("plain") == "plain"


def test_prepare_runs_wordpress_sequence_and_sets_url(stub_log):
    instance = create_stand(_ddev_profile(), stand_id="wp-20261202_053700-ab12")

    assert instance.state is StandState.READY
    # URL comes from the stub's describe -j (raw.primary_url).
    assert instance.url == "https://wp-20261202-053700-ab12.ddev.site"

    calls = "\n".join(_calls(stub_log))
    # The raw-id underscore must not reach DDEV.
    assert "config --project-name wp-20261202-053700-ab12" in calls
    assert "_" not in "config --project-name wp-20261202-053700-ab12"
    assert "--docroot" in calls
    # No --project-tld: stand hostnames must resolve via *.ddev.site wildcard
    # DNS, never via a per-stand /etc/hosts entry (sudo).
    assert "--project-tld" not in calls
    # Backend ops are non-interactive: no sudo prompts without a TTY.
    assert "env DDEV_NONINTERACTIVE=true" in calls
    # Everything after config goes through the dpx wrapper with --here.
    assert "dpx ddev start --here" in calls
    assert "dpx ddev wp core download --here" in calls
    # DDEV generates wp-config.php itself; `wp config create` must not run.
    assert "wp config create" not in calls
    assert (
        "dpx ddev wp core install --url=https://wp-20261202-053700-ab12.ddev.site "
        "--title=airlock-stand --admin_user=admin --admin_password=admin "
        "--admin_email=admin@example.com --skip-email --here"
    ) in calls
    # start actually ran (stub marker inside the DDEV project).
    assert (Path(instance.workdir) / ".ddev" / "started").is_file()

    wp_shim = Path(instance.workdir) / "bin" / "wp"
    assert wp_shim.is_file()
    assert os.access(wp_shim, os.X_OK)
    wp_shim_text = wp_shim.read_text(encoding="utf-8")
    assert 'dpx ddev wp "$@" --here' in wp_shim_text
    assert f"HOME='{Path.home()}'" in wp_shim_text

    ddev_shim = Path(instance.workdir) / "bin" / "ddev"
    assert ddev_shim.is_file()
    assert os.access(ddev_shim, os.X_OK)
    assert 'dpx ddev "$@" --here' in ddev_shim.read_text(encoding="utf-8")

    record = read_record(instance.id)
    assert record.state is StandState.READY
    destroy_stand(instance.id)


def test_prepare_passes_php_version_to_ddev_config(stub_log):
    instance = create_stand(_ddev_profile(ddev_php="8.5"), stand_id="wp-php85")
    try:
        calls = "\n".join(_calls(stub_log))
        assert "config --project-name wp-php85 --project-type wordpress" in calls
        assert "--php-version 8.5" in calls
    finally:
        destroy_stand(instance.id)


def test_prepare_omits_php_version_without_override(stub_log):
    instance = create_stand(_ddev_profile(), stand_id="wp-phpdefault")
    try:
        assert "--php-version" not in "\n".join(_calls(stub_log))
    finally:
        destroy_stand(instance.id)


def test_shell_enters_ddev_ssh_with_full_env(tmp_path, monkeypatch):
    import airlock.stands.backends.ddev as ddev_mod
    from airlock.stands.models import StandInstance, StandState

    calls = []

    def fake_run(cmd, *, cwd, env=None):
        calls.append((cmd, cwd, env))
        return 0

    monkeypatch.setattr(ddev_mod, "run_interactive", fake_run)
    workdir = tmp_path / "wp-shell"
    workdir.mkdir()
    instance = StandInstance(
        id="wp-shell", profile="wp", backend="ddev", state=StandState.READY,
        created_at="t", updated_at="t", workdir=str(workdir),
    )

    assert DdevBackend(_ddev_profile(), workdir).shell(instance) == 0

    cmd, cwd, env = calls[0]
    assert cmd == ["dpx", "ddev", "ssh", "--here"]
    assert cwd == workdir
    assert env["DDEV_NONINTERACTIVE"] == "true"
    assert "HOME" in env  # DDEV needs the real ~/.ddev, not the stand HOME


def test_run_interactive_passes_exit_code_and_reports_missing_shell(tmp_path):
    from airlock.stands.backends.base import run_interactive

    assert run_interactive(["bash", "-c", "exit 7"], cwd=tmp_path) == 7
    with pytest.raises(BackendError, match="cannot start interactive shell"):
        run_interactive(["/definitely/missing-shell"], cwd=tmp_path)


def test_unwritable_workdir_fails_before_wordpress_download(stub_log, monkeypatch):
    monkeypatch.setenv("DDEV_STUB_EXEC_FAIL", "1")

    with pytest.raises(BackendError, match="cannot write to the stand workdir"):
        create_stand(_ddev_profile(), stand_id="wp-readonly")

    calls = "\n".join(_calls(stub_log))
    assert "dpx ddev exec sh -c test -w . --here" in calls
    assert "wp core download" not in calls
    assert read_record("wp-readonly").state is StandState.FAILED


def test_destroy_deletes_ddev_project(stub_log):
    instance = create_stand(_ddev_profile(), stand_id="wp-destroy")

    destroy_stand(instance.id)

    calls = _calls(stub_log)
    assert "dpx ddev delete -Oy --here" in calls
    assert not Path(instance.workdir).exists()
    assert read_record(instance.id).state is StandState.DESTROYED


def test_wp_shim_resolves_for_test_command_and_pins_real_home(stub_log):
    # The stub log variable must survive the env allowlist: pass it through.
    profile = _ddev_profile(env_passthrough=("DDEV_STUB_LOG",))
    code, instance, cleanup_failed = lifecycle.test_profile(profile)

    assert (code, cleanup_failed) == (0, False)
    # The test command found `wp` through the workdir/bin PATH prepend and
    # the shim ran dpx with the invocation HOME (not the stand-local one).
    assert "dpx ddev wp core is-installed --here" in _calls(stub_log)
    home_lines = [c for c in _calls(stub_log) if c.startswith("HOME=")]
    assert home_lines and all(
        line == f"HOME={Path.home()}" for line in home_lines
    )
    assert read_record(instance.id).state is StandState.DESTROYED


def test_missing_workdir_delete_falls_back_to_project_name(stub_log, monkeypatch):
    instance = create_stand(_ddev_profile(), stand_id="wp-gone")
    import shutil
    shutil.rmtree(instance.workdir)
    monkeypatch.setenv("DDEV_STUB_DELETE_NOTFOUND", "1")

    # Project never registered: "could not find project" counts as clean.
    destroy_stand(instance.id)
    assert read_record(instance.id).state is StandState.DESTROYED
    assert "ddev delete -Oy wp-gone" in _calls(stub_log)


def test_missing_workdir_delete_by_name(stub_log):
    instance = create_stand(_ddev_profile(), stand_id="wp-orphan")
    import shutil
    shutil.rmtree(instance.workdir)

    destroy_stand(instance.id)
    assert "ddev delete -Oy wp-orphan" in _calls(stub_log)
    assert read_record(instance.id).state is StandState.DESTROYED


def test_delete_failure_marks_orphan(stub_log, monkeypatch):
    instance = create_stand(_ddev_profile(), stand_id="wp-stuck")
    monkeypatch.setenv("DDEV_STUB_DELETE_FAIL", "docker daemon exploded")

    with pytest.raises(BackendError, match="delete failed"):
        destroy_stand(instance.id)
    record = read_record(instance.id)
    assert record.state is StandState.ORPHAN
    assert "docker daemon exploded" in record.last_error


def test_force_down_removes_stuck_ddev_containers(stub_log, monkeypatch):
    instance = create_stand(_ddev_profile(), stand_id="wp-force")
    monkeypatch.setenv("DDEV_STUB_DELETE_FAIL", "docker daemon hung")

    destroy_stand(instance.id, force=True)

    assert read_record(instance.id).state is StandState.DESTROYED
    assert not Path(instance.workdir).exists()
    calls = "\n".join(_calls(stub_log))
    assert "docker ps -aq --filter label=com.ddev.site-name=wp-force" in calls
    assert "docker rm -f container-abc123" in calls
    assert "docker volume ls -q --filter label=com.ddev.site-name=wp-force" in calls
    assert "docker volume rm volume-def456" in calls


def test_config_failure_marks_failed_and_cleans_up(stub_log, monkeypatch):
    monkeypatch.setenv("DDEV_STUB_FAIL_CONFIG", "1")

    with pytest.raises(BackendError, match="ddev-config failed"):
        create_stand(_ddev_profile(), stand_id="wp-broken")

    records = list((Path(os.environ["HOME"]) / ".local/share/airlock/stands").iterdir())
    record = read_record(records[0].name)
    assert record.state is StandState.FAILED
    assert "ddev config exploded" in record.last_error
    work_root = Path(os.environ["AIRLOCK_STAND_ROOT"])
    assert list(work_root.iterdir()) == []


def test_describe_garbage_falls_back_to_derived_url(stub_log, monkeypatch):
    monkeypatch.setenv("DDEV_STUB_DESCRIBE_GARBAGE", "1")

    instance = create_stand(_ddev_profile(), stand_id="wp-fallback")

    assert instance.url == "https://wp-fallback.ddev.site"
    destroy_stand(instance.id)


def test_dump_database_exports_into_workdir_then_target(stub_log, tmp_path):
    instance = create_stand(_ddev_profile(), stand_id="wp-dump")
    backend = get_backend("ddev", _ddev_profile(), Path(instance.workdir))
    target = tmp_path / "failure-db.sql"

    backend.dump_database(target)

    assert target.read_text(encoding="utf-8") == "SQL DUMP\n"
    assert not (Path(instance.workdir) / "logs" / "airlock-db-dump.sql").exists()
    assert "dpx ddev wp db export logs/airlock-db-dump.sql --here" in _calls(stub_log)
    destroy_stand(instance.id)


# --- env plumbing --------------------------------------------------------------------


def test_build_env_prepends_workdir_bin(tmp_path):
    from airlock.stands.models import StandInstance, StandState

    workdir = tmp_path / "stand"
    (workdir / "bin").mkdir(parents=True)
    instance = StandInstance(
        id="wp-1", profile="wp", backend="ddev", state=StandState.READY,
        created_at="t", updated_at="t", workdir=str(workdir),
    )
    env = build_env(_ddev_profile(), instance, workdir)
    assert env["PATH"].split(os.pathsep)[0] == str(workdir / "bin")

    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    instance2 = StandInstance(
        id="wp-2", profile="wp", backend="local", state=StandState.READY,
        created_at="t", updated_at="t", workdir=str(plain_dir),
    )
    env2 = build_env(_ddev_profile(), instance2, plain_dir)
    assert not env2["PATH"].startswith(str(plain_dir))


# --- profile wiring --------------------------------------------------------------------


def test_wordpress_builtin_profile():
    from airlock.stands.profiles import resolve_profile

    profile = resolve_profile("wordpress")
    assert profile.backend == "ddev"
    assert profile.test_command == ("wp", "core", "is-installed")
    assert profile.timeout_seconds == 900
    assert profile.dump_db == "on-failure"


def test_user_profile_can_override_wordpress(stub_log, monkeypatch):
    user_dir = Path.home() / ".config" / "airlock" / "stands"
    user_dir.mkdir(parents=True)
    (user_dir / "wordpress.toml").write_text(
        '[stand]\nbackend = "ddev"\ntimeout = "20m"\n\n'
        '[test]\ncommand = ["wp", "core", "version"]\n',
        encoding="utf-8",
    )

    from airlock.stands.profiles import resolve_profile

    profile = resolve_profile("wordpress")
    assert profile.timeout_seconds == 1200
    assert profile.test_command == ("wp", "core", "version")
    assert profile.backend == "ddev"


def test_shim_is_regular_file_with_exec_bit(stub_log):
    instance = create_stand(_ddev_profile(), stand_id="wp-shim")
    for name in ("wp", "ddev"):
        shim = Path(instance.workdir) / "bin" / name
        mode = shim.stat().st_mode
        assert mode & stat.S_IXUSR
    destroy_stand(instance.id)


@pytest.mark.parametrize(
    ("project_type", "expected_ddev_type", "docroot"),
    [
        ("laravel", "laravel", "public"),
        ("joomla", "joomla", ""),
        ("drupal11", "drupal11", "web"),
        ("typo3", "typo3", "public"),
        ("opencart", "php", ""),
        ("ocstore", "php", ""),
    ],
)
def test_prepare_non_wordpress_project_types(
    stub_log, tmp_path, project_type, expected_ddev_type, docroot
):
    src = tmp_path / f"src-{project_type}"
    src.mkdir()
    (src / "marker.php").write_text("<?php\n", encoding="utf-8")
    profile = _ddev_profile(
        name=f"php-{project_type}",
        source_path=src,
        ddev_project_type=project_type,
        ddev_docroot=docroot,
        test_command=("ddev", "exec", "php", "-v"),
    )
    instance = create_stand(profile, stand_id=f"nonwp-{project_type}")
    try:
        calls = "\n".join(_calls(stub_log))
        assert f"--project-type {expected_ddev_type} --docroot {docroot}" in calls
        assert "wp core download" not in calls
        assert "wp core install" not in calls
        workdir = Path(instance.workdir)
        assert (workdir / "marker.php").is_file()
        if docroot:
            assert (workdir / docroot).is_dir()
        assert (workdir / "bin" / "ddev").is_file()
        assert not (workdir / "bin" / "wp").exists()
    finally:
        destroy_stand(instance.id)


def test_dump_database_non_wordpress_uses_ddev_export_db(stub_log, tmp_path):
    # Extend the ddev stub to handle export-db --compression=none --file <path>
    ddev_stub = Path(os.environ["PATH"].split(os.pathsep)[0]) / "ddev"
    text = ddev_stub.read_text(encoding="utf-8")
    text = text.replace(
        "  wp)\n",
        "  export-db)\n"
        "    prev=\"\"\n"
        "    for a in \"$@\"; do\n"
        "      [[ \"$prev\" == \"--file\" ]] && out_file=\"$a\"\n"
        "      prev=\"$a\"\n"
        "    done\n"
        "    printf 'NON-WP SQL DUMP\\n' > \"$out_file\"\n"
        "    ;;\n"
        "  wp)\n",
    )
    ddev_stub.write_text(text, encoding="utf-8")

    profile = _ddev_profile(
        name="php-laravel",
        ddev_project_type="laravel",
        ddev_docroot="public",
        test_command=("ddev", "exec", "php", "-v"),
    )
    instance = create_stand(profile, stand_id="lara-dump")
    try:
        backend = get_backend("ddev", profile, Path(instance.workdir))
        target = tmp_path / "lara-db.sql"
        backend.dump_database(target)
        assert target.read_text(encoding="utf-8") == "NON-WP SQL DUMP\n"
        assert "dpx ddev export-db --compression=none --file logs/airlock-db-dump.sql --here" in _calls(stub_log)
    finally:
        destroy_stand(instance.id)

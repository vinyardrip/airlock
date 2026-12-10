"""Tests for fixtures (Phase 4): manifest roundtrip, checksum verification,
safe extraction, mu-plugins deployment, import ordering and the build flow —
all against stubbed `dpx`/`ddev` executables (no Docker)."""

import dataclasses
import gzip
import io
import os
import subprocess
import sys
import tarfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

import airlock.cli as cli
from airlock.stands.backends.ddev import project_name_for
from airlock.stands.fixtures import (
    Manifest,
    build_fixture,
    default_fixture_paths,
    fixture_dir,
    read_manifest,
    safe_extract_tar,
    sha256_file,
    verify_manifest,
    write_manifest,
)
from airlock.stands.lifecycle import create_stand, destroy_stand
from airlock.stands.models import BackendError, FixtureSpec, ProfileError, StandProfile, StandState
from airlock.stands.registry import read_record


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
    """Stub dpx/ddev on PATH, extended with the WP subcommands fixtures use."""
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
    mkdir -p .ddev
    printf 'name: %s\\n' "$name" > .ddev/config.yaml
    ;;
  start)
    touch .ddev/started
    ;;
  describe)
    name=$(sed -n 's/^name: //p' .ddev/config.yaml)
    printf '{"raw":{"name":"%s","primary_url":"https://%s.ddev.site","status":"running"}}\\n' "$name" "$name"
    ;;
  wp)
    echo "HOME=$HOME" >> "$DDEV_STUB_LOG"
    shift
    case "$1:$2" in
      db:export) printf -- '-- synthetic dump\\n' > "$3" ;;
      db:import)
        if [[ -f "$3" ]]; then
          echo "db import ok: $3" >> "$DDEV_STUB_LOG"
        else
          echo "dump missing: $3" >&2
          exit 1
        fi
        ;;
      db:query|db:--skip-column-names)
        printf -- '--- Pre-flight Checks ---\n✔ All checks passed (1s)\n'
        echo "11.8.2-MariaDB-ubu2404-log" ;;
      core:version)
        printf -- '--- Pre-flight Checks ---\n✔ All checks passed (0s)\n'
        echo "6.9.0" ;;
      core:download) mkdir -p wp-content/uploads && : > wp-content/uploads/stale.txt ;;
      eval:*)
        printf -- '--- Pre-flight Checks ---\n✔ All checks passed (0s)\n'
        echo "8.4.5" ;;
    esac
    ;;
  delete)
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

    for name, body in (("ddev", ddev_stub), ("dpx", dpx_stub)):
        path = stub_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    log = tmp_path / "calls.log"
    monkeypatch.setenv("PATH", f"{stub_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("DDEV_STUB_LOG", str(log))
    return log


def _ddev_profile(**kwargs):
    defaults = dict(
        name="wpf",
        backend="ddev",
        timeout_seconds=120,
        keep_artifacts="on-failure",
        source_path=None,
        source_exclude=(),
        seed_command=None,
        test_command=("true",),
        env_passthrough=("DDEV_STUB_LOG",),
    )
    defaults.update(kwargs)
    return StandProfile(**defaults)


def _plugin_repo(root: Path, name: str) -> tuple[Path, str]:
    """A plugin checkout the way the user's repos look: root loader + payload."""
    repo = root / name
    repo.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / f"{name}-loader.php").write_text("<?php // loader\n", encoding="utf-8")
    payload = repo / name
    payload.mkdir()
    (payload / "main.php").write_text("<?php // payload\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True, env=env)
    sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return repo, sha


def _calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines()


# --- manifest ------------------------------------------------------------------------


def test_manifest_write_read_roundtrip(tmp_path):
    manifest = Manifest(
        profile="wpf", built_at="2026-12-02T12:00:00+00:00", source_url="https://x.ddev.site",
        versions={"wordpress": "6.9.0", "php": "8.4.5", "database": "11.8-MariaDB"},
        files={"db": {"file": "db.sql.gz", "sha256": "a" * 64},
               "uploads": {"file": "uploads.tar.gz", "sha256": "b" * 64}},
        plugins={"cfs_next": "428430c", "block-composer": "5083c46"},
    )
    path = tmp_path / "manifest.toml"
    write_manifest(path, manifest)
    assert read_manifest(path) == manifest


def _fixture_files(base: Path) -> tuple[Path, Path, Path]:
    base.mkdir(parents=True, exist_ok=True)
    db = base / "db.sql.gz"
    with gzip.open(db, "wb") as fh:
        fh.write(b"dump")
    archives = []
    for name in ("uploads.tar.gz", "plugins.tar.gz"):
        archive = base / name
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo(f"{name.split('.')[0]}/keep.txt")
            payload = b"data"
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        archives.append(archive)
    return db, archives[0], archives[1]


def test_verify_manifest_checks_files_and_checksums(tmp_path):
    base = tmp_path / "fx"
    db, uploads, plugins = _fixture_files(base)
    manifest = Manifest(
        profile="wpf", built_at="t", source_url=None, versions={},
        files={"db": {"file": db.name, "sha256": sha256_file(db)},
               "uploads": {"file": uploads.name, "sha256": sha256_file(uploads)},
               "plugins": {"file": plugins.name, "sha256": sha256_file(plugins)}},
        plugins={},
    )
    verify_manifest(manifest, base, profile_name="wpf")  # ok

    bad = dataclasses.replace(manifest, files={
        "db": {"file": "db.sql.gz", "sha256": "0" * 64},
        "uploads": manifest.files["uploads"],
        "plugins": manifest.files["plugins"],
    })
    with pytest.raises(ProfileError, match="checksum mismatch.*airlock stand fixture build wpf"):
        verify_manifest(bad, base, profile_name="wpf")

    absent = dataclasses.replace(manifest, files={
        "db": {"file": "nope.sql.gz", "sha256": sha256_file(db)},
        "uploads": manifest.files["uploads"],
        "plugins": manifest.files["plugins"],
    })
    with pytest.raises(ProfileError, match="fixture file missing"):
        verify_manifest(absent, base, profile_name="wpf")

    no_plugins = dataclasses.replace(manifest, files={
        "db": manifest.files["db"],
        "uploads": manifest.files["uploads"],
    })
    with pytest.raises(ProfileError, match=r"no \[files\.plugins\] entry"):
        verify_manifest(no_plugins, base, profile_name="wpf")


def test_format1_manifest_still_verifies_without_plugins(tmp_path):
    base = tmp_path / "fx"
    db, uploads, _plugins = _fixture_files(base)
    manifest = Manifest(
        profile="old", built_at="t", source_url=None, versions={},
        files={"db": {"file": db.name, "sha256": sha256_file(db)},
               "uploads": {"file": uploads.name, "sha256": sha256_file(uploads)}},
        plugins={}, format=1,
    )
    verify_manifest(manifest, base, profile_name="old")  # ok, plugins not required


# --- safe extraction -------------------------------------------------------------------


def _tar_with_members(path: Path, members: list[tarfile.TarInfo], payloads: dict[str, bytes]):
    with tarfile.open(path, "w:gz") as tar:
        for info in members:
            tar.addfile(info, io.BytesIO(payloads.get(info.name, b"")))


def test_safe_extract_tar_happy_path(tmp_path):
    archive = tmp_path / "uploads.tar.gz"
    dest = tmp_path / "wp-content"
    dest.mkdir()
    info = tarfile.TarInfo("uploads/2026/1/keep.txt")
    info.size = 5
    _tar_with_members(archive, [info], {"uploads/2026/1/keep.txt": b"hello"})
    safe_extract_tar(archive, dest)
    assert (dest / "uploads/2026/1/keep.txt").read_bytes() == b"hello"


@pytest.mark.parametrize("members", [
    lambda: [tarfile.TarInfo("../evil.txt")],
    lambda: [tarfile.TarInfo("/absolute.txt")],
    lambda: [_symlink("../outside")],
    lambda: [_symlink("/etc/passwd")],
])
def test_safe_extract_tar_rejects_escapes(tmp_path, members):
    archive = tmp_path / "evil.tar.gz"
    dest = tmp_path / "dest"
    dest.mkdir()
    _tar_with_members(archive, members(), {})
    with pytest.raises(BackendError):
        safe_extract_tar(archive, dest)


def _symlink(linkname: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo("link")
    info.type = tarfile.SYMTYPE
    info.linkname = linkname
    return info


# --- profile schema -----------------------------------------------------------------------


def test_profile_fixture_defaults_point_at_fixture_dir():
    from airlock.stands.profiles import load_profile_file
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "wpf.toml"
        path.write_text(
            '[stand]\nbackend = "ddev"\n\n[fixture]\n\n[test]\ncommand = ["true"]\n',
            encoding="utf-8",
        )
        profile = load_profile_file(path)
    db, uploads, manifest, plugins = default_fixture_paths("wpf")
    assert profile.fixture == FixtureSpec(
        db=db, uploads=uploads, manifest=manifest, plugins=plugins
    )


def test_profile_fixture_explicit_paths_resolve_against_cwd(tmp_path, monkeypatch):
    from airlock.stands.profiles import load_profile_file

    monkeypatch.chdir(tmp_path)
    path = tmp_path / "wpf.toml"
    path.write_text(
        '[stand]\nbackend = "ddev"\n\n[fixture]\n'
        'db = "fixtures/db.sql.gz"\nuploads = "fixtures/uploads.tar.gz"\n'
        'plugins = "fixtures/plugins.tar.gz"\n'
        'manifest = "fixtures/manifest.toml"\n\n[test]\ncommand = ["true"]\n',
        encoding="utf-8",
    )
    profile = load_profile_file(path)
    assert profile.fixture.db == (tmp_path / "fixtures/db.sql.gz").resolve()
    assert profile.fixture.uploads == (tmp_path / "fixtures/uploads.tar.gz").resolve()
    assert profile.fixture.plugins == (tmp_path / "fixtures/plugins.tar.gz").resolve()
    assert profile.fixture.manifest == (tmp_path / "fixtures/manifest.toml").resolve()


# --- mu-plugins deployment -------------------------------------------------------------------


def test_prepare_deploys_mu_plugins(stub_log, tmp_path):
    repo_a, _sha_a = _plugin_repo(tmp_path / "repos", "alpha")
    repo_b, _sha_b = _plugin_repo(tmp_path / "repos", "beta")
    # A root file that is neither the payload nor a loader (like cfs_next's
    # root cfs.php, which the loader requires from the deployed payload).
    (repo_a / "cfs.php").write_text("<?php // legacy entry\n", encoding="utf-8")
    profile = _ddev_profile(source_plugins=(repo_a, repo_b))

    instance = create_stand(profile, stand_id="wpf-plugins")
    try:
        mu = Path(instance.workdir) / "wp-content" / "mu-plugins"
        # The inner payload dir is the deployed codebase: mu-plugins/<name>/
        # holds it directly, exactly where each loader's __DIR__ expects it.
        assert (mu / "alpha" / "main.php").is_file()
        assert (mu / "beta" / "main.php").is_file()
        # Root-level loaders land directly in mu-plugins/ ...
        assert (mu / "alpha-loader.php").is_file()
        assert (mu / "beta-loader.php").is_file()
        # ...but non-loader repo-root files are not deployed at all.
        assert not (mu / "cfs.php").exists()
        assert not (mu / "alpha" / "cfs.php").exists()
        # .git never leaves the checkout.
        assert not (mu / "alpha" / ".git").exists()
        assert read_record(instance.id).state is StandState.READY
    finally:
        destroy_stand(instance.id)


def test_prepare_deploys_repo_root_payload_when_no_subdir(stub_log, tmp_path):
    # cfs_next layout: no inner <name>/ dir — the repo root IS the payload.
    repo, _sha = _plugin_repo(tmp_path / "repos", "gamma")
    (repo / "gamma" / "cfs.php").write_text("<?php // main file\n", encoding="utf-8")
    profile = _ddev_profile(source_plugins=(repo,))

    instance = create_stand(profile, stand_id="wpf-rootpayload")
    try:
        mu = Path(instance.workdir) / "wp-content" / "mu-plugins"
        assert (mu / "gamma" / "cfs.php").is_file()  # payload content at the top
        assert (mu / "gamma-loader.php").is_file()
        assert read_record(instance.id).state is StandState.READY
    finally:
        destroy_stand(instance.id)


def test_prepare_fails_cleanly_on_missing_plugin_dir(stub_log, tmp_path):
    profile = _ddev_profile(source_plugins=(tmp_path / "repos" / "absent",))
    with pytest.raises(BackendError, match="absent"):
        create_stand(profile, stand_id="wpf-missing")
    record = read_record("wpf-missing")
    assert record.state is StandState.FAILED
    assert not Path(record.workdir).exists()


# --- import flow ---------------------------------------------------------------------------


def _write_built_fixture(base: Path, profile_name: str, source_url: str) -> Manifest:
    base.mkdir(parents=True)
    db = base / "db.sql.gz"
    with gzip.open(db, "wb") as fh:
        fh.write(b"-- imported dump")
    uploads = base / "uploads.tar.gz"
    with tarfile.open(uploads, "w:gz") as tar:
        info = tarfile.TarInfo("uploads/2026/12/from-fixture.txt")
        info.size = 6
        tar.addfile(info, io.BytesIO(b"bucket"))
    plugins = base / "plugins.tar.gz"
    with tarfile.open(plugins, "w:gz") as tar:
        info = tarfile.TarInfo("plugins/woocommerce/woocommerce.php")
        payload = b"<?php // WooCommerce"
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    manifest = Manifest(
        profile=profile_name, built_at="t", source_url=source_url,
        versions={"wordpress": "6.9.0"},
        files={"db": {"file": "db.sql.gz", "sha256": sha256_file(db)},
               "uploads": {"file": "uploads.tar.gz", "sha256": sha256_file(uploads)},
               "plugins": {"file": "plugins.tar.gz", "sha256": sha256_file(plugins)}},
        plugins={},
    )
    write_manifest(base / "manifest.toml", manifest)
    return manifest


def test_import_fixture_replaces_data_and_skips_seed(stub_log, tmp_path):
    base = fixture_dir("wpimp")
    _write_built_fixture(base, "wpimp", source_url="https://build-stand.ddev.site")
    db, uploads, manifest, plugins = default_fixture_paths("wpimp")
    profile = _ddev_profile(
        name="wpimp",
        seed_command=("wp", "post", "create", "--post_title=should-not-run"),
        fixture=FixtureSpec(db=db, uploads=uploads, manifest=manifest, plugins=plugins),
    )

    instance = create_stand(profile, stand_id="wpimp-import")
    try:
        calls = "\n".join(_calls(stub_log))
        assert "wp db import fixture-import.sql" in calls
        assert "post create" not in calls  # seed is baked into the fixture
        # uploads replaced: stale download gone, fixture content present
        wc = Path(instance.workdir) / "wp-content" / "uploads"
        assert (wc / "2026/12/from-fixture.txt").read_bytes() == b"bucket"
        assert not (wc / "stale.txt").exists()
        # regular plugins come from the fixture, not from a fresh install
        plugin = (
            Path(instance.workdir)
            / "wp-content" / "plugins" / "woocommerce" / "woocommerce.php"
        )
        assert plugin.read_bytes() == b"<?php // WooCommerce"
        # build-time URL rewritten to this stand's URL
        assert f"search-replace https://build-stand.ddev.site {instance.url}" in calls
        assert read_record(instance.id).state is StandState.READY
    finally:
        destroy_stand(instance.id)


def test_import_rejects_checksum_mismatch(stub_log):
    base = fixture_dir("wpbad")
    _write_built_fixture(base, "wpbad", source_url=None)
    # Corrupt the database after the manifest pinned its checksum.
    with gzip.open(base / "db.sql.gz", "wb") as fh:
        fh.write(b"tampered")
    db, uploads, manifest, plugins = default_fixture_paths("wpbad")
    profile = _ddev_profile(
        name="wpbad",
        fixture=FixtureSpec(db=db, uploads=uploads, manifest=manifest, plugins=plugins),
    )

    with pytest.raises(ProfileError, match="checksum mismatch"):
        create_stand(profile, stand_id="wpbad-import")
    record = read_record("wpbad-import")
    assert record.state is StandState.FAILED
    assert not Path(record.workdir).exists()


def test_missing_manifest_is_a_fail_fast_profile_error(stub_log):
    db, uploads, manifest, plugins = default_fixture_paths("wpgone")
    profile = _ddev_profile(
        name="wpgone",
        fixture=FixtureSpec(db=db, uploads=uploads, manifest=manifest, plugins=plugins),
    )
    with pytest.raises(ProfileError, match="airlock stand fixture build wpgone"):
        create_stand(profile, stand_id="wpgone-import")


# --- build flow ----------------------------------------------------------------------------


def test_build_fixture_exports_data_and_records_provenance(stub_log, tmp_path):
    repo, sha = _plugin_repo(tmp_path / "repos", "wpproj")
    db, uploads, manifest_path, plugins_path = default_fixture_paths("wpbuild")
    profile = _ddev_profile(
        name="wpbuild",
        seed_command=("wp", "eval-file", "seed.php"),
        source_plugins=(repo,),
        fixture=FixtureSpec(
            db=db, uploads=uploads, manifest=manifest_path, plugins=plugins_path
        ),
    )

    base_dir = build_fixture(profile)

    assert base_dir == fixture_dir("wpbuild")
    manifest = read_manifest(manifest_path)
    assert manifest.profile == "wpbuild"
    assert manifest.format == 2
    assert manifest.versions == {
        "wordpress": "6.9.0", "php": "8.4.5", "database": "11.8.2-MariaDB-ubu2404-log",
    }
    assert manifest.plugins == {"wpproj": sha}
    assert manifest.source_url and manifest.source_url.endswith(".ddev.site")
    assert manifest.files["db"]["sha256"] == sha256_file(base_dir / "db.sql.gz")
    assert manifest.files["uploads"]["sha256"] == sha256_file(base_dir / "uploads.tar.gz")
    assert manifest.files["plugins"]["sha256"] == sha256_file(base_dir / "plugins.tar.gz")
    # Archives are rooted at wp-content/, the directory import extracts into.
    with tarfile.open(base_dir / "uploads.tar.gz", "r:gz") as tar:
        assert "uploads/stale.txt" in tar.getnames()

    calls = "\n".join(_calls(stub_log))
    assert "wp db export fixture-export.sql" in calls
    assert "wp eval-file seed.php" in calls  # seed ran during the build stand
    # The build stand was destroyed afterwards.
    records = list((Path.home() / ".local/share/airlock/stands").iterdir())
    assert records and all(
        read_record(p.name).state is StandState.DESTROYED for p in records
    )


def test_build_fixture_records_woocommerce_version(stub_log, tmp_path, monkeypatch):
    def create_with_woo(profile, **kwargs):
        instance = create_stand(profile, **kwargs)
        woo = (
            Path(instance.workdir)
            / "wp-content" / "plugins" / "woocommerce" / "woocommerce.php"
        )
        woo.parent.mkdir(parents=True, exist_ok=True)
        woo.write_text(
            "<?php\n/**\n * Plugin Name: WooCommerce\n * Version: 10.6.1\n */\n",
            encoding="utf-8",
        )
        return instance

    monkeypatch.setattr("airlock.stands.lifecycle.create_stand", create_with_woo)
    db, uploads, manifest_path, plugins_path = default_fixture_paths("wpwoo")
    profile = _ddev_profile(
        name="wpwoo",
        fixture=FixtureSpec(
            db=db, uploads=uploads, manifest=manifest_path, plugins=plugins_path
        ),
    )

    build_fixture(profile)

    manifest = read_manifest(manifest_path)
    assert manifest.versions["woocommerce"] == "10.6.1"
    with tarfile.open(plugins_path, "r:gz") as tar:
        assert "plugins/woocommerce/woocommerce.php" in tar.getnames()


def test_build_fixture_requires_git_repo(stub_log, tmp_path):
    repo = tmp_path / "norepo"
    repo.mkdir()
    (repo / "plugin.php").write_text("<?php\n", encoding="utf-8")
    profile = _ddev_profile(name="wpnorepo", source_plugins=(repo,))

    with pytest.raises(ProfileError, match="cannot record plugin commit"):
        build_fixture(profile)
    records = list((Path.home() / ".local/share/airlock/stands").iterdir())
    assert records and all(
        read_record(p.name).state is StandState.DESTROYED for p in records
    )


def test_build_fixture_rejects_local_backend():
    from dataclasses import replace

    profile = replace(_ddev_profile(), backend="local")
    with pytest.raises(ProfileError, match="requires the ddev backend"):
        build_fixture(profile)


# --- CLI -------------------------------------------------------------------------------------


def _run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    old_argv = sys.argv
    sys.argv = list(argv)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main()
    finally:
        sys.argv = old_argv
    return code, out.getvalue(), err.getvalue()


def test_cli_fixture_build_writes_and_prints_paths(stub_log, tmp_path):
    path = tmp_path / "wpcli.toml"
    path.write_text(
        '[stand]\nbackend = "ddev"\ntimeout = "5m"\n\n[test]\ncommand = ["true"]\n',
        encoding="utf-8",
    )
    code, out, err = _run_cli("airlock", "stand", "fixture", "build", str(path))
    assert code == 0, err
    base = fixture_dir("wpcli")
    assert (base / "db.sql.gz").is_file()
    assert (base / "uploads.tar.gz").is_file()
    assert (base / "manifest.toml").is_file()
    assert "manifest.toml" in out


def test_cli_test_fails_fast_without_fixture_manifest(stub_log, tmp_path):
    path = tmp_path / "wpno.toml"
    path.write_text(
        '[stand]\nbackend = "ddev"\ntimeout = "5m"\n\n[fixture]\n\n[test]\ncommand = ["true"]\n',
        encoding="utf-8",
    )
    code, _out, err = _run_cli("airlock", "stand", "test", str(path))
    assert code == 2
    assert "build it first: airlock stand fixture build wpno" in err

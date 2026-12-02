"""Fixtures: pinned synthetic database/uploads snapshots for stands (§8).

A fixture is built once by `airlock stand fixture build <profile>` and
reused by many runs: a stand is created fresh (WordPress + profile plugins
+ seed command), the database is exported with `wp db export`, the uploads
directory is archived, and everything is recorded in a TOML manifest with
SHA-256 checksums, WP/PHP/database versions and the exact plugin commits
(`git rev-parse HEAD` per `[source].plugins` entry).

A run that declares `[fixture]` verifies the manifest and imports the
database and uploads instead of seeding. The import never touches the
fixture files themselves; plugin *code* always comes fresh from
`[source].plugins` — the fixture pins data, sources provide code.

Two deliberate deviations from the roadmap sketch (§8), both stdlib-driven:

- the uploads archive is `.tar.gz`, not `.tar.zst` (no zstd in the
  standard library);
- when a fixture is imported the profile's `seed_command` is skipped —
  the seed ran once at build time and is baked into the snapshot.

Fixture contents must be synthetic. Never export a real customer database.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from airlock.stands.models import BackendError, ProfileError, StandInstance, StandProfile
from airlock.stands.runner import build_env, run_command

__all__ = [
    "MANIFEST_NAME",
    "fixtures_root",
    "fixture_dir",
    "default_fixture_paths",
    "Manifest",
    "read_manifest",
    "write_manifest",
    "verify_manifest",
    "ensure_fixture_present",
    "import_fixture",
    "build_fixture",
    "sha256_file",
]

MANIFEST_NAME = "manifest.toml"
DEFAULT_DB_NAME = "db.sql.gz"
DEFAULT_UPLOADS_NAME = "uploads.tar.gz"
FORMAT = 1


def fixtures_root(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".local/share/airlock/fixtures"


def fixture_dir(name: str, home: Path | None = None) -> Path:
    return fixtures_root(home) / name


def default_fixture_paths(profile_name: str, home: Path | None = None) -> tuple[Path, Path, Path]:
    base = fixture_dir(profile_name, home)
    return base / DEFAULT_DB_NAME, base / DEFAULT_UPLOADS_NAME, base / MANIFEST_NAME


@dataclass(frozen=True)
class Manifest:
    """What `manifest.toml` records about one fixture build."""

    profile: str
    built_at: str
    source_url: str | None
    versions: dict[str, str]  # wordpress / php / database
    files: dict[str, dict[str, str]]  # "db"|"uploads" -> {file, sha256}
    plugins: dict[str, str]  # plugin basename -> commit sha


def _toml_str(value: str) -> str:
    return json.dumps(value)


def write_manifest(path: Path, manifest: Manifest) -> None:
    lines = [
        "# Written by `airlock stand fixture build`; do not edit by hand.",
        f"format = {FORMAT}",
        f"profile = {_toml_str(manifest.profile)}",
        f"built_at = {_toml_str(manifest.built_at)}",
    ]
    if manifest.source_url is not None:
        lines.append(f"source_url = {_toml_str(manifest.source_url)}")
    lines.append("")
    lines.append("[versions]")
    for key in sorted(manifest.versions):
        lines.append(f"{key} = {_toml_str(manifest.versions[key])}")
    for group in ("db", "uploads"):
        entry = manifest.files[group]
        lines += ["", f"[files.{group}]", f"file = {_toml_str(entry['file'])}"]
        lines.append(f"sha256 = {_toml_str(entry['sha256'])}")
    lines.append("")
    lines.append("[plugins]")
    for name in sorted(manifest.plugins):
        lines.append(f"{json.dumps(name)} = {_toml_str(manifest.plugins[name])}")
    lines.append("")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
    except OSError as exc:
        raise BackendError(f"cannot write fixture manifest {path}: {exc}") from exc


def read_manifest(path: Path) -> Manifest:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProfileError(f"fixture manifest not found: {path}") from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ProfileError(f"fixture manifest {path} is unreadable: {exc}") from exc
    try:
        return Manifest(
            profile=data["profile"],
            built_at=data["built_at"],
            source_url=data.get("source_url"),
            versions=dict(data["versions"]),
            files=dict(data["files"]),
            plugins=dict(data.get("plugins", {})),
        )
    except (KeyError, TypeError) as exc:
        raise ProfileError(f"fixture manifest {path} is missing fields: {exc}") from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_manifest(
    manifest: Manifest, base_dir: Path, *, profile_name: str
) -> None:
    """Check that both fixture files exist and match their checksums.

    On any mismatch the error carries the exact rebuild command, per §8:
    a missing fixture must fail loudly instead of being rebuilt silently.
    """
    hint = f"build it first: airlock stand fixture build {profile_name}"
    for group in ("db", "uploads"):
        entry = manifest.files.get(group)
        if not entry or "file" not in entry or "sha256" not in entry:
            raise ProfileError(f"fixture manifest has no [files.{group}] entry; {hint}")
        path = base_dir / entry["file"]
        if not path.is_file():
            raise ProfileError(f"fixture file missing: {path}; {hint}")
        actual = sha256_file(path)
        if actual != entry["sha256"]:
            raise ProfileError(
                f"fixture checksum mismatch for {path}: manifest "
                f"{entry['sha256'][:12]}…, actual {actual[:12]}…; {hint}"
            )


def ensure_fixture_present(profile: StandProfile) -> None:
    """Fail fast (exit 2) when a profile declares a fixture that isn't built."""
    if profile.fixture is None or profile.fixture.manifest.is_file():
        return
    raise ProfileError(
        f"fixture manifest not found: {profile.fixture.manifest}\n"
        f"build it first: airlock stand fixture build {profile.name}"
    )


def import_fixture(
    profile: StandProfile, instance: StandInstance, workdir: Path, *, home: Path | None = None
) -> None:
    """Import a built fixture into a freshly prepared stand.

    Verifies checksums, imports the database dump, replaces the uploads
    directory, and rewrites the build-time site URL to this stand's URL.
    """
    spec = profile.fixture
    assert spec is not None  # callers guarantee it
    manifest = read_manifest(spec.manifest)
    base_dir = spec.manifest.parent
    verify_manifest(manifest, base_dir, profile_name=profile.name)

    dump_gz = base_dir / manifest.files["db"]["file"]
    dump_sql = workdir / "fixture-import.sql"
    try:
        with gzip.open(dump_gz, "rb") as src, dump_sql.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    except OSError as exc:
        raise BackendError(f"cannot unpack fixture database {dump_gz}: {exc}") from exc
    try:
        _wp(profile, instance, workdir, ["db", "import", "fixture-import.sql"], "fixture-db-import", home)
    finally:
        dump_sql.unlink(missing_ok=True)

    uploads_target = workdir / "wp-content" / "uploads"
    if uploads_target.exists():
        shutil.rmtree(uploads_target)
    uploads_archive = base_dir / manifest.files["uploads"]["file"]
    safe_extract_tar(uploads_archive, workdir / "wp-content")

    if manifest.source_url and instance.url and manifest.source_url != instance.url:
        _wp(
            profile, instance, workdir,
            ["search-replace", manifest.source_url, instance.url, "--skip-columns=guid"],
            "fixture-url-replace", home,
        )


def safe_extract_tar(archive: Path, dest_dir: Path) -> None:
    """Extract a tar archive, refusing members that would escape dest_dir."""
    try:
        with tarfile.open(archive, "r:gz") as tar:
            dest = dest_dir.resolve()
            for member in tar.getmembers():
                _check_member(member, dest)
            if sys.version_info >= (3, 12):
                tar.extractall(dest_dir, filter="data")
            else:
                # Pre-PEP-706 interpreters: our _check_member already ran.
                tar.extractall(dest_dir)
    except (OSError, tarfile.TarError) as exc:
        raise BackendError(f"cannot extract fixture uploads {archive}: {exc}") from exc


def _check_member(member: tarfile.TarInfo, dest: Path) -> None:
    name = member.name
    if name.startswith("/") or ".." in Path(name).parts:
        raise BackendError(f"unsafe path in fixture archive: {name!r}")
    if member.isdev():
        raise BackendError(f"device/fifo entries are not allowed in fixture archives: {name!r}")
    target = (dest / name).resolve()
    if not str(target).startswith(str(dest) + "/") and target != dest:
        raise BackendError(f"fixture archive member escapes destination: {name!r}")
    if member.issym() or member.islnk():
        link = Path(member.linkname)
        if link.is_absolute() or ".." in link.parts:
            raise BackendError(f"unsafe link target in fixture archive: {name!r} -> {member.linkname!r}")
        link_dest = (dest / name).parent.resolve() / member.linkname
        if not str(link_dest.resolve()).startswith(str(dest)):
            raise BackendError(f"fixture archive link escapes destination: {name!r}")


def build_fixture(profile: StandProfile, *, home: Path | None = None) -> Path:
    """Build the fixture for a profile; returns the fixture directory.

    Creates a fresh stand with `fixture` disabled (so the seed command
    runs), exports the database and uploads, records versions and plugin
    commits, and destroys the stand. The manifest is written last so a
    failed build never leaves a manifest pointing at partial files.
    """
    from airlock.stands.lifecycle import create_stand, destroy_stand

    if profile.backend != "ddev":
        raise ProfileError(
            f"fixture build requires the ddev backend (profile {profile.name!r} "
            f"uses {profile.backend!r})"
        )
    fresh = dataclasses.replace(profile, fixture=None)
    instance = create_stand(fresh, home=home)
    base_dir = fixture_dir(profile.name, home)
    try:
        workdir = Path(instance.workdir)
        dump_sql = workdir / "fixture-export.sql"
        _wp(fresh, instance, workdir, ["db", "export", "fixture-export.sql"], "fixture-db-export", home)
        db_gz = base_dir / DEFAULT_DB_NAME
        db_gz.parent.mkdir(parents=True, exist_ok=True)
        with dump_sql.open("rb") as src, gzip.open(db_gz, "wb") as dst:
            shutil.copyfileobj(src, dst)
        dump_sql.unlink(missing_ok=True)

        uploads_dir = workdir / "wp-content" / "uploads"
        uploads_gz = base_dir / DEFAULT_UPLOADS_NAME
        with tarfile.open(uploads_gz, "w:gz") as tar:
            if uploads_dir.is_dir():
                for member in sorted(uploads_dir.rglob("*")):
                    if member.is_file() or member.is_dir():
                        tar.add(member, arcname=str(member.relative_to(workdir)))

        manifest = Manifest(
            profile=profile.name,
            built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            source_url=instance.url,
            versions={
                "wordpress": _wp_output(
                    fresh, instance, workdir, ["core", "version"], "fixture-wp-version", home
                ),
                "php": _wp_output(
                    fresh, instance, workdir, ["eval", "echo PHP_VERSION;"], "fixture-php-version", home
                ),
                "database": _wp_output(
                    fresh, instance, workdir,
                    ["db", "query", "--skip-column-names", "SELECT VERSION();"],
                    "fixture-db-version", home,
                ),
            },
            files={
                "db": {"file": DEFAULT_DB_NAME, "sha256": sha256_file(db_gz)},
                "uploads": {"file": DEFAULT_UPLOADS_NAME, "sha256": sha256_file(uploads_gz)},
            },
            plugins={p.name: _git_commit(p) for p in profile.source_plugins},
        )
        write_manifest(base_dir / MANIFEST_NAME, manifest)
    except BaseException:
        destroy_stand(instance.id, home=home)
        raise
    destroy_stand(instance.id, home=home)
    return base_dir


def _git_commit(plugin_dir: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(plugin_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProfileError(f"cannot record plugin commit for {plugin_dir}: {exc}") from exc
    if proc.returncode != 0:
        raise ProfileError(
            f"cannot record plugin commit for {plugin_dir}: "
            f"{proc.stderr.strip() or 'git rev-parse failed'}"
        )
    return proc.stdout.strip()


def _wp(
    profile: StandProfile,
    instance: StandInstance,
    workdir: Path,
    wp_args: list[str],
    slug: str,
    home: Path | None,
) -> None:
    log_path = workdir / "logs" / f"{slug}.log"
    result = run_command(
        ["wp", *wp_args],
        cwd=workdir,
        env=build_env(profile, instance, workdir),
        timeout=profile.timeout_seconds,
        log_path=log_path,
    )
    if result.exit_code != 0:
        from airlock.stands.lifecycle import _stash_log

        _stash_log(instance, log_path, home)
        raise BackendError(
            f"fixture step '{slug}' failed with exit code {result.exit_code} "
            f"(log: {log_path})"
        )


def _wp_output(
    profile: StandProfile,
    instance: StandInstance,
    workdir: Path,
    wp_args: list[str],
    slug: str,
    home: Path | None,
) -> str:
    log_path = workdir / "logs" / f"{slug}.log"
    _wp(profile, instance, workdir, wp_args, slug, home)
    # dpx prints a multi-line pre-flight banner before every command's
    # output; the value itself is always the last non-empty line.
    lines = [
        line.strip()
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    if not lines or "All checks passed" in lines[-1]:
        raise BackendError(f"fixture step '{slug}' produced no output (log: {log_path})")
    return lines[-1]

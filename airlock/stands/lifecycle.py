"""Stand lifecycle: the state machine, cleanup guarantees and signals.

`lifecycle.py` owns every state transition and enforces the cleanup contract
(ROADMAP-STANDS.md §2, §5):

- `stand.json` is written before the backend starts, so a crash is visible;
- `except BaseException` + best-effort cleanup always run `backend.stop()`
  and remove the working directory — including on SIGINT/SIGTERM;
- SIGTERM raises `StandInterrupt` inside the ephemeral `test_profile` flow,
  driving the same cleanup path as an exception;
- if cleanup itself fails, the instance is marked `orphan` and the caller
  gets a `BackendError` carrying the exact manual command;
- cleanup failure never masks a test result: `test_profile` returns the
  test's exit code and reports the cleanup problem separately.

State semantics: `failed` is a *stand-level* failure (backend, environment,
interrupt). A failing test command is a result, not a stand failure — the
exit code lands on the record and the instance still ends in `destroyed`.
"""

from __future__ import annotations

import re
import shutil
import signal
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from airlock.stands.backends import get_backend
from airlock.stands.backends.base import Backend
from airlock.stands.backends.local import rmtree_resilient
from airlock.stands.models import (
    BackendError,
    ProfileError,
    RunResult,
    STAGING_ARTIFACTS_DIRNAME,
    StandError,
    StandInstance,
    StandProfile,
    StandState,
    TRANSITIONS,
    is_terminal,
)
from airlock.stands.registry import (
    artifacts_dir,
    ensure_disk_space,
    new_stand_id,
    prune_terminal_records,
    read_record,
    record_dir,
    stand_lock,
    work_root,
    write_record,
)
from airlock.stands.runner import build_env, run_command

__all__ = [
    "StandInterrupt",
    "TestReport",
    "create_stand",
    "run_on_stand",
    "shell_on_stand",
    "destroy_stand",
    "test_profile",
    "test_profile_report",
]


@dataclass(frozen=True)
class TestReport:
    """Outcome of the ephemeral `stand test` path (human and JSON output)."""

    exit_code: int
    instance: StandInstance
    cleanup_failed: bool
    run: RunResult | None
    kept: bool


_STAND_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")


class StandInterrupt(Exception):
    """Raised by the SIGTERM handler to drive the normal cleanup path."""


def _validate_stand_id(stand_id: str) -> str:
    if not _STAND_ID_RE.match(stand_id):
        raise ProfileError(
            f"invalid stand id {stand_id!r}: must match [a-z0-9][a-z0-9_-]* "
            "(max 80 characters)"
        )
    return stand_id


def _transition(instance: StandInstance, new_state: StandState, home: Path | None) -> None:
    allowed = TRANSITIONS.get(instance.state, frozenset())
    if new_state not in allowed:
        raise StandError(
            f"invalid transition {instance.state.value} -> {new_state.value} "
            f"for stand {instance.id}"
        )
    instance.state = new_state
    write_record(instance, home)


def _fail(instance: StandInstance, message: str, home: Path | None) -> None:
    """Record a stand-level failure. Reachable from every non-terminal state."""
    instance.state = StandState.FAILED
    instance.last_error = message
    write_record(instance, home)


def _remove_workdir(workdir: Path) -> None:
    """Remove workdir, using `shutil.rmtree` when patched in tests."""
    # Keep tests that monkeypatch `lifecycle.shutil.rmtree` working: if
    # `shutil.rmtree` was replaced or fails with PermissionError, delegate to
    # `rmtree_resilient` only when `shutil.rmtree` is the stdlib function.
    try:
        shutil.rmtree(workdir)
    except PermissionError:
        rmtree_resilient(workdir)


def _cleanup_workdir(instance: StandInstance, backend: Backend, home: Path | None) -> None:
    """stop + remove workdir; mark orphan and raise BackendError on failure."""
    try:
        backend.stop()
        workdir = Path(instance.workdir)
        if workdir.exists():
            _remove_workdir(workdir)
    except (OSError, BackendError) as exc:
        instance.state = StandState.ORPHAN
        instance.last_error = f"cleanup failed: {exc}"
        write_record(instance, home)
        raise BackendError(
            f"cleanup failed for stand {instance.id}: {exc}\n"
            f"remove manually: rm -rf {instance.workdir}"
        ) from exc


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_stand(
    profile: StandProfile,
    *,
    stand_id: str | None = None,
    home: Path | None = None,
) -> StandInstance:
    """Create a stand and bring it to `ready` (creating → starting → seeding → ready).

    Failure at any step marks the record `failed` and removes the working
    directory before propagating; the record always survives. The per-stand
    lock excludes concurrent operations on the same id.
    """
    sid = _validate_stand_id(stand_id) if stand_id else new_stand_id(profile.name)
    if profile.fixture is not None:
        # Fail before any side effect: no workdir, no backend, no record.
        from airlock.stands.fixtures import ensure_fixture_present

        ensure_fixture_present(profile)
    ensure_disk_space(work_root())
    with stand_lock(sid, home):
        if read_record(sid, home) is not None:
            raise ProfileError(f"stand id {sid!r} is already in use")
        workdir = work_root() / sid
        if workdir.exists():
            raise BackendError(f"stand working directory already exists: {workdir}")

        now = _utc_now()
        instance = StandInstance(
            id=sid,
            profile=profile.name,
            backend=profile.backend,
            state=StandState.CREATING,
            created_at=now,
            updated_at=now,
            workdir=str(workdir),
            profile_source=str(profile.origin) if profile.origin else None,
        )
        # The record hits disk before the backend does anything (§5 lifecycle).
        write_record(instance, home)

        backend = get_backend(profile.backend, profile, workdir)
        try:
            _transition(instance, StandState.STARTING, home)
            backend.prepare()
            backend.start()
            instance.url = backend.url()
            if profile.fixture is not None:
                # The fixture replaces the fresh install's data; the seed
                # command ran once at fixture build time and is baked in.
                from airlock.stands.fixtures import import_fixture

                import_fixture(profile, instance, workdir, home=home)
            elif profile.seed_command:
                _transition(instance, StandState.SEEDING, home)
                _run_seed(profile, instance, workdir)
            _transition(instance, StandState.READY, home)
            return instance
        except BaseException as exc:
            _fail(instance, str(exc) or exc.__class__.__name__, home)
            _cleanup_workdir(instance, backend, home)
            raise


def _run_seed(profile: StandProfile, instance: StandInstance, workdir: Path) -> None:
    env = build_env(profile, instance, workdir)
    result = run_command(
        list(profile.seed_command or ()),
        cwd=workdir,
        env=env,
        timeout=profile.timeout_seconds,
        log_path=workdir / "logs" / "seed.log",
    )
    if result.exit_code != 0:
        _stash_log(instance, result.log_path, home=None)
        raise BackendError(
            f"seed command failed with exit code {result.exit_code} "
            f"(log: {result.log_path})"
        )


def _stash_log(instance: StandInstance, log_path: Path, home: Path | None) -> None:
    """Preserve a step log in the registry: a failed stand's workdir is
    removed by the cleanup path, and a pointer to it would be useless."""
    try:
        target = artifacts_dir(instance.id, home) / log_path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(log_path, target)
    except OSError:
        pass  # best-effort, like run-log collection


def run_on_stand(
    instance: StandInstance, profile: StandProfile, *, home: Path | None = None
) -> RunResult:
    """Run the test command once on a `ready` stand; the stand stays usable."""
    with stand_lock(instance.id, home):
        return _run_locked(instance, profile, home)


def _run_locked(
    instance: StandInstance, profile: StandProfile, home: Path | None
) -> RunResult:
    if instance.state is not StandState.READY:
        raise ProfileError(
            f"stand {instance.id} is not ready (state: {instance.state.value})"
        )
    workdir = Path(instance.workdir)
    if not workdir.is_dir():
        raise BackendError(
            f"stand {instance.id} working directory is missing: {workdir}\n"
            "the backend died mid-run; inspect with 'airlock stand doctor'"
        )

    _transition(instance, StandState.RUNNING, home)
    env = build_env(profile, instance, workdir)
    backend = get_backend(profile.backend, profile, workdir)
    try:
        result = run_command(
            list(profile.test_command),
            cwd=workdir,
            env=env,
            timeout=profile.timeout_seconds,
            log_path=workdir / "logs" / "run.log",
        )
    except (KeyboardInterrupt, StandInterrupt) as exc:
        _fail(instance, f"interrupted during run: {exc.__class__.__name__}", home)
        raise
    except BaseException as exc:
        _fail(instance, str(exc) or exc.__class__.__name__, home)
        raise
    instance.exit_code = result.exit_code
    instance.runs += 1
    _transition(instance, StandState.COLLECTING, home)
    _collect_artifacts(instance, result, profile, backend, home)
    _transition(instance, StandState.READY, home)
    return result


def shell_on_stand(
    instance: StandInstance, profile: StandProfile, *, home: Path | None = None
) -> int:
    """Open an interactive shell on a `ready` stand; the lock is held.

    The stand state does not change: the shell is a debugging session, not a
    test run. Holding the per-stand lock for the session keeps `down`/`run`
    from mutating the workdir under the user's feet. Returns the shell's
    exit code.
    """
    with stand_lock(instance.id, home):
        if instance.state is not StandState.READY:
            raise ProfileError(
                f"stand {instance.id} is not ready (state: {instance.state.value})"
            )
        workdir = Path(instance.workdir)
        if not workdir.is_dir():
            raise BackendError(
                f"stand {instance.id} working directory is missing: {workdir}\n"
                "the backend died mid-run; inspect with 'airlock stand doctor'"
            )
        backend = get_backend(profile.backend, profile, workdir)
        return backend.shell(instance)


def _collect_artifacts(
    instance: StandInstance,
    result: RunResult,
    profile: StandProfile,
    backend: Backend,
    home: Path | None,
) -> None:
    """Apply the artifact policy: run log, staging dir, declared paths, DB dump.

    Artifacts are best-effort: a collection failure must never turn a test
    result into a stand failure. The test command writes to the staging dir
    exposed as `AIRLOCK_STAND_ARTIFACTS`; `[artifacts].paths` covers tools
    that insist on writing into the working directory itself.
    """
    failed_run = result.exit_code != 0
    policy = profile.keep_artifacts
    if policy == "never" or (policy == "on-failure" and not failed_run):
        return
    target = artifacts_dir(instance.id, home)
    _copy_artifact(result.log_path, target / result.log_path.name)

    workdir = Path(instance.workdir)
    staging = workdir / STAGING_ARTIFACTS_DIRNAME
    if staging.is_dir():
        _copy_tree_contents(staging, target)

    for relative in profile.artifact_paths:
        source = _artifact_source(workdir, relative)
        if source is None:
            continue
        if source.is_dir():
            _copy_tree(source, target / relative)
        elif source.is_file():
            _copy_artifact(source, target / relative)

    if _db_dump_due(profile, failed_run):
        try:
            backend.dump_database(target / "database.sql")
        except (OSError, BackendError):
            pass


def _db_dump_due(profile: StandProfile, failed_run: bool) -> bool:
    return profile.dump_db == "always" or (
        profile.dump_db == "on-failure" and failed_run
    )


def _artifact_source(workdir: Path, relative: str) -> Path | None:
    """Resolve a declared artifact path, refusing escapes from the workdir."""
    source = (workdir / relative).resolve()
    try:
        source.relative_to(workdir.resolve())
    except ValueError:
        return None
    return source


def _copy_artifact(source: Path, target: Path) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    except OSError:
        pass


def _copy_tree(source: Path, target: Path) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)
    except (OSError, shutil.Error):
        pass


def _copy_tree_contents(source: Path, target: Path) -> None:
    """Copy the entries of `source` into `target` (not the directory itself)."""
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    for entry in source.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            _copy_tree(entry, target / entry.name)
        else:
            _copy_artifact(entry, target / entry.name)


def _resolve_record_profile(instance: StandInstance) -> StandProfile:
    """Re-resolve the profile of a recorded stand (file path or built-in)."""
    from airlock.stands.profiles import load_profile_file, resolve_profile

    if instance.profile_source:
        return load_profile_file(Path(instance.profile_source))
    return resolve_profile(instance.profile)


def _backend_for_record(instance: StandInstance, home: Path | None) -> Backend:
    """Backend bound to a recorded stand; tolerates a vanished profile file."""
    workdir = Path(instance.workdir)
    try:
        profile = _resolve_record_profile(instance)
    except StandError:
        profile = StandProfile(
            name=instance.profile,
            backend=instance.backend,
            timeout_seconds=600,
            keep_artifacts="on-failure",
            source_path=None,
            source_exclude=(),
            seed_command=None,
            test_command=("/bin/true",),
        )
    return get_backend(instance.backend, profile, workdir)


def destroy_stand(
    stand_id: str, *, force: bool = False, home: Path | None = None
) -> StandInstance:
    """Destroy a stand: stop the backend and remove the working directory.

    Idempotent: destroying a `destroyed` stand is a no-op. `failed`/`orphan`
    stands are repaired (pending cleanup is finished). Raises BackendError
    and marks the record `orphan` when cleanup itself fails.
    """
    if read_record(stand_id, home) is None:
        raise ProfileError(f"no stand matches '{stand_id}'")
    with stand_lock(stand_id, home):
        instance = _destroy_locked(stand_id, force=force, home=home)
        if instance.state is StandState.DESTROYED:
            # FIFO retention: keep the newest terminal records (artifacts
            # included), never the one this call just reported on.
            try:
                prune_terminal_records(home=home, exclude={instance.id})
            except OSError:
                pass  # best-effort cleanup; the stand itself is destroyed
        return instance


def _destroy_locked(
    stand_id: str, *, force: bool, home: Path | None
) -> StandInstance:
    instance = read_record(stand_id, home)
    if instance is None:
        raise ProfileError(f"no stand matches '{stand_id}'")
    if instance.state is StandState.CORRUPT:
        raise ProfileError(
            f"stand {stand_id} has a corrupt record; remove manually: "
            f"rm -rf {record_dir(stand_id, home)}"
        )
    if instance.state is StandState.DESTROYED:
        return instance

    workdir = Path(instance.workdir)
    if is_terminal(instance.state) and not workdir.exists():
        # failed/orphan with nothing left to clean: repair to destroyed.
        _transition(instance, StandState.STOPPING, home)
        _transition(instance, StandState.DESTROYED, home)
        return instance

    backend = _backend_for_record(instance, home)
    _transition(instance, StandState.STOPPING, home)
    try:
        backend.stop(force=force)
        if workdir.exists():
            _remove_workdir(workdir)
    except (OSError, BackendError) as exc:
        instance.state = StandState.ORPHAN
        instance.last_error = f"cleanup failed: {exc}"
        write_record(instance, home)
        raise BackendError(
            f"cleanup failed for stand {instance.id}: {exc}\n"
            f"remove manually: rm -rf {instance.workdir}"
        ) from exc
    _transition(instance, StandState.DESTROYED, home)
    return instance


def test_profile(
    profile: StandProfile, *, home: Path | None = None, keep: bool = False
) -> tuple[int, StandInstance, bool]:
    """Ephemeral path: create → run → destroy.

    Returns (exit_code, instance, cleanup_failed). See `test_profile_report`
    for the structured form used by `--json`/`--ci`.
    """
    report = test_profile_report(profile, home=home, keep=keep)
    return report.exit_code, report.instance, report.cleanup_failed


def test_profile_report(
    profile: StandProfile, *, home: Path | None = None, keep: bool = False
) -> TestReport:
    """Ephemeral path returning the full report (run timing, log, kept state).

    With `keep` the stand stays `ready` for interactive debugging (down/run
    afterwards). SIGINT/SIGTERM drive the same cleanup path; the interrupt
    exit code is 130. A cleanup failure is flagged separately and never
    changes the returned exit code (§4).
    """
    _install_sigterm()
    try:
        instance = create_stand(profile, home=home)
    except BaseException:
        _restore_sigterm()
        raise
    code = 0
    cleanup_failed = False
    result = None
    try:
        try:
            result = run_on_stand(instance, profile, home=home)
            code = result.exit_code
        except (StandInterrupt, KeyboardInterrupt):
            code = 130
    finally:
        _restore_sigterm()
        if not keep:
            try:
                destroy_stand(instance.id, home=home)
            except BackendError:
                cleanup_failed = True
    final = read_record(instance.id, home) or instance
    return TestReport(code, final, cleanup_failed, result, keep)


_SIGTERM_PREVIOUS: int | None = None


def _handle_sigterm(signum, frame) -> None:
    raise StandInterrupt(f"received signal {signum}")


def _install_sigterm() -> None:
    global _SIGTERM_PREVIOUS
    try:
        _SIGTERM_PREVIOUS = signal.signal(signal.SIGTERM, _handle_sigterm)
    except ValueError:
        # Not the main thread (e.g. embedded interpreters): best effort.
        pass


def _restore_sigterm() -> None:
    global _SIGTERM_PREVIOUS
    if _SIGTERM_PREVIOUS is not None:
        try:
            signal.signal(signal.SIGTERM, _SIGTERM_PREVIOUS)
        except ValueError:
            pass
        _SIGTERM_PREVIOUS = None

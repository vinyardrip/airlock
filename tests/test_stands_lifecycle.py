"""Tests for airlock.stands.lifecycle: the ephemeral cycle, persistent
stands, cleanup guarantees and orphan handling.

Phase-1 acceptance (ROADMAP-STANDS.md §11): `stand test` creates and
destroys a stand; a failing command returns non-zero; neither a working
directory nor a process is left behind.
"""

import os
import shutil
import signal
import threading
from pathlib import Path

import pytest

import airlock.stands.lifecycle as lifecycle
from airlock.stands.lifecycle import (
    create_stand,
    destroy_stand,
    run_on_stand,
    shell_on_stand,
)
from airlock.stands.models import (
    BackendError,
    ProfileError,
    StandInstance,
    StandProfile,
    StandState,
)
from airlock.stands.registry import (
    artifacts_path,
    lock_is_free,
    meta_root,
    read_record,
    write_record,
)


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AIRLOCK_STAND_ROOT", str(tmp_path / "stands"))
    monkeypatch.setenv("AIRLOCK_STAND_MIN_FREE_GB", "0")
    return home


def _profile(tmp_path=None, command=("bash", "-c", "echo ok"), **kwargs):
    defaults = dict(
        name="prof",
        backend="local",
        timeout_seconds=60,
        keep_artifacts="on-failure",
        source_path=None,
        source_exclude=(),
        seed_command=None,
        test_command=command,
    )
    defaults.update(kwargs)
    return StandProfile(**defaults)


def _work_root(tmp_path) -> Path:
    return Path(os.environ["AIRLOCK_STAND_ROOT"])


# --- ephemeral path (Phase 1 acceptance) --------------------------------------------

def test_ephemeral_success_creates_and_destroys(tmp_path):
    code, instance, cleanup_failed = lifecycle.test_profile(_profile(tmp_path))
    assert code == 0
    assert cleanup_failed is False
    assert not Path(instance.workdir).exists()
    record = read_record(instance.id)
    assert record.state is StandState.DESTROYED
    assert record.exit_code == 0
    assert record.runs == 1


def test_ephemeral_failure_returns_nonzero_and_cleans_up(tmp_path):
    code, instance, cleanup_failed = lifecycle.test_profile(
        _profile(tmp_path, command=("bash", "-c", "exit 7"))
    )
    assert code == 7
    assert cleanup_failed is False
    assert not Path(instance.workdir).exists()
    record = read_record(instance.id)
    assert record.state is StandState.DESTROYED
    assert record.exit_code == 7


def test_ephemeral_no_leftover_processes_or_dirs(tmp_path):
    # A timed-out command kills its process group; nothing remains.
    code, instance, _ = lifecycle.test_profile(
        _profile(tmp_path, command=("bash", "-c", "sleep 30"), timeout_seconds=1)
    )
    assert code == 124
    assert not Path(instance.workdir).exists()
    assert list(_work_root(tmp_path).iterdir()) == []


def test_nothing_left_behind_on_success(tmp_path):
    lifecycle.test_profile(_profile(tmp_path))
    assert list(_work_root(tmp_path).iterdir()) == []


def test_disk_guard_refuses_creation_without_side_effects(tmp_path, monkeypatch):
    monkeypatch.setenv("AIRLOCK_STAND_MIN_FREE_GB", "1000000")
    with pytest.raises(BackendError, match="insufficient disk space"):
        create_stand(_profile(tmp_path), stand_id="prof-no-space")
    assert not (meta_root() / "prof-no-space").exists()
    assert not (_work_root(tmp_path) / "prof-no-space").exists()


def test_two_stands_run_in_parallel_without_collisions(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    def run_one(_index):
        command = (
            "bash",
            "-c",
            'echo "$AIRLOCK_STAND_ID" > own-id.txt; sleep 0.3; '
            'grep -qx "$AIRLOCK_STAND_ID" own-id.txt',
        )
        return lifecycle.test_profile(_profile(tmp_path, command=command))

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(run_one, range(2)))

    assert [code for code, _instance, _failed in reports] == [0, 0]
    ids = {instance.id for _code, instance, _failed in reports}
    assert len(ids) == 2
    assert list(_work_root(tmp_path).iterdir()) == []


# --- artifacts policy ----------------------------------------------------------------

def test_artifacts_kept_on_failure_only(tmp_path):
    code, instance, _ = lifecycle.test_profile(
        _profile(tmp_path, command=("bash", "-c", "echo out; exit 1"))
    )
    assert code == 1
    kept = artifacts_path(instance.id) / "run.log"
    assert kept.is_file()
    assert "out" in kept.read_text(encoding="utf-8")


def test_artifacts_not_kept_on_success(tmp_path):
    _, instance, _ = lifecycle.test_profile(_profile(tmp_path))
    assert not artifacts_path(instance.id).exists()


def test_artifacts_never_policy(tmp_path):
    _, instance, _ = lifecycle.test_profile(
        _profile(tmp_path, command=("bash", "-c", "exit 1"), keep_artifacts="never")
    )
    assert not artifacts_path(instance.id).exists()


def test_artifacts_always_policy(tmp_path):
    _, instance, _ = lifecycle.test_profile(_profile(tmp_path, keep_artifacts="always"))
    assert (artifacts_path(instance.id) / "run.log").is_file()


# --- Phase 5: e2e artifacts ---------------------------------------------------------

def test_staging_artifacts_kept_on_failure(tmp_path):
    code, instance, _ = lifecycle.test_profile(
        _profile(
            tmp_path,
            command=(
                "bash",
                "-c",
                'echo shot > "$AIRLOCK_STAND_ARTIFACTS/screenshot.txt"; exit 1',
            ),
        )
    )
    assert code == 1
    kept = artifacts_path(instance.id) / "screenshot.txt"
    assert kept.read_text(encoding="utf-8").strip() == "shot"
    assert (artifacts_path(instance.id) / "run.log").is_file()


def test_staging_artifacts_follow_always_policy_on_success(tmp_path):
    code, instance, _ = lifecycle.test_profile(
        _profile(
            tmp_path,
            keep_artifacts="always",
            command=(
                "bash",
                "-c",
                'mkdir -p "$AIRLOCK_STAND_ARTIFACTS/trace"; '
                'echo trace > "$AIRLOCK_STAND_ARTIFACTS/trace/trace.zip"',
            ),
        )
    )
    assert code == 0
    kept = artifacts_path(instance.id) / "trace" / "trace.zip"
    assert kept.read_text(encoding="utf-8").strip() == "trace"


def test_staging_artifacts_discarded_on_success_by_default(tmp_path):
    _, instance, _ = lifecycle.test_profile(
        _profile(
            tmp_path,
            command=("bash", "-c", 'echo noise > "$AIRLOCK_STAND_ARTIFACTS/noise.txt"'),
        )
    )
    assert not artifacts_path(instance.id).exists()
    assert not (Path(instance.workdir) / ".airlock-artifacts").exists()


def test_declared_artifact_directory_copied_on_failure(tmp_path):
    code, instance, _ = lifecycle.test_profile(
        _profile(
            tmp_path,
            artifact_paths=("test-results",),
            command=(
                "bash",
                "-c",
                "mkdir -p test-results && echo report > test-results/report.html; exit 2",
            ),
        )
    )
    assert code == 2
    kept = artifacts_path(instance.id) / "test-results" / "report.html"
    assert kept.read_text(encoding="utf-8").strip() == "report"


def test_artifact_path_escaping_the_stand_is_ignored(tmp_path):
    code, instance, _ = lifecycle.test_profile(
        _profile(
            tmp_path,
            artifact_paths=("../outside.txt",),
            command=("bash", "-c", "echo escape > ../outside.txt; exit 1"),
        )
    )
    assert code == 1
    assert not (artifacts_path(instance.id) / "outside.txt").exists()
    assert not (artifacts_path(instance.id).parent / "outside.txt").exists()


def test_failure_db_dump_collected(tmp_path, monkeypatch):
    from airlock.stands.backends.local import LocalBackend

    class DumpingBackend(LocalBackend):
        def dump_database(self, target):
            target.write_text("sql dump", encoding="utf-8")

    monkeypatch.setattr(
        lifecycle,
        "get_backend",
        lambda _name, profile, workdir: DumpingBackend(profile, workdir),
    )
    code, instance, _ = lifecycle.test_profile(
        _profile(
            tmp_path,
            command=("bash", "-c", "exit 1"),
            dump_db="on-failure",
        )
    )
    assert code == 1
    assert (artifacts_path(instance.id) / "database.sql").read_text(encoding="utf-8") == "sql dump"


def test_db_dump_skipped_on_success_with_on_failure_policy(tmp_path, monkeypatch):
    from airlock.stands.backends.local import LocalBackend

    class DumpingBackend(LocalBackend):
        def dump_database(self, target):
            target.write_text("sql dump", encoding="utf-8")

    monkeypatch.setattr(
        lifecycle,
        "get_backend",
        lambda _name, profile, workdir: DumpingBackend(profile, workdir),
    )
    code, instance, _ = lifecycle.test_profile(
        _profile(tmp_path, dump_db="on-failure", keep_artifacts="always")
    )
    assert code == 0
    assert not (artifacts_path(instance.id) / "database.sql").exists()


# --- persistent stands ----------------------------------------------------------------

def test_up_ready_run_down_cycle(tmp_path):
    instance = create_stand(_profile(tmp_path))
    assert instance.state is StandState.READY
    workdir = Path(instance.workdir)
    assert (workdir / "home").is_dir()
    assert (workdir / "logs").is_dir()

    result = run_on_stand(instance, _profile(tmp_path))
    assert result.exit_code == 0
    assert instance.runs == 1
    assert instance.state is StandState.READY

    run_on_stand(instance, _profile(tmp_path))
    assert instance.runs == 2

    destroy_stand(instance.id)
    assert not workdir.exists()
    assert read_record(instance.id).state is StandState.DESTROYED

    # Idempotent: destroying again is a no-op.
    destroy_stand(instance.id)
    assert read_record(instance.id).state is StandState.DESTROYED


def test_create_with_explicit_id(tmp_path):
    instance = create_stand(_profile(tmp_path), stand_id="prof-fixed-id")
    assert instance.id == "prof-fixed-id"
    destroy_stand(instance.id)


def test_create_rejects_duplicate_id(tmp_path):
    create_stand(_profile(tmp_path), stand_id="prof-dup")
    with pytest.raises(ProfileError, match="already in use"):
        create_stand(_profile(tmp_path), stand_id="prof-dup")
    destroy_stand("prof-dup")


def test_create_rejects_invalid_id(tmp_path):
    with pytest.raises(ProfileError, match="invalid stand id"):
        create_stand(_profile(tmp_path), stand_id="Bad Id!")


def test_run_on_non_ready_stand_rejected(tmp_path):
    instance = create_stand(_profile(tmp_path))
    destroy_stand(instance.id)
    destroyed_record = read_record(instance.id)
    with pytest.raises(ProfileError, match="not ready"):
        run_on_stand(destroyed_record, _profile(tmp_path))


# --- source copying -------------------------------------------------------------------

def test_source_copied_without_git_dir(tmp_path):
    src = tmp_path / "src"
    (src / ".git").mkdir(parents=True)
    (src / "main.py").write_text("print(1)\n", encoding="utf-8")
    instance = create_stand(_profile(tmp_path, source_path=src))
    workdir = Path(instance.workdir)
    assert (workdir / "main.py").is_file()
    assert not (workdir / ".git").exists()
    destroy_stand(instance.id)


def test_source_copied_with_git_dir_when_include_git_enabled(tmp_path):
    src = tmp_path / "src"
    (src / ".git" / "objects" / "pack").mkdir(parents=True)
    pack_file = src / ".git" / "objects" / "pack" / "pack-123.idx"
    pack_file.write_text("pack", encoding="utf-8")
    pack_file.chmod(0o444)
    (src / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (src / "main.py").write_text("print(1)\n", encoding="utf-8")

    instance = create_stand(_profile(tmp_path, source_path=src, source_include_git=True))
    workdir = Path(instance.workdir)
    try:
        assert (workdir / "main.py").is_file()
        assert (workdir / ".git" / "HEAD").is_file()
        assert not (workdir / ".git").is_symlink()
        # Isolated copy: writing inside the stand's .git does not affect source.
        (workdir / ".git" / "HEAD").write_text("ref: refs/heads/stand\n", encoding="utf-8")
        assert "main" in (src / ".git" / "HEAD").read_text(encoding="utf-8")
    finally:
        pack_file.chmod(0o644)
        destroy_stand(instance.id)


def test_readonly_source_tree_copies_and_destroys_cleanly(tmp_path):
    src = tmp_path / "src"
    ro_dir = src / ".zwork" / "attachments" / "item-1"
    ro_dir.mkdir(parents=True)
    ro_file = ro_dir / "note.txt"
    ro_file.write_text("immutable", encoding="utf-8")
    ro_file.chmod(0o444)
    ro_dir.chmod(0o555)
    (src / ".zwork" / "attachments").chmod(0o555)

    try:
        code, instance, cleanup_failed = lifecycle.test_profile(
            _profile(
                tmp_path,
                source_path=src,
                command=("bash", "-c", "test -f .zwork/attachments/item-1/note.txt"),
            )
        )
        assert code == 0
        assert cleanup_failed is False
        assert not Path(instance.workdir).exists()
        assert read_record(instance.id).state is StandState.DESTROYED
    finally:
        (src / ".zwork" / "attachments").chmod(0o755)
        ro_dir.chmod(0o755)
        ro_file.chmod(0o644)


def test_rmtree_resilient_removes_readonly_tree(tmp_path):
    from airlock.stands.backends.local import rmtree_resilient

    root = tmp_path / "ro-tree"
    inner = root / "sub"
    inner.mkdir(parents=True)
    f = inner / "locked.txt"
    f.write_text("locked", encoding="utf-8")
    f.chmod(0o444)
    inner.chmod(0o555)
    root.chmod(0o555)

    rmtree_resilient(root)
    assert not root.exists()


def test_missing_source_fails_and_cleans_up(tmp_path):
    with pytest.raises(BackendError, match="source.path"):
        create_stand(_profile(tmp_path, source_path=tmp_path / "absent"))
    records = list(meta_root().iterdir())
    assert len(records) == 1
    record = read_record(records[0].name)
    assert record.state is StandState.FAILED
    assert list(_work_root(tmp_path).iterdir()) == []


# --- seed ------------------------------------------------------------------------------

def test_seed_runs_before_ready(tmp_path):
    marker = tmp_path / "seeded"
    profile = _profile(
        tmp_path,
        seed_command=("bash", "-c", f"touch {marker}; echo seeded"),
    )
    instance = create_stand(profile)
    assert instance.state is StandState.READY
    assert marker.is_file()
    seed_log = Path(instance.workdir) / "logs" / "seed.log"
    assert "seeded" in seed_log.read_text(encoding="utf-8")
    destroy_stand(instance.id)


def test_seed_failure_fails_stand_and_cleans_up(tmp_path):
    profile = _profile(tmp_path, seed_command=("bash", "-c", "exit 5"))
    with pytest.raises(BackendError, match="seed command failed"):
        create_stand(profile)
    records = list(meta_root().iterdir())
    record = read_record(records[0].name)
    assert record.state is StandState.FAILED
    assert list(_work_root(tmp_path).iterdir()) == []


# --- stale / orphan handling -------------------------------------------------------------

def test_missing_workdir_detected_on_run(tmp_path):
    instance = create_stand(_profile(tmp_path))
    shutil.rmtree(instance.workdir)
    with pytest.raises(BackendError, match="working directory is missing"):
        run_on_stand(instance, _profile(tmp_path))


def test_destroy_repairs_stale_stand(tmp_path):
    instance = create_stand(_profile(tmp_path))
    workdir = Path(instance.workdir)
    record = read_record(instance.id)
    record.state = StandState.RUNNING
    write_record(record)

    shutil.rmtree(workdir)
    # Doctor would flag this as stale; down repairs it.
    destroy_stand(instance.id)
    assert read_record(instance.id).state is StandState.DESTROYED


def test_cleanup_failure_marks_orphan_then_repairs(tmp_path, monkeypatch):
    instance = create_stand(_profile(tmp_path))
    workdir = Path(instance.workdir)

    real_rmtree = lifecycle.shutil.rmtree

    def failing_rmtree(path, *args, **kwargs):
        if str(path) == str(workdir):
            raise OSError("disk on fire")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(lifecycle.shutil, "rmtree", failing_rmtree)
    with pytest.raises(BackendError, match="remove manually: rm -rf"):
        destroy_stand(instance.id)
    record = read_record(instance.id)
    assert record.state is StandState.ORPHAN

    # Restore only rmtree (monkeypatch.undo() would also undo the fake HOME).
    monkeypatch.setattr(lifecycle.shutil, "rmtree", real_rmtree)
    destroy_stand(instance.id)
    assert read_record(instance.id).state is StandState.DESTROYED


def test_cleanup_failure_does_not_mask_test_result(tmp_path, monkeypatch):
    def failing_destroy(stand_id, **kwargs):
        raise BackendError("cleanup exploded")

    monkeypatch.setattr(lifecycle, "destroy_stand", failing_destroy)
    code, instance, cleanup_failed = lifecycle.test_profile(_profile(tmp_path, command=("bash", "-c", "exit 9")))
    assert code == 9
    assert cleanup_failed is True


# --- signals -----------------------------------------------------------------------------

def test_sigterm_interrupts_run_and_cleans_up(tmp_path):
    timer = threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        code, instance, cleanup_failed = lifecycle.test_profile(
            _profile(tmp_path, command=("bash", "-c", "sleep 60"), timeout_seconds=60)
        )
    finally:
        timer.cancel()
    assert code == 130
    assert cleanup_failed is False
    assert not Path(instance.workdir).exists()
    record = read_record(instance.id)
    assert record.state is StandState.DESTROYED
    assert record.last_error and "interrupted" in record.last_error


# --- registry retention ------------------------------------------------------------------

def _terminal_record(stand_id: str, created_at: str) -> StandInstance:
    return StandInstance(
        id=stand_id,
        profile="bash",
        backend="local",
        state=StandState.DESTROYED,
        created_at=created_at,
        updated_at=created_at,
        workdir=f"/nowhere/{stand_id}",
    )


def test_destroy_rotates_terminal_records_fifo(tmp_path):
    for day in range(1, 4):
        write_record(_terminal_record(f"bash-old-{day}", f"2000-01-0{day}T00:00:00+00:00"))

    instance = create_stand(_profile(tmp_path))
    destroy_stand(instance.id)

    # The stand just destroyed is never deleted by its own cleanup.
    assert read_record(instance.id).state is StandState.DESTROYED
    # Newest terminal records: instance, old-3, old-2; old-1 was rotated out.
    assert read_record("bash-old-1") is None
    assert not (meta_root() / "bash-old-1").exists()
    assert read_record("bash-old-2") is not None
    assert read_record("bash-old-3") is not None


# --- interactive shell -------------------------------------------------------------------

def test_shell_holds_the_stand_lock_for_the_session(tmp_path, monkeypatch):
    profile = _profile(tmp_path)
    instance = create_stand(profile)
    seen = {}

    class FakeBackend:
        def shell(self, stand):
            seen["id"] = stand.id
            seen["busy"] = not lock_is_free(stand.id)
            return 0

    real_get_backend = lifecycle.get_backend
    monkeypatch.setattr(lifecycle, "get_backend", lambda *_a, **_kw: FakeBackend())

    assert shell_on_stand(instance, profile) == 0
    assert seen == {"id": instance.id, "busy": True}
    assert lock_is_free(instance.id)  # released after the session

    monkeypatch.setattr(lifecycle, "get_backend", real_get_backend)
    destroy_stand(instance.id)


"""Tests for airlock.stands.registry: record persistence, roots, listing,
per-stand locks and work-root scans.

The fake-home fixture keeps everything under tmp_path; the real
~/.local/share/airlock/stands and the default work root are never
touched.
"""

import fcntl
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from airlock.stands.models import ProfileError, StandError, StandInstance, StandState
from airlock.stands.registry import (
    DEFAULT_KEEP_RECORDS,
    artifacts_dir,
    default_work_root,
    format_age,
    format_stand_table,
    list_records,
    lock_is_free,
    meta_root,
    new_stand_id,
    prune_candidates,
    prune_terminal_records,
    read_record,
    record_path,
    stand_lock,
    unrecorded_workdirs,
    work_root,
    write_record,
)


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AIRLOCK_STAND_ROOT", str(tmp_path / "stands"))
    return home


def _instance(stand_id: str, created_at: str, state: StandState = StandState.READY) -> StandInstance:
    return StandInstance(
        id=stand_id,
        profile="bash",
        backend="local",
        state=state,
        created_at=created_at,
        updated_at=created_at,
        workdir=f"/nowhere/{stand_id}",
    )


# --- paths --------------------------------------------------------------------------

def test_meta_root_under_fake_home(fake_home):
    root = meta_root()
    assert root == fake_home / ".local" / "share" / "airlock" / "stands"
    assert root.is_dir()


def test_work_root_default_and_env_override(monkeypatch):
    monkeypatch.delenv("AIRLOCK_STAND_ROOT", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    assert work_root() == Path.home() / ".cache" / "airlock" / "stands"
    monkeypatch.setenv("XDG_CACHE_HOME", "/var/cache/me")
    assert work_root() == Path("/var/cache/me/airlock/stands")
    monkeypatch.setenv("AIRLOCK_STAND_ROOT", "/tmp/alt-stands")
    assert work_root() == Path("/tmp/alt-stands")


def test_default_work_root_honours_home(monkeypatch):
    monkeypatch.delenv("AIRLOCK_STAND_ROOT", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    assert default_work_root().is_relative_to(Path.home())


def test_artifacts_dir_created(fake_home):
    path = artifacts_dir("abc")
    assert path == fake_home / ".local" / "share" / "airlock" / "stands" / "abc" / "artifacts"
    assert path.is_dir()


# --- ids ----------------------------------------------------------------------------

def test_new_stand_id_shape_and_uniqueness(fake_home):
    first = new_stand_id("bash")
    assert first.startswith("bash-")
    assert new_stand_id("bash") != first


def test_new_stand_id_rejects_unsafe_profile_name(fake_home):
    from airlock.stands.models import ProfileError

    with pytest.raises(ProfileError):
        new_stand_id("Bad Profile")


# --- records ------------------------------------------------------------------------

def test_record_roundtrip(fake_home):
    instance = _instance("bash-20261201_120000-ab12", "2026-12-01T12:00:00+00:00")
    instance.exit_code = 3
    instance.runs = 2
    instance.last_error = "boom"
    instance.profile_source = "/tmp/prof.toml"
    write_record(instance)

    loaded = read_record("bash-20261201_120000-ab12")
    assert loaded == instance
    assert record_path("bash-20261201_120000-ab12").is_file()


def test_record_atomic_write_leaves_no_tmp(fake_home):
    write_record(_instance("bash-x", "2026-12-01T12:00:00+00:00"))
    assert not (record_path("bash-x").parent / "stand.json.tmp").exists()


def test_read_missing_record(fake_home):
    assert read_record("absent") is None


def test_corrupt_record_becomes_corrupt_marker(fake_home):
    path = record_path("broken")
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    record = read_record("broken")
    assert record.state is StandState.CORRUPT
    assert record.last_error and "corrupt" in record.last_error


def test_record_with_unknown_state_is_corrupt_marker(fake_home):
    path = record_path("weird")
    path.parent.mkdir(parents=True)
    path.write_text('{"id": "weird", "profile": "p", "backend": "local", '
                    '"state": "quantum", "created_at": "t", "updated_at": "t", '
                    '"workdir": "/x"}', encoding="utf-8")
    record = read_record("weird")
    assert record.state is StandState.CORRUPT


def test_from_dict_missing_field_raises():
    with pytest.raises(StandError):
        StandInstance.from_dict({"id": "x"})


# --- listing ------------------------------------------------------------------------

def test_list_records_newest_first(fake_home):
    write_record(_instance("a-old", "2026-12-01T10:00:00+00:00"))
    write_record(_instance("b-new", "2026-12-01T11:00:00+00:00"))
    ids = [r.id for r in list_records()]
    assert ids == ["b-new", "a-old"]


def test_list_records_skips_directories_without_record(fake_home):
    (meta_root() / "not-a-stand").mkdir()
    assert list_records() == []


def test_list_records_includes_corrupt(fake_home):
    path = record_path("broken")
    path.parent.mkdir(parents=True)
    path.write_text("nope", encoding="utf-8")
    records = list_records()
    assert [r.state for r in records] == [StandState.CORRUPT]


# --- formatting ---------------------------------------------------------------------

_NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)


def _created(**delta) -> str:
    return (_NOW - timedelta(**delta)).isoformat(timespec="seconds")


@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        (dict(seconds=37), "37s"),
        (dict(minutes=12), "12m"),
        (dict(hours=3, minutes=12), "3h12m"),
        (dict(hours=49), "2d"),
    ],
)
def test_format_age(delta, expected):
    assert format_age(_created(**delta), now=_NOW) == expected


def test_format_age_bad_timestamp():
    assert format_age("not-a-date") == "unknown"


def test_format_stand_table(fake_home):
    write_record(_instance("bash-1", _created(minutes=1)))
    table = format_stand_table(list_records(), now=_NOW)
    for header in ("Profile", "ID", "State", "URL", "Age", "Directory"):
        assert header in table
    assert "bash-1" in table
    assert "(removed)" in table  # workdir /nowhere/bash-1 does not exist


# --- locks --------------------------------------------------------------------------

def _foreign_lock(stand_id: str) -> int:
    """Simulate another process holding the lock: flock a fresh fd directly.

    flock conflicts are per open file description, so a second fd in this
    process conflicts with the one `stand_lock` opens — same kernel behavior
    as a real second process.
    """
    path = meta_root() / stand_id / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def test_stand_lock_is_reentrant(fake_home):
    with stand_lock("abc"):
        # Nested acquisition must not deadlock or fail.
        with stand_lock("abc"):
            assert not lock_is_free("abc")
        assert not lock_is_free("abc")
    assert lock_is_free("abc")


def test_stand_lock_conflicts_with_other_holder(fake_home):
    fd = _foreign_lock("abc")
    try:
        assert not lock_is_free("abc")
        with pytest.raises(ProfileError, match="locked by another process"):
            with stand_lock("abc"):
                pass
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert lock_is_free("abc")


def test_lock_is_free_without_lock_file(fake_home):
    assert lock_is_free("never-created")


# --- work-root scan -------------------------------------------------------------------

def test_unrecorded_workdirs_lists_only_unknown_dirs(fake_home):
    write_record(_instance("bash-known", "2026-12-01T12:00:00+00:00"))
    root = work_root()
    root.mkdir(parents=True)
    known_dir = root / "bash-known"
    known_dir.mkdir()
    stray = root / "bash-stray"
    stray.mkdir()
    (root / "file.txt").write_text("not a dir", encoding="utf-8")

    assert unrecorded_workdirs() == [stray]

    known_dir.rmdir()
    stray.rmdir()
    (root / "file.txt").unlink()


# --- retention ------------------------------------------------------------------------

def _write_terminal(stand_id: str, day: int, state: StandState = StandState.DESTROYED):
    write_record(_instance(stand_id, f"2026-12-{day:02d}T12:00:00+00:00", state))


def test_prune_candidates_keeps_newest_terminal_records(fake_home):
    for day in range(1, 6):
        _write_terminal(f"bash-old-{day}", day)
    _write_terminal("bash-failed", 6, StandState.FAILED)
    write_record(_instance("bash-ready", "2026-12-07T12:00:00+00:00"))
    write_record(_instance("bash-running", "2026-12-08T12:00:00+00:00", StandState.RUNNING))

    candidates = prune_candidates(list_records())

    # Newest terminal first: failed(6), old-5, old-4. The rest are FIFO.
    assert [record.id for record in candidates] == [
        "bash-old-3", "bash-old-2", "bash-old-1",
    ]
    assert DEFAULT_KEEP_RECORDS == 3


def test_prune_terminal_records_deletes_metadata_and_keeps_non_terminal(fake_home):
    for day in range(1, 5):
        _write_terminal(f"bash-old-{day}", day)
    write_record(_instance("bash-ready", "2026-12-05T12:00:00+00:00"))

    deleted = prune_terminal_records()

    assert deleted == ["bash-old-1"]
    assert read_record("bash-old-1") is None
    assert not (meta_root() / "bash-old-1").exists()
    for day in (2, 3, 4):
        assert read_record(f"bash-old-{day}").state is StandState.DESTROYED
    assert read_record("bash-ready").state is StandState.READY


def test_prune_terminal_records_skips_live_lock_and_exclusions(fake_home):
    for day in range(1, 5):
        _write_terminal(f"bash-old-{day}", day)

    fd = _foreign_lock("bash-old-1")
    try:
        assert prune_terminal_records() == []  # busy record is not deleted
        assert read_record("bash-old-1") is not None
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    assert prune_terminal_records(exclude={"bash-old-1"}) == []
    assert prune_terminal_records() == ["bash-old-1"]


def test_prune_candidates_zero_keep_and_validation(fake_home):
    _write_terminal("bash-a", 1)
    assert [r.id for r in prune_candidates(list_records(), keep=0)] == ["bash-a"]
    with pytest.raises(ValueError):
        prune_candidates(list_records(), keep=-1)

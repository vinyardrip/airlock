"""Instance metadata: paths, `stand.json` read/write, listing, artifacts.

Layout (ROADMAP-STANDS.md §5):

- `~/.local/share/airlock/stands/<id>/stand.json` — instance record. The
  directory outlives the working directory so `stand list` / `stand doctor`
  can explain what happened to a run.
- `~/.local/share/airlock/stands/<id>/artifacts/` — logs, screenshots,
  traces preserved after a run.
- `${AIRLOCK_STAND_ROOT:-<XDG cache>/airlock/stands}/<id>/` — the
  disposable working directory (created/removed by the backend). The
  default is `~/.cache/airlock/stands` unless `XDG_CACHE_HOME` is set.

All roots are injectable (`home` parameter, `AIRLOCK_STAND_ROOT` env) so
tests never touch real user state. Records are written atomically
(tmp file + `os.replace`): a crash mid-write leaves the previous state.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from airlock.stands.models import (
    BackendError,
    ProfileError,
    StandError,
    StandInstance,
    StandState,
)
from airlock.stands.profiles import validate_profile_name

__all__ = [
    "meta_root",
    "default_work_root",
    "work_root",
    "record_path",
    "artifacts_dir",
    "artifacts_path",
    "new_stand_id",
    "write_record",
    "read_record",
    "delete_record",
    "list_records",
    "format_stand_table",
    "format_age",
    "stand_lock",
    "lock_is_free",
    "unrecorded_workdirs",
    "prune_candidates",
    "prune_terminal_records",
    "min_free_bytes",
    "free_disk_bytes",
    "ensure_disk_space",
]

# Phase 6 disk guard: refuse to create a stand below this much free space.
# Overridable with AIRLOCK_STAND_MIN_FREE_GB (0 disables the guard).
DEFAULT_MIN_FREE_BYTES = 1024**3

# Registry retention: keep this many newest destroyed/failed records; older
# metadata (and their artifacts) is disposable, like ck archives.
DEFAULT_KEEP_RECORDS = 3


def min_free_bytes() -> int:
    """Required free bytes, from AIRLOCK_STAND_MIN_FREE_GB (default 1 GiB)."""
    raw = os.environ.get("AIRLOCK_STAND_MIN_FREE_GB")
    if raw is None:
        return DEFAULT_MIN_FREE_BYTES
    try:
        gigabytes = float(raw)
    except ValueError as exc:
        raise ProfileError(
            f"AIRLOCK_STAND_MIN_FREE_GB must be a number, got {raw!r}"
        ) from exc
    if gigabytes < 0:
        raise ProfileError("AIRLOCK_STAND_MIN_FREE_GB must not be negative")
    return int(gigabytes * 1024**3)


def free_disk_bytes(path: Path) -> int:
    """Free bytes on the filesystem that will hold `path` (nearest ancestor)."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def ensure_disk_space(path: Path) -> None:
    """Raise BackendError when `path`'s filesystem is below the disk guard."""
    required = min_free_bytes()
    if required == 0:
        return
    free = free_disk_bytes(path)
    if free < required:
        raise BackendError(
            f"insufficient disk space for a stand: {free / 1024**3:.1f} GiB free "
            f"at {path}, need {required / 1024**3:.1f} GiB "
            "(override with AIRLOCK_STAND_MIN_FREE_GB; 0 disables the guard)"
        )


def meta_root(home: Path | None = None) -> Path:
    """Return the stand metadata root, creating it if missing."""
    root = (home or Path.home()) / ".local" / "share" / "airlock" / "stands"
    root.mkdir(parents=True, exist_ok=True)
    return root


def default_work_root() -> Path:
    """Return the default work root: `<XDG cache>/airlock/stands`.

    It lives under the user's home on purpose. The DDEV backend bind-mounts
    the workdir into containers, and some Docker setups (rootless daemons,
    daemons running in another mount namespace) do not see a `/tmp` path
    with the invoking user's ownership — the container then cannot write
    into `/var/www/html`. A home-based path is mapped consistently and is
    still disposable; set `AIRLOCK_STAND_ROOT` to override it.
    """
    cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(cache) if cache else Path.home() / ".cache"
    return base / "airlock" / "stands"


def work_root() -> Path:
    """Return the disposable working-directory root (no mkdir here)."""
    return Path(os.environ.get("AIRLOCK_STAND_ROOT") or default_work_root())


def record_dir(stand_id: str, home: Path | None = None) -> Path:
    return meta_root(home) / stand_id


def record_path(stand_id: str, home: Path | None = None) -> Path:
    return record_dir(stand_id, home) / "stand.json"


def artifacts_dir(stand_id: str, home: Path | None = None) -> Path:
    """Return (and create) the artifacts directory for a stand."""
    path = artifacts_path(stand_id, home)
    path.mkdir(parents=True, exist_ok=True)
    return path


def artifacts_path(stand_id: str, home: Path | None = None) -> Path:
    """Return the artifacts directory path without creating it."""
    return record_dir(stand_id, home) / "artifacts"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_stand_id(profile_name: str) -> str:
    """Return a unique stand id: `<profile>-<YYYYMMDD_HHMMSS>-<hex4>`.

    Same shape as sandbox ids (`%Y%m%d_%H%M%S`) plus a random suffix, so
    ids sort naturally and remain DDEV-safe (lowercase, digits, `-`/`_`).
    """
    name = validate_profile_name(profile_name)
    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    for _ in range(5):
        candidate = f"{name}-{now}-{uuid.uuid4().hex[:4]}"
        if not record_path(candidate).exists():
            return candidate
    raise ProfileError("could not allocate a unique stand id")


def write_record(instance: StandInstance, home: Path | None = None) -> None:
    """Atomically persist the instance record."""
    directory = record_dir(instance.id, home)
    directory.mkdir(parents=True, exist_ok=True)
    instance.updated_at = _utc_now()
    target = directory / "stand.json"
    tmp = directory / "stand.json.tmp"
    tmp.write_text(
        json.dumps(instance.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, target)


def read_record(stand_id: str, home: Path | None = None) -> StandInstance | None:
    """Read one record, or None when it does not exist."""
    path = record_path(stand_id, home)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return StandInstance.from_dict(data)
    except (json.JSONDecodeError, ValueError, StandError) as exc:
        # Unreadable records must not break listing; doctor reports them.
        now = _utc_now()
        return StandInstance(
            id=stand_id,
            profile="?",
            backend="?",
            state=StandState.CORRUPT,
            created_at=now,
            updated_at=now,
            workdir=str(work_root() / stand_id),
            last_error=f"corrupt stand.json: {exc}",
        )


def delete_record(stand_id: str, home: Path | None = None) -> None:
    """Remove the metadata directory (record + artifacts) entirely."""
    directory = record_dir(stand_id, home)
    if directory.exists():
        shutil.rmtree(directory)


# --- locking ----------------------------------------------------------------------

# Reentrancy within one process (flock on a second fd would deadlock): one
# open fd per stand plus a refcount. The OS releases the flock when the
# process dies (kill -9 included), which is what doctor/prune rely on.
_LOCKS: dict[str, tuple[int, int]] = {}


@contextlib.contextmanager
def stand_lock(stand_id: str, home: Path | None = None) -> Iterator[None]:
    """Exclusive per-stand lock; blocks concurrent lifecycle operations.

    Non-blocking: a second process (or a concurrent airlock run) gets a
    ProfileError naming the busy stand instead of hanging.
    """
    path = record_dir(stand_id, home) / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = _LOCKS.get(stand_id)
    if entry is None:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise ProfileError(
                f"stand {stand_id} is busy: locked by another process"
            ) from exc
        _LOCKS[stand_id] = (fd, 1)
    else:
        _LOCKS[stand_id] = (entry[0], entry[1] + 1)
    try:
        yield
    finally:
        fd, count = _LOCKS[stand_id]
        if count <= 1:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            del _LOCKS[stand_id]
        else:
            _LOCKS[stand_id] = (fd, count - 1)


def lock_is_free(stand_id: str, home: Path | None = None) -> bool:
    """True when no live process holds the stand's lock."""
    path = record_dir(stand_id, home) / "lock"
    if not path.exists():
        return True
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def unrecorded_workdirs(home: Path | None = None) -> list[Path]:
    """Working directories with no matching record (leftovers after a crash)."""
    root = work_root()
    if not root.is_dir():
        return []
    known = {r.id for r in list_records(home)}
    return sorted(d for d in root.iterdir() if d.is_dir() and d.name not in known)


def list_records(home: Path | None = None) -> list[StandInstance]:
    """All records, newest first; unreadable ones come back as CORRUPT."""
    root = meta_root(home)
    records: list[StandInstance] = []
    for entry in sorted(root.iterdir()):
        if not (entry / "stand.json").is_file():
            continue
        record = read_record(entry.name, home)
        if record is not None:
            records.append(record)
    records.sort(key=lambda r: (r.created_at, r.id), reverse=True)
    return records


def prune_candidates(
    records: list[StandInstance], keep: int = DEFAULT_KEEP_RECORDS
) -> list[StandInstance]:
    """Terminal records beyond the newest `keep` (FIFO retention policy).

    Only `destroyed` and `failed` records are eligible: `ready`/`running`
    stands (including `--keep` debugging) are never touched, and transitional
    states are owned by the lifecycle. The order matches `list_records`:
    newest `created_at` first, id as the tie-breaker.
    """
    if keep < 0:
        raise ValueError("keep must not be negative")
    terminal = [
        record
        for record in records
        if record.state in (StandState.DESTROYED, StandState.FAILED)
    ]
    terminal.sort(key=lambda r: (r.created_at, r.id), reverse=True)
    return terminal[keep:]


def prune_terminal_records(
    *,
    keep: int = DEFAULT_KEEP_RECORDS,
    home: Path | None = None,
    exclude: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Delete old terminal records; returns the ids actually removed.

    A record whose lock is held by a live operation is skipped, and so is
    anything in `exclude` (the stand the caller is currently reporting on).
    """
    deleted: list[str] = []
    for record in prune_candidates(list_records(home), keep):
        if record.id in exclude:
            continue
        try:
            with stand_lock(record.id, home):
                delete_record(record.id, home)
        except ProfileError:
            continue  # busy: a `down`/`run`/`logs` process owns it
        deleted.append(record.id)
    return deleted


def format_age(created_at: str, now: datetime | None = None) -> str:
    """Humanize an ISO timestamp: '37s', '12m', '3h12m', '4d'."""
    try:
        created = datetime.fromisoformat(created_at)
    except ValueError:
        return "unknown"
    if created.tzinfo is None:
        created = created.astimezone()
    delta = (now or datetime.now(created.tzinfo)) - created
    seconds = max(0, int(delta.total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h{minutes % 60:02d}m"
    return f"{seconds // 86400}d"


def format_stand_table(records: list[StandInstance], now: datetime | None = None) -> str:
    """Aligned table: Profile, ID, State, URL, Age, Directory."""
    headers = ("Profile", "ID", "State", "URL", "Age", "Directory")
    rows = [
        (
            record.profile,
            record.id,
            record.state.value,
            record.url or "-",
            format_age(record.created_at, now),
            record.workdir if Path(record.workdir).exists() else "(removed)",
        )
        for record in records
    ]
    widths = [
        max([len(header), *[len(row[col]) for row in rows]])
        for col, header in enumerate(headers)
    ]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths)).rstrip()]
    lines.append("  ".join("-" * w for w in widths))
    lines.extend(
        "  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip() for row in rows
    )
    return "\n".join(lines)

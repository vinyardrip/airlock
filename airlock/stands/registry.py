"""Instance metadata: paths, `stand.json` read/write, listing, artifacts.

Layout (ROADMAP-STANDS.md §5):

- `~/.local/share/airlock/stands/<id>/stand.json` — instance record. The
  directory outlives the working directory so `stand list` / `stand doctor`
  can explain what happened to a run.
- `~/.local/share/airlock/stands/<id>/artifacts/` — logs, screenshots,
  traces preserved after a run.
- `${AIRLOCK_STAND_ROOT:-/tmp/opencode/airlock/stands}/<id>/` — the
  disposable working directory (created/removed by the backend).

All roots are injectable (`home` parameter, `AIRLOCK_STAND_ROOT` env) so
tests never touch real user state. Records are written atomically
(tmp file + `os.replace`): a crash mid-write leaves the previous state.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from airlock.stands.models import (
    ProfileError,
    StandError,
    StandInstance,
    StandState,
)
from airlock.stands.profiles import validate_profile_name

__all__ = [
    "meta_root",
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
]

DEFAULT_WORK_ROOT = "/tmp/opencode/airlock/stands"


def meta_root(home: Path | None = None) -> Path:
    """Return the stand metadata root, creating it if missing."""
    root = (home or Path.home()) / ".local" / "share" / "airlock" / "stands"
    root.mkdir(parents=True, exist_ok=True)
    return root


def work_root() -> Path:
    """Return the disposable working-directory root (no mkdir here)."""
    return Path(os.environ.get("AIRLOCK_STAND_ROOT") or DEFAULT_WORK_ROOT)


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

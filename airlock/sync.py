"""Sync canon to consumer directories.

After `airlock merge` + `git push`, the `airlock sync` command copies
the canon (current project) to all configured consumer paths. This keeps
dependent projects (e.g., grand-mebel) up to date with canonical changes.

Configuration lives in `.airlock/config.toml`:

    [consumers]
    paths = [
        "~/projects/work/php/grand-mebel/backend/wp-content/mu-plugins/cfs_next",
    ]

The sync is a simple directory copy (rsync-like), excluding `.git/` and
other development artifacts from the canon.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[import-not-found,no-redef]

from airlock.project import detect_project_root

AIRLOCK_DIR = ".airlock"
CONFIG_FILE = "config.toml"

# Files/dirs excluded from sync (not needed in consumers)
SYNC_EXCLUDE = {
    ".git",
    ".airlock",
    ".ck",
    ".dpx",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "node_modules",
    ".sandbox",
    "*.pyc",
    "*.pyo",
}


class SyncError(Exception):
    """Sync operation failed."""


def _expand_path(path: str) -> Path:
    """Expand ~ and resolve path."""
    return Path(os.path.expanduser(path)).resolve()


def _airlock_dir(root: Path) -> Path:
    """Return .airlock directory path."""
    return root / AIRLOCK_DIR


def _config_path(root: Path) -> Path:
    """Return config.toml path."""
    return _airlock_dir(root) / CONFIG_FILE


def has_airlock_config(root: Path) -> bool:
    """Check if .airlock/config.toml exists."""
    return _config_path(root).is_file()


def read_config(root: Path) -> dict:
    """Read and parse .airlock/config.toml."""
    config_file = _config_path(root)
    if not config_file.is_file():
        return {}
    try:
        return tomllib.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise SyncError(f"Failed to read {config_file}: {e}") from e


def get_consumers(root: Path) -> list[Path]:
    """Get list of consumer paths from config."""
    config = read_config(root)
    consumers = config.get("consumers", {})
    paths = consumers.get("paths", [])
    if not isinstance(paths, list):
        raise SyncError(f"consumers.paths must be a list, got {type(paths).__name__}")
    return [_expand_path(p) for p in paths]


def init_airlock_config(root: Path, *, interactive: bool = True) -> bool:
    """Initialize .airlock/config.toml with confirmation.

    Returns True if config was created, False if aborted.
    """
    airlock_dir = _airlock_dir(root)
    config_file = _config_path(root)

    if config_file.exists():
        return True  # Already initialized

    if interactive:
        print(f"[!] No {AIRLOCK_DIR}/ found in {root.name}.", file=sys.stderr)
        print(f"    Initialize airlock project here? [y/N]: ", end="", file=sys.stderr, flush=True)
        answer = sys.stdin.readline().strip().lower()
        if answer not in ("y", "yes"):
            print("[i] Aborted.", file=sys.stderr)
            return False

    airlock_dir.mkdir(parents=True, exist_ok=True)
    config_file.write_text(
        """\
# Airlock project configuration
# https://github.com/vinyardrip/airlock

[consumers]
# Paths where this canon is deployed.
# airlock sync copies canon → each consumer after push.
# Example:
# paths = [
#     "~/projects/work/php/grand-mebel/backend/wp-content/mu-plugins/cfs_next",
# ]
paths = []
""",
        encoding="utf-8",
    )
    print(f"[ok] Created {config_file.relative_to(root)}", file=sys.stderr)
    return True


def _should_exclude(name: str) -> bool:
    """Check if file/dir should be excluded from sync."""
    if name in SYNC_EXCLUDE:
        return True
    # Check glob patterns
    for pattern in SYNC_EXCLUDE:
        if pattern.startswith("*") and name.endswith(pattern[1:]):
            return True
    return False


def _sync_directory(src: Path, dst: Path, *, dry_run: bool = False) -> tuple[int, int]:
    """Sync source directory to destination.

    Returns (files_copied, files_removed).
    """
    files_copied = 0
    files_removed = 0

    # Collect source files
    src_files: dict[Path, Path] = {}
    for root, dirs, files in os.walk(src):
        # Filter excluded directories in-place
        dirs[:] = [d for d in dirs if not _should_exclude(d)]
        
        rel_root = Path(root).relative_to(src)
        for f in files:
            if _should_exclude(f):
                continue
            rel_path = rel_root / f
            src_files[rel_path] = Path(root) / f

    # Sync files
    for rel_path, src_file in src_files.items():
        dst_file = dst / rel_path
        
        # Check if file needs update
        needs_update = True
        if dst_file.exists():
            try:
                src_stat = src_file.stat()
                dst_stat = dst_file.stat()
                # Same size and mtime (within 1 sec tolerance)
                if (src_stat.st_size == dst_stat.st_size and
                    abs(src_stat.st_mtime - dst_stat.st_mtime) < 1):
                    needs_update = False
            except OSError:
                pass

        if needs_update:
            if not dry_run:
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)
            files_copied += 1

    # Remove files that don't exist in source
    if dst.exists():
        dst_files: set[Path] = set()
        for root, dirs, files in os.walk(dst):
            # Filter excluded directories
            dirs[:] = [d for d in dirs if not _should_exclude(d)]
            
            rel_root = Path(root).relative_to(dst)
            for f in files:
                if _should_exclude(f):
                    continue
                dst_files.add(rel_root / f)

        stale = dst_files - set(src_files.keys())
        for rel_path in stale:
            if not dry_run:
                (dst / rel_path).unlink()
            files_removed += 1

        # Remove empty directories
        if not dry_run:
            for root, dirs, files in os.walk(dst, topdown=False):
                for d in dirs:
                    dir_path = Path(root) / d
                    try:
                        if not any(dir_path.iterdir()):
                            dir_path.rmdir()
                    except OSError:
                        pass

    return files_copied, files_removed


def sync_to_consumers(
    root: Path | None = None,
    *,
    dry_run: bool = False,
    verbose: bool = False,
) -> int:
    """Sync canon to all configured consumers.

    Returns 0 on success, 1 on error.
    """
    if root is None:
        root = detect_project_root()
        if root is None:
            print("[err] Cannot detect project root.", file=sys.stderr)
            return 1

    if not has_airlock_config(root):
        print(f"[err] No {AIRLOCK_DIR}/{CONFIG_FILE} found.", file=sys.stderr)
        print(f"      Run 'airlock enter' to initialize.", file=sys.stderr)
        return 1

    try:
        consumers = get_consumers(root)
    except SyncError as e:
        print(f"[err] {e}", file=sys.stderr)
        return 1

    if not consumers:
        print(f"[i] No consumers configured in {AIRLOCK_DIR}/{CONFIG_FILE}.", file=sys.stderr)
        print(f"    Add paths to [consumers].paths to enable sync.", file=sys.stderr)
        return 0

    # Check all consumers exist or can be created
    errors = []
    for consumer in consumers:
        parent = consumer.parent
        if not parent.exists():
            errors.append(f"Parent directory does not exist: {parent}")

    if errors:
        print("[err] Cannot sync to some consumers:", file=sys.stderr)
        for e in errors:
            print(f"      - {e}", file=sys.stderr)
        return 1

    # Sync to each consumer
    total_copied = 0
    total_removed = 0
    action = "Would sync" if dry_run else "Syncing"

    for consumer in consumers:
        if verbose or dry_run:
            print(f"[i] {action}: {root.name} → {consumer}")

        try:
            copied, removed = _sync_directory(root, consumer, dry_run=dry_run)
            total_copied += copied
            total_removed += removed
            
            if verbose or dry_run:
                print(f"    {copied} file(s) copied, {removed} file(s) removed")
        except OSError as e:
            print(f"[err] Failed to sync to {consumer}: {e}", file=sys.stderr)
            return 1

    if dry_run:
        print(f"\n[i] Dry run: {total_copied} file(s) would be copied, "
              f"{total_removed} file(s) would be removed.")
    else:
        print(f"[ok] Synced to {len(consumers)} consumer(s): "
              f"{total_copied} file(s) copied, {total_removed} file(s) removed.")

    return 0

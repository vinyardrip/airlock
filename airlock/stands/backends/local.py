"""Local backend: a disposable working directory and the local toolchain.

No Docker, no servers: `prepare` builds a clean tree — filtered copy of the
profile's `source.path` when declared, plus `home/` (stand-local HOME) and
`logs/` inside the working directory. The working directory itself lives
under `${AIRLOCK_STAND_ROOT:-~/.cache/airlock/stands}/<id>/`, outside
any project tree.

Copies, never symlinks: the test command must not be able to write back
into the source checkout (ROADMAP-STANDS.md §6).
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from airlock.stands.backends.base import Backend, run_interactive
from airlock.stands.models import BackendError, STAGING_ARTIFACTS_DIRNAME, StandInstance
from airlock.stands.runner import build_env

__all__ = ["LocalBackend", "DEFAULT_EXCLUDES", "rmtree_resilient"]

# Always excluded from source copies; profile `exclude` entries are added on.
# `.git` stays excluded unless the profile opts in with `[source].include_git = true`.
DEFAULT_EXCLUDES = (
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "dist",
    "playwright-report",
    ".pytest_cache",
)


def rmtree_resilient(path: Path) -> None:
    """Remove a directory tree, adding owner write/exec bits on PermissionError.

    Source copies can legitimately contain read-only files or directories
    (e.g. git pack files or immutable attachment stores `dr-xr-xr-x` / `-r--r--r--`).
    Without making the parent directory writable/executable and the target
    writable, `shutil.rmtree` raises `PermissionError` and orphans the stand.
    """
    def _chmod_and_retry(func, target: str, _exc: BaseException) -> None:
        target_path = Path(target)
        parent = target_path.parent
        try:
            if parent.exists():
                parent_mode = parent.stat().st_mode
                os.chmod(parent, parent_mode | stat.S_IWUSR | stat.S_IXUSR)
        except OSError:
            pass
        try:
            if target_path.exists() and not target_path.is_symlink():
                mode = target_path.stat().st_mode
                extra = stat.S_IWUSR | (stat.S_IXUSR if target_path.is_dir() else 0)
                os.chmod(target_path, mode | extra)
        except OSError:
            pass
        func(target)

    shutil.rmtree(path, onexc=_chmod_and_retry)


def _make_tree_writable(root: Path) -> None:
    """Ensure copied directories/files have owner write/exec bits.

    `shutil.copytree` preserves source permissions; a read-only directory
    (`0o555`) or file (`0o444`) from a source repo (e.g. `.zwork/attachments`
    or `.git/objects/pack`) would otherwise break later copy/write/cleanup.
    """
    for dirpath, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
        current = Path(dirpath)
        for name in filenames:
            entry = current / name
            if not entry.is_symlink():
                try:
                    mode = entry.stat().st_mode
                    if not (mode & stat.S_IWUSR):
                        os.chmod(entry, mode | stat.S_IWUSR)
                except OSError:
                    pass
        for name in dirnames:
            entry = current / name
            if not entry.is_symlink():
                try:
                    mode = entry.stat().st_mode
                    needed = stat.S_IWUSR | stat.S_IXUSR
                    if (mode & needed) != needed:
                        os.chmod(entry, mode | needed)
                except OSError:
                    pass


class LocalBackend(Backend):
    name = "local"

    def prepare(self) -> None:
        try:
            self.workdir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BackendError(
                f"cannot create stand working directory {self.workdir}: {exc}"
            ) from exc
        if self.profile.source_path is not None:
            self._copy_source(self.profile.source_path)
        (self.workdir / "home").mkdir(exist_ok=True)
        (self.workdir / "logs").mkdir(exist_ok=True)
        (self.workdir / STAGING_ARTIFACTS_DIRNAME).mkdir(exist_ok=True)

    def _copy_source(self, source: Path) -> None:
        if not source.is_dir():
            raise BackendError(f"source.path does not exist or is not a directory: {source}")
        default_excludes = (
            tuple(e for e in DEFAULT_EXCLUDES if e != ".git")
            if self.profile.source_include_git
            else DEFAULT_EXCLUDES
        )
        ignore = shutil.ignore_patterns(*self.profile.source_exclude, *default_excludes)
        try:
            shutil.copytree(
                source,
                self.workdir,
                ignore=ignore,
                symlinks=True,
                dirs_exist_ok=True,
            )
            _make_tree_writable(self.workdir)
        except (OSError, shutil.Error) as exc:
            raise BackendError(f"cannot copy source {source} into the stand: {exc}") from exc

    def start(self) -> None:
        # Nothing to start: the local toolchain is invoked directly by the
        # runner in the working directory.
        return

    def stop(self, force: bool = False) -> None:
        return

    def shell(self, instance: StandInstance) -> int:
        """Open the user's shell in the stand workdir with the test env.

        The allowlisted environment keeps secrets and the real HOME out of
        the session; only the shell executable is taken from the caller.
        """
        env = build_env(self.profile, instance, self.workdir)
        shell = os.environ.get("SHELL") or "bash"
        env["SHELL"] = shell
        return run_interactive([shell], cwd=self.workdir, env=env)

    def url(self) -> str | None:
        return None

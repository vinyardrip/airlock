"""Local backend: a disposable working directory and the local toolchain.

No Docker, no servers: `prepare` builds a clean tree — filtered copy of the
profile's `source.path` when declared, plus `home/` (stand-local HOME) and
`logs/` inside the working directory. The working directory itself lives
under `${AIRLOCK_STAND_ROOT:-/tmp/opencode/airlock/stands}/<id>/`, outside
any project tree.

Copies, never symlinks: the test command must not be able to write back
into the source checkout (ROADMAP-STANDS.md §6).
"""

from __future__ import annotations

import shutil
from pathlib import Path

from airlock.stands.backends.base import Backend
from airlock.stands.models import BackendError, STAGING_ARTIFACTS_DIRNAME

__all__ = ["LocalBackend", "DEFAULT_EXCLUDES"]

# Always excluded from source copies; profile `exclude` entries are added on.
DEFAULT_EXCLUDES = (
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "dist",
    "playwright-report",
    ".pytest_cache",
)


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
        ignore = shutil.ignore_patterns(*self.profile.source_exclude, *DEFAULT_EXCLUDES)
        try:
            shutil.copytree(source, self.workdir, ignore=ignore, dirs_exist_ok=True)
        except OSError as exc:
            raise BackendError(f"cannot copy source {source} into the stand: {exc}") from exc

    def start(self) -> None:
        # Nothing to start: the local toolchain is invoked directly by the
        # runner in the working directory.
        return

    def stop(self, force: bool = False) -> None:
        return

    def url(self) -> str | None:
        return None

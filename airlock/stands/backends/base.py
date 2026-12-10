"""Backend protocol: prepare/start/stop a stand's runtime.

A backend owns everything outside the state machine: creating the working
directory layout, bringing the runtime up (a local process tree or a DDEV
WordPress project) and tearing it down. The local backend has no server and
no `stop` action; the DDEV backend owns its project lifecycle here.
"""

from __future__ import annotations

import subprocess
from abc import ABC, abstractmethod
from pathlib import Path

from airlock.stands.models import BackendError, StandInstance, StandProfile

__all__ = ["Backend", "run_interactive"]


def run_interactive(
    cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None
) -> int:
    """Run an interactive child attached to the caller's stdio.

    Ctrl+C is handled by the child (it owns the terminal); the parent only
    translates the interrupted wait into the shell convention 130. Signal
    deaths are normalized to 128+N so the CLI can pass them through.
    """
    try:
        code = subprocess.call(cmd, cwd=cwd, env=env)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        raise BackendError(f"cannot start interactive shell {cmd[0]!r}: {exc}") from exc
    return 128 - code if code < 0 else code


class Backend(ABC):
    """One backend instance is bound to one stand (profile + workdir)."""

    name: str = "abstract"

    def __init__(self, profile: StandProfile, workdir: Path) -> None:
        self.profile = profile
        self.workdir = workdir

    @abstractmethod
    def prepare(self) -> None:
        """Create the working directory layout and copy sources in."""

    @abstractmethod
    def start(self) -> None:
        """Bring the runtime up. Idempotent within one stand."""

    @abstractmethod
    def stop(self, force: bool = False) -> None:
        """Tear the runtime down. Must tolerate being called after failures."""

    def dump_database(self, target: Path) -> None:
        """Write a database dump to `target` (best effort, database backends).

        Used by the failure-artifact path (`[artifacts].dump_db`). The base
        implementation is a no-op for backends without a database.
        """

    def shell(self, instance: StandInstance) -> int:
        """Open an interactive shell inside the stand's runtime.

        Returns the shell's exit code. Backends override this; the default
        refuses so a new backend cannot silently fall back to a real shell
        outside the stand.
        """
        raise BackendError(
            f"backend {self.name!r} does not support an interactive shell"
        )

    @abstractmethod
    def url(self) -> str | None:
        """Public URL of the stand runtime, or None when there is none."""

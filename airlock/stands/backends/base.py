"""Backend protocol: prepare/start/stop a stand's runtime.

A backend owns everything outside the state machine: creating the working
directory layout, bringing the runtime up (a local process tree or a DDEV
WordPress project) and tearing it down. The local backend has no server and
no `stop` action; the DDEV backend owns its project lifecycle here.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from airlock.stands.models import StandProfile

__all__ = ["Backend"]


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

    @abstractmethod
    def url(self) -> str | None:
        """Public URL of the stand runtime, or None when there is none."""

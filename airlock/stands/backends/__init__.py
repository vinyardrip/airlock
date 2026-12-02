"""Backends package: `get_backend` factory for stand runtimes."""

from __future__ import annotations

from pathlib import Path

from airlock.stands.backends.base import Backend
from airlock.stands.backends.ddev import DdevBackend
from airlock.stands.backends.local import LocalBackend
from airlock.stands.models import ProfileError, StandProfile

__all__ = ["get_backend"]

_BACKENDS: dict[str, type[Backend]] = {
    LocalBackend.name: LocalBackend,
    DdevBackend.name: DdevBackend,
}


def get_backend(name: str, profile: StandProfile, workdir: Path) -> Backend:
    backend_cls = _BACKENDS.get(name)
    if backend_cls is None:
        raise ProfileError(f"unknown backend {name!r} for stand {profile.name!r}")
    return backend_cls(profile, workdir)

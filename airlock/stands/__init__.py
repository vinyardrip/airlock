"""Disposable runtime stands for tests (`airlock stand`, ROADMAP-STANDS.md).

A stand is a short-lived, reproducible runtime environment: created for one
test run and destroyed afterwards, never touching the working project. The
sandbox isolates *code*; a stand isolates *runtime* (database, uploads,
ports, fixtures).

Phase 1 ships the skeleton with the local backend: profiles (TOML), the
instance registry, the runner (timeout, logs, env allowlist), the lifecycle
state machine with cleanup guarantees, and the CLI group. The DDEV backend,
fixtures, orphan pruning and the CI mode arrive in later phases — see
ROADMAP-STANDS.md §11 for the phase plan.
"""

from airlock.stands.models import (
    BackendError,
    ProfileError,
    RunResult,
    StandError,
    StandInstance,
    StandProfile,
    StandState,
)

__all__ = [
    "BackendError",
    "ProfileError",
    "RunResult",
    "StandError",
    "StandInstance",
    "StandProfile",
    "StandState",
]

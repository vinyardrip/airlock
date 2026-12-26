"""Data model for stands: profile, instance record, run result, states.

A stand is a disposable runtime environment for integration/e2e tests
(see ROADMAP-STANDS.md). This module holds the vocabulary shared by the
other `airlock.stands` modules:

- `StandProfile` — the declarative recipe loaded from TOML (backend, source,
  fixture, seed, test command, timeout, artifact policy).
- `StandInstance` — one created stand; the JSON record persisted to
  `~/.local/share/airlock/stands/<id>/stand.json`. The record outlives the
  working directory so `stand list` / `stand doctor` can explain what happened.
- `StandState` — the lifecycle state machine. `failed` marks a stand-level
  failure (backend, environment, interrupt): a *failing test command* is a
  result, not a stand failure — the instance still ends in `destroyed` with
  its exit code recorded.
- `RunResult` — outcome of one test-command execution.

Error hierarchy maps onto the CLI exit-code contract:

- `ProfileError` — usage/config problems → exit code 2.
- `BackendError` — environment/backend problems → exit code 3.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import NamedTuple

__all__ = [
    "StandError",
    "ProfileError",
    "BackendError",
    "StandState",
    "TRANSITIONS",
    "is_terminal",
    "StandProfile",
    "FixtureSpec",
    "StandInstance",
    "RunResult",
    "STAGING_ARTIFACTS_DIRNAME",
]


class StandError(Exception):
    """Base class for stand subsystem errors."""


class ProfileError(StandError):
    """Invalid profile, unknown id or other usage/config problem (exit 2)."""


class BackendError(StandError):
    """Environment or backend failure: missing tool, cleanup failure (exit 3)."""


# Workdir-relative staging directory the test command writes artifacts to
# (`AIRLOCK_STAND_ARTIFACTS`). The lifecycle copies it to the registry only
# when the profile's keep_artifacts policy allows.
STAGING_ARTIFACTS_DIRNAME = ".airlock-artifacts"


class StandState(str, Enum):
    CREATING = "creating"
    STARTING = "starting"
    SEEDING = "seeding"
    READY = "ready"
    RUNNING = "running"
    COLLECTING = "collecting"
    STOPPING = "stopping"
    DESTROYED = "destroyed"
    FAILED = "failed"
    ORPHAN = "orphan"
    # Registry-level marker for unparseable stand.json; not a machine state.
    CORRUPT = "corrupt"


# Allowed forward transitions. FAILED is reachable from every non-terminal
# state; the map lists only the "happy path" edges and `lifecycle` adds the
# failure edge. STOPPING may be entered from RUNNING (down during a run).
TRANSITIONS: dict[StandState, frozenset[StandState]] = {
    StandState.CREATING: frozenset({StandState.STARTING}),
    StandState.STARTING: frozenset({StandState.SEEDING, StandState.READY}),
    StandState.SEEDING: frozenset({StandState.READY}),
    StandState.READY: frozenset({StandState.RUNNING, StandState.STOPPING}),
    StandState.RUNNING: frozenset({StandState.COLLECTING, StandState.STOPPING}),
    StandState.COLLECTING: frozenset({StandState.READY, StandState.STOPPING}),
    StandState.STOPPING: frozenset({StandState.DESTROYED, StandState.ORPHAN}),
    # Repair paths: `stand down` may still destroy failed/orphaned stands —
    # the record outlives the working directory, so cleanup may be pending.
    StandState.FAILED: frozenset({StandState.STOPPING}),
    StandState.ORPHAN: frozenset({StandState.STOPPING}),
}

TERMINAL_STATES = frozenset(
    {StandState.DESTROYED, StandState.FAILED, StandState.ORPHAN}
)


def is_terminal(state: StandState) -> bool:
    return state in TERMINAL_STATES


@dataclass(frozen=True)
class FixtureSpec:
    """Pinned fixture paths a profile imports instead of a fresh install.

    Relative paths are resolved against the invocation directory at load
    time; absent fields default to the standard fixture directory
    (`~/.local/share/airlock/fixtures/<profile>/`), which is also where
    `airlock stand fixture build` writes. The manifest carries checksums
    and is mandatory for import.
    """

    db: Path
    uploads: Path
    manifest: Path
    plugins: Path


@dataclass(frozen=True)
class StandProfile:
    """Validated profile: what a stand runs and from where.

    `source_path` is resolved to an absolute path at load time (relative
    paths resolve against the invocation directory). `source_plugins` are
    WordPress plugin directories copied into `wp-content/mu-plugins/` by
    the ddev backend. `test_env` values are
    strings; secrets never go here — use `env_passthrough` names instead,
    which are read from the invocation environment at run time. `origin` is
    the TOML file the profile was loaded from, so `stand run <id>` can
    re-resolve file-based profiles later.
    """

    name: str
    backend: str
    timeout_seconds: int
    keep_artifacts: str  # "always" | "on-failure" | "never"
    source_path: Path | None
    source_exclude: tuple[str, ...]
    seed_command: tuple[str, ...] | None
    test_command: tuple[str, ...]
    test_env: dict[str, str] = field(default_factory=dict)
    env_passthrough: tuple[str, ...] = ()
    origin: Path | None = None
    source_plugins: tuple[Path, ...] = ()
    source_include_git: bool = False
    fixture: FixtureSpec | None = None
    artifact_paths: tuple[str, ...] = ()
    dump_db: str = "never"  # "always" | "on-failure" | "never"
    ddev_php: str | None = None  # optional [backend.ddev].php override
    ddev_project_type: str = "wordpress"  # [backend.ddev].project_type (or cms alias)
    ddev_docroot: str = ""  # [backend.ddev].docroot (empty = project root)


@dataclass
class StandInstance:
    """One created stand; serialized as `stand.json` (schema v1)."""

    id: str
    profile: str
    backend: str
    state: StandState
    created_at: str  # ISO 8601 UTC
    updated_at: str
    workdir: str
    url: str | None = None
    exit_code: int | None = None
    runs: int = 0
    last_error: str | None = None
    profile_source: str | None = None  # TOML file the profile came from

    def to_dict(self) -> dict:
        return {
            "v": 1,
            "id": self.id,
            "profile": self.profile,
            "backend": self.backend,
            "state": self.state.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "workdir": self.workdir,
            "url": self.url,
            "exit_code": self.exit_code,
            "runs": self.runs,
            "last_error": self.last_error,
            "profile_source": self.profile_source,
        }

    @classmethod
    def from_dict(cls, data: dict) -> StandInstance:
        try:
            return cls(
                id=data["id"],
                profile=data["profile"],
                backend=data["backend"],
                state=StandState(data["state"]),
                created_at=data["created_at"],
                updated_at=data["updated_at"],
                workdir=data["workdir"],
                url=data.get("url"),
                exit_code=data.get("exit_code"),
                runs=data.get("runs", 0),
                last_error=data.get("last_error"),
                profile_source=data.get("profile_source"),
            )
        except (KeyError, ValueError) as exc:
            raise StandError(f"corrupt stand record: missing/invalid field {exc}") from exc


class RunResult(NamedTuple):
    """Outcome of one test-command execution on a stand."""

    exit_code: int  # 124 on timeout (GNU timeout convention)
    timed_out: bool
    seconds: float
    log_path: Path

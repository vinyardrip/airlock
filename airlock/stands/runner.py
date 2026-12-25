"""Test-command execution: subprocess with timeout, run log, env allowlist.

Isolation contract (ROADMAP-STANDS.md §6):

- The environment is an allowlist (`PATH`, `TERM`, locale, `TZ`), not a copy
  of the invocation environment. `HOME` points inside the stand working
  directory, so tool caches and state cannot leak into the real home.
- Secrets reach the test command only through the profile's
  `env_passthrough` names, read from the invocation environment at run time
  and never written to `stand.json`.
- `AIRLOCK_STAND_*` variables identify the stand to the test command
  (`AIRLOCK_STAND_ID`, `_PROFILE`, `_BACKEND`, `_DIR`, `_URL`, `_ARTIFACTS`).
- Commands run via `subprocess.Popen(list, shell=False)` in their own
  process group (`start_new_session`), so timeouts and interrupts can kill
  the whole tree — no orphaned processes.

Stdout and stderr go to one combined run log inside the working directory.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

from airlock.stands.models import (
    BackendError,
    RunResult,
    STAGING_ARTIFACTS_DIRNAME,
    StandInstance,
    StandProfile,
)

__all__ = ["ALLOWED_ENV", "build_env", "run_command"]

ALLOWED_ENV = ("PATH", "TERM", "LANG", "LC_ALL", "LC_CTYPE", "TZ")

TIMEOUT_EXIT_CODE = 124  # GNU timeout(1) convention


def _real_home() -> Path:
    """The user's real home directory (the stand rewrites HOME, this does not)."""
    home = os.environ.get("HOME")
    return Path(home) if home else Path.home()


def _mise_env() -> dict[str, str]:
    """Mise support for the stand-local HOME.

    `mise` is a hard requirement of airlock and its shims (node, pnpm, ...)
    live on the invocation PATH. A stand points HOME at its own working
    directory, but mise resolves the global config from the user's real home
    while the trust store follows HOME — shims then fail with "Config files
    ... are not trusted". Passing the real config dirs (read-only) and the
    user's installed-tools data dir keeps shims working without touching the
    stand-local HOME for everything else. See docs/troubleshooting.md.
    """
    env: dict[str, str] = {}
    trusted = [
        part
        for part in os.environ.get("MISE_TRUSTED_CONFIG_PATHS", "").split(os.pathsep)
        if part
    ]
    candidates: list[Path] = []
    explicit_config = os.environ.get("MISE_CONFIG_DIR")
    if explicit_config:
        candidates.append(Path(explicit_config))
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    if xdg_config:
        candidates.append(Path(xdg_config) / "mise")
    candidates.append(_real_home() / ".config" / "mise")
    for candidate in candidates:
        if candidate.is_dir() and str(candidate) not in trusted:
            trusted.append(str(candidate))
    if trusted:
        env["MISE_TRUSTED_CONFIG_PATHS"] = os.pathsep.join(trusted)

    data_dir = os.environ.get("MISE_DATA_DIR")
    if not data_dir:
        xdg_data = os.environ.get("XDG_DATA_HOME")
        candidate = (
            Path(xdg_data) / "mise" if xdg_data else _real_home() / ".local" / "share" / "mise"
        )
        if candidate.is_dir():
            data_dir = str(candidate)
    if data_dir:
        env["MISE_DATA_DIR"] = data_dir
    return env


def build_env(
    profile: StandProfile, instance: StandInstance, workdir: Path
) -> dict[str, str]:
    """Build the isolated environment for the test command."""
    env = {key: os.environ[key] for key in ALLOWED_ENV if key in os.environ}
    path_entries = env.get("PATH", os.defpath).split(os.pathsep)
    # Backends may provide command shims (e.g. the DDEV backend's `wp`);
    # they take precedence over the invocation PATH.
    bin_dir = workdir / "bin"
    if bin_dir.is_dir():
        path_entries.insert(0, str(bin_dir))
    env["PATH"] = os.pathsep.join(path_entries)
    env.update(_mise_env())
    env["HOME"] = str(workdir / "home")
    env["AIRLOCK_STAND_ID"] = instance.id
    env["AIRLOCK_STAND_PROFILE"] = instance.profile
    env["AIRLOCK_STAND_BACKEND"] = instance.backend
    env["AIRLOCK_STAND_DIR"] = str(workdir)
    if instance.url:
        env["AIRLOCK_STAND_URL"] = instance.url
    env["AIRLOCK_STAND_ARTIFACTS"] = str(workdir / STAGING_ARTIFACTS_DIRNAME)
    env.update(profile.test_env)
    for key in profile.env_passthrough:
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _kill_process_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()
    proc.wait()


def run_command(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int,
    log_path: Path,
) -> RunResult:
    """Run the command to completion; never raises on non-zero exit.

    A timeout or an in-process interrupt (BaseException during wait) kills
    the whole process group before returning/propagating, so a run can never
    leave a live child behind.
    """
    started = time.monotonic()
    try:
        log = log_path.open("w", encoding="utf-8")
    except OSError as exc:
        raise BackendError(f"cannot open run log {log_path}: {exc}") from exc
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        log.close()
        raise BackendError(f"command not found: {cmd[0]}") from exc
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_group(proc)
    except BaseException:
        _kill_process_group(proc)
        raise
    finally:
        log.close()
    seconds = time.monotonic() - started
    exit_code = TIMEOUT_EXIT_CODE if timed_out else proc.returncode
    return RunResult(exit_code, timed_out, seconds, log_path)

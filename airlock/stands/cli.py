"""CLI for `airlock stand` — the disposable-runtime command group.

Implements the contract from ROADMAP-STANDS.md §4: the full command surface
is visible in `--help`, and commands reserved for later phases print a
pointing error instead of failing silently. Implemented today (Phases 1–4):
list, up, run, test (+ `--keep`), down, status, logs (+ `-f`), doctor
(+ `--orphans`), prune (+ `--dry-run`), fixture build — local and ddev
backends — plus the stack-flag shorthand (`-php -wordpress` etc., see
`airlock/stands/stacks.py`) for profile-consuming commands.

Exit codes (§4): 0 success, 1 test failure, 2 usage/config error,
3 environment/backend error. A failing test command's exit code is passed
through verbatim; cleanup problems are reported separately and never mask
the test result.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path

from airlock.stands.fixtures import build_fixture, ensure_fixture_present
from airlock.stands.lifecycle import (
    create_stand,
    destroy_stand,
    run_on_stand,
    test_profile_report,
)
from airlock.stands.models import (
    BackendError,
    ProfileError,
    StandError,
    StandState,
    is_terminal,
)
from airlock.stands.profiles import resolve_profile
from airlock.stands.stacks import add_stack_flags, resolve_stack, stack_help
from airlock.stands.registry import (
    DEFAULT_KEEP_RECORDS,
    artifacts_path,
    delete_record,
    format_age,
    free_disk_bytes,
    list_records,
    format_stand_table,
    lock_is_free,
    min_free_bytes,
    prune_candidates,
    prune_terminal_records,
    read_record,
    record_dir,
    unrecorded_workdirs,
    work_root,
)

__all__ = ["add_stand_parser", "cmd_stand"]

_EPILOG = f"""\
lifecycle: creating -> starting -> seeding -> ready -> running -> collecting
           -> stopping -> destroyed (failure marks a stand `failed`; a stuck
           cleanup marks it `orphan`)

profiles: built-in, or user (~/.config/airlock/stands/<name>.toml), or
project (<project>/.airlock/stands/<name>.toml); project overrides user
overrides built-in; or an explicit TOML file. Schema and phases:
ROADMAP-STANDS.md

exit codes: 0 ok, 1 test failure, 2 usage/config, 3 environment/backend;
a test command's own exit code is passed through
{stack_help()}"""

_PLANNED = {"shell": "a later phase"}


_PARSER: argparse.ArgumentParser | None = None


def add_stand_parser(stand: argparse.ArgumentParser) -> None:
    """Attach the `stand` subcommand surface (full Phase 0 contract)."""
    global _PARSER
    _PARSER = stand
    stand.formatter_class = argparse.RawDescriptionHelpFormatter
    stand.epilog = _EPILOG
    subs = stand.add_subparsers(dest="stand_command", metavar="<command>")

    subs.add_parser("list", help="List stands (profile, id, state, URL, age, directory)")

    up = subs.add_parser("up", help="Create a stand and leave it running for debugging")
    up.add_argument(
        "profile", nargs="?", help="Profile name (built-in/user/project), TOML file, or stack flags"
    )
    add_stack_flags(up)
    up.add_argument("--id", help="Explicit stand id (default: <profile>-<ts>-<hex>)")
    up.add_argument(
        "--keep", action="store_true",
        help="No-op: up always keeps the stand (contract symmetry)",
    )

    run = subs.add_parser("run", help="Run the test command on a stand id (or a fresh stand)")
    run.add_argument("target", help="Stand id (substring ok) or profile name/file")

    test = subs.add_parser(
        "test", help="Ephemeral path: create -> run -> destroy; returns the test exit code"
    )
    test.add_argument(
        "profile", nargs="?", help="Profile name (built-in/user/project), TOML file, or stack flags"
    )
    add_stack_flags(test)
    test.add_argument(
        "--keep", action="store_true",
        help="Keep the stand after the run for interactive debugging",
    )
    test.add_argument(
        "--ci", action="store_true",
        help="CI mode: JSON summary, CI=1 for the test command, no prompts (implies --json)",
    )
    test.add_argument("--json", action="store_true", help="Print a machine-readable JSON summary")

    down = subs.add_parser("down", help="Destroy a stand (idempotent)")
    down.add_argument("stand", help="Stand id")
    down.add_argument("--force", action="store_true", help="Kill a stuck backend first")

    shell = subs.add_parser("shell", help="Open a shell inside a stand")
    shell.add_argument("stand", help="Stand id")

    status = subs.add_parser("status", help="Show one stand's state in detail")
    status.add_argument("stand", help="Stand id")

    logs = subs.add_parser("logs", help="Print (or follow) a stand's run log")
    logs.add_argument("stand", help="Stand id")
    logs.add_argument("-f", "--follow", action="store_true")

    doctor = subs.add_parser(
        "doctor", help="Check backend tools and registry consistency"
    )
    doctor.add_argument(
        "--orphans", action="store_true",
        help="Also scan the work root for directories without a record",
    )

    prune = subs.add_parser(
        "prune", help="Repair crashed stands and remove stale metadata and leftovers"
    )
    prune.add_argument(
        "--dry-run", action="store_true", help="Print the actions without executing"
    )

    fixture = subs.add_parser("fixture", help="Build and inspect immutable fixtures")
    fixture_subs = fixture.add_subparsers(dest="fixture_command", metavar="<command>")
    fixture_subs.required = True
    build = fixture_subs.add_parser(
        "build", help="Build a fixture for a profile (create → seed → export → manifest)"
    )
    build.add_argument(
        "profile", nargs="?", help="Profile name (built-in/user/project), TOML file, or stack flags"
    )
    add_stack_flags(build)


def cmd_stand(args: argparse.Namespace) -> int:
    """Dispatch `airlock stand <command>`; maps stand errors to exit codes."""
    handler = _HANDLERS.get(args.stand_command)
    if handler is None:
        # Bare `airlock stand`: show the contract.
        if _PARSER is not None:
            _PARSER.print_help()
        return 0
    try:
        return handler(args)
    except ProfileError as exc:
        print(f"[err] {exc}", file=sys.stderr)
        return 2
    except BackendError as exc:
        print(f"[err] {exc}", file=sys.stderr)
        return 3
    except StandError as exc:
        print(f"[err] {exc}", file=sys.stderr)
        return 2


def _planned(command: str) -> int:
    when = _PLANNED[command]
    print(
        f"[err] 'airlock stand {command}' is planned for {when}; "
        "see ROADMAP-STANDS.md §11.",
        file=sys.stderr,
    )
    return 2


def _profile_arg(args: argparse.Namespace) -> str:
    """Profile selector: a positional name/TOML path or the stack flags."""
    runtime = getattr(args, "stack_runtime", None)
    framework = getattr(args, "stack_framework", None)
    if runtime is None and framework is None:
        if args.profile is None:
            raise ProfileError(
                "no profile given: pass a profile name/TOML path "
                "or stack flags (-bash, -py, -php, -node)"
            )
        return args.profile
    if args.profile is not None:
        raise ProfileError(
            "pass either a profile (name or TOML path) or stack flags, not both"
        )
    return resolve_stack(runtime, framework)


def _cmd_list(args: argparse.Namespace) -> int:
    records = list_records()
    if not records:
        print("[i] No stands.")
        return 0
    print(format_stand_table(records))
    return 0


def _cmd_up(args: argparse.Namespace) -> int:
    profile = resolve_profile(_profile_arg(args))
    ensure_fixture_present(profile)
    instance = create_stand(profile, stand_id=args.id)
    print(f"[i] Stand {instance.id} ready (profile: {profile.name})")
    print(f"[i] Working directory: {instance.workdir}")
    print(f"[i] Destroy with: airlock stand down {instance.id}")
    return 0


def _profile_for_record(record):
    """Re-resolve the profile of a recorded stand (TOML file or built-in)."""
    from airlock.stands.profiles import load_profile_file

    if record.profile_source:
        return load_profile_file(Path(record.profile_source))
    return resolve_profile(record.profile)


def _cmd_run(args: argparse.Namespace) -> int:
    record = _resolve_record(args.target)
    if record is not None:
        profile = _profile_for_record(record)
        print(f"[i] Running on stand {record.id} (profile: {profile.name})")
        result = run_on_stand(record, profile)
        return _report_run(result)
    return _ephemeral_run(resolve_profile(args.target))


def _cmd_test(args: argparse.Namespace) -> int:
    profile = resolve_profile(_profile_arg(args))
    if args.ci:
        # CI=1 is the de-facto signal for tools (Playwright, npm, pytest) to
        # disable interactive UI; the backend already runs DDEV with
        # DDEV_NONINTERACTIVE=true.
        profile = replace(profile, test_env={**profile.test_env, "CI": "1"})
    return _ephemeral_run(
        profile,
        keep=args.keep,
        json_mode=args.json or args.ci,
        ci=args.ci,
    )


def _ephemeral_run(
    profile, keep: bool = False, *, json_mode: bool = False, ci: bool = False
) -> int:
    ensure_fixture_present(profile)
    report = test_profile_report(profile, keep=keep)
    instance = report.instance
    if report.cleanup_failed:
        print(
            f"[!] Cleanup failed; stand {instance.id} marked orphan. "
            f"Retry: airlock stand down {instance.id} --force, "
            f"or remove: rm -rf {instance.workdir}",
            file=sys.stderr,
        )
    if json_mode:
        print(json.dumps(_test_summary(report, ci=ci), ensure_ascii=False))
        return report.exit_code
    if keep and not report.cleanup_failed:
        if instance.state is StandState.READY:
            print(f"[i] Stand {instance.id} (profile: {profile.name}) kept for debugging")
            print(f"[i] Working directory: {instance.workdir}")
            print(f"[i] Re-run: airlock stand run {instance.id}")
            print(f"[i] Destroy: airlock stand down {instance.id}")
        else:
            print(
                f"[i] Stand {instance.id} kept (state: {instance.state.value}, "
                f"workdir: {instance.workdir})"
            )
    elif not report.cleanup_failed:
        print(f"[i] Stand {instance.id} (profile: {profile.name}) destroyed")
    if report.exit_code == 0:
        print("[i] Test command passed.")
    elif report.exit_code == 130:
        print("[i] Interrupted; stand cleaned up.")
    else:
        print(f"[!] Test command failed (exit {report.exit_code}).")
    return report.exit_code


def _test_summary(report, *, ci: bool) -> dict:
    """Machine-readable `stand test --json` payload (schema v1)."""
    instance = report.instance
    result = report.run
    artifacts = artifacts_path(instance.id)
    log = None
    if result is not None:
        kept_log = artifacts / result.log_path.name
        log = kept_log if kept_log.is_file() else result.log_path
        if not log.is_file():
            log = None
    return {
        "v": 1,
        "id": instance.id,
        "profile": instance.profile,
        "backend": instance.backend,
        "state": instance.state.value,
        "url": instance.url,
        "workdir": instance.workdir if Path(instance.workdir).exists() else None,
        "exit_code": report.exit_code,
        "timed_out": bool(result and result.timed_out),
        "seconds": round(result.seconds, 3) if result else None,
        "log": str(log) if log else None,
        "artifacts": str(artifacts) if artifacts.is_dir() else None,
        "kept": report.kept,
        "cleanup_failed": report.cleanup_failed,
        "last_error": instance.last_error,
        "ci": ci,
    }


def _report_run(result) -> int:
    seconds = f"{result.seconds:.1f}s"
    if result.timed_out:
        print(f"[!] Test command timed out after {seconds} (exit {result.exit_code}).")
        print(f"    Log: {result.log_path}")
    elif result.exit_code == 0:
        print(f"[i] Test command passed in {seconds}.")
    else:
        print(f"[!] Test command failed in {seconds} (exit {result.exit_code}).")
        print(f"    Log: {result.log_path}")
    return result.exit_code


def _resolve_record(target: str):
    """Exact or unique-substring record match; None means 'treat as profile'."""
    records = list_records()
    for record in records:
        if record.id == target:
            return record
    matches = [r for r in records if target in r.id]
    if len(matches) == 1:
        print(f"[i] Auto-selected stand: {matches[0].id}")
        return matches[0]
    if len(matches) > 1:
        listing = "\n".join(f"  - {r.id} ({r.state.value})" for r in matches)
        raise ProfileError(
            f"'{target}' matches several stands; use a longer id:\n{listing}"
        )
    return None


def _cmd_down(args: argparse.Namespace) -> int:
    record = _resolve_record(args.stand)
    if record is None:
        raise ProfileError(f"no stand matches '{args.stand}'")
    already = record.state is StandState.DESTROYED
    instance = destroy_stand(record.id, force=args.force)
    if already:
        print(f"[i] Stand {instance.id} is already destroyed.")
    else:
        print(f"[i] Destroyed stand {instance.id} (working directory removed).")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    problems = 0

    print("[i] Backend tools:")
    if shutil.which("bash"):
        print("  [ok] bash — local backend")
    else:
        print("  [missing] bash — required by the local backend")
        problems += 1
    for tool in ("dpx", "ddev"):
        if shutil.which(tool):
            print(f"  [ok] {tool} — DDEV backend")
        else:
            print(f"  [missing] {tool} — only needed for ddev profiles")

    print("[i] Disk:")
    root = work_root()
    free = free_disk_bytes(root)
    required = min_free_bytes()
    if free < required:
        problems += 1
        print(
            f"  [low] {free / 1024**3:.1f} GiB free at {root}; "
            f"need {required / 1024**3:.1f} GiB "
            "(AIRLOCK_STAND_MIN_FREE_GB=0 disables the guard)"
        )
    else:
        print(f"  [ok] {free / 1024**3:.1f} GiB free at {root}")

    print("[i] Registry:")
    records = list_records()
    if not records:
        print("  (empty)")
    for record in records:
        workdir = Path(record.workdir)
        exists = workdir.exists()
        state = record.state.value
        if record.state is StandState.CORRUPT:
            problems += 1
            print(f"  [corrupt] {record.id}: {record.last_error}")
        elif record.state is StandState.ORPHAN:
            problems += 1
            print(
                f"  [orphan] {record.id} — cleanup pending; "
                f"'airlock stand down {record.id} --force' or 'airlock stand prune'"
            )
        elif _operation_crashed(record):
            problems += 1
            print(
                f"  [stale] {record.id} state={state} but no live process holds "
                f"the lock — a run died mid-flight? "
                f"'airlock stand down {record.id} --force' or 'airlock stand prune'"
            )
        elif not is_terminal(record.state) and not exists:
            problems += 1
            print(
                f"  [stale] {record.id} state={state} but working directory "
                f"missing — 'airlock stand down {record.id} --force'"
            )
        elif record.state is StandState.DESTROYED and exists:
            problems += 1
            print(
                f"  [leftover] {record.id} destroyed but directory remains: "
                f"{record.workdir} — 'airlock stand prune'"
            )
        elif record.state is StandState.FAILED:
            print(f"  [ok] {record.id} state=failed — 'down' finishes cleanup")
            print(f"         last error: {record.last_error}")
        else:
            detail = ", workdir present" if exists else ""
            print(f"  [ok] {record.id} state={state}{detail}")

    if args.orphans:
        print("[i] Work root scan:")
        orphans = unrecorded_workdirs()
        if not orphans:
            print("  (no unrecorded working directories)")
        for path in orphans:
            problems += 1
            print(
                f"  [orphan-dir] {path} — no record; 'airlock stand prune' "
                "removes it"
            )

    return 0 if problems == 0 else 3


def _operation_crashed(record) -> bool:
    """Non-terminal state whose owning process died (lock released)."""
    operation_states = {
        StandState.CREATING,
        StandState.STARTING,
        StandState.SEEDING,
        StandState.RUNNING,
        StandState.COLLECTING,
        StandState.STOPPING,
    }
    return record.state in operation_states and lock_is_free(record.id)


def _cmd_status(args: argparse.Namespace) -> int:
    record = _resolve_record(args.stand)
    if record is None:
        raise ProfileError(f"no stand matches '{args.stand}'")

    workdir = Path(record.workdir)
    artifacts = artifacts_path(record.id)
    artifact_count = sum(1 for _ in artifacts.iterdir()) if artifacts.is_dir() else 0
    locked = not lock_is_free(record.id)
    print(f"[i] Stand {record.id}")
    print(f"    Profile:    {record.profile}")
    print(f"    Backend:    {record.backend}")
    print(f"    State:      {record.state.value}")
    print(f"    URL:        {record.url or '-'}")
    print(
        f"    Workdir:    {record.workdir} "
        f"({'present' if workdir.exists() else 'missing'})"
    )
    print(f"    Created:    {record.created_at} (age {format_age(record.created_at)})")
    print(f"    Runs:       {record.runs}")
    print(f"    Last exit:  {'-' if record.exit_code is None else record.exit_code}")
    print(f"    Last error: {record.last_error or '-'}")
    print(f"    Artifacts:  {artifacts} ({artifact_count} file(s))")
    print(f"    Lock:       {'held by another process' if locked else 'free'}")
    if record.profile_source:
        print(f"    Profile src: {record.profile_source}")
    print(f"    Record:     {record_dir(record.id) / 'stand.json'}")
    return 0


def _find_run_log(record) -> Path | None:
    """Freshest run log: live workdir first, then preserved artifacts."""
    candidates = (
        Path(record.workdir) / "logs" / "run.log",
        record_dir(record.id) / "artifacts" / "run.log",
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def _cmd_logs(args: argparse.Namespace) -> int:
    record = _resolve_record(args.stand)
    if record is None:
        raise ProfileError(f"no stand matches '{args.stand}'")
    log = _find_run_log(record)
    if log is None:
        raise ProfileError(
            f"no run log for stand {record.id} (state: {record.state.value}); "
            "logs are kept on failure (keep_artifacts) or while the working "
            "directory exists"
        )
    if not args.follow:
        print(log.read_text(encoding="utf-8"), end="" if log.read_bytes().endswith(b"\n") else "\n")
        return 0

    # Follow: stream new bytes until the run is over (state leaves RUNNING).
    offset = 0
    running = not is_terminal(record.state) and record.state is not StandState.READY
    try:
        with log.open("r", encoding="utf-8", errors="replace") as fh:
            while True:
                fh.seek(offset)
                chunk = fh.read()
                if chunk:
                    print(chunk, end="")
                    offset += len(chunk)
                record = read_record(record.id)
                running = (
                    record is not None
                    and record.state is StandState.RUNNING
                )
                if not chunk and not running:
                    break
                time.sleep(0.3)
    except KeyboardInterrupt:
        pass
    return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    """Repair crashed stands and remove stale metadata / backend leftovers.

    Targets: crashed non-terminal stands (no live lock holder) and orphans
    → repaired via `down`; corrupt records → deleted; destroyed stands with
    leftover workdirs and unrecorded work directories → deleted. Healthy
    stands (ready/in-use) are never touched. Finally, only the newest
    `DEFAULT_KEEP_RECORDS` destroyed/failed records are kept (FIFO); older
    metadata and artifacts are removed.
    """
    actions: list[tuple[str, callable]] = []
    repaired_ids: set[str] = set()
    for record in list_records():
        workdir = Path(record.workdir)
        if record.state is StandState.CORRUPT:
            actions.append(
                (f"remove corrupt record {record.id}", lambda rid=record.id: delete_record(rid))
            )
        elif record.state is StandState.ORPHAN or (
            _operation_crashed(record)
        ):
            repaired_ids.add(record.id)
            actions.append(
                (
                    f"repair {record.id} (state: {record.state.value}) via down",
                    lambda rid=record.id: destroy_stand(rid),
                )
            )
        elif record.state is StandState.DESTROYED and workdir.exists():
            actions.append(
                (
                    f"remove leftover workdir of destroyed {record.id}: {record.workdir}",
                    lambda wd=workdir: shutil.rmtree(wd),
                )
            )
    for path in unrecorded_workdirs():
        actions.append(
            (
                f"remove unrecorded working directory: {path}",
                lambda p=path: shutil.rmtree(p),
            )
        )

    def retention_candidates() -> list:
        """Terminal records that retention would remove after the repairs."""
        predicted = []
        for record in list_records():
            if record.state is StandState.CORRUPT:
                continue
            if record.id in repaired_ids:
                record = replace(record, state=StandState.DESTROYED)
            predicted.append(record)
        return prune_candidates(predicted)

    if args.dry_run:
        candidates = retention_candidates()
        if not actions and not candidates:
            print("[i] Nothing to prune.")
            return 0
        print("[i] Would execute (dry run):")
        for description, _fn in actions:
            print(f"  - {description}")
        for record in candidates:
            print(
                f"  - remove old record {record.id} "
                f"(keep last {DEFAULT_KEEP_RECORDS} destroyed/failed)"
            )
        return 0

    failures = 0
    pruned_any = False
    for description, fn in actions:
        try:
            fn()
            pruned_any = True
            print(f"[i] Pruned: {description}")
        except (BackendError, ProfileError, OSError) as exc:
            failures += 1
            print(f"[!] Prune failed ({description}): {exc}", file=sys.stderr)

    try:
        deleted = prune_terminal_records()
    except OSError as exc:
        failures += 1
        deleted = []
        print(f"[!] Prune failed (remove old records): {exc}", file=sys.stderr)
    for stand_id in deleted:
        pruned_any = True
        print(
            f"[i] Pruned: remove old record {stand_id} "
            f"(keep last {DEFAULT_KEEP_RECORDS} destroyed/failed)"
        )

    if not pruned_any and not failures:
        print("[i] Nothing to prune.")
    if failures:
        return 3
    return 0


# Planned commands: visible in --help (Phase 0 contract), pointing errors now.
def _cmd_shell(args): return _planned("shell")


def _cmd_fixture(args: argparse.Namespace) -> int:
    if args.fixture_command == "build":
        return _cmd_fixture_build(args)
    raise ProfileError(f"unknown fixture command {args.fixture_command!r}")


def _cmd_fixture_build(args: argparse.Namespace) -> int:
    profile = resolve_profile(_profile_arg(args))
    base_dir = build_fixture(profile)
    manifest = base_dir / "manifest.toml"
    print(f"[i] Fixture for profile {profile.name} built:")
    print(f"    {base_dir / 'db.sql.gz'}")
    print(f"    {base_dir / 'uploads.tar.gz'}")
    print(f"    {base_dir / 'plugins.tar.gz'}")
    print(f"    {manifest}")
    return 0


_HANDLERS = {
    "list": _cmd_list,
    "up": _cmd_up,
    "run": _cmd_run,
    "test": _cmd_test,
    "down": _cmd_down,
    "shell": _cmd_shell,
    "status": _cmd_status,
    "logs": _cmd_logs,
    "doctor": _cmd_doctor,
    "prune": _cmd_prune,
    "fixture": _cmd_fixture,
}

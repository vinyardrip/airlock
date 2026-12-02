"""CLI for `airlock stand` — the disposable-runtime command group.

Implements the Phase 0 contract from ROADMAP-STANDS.md §4: the full command
surface is visible in `--help`, implemented commands work (Phase 1: list,
up, run, test, down, doctor with the local backend), and commands reserved
for later phases print a pointing error instead of failing silently.

Exit codes (§4): 0 success, 1 test failure, 2 usage/config error,
3 environment/backend error. A failing test command's exit code is passed
through verbatim; cleanup problems are reported separately and never mask
the test result.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from airlock.stands.lifecycle import create_stand, destroy_stand, run_on_stand, test_profile
from airlock.stands.models import (
    BackendError,
    ProfileError,
    StandError,
    StandState,
    is_terminal,
)
from airlock.stands.profiles import resolve_profile
from airlock.stands.registry import (
    list_records,
    format_stand_table,
)

__all__ = ["add_stand_parser", "cmd_stand"]

_EPILOG = """\
lifecycle: creating -> starting -> seeding -> ready -> running -> collecting
           -> stopping -> destroyed (failure marks a stand `failed`; a stuck
           cleanup marks it `orphan`)

exit codes: 0 ok, 1 test failure, 2 usage/config, 3 environment/backend;
a test command's own exit code is passed through

profiles: built-in (see `stand doctor`) or a TOML file; schema and phases:
ROADMAP-STANDS.md"""

_PLANNED_PHASES = {
    "shell": 2,
    "status": 2,
    "logs": 2,
    "prune": 2,
    "fixture": 4,
}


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
    up.add_argument("profile", help="Built-in profile name or TOML file")
    up.add_argument("--id", help="Explicit stand id (default: <profile>-<ts>-<hex>)")
    up.add_argument("--keep", action="store_true", help=argparse.SUPPRESS)

    run = subs.add_parser("run", help="Run the test command on a stand id (or a fresh stand)")
    run.add_argument("target", help="Stand id (substring ok) or profile name/file")

    test = subs.add_parser(
        "test", help="Ephemeral path: create -> run -> destroy; returns the test exit code"
    )
    test.add_argument("profile", help="Built-in profile name or TOML file")
    test.add_argument("--keep", action="store_true", help=argparse.SUPPRESS)
    test.add_argument("--ci", action="store_true", help=argparse.SUPPRESS)
    test.add_argument("--json", action="store_true", help=argparse.SUPPRESS)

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

    doctor = subs.add_parser("doctor", help="Check backend tools and registry consistency")
    doctor.add_argument("--orphans", action="store_true", help=argparse.SUPPRESS)

    prune = subs.add_parser("prune", help="Remove stale records and backend leftovers")
    prune.add_argument("--dry-run", action="store_true")

    fixture = subs.add_parser("fixture", help="Build and inspect immutable fixtures")
    fixture_subs = fixture.add_subparsers(dest="fixture_command", metavar="<command>")
    build = fixture_subs.add_parser("build", help="Build a fixture for a profile")
    build.add_argument("profile", help="Profile name")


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
    phase = _PLANNED_PHASES[command]
    print(
        f"[err] 'airlock stand {command}' is planned for phase {phase}; "
        "see ROADMAP-STANDS.md §11.",
        file=sys.stderr,
    )
    return 2


def _refuse_planned_flags(args: argparse.Namespace) -> int | None:
    for flag, phase in (("--keep", 2), ("--ci", 6), ("--json", 6)):
        if getattr(args, flag.lstrip("-").replace("-", "_"), False):
            print(
                f"[err] '{flag}' is planned for phase {phase}; "
                "see ROADMAP-STANDS.md §11.",
                file=sys.stderr,
            )
            return 2
    return None


def _cmd_list(args: argparse.Namespace) -> int:
    records = list_records()
    if not records:
        print("[i] No stands.")
        return 0
    print(format_stand_table(records))
    return 0


def _cmd_up(args: argparse.Namespace) -> int:
    refused = _refuse_planned_flags(args)
    if refused is not None:
        return refused
    profile = resolve_profile(args.profile)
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
    refused = _refuse_planned_flags(args)
    if refused is not None:
        return refused
    profile = resolve_profile(args.profile)
    return _ephemeral_run(profile)


def _ephemeral_run(profile) -> int:
    code, instance, cleanup_failed = test_profile(profile)
    if cleanup_failed:
        print(
            f"[!] Cleanup failed; stand {instance.id} marked orphan. "
            f"Retry: airlock stand down {instance.id} --force, "
            f"or remove: rm -rf {instance.workdir}",
            file=sys.stderr,
        )
    else:
        print(f"[i] Stand {instance.id} (profile: {profile.name}) destroyed")
    if code == 0:
        print("[i] Test command passed.")
    elif code == 130:
        print("[i] Interrupted; stand cleaned up.")
    else:
        print(f"[!] Test command failed (exit {code}).")
    return code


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
    if args.orphans:
        print(
            "[err] '--orphans' (DDEV orphan scan) is planned for phase 2; "
            "see ROADMAP-STANDS.md §11.",
            file=sys.stderr,
        )
        return 2
    problems = 0

    print("[i] Backend tools:")
    if shutil.which("bash"):
        print("  [ok] bash — local backend")
    else:
        print("  [missing] bash — required by the local backend")
        problems += 1
    print("  [planned] ddev/dpx — not required until the DDEV backend phase")

    print("[i] Registry:")
    records = list_records()
    if not records:
        print("  (empty)")
        return 0 if problems == 0 else 3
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
                f"'airlock stand down {record.id} --force' or rm -rf {record.workdir}"
            )
        elif not is_terminal(record.state) and not exists:
            problems += 1
            print(
                f"  [stale] {record.id} state={state} but working directory "
                f"missing — a run died mid-flight? "
                f"'airlock stand down {record.id} --force'"
            )
        elif record.state is StandState.DESTROYED and exists:
            problems += 1
            print(
                f"  [leftover] {record.id} destroyed but directory remains: "
                f"{record.workdir} — remove manually"
            )
        elif record.state is StandState.FAILED:
            print(f"  [ok] {record.id} state=failed — 'down' finishes cleanup")
            print(f"         last error: {record.last_error}")
        else:
            detail = ", workdir present" if exists else ""
            print(f"  [ok] {record.id} state={state}{detail}")
    return 0 if problems == 0 else 3


# Planned commands: visible in --help (Phase 0 contract), pointing errors now.
def _cmd_shell(args): return _planned("shell")
def _cmd_status(args): return _planned("status")
def _cmd_logs(args): return _planned("logs")
def _cmd_prune(args): return _planned("prune")
def _cmd_fixture(args): return _planned("fixture")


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

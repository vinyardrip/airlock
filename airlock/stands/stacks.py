"""Stack map: two-flag shorthand for picking a test stack (§11 Phase 7).

`airlock stand test -php -wordpress` is sugar for `... test wordpress`:
one runtime flag (the toolchain) plus an optional framework flag (the app
layer on top) resolve to a profile name through the STACKS table, and the
usual profile merge chain (built-in < user < project) takes over from
there — so `-php -wordpress` can still be overridden per project by a
`wordpress` TOML layer. No standard convention exists for this shape;
airlock reuses two known vocabularies instead of inventing names: ddev's
`--project-type` names for frameworks (wordpress, laravel, drupal, typo3)
and tox-style `<runtime>-<framework>` ids for the profiles they resolve to.

The map is data: a new stack is one `Stack` entry plus its built-in
profile — nothing else changes. Combos without a shipped profile stay
visible and are refused with a pointing error, like the planned commands.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass

from airlock.stands.models import ProfileError

__all__ = ["Stack", "STACKS", "resolve_stack", "stack_help", "add_stack_flags"]


@dataclass(frozen=True)
class Stack:
    """One selectable stack: flags -> profile name (None phase = shipped)."""

    runtime: str  # canonical: bash / python / php / node
    framework: str | None
    profile: str
    phase: int | None


STACKS: tuple[Stack, ...] = (
    Stack("bash", None, "bash", None),
    Stack("python", None, "python", None),
    Stack("node", None, "node", None),
    Stack("php", None, "php", None),
    Stack("php", "wordpress", "wordpress", None),
    Stack("php", "laravel", "php-laravel", None),
    Stack("php", "joomla", "php-joomla", None),
    Stack("php", "drupal", "php-drupal", None),
    Stack("php", "typo3", "php-typo3", None),
    Stack("php", "opencart", "php-opencart", None),
    Stack("php", "ocstore", "php-ocstore", None),
)

# Flag the user types -> canonical runtime (-py exists for brevity).
_RUNTIME_CANONICAL = {"bash": "bash", "py": "python", "php": "php", "node": "node"}
_FLAG_FOR_RUNTIME = {canonical: flag for flag, canonical in _RUNTIME_CANONICAL.items()}


def resolve_stack(runtime: str | None, framework: str | None) -> str:
    """Resolve stack flags to a profile name; ProfileError explains the map."""
    if runtime is None:
        if framework is not None:
            hosts = sorted({s.runtime for s in STACKS if s.framework == framework})
            hosts = " or ".join(f"-{_FLAG_FOR_RUNTIME[r]}" for r in hosts) or "-php"
            raise ProfileError(
                f"-{framework} refines a runtime; add {hosts} (e.g. -php -{framework})"
            )
        raise ProfileError(
            "no profile or stack given: pass a profile name/TOML path, "
            "or stack flags (-bash, -py, -php, -node)"
        )
    canonical = _RUNTIME_CANONICAL[runtime]
    combos = [s for s in STACKS if s.runtime == canonical]
    if framework is None:
        bare = [s for s in combos if s.framework is None]
        return _hit(bare[0], runtime, framework)
    if not any(s.framework == framework for s in STACKS):
        known = ", ".join(sorted({s.framework for s in STACKS if s.framework}))
        raise ProfileError(f"unknown framework -{framework}; known: {known}")
    hits = [s for s in combos if s.framework == framework]
    if not hits:
        valid = sorted({s.framework for s in STACKS if s.framework and s.runtime == canonical})
        if valid:
            raise ProfileError(
                f"-{framework} does not pair with -{runtime}; "
                f"valid for this runtime: {', '.join(f'-{name}' for name in valid)}"
            )
        raise ProfileError(
            f"-{framework} does not pair with -{runtime}; this runtime has no framework flags"
        )
    return _hit(hits[0], runtime, framework)


def _hit(stack: Stack, runtime: str, framework: str | None) -> str:
    if stack.phase is None:
        return stack.profile
    tail = f" -{framework}" if framework else ""
    raise ProfileError(
        f"stack -{runtime}{tail} (profile {stack.profile}) is planned for "
        f"phase {stack.phase}; see ROADMAP-STANDS.md §11"
    )


def stack_help() -> str:
    """The stack table for `airlock stand --help` epilog."""
    lines = [
        "",
        "stack flags (instead of a profile name; resolved through the same",
        "profile merge chain, so user/project layers still override):",
    ]
    for stack in STACKS:
        flags = f"-{_FLAG_FOR_RUNTIME[stack.runtime]}"
        if stack.framework:
            flags += f" -{stack.framework}"
        planned = f" (planned, phase {stack.phase})" if stack.phase else ""
        lines.append(f"  {flags:<20} -> {stack.profile}{planned}")
    return "\n".join(lines)


def add_stack_flags(parser: argparse.ArgumentParser) -> None:
    """Attach mutually exclusive runtime/framework flags to a subparser."""
    runtime_group = (
        parser.add_argument_group("stack runtime").add_mutually_exclusive_group()
    )
    for flag, canonical in _RUNTIME_CANONICAL.items():
        runtime_group.add_argument(
            f"-{flag}",
            dest="stack_runtime",
            action="store_const",
            const=flag,
            help=f"stack runtime: {canonical} (see the stack table below)",
        )
    framework_group = (
        parser.add_argument_group("stack framework").add_mutually_exclusive_group()
    )
    for framework in sorted({s.framework for s in STACKS if s.framework}):
        framework_group.add_argument(
            f"-{framework}",
            dest="stack_framework",
            action="store_const",
            const=framework,
            help=f"stack framework (needs a runtime, e.g. -php -{framework})",
        )

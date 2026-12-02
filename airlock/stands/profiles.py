"""Profile loading, validation and resolution.

Profiles are TOML (stdlib `tomllib`, Python 3.11+). Resolution order per
ROADMAP-STANDS.md §7 (CLI flags > project profile > user profile > built-in);
only built-in profiles and explicit file paths exist in Phase 1 — the
user/project layers arrive with Phase 2.

Strictness is deliberate ("declarative profiles, explicit commands"):
unknown sections/keys, non-string env values and sections reserved for later
phases (`[fixture]`, `ddev` backend) are errors, not silent no-ops.

A `<profile>` argument is a built-in name (`bash`) or a path to a TOML file;
file stems are lowercased and must match `[a-z0-9][a-z0-9_-]*` so profile
names stay DDEV-safe for the future id/project-name contract.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from airlock.stands.models import ProfileError, StandProfile

__all__ = [
    "parse_duration",
    "load_profile_file",
    "resolve_profile",
    "built_in_profile_names",
    "validate_profile_name",
]

_BUILTIN_DIR = Path(__file__).parent / "profiles"

# Backend "ddev" arrives with Phase 3 (ROADMAP-STANDS.md §11); until then it
# is simply an unknown backend with a pointing error message.
VALID_BACKENDS = ("local",)

VALID_KEEP_ARTIFACTS = ("always", "on-failure", "never")

# DDEV-safe and filesystem-safe; stands ids embed the profile name.
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

_DURATION_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")

_TOP_LEVEL_SECTIONS = ("stand", "source", "seed", "test", "fixture", "backend")


def validate_profile_name(name: str) -> str:
    """Lowercase and validate a profile name; raise ProfileError if unsafe."""
    name = name.lower()
    if not _NAME_RE.match(name):
        raise ProfileError(
            f"invalid profile name {name!r}: must match [a-z0-9][a-z0-9_-]*"
        )
    if len(name) > 40:
        raise ProfileError(f"invalid profile name {name!r}: longer than 40 characters")
    return name


def parse_duration(text: str) -> int:
    """Parse '30m' / '1h30m' / '45s' style durations to seconds."""
    if not isinstance(text, str):
        raise ProfileError(f"invalid timeout {text!r}: expected a string like '30m'")
    match = _DURATION_RE.match(text.strip())
    if match is None or all(part is None for part in match.groups()):
        raise ProfileError(
            f"invalid timeout {text!r}: expected combinations of h/m/s, e.g. '30m'"
        )
    hours, minutes, seconds = (int(part) if part else 0 for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def built_in_profile_names() -> list[str]:
    return sorted(p.stem for p in _BUILTIN_DIR.glob("*.toml"))


def load_profile_file(path: Path) -> StandProfile:
    """Load and validate a profile TOML file."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProfileError(f"profile file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"profile {path} is not valid TOML: {exc}") from exc
    name = validate_profile_name(path.stem)
    return _build_profile(name, data, path)


def resolve_profile(arg: str) -> StandProfile:
    """Resolve a CLI `<profile>` argument: built-in name or TOML file path."""
    looks_like_path = "/" in arg or arg.endswith(".toml") or Path(arg).is_file()
    if looks_like_path:
        return load_profile_file(Path(arg))
    built_in = _BUILTIN_DIR / f"{arg}.toml"
    if built_in.is_file():
        return load_profile_file(built_in)
    known = ", ".join(built_in_profile_names()) or "(none)"
    raise ProfileError(f"unknown profile {arg!r}; built-in profiles: {known}")


def _reject(data: dict, allowed: tuple[str, ...], where: str, path: Path) -> None:
    for key in data:
        if key not in allowed:
            raise ProfileError(f"profile {path.name}: unknown key {where}.{key}")


def _string_list(value: object, where: str, path: Path) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ProfileError(f"profile {path.name}: {where} must be a list of strings")
    return value


def _build_profile(name: str, data: dict, path: Path) -> StandProfile:
    for section in data:
        if section not in _TOP_LEVEL_SECTIONS:
            raise ProfileError(
                f"profile {path.name}: unknown section [{section}] "
                f"(expected one of: {', '.join(_TOP_LEVEL_SECTIONS)})"
            )
    if "fixture" in data:
        raise ProfileError(
            f"profile {path.name}: [fixture] is not supported until the "
            "fixtures phase (ROADMAP-STANDS.md §8)"
        )
    if "backend" in data:
        raise ProfileError(
            f"profile {path.name}: [backend] overrides are not supported yet"
        )

    stand = data.get("stand", {})
    if not isinstance(stand, dict):
        raise ProfileError(f"profile {path.name}: [stand] must be a table")
    _reject(stand, ("backend", "timeout", "keep_artifacts"), "[stand]", path)
    backend = stand.get("backend")
    if backend is None:
        raise ProfileError(f"profile {path.name}: [stand].backend is required")
    if backend not in VALID_BACKENDS:
        raise ProfileError(
            f"profile {path.name}: unknown backend {backend!r} "
            f"(available: {', '.join(VALID_BACKENDS)}; ddev is planned for a "
            "later phase, see ROADMAP-STANDS.md §11)"
        )
    timeout_seconds = parse_duration(stand.get("timeout", "10m"))
    keep_artifacts = stand.get("keep_artifacts", "on-failure")
    if keep_artifacts not in VALID_KEEP_ARTIFACTS:
        raise ProfileError(
            f"profile {path.name}: keep_artifacts must be one of "
            f"{', '.join(VALID_KEEP_ARTIFACTS)}"
        )

    source = data.get("source", {})
    if not isinstance(source, dict):
        raise ProfileError(f"profile {path.name}: [source] must be a table")
    _reject(source, ("path", "exclude"), "[source]", path)
    source_path: Path | None = None
    if "path" in source:
        if not isinstance(source["path"], str):
            raise ProfileError(f"profile {path.name}: source.path must be a string")
        source_path = Path(source["path"]).expanduser()
        if not source_path.is_absolute():
            # Relative sources resolve against the invocation directory, not
            # the profile file — predictable for `airlock stand test <name>`.
            source_path = Path.cwd() / source_path
        source_path = source_path.resolve()
    exclude = tuple(_string_list(source.get("exclude", []), "source.exclude", path))

    seed = data.get("seed", {})
    if not isinstance(seed, dict):
        raise ProfileError(f"profile {path.name}: [seed] must be a table")
    _reject(seed, ("command",), "[seed]", path)
    seed_command = None
    if "command" in seed:
        seed_command = tuple(
            _string_list(seed["command"], "seed.command", path)
        )

    test = data.get("test", {})
    if not isinstance(test, dict):
        raise ProfileError(f"profile {path.name}: [test] must be a table")
    _reject(test, ("command", "env", "env_passthrough"), "[test]", path)
    if "command" not in test:
        raise ProfileError(f"profile {path.name}: [test].command is required")
    test_command = tuple(_string_list(test["command"], "test.command", path))
    if not test_command:
        raise ProfileError(f"profile {path.name}: [test].command must not be empty")
    env = test.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ProfileError(
            f"profile {path.name}: test.env values must be strings "
            "(quote them: KEY = \"1\")"
        )
    passthrough = tuple(
        _string_list(test.get("env_passthrough", []), "test.env_passthrough", path)
    )

    return StandProfile(
        name=name,
        backend=backend,
        timeout_seconds=timeout_seconds,
        keep_artifacts=keep_artifacts,
        source_path=source_path,
        source_exclude=exclude,
        seed_command=seed_command,
        test_command=test_command,
        test_env=dict(env),
        env_passthrough=passthrough,
        origin=path,
    )

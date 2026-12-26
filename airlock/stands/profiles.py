"""Profile loading, validation, resolution and merge priority.

Profiles are TOML (stdlib `tomllib`, Python 3.11+). Resolution order per
ROADMAP-STANDS.md §7:

    CLI flags > project profile > user profile > built-in values

- project profile: `<project>/.airlock/stands/<name>.toml`
- user profile:    `~/.config/airlock/stands/<name>.toml`
- built-in:        shipped in `airlock/stands/profiles/<name>.toml`

A `<profile>` argument is either one of those names or an explicit TOML file
path. Name resolution merges all existing layers bottom-up: tables merge
recursively, scalars and lists replace. Each layer is shape-checked on its
own (unknown sections/keys are errors there too), the merged result is fully
validated once. Name-based profiles keep `origin=None` — records store the
name and re-resolve through the same chain later; file-based profiles store
their path (`profile_source`) so `stand run <id>` can reload them.

Strictness is deliberate ("declarative profiles, explicit commands"):
unknown sections/keys, non-string env values and unknown backend override
keys are errors, not silent no-ops.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from airlock.project import detect_project_root
from airlock.stands.models import FixtureSpec, ProfileError, StandProfile

__all__ = [
    "parse_duration",
    "load_profile_file",
    "resolve_profile",
    "built_in_profile_names",
    "available_profile_names",
    "validate_profile_name",
]

_BUILTIN_DIR = Path(__file__).parent / "profiles"

VALID_BACKENDS = ("local", "ddev")  # ddev: ROADMAP-STANDS.md §9 / Phase 3

VALID_KEEP_ARTIFACTS = ("always", "on-failure", "never")

# DDEV-safe and filesystem-safe; stand ids embed the profile name.
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

# DDEV accepts major.minor PHP versions (8.4, 8.5, ...), not patch releases.
_PHP_VERSION_RE = re.compile(r"^\d+\.\d+$")

_DURATION_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")

_TOP_LEVEL_SECTIONS = ("stand", "source", "seed", "test", "fixture", "artifacts", "backend")

_SECTION_KEYS = {
    "stand": ("backend", "timeout", "keep_artifacts"),
    "source": ("path", "exclude", "plugins", "include_git"),
    "seed": ("command",),
    "test": ("command", "env", "env_passthrough"),
    "fixture": ("db", "uploads", "manifest", "plugins"),
    "artifacts": ("paths", "dump_db"),
    "backend": ("ddev",),  # backend-specific overrides, validated in _build_profile
}

_BACKEND_DDEV_KEYS = ("php", "project_type", "cms", "docroot")

# Supported [backend.ddev].project_type / cms values.
# Note: `opencart` and `ocstore` normalize to DDEV project type `php` when passed
# to `ddev config`, matching `dpx`.
VALID_DDEV_PROJECT_TYPES = (
    "wordpress",
    "laravel",
    "joomla",
    "drupal",
    "drupal6",
    "drupal7",
    "drupal8",
    "drupal9",
    "drupal10",
    "drupal11",
    "drupal12",
    "typo3",
    "php",
    "opencart",
    "ocstore",
)

_DEFAULT_DOCROOT_FOR_PROJECT_TYPE = {
    "laravel": "public",
    "drupal": "web",
    "drupal8": "web",
    "drupal9": "web",
    "drupal10": "web",
    "drupal11": "web",
    "drupal12": "web",
    "typo3": "public",
}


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


def user_profile_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".config" / "airlock" / "stands"


def project_profile_dir(project_root: Path | None = None) -> Path | None:
    root = project_root if project_root is not None else detect_project_root()
    return root / ".airlock" / "stands" if root is not None else None


def available_profile_names(
    home: Path | None = None, project_root: Path | None = None
) -> list[str]:
    """Built-in + user + project profile names (unique, sorted)."""
    names = set(built_in_profile_names())
    dirs = [user_profile_dir(home), project_profile_dir(project_root)]
    for directory in dirs:
        if directory is not None and directory.is_dir():
            names.update(p.stem for p in directory.glob("*.toml"))
    return sorted(names)


def load_profile_file(path: Path) -> StandProfile:
    """Load and validate a profile TOML file (explicit path, no merging)."""
    data = _load_raw(path)
    _check_shape(data, path.name)
    name = validate_profile_name(path.stem)
    return _build_profile(name, data, origin=path, display=path.name)


def resolve_profile(
    arg: str,
    *,
    project_root: Path | None = None,
    home: Path | None = None,
) -> StandProfile:
    """Resolve a CLI `<profile>` argument: name through the merge chain, or file."""
    looks_like_path = "/" in arg or arg.endswith(".toml") or Path(arg).is_file()
    if looks_like_path:
        return load_profile_file(Path(arg))

    layers: list[tuple[Path, dict]] = []
    for candidate in _layer_paths(arg, project_root, home):
        if candidate.is_file():
            layers.append((candidate, _load_raw(candidate)))
    if not layers:
        known = ", ".join(available_profile_names(home, project_root)) or "(none)"
        raise ProfileError(f"unknown profile {arg!r}; available profiles: {known}")

    # Shape-check every layer on its own so a typo in any layer is an error.
    for path, data in layers:
        _check_shape(data, path.name)
    merged: dict = {}
    for _path, data in layers:
        _deep_merge(merged, data)
    # Name-based profiles re-resolve through the chain later: no origin path.
    return _build_profile(arg, merged, origin=None, display=f"profile {arg!r}")


def _layer_paths(
    name: str, project_root: Path | None, home: Path | None
) -> list[Path]:
    """Merge chain, lowest priority first: built-in < user < project."""
    paths = [_BUILTIN_DIR / f"{name}.toml"]
    user_dir = user_profile_dir(home)
    paths.append(user_dir / f"{name}.toml")
    project_dir = project_profile_dir(project_root)
    if project_dir is not None:
        paths.append(project_dir / f"{name}.toml")
    return paths


def _load_raw(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProfileError(f"profile file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"profile {path} is not valid TOML: {exc}") from exc


def _check_shape(data: dict, display: str) -> None:
    """Structural validation of one layer: sections and keys only."""
    for section in data:
        if section not in _TOP_LEVEL_SECTIONS:
            raise ProfileError(
                f"{display}: unknown section [{section}] "
                f"(expected one of: {', '.join(_TOP_LEVEL_SECTIONS)})"
            )
    for section, body in data.items():
        if not isinstance(body, dict):
            raise ProfileError(f"{display}: [{section}] must be a table")
        allowed = _SECTION_KEYS.get(section, ())
        for key in body:
            if key not in allowed:
                raise ProfileError(f"{display}: unknown key {section}.{key}")
        if section == "backend" and "ddev" in body:
            ddev = body["ddev"]
            if not isinstance(ddev, dict):
                raise ProfileError(f"{display}: [backend.ddev] must be a table")
            for key in ddev:
                if key not in _BACKEND_DDEV_KEYS:
                    raise ProfileError(
                        f"{display}: unknown key backend.ddev.{key}"
                    )


def _deep_merge(base: dict, overlay: dict) -> None:
    """Merge overlay into base in place; tables merge, scalars/lists replace."""
    for key, value in overlay.items():
        if (
            key in base
            and isinstance(base[key], dict)
            and isinstance(value, dict)
        ):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _build_profile(
    name: str, data: dict, *, origin: Path | None, display: str
) -> StandProfile:
    stand = data.get("stand", {})
    backend = stand.get("backend")
    if backend is None:
        raise ProfileError(f"{display}: [stand].backend is required")
    if backend not in VALID_BACKENDS:
        raise ProfileError(
            f"{display}: unknown backend {backend!r} "
            f"(available: {', '.join(VALID_BACKENDS)}; "
            "see ROADMAP-STANDS.md §7)"
        )

    ddev_options = data.get("backend", {}).get("ddev", {})
    if ddev_options and backend != "ddev":
        raise ProfileError(
            f"{display}: [backend.ddev] requires the ddev backend "
            f"(profile uses {backend!r})"
        )
    ddev_php = ddev_options.get("php")
    if ddev_php is not None:
        if not isinstance(ddev_php, str) or not _PHP_VERSION_RE.fullmatch(ddev_php):
            raise ProfileError(
                f"{display}: backend.ddev.php must look like \"8.5\""
            )
    raw_project_type = ddev_options.get("project_type")
    raw_cms = ddev_options.get("cms")
    if raw_project_type is not None and raw_cms is not None and raw_project_type != raw_cms:
        raise ProfileError(
            f"{display}: backend.ddev.project_type ({raw_project_type!r}) and "
            f"backend.ddev.cms ({raw_cms!r}) must not disagree"
        )
    ddev_project_type = raw_project_type if raw_project_type is not None else raw_cms
    if ddev_project_type is None:
        ddev_project_type = "wordpress"
    if not isinstance(ddev_project_type, str) or ddev_project_type not in VALID_DDEV_PROJECT_TYPES:
        raise ProfileError(
            f"{display}: backend.ddev.project_type must be one of "
            f"{', '.join(VALID_DDEV_PROJECT_TYPES)}"
        )
    raw_docroot = ddev_options.get("docroot")
    if raw_docroot is None:
        ddev_docroot = _DEFAULT_DOCROOT_FOR_PROJECT_TYPE.get(ddev_project_type, "")
    else:
        if not isinstance(raw_docroot, str):
            raise ProfileError(f"{display}: backend.ddev.docroot must be a string")
        docroot_path = Path(raw_docroot)
        if docroot_path.is_absolute() or ".." in docroot_path.parts:
            raise ProfileError(
                f"{display}: backend.ddev.docroot {raw_docroot!r} must be relative inside the stand"
            )
        ddev_docroot = "" if raw_docroot in ("", ".") else raw_docroot.strip("/")
    timeout_seconds = parse_duration(stand.get("timeout", "10m"))
    keep_artifacts = stand.get("keep_artifacts", "on-failure")
    if keep_artifacts not in VALID_KEEP_ARTIFACTS:
        raise ProfileError(
            f"{display}: keep_artifacts must be one of "
            f"{', '.join(VALID_KEEP_ARTIFACTS)}"
        )

    source = data.get("source", {})
    source_path: Path | None = None
    if "path" in source:
        source_path = _source_path(source["path"], f"{display}: source.path")
    exclude = tuple(_string_list(source.get("exclude", []), f"{display}: source.exclude"))
    include_git = source.get("include_git", False)
    if not isinstance(include_git, bool):
        raise ProfileError(f"{display}: source.include_git must be a boolean")
    plugins = tuple(
        _source_path(entry, f"{display}: source.plugins")
        for entry in _string_list(source.get("plugins", []), f"{display}: source.plugins")
    )
    if plugins and backend != "ddev":
        raise ProfileError(
            f"{display}: source.plugins requires the ddev backend "
            f"(profile uses {backend!r})"
        )
    if plugins and ddev_project_type != "wordpress":
        raise ProfileError(
            f"{display}: source.plugins is only supported for WordPress ddev profiles "
            f"(project_type is {ddev_project_type!r})"
        )
    if data.get("fixture") is not None and backend == "ddev" and ddev_project_type != "wordpress":
        raise ProfileError(
            f"{display}: [fixture] currently supports only WordPress ddev profiles "
            f"(project_type is {ddev_project_type!r})"
        )

    seed = data.get("seed", {})
    seed_command = None
    if "command" in seed:
        seed_command = tuple(_string_list(seed["command"], f"{display}: seed.command"))

    test = data.get("test", {})
    if "command" not in test:
        raise ProfileError(f"{display}: [test].command is required")
    test_command = tuple(_string_list(test["command"], f"{display}: test.command"))
    if not test_command:
        raise ProfileError(f"{display}: [test].command must not be empty")
    env = test.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ProfileError(
            f"{display}: test.env values must be strings (quote them: KEY = \"1\")"
        )
    passthrough = tuple(
        _string_list(test.get("env_passthrough", []), f"{display}: test.env_passthrough")
    )

    fixture: FixtureSpec | None = None
    if "fixture" in data:
        fixture = _build_fixture_spec(name, data["fixture"], display)

    artifacts = data.get("artifacts", {})
    artifact_paths = tuple(
        _artifact_path(entry, f"{display}: artifacts.paths")
        for entry in _string_list(artifacts.get("paths", []), f"{display}: artifacts.paths")
    )
    dump_db = artifacts.get("dump_db", "never")
    if dump_db not in VALID_KEEP_ARTIFACTS:
        raise ProfileError(
            f"{display}: artifacts.dump_db must be one of "
            f"{', '.join(VALID_KEEP_ARTIFACTS)}"
        )
    if dump_db != "never" and backend != "ddev":
        raise ProfileError(
            f"{display}: artifacts.dump_db requires the ddev backend "
            f"(profile uses {backend!r})"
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
        origin=origin,
        source_plugins=plugins,
        source_include_git=include_git,
        fixture=fixture,
        artifact_paths=artifact_paths,
        dump_db=dump_db,
        ddev_php=ddev_php,
        ddev_project_type=ddev_project_type,
        ddev_docroot=ddev_docroot,
    )


def _source_path(value: object, where: str) -> Path:
    if not isinstance(value, str):
        raise ProfileError(f"{where} must be a string")
    path = Path(value).expanduser()
    if not path.is_absolute():
        # Relative paths resolve against the invocation directory, not the
        # profile file — predictable for `airlock stand test <name>`.
        path = Path.cwd() / path
    return path.resolve()


def _build_fixture_spec(name: str, section: dict, display: str) -> FixtureSpec:
    # Imported lazily: fixtures pulls in runner→registry, which imports this
    # module — a module-level import here would close the cycle.
    from airlock.stands.fixtures import default_fixture_paths

    db, uploads, manifest, plugins = default_fixture_paths(name)
    if "db" in section:
        db = _source_path(section["db"], f"{display}: fixture.db")
    if "uploads" in section:
        uploads = _source_path(section["uploads"], f"{display}: fixture.uploads")
    if "manifest" in section:
        manifest = _source_path(section["manifest"], f"{display}: fixture.manifest")
    if "plugins" in section:
        plugins = _source_path(section["plugins"], f"{display}: fixture.plugins")
    return FixtureSpec(db=db, uploads=uploads, manifest=manifest, plugins=plugins)


def _string_list(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ProfileError(f"{where} must be a list of strings")
    return value


def _artifact_path(value: str, where: str) -> str:
    """Validate one workdir-relative artifact path from `[artifacts].paths`."""
    if not value.strip():
        raise ProfileError(f"{where} entries must not be empty")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path == Path("."):
        raise ProfileError(
            f"{where} entry {value!r} must be a relative path inside the stand "
            "(no '..', no leading '/')"
        )
    return value

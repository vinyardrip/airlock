# Airlock Stands Roadmap

**English** | [Русский](ROADMAP-STANDS.ru.md)

Status: Phases 0–7 implemented and covered by tests (Node/Python/Bash/PHP CLI
smoke profiles plus DDEV PHP/CMS stacks: WordPress, Laravel, Joomla, Drupal,
TYPO3, OpenCart, ocStore).
This document describes the second primitive for `airlock` — disposable
runtime stands for tests — and its implementation plan. It is intentionally
separate from [ROADMAP.md](ROADMAP.md), which tracks the existing sandbox
backlog.

## 1. Why

`airlock` currently isolates **code**: a sandbox is a full git clone with a
private bare remote, so work on a branch cannot damage the main tree or push
to GitHub. It does not isolate **runtime**: WordPress, databases, uploads,
ports, browser profiles and test fixtures still live in whatever project the
developer happens to use.

That causes the usual problems:

- tests mutate a working site and leave posts, options, uploads and caches
  behind;
- a test result depends on the state of the developer's database;
- two test runs cannot safely execute in parallel;
- a failed run leaves containers, volumes and temp directories that are hard
  to find later;
- CI and local runs use different setup steps.

The proposal is to add **stands** — short-lived, reproducible runtime
environments managed by `airlock`.

- **Sandbox** = isolated source tree for development.
- **Stand** = isolated runtime for integration/e2e tests.
- A stand may use a sandbox's tree as its source, but the two lifecycles are
  independent.

## 2. Principles

1. **Ephemeral by default.** A stand is created for a run and destroyed
   afterwards. `--keep` is an explicit debugging escape hatch.
2. **Never test in a working project.** Working databases, uploads and
   containers are read-only sources at most; tests get a fresh instance.
3. **Reuse the tools already installed.** WordPress stands use `dpx`/DDEV;
   Node/Python/Bash stands use the local toolchain. Do not introduce a second
   WordPress stack (`wp-env`, hand-written Docker Compose) without a concrete
   reason.
4. **Declarative profiles, explicit commands.** A profile describes the
   backend, source, fixture and test command. It does not hide arbitrary shell
   logic.
5. **Cleanup is part of the feature.** `try/finally`, signal handlers, a
   registry and an orphan scanner are required, not optional polish.
6. **Stdlib-only Python.** Same constraint as the rest of `airlock`; external
   tools are invoked through `subprocess` with argument lists, never
   `shell=True`.
7. **Local first, CI-friendly later.** The first version targets a developer
   machine. `--ci` is a mode, not a promise to become a CI matrix runner.

## 3. Concepts

| Term | Meaning |
| --- | --- |
| **Profile** | Declarative recipe: backend, source, fixture, seed, test command, timeout, artifacts. |
| **Instance** | One created stand with a unique id and state. |
| **Backend** | Driver that knows how to create/start/stop a runtime (`local`, `ddev`). |
| **Fixture** | Pinned database dump and uploads archive, plus a manifest with checksums and versions. |
| **Run** | One execution of the test command against an instance. |
| **Artifacts** | Logs, screenshots, traces and failure dumps preserved after the run. |

## 4. Proposed CLI

Existing commands stay unchanged. The new surface is a `stand` group:

```text
airlock stand list
airlock stand up <profile> [--id ID] [--keep] [--fixture PATH]
airlock stand run <id|profile> [--suite NAME] [--timeout 20m]
airlock stand test <profile> [--suite NAME] [--keep] [--ci] [--json]
airlock stand shell <id>
airlock stand status <id>
airlock stand logs <id> [-f]
airlock stand down <id> [--force]
airlock stand doctor [--orphans]
airlock stand prune [--dry-run]
airlock stand fixture build <profile>
```

Semantics:

- `stand test` is the common path: create → start → seed → run → collect →
  destroy. It returns the test command's exit code.
- `stand up` leaves the instance running for interactive debugging.
- `stand run` executes another suite against an existing instance.
- `stand down` is idempotent; `--force` kills a stuck backend.
- `stand shell` opens an interactive shell in a ready stand: `bash` in the
  workdir with the stand environment for the local backend, `dpx ddev ssh`
  in the web container for DDEV. The per-stand lock is held for the session.
- `stand list` shows profile, id, state, URL, age and workdir.
- `stand doctor` checks external tools (`dpx`, `ddev`, `docker`, `pnpm`,
  `playwright` when needed), stale registry entries and orphaned DDEV
  projects.
- `stand prune` removes stale metadata and backend resources after a crash;
  it also rotates terminal records FIFO — the newest 3 destroyed/failed are
  kept, older metadata and artifacts are deleted, kept (`ready`) stands and
  transitional states are never touched.

Exit codes: `0` success, `1` test failure, `2` usage/config error,
`3` environment/backend error. Cleanup failure is reported separately and
never masks the test result.

## 5. Architecture

Proposed package layout:

```text
airlock/
  stands/
    __init__.py
    models.py        # StandProfile, StandInstance, StandState, RunResult
    profiles.py      # TOML load, merge, validate
    registry.py      # instance metadata, list, orphan detection
    lifecycle.py     # state machine, cleanup, signal handling
    runner.py        # subprocess with timeout, logs, env allowlist
    backends/
      __init__.py
      base.py        # Backend protocol
      local.py       # temp dir + local command
      ddev.py        # dpx/DDEV + WP-CLI
    profiles/
      wordpress.toml
      node.toml
      python.toml
      bash.toml
```

`airlock/cli.py` adds a `stand` subparser and delegates to
`airlock.stands`. The existing `enter`, `merge`, `clean`, `list`, `check`,
`update` and `migrate` paths are not modified.

### Files and state

| Path | Purpose |
| --- | --- |
| `~/.config/airlock/stands/<name>.toml` | User-level profiles. |
| `<project>/.airlock/stands/<name>.toml` | Project-level profiles; override user profiles. |
| `${AIRLOCK_STAND_ROOT:-~/.cache/airlock/stands}/<id>/` | Ephemeral workdir (DDEV project, copied sources); under the home directory so Docker bind mounts keep the invoking user's ownership. |
| `~/.local/share/airlock/stands/<id>/stand.json` | Instance metadata and state. |
| `~/.local/share/airlock/stands/<id>/artifacts/` | Preserved logs, screenshots, traces, failure dumps. |
| `~/.local/share/airlock/fixtures/<profile>/` | Fixture archives and manifest. |

The workdir is intentionally outside the project tree. The metadata directory
survives cleanup so `stand list` and `stand doctor` can explain what happened.

### State machine

```text
creating -> starting -> seeding -> ready -> running -> collecting -> stopping -> destroyed
                 \_____________ failure _____________/          \-> failed
```

`lifecycle.py` owns transitions and guarantees:

- a lock file per instance prevents two runs from using the same id;
- `stand.json` is written before the backend starts, so a crash is visible;
- `finally` always calls `backend.stop()` and removes the workdir unless
  `--keep` was requested;
- `SIGINT`/`SIGTERM` trigger the same cleanup path;
- if cleanup itself fails, the instance is marked `orphan` and the exact
  manual command is printed.

## 6. Isolation contract

- **Unique DDEV project name**: `airlock-<profile>-<shortid>`, sanitized to
  DDEV's allowed characters and length.
- **Unique hostname**: `<project-name>.ddev.site`. No fixed host ports.
- **Separate database**: one DDEV project per stand means its own database
  container/volume; no shared database between runs.
- **Copied sources**: plugins and themes are copied into the stand, not
  symlinked from canonical repositories. A test must not be able to write
  back into a source checkout.
- **Immutable fixtures**: fixture archives are verified by checksum before
  import; a run never modifies the fixture in place.
- **Local backend**: servers bind to `127.0.0.1` on an allocated free port;
  the URL is passed to the test command.
- **No home mount**: only the stand workdir is exposed to the backend.
- **Environment allowlist**: `PATH`, `HOME` (stand-local), locale and
  explicitly declared variables. Secrets are passed only via
  `env_passthrough` in a profile and are never written to `stand.json`.
- **No push**: stands are test environments; they do not publish git
  branches or images.

## 7. Profiles

Profiles are TOML, loaded with stdlib `tomllib` (Python 3.11+). Precedence:

```text
CLI flags > project profile > user profile > built-in defaults
```

### Stack flags (naming agreement)

No standard convention exists for "flags that select a test stack", so
airlock reuses two known vocabularies instead of inventing names: ddev's
`--project-type` names for frameworks and tox-style
`<runtime>-<framework>` ids for the profiles they resolve to. A stack is
one runtime flag plus at most one framework flag; the pair resolves to a
profile name and the normal profile merge chain applies from there
(project/user layers still override built-ins). The table lives in
`airlock/stands/stacks.py` and is printed in `airlock stand --help`;
combos whose profile is not shipped yet stay visible and are refused with
a pointing error (§11):

```text
-bash           -> bash          (local backend)
-py             -> python        (local backend)
-node           -> node          (local backend)
-php            -> php           (local backend)
-php -wordpress -> wordpress     (ddev backend)
-php -laravel   -> php-laravel   (ddev backend)
-php -joomla    -> php-joomla    (ddev backend)
-php -drupal    -> php-drupal    (ddev backend)
-php -typo3     -> php-typo3     (ddev backend)
-php -opencart  -> php-opencart  (ddev backend)
-php -ocstore   -> php-ocstore   (ddev backend)
```

### WordPress

```toml
# <project>/.airlock/stands/wordpress.toml
[stand]
backend = "ddev"
timeout = "30m"
keep_artifacts = "on-failure"

[backend.ddev]
cms = "wordpress"
# All three test plugins require PHP 8.5+, so the version is pinned
# explicitly: DDEV's local default may be older (8.4 on this machine).
# Only `php` is implemented so far; the rest is the target schema.
php = "8.5"
database = "mariadb:11.8"
docroot = "web"
wp_version = "latest"

[source]
# Copied into the stand; never written back.
plugins = [
  "~/projects/work/plugins/mu-plugins/cfs_next",
  "~/projects/work/plugins/block-composer",
  "~/projects/work/plugins/furniture-constructor",
]
theme = "~/.config/airlock/stands/wordpress/theme"

[fixture]
db = "fixtures/wordpress/db.sql.gz"
uploads = "fixtures/wordpress/uploads.tar.zst"
plugins = "fixtures/wordpress/plugins.tar.gz"
manifest = "fixtures/wordpress/manifest.toml"

[seed]
command = ["wp", "eval-file", "tests/seed.php"]

[test]
command = ["./tests/wp/run.sh"]
env = { WP_DEBUG = "1" }
```

The DDEV backend exposes shims in a stand-local `bin/` directory:

- `wp` → `dpx ddev wp` executed in the stand workdir;
- `ddev` → `dpx ddev`;
- `php`/`composer` only if the profile needs host-side commands.

The test command runs on the host with:

```text
AIRLOCK_STAND_ID
AIRLOCK_STAND_PROFILE
AIRLOCK_STAND_BACKEND
AIRLOCK_STAND_DIR
AIRLOCK_STAND_URL
AIRLOCK_STAND_ARTIFACTS
```

This keeps Playwright on the host while WordPress runs in DDEV.

### Node

```toml
[stand]
backend = "local"
timeout = "10m"

[source]
path = "."
exclude = [".git", "node_modules", "dist", "playwright-report"]

[test]
command = ["pnpm", "test"]
```

The local backend creates a clean tree (for example with `git archive` or a
filtered copy), runs `pnpm install --frozen-lockfile` when needed, then the
test command. Node tests do not require DDEV or Docker.

### Python and Bash

```toml
[stand]
backend = "local"
timeout = "5m"

[test]
command = ["pytest", "-q"]
```

```toml
[stand]
backend = "local"
timeout = "2m"

[test]
command = ["./tests/run.sh"]
```

## 8. Fixtures

A fixture is built once and reused by many runs:

```text
airlock stand fixture build wordpress
```

Approximate build flow:

1. Create a normal stand with an empty database.
2. Install WordPress, plugins and the test theme.
3. Run the seed script (pages, fields, blocks, sample products).
4. Export the database (`dpx db snap` or `wp db export`).
5. Archive uploads and regular plugins (`wp-content/plugins`, e.g.
   WooCommerce); plugins under `[source].plugins` are mu-plugins and stay
   out of the snapshot because they are always redeployed from source.
6. Write `manifest.toml` with checksums, WP version, PHP/database versions
   (and WooCommerce's version when installed) and plugin commit SHAs.
7. Destroy the stand.

A test run verifies the manifest, replaces regular plugins, imports the
database and uploads, then runs the test command. If the fixture is missing,
the command fails with the exact `fixture build` invocation instead of
silently creating a new one.

Fixture contents must be synthetic. Do not export a real customer database.

## 9. WordPress stand on dpx/DDEV

Approximate sequence (verify exact flags against `dpx --help` before
implementation):

1. Create a DDEV project in the stand workdir:
   `dpx new --cms=wordpress --here` (or the current equivalent).
2. Set a unique project name and TLD; keep the default DDEV router.
3. `dpx ddev start`.
4. Install WordPress or import the fixture database.
5. Copy plugins/theme into `wp-content/`.
6. Activate plugins with `dpx ddev wp plugin activate`.
7. Import uploads and run the seed command.
8. Run `./tests/wp/run.sh`.
9. On failure: export the database, copy `wp-content/debug.log`, preserve
   Playwright traces and screenshots.
10. `dpx clean` or `ddev delete -Oy`; remove the workdir unless `--keep`.

Do not use `vite-bridge-boilerplate` or `grand-mebel` as the test site. They
are useful sources for DDEV configuration, the `wp eval-file` harness and
Playwright patterns, but their databases and uploads must stay untouched.

## 10. Test tiers

| Tier | Environment | When |
| --- | --- | --- |
| Unit | No stand, no Docker; pure PHP/JS/Python/Bash functions | Every commit / pre-commit |
| Integration | Ephemeral stand with real WordPress/DB | On demand, before merge, CI |
| E2E | Ephemeral stand + Playwright | Before release, nightly, on demand |

`airlock stand` is for integration and e2e. Unit tests should keep running
directly in the sandbox (`pytest`, `pnpm test`, etc.) so the fast feedback
loop stays fast.

## 11. Roadmap

### Phase 0 — Contract and documentation

- Finalize this document, the profile schema and the CLI contract.
- Decide the stand root, id format and exit codes.
- Add `airlock stand --help` text only; no backend work.

Acceptance: the design is reviewed and no implementation detail contradicts
the existing sandbox model.

### Phase 1 — Skeleton and local backend

- `models.py`, `profiles.py`, `registry.py`, `runner.py`.
- `airlock stand list/up/run/down/doctor` with a local backend.
- Temp workdir, command timeout, logs, artifacts, cleanup.
- Tests using a fake profile (`bash -c 'echo ok'`).

Acceptance: `airlock stand test bash` creates and destroys a stand; a failing
command returns non-zero; no directory or process is left behind.

### Phase 2 — Registry, profiles and orphan detection

- User/project TOML profiles and merge precedence.
- `stand.json`, lock files, `stand list/status/logs`.
- `stand doctor --orphans` and `stand prune`.
- `--keep` and artifact preservation.
- FIFO retention of terminal records: `down`/`prune` keep the newest 3
  destroyed/failed entries and delete older metadata with their artifacts.

Acceptance: after a simulated crash (`kill -9`), `doctor` reports the orphan
and `prune` removes it without touching healthy stands; repeated
create/destroy cycles never accumulate terminal records beyond the limit.

### Phase 3 — DDEV backend

- `backends/ddev.py` using `dpx`, not raw `ddev` in user-facing paths.
- Create/start/stop/delete, health check, WP-CLI shim.
- Minimal WordPress profile with an empty database.

Acceptance: `airlock stand test wordpress` installs WordPress, reaches the
site over HTTP, runs `wp core is-installed`, and removes the DDEV project
afterwards.

### Phase 4 — Fixtures and plugin profiles

- Fixture build/verify and manifest.
- Profiles for `cfs_next`, `block-composer` and `furniture-constructor`.
- WP-CLI `eval-file` tests and seed scripts.
- WooCommerce fixture on PHP 8.5 (all three plugins require it; the fixture
  pins the plugin code alongside data).

Acceptance: a clean run imports the fixture, activates all three plugins and
WooCommerce, passes the smoke suite on real products and admin screens, and
the manifest records exact plugin commits and the WooCommerce version.

### Phase 5 — E2E and artifacts

- Playwright against `AIRLOCK_STAND_URL`.
- Screenshots, traces, HTML report, failure database dump.
- `--keep` debugging workflow.

Acceptance: a deliberately failing e2e test leaves artifacts and a kept
stand; a passing run leaves no workdir and no DDEV project.

### Phase 6 — Hardening and CI mode

- `--ci` (no prompts, machine-readable summary), `--json`.
- Parallel stands with unique names and ports.
- Timeouts, disk-usage guard, `doctor` checks for external tools.
- Documentation and examples.

Acceptance: two stands run in parallel without collisions; a stuck backend is
killed and reported; CI mode never waits for input.

### Phase 7 — More stacks

- Built-in profiles for Node, Python, Bash and PHP CLI (`node`, `python`,
  `bash`, `php`).
- PHP frameworks and CMS on DDEV: Laravel (`php-laravel`), Joomla
  (`php-joomla`), Drupal (`php-drupal`), TYPO3 (`php-typo3`), OpenCart
  (`php-opencart`), ocStore (`php-ocstore`).
- Optional remote backend (SSH/container host) only if a real need appears.

Acceptance: each stack has a smoke profile and a documented example.

## 12. Risks and open questions

- **DDEV startup cost.** Mitigate with image caching, a warm fixture and an
  optional `--reuse` mode that restores the database instead of creating a
  new project.
- **Disk usage.** WordPress + DDEV + Playwright browsers add up. Add a size
  check, `prune` and a configurable retention policy.
- **DDEV name/TLD collisions.** Use a unique suffix and sanitize names; test
  parallel creation early.
- **Fixture drift.** Pin checksums and plugin commits; rebuild explicitly,
  never implicitly.
- **Plugin install strategy.** Copying is safer; symlinking is faster. Start
  with copying and measure.
- **Secrets and real data.** Fixtures must be synthetic; profiles must not
  embed tokens.
- **CI environment.** Docker-in-Docker and DDEV availability vary. Start with
  local `--ci`; add a hosted runner only after the local path is stable.
- **Platform support.** Linux first; macOS later; Windows is out of scope for
  now.
- **Naming.** "Stand" is used here to avoid overloading "environment"; the CLI
  name can still change before Phase 1.

## 13. Non-goals

- Replacing `dpx`/DDEV or reimplementing WordPress provisioning.
- Production deployment, backups or monitoring.
- Running untrusted repositories or arbitrary code from third parties.
- A full CI matrix runner in the first version.
- Remote/cloud stands, a GUI or a hosted service.

## 14. Relation to the AIRLOCK plan

- **AIRLOCK Phase 5** defines the stand content: WordPress first, then Node,
  Bash and Python.
- **AIRLOCK Phase 6** defines the `airlock stand` subsystem: profiles,
  backends, registry, lifecycle, cleanup and CI mode.
- This document is the approximate implementation roadmap. Detailed decisions
  and deviations belong in `.ck/PLAN.md` as work starts.

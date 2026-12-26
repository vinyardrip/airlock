# airlock

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**English** | [Русский](README.ru.md)

Dev-sandbox isolation for internal tools. `airlock` clones the current project
into an isolated sandbox under `~/sandboxes/`, opens a guarded subshell there,
and merges the result back into the main working tree only after an explicit
review step. The main repo is never touched by accident.

Repository: <https://github.com/vinyardrip/airlock>

Cookbook with daily recipes for sandboxes and stands (in Russian):
[docs/](docs/).

Requires: Python 3.11+, git and [mise](https://mise.jdx.dev) — mise is a hard
requirement: the version features (`check`, `update`) go through it, and a
sandbox installs its pinned tools with `mise install` on entry. Python
standard library only — no third-party dependencies.

## Install

```text
git clone https://github.com/vinyardrip/airlock.git
cd airlock
pip install -e .          # add '.[dev]' to also get the test suite (pytest)
```

There is no PyPI release, by design (see `.ck/PLAN.md`, Phase 5).

### Update

```text
cd ~/projects/my/airlock
git pull
```

The install is editable (`pip install -e`), so pulled changes apply
immediately — no reinstall step. One exception: if the update changed
`pyproject.toml` (dependencies), run `pip install -e .` once more.

To see which version you are on:

```text
airlock --version       # e.g. airlock 1.1.0
git log -1              # the last commit pulled into the repo
```

Since releases are git-based, `git log -1` is the real "what changed" pointer.

### Uninstall

```text
pip uninstall airlock                          # or: uv tool uninstall airlock
rm -rf ~/projects/my/airlock                   # the cloned repo
rm -rf ~/sandboxes/ ~/.local/share/airlock/    # optional: sandboxes + bare remotes
```

Before the optional last line, run `airlock list` and merge what you need —
sandboxes and bare remotes are unrecoverable once removed.

## Daily usage

### 1. Start working: enter the sandbox

From the project root:

```text
cd ~/projects/my/myproject
airlock enter
```

The project is cloned into `~/sandboxes/<project>_<id>`, pinned tool versions
are installed (`mise install`), and you land in a subshell with
`AIRLOCK_ACTIVE=1`, `AIRLOCK_MAIN`, `AIRLOCK_SANDBOX`, `AIRLOCK_BASE_SHA`,
`AIRLOCK_BASE_REF` and `AIRLOCK_VERSION` set, and with the guarded git wrapper
(`airlock/bin`) prepended to `PATH`. For zsh, airlock points `ZDOTDIR` at a
generated shim and owns the prompt: a bright-red `sb:<id> v<ver> <sha>`
segment (with `*` for uncommitted changes and `base+N` when the main copy has
advanced) plus an OSC 2 window title. The user's `.zshrc` is not sourced;
the shim is removed when the subshell exits. Everything you do happens in the
clone. The main working tree is protected: `git checkout`/`switch` are blocked
there, pushes go only to the sandbox's private bare remote, and repo-level git
hooks are neutralized.

### 2. Know your versions (optional)

```text
airlock check
```

For every pinned tool, `airlock` asks mise for the latest version and compares:

- `[ok]` — the pin is current (or behind within policy, shown as `[behind]`);
- `[OUTDATED]` — the pin is more than one release line behind `mise latest`
  (e.g. python `3.12` vs `3.15`). Exit code is `1`, so it is script-friendly;
- `[MISSING]` — the project uses a tool (`package.json` engines,
  `requires-python` in `pyproject.toml`) that is not pinned in the version
  config.

These commands rely on mise: without it, `check` degrades gracefully (each
tool shows `[unknown]`), while `update` fails with an explicit error. If you
see `[unknown]` on every line, mise is missing or not on `PATH`.

To actually bump a version, do it inside the sandbox: `airlock update python`
pins `mise latest`, reinstalls the tools and runs the project's tests. The
change stays uncommitted for the merge.

### 3. Pause: the work is NOT ready

Just leave:

```text
exit
```

Nothing is merged. The sandbox stays in `~/sandboxes/<project>_<id>` with all
your work — committed and uncommitted alike. Resume later with the full
guarded environment (wrapper on `PATH`, `AIRLOCK_*` markers, prompt shim):

```text
airlock resume
```

The sandbox remembers its main project and base commit in
`.git/airlock.json`, so `base+N` and the deferred-merge guards keep working.
A plain `cd ~/sandboxes/<project>_<id>` still works, but gives you a normal
shell without the interactive git wrapper.

### 4. Finish: the work IS ready

**Commit inside the sandbox first.** The merge refuses to run while the
sandbox tree is dirty — merging into a dirty tree is the classic way to
clobber work, so `airlock` checks both repos before doing anything:

```text
git add -A && git commit -m "my change"
exit
```

Then merge from the project root:

```text
cd ~/projects/my/myproject
airlock merge
```

`airlock merge` pushes your sandbox branch to the private bare remote, fetches
it into the main repo, shows what will be merged (a `--stat` summary plus a
separate diff of version configs), and asks:

```text
Proceed with merge? [y/N]:
```

Enter or `n` aborts without touching anything; `y` merges. If the selected
sandbox is behind `main` (its branch is an ancestor of the current `HEAD`),
airlock warns and requires one more confirmation instead of silently doing
nothing:

```text
[!] This sandbox is behind main. Merging it will not bring new changes (or will revert).
```

If `.tool-versions`/`mise.toml` changed, `mise install` runs in the main
project afterwards (a missing mise is a warning, never a failure).

Finally, clean up:

```text
airlock clean
```

Deleting a sandbox is destructive, so you always confirm by typing `yes` —
with or without `--force`. Before deleting, `airlock` refuses if the tree is
dirty or the branch holds commits that never reached the bare remote (that
work would be lost); `--force` bypasses those checks, never the confirmation.

**Publish from the main project:**

```text
git push
```

This step is manual and mandatory: sandboxes strictly cannot push to GitHub —
that is a deliberate security boundary, so nothing can reach the public
remote from inside a sandbox, even by accident. After the merge, publishing
happens from the main repo, where you can see exactly what you are pushing.

### Picking the sandbox (smart selection)

You almost never type the full id. Without an argument, `merge`/`clean`/`resume`
look at the current project: one sandbox is auto-selected
(`[i] Auto-selected sandbox: ...`), several produce a numbered list **sorted
newest first** — entry 1 is the latest sandbox, so Enter picks the freshest
work, not an old archive. Each line shows the sandbox state plus its HEAD
commit (short hash, exact semver tag when present, truncated subject and
creation date), so it is clear what would be merged:

```text
[i] Multiple sandboxes for 'airlock':
  1) airlock_20261119_042134 [clean]  -  4cf8d09 docs: align documentation (2026-11-19)
  2) airlock_20261118_131233 [clean]  -  141dcdc v1.0.0 chore: release v1.0.0 (2026-11-18)
Select sandbox [1-2] (default 1):
```

Choosing an older entry asks for an extra confirmation:

```text
[!] Warning: You selected an older sandbox. Newer sandboxes exist. Are you sure? [y/N]:
```

A partial id works too: `airlock merge 003629`. `airlock list` uses the same
newest-first order and adds `Created`, `Used` and `Merged` columns
(`2026-11-19 04:21`, last entry into the sandbox, and whether the branch is
already in main).

## Command reference

| Command | Purpose |
| --- | --- |
| `airlock enter` | Clone the current project into `~/sandboxes/<project>_<id>`, set up the bare remote, open a guarded subshell. |
| `airlock resume [<id>]` | Re-enter an existing sandbox with the same guarded environment (wrapper on `PATH`, `AIRLOCK_*` markers, prompt shim). |
| `airlock merge [<id>]` | Push the sandbox branch, show the version-config diff separately, confirm (y/N), merge into the main repo; runs `mise install` if version configs changed. |
| `airlock list` | All sandboxes (newest first) with project, id, creation date, last-used time, branch, clean/dirty status and whether the sandbox's own commits are already in main. |
| `airlock clean [<id>]` | Delete a sandbox; refuses when the tree is dirty or commits are unpushed (`--force` bypasses the checks but still asks to type `yes`). |
| `airlock check` | Compare pinned tool versions with `mise latest`; flags outdated pins and tools used by the project but not pinned. |
| `airlock update <tool>` | Inside a sandbox only: bump a pinned tool to `mise latest`, run `mise install`, run the project's tests. |
| `airlock migrate versions` | Convert a simple `.tool-versions` into `mise.toml` (strict scope; try `--dry-run` first). |
| `airlock stand test <profile> [--json] [--ci]` | Ephemeral runtime for integration/e2e tests: create → run → destroy; returns the test command's exit code. `--ci` implies `--json` and sets `CI=1`. |
| `airlock stand up/run/down` | The same lifecycle by hand: create a stand, run tests on it repeatedly, destroy it. `down --force` kills a stuck DDEV project. |
| `airlock stand status/logs <id>` | One stand's full state (lock, artifacts, last error) / its run log (`-f` follows a live run). |
| `airlock stand shell <id>` | Interactive shell in a ready stand: `bash` in the workdir for local, `dpx ddev ssh` in the container for DDEV; holds the stand lock. |
| `airlock stand doctor [--orphans]` | Backend tools + registry consistency; `--orphans` also scans the work root. |
| `airlock stand prune [--dry-run]` | Repair crashed stands, delete corrupt records and leftover/unrecorded work directories; rotate old metadata (newest 3 destroyed/failed kept). |

## Runtime stands (experimental)

A sandbox isolates **code**; a *stand* isolates **runtime** — a disposable
environment for integration/e2e tests, so tests never touch a working
WordPress/database/uploads. A stand is created for one run and destroyed
afterwards. Design and phased roadmap: [ROADMAP-STANDS.md](ROADMAP-STANDS.md).
Recipes (in Russian): [docs/stands-quickstart.md](docs/stands-quickstart.md);
CLI/library utility testing: [docs/stands-utilities.md](docs/stands-utilities.md);
Playwright e2e and artifacts: [docs/stands-e2e.md](docs/stands-e2e.md).

```text
airlock stand test bash        # smoke check: create → echo ok → destroy
airlock stand test -php -wordpress # stack shorthand: resolves to the `wordpress` profile
airlock stand test ./my.toml   # your profile: backend, source, seed, test command
airlock stand test wordpress   # real DDEV WordPress: install → wp core is-installed → destroy
airlock stand test my.toml --keep   # keep the stand after the run for debugging
airlock stand test my.toml --json   # one JSON object: exit code, log, artifacts, state
airlock stand test my.toml --ci     # CI mode: JSON + CI=1 for the test command
airlock stand up ./my.toml     # keep the stand for interactive debugging
airlock stand run <id>         # re-run tests on it
airlock stand shell <id>       # interactive shell inside the stand
airlock stand status <id>      # state, lock, artifacts, last error
airlock stand logs <id> [-f]   # print (or follow) the run log
airlock stand down <id>        # destroy
airlock stand down <id> --force # kill a stuck backend, then remove it
airlock stand doctor --orphans # tools + registry consistency + work-root scan
airlock stand prune            # repair crashed stands, clean stale leftovers
```

Profiles are TOML with a merge chain: built-in (`bash`, `node`, `php`,
`php-drupal`, `php-joomla`, `php-laravel`, `php-ocstore`, `php-opencart`,
`php-typo3`, `python`, `wordpress`) < user
(`~/.config/airlock/stands/<name>.toml`) < project
(`<project>/.airlock/stands/<name>.toml`) — tables merge recursively,
scalars replace, and a typo in any layer is an error. Sources are copied
(never symlinked) into a working directory under
`${AIRLOCK_STAND_ROOT:-~/.cache/airlock/stands}`, the test command runs
with an allowlisted environment (`PATH`, `TERM`, locale, stand-local `HOME`,
`AIRLOCK_STAND_*` variables) and a per-run timeout. A per-stand lock file
excludes concurrent operations; a run killed mid-flight (e.g. `kill -9`)
leaves the stand detectable by `stand doctor` and repairable by
`stand prune`. Failing runs keep their log under
`~/.local/share/airlock/stands/<id>/artifacts/` (the `keep_artifacts`
policy controls this). The test command writes artifacts to the staging
directory in `AIRLOCK_STAND_ARTIFACTS`; `[artifacts].paths` adds workdir
paths such as `playwright-report` and `test-results`, and
`[artifacts].dump_db = "on-failure"` preserves a SQL dump for DDEV profiles.
Records outlive the working directory so
`stand list`/`stand doctor` can explain what happened; destroyed/failed
records are rotated FIFO — the newest 3 are kept, older metadata and
artifacts are removed, while kept (`ready`) and transitional stands are
never touched. Exit codes: 0 ok, test command's own code on failure,
2 usage/config, 3 environment/backend.

`stand test --json` prints one machine-readable summary object;
`--ci` implies it, sets `CI=1` for the test command and never prompts.
Stand ids are unique and the DDEV backend derives a unique project name and
hostname per stand, so parallel runs do not collide. Creation is refused
when the work-root filesystem has less than `AIRLOCK_STAND_MIN_FREE_GB`
(default 1 GiB; `0` disables the guard); `stand doctor` reports the same
check. A genuinely stuck DDEV project can be removed with
`stand down <id> --force`, which falls back to removing only the containers
and volumes labeled with that stand's DDEV project name.

Stack flags are shorthand over profile names: one runtime flag
(`-bash`, `-py`, `-php`, `-node`) plus at most one framework flag
(`-wordpress`, `-laravel`, `-joomla`, `-drupal`, `-typo3`, `-opencart`,
`-ocstore`) resolve to a profile name (`wordpress`, `php-laravel`, …) through
the same merge chain — project/user layers still override them. No standard
convention exists for this, so airlock reuses ddev's project-type names and
tox-style `<runtime>-<framework>` ids; the full table is in
`airlock stand --help`.

The `ddev` backend runs a real PHP/CMS stack on DDEV via `dpx` (requires
`dpx`, `ddev` and Docker): the stand's working directory becomes a DDEV
project configured with `[backend.ddev].project_type` (or `cms`, default
`wordpress`; `opencart`/`ocstore` map to DDEV's `php`), optional `docroot`
(defaulting to `public` for `laravel`/`typo3`, `web` for `drupal*`), and
optional `php` version. Every `ddev` stand puts a `ddev` shim on PATH
(`dpx ddev "$@" --here`) so test/seed commands can run `ddev exec ...`,
`ddev composer ...`, `ddev artisan ...`, etc.; WordPress stands also install
WordPress with an empty database, add a `wp` shim (`dpx ddev wp "$@" --here`),
and deploy `[source].plugins` as must-use plugins: each repo's payload (its inner `<name>/`
directory when present, else the repo root) goes to
`wp-content/mu-plugins/<name>/`, and the entry-point loader (a root
`*loader*.php` or a file named after the repo) lands on the `mu-plugins/`
root — WordPress only autoloads that level, and each loader's
`__DIR__`-relative requires expect exactly this layout. Deployment happens
after `wp core install`, because that command boots WordPress with
mu-plugins already loaded and plugins that touch the database on boot
cannot survive the not-yet-installed tables.

Fixtures pin the seed data (ROADMAP-STANDS.md §8): `airlock stand fixture
build <profile>` creates a fresh stand, runs the profile's seed command,
exports the database and uploads (`db.sql.gz`, `uploads.tar.gz`), archives
regular plugins (`plugins.tar.gz`, e.g. WooCommerce) and writes a
`manifest.toml` with SHA-256 checksums, WP/PHP/database versions (plus
WooCommerce's when installed) and the exact plugin commit of every
`[source].plugins` entry. Files land in
`~/.local/share/airlock/fixtures/<profile>/`; the manifest is written last,
so a failed build never leaves one pointing at partial files. Every
`stand test`/`stand up` of a profile with a `[fixture]` section verifies
the checksums, replaces regular plugins, imports the database, replaces
uploads and rewrites the build-time URL (`wp search-replace
--skip-columns=guid`). A missing fixture fails with the exact `fixture
build` invocation instead of silently creating one. Two deviations from the
roadmap sketch: uploads are
`.tar.gz` (the standard library has no zstd), and when a fixture is
imported the profile's `seed_command` is skipped — the seed ran once at
build time and is baked into the snapshot. Fixture contents must be
synthetic; never export a real customer database.

## Bootstrap: airlock sandboxes itself

There is no special "self" mode — and none is needed. Project detection is a
plain walk up to the nearest `.git` (`airlock/project.py`), so the `airlock`
repository is just another project. Running `airlock enter` from the airlock
repo root creates an `airlock_<id>` sandbox with exactly the same mechanics
and guardrails as for any other project:

```text
cd ~/projects/my/airlock
airlock enter                  # sandbox airlock_<id>, branch sandbox/<id>
pytest tests/ -v               # the whole suite runs inside the sandbox
exit
airlock merge                  # review the diff, confirm y/N — or discard: airlock clean
```

This is the proof that the tool is generic and not hardcoded to any particular
project: `airlock` dogfoods its own isolation. Until the explicit merge, the
main working tree stays untouched.

Note: the sandbox receives `mise install` on entry, so the pinned Python (and
any other pinned tools) is ready to use. Gitignored files (`.venv` and friends)
are not cloned — run tests through the same mise shims as in the main repo.

## Status

Phase 5 is complete. Shipped and piloted: the core cycle (enter → work →
merge → clean) on Python, Bash and PHP stacks, self-bootstrap of the airlock
repo itself, smart sandbox selection, and this documentation set —
[README.md](README.md), [ARCHITECTURE.md](ARCHITECTURE.md), [ROADMAP.md](ROADMAP.md),
the cookbook in [docs/](docs/) and `.ck/PLAN.md` (decision history). Future
work — `mise.toml` ranges, other tool managers, a single-binary build — is
tracked in [ROADMAP.md](ROADMAP.md). The proposed runtime stands for
multi-stack integration/e2e tests are in [ROADMAP-STANDS.md](ROADMAP-STANDS.md)
(Russian: [ROADMAP-STANDS.ru.md](ROADMAP-STANDS.ru.md)).

## License

[MIT](LICENSE) — © 2026 vinyardrip.

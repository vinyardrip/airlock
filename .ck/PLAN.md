# Airlock: Dev-Sandbox Implementation Plan
## Current Sprint
**Objective:** Build `airlock` as a standalone Python tool (separate private repo) and validate the full dev-sandbox cycle on `context-keeper`. `ck-dev` and `.sandbox/` are NOT touched — they serve a different purpose (test isolation for `ck` itself).

**Architectural decisions (fixed, see Phase 5 for rationale):**
- Isolation: `git clone --local` + bare-remote at `~/.local/share/airlock/remotes/<project>.git`. NOT `git worktree`.
- Sandboxes live in `~/sandboxes/<project>_<id>/` (not hidden).
- Control: `airlock enter/exit/list/clean`, subshell with `PS1` marker.
- Push to GitHub from sandbox is forbidden (upstream = `no_push` URL + git wrapper).
- `git checkout`/`switch` in the main directory is blocked while a sandbox is active (git wrapper in subshell `PATH`).
- Tests run inside the sandbox.
- Version format: `.tool-versions` (simple, one version per tool). `mise.toml` read-support from day one; conversion is opt-in.
- Language: Python (managed via `uv` through `mise`).
- Repo: separate, private, `gh repo create airlock --private`.
- No publication (no PyPI, no curl|bash). Installed as a local script (`~/.local/bin/airlock` → symlink to repo). Update via `git pull`.

**Guardrails:**
- `airlock clean` must refuse if the sandbox has uncommitted changes or unpushed commits in the bare-remote.
- Merge into the main directory must show a separate diff for version configs (`.tool-versions`, `mise.toml`, `pnpm-lock.yaml`, `package.json`, `pyproject.toml`, `requirements*.txt`).
- `git push upstream` from sandbox must be impossible even if the wrapper fails (upstream URL = `no_push://`).
- `airlock enter` must determine the effective version config by mise rules: nearest file to project root wins; on the same level `mise.toml` > `.tool-versions`. If both exist in the same directory — warn, work with `mise.toml`.

  - `gh repo create airlock --private`.
  - Python package layout (`airlock/` + `tests/` + `pyproject.toml`).
  - `uv tool install --editable` or `~/.local/bin/airlock` symlink.
  - `airlock --version`, `airlock --help`.

  - `airlock enter` without arguments: walk up to `.git`, take `basename` of the directory containing it as the project name.
  - Fallback markers if no `.git`: `mise.toml` / `.tool-versions` / `package.json` / `pyproject.toml` / `.ck/`.
  - If nothing found: clean error, suggest `airlock enter <name>`.

  - Create `~/sandboxes/<project>_<id>/` (id = short timestamp or short hash).
  - `git clone --local` from the main directory.
  - Configure `origin` = bare-remote at `~/.local/share/airlock/remotes/<project>.git` (create if missing).
  - Configure `upstream` = GitHub URL from the main directory's `origin`, but with `no_push://` as push URL.
  - Run `mise install` in the sandbox (versions from the effective config).
  - Launch subshell: `cd` into sandbox, `PS1` marker (`(airlock:ck) $`), `PATH` prepended with wrapper `git`.

  - Wrapper script in `~/.local/share/airlock/bin/git` (prepended to `PATH` in subshell).
  - Block `git push` to `upstream` (any remote whose push URL is not the bare-remote).
  - Block `git checkout`/`switch` in the main directory (detect: `pwd` outside sandbox and sandbox is active).
  - Block dangerous global commands: `git config --global`, `git remote add upstream`, `git remote set-url upstream`.
  - Environment scrubbing: unset all `GIT_*` env variables before calling the real git (prevents `GIT_SSH_COMMAND` injection).
  - Force `core.hooksPath=/dev/null` and `diff.external=` (neutralize repo-level hooks and external diffs).
  - Log blocked commands to `.sandbox/airlock_git_guard.log` for traceability.
  - Pass through everything else to the real `git`.

  - `exit` from subshell → return to main directory.
  - `airlock exit --merge` (or `airlock merge <project>_<id>`): show diff of version configs separately, then `git fetch <bare> && git merge <branch>` in the main directory.
  - On merge: run `mise install` / `pnpm install` / `uv sync` in the main directory as needed.

  - `list`: active sandboxes under `~/sandboxes/`, with project name, id, branch, `git status --porcelain` summary.
  - `clean <project>_<id>`: refuse if uncommitted changes or unpushed commits; `--force` to override (with confirmation).

  - Module `airlock/versioning/` with a common interface: `read_versions(project_root) -> dict`.
  - `.tool-versions` parser (simple `tool version` lines).
  - `mise.toml` reader via `tomllib` (stdlib).
  - Effective config resolution: nearest file wins, `mise.toml` > `.tool-versions` on the same level, warn on both-in-same-dir.

  - For each tool in the effective config: compare to current LTS/stable (`mise latest <tool>`).
  - Flag outdated versions (policy: configurable in `~/.config/airlock/policy.toml`, default: warn if > 1 major behind LTS).
  - Coverage check: tools used by the project (from `package.json` engines, `pyproject.toml` requires-python, `Cargo.toml`) but absent from the effective config → warn.
  - Suggest `airlock migrate versions` if `.tool-versions` exists and `mise.toml` does not.

  - Inside sandbox only (refuse in main directory).
  - Update `.tool-versions` to current LTS/stable for that tool.
  - Run `mise install` in the sandbox.
  - Run the project's test command (detect: `package.json` scripts.test, `pyproject.toml` pytest, `Makefile test`, `tests/run.sh`).
  - Report pass/fail; leave changes in sandbox for merge.

  - Narrow scope: simple `.tool-versions` (`tool version` per line) → `mise.toml` (`tool = "version"`).
  - Refuse on: `path:`, `ref:`, fallback lists, existing `mise.toml` with sections other than `[tools]`.
  - `--dry-run`: show what would be written.
  - Confirmation prompt; non-interactive without `--force` → refuse.
  - README must state explicitly: what it does, what it does NOT do, and that unsupported cases must be migrated by hand.

  - Full cycle: `airlock enter` in `context-keeper` → make a small feature → `airlock update <tool>` (dry-run at least) → run `ck` tests inside sandbox → `airlock exit --merge` → verify main directory is untouched except merged changes.
  - Verify guardrails: `git push upstream` fails, `git checkout` in main directory fails while sandbox active, `airlock clean` refuses with uncommitted changes.
  - Verify version config diff is shown separately on merge.

**Done when:** full cycle works on `context-keeper`; all guardrails verified; no changes leaked to the main directory except via explicit merge; `airlock` itself is installable and runnable.
**Objective:** Prove `airlock` is stack-agnostic by using it on its own repo.

  - From inside the `airlock` repo, create a sandbox of `airlock` itself.
  - Same clone+bare mechanics, no special-casing.

  - `pytest` (or the project's test runner) inside the sandbox.
  - Verify that tests pass and that the sandbox is isolated (main repo untouched).

  - README section: "airlock tests itself via `airlock enter --self`".
  - This is the proof that the tool is generic, not hardcoded to `ck`.

**Done when:** `airlock enter --self` works, tests pass inside the sandbox, main repo untouched.
**Objective:** Eliminate the split-brain between `/home/erip/projects/my/context-keeper` (SSoT) and `/home/erip/projects/sandbox/bash/context-keeper` (experimental). This phase is about directories and files — it does not touch `airlock` architecture.

**Guardrails:**
- Clean Git working tree in the SSoT repo before any transfer.
- Keep a compressed backup of the experimental repo until Phase 3 is validated.
- No changes to `ck` code, `.sandbox/`, or `ck-dev` in this phase.

  - Diff the experimental repo against the SSoT repo (exclude `.git/`, `.sandbox/`).
  - Create a tarball backup of the experimental repo (`ck_sandbox_backup_$(date +%s).tar.gz`) in `~/.local/share/airlock/backups/` (not `/tmp`).
  - Run `git status --porcelain` in SSoT; must be empty before proceeding.

  - Migrate any experimental bash scripts, configs, or CLI improvements from the sandbox into the SSoT repo.
  - Run `shellcheck` on migrated scripts.
  - Ensure English documentation and comment standards are maintained.

  - Identify valuable testing assets in the experimental repo's `.sandbox/`.
  - Do NOT move them into SSoT `.sandbox/` (that directory is for `ck` test isolation, not a storage).
  - If assets are reusable — move to `tests/fixtures/`; otherwise archive with the backup.

  - Run the baseline `ck` test suite (`pytest`) in SSoT; must pass.
  - `git bundle create` the experimental repo history into `~/.local/share/airlock/backups/`.
  - Remove the experimental repo directory only after Phase 3 is validated and the bundle is confirmed readable.

**Done when:** SSoT passes `pytest`, experimental repo is archived (tarball + bundle), no split-brain remains, `git status` in SSoT is clean.
**Objective:** Apply the validated architecture to the remaining internal tools, one at a time.

**Guardrails:**
- Sequential rollout: fully validate one project before starting the next.
- Never touch client/customer directories (`cpukomplekt`, `steptec`, `evakuatori`) — allowlist only the four named tools.

  - Map current repo locations and test setups for `dpx`, `vite-bridge`, `vite-njk-trace`, `njk-frontmatter`.
  - Identify any split-brain repos among them (same as Phase 3 for `ck`).

  - `airlock enter` → tests → `airlock exit --merge`.
  - Validate bash stack runner.

  - `airlock enter` → tests → `airlock exit --merge`.
  - Validate node stack runner (pnpm).

  - Same cycle.

  - Same cycle.

  - Confirm that `airlock update` and test detection work for bash, node, python, mixed.
  - Document any per-project overrides needed (e.g., custom test command in `.airlock.toml`).

**Done when:** all four tools run through `airlock` end-to-end; no client directories touched; test detection works for all stacks in use.
**Objective:** Write down architectural decisions so they are not re-litigated in six months.

  - Architecture: clone+bare (and why not worktree — history isolation, not push blocking).
  - Sandbox layout: `~/sandboxes/<project>_<id>/`, bare-remotes in `~/.local/share/airlock/remotes/`.
  - Control: `enter/exit/list/clean`, subshell with `PS1` marker.
  - Guardrails: no_push upstream, git wrapper, clean-guard, merge diff for version configs.
  - Version adapter: reads `.tool-versions` and `mise.toml`; effective config by mise rules; warn on both-in-same-dir.
  - `migrate versions`: narrow scope, what it does NOT do, hand-migration required for unsupported cases.
  - `check`/`update`: outdated-version detection, coverage check.
  - Relationship with `ck`: `airlock` is standalone, `ck-dev`/`.sandbox/` untouched (different purpose).

  - Install (local script, `git pull` to update).
  - Quick start: `airlock enter` in a project.
  - Common workflows: feature dev, version update, merge.
  - Limitations (explicit): no publication, no CI matrix, supports only `.tool-versions` + `mise.toml` (read), no other tool managers.
  - Security: `airlock` is designed for TRUSTED local repositories only. Cloning or running code from untrusted remote repositories is out of scope. Git wrapper blocks global config changes, hooks, and pushes to GitHub.

  - `mise.toml` full support (ranges, `[env]`, `[tasks]`) — if needed.
  - Support for other tool managers (asdf without mise, nvm, pyenv) — if the tool ever goes public.
  - Public release (PyPI, curl|bash) — explicitly out of scope for now.

**Done when:** `airlock.md` and README are written, EN+RU, and a new reader can understand the architecture and limitations without re-reading this plan.
**Objective:** Isolate *runtime* (WordPress, databases, uploads, ports) the way the sandbox isolates *code*: short-lived, reproducible test environments created per run and destroyed afterwards. Full design and phase plan: [ROADMAP-STANDS.md](ROADMAP-STANDS.md) (EN/RU). Decisions and deviations are recorded here as work proceeds.

**Fixed decisions (Phase 0 contract, implemented 2026-12-02):**
- Stand working root: `${AIRLOCK_STAND_ROOT:-~/.cache/airlock/stands}/<id>/` — outside any project tree, removed on destroy; under `$HOME` because some Docker setups bind-mount `/tmp` paths with a different owner.
- Metadata root: `~/.local/share/airlock/stands/<id>/` (`stand.json` + `artifacts/`) — outlives the working directory so `list`/`doctor` can explain what happened.
- Stand id: `<profile>-<YYYYMMDD_HHMMSS>-<hex4>` — same timestamp shape as sandbox ids plus a random suffix; profile names validated `[a-z0-9][a-z0-9_-]*` (DDEV-safe for Phase 3).
- Exit codes: 0 ok, 1 test failure (test command's own code passed through), 2 usage/config, 3 environment/backend; cleanup failure reported separately, never masks the test result.
- States: `creating → starting → seeding → ready → running → collecting → stopping → destroyed`; `failed` = stand-level failure only (backend/env/interrupt) — a failing test command still ends `destroyed` with its exit code; stuck cleanup → `orphan`. `down` repairs `failed`/`orphan` stands.
- Profile schema: strict TOML — unknown sections/keys are errors; `[fixture]` and the `ddev` backend rejected until their phases; env values must be strings; secrets only via `env_passthrough` (never written to `stand.json`).
- Env allowlist for test commands: `PATH`, `TERM`, locale, `TZ`, stand-local `HOME` (`<workdir>/home`), `AIRLOCK_STAND_ID/_PROFILE/_BACKEND/_DIR/_URL/_ARTIFACTS`; `_ARTIFACTS` is a staging directory (`.airlock-artifacts` inside the stand) copied to the registry by the `keep_artifacts` policy.
- Process safety: test/seed commands run in their own process group (`start_new_session`); timeout (GNU convention exit 124) and interrupts SIGKILL the whole group; SIGTERM during `stand test` raises into the same cleanup path (exit 130).
- Records written atomically (tmp + `os.replace`) and *before* the backend starts.

- [ ] Phase 5: Playwright e2e + artifacts; Phase 6: `--ci`/`--json`, parallel stands; Phase 7: node/python built-ins, more stacks. <!-- id: en2mgg1k -->
  > Phase 5 (Playwright artifacts, failure DB dump) and Phase 6 (--ci/--json, disk guard, force cleanup, parallel local-backend coverage) implemented 2026-12-07. Phase 7 built-ins done: node/python smoke profiles and -node/-py stack flags shipped; bash and wordpress were already covered. The DDEV work root now defaults to ~/.cache/airlock/stands (a /tmp path was bind-mounted with the wrong owner here), with an early writability check; the real WordPress stand test passes end-to-end (2026-12-08). Remaining: framework stacks (Laravel/Joomla/Drupal/TYPO3, roadmap says "later"); real two-DDEV-project acceptance run still manual.

**Deviation from the roadmap doc:** the record also stores `profile_source` (the TOML file a profile came from) so `stand run <id>` can re-resolve file-based profiles; the doc lists only the profile name.

**Phase 4 deviations:** the uploads archive is `.tar.gz`, not `.tar.zst` (no zstd in the standard library); when a fixture is imported the profile's `seed_command` is skipped (the seed ran once at build time and is baked into the snapshot); failed seed/fixture steps stash their logs into the registry artifacts (the cleanup path removes the workdir, so a bare pointer to it would be useless); `wp core install` runs *before* mu-plugins deploy (that command boots WordPress with mu-plugins loaded, and plugins touching the database on boot fail on the not-yet-installed tables); `fixture build` output paths default to `~/.local/share/airlock/fixtures/<profile>/`; the multi-plugin profile itself (`wp-plugins`) is a user-layer profile (`~/.config/airlock/stands/wp-plugins.toml`) with the seed/smoke harness in `~/projects/work/plugins/airlock-harness/`, not a built-in.

**Phase 5/6 implementation notes (2026-12-07):** artifacts are staged in `<workdir>/.airlock-artifacts` (`AIRLOCK_STAND_ARTIFACTS`) and copied to the registry only under `keep_artifacts`; extra workdir paths come from `[artifacts].paths`, failure DB dumps from `[artifacts].dump_db` (ddev only, `wp db export`); `stand test --json` emits one schema-v1 object, `--ci` implies JSON and sets `CI=1`; the disk guard refuses creation below `AIRLOCK_STAND_MIN_FREE_GB` (default 1 GiB); `down --force` falls back to `docker rm -f`/`docker volume rm` scoped by the `com.ddev.site-name` label. Parallelism relies on unique stand ids/project names (covered by a threaded local-backend test); a two-DDEV-project acceptance run is still manual. The default work root moved from `/tmp/opencode/airlock/stands` to `~/.cache/airlock/stands`: this Docker daemon sees `/tmp` paths with root ownership, so the DDEV web user could not write into `/var/www/html`; DDEV now probes writability right after `ddev start` and fails with the remedy. The real `airlock stand test wordpress` run passes end-to-end with the home-based root (2026-12-08).
- [ ] Свериться с архивом ~/airlock-space-archive-2026-12-02.md и перенести недостающее в план <!-- id: ec9mza9v -->
  > Контекст: миграция v0.14.4 перенесла 33 завершённые задачи из PLAN.md в HISTORY.md. При сверке проверять ОБА файла: PLAN.md (активные) + HISTORY.md (завершённые с UUID). Дублировать задачи, уже отмеченные [x] в HISTORY.md, нельзя — это будет ложный перенос. Если всё покрыто — оставить архив как исторический артефакт, задачу закрыть.

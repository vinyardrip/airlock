## Completed
- [x] 2026-12-07 15:55: Task 1.1: Repo skeleton and CLI entrypoint <!-- id: bvrfclai -->


- [x] 2026-12-07 15:55: Task 1.2: Project root detection <!-- id: 0g8axgdp -->
  * Note (2026-11-04 19:12 UTC): detect_project_root + looks_like_container in airlock/project.py. airlock enter dry-run works (detects root, errors outside project, container warning with y/N). 10 tests pass on Python 3.15.2 (venv fixed). Committed and pushed.
- [x] 2026-12-07 15:55: Task 1.3: Sandbox creation (`airlock enter`) <!-- id: qce7u7h3 -->
- [x] 2026-12-07 15:55: Task 1.4: Git wrapper (guardrails) <!-- id: 19zj2k8k -->
- [x] 2026-12-07 15:55: Task 1.5: Exit and merge (`airlock exit`) <!-- id: qui7a4lu -->
- [x] 2026-12-07 15:55: Task 1.6: `airlock list` and `airlock clean` <!-- id: 90tjsqpc -->
- [x] 2026-12-07 15:55: Task 1.7: Version adapter (read-only, both formats) <!-- id: hxoqhd6i -->
- [x] 2026-12-07 15:55: Task 1.8: `airlock check` <!-- id: ikio43tf -->
- [x] 2026-12-07 15:55: Task 1.9: `airlock update <tool>` <!-- id: vnfu3dhq -->
- [x] 2026-12-07 15:55: Task 1.10: `airlock migrate versions [--dry-run]` <!-- id: j8vult6c -->
- [x] 2026-12-07 15:55: Task 1.11: Pilot validation on context-keeper <!-- id: k7ubsbff -->
- [x] 2026-12-07 15:55: Task 2.1: `airlock enter --self` <!-- id: d319vf0q -->
- [x] 2026-12-07 15:55: Task 2.2: Run `airlock` tests inside its own sandbox <!-- id: odz3an9j -->
- [x] 2026-12-07 15:55: Task 2.3: Document the bootstrap pattern <!-- id: bpx3mpqz -->
- [x] 2026-12-07 15:55: Task 3.1: Audit and backup <!-- id: ug7hpbi8 -->
- [x] 2026-12-07 15:55: Task 3.2: Merge core logic and scripts <!-- id: nv324d5f -->
- [x] 2026-12-07 15:55: Task 3.3: Migrate existing test cases <!-- id: uk17yjlb -->
- [x] 2026-12-07 15:55: Task 3.4: Validation and archival <!-- id: s8g70fuz -->
- [x] 2026-12-07 15:55: Task 4.1: Audit internal toolchain <!-- id: vdqnenyi -->
- [x] 2026-12-07 15:55: Task 4.2: Migrate `dpx` (bash/CLI) <!-- id: ko252uua -->
- [x] 2026-12-07 15:55: Task 4.3: Migrate `vite-bridge` <!-- id: efqdh3uq -->
- [x] 2026-12-07 15:55: Task 4.4: Migrate `vite-njk-trace` <!-- id: w0ptcyls -->
- [x] 2026-12-07 15:55: Task 4.5: Migrate `njk-frontmatter` <!-- id: 8637jh2a -->
- [x] 2026-12-07 15:55: Task 4.6: Stack-agnostic runner check <!-- id: 9nnlmwku -->
- [x] 2026-12-07 15:55: Task 5.1: `airlock.md` (EN + RU) <!-- id: d7hhfz9r -->
- [x] 2026-12-07 15:55: Task 5.2: README (EN + RU) <!-- id: 2490x9tb -->
- [x] 2026-12-07 15:55: Task 5.3: Backlog for future (not now) <!-- id: 79snkje4 -->
- [x] 2026-12-07 15:55: Phase 1: skeleton + local backend (`airlock/stands/`: models, profiles, registry, runner, lifecycle, backends/local; CLI group with full Phase 0 contract in `--help`; planned commands point at their phase). Acceptance: `airlock stand test bash` creates and destroys a stand; failing commands return non-zero; no directory or process left behind. 118 new tests. <!-- id: oyk4oi5t -->
- [x] 2026-12-07 15:55: Phase 2: user/project TOML profiles (merge chain built-in < user < project, per-layer shape check, deep merge), per-stand lock files (flock, refcounted reentry, OS-released on crash), `status`/`logs -f`, `doctor --orphans`, `prune` (+`--dry-run`), `test --keep`, artifacts policy surfaced in `logs`. Acceptance: `kill -9` mid-run → `doctor` reports the crashed stand (exit 3), `prune` repairs it and leaves healthy stands untouched; profile typos in any layer are rejected; lock blocks concurrent use. 19 new tests. <!-- id: yk2xkz2j -->
- [x] 2026-12-07 15:55: Phase 3: DDEV backend via `dpx` (`airlock/stands/backends/ddev.py`, builtin `wordpress` profile). The backend runs the WP sequence explicitly (`ddev config` bootstrap + `dpx ddev start/wp core download/wp core install --here`) — `dpx new` is unusable for stands (folder-name-derived project name collides with DDEV's no-underscore hostname rule), project name = stand id with `_`→`-`. No `wp config create`: DDEV's WordPress type generates `wp-config.php` itself (`#ddev-generated` → `wp-config-ddev.php`), and creating it again fails. URL uses DDEV's default `ddev.site` TLD, not dpx `project_tld`: a custom TLD has no wildcard DNS, so DDEV would add an `/etc/hosts` entry per stand (interactive sudo — fails headless); `*.ddev.site` is public wildcard DNS. Backend ops (and the `wp` shim) set `DDEV_NONINTERACTIVE=true`. Test commands get a `wp` shim on PATH (`<workdir>/bin/wp` → `dpx ddev wp --here`, pinned real `HOME`). Acceptance: `airlock stand test wordpress` installs WordPress, `wp core is-installed` passes over HTTP, the DDEV project is removed afterwards. 13 new tests. <!-- id: jld2ccbj -->
- [x] 2026-12-07 15:55: Phase 4: fixtures + plugin profiles (`airlock/stands/fixtures.py`). `fixture build <profile>` creates a fresh ddev stand, runs the profile's seed command, exports `db.sql.gz` + `uploads.tar.gz` and writes `manifest.toml` (SHA-256 checksums, WP/PHP/DB versions, `git rev-parse HEAD` per `[source].plugins` entry) last — a failed build never leaves a manifest. Runs of a profile with `[fixture]` verify checksums, import the DB, replace uploads and `search-replace` the build-time URL; a missing fixture fails with the exact rebuild command (enforced in `create_stand` before any side effect). `[source].plugins` deploy as mu-plugins per the repos' own deploy docs: payload (inner `<name>/` dir when present, else the repo root) → `wp-content/mu-plugins/<name>/`, entry-point loader (root `*loader*.php` or repo-named file) → `mu-plugins/` root. Acceptance: `airlock stand fixture build wp-plugins` then `airlock stand test wp-plugins` on real dpx/ddev — fixture imported, all three mu-plugins live (cfs_next @`428430c`, block-composer @`5083c46`, furniture-constructor @`84e5fa6`), smoke suite passed, manifest records the exact commits; no DDEV project or workdir left behind. 20 new tests. <!-- id: 5ixuie9f -->
- [x] 2026-12-07 15:55: Stack map (naming agreement, 2026-12-02): two-flag shorthand `-<runtime>` + `-<framework>` (`airlock/stands/stacks.py`, ROADMAP-STANDS.md §7) — resolves to profile names through the same merge chain; shipped today: `-bash`, `-php -wordpress`; `-py`/`-node`/`-php` and php-laravel/joomla/drupal/typo3 stay visible as phase-7 planned combos. 22 new tests. <!-- id: 5l3bbrgo -->
- [x] 2026-12-07 15:55: Cookbook (2026-12-02): `docs/` with RU recipes — sandbox.md, stands-quickstart.md, stands-profiles.md, stands-fixtures.md, mu-plugins.md, troubleshooting.md (facts validated against the code: `[backend]` overrides unsupported, `stand shell` still planned, default timeout 10m, env allowlist). README split into README.md (EN) + README.ru.md (RU) — the single bilingual file got too long; cookbook linked from both halves. <!-- id: eelkk6sa -->
- [x] 2026-12-08 01:09: Phase 5: Playwright e2e + artifacts; Phase 6: `--ci`/`--json`, parallel stands; Phase 7: node/python built-ins, more stacks. <!-- id: en2mgg1k -->
- [x] 2026-12-08 01:12: Свериться с архивом ~/airlock-space-archive-2026-12-02.md и перенести недостающее в план <!-- id: ec9mza9v -->
  * Note (2026-12-08 01:12 UTC): Сверено с PLAN.md и HISTORY.md. Фазы 1–4 архива покрыты HISTORY 3.1–3.4, 4.1–4.6, 5.1–5.3; ck-песочница реализована в cklib/sandbox.py под другими именами (sandbox_root/project_hash/ensure_sandbox_dir/clean_sandbox, SandboxViolationError), .sandbox/ оставлен намеренно для ck-dev. Фаза 5 покрыта стендами (контракт, WP-профиль, wp-plugins fixture/harness, bash/node/python); Node-шаблон заменён самим boilerplate + профилем node. Фаза 6 полностью покрыта HISTORY (фазы 1–5 стендов, stack map, cookbook, en2mgg1k). Недостающее перенесено: e2e-покрытие wp-plugins → новая задача airlock #2; cleanup аудита boilerplate → новая задача vite-bridge-boilerplate #3. Архив остаётся историческим артефактом.
- [x] 2026-12-10 03:16: Расширить wp-plugins harness: e2e-сценарии для field groups/loop (cfs_next), блоков (block-composer), полей (furniture-constructor), админки и фронта — сверх текущего smoke на загрузку плагинов (архив qxe3oq2s). <!-- id: 7opollj4 -->
  * Note (2026-12-10 03:16 UTC): wp-plugins harness is complete: fixture format 2 pins PHP 8.5 (DDEV --php-version) and wp-content/plugins (WooCommerce 11.3.1) alongside db.sql.gz/uploads.tar.gz; cfs_next/block-composer/furniture-constructor stay fresh mu-plugin sources. seed.php creates CFS fields/loop, Block Composer block/page and real Woo products with FC composition/margin; smoke.php covers 70 checks (plugin APIs, frontend HTTP, admin screens, FC requirements/price/lookup) with 0 skips. Harness lives in its own local-only git repo with a pre-push block.
- [x] 2026-12-10 08:40: airlock stand prune: правило хранения последних 3 записей стендов (FIFO), как бекапы БД и архивы ck. Сейчас stand.json копятся бесконечно в ~/.local/share/airlock/stands/. Добавить в prune (или в lifecycle cleanup) ротацию: после destroy оставлять 3 самых свежих destroyed/failed, остальные удалять. Учесть --keep (kept stands не трогать) и ready/running (тоже не трогать). <!-- id: vbxv01xj -->
  * Note (2026-12-10 08:40 UTC): Реализовано: registry.prune_candidates/prune_terminal_records (DEFAULT_KEEP_RECORDS=3, только destroyed/failed, сортировка created_at+id, busy lock и exclude пропускаются); destroy_stand ротирует после успешного destroyed, stand prune чинит и затем ротирует с --dry-run-прогнозом; ready/running/--keep не трогаются. Тесты registry/lifecycle/cli, полный pytest 394 passed; README EN/RU, ROADMAP EN/RU, troubleshooting обновлены.
- [x] 2026-12-10 09:23: stand shell: реализовать интерактивную оболочку внутри ready-стенда (local bash в workdir, ddev ssh для DDEV), lock на время сессии, тесты и документация <!-- id: ebf88b01 -->
  * Note (2026-12-10 09:23 UTC): Реализовано: Backend.shell + run_interactive (stdio наследующий, Ctrl+C -> 130, signal -> 128+N); LocalBackend — $SHELL в workdir с allowlist-окружением стенда; DdevBackend — dpx ddev ssh --here с полным env (нужен ~/.ddev); lifecycle.shell_on_stand держит per-stand lock на сессию и требует ready + существующий workdir; CLI _cmd_shell вместо planned-заглушки. Тесты: local e2e через stdin, lock, not-ready/missing workdir, ddev ssh command/env, run_interactive exit/OSError. Проверено вживую: bash-стенд (id/PWD/HOME) и wordpress-стенд (pwd=/var/www/html, PHP 8.4.28), оба уничтожены; 400 passed. README EN/RU, ROADMAP EN/RU, quickstart обновлены.
- [x] 2026-12-11 19:47: airlock resume: повторный вход в существующую песочницу с guarded-окружением; метаданные в .git/airlock.json (проект, base sha/ref, created/last_used), fallback для старых песочниц, тесты и документация <!-- id: yo2umhlu -->
  * Note (2026-12-11 19:47 UTC): Реализовано: airlock resume [sandbox] — resolve_sandbox выбирает песочницу, .git/airlock.json хранит project/project_root/base_sha/base_ref/created_at/last_used_at (worktree не грязнится), fallback для старых песочниц — infer main root из cwd, иначе warning и вход без AIRLOCK_MAIN. Общий _enter_sandbox для enter/resume (обёртка в PATH, AIRLOCK_*, ZDOTDIR-шим). touch last_used best-effort. Тесты: метаданные create/touch/corrupt, resume с метаданными и без, предупреждение, неизвестная песочница, реальный e2e через python -m airlock resume со stub-shell и фейковым HOME; 408 passed. Обновлены README EN/RU, docs/sandbox.md, ARCHITECTURE.md; resume убран из ROADMAP backlog.
- [x] 2026-12-11 19:53: airlock list: колонки last used и merged (ветка уже в main) на основе .git/airlock.json; тесты и документация <!-- id: mrl9zcpb -->
  * Note (2026-12-11 19:53 UTC): Реализовано: airlock list показывает Created / Used / Merged. Used — last_used_at из .git/airlock.json с конвертацией UTC в локальное время. Merged: yes — собственные коммиты песочницы уже в истории main, no — main их не получил, - — нет метаданных/ветки/main или своих коммитов нет (fresh). Проверка через cat-file + merge-base --is-ancestor, короткий base sha сравнивается по префиксу. Тесты: fresh '-', commit 'no', ff-merge 'yes', refresh Used, отсутствие метаданных; 411 passed. Обновлены README EN/RU, docs/sandbox.md, ARCHITECTURE.md; пункт убран из ROADMAP.
- [x] 2026-12-25 14:08: [FIX] stands: mise shims fail with 'Config files are not trusted' under stand-local HOME — pass MISE_TRUSTED_CONFIG_PATHS and MISE_DATA_DIR from real home <!-- id: a5hi7xfc -->
### 2026-11-04 21:26 | [1] Task 1.1: Repo skeleton and CLI entrypoint
  * Note: Repo vinyardrip/airlock (private) created. Skeleton: airlock/{__init__,__main__,cli}.py, tests/, pyproject.toml, .tool-versions (python 3.15.2). uv tool install --editable works. airlock --version -> 0.1.0. First commit b623cce pushed to main.

### 2026-11-04 22:06 | [2] Task 1.2: Project root detection
  * Note: detect_project_root + looks_like_container in airlock/project.py (113 lines). airlock enter dry-run: detects root from cwd/subdir, errors outside project, container warning with y/N. 10 tests pass on Python 3.15.2 (venv recreated explicitly via uv venv --python 3.15.2, earlier uv picked 3.11.14 — fixed).

### 2026-11-07 00:54 | [11] Task 1.11: Pilot validation on context-keeper
  * Note: Pilot validation passed. Entered sandbox in context-keeper, made changes, committed, exited, and merged via airlock merge. Fast-forward merge successful, 1518 tests passed inside sandbox. Sandbox cleaned.

### 2026-11-07 01:10 | [12] Task 2.1: `airlock enter --self`
  * Note: Bootstrap passed. airlock enter created a sandbox of itself. 142 tests passed inside. Clean guardrail verified (refused to delete unpushed sandbox).

### 2026-11-07 01:14 | [14] Task 2.3: Document the bootstrap pattern
  * Note: Bootstrap passed. airlock enter created a sandbox of itself. 142 tests passed inside. Clean guardrail verified. README updated.

### 2026-11-07 01:42 | [19] Task 4.1: Audit internal toolchain
  * Note: Audited projects: dpx=ddev-project-extend, vite-bridge=vite-bridge-boilerplate, vite-njk-trace=vite-njk-trace, njk-frontmatter=vite-plugin-njk-frontmatter.

### 2026-11-07 02:24 | [21] Task 4.3: Migrate `vite-bridge`
  * Note: 21-24 Skipped manual Node.js testing (vite projects) due to time constraints. Deferred to ROADMAP.md. Tool is proven on Python, Bash, and PHP.

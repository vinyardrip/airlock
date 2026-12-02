# airlock

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Dev-sandbox isolation for internal tools. `airlock` clones the current project
into an isolated sandbox under `~/sandboxes/`, opens a guarded subshell there,
and merges the result back into the main working tree only after an explicit
review step. The main repo is never touched by accident.

Repository: <https://github.com/vinyardrip/airlock>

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
airlock --version       # e.g. airlock 1.2.0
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
your work — committed and uncommitted alike. Resume later directly:

```text
cd ~/sandboxes/<project>_<id>
```

(A plain `cd` gives you a normal shell: the repo-level guards baked into the
sandbox keep working, while the interactive git wrapper belongs to the
`airlock enter` session.)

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

You almost never type the full id. Without an argument, `merge`/`clean` look
at the current project: one sandbox is auto-selected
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
newest-first order and adds a `Created` column (`2026-11-19 04:21`).

## Command reference

| Command | Purpose |
| --- | --- |
| `airlock enter` | Clone the current project into `~/sandboxes/<project>_<id>`, set up the bare remote, open a guarded subshell. |
| `airlock merge [<id>]` | Push the sandbox branch, show the version-config diff separately, confirm (y/N), merge into the main repo; runs `mise install` if version configs changed. |
| `airlock list` | All sandboxes (newest first) with project, id, creation date, branch and clean/dirty status. |
| `airlock clean [<id>]` | Delete a sandbox; refuses when the tree is dirty or commits are unpushed (`--force` bypasses the checks but still asks to type `yes`). |
| `airlock check` | Compare pinned tool versions with `mise latest`; flags outdated pins and tools used by the project but not pinned. |
| `airlock update <tool>` | Inside a sandbox only: bump a pinned tool to `mise latest`, run `mise install`, run the project's tests. |
| `airlock migrate versions` | Convert a simple `.tool-versions` into `mise.toml` (strict scope; try `--dry-run` first). |
| `airlock stand test <profile>` | Ephemeral runtime for integration/e2e tests: create → run → destroy; returns the test command's exit code. |
| `airlock stand up/run/down` | The same lifecycle by hand: create a stand, run tests on it repeatedly, destroy it. |
| `airlock stand status/logs <id>` | One stand's full state (lock, artifacts, last error) / its run log (`-f` follows a live run). |
| `airlock stand doctor [--orphans]` | Backend tools + registry consistency; `--orphans` also scans the work root. |
| `airlock stand prune [--dry-run]` | Repair crashed stands, delete corrupt records and leftover/unrecorded work directories. |

## Runtime stands (experimental)

A sandbox isolates **code**; a *stand* isolates **runtime** — a disposable
environment for integration/e2e tests, so tests never touch a working
WordPress/database/uploads. A stand is created for one run and destroyed
afterwards. Design and phased roadmap: [ROADMAP-STANDS.md](ROADMAP-STANDS.md).

```text
airlock stand test bash        # smoke check: create → echo ok → destroy
airlock stand test -php -wordpress # stack shorthand: resolves to the `wordpress` profile
airlock stand test ./my.toml   # your profile: backend, source, seed, test command
airlock stand test wordpress   # real DDEV WordPress: install → wp core is-installed → destroy
airlock stand test my.toml --keep   # keep the stand after the run for debugging
airlock stand up ./my.toml     # keep the stand for interactive debugging
airlock stand run <id>         # re-run tests on it
airlock stand status <id>      # state, lock, artifacts, last error
airlock stand logs <id> [-f]   # print (or follow) the run log
airlock stand down <id>        # destroy
airlock stand doctor --orphans # tools + registry consistency + work-root scan
airlock stand prune            # repair crashed stands, clean stale leftovers
```

Profiles are TOML with a merge chain: built-in (`bash`, `wordpress`) < user
(`~/.config/airlock/stands/<name>.toml`) < project
(`<project>/.airlock/stands/<name>.toml`) — tables merge recursively,
scalars replace, and a typo in any layer is an error. Sources are copied
(never symlinked) into a working directory under
`${AIRLOCK_STAND_ROOT:-/tmp/opencode/airlock/stands}`, the test command runs
with an allowlisted environment (`PATH`, `TERM`, locale, stand-local `HOME`,
`AIRLOCK_STAND_*` variables) and a per-run timeout. A per-stand lock file
excludes concurrent operations; a run killed mid-flight (e.g. `kill -9`)
leaves the stand detectable by `stand doctor` and repairable by
`stand prune`. Failing runs keep their log under
`~/.local/share/airlock/stands/<id>/artifacts/` (the `keep_artifacts`
policy controls this); records outlive the working directory so
`stand list`/`stand doctor` can explain what happened. Exit codes: 0 ok,
test command's own code on failure, 2 usage/config, 3 environment/backend.

Stack flags are shorthand over profile names: one runtime flag
(`-bash`, `-py`, `-php`, `-node`) plus at most one framework flag
(`-wordpress`, `-laravel`, `-joomla`, `-drupal`, `-typo3`) resolve to a
profile name (`wordpress`, `php-laravel`, …) through the same merge chain —
project/user layers still override them. No standard convention exists for
this, so airlock reuses ddev's project-type names and tox-style
`<runtime>-<framework>` ids; the full table is in `airlock stand --help`,
combos without a shipped profile are refused with a pointing error.

The `ddev` backend runs a real WordPress on DDEV via `dpx` (requires
`dpx`, `ddev` and Docker): the stand's working directory becomes a DDEV
project, WordPress is installed with an empty database, and profiles' test
commands can call `wp ...` directly — the backend puts a shim on PATH that
routes through `dpx ddev wp --here`. A profile's `[source].plugins` are
deployed as must-use plugins: each repo's payload (its inner `<name>/`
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
exports the database and uploads (`db.sql.gz`, `uploads.tar.gz`) and writes
a `manifest.toml` with SHA-256 checksums, WP/PHP/database versions and the
exact plugin commit of every `[source].plugins` entry. Files land in
`~/.local/share/airlock/fixtures/<profile>/`; the manifest is written last,
so a failed build never leaves one pointing at partial files. Every
`stand test`/`stand up` of a profile with a `[fixture]` section verifies
the checksums, imports the database, replaces uploads and rewrites the
build-time URL (`wp search-replace --skip-columns=guid`). A missing fixture
fails with the exact `fixture build` invocation instead of silently
creating one. Two deviations from the roadmap sketch: uploads are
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

## Ежедневная работа

### 1. Начало: вход в песочницу

Из корня проекта:

```text
cd ~/projects/my/myproject
airlock enter
```

Проект клонируется в `~/sandboxes/<проект>_<id>`, устанавливаются закреплённые
версии инструментов (`mise install`), и открывается подоболочка с переменными
`AIRLOCK_ACTIVE=1`, `AIRLOCK_MAIN`, `AIRLOCK_SANDBOX`, `AIRLOCK_BASE_SHA`,
`AIRLOCK_BASE_REF` и `AIRLOCK_VERSION`, а в начало `PATH` добавляется
защищающая git-обёртка (`airlock/bin`). Для zsh airlock выставляет `ZDOTDIR`
на сгенерированный шим и полностью владеет промптом: ярко-красный сегмент
`sb:<id> v<ver> <sha>` (`*` при незакоммиченных изменениях, `base+N` если
основная копия ушла вперёд) и заголовок окна через OSC 2. Пользовательский
`.zshrc` не сорсится, шим удаляется при выходе из подоболочки. Всё, что
вы делаете, происходит в клоне. Основное рабочее дерево защищено: `git
checkout`/`switch` там заблокированы, push уходит только в приватный
bare-remote песочницы, хуки git в репозитории отключены.

### 2. Версии (по желанию)

```text
airlock check
```

Для каждого закреплённого инструмента — сверка с `mise latest`:

- `[ok]` — версия актуальна (или отстаёт в пределах политики — `[behind]`);
- `[OUTDATED]` — закрепление отстаёт больше чем на одну версию от `mise
  latest` (например, python `3.12` против `3.15`); код возврата `1`;
- `[MISSING]` — проект использует инструмент (`package.json` engines,
  `requires-python`), который не закреплён в конфиге версий.

Эти команды полагаются на mise: без него `check` деградирует мягко (у каждого
инструмента статус `[unknown]`), а `update` завершается явной ошибкой. Если у
всех инструментов статус `[unknown]` — mise отсутствует или не в `PATH`.

Обновить версию можно внутри песочницы: `airlock update python` закрепляет
`mise latest`, переустанавливает инструменты и прогоняет тесты проекта.
Изменения остаются незакоммиченными до merge.

### 3. Пауза: работа НЕ готова

Просто выйдите:

```text
exit
```

Ничего не сливается. Песочница остаётся в `~/sandboxes/<проект>_<id>` вместе
со всей работой — и закоммиченной, и нет. Продолжить позже можно прямо там:

```text
cd ~/sandboxes/<проект>_<id>
```

(Обычный `cd` даёт обычную оболочку: предохранители уровня репозитория
продолжают работать, а интерактивная git-обёртка относится к сессии
`airlock enter`.)

### 4. Завершение: работа ГОТОВА

**Сначала коммит внутри песочницы.** Merge отказывается работать с «грязным»
деревом — слияние в грязное дерево это классический способ потерять работу,
поэтому airlock проверяет оба репозитория:

```text
git add -A && git commit -m "моя правка"
exit
```

Затем слейте из корня проекта:

```text
cd ~/projects/my/myproject
airlock merge
```

`airlock merge` отправляет ветку песочницы в приватный bare-remote, подтягивает
её в основной репозиторий, показывает сводку изменений (`--stat`) и отдельный
diff конфигураций версий, затем спрашивает:

```text
Proceed with merge? [y/N]:
```

Enter или `n` — отмена без каких-либо изменений; `y` — слияние. Если выбранная
песочница отстаёт от `main` (её ветка — предок текущего `HEAD`), airlock
предупредит и потребует ещё одно подтверждение вместо тихого «нечего сливать»:

```text
[!] This sandbox is behind main. Merging it will not bring new changes (or will revert).
```

Если менялись `.tool-versions`/`mise.toml`, после слияния в основном проекте
выполнится `mise install` (отсутствующий mise — предупреждение, а не ошибка).

В конце уберите за собой:

```text
airlock clean
```

Удаление песочницы необратимо, поэтому подтверждение вводом `yes` требуется
всегда — и с `--force`, и без. Перед удалением airlock откажется работать,
если дерево «грязное» или есть коммиты, не дошедшие до bare-remote (эта работа
была бы потеряна); `--force` обходит проверки, но не подтверждение.

**Опубликуйте из основного проекта:**

```text
git push
```

Этот шаг выполняется вручную и обязателен: из песочницы push в GitHub
принципиально невозможен — это осознанная граница безопасности, поэтому из
песочницы ничего не может попасть в публичный удалённый репозиторий, даже
случайно. После merge публикация выполняется из основного репозитория, где
вы видите ровно то, что отправляете.

### Выбор песочницы

Полный id вводить не нужно. Без аргумента `merge`/`clean` смотрят на текущий
проект: одна песочница выбирается автоматически (`[i] Auto-selected
sandbox: ...`), несколько — нумерованный список **от новых к старым**: первая
строка — самая свежая песочница, поэтому Enter выбирает самую свежую работу,
а не старый архив. В каждой строке указано состояние песочницы и её HEAD
(короткий хеш, точный semver-тег если есть, усечённое сообщение коммита и дата
создания), чтобы было видно, что именно будет слито:

```text
[i] Multiple sandboxes for 'airlock':
  1) airlock_20261119_042134 [clean]  -  4cf8d09 docs: align documentation (2026-11-19)
  2) airlock_20261118_131233 [clean]  -  141dcdc v1.0.0 chore: release v1.0.0 (2026-11-18)
Select sandbox [1-2] (default 1):
```

При выборе более старой песочницы требуется дополнительное подтверждение:

```text
[!] Warning: You selected an older sandbox. Newer sandboxes exist. Are you sure? [y/N]:
```

Работает и частичный id: `airlock merge 003629`. `airlock list` использует тот
же порядок и добавляет колонку `Created` (`2026-11-19 04:21`).

## Самобутстрап: airlock тестирует сам себя в песочнице

Специального режима «для себя» нет — он и не нужен. Определение проекта — это
простой поиск `.git` вверх по дереву каталогов (`airlock/project.py`), поэтому
репозиторий `airlock` — просто ещё один проект. Команда `airlock enter` из
корня репозитория создаёт песочницу `airlock_<id>` с той же механикой и теми
же предохранителями, что и для любого другого проекта:

```text
cd ~/projects/my/airlock
airlock enter                  # песочница airlock_<id>, ветка sandbox/<id>
pytest tests/ -v               # весь набор тестов выполняется внутри песочницы
exit
airlock merge                  # просмотр diff, подтверждение y/N — или airlock clean
```

Это доказательство универсальности инструмента: `airlock` проверяет свою
собственную изоляцию на себе. До явного `merge` основное рабочее дерево не
меняется.

Примечание: при входе в песочницу выполняется `mise install`, поэтому
закреплённый Python (и остальные инструменты) готовы к работе. Файлы из
`.gitignore` (например, `.venv`) не клонируются — тесты запускаются через те
же mise-шимы, что и в основном репозитории.

## Стенды для тестов (экспериментально)

Песочница изолирует **код**; *стенд* изолирует **runtime** — одноразовое
окружение для integration/e2e-тестов, чтобы тесты не трогали рабочий
WordPress/базу/uploads. Стенд создаётся под прогон и уничтожается после.
Дизайн и поэтапный план: [ROADMAP-STANDS.ru.md](ROADMAP-STANDS.ru.md).

```text
airlock stand test bash        # дым: создать → echo ok → уничтожить
airlock stand test -php -wordpress # stack-сокращение: резолвится в профиль `wordpress`
airlock stand test ./my.toml   # свой профиль: бэкенд, source, seed, тест-команда
airlock stand test wordpress   # настоящий DDEV WordPress: установка → wp core is-installed → уничтожение
airlock stand test my.toml --keep   # оставить стенд после прогона для отладки
airlock stand up ./my.toml     # оставить стенд для интерактивной отладки
airlock stand run <id>         # прогнать тесты ещё раз
airlock stand status <id>      # состояние, блокировка, артефакты, последняя ошибка
airlock stand logs <id> [-f]   # показать (или следить за) лог прогона
airlock stand down <id>        # уничтожить
airlock stand doctor --orphans # инструменты + целостность реестра + скан work-root
airlock stand prune            # починить упавшие стенды, убрать мусор
```

Профили в TOML с цепочкой слияния: встроенные (`bash`, `wordpress`) < пользовательский
(`~/.config/airlock/stands/<name>.toml`) < проектный
(`<project>/.airlock/stands/<name>.toml`) — таблицы сливаются рекурсивно,
скаляры заменяются, опечатка в любом слое — ошибка. Исходники копируются
(никогда не симлинкуются) в рабочий каталог под
`${AIRLOCK_STAND_ROOT:-/tmp/opencode/airlock/stands}`, тестовая команда
выполняется с allowlist-окружением (`PATH`, `TERM`, локаль, стенд-локальный
`HOME`, переменные `AIRLOCK_STAND_*`) и таймаутом на прогон. Lock-файл на
стенд исключает конкурентную работу; прогон, убитый на середине (например,
`kill -9`), оставляет стенд, который находит `stand doctor` и чинит
`stand prune`. Упавшие прогоны сохраняют лог в
`~/.local/share/airlock/stands/<id>/artifacts/` (управляется политикой
`keep_artifacts`); записи реестра переживают рабочий каталог, чтобы
`stand list`/`stand doctor` могли объяснить, что произошло. Коды выхода:
0 — успех, код тест-команды — при падении, 2 — ошибка
использования/конфигурации, 3 — окружение/бэкенд.

Флаги стеков — shorthand поверх имён профилей: один флаг рантайма
(`-bash`, `-py`, `-php`, `-node`) плюс не более одного фреймворк-флага
(`-wordpress`, `-laravel`, `-joomla`, `-drupal`, `-typo3`) резолвятся в имя
профиля (`wordpress`, `php-laravel`, …) той же цепочкой слияния — проектный
и пользовательский слои их по-прежнему перекрывают. Готовой конвенции для
такого синтаксиса нет, поэтому airlock берёт имена project-type у DDEV и
tox-стиль `<runtime>-<framework>` для профилей; полная таблица — в
`airlock stand --help`, комбинации без готового профиля отклоняются с
указанием на фазу.

Бэкенд `ddev` поднимает настоящий WordPress на DDEV через `dpx` (нужны
`dpx`, `ddev` и Docker): рабочий каталог стенда становится DDEV-проектом,
WordPress ставится на пустую базу, а тест-команды профиля могут вызывать
`wp ...` напрямую — бэкенд кладёт шим на PATH, который уходит в
`dpx ddev wp --here`. URL стенда использует TLD по умолчанию `ddev.site`
(публичный wildcard-DNS на 127.0.0.1), поэтому `/etc/hosts` не трогается;
бэкенд запускает DDEV с `DDEV_NONINTERACTIVE=true`. `[source].plugins`
развёртываются как must-use плагины: payload каждого репо (его внутренняя
папка `<name>/`, если есть, иначе сам корень репо) уходит в
`wp-content/mu-plugins/<name>/`, а входной лоадер (корневой
`*loader*.php` или файл, названный по имени репо) — на корень
`mu-plugins/` (WordPress автозагружает только этот уровень, и все
`__DIR__`-пути лоадеров рассчитаны именно на такой layout). Развёртывание
идёт после `wp core install`: та команда грузит WordPress уже с
mu-plugins, и плагины, трогающие базу на загрузке, не выживут на
ещё не созданных таблицах.

Фикстуры фиксируют сид-данные (ROADMAP-STANDS.md §8): `airlock stand
fixture build <profile>` создаёт свежий стенд, выполняет сид-команду
профиля, экспортирует базу и uploads (`db.sql.gz`, `uploads.tar.gz`) и
пишет `manifest.toml` с SHA-256-контрольными суммами, версиями
WP/PHP/базы и точными коммитами каждого плагина из `[source].plugins`.
Файлы складываются в `~/.local/share/airlock/fixtures/<profile>/`;
манифест пишется последним — упавшая сборка не оставит манифест,
указывающий на недостроенные файлы. Каждый `stand test`/`stand up`
профиля с секцией `[fixture]` проверяет суммы, импортирует базу,
заменяет uploads и переписывает URL сборки (`wp search-replace
--skip-columns=guid`). Отсутствующая фикстура падает с точной командой
`fixture build` вместо молчаливой пересборки. Два отклонения от наброска
в роадмапе: uploads — `.tar.gz` (в стандартной библиотеке нет zstd), и
при импорте фикстуры `seed_command` профиля пропускается — сид выполнен
один раз при сборке и уже запечён в снапшот. Содержимое фикстуры должно
быть синтетическим; никогда не экспортируйте боевую базу клиента.

## Установка, обновление и удаление

```text
git clone https://github.com/vinyardrip/airlock.git
cd airlock
pip install -e .          # с '.[dev]' — ещё и тесты (pytest)
```

Публикации на PyPI нет — по задумке (см. `.ck/PLAN.md`, Phase 5).

### Обновление

```text
cd ~/projects/my/airlock
git pull
```

Установка редактируемая (`pip install -e`), поэтому изменения применяются
сразу — переустановка не нужна. Исключение: если в обновлении менялся
`pyproject.toml` (зависимости), один раз выполните `pip install -e .`.

Текущая версия:

```text
airlock --version       # например: airlock 1.2.0
git log -1              # последний коммит, попавший в репозиторий
```

Релизы идут через git, поэтому `git log -1` — фактический указатель «что
изменилось».

### Удаление

```text
pip uninstall airlock                          # или: uv tool uninstall airlock
rm -rf ~/projects/my/airlock                   # клон репозитория
rm -rf ~/sandboxes/ ~/.local/share/airlock/    # опционально: песочницы и bare-remotes
```

Перед последним (опциональным) шагом выполните `airlock list` и слейте нужное:
песочницы и bare-remotes после удаления восстановить нельзя.

## Status

Phase 5 is complete. Shipped and piloted: the core cycle (enter → work →
merge → clean) on Python, Bash and PHP stacks, self-bootstrap of the airlock
repo itself, smart sandbox selection, and this documentation set —
[README.md](README.md), [ARCHITECTURE.md](ARCHITECTURE.md), [ROADMAP.md](ROADMAP.md)
and `.ck/PLAN.md` (decision history). Future work — `mise.toml` ranges,
other tool managers, a single-binary build — is tracked in
[ROADMAP.md](ROADMAP.md). The proposed runtime stands for multi-stack
integration/e2e tests are in [ROADMAP-STANDS.md](ROADMAP-STANDS.md)
(Russian: [ROADMAP-STANDS.ru.md](ROADMAP-STANDS.ru.md)).

## License

[MIT](LICENSE) — © 2026 vinyardrip.

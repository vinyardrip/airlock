# Тесты утилит на стендах (Node, Python, Bash, PHP)

Cookbook airlock. Для CLI-утилит, плагинов и библиотек без Docker/DDEV
подходит `backend = "local"`: стенд создаёт изолированную копию исходников во
временном рабочем каталоге `${AIRLOCK_STAND_ROOT:-~/.cache/airlock/stands}/<id>/`,
подменяет `HOME` и удаляет всё после прогона. Исходный репозиторий не
меняется.

Схема профиля — [stands-profiles.md](stands-profiles.md); быстрый старт —
[stands-quickstart.md](stands-quickstart.md); диагностика —
[troubleshooting.md](troubleshooting.md).

## Базовый рецепт профиля

```toml
# <проект>/.airlock/stands/<name>.toml
[stand]
backend = "local"
timeout = "5m"                 # увеличьте для больших сьютов (например "15m")
keep_artifacts = "on-failure"  # "always" | "on-failure" | "never"

[source]
path = "."                     # копия каталога проекта (никогда не симлинк)
exclude = ["coverage"]         # добавляется к DEFAULT_EXCLUDES
include_git = false            # true, если тестам нужен изолированный .git

[seed]
# Опционально: выполняется один раз при создании стенда до тест-команды
command = ["pnpm", "install", "--frozen-lockfile"]

[test]
command = ["pnpm", "test"]
env = { CI = "1" }             # значения — строки
env_passthrough = []           # общие кэши или секреты; не пишутся в stand.json

[artifacts]
paths = []                     # дополнительные файлы/папки отчётов из workdir
```

Что важно учитывать:

- **`DEFAULT_EXCLUDES`** по умолчанию пропускает `.git`, `node_modules`,
  `__pycache__`, `.venv`, `dist`, `playwright-report`, `.pytest_cache`.
  Поэтому в `[seed]` ставят чистые зависимости внутри стенда.
- **`[source].include_git = true`** копирует `.git` как обычную изолированную
  копию (запись внутри стенда не трогает исходный репозиторий). Включайте,
  только если тесты проверяют git-метаданные, статус или ветки.
- **Read-only файлы и каталоги** (например `.git/objects/pack` или
  неизменяемые вложения `dr-xr-xr-x` / `-r--r--r--`) при копировании и удалении
  стенда автоматически приводятся к правам владельца — `stand test` не оставляет
  `orphan`.
- **Версии инструментов через `mise`**: airlock прокидывает
  `MISE_TRUSTED_CONFIG_PATHS` и `MISE_DATA_DIR`, сохраняя stand-local `HOME`.
  Если нужный инструмент закреплён в `.tool-versions` / `mise.toml` и ещё не
  установлен, добавьте `mise install` в `[seed].command`.
- **Общие кэши через `env_passthrough`**: чтобы не качать пакеты с нуля на
  каждый прогон, пробросьте например `UV_CACHE_DIR`, `PIP_CACHE_DIR` или
  `PNPM_HOME` (подробнее — ниже), помня, что кэш вне стенда — осознанный
  компромисс скорости против полной чистоты `HOME`.

## Node (pnpm / vitest)

Проверено на `debug-css-overflow`, `vite-njk-trace` и
`vite-plugin-njk-frontmatter` (`node` + `pnpm` из `.tool-versions`):

```toml
# <проект>/.airlock/stands/node.toml
[stand]
backend = "local"
timeout = "5m"

[source]
path = "."

[seed]
command = ["pnpm", "install", "--frozen-lockfile"]

[test]
command = ["pnpm", "test"]
```

Запуск через stack-флаг (подхватит проектный слой `.airlock/stands/node.toml`
поверх встроенного `node`):

```text
airlock stand test -node
```

Нюанс с `pnpm` v11+: в стерильном stand-local `HOME` нет одобрений
build-скриптов. Если в проекте нет `allowBuilds` / `onlyBuiltDependencies` в
`pnpm-workspace.yaml` (например, требуется сборка `esbuild`), `pnpm install`
остановится с `ERR_PNPM_IGNORED_BUILDS`. В таком случае пропишите `allowBuilds`
в проекте или используйте в `[seed]`
`["pnpm", "install", "--frozen-lockfile", "--dangerously-allow-all-builds"]`.

## Python (pytest / uv)

Проверено на `context-keeper` (1836 passed, `.tool-versions` с `python 3.12.14`,
read-only дерево `.zwork/attachments` и git-зависимые тесты):

```toml
# <проект>/.airlock/stands/python.toml
[stand]
backend = "local"
timeout = "15m"

[source]
path = "."
include_git = true

[seed]
# Если проект использует uv/venv — замените на ["uv", "sync", "--frozen"]
command = ["mise", "install"]

[test]
command = ["pytest", "-q"]
```

Запуск:

```text
airlock stand test -py
```

Stand-local `HOME` изолирует пользовательские конфиги (`~/.config/ck`, кэши
pytest/uv) — реальный `$HOME/.config/...` не затрагивается. Для больших сьютов
выставляйте достаточный `[stand].timeout` (`"15m"` и выше). Если проект
управляет зависимостями через `uv`, укажите в `[seed]`
`["uv", "sync", "--frozen"]` и в `[test]` `["uv", "run", "pytest", "-q"]`, а
для ускорения повторных прогонов можно добавить `env_passthrough = ["UV_CACHE_DIR"]`.

## Bash (`./run_tests.sh` + `shellcheck`)

Проверено на `ddev-project-extend` (430/430 тестов `./run_tests.sh` и
`shellcheck`; тесты `update_check_daily` требуют `.git` в рабочем каталоге):

```toml
# <проект>/.airlock/stands/bash.toml
[stand]
backend = "local"
timeout = "5m"

[source]
path = "."
include_git = true

[test]
command = [
  "bash", "-c",
  "printf '%s\\n' dpx.sh install.sh run_tests.sh commands/*.sh lib/*.sh | xargs -n1 -P4 shellcheck -S warning && ./run_tests.sh",
]
```

Запуск:

```text
airlock stand test -bash
```

Замечание по `shellcheck`: проверка десятков bash-скриптов одним процессом
занимает заметное время (`SC2329` / кросс-файл анализ), поэтому запуск по одному
файлу в несколько потоков (`xargs -n1 -P4 shellcheck -S warning`) укладывается
в секунды и не упирается в таймаут.

## PHP CLI (`php` / `composer` / `phpunit`)

Проверено на `cfs_next` (`php tests/run-tests.php --lint` и `php tests/run-tests.php`,
1526 passed):

```toml
# <проект>/.airlock/stands/php.toml
[stand]
backend = "local"
timeout = "5m"

[source]
path = "."
# include_git = true   # если тестам или composer нужны git-метаданные

# [seed]
# command = ["composer", "install", "--no-interaction", "--no-progress"]

[test]
command = ["bash", "-c", "php tests/run-tests.php --lint && php tests/run-tests.php"]
```

Запуск:

```text
airlock stand test -php
```

Для проектов с Composer и PHPUnit раскомментируйте `[seed]` и используйте
`["./vendor/bin/phpunit"]` в `[test].command` (при этом `vendor` можно добавить
в `[source].exclude`, если он есть локально). Встроенный профиль `php` требует
активной версии `php` в окружении (через `mise.toml` / `.tool-versions` проекта
или глобальный `mise use -g php@...`).

## Отладка и прогоны со стендом

```text
airlock stand test -py --keep       # оставить стенд после теста (state=ready)
airlock stand status <id>           # пути, статус, артефакты, последняя ошибка
airlock stand logs <id>             # вывод seed/test команд
airlock stand shell <id>            # интерактивный bash внутри stand workdir
airlock stand run <id>              # повторить тест на том же стенде
airlock stand down <id>             # удалить стенд (idempotent)
```

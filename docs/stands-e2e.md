# E2E-тесты на стендах: Playwright

Cookbook airlock. Стенд даёт одноразовый runtime, а Playwright — браузерный
прогон против него. Тест не трогает рабочий сайт, базу и uploads; после
прогона остаются только артефакты по политике `keep_artifacts`.

Схема профиля — [stands-profiles.md](stands-profiles.md); быстрый старт —
[stands-quickstart.md](stands-quickstart.md); фикстуры —
[stands-fixtures.md](stands-fixtures.md).

## Профиль

```toml
[stand]
backend = "ddev"
timeout = "30m"
keep_artifacts = "on-failure"

[source]
# package.json, playwright.config.ts и тесты. node_modules исключается
# копированием по умолчанию — зависимости ставит seed.
path = "e2e"

[seed]
command = ["bash", "-c", "npm ci && npx playwright install chromium"]

[artifacts]
paths = ["playwright-report", "test-results"]
dump_db = "on-failure"

[test]
command = ["npx", "playwright", "test"]
```

Для локального (не-WordPress) фронтенда:

```toml
[stand]
backend = "local"
timeout = "15m"

[source]
path = "e2e"

[seed]
command = ["bash", "-c", "npm ci && npx playwright install chromium"]

[artifacts]
paths = ["playwright-report", "test-results"]

[test]
command = ["npx", "playwright", "test"]
```

`source.path` копируется в рабочий каталог стенда; `seed` выполняется один раз
после копирования и до теста. `HOME` стенда локальный, поэтому браузеры,
установленные в `seed`, живут вместе со стендом и исчезают вместе с ним.

## Playwright-конфиг

URL передаётся через `AIRLOCK_STAND_URL`; в конфиге:

```ts
import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  outputDir: 'test-results',
  reporter: [['html', { outputFolder: 'playwright-report', open: 'never' }]],
  use: {
    baseURL: process.env.AIRLOCK_STAND_URL,
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    video: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
});
```

Screenshots, traces и HTML-отчёт попадают в `test-results/` и
`playwright-report/` рабочего каталога. Lifecycle копирует их в
`~/.local/share/airlock/stands/<id>/artifacts/`, когда срабатывает политика
`keep_artifacts`.

Альтернатива: писать напрямую в `AIRLOCK_STAND_ARTIFACTS` — этот staging-каталог
копируется целиком. Пути из `[artifacts].paths` нужны для инструментов, которые
не умеют менять output-dir.

## Разбор упавшего прогона

```text
airlock stand test e2e --keep --json
```

`--keep` оставляет стенд в состоянии `ready`; `--json` печатает один объект с
`id`, `exit_code`, `log`, `artifacts`, `workdir` и `url`. Дальше:

```text
airlock stand status <id>     # состояние, URL, артефакты, последняя ошибка
airlock stand logs <id>       # лог тест-команды
airlock stand run <id>        # повторить тест на том же стенде
airlock stand down <id>       # уничтожить стенд
```

`[artifacts].dump_db = "on-failure"` сохраняет `database.sql` рядом с логами —
удобно, когда нужно воспроизвести состояние базы после падения. Для DDEV
работает и живой стенд: `airlock stand up profile.toml`, затем
`dpx ddev wp db export dump.sql --here` из его рабочего каталога.

## CI

```text
airlock stand test e2e --ci
```

`--ci` включает JSON-режим, выставляет `CI=1` тест-команде и не ждёт ввода.
Код выхода — код Playwright (0 — успех, 1 — упавшие тесты, 124 — таймаут,
2 — ошибка профиля, 3 — ошибка окружения/бэкенда). Артефакты упавшего прогона
лежат в каталоге из поля `artifacts`; успешный прогон с политикой
`on-failure` не оставляет ни рабочего каталога, ни DDEV-проекта.

## Кэш браузеров

Повторная установка Chromium на каждый стенд замедляет прогоны. Если нужен
общий кэш, вынесите его через `env_passthrough`:

```toml
[test]
command = ["npx", "playwright", "test"]
env_passthrough = ["PLAYWRIGHT_BROWSERS_PATH"]
```

и экспортируйте путь в оболочке:

```text
export PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright"
```

Тогда `seed` может пропустить `playwright install`, если браузер уже есть.
Секреты и токены передавайте только через `env_passthrough` — в `stand.json`
они не попадают.

# Профили стендов: TOML-схема

Cookbook airlock. Профиль декларативно описывает бэкенд, источник, фикстуру,
сид и тест-команду — без спрятанной shell-логики.

## Слои слияния

```text
CLI-флаги и stack-флаги > проектный профиль > пользовательский профиль > встроенный
```

- встроенные: `bash`, `wordpress` (`airlock/stands/profiles/`);
- пользовательские: `~/.config/airlock/stands/<name>.toml`;
- проектные: `<проект>/.airlock/stands/<name>.toml`.

Таблицы сливаются рекурсивно, скаляры и списки заменяются целиком. Опечатка в
ключе любого слоя — ошибка загрузки, а не молчаливое игнорирование. Секция
`[backend]` принимает только поддержанные бэкендом переопределения — сейчас
это `[backend.ddev]` с `php`.

## Схема

```toml
[stand]
backend = "ddev"               # обязателен: "local" | "ddev"
timeout = "30m"                # таймаут прогона ("2m", "15m", ...; по умолчанию 10m)
keep_artifacts = "on-failure"  # "always" | "on-failure" | "never" (по умолчанию on-failure)

[source]
# Каталог, копируемый в корень стенда (никогда не симлинк — тест не может
# писать в источник).
path = "tests/wp"
exclude = [".git", "node_modules"]
# Только для ddev: репозитории mu-плагинов (deploy — см. mu-plugins.md)
plugins = [
  "~/projects/work/plugins/mu-plugins/cfs_next",
  "~/projects/work/plugins/mu-plugins/block-composer",
]

[backend.ddev]
# Версия PHP для `ddev config --php-version` (major.minor).
# Не задана — дефолт DDEV. Задавайте явно, если код требует свежий PHP:
# дефолт DDEV может быть старше (на этой машине — 8.4).
php = "8.5"

[fixture]
# Пустая секция = пути по умолчанию: ~/.local/share/airlock/fixtures/<имя>/
db = "fixtures/wordpress/db.sql.gz"
uploads = "fixtures/wordpress/uploads.tar.gz"
manifest = "fixtures/wordpress/manifest.toml"
plugins = "fixtures/wordpress/plugins.tar.gz"
# Подробно — fixtures.md

[seed]
# Выполняется один раз при создании стенда (и при сборке фикстуры).
# При импорте фикстуры пропускается — сид уже запечён в снапшот.
command = ["wp", "eval-file", "seed.php"]

[artifacts]
# Пути внутри рабочего каталога стенда, которые копируются в реестр
# артефактов по политике keep_artifacts. Для отчётов, которые инструмент
# пишет в фиксированное место (например, Playwright).
paths = ["playwright-report", "test-results"]
# Дамп базы при провале (только ddev): "always" | "on-failure" | "never".
dump_db = "on-failure"

[test]
command = ["wp", "eval-file", "smoke.php"]  # обязательна
env = { WP_DEBUG = "1" }                    # значения — строки, кавычуйте
env_passthrough = ["MY_TOKEN"]              # секреты — только отсюда; в stand.json не попадают
```

## Окружение тест-команды

Окружение allowlist-ное: `PATH`, `TERM`, локаль, стенд-локальный `HOME` и:

| Переменная | Значение |
| --- | --- |
| `AIRLOCK_STAND_ID` | id стенда |
| `AIRLOCK_STAND_PROFILE` | имя профиля |
| `AIRLOCK_STAND_BACKEND` | `local` / `ddev` |
| `AIRLOCK_STAND_DIR` | рабочий каталог стенда |
| `AIRLOCK_STAND_URL` | URL стенда (когда есть) |
| `AIRLOCK_STAND_ARTIFACTS` | staging-каталог артефактов в рабочем каталоге стенда |

`AIRLOCK_STAND_ARTIFACTS` — это staging: после прогона lifecycle копирует его
содержимое в `~/.local/share/airlock/stands/<id>/artifacts/` по политике
`keep_artifacts`. При `on-failure` артефакты успешного прогона исчезают вместе
с рабочим каталогом. Дополнительные пути вне staging перечисляются в
`[artifacts].paths`. Подробный e2e-рецепт — [stands-e2e.md](stands-e2e.md).

Для ddev-профиля бэкенд кладёт в `PATH` стенд-локальный `bin/`: команды `wp` и
`ddev` работают напрямую (обе идут через `dpx`). Playwright и прочий
host-side инструмент — на хосте, к WordPress — по `AIRLOCK_STAND_URL`.

## Stack-флаги вместо имени профиля

Один флаг рантайма + максимум один фреймворк-флаг резолвятся в имя профиля;
дальше работает обычная цепочка слияния (проектный/пользовательский слои
перекрывают):

```text
-bash                               → bash
-py                                 → python
-node                               → node
-php -wordpress                     → wordpress
-php                                → php                 (фаза 7, пока отклоняется)
-php -laravel/-joomla/-drupal/-typo3 → php-*               (фаза 7, пока отклоняются)
```

Незадеплоенные комбинации видны в `airlock stand --help`, но отклоняются с
ошибкой-указанием на фазу. Смешивать имя профиля и флаги нельзя:
`stand test bash -php` — ошибка использования.

## Примеры

Встроенный `wordpress`:

```toml
[stand]
backend = "ddev"
timeout = "15m"
keep_artifacts = "on-failure"

[artifacts]
dump_db = "on-failure"

[test]
command = ["wp", "core", "is-installed"]
```

Рабочий пользовательский `~/.config/airlock/stands/wp-plugins.toml`
(WordPress + WooCommerce + три mu-плагина + фикстура):

```toml
[stand]
backend = "ddev"

[backend.ddev]
# cfs_next, block-composer и furniture-constructor требуют PHP 8.5+
php = "8.5"

[source]
# harness-скрипты копируются в корень стенда — доступны `wp eval-file` в контейнере
path = "/home/erip/projects/work/plugins/airlock-harness"
plugins = [
  "/home/erip/projects/work/plugins/mu-plugins/cfs_next",
  "/home/erip/projects/work/plugins/mu-plugins/block-composer",
  "/home/erip/projects/work/plugins/mu-plugins/furniture-constructor",
]

[fixture]   # пусто = пути по умолчанию

[artifacts]
dump_db = "on-failure"

# WooCommerce ставится до seed: его код уходит в plugins.tar.gz, таблицы и
# active_plugins — в дамп базы. При импорте seed не выполняется.
[seed]
command = ["bash", "-c", "wp plugin install woocommerce --activate && wp eval-file seed.php"]

[test]
command = ["wp", "eval-file", "smoke.php"]
```

## Правила валидации, о которых стоит помнить

- `source.plugins` требует бэкенда `ddev` (local-профиль с плагинами — ошибка).
- `[backend.ddev]` допустим только для бэкенда `ddev`; `php` — строка вида
  `"8.5"` (major.minor, без patch).
- `[test].command` обязательна и не пуста; `test.env` — только строковые
  значения (числа и булевы — ошибка, кавычуйте).
- Секреты — через `test.env_passthrough`; в `stand.json` они не пишутся.
- `[artifacts].paths` — только относительные пути внутри стенда (без `..` и
  ведущего `/`); `dump_db` требует бэкенда `ddev`.

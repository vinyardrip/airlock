# Стенды: быстрый старт

Cookbook airlock. Стенд — одноразовое runtime-окружение для integration/e2e
тестов: создаётся под прогон, уничтожается после. Тесты не трогают рабочий
WordPress, базу, uploads и не зависят от состояния вашей машины. Дизайн —
[ROADMAP-STANDS.md](../ROADMAP-STANDS.md) (RU:
[ROADMAP-STANDS.ru.md](../ROADMAP-STANDS.ru.md)); изоляция кода —
[sandbox.md](sandbox.md).

## Требования

- Локальные профили (`bash`, `python`, `node`, `php`) — ничего, кроме самого
  airlock и нужного toolchain (`node`, `python3`, `php`).
- DDEV-профили (`wordpress`, `php-laravel`, `php-joomla`, `php-drupal`,
  `php-typo3`, `php-opencart`, `php-ocstore`) — `dpx`, `ddev`, Docker.
  Бэкенд запускает DDEV с `DDEV_NONINTERACTIVE=true`, URL — на wildcard-DNS
  `<имя>.ddev.site`, `/etc/hosts` не изменяется.

## Первые команды

```text
airlock stand test bash             # дым: создать → echo ok → уничтожить
airlock stand test -php             # локальный PHP CLI (php -r ...)
airlock stand test wordpress        # WordPress на DDEV: установка → wp core is-installed → уничтожить
airlock stand test -php -wordpress  # то же самое, stack-сокращение
airlock stand test -php -laravel    # Laravel на DDEV (другие стеки: -joomla, -drupal, -typo3, -opencart, -ocstore)
```

`test` — основной путь: создать → засидеть → прогнать тест-команду → собрать
артефакты → уничтожить. Код возврата — код тест-команды.

## Свой профиль

```text
airlock stand test ./my.toml        # профиль-файл
airlock stand test wp-plugins       # профиль из ~/.config/airlock/stands/ или <проект>/.airlock/stands/
airlock stand test wp-plugins --keep  # оставить стенд после прогона для отладки
```

Схема профиля и слои слияния — [stands-profiles.md](stands-profiles.md); тесты
утилит (Node, Python, Bash, PHP) — [stands-utilities.md](stands-utilities.md);
фикстуры — [stands-fixtures.md](stands-fixtures.md); Playwright/e2e —
[stands-e2e.md](stands-e2e.md); deploy mu-плагинов — [mu-plugins.md](mu-plugins.md).

## Отладка упавшего прогона

```text
airlock stand test my.toml --keep   # прогон упал, стенд оставлен
airlock stand status <id>           # состояние, lock, артефакты, последняя ошибка
airlock stand logs <id> -f          # лог прогона (следить)
airlock stand run <id>              # прогнать тест-команду ещё раз на живом стенде
airlock stand shell <id>            # интерактивная оболочка: bash в workdir / ddev ssh
airlock stand down <id>             # уничтожить (idempotent)
```

Для интерактивной отладки оставьте стенд с самого начала:

```text
airlock stand up my.toml            # создать и не уничтожать
# ... руками: curl $AIRLOCK_STAND_URL, wp, ddev ...
airlock stand down <id>
```

Логи и артефакты упавших прогонов переживают уничтожение стенда:
`~/.local/share/airlock/stands/<id>/artifacts/` (политика `keep_artifacts`).
Диагностика и ремонт — [troubleshooting.md](troubleshooting.md).

## Где что лежит

| Путь | Что там |
| --- | --- |
| `${AIRLOCK_STAND_ROOT:-~/.cache/airlock/stands}/<id>/` | Рабочий каталог стенда (DDEV-проект, копия исходников) |
| `~/.local/share/airlock/stands/<id>/stand.json` | Запись реестра — переживает рабочий каталог |
| `~/.local/share/airlock/stands/<id>/artifacts/` | Логи и артефакты |
| `~/.local/share/airlock/fixtures/<профиль>/` | Фикстуры: db.sql.gz, uploads.tar.gz, plugins.tar.gz, manifest.toml |
| `~/.config/airlock/stands/<name>.toml` | Пользовательские профили |
| `<проект>/.airlock/stands/<name>.toml` | Проектные профили (перекрывают пользовательские) |

Рабочий каталог по умолчанию лежит под домашним каталогом, потому что
DDEV bind-монтирует его в контейнер: некоторые Docker-конфигурации видят
пути в `/tmp` с другим владельцем, и тогда WordPress не может писать в
`/var/www/html`. Если DDEV-стенд всё же не может писать в рабочий каталог,
`airlock` падает сразу после `ddev start` с подсказкой про
`AIRLOCK_STAND_ROOT`.

## Коды выхода

| Код | Значение |
| --- | --- |
| 0 | успех |
| код тест-команды | тест упал |
| 2 | ошибка использования/конфигурации (профиль, аргументы) |
| 3 | ошибка окружения/бэкенда (dpx/ddev/Docker) |

Падение очистки не маскирует результат теста — сообщается отдельно.

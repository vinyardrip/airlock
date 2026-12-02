# Deploy mu-плагинов в стенд WordPress

Cookbook airlock. Секция `[source].plugins` разворачивает репозитории как
must-use плагины. Конвенция выверена по реальным репо (cfs_next,
block-composer, furniture-constructor) и проверена акцептансом. Схема профиля
— [stands-profiles.md](stands-profiles.md).

## Layout: payload + лоадер

WordPress автозагружает только **корень** `mu-plugins/` — подкаталоги не
сканируются. Отсюда два правила:

1. **Payload** — внутренняя папка `<name>/`, если она есть в репо, иначе сам
   корень репо. Копируется в `wp-content/mu-plugins/<name>/`.
2. **Лоадер** — корневой `*loader*.php` или файл, названный по имени репо
   (`<name>.php`). Копируется в корень `mu-plugins/`.

```text
<repo>/                                 wp-content/mu-plugins/
├── block-composer/          payload →  ├── block-composer/
│   ├── main.php                        │   └── main.php
│   └── ...                             │
├── block-composer-loader.php лоадер →  ├── block-composer-loader.php
├── other-root.php            ✗ в корень mu-plugins не копируется
└── README.md                 ✗ не payload, не лоадер
```

Почему строго так:

- Лоадеры подключают код через `require __DIR__ . '/<name>/...'` — layout
  рассчитан ровно на эту глубину. Копия всего репо целиком сдвигает пути на
  уровень вниз, и require ломается.
- Корневой файл, не являющийся лоадером, в корне `mu-plugins/` задвоит
  объявление класса (payload уже содержит этот код).

Для репо без внутренней папки (как cfs_next) payload — корень репо целиком:
всё, кроме лоадера, уезжает внутрь `mu-plugins/<name>/`, включая корневые
файлы.

## Порядок: install → deploy

Развёртывание идёт **после** `wp core install`, а не до. `wp core install`
загружает WordPress уже с mu-plugins; плагины, трогающие базу на загрузке
(создающие таблицы и т.п.), не выживут на ещё не созданных таблицах — фатал
на ровном месте.

## Проверка в стенде

mu-плагины не видны в `wp plugin list` — они must-use. Проверяйте классами и
функциями через `wp eval-file`; тест-команда профиля выполняется внутри
контейнера:

```php
<?php // smoke.php — тест-команда профиля
$checks = [
    'cfs_next'          => class_exists('Custom_Field_Suite'),
    'block-composer'    => function_exists('bc_render_block'),
    'furniture-constructor' => class_exists('FC_Config'),
];
$fail = 0;
foreach ($checks as $name => $ok) {
    echo ($ok ? '[ok] ' : '[FAIL] ') . $name, PHP_EOL;
    $fail += $ok ? 0 : 1;
}
exit($fail ? 1 : 0);
```

## Грабли из практики (все покрыты тестами airlock)

| Симптом | Причина |
| --- | --- |
| `Failed opening required .../mu-plugins/<name>/<name>.php` | Скопировали весь репо вместо payload — `__DIR__` лоадера считает глубину иначе |
| `Cannot declare class ...` (задвоение) | Корневой не-лоадер попал в корень `mu-plugins/` |
| Фатал при `wp core install` | Плагины развернуты до установки ядра |

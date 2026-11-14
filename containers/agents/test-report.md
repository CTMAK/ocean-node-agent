# Проверка CLI-контейнеров 14.11.2026

Сборка и проверки выполнены на Linux VM `Ocean-agent-worker`, `192.168.1.92`,
Docker 29.1.3, Linux amd64. Все три образа собраны и присутствуют в локальном
Docker. Точные image IDs, время последнего прогона и результаты записаны в
[test-report.json](test-report.json).

| Образ | Сборка | Запуск CLI | Остальные проверки |
|---|---|---|---|
| Codex 0.169.0 | Успех | `--version`, `--help` успешны | UID, read-only root, writable workspace/state, сохранение и разделение state volumes успешны |
| Claude Code 2.1.325 | Успех | `--version`, `--help` успешны | UID, read-only root, writable workspace/state, сохранение и разделение state volumes успешны |
| OpenCode 1.19.5 baseline | Успех | `--version`, `--help` успешны | UID, read-only root, writable workspace/state, сохранение и разделение state volumes успешны |

Первоначально Claude и OpenCode завершались с кодом 134 и сообщением Bun:
`this CPU is missing SSE4.2 support`. Пользователь изменил настройки CPU VM 107
на хосте Proxmox и перезапустил VM. После этого внутри VM подтверждены SSE4.2
и AVX2. Повтор `manage.py --check-only` завершился успешно для всех трёх образов
без пересборки. Настройки Proxmox агентом не менялись.

Все проверки запускались без сети, API keys и вызовов модели. Подписки,
инференс, headless turns, events/permissions, интеграция Backend/Node и native
checkpoint/resume для этих трёх CLI не проверены и не объявляются реализованными.
Основной `ocean-node-agent` после перезапуска VM активен с прежним `ocean-test/test-v1`.

Локально прошло 46 unit tests Node (`unittest discover`, Python 3.12.3),
включая 3 новых проверки распаковщика: сохранение executable без setuid,
отклонение traversal/symlinks и ограничение размера. Compose YAML проверен
`yamllint --strict`. На VM Compose plugin отсутствует; Compose-запуск не проверен.

После первоначальной сборки свободно было 380 MiB (96% занято). Пользователь
увеличил диск VM до 30,5 GiB. 14.11.2026 проверены границы разделов, сохранён
дамп таблицы разделов в `/var/backups/ocean-node-agent/sda-before-grow-20261114.sfdisk`,
выполнены `growpart /dev/sda 1` и online `resize2fs /dev/sda1`. Итог: раздел
29,5 GiB, файловая система отображается как 29 GiB, свободно 20 GiB, занято 31%.
`ocean-node-agent` активен; форматирование и очистка images/volumes не выполнялись.

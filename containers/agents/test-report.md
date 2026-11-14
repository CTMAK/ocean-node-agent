# Проверка CLI-контейнеров 14.11.2026

Сборка выполнена на Linux VM `Ocean-agent-worker`, `192.168.1.92`,
Docker 29.1.3, Linux amd64. Все три образа собраны и присутствуют в локальном
Docker. Точные image IDs и результаты записаны в [test-report.json](test-report.json).

| Образ | Сборка | Запуск CLI | Остальные проверки |
|---|---|---|---|
| Codex 0.169.0 | Успех | `--version`, `--help` успешны | UID, read-only root, writable workspace/state, сохранение и разделение state volumes успешны |
| Claude Code 2.1.325 | Успех | Блокирован: SSE4.2 отсутствует в VM | Не выполнены после ошибки старта CLI |
| OpenCode 1.19.5 baseline | Успех | Блокирован: SSE4.2 отсутствует в VM | Не выполнены после ошибки старта CLI |

Claude и OpenCode завершаются с кодом 134 и сообщением Bun:
`this CPU is missing SSE4.2 support`. Baseline OpenCode снимает требование AVX2,
но не SSE4.2. Настройки Proxmox из этой работы не менялись. Нужен подходящий
тип виртуального CPU, затем повтор `manage.py --check-only` без пересборки.

Все проверки запускались без сети, API keys и вызовов модели. Подписки,
инференс, headless turns, events/permissions, интеграция Backend/Node и native
checkpoint/resume для этих трёх CLI не проверены и не объявляются реализованными.
Основной `ocean-node-agent` остаётся активен с прежним `ocean-test/test-v1`.

Локально прошло 46 unit tests Node (`unittest discover`, Python 3.12.3),
включая 3 новых проверки распаковщика: сохранение executable без setuid,
отклонение traversal/symlinks и ограничение размера. Compose YAML проверен
`yamllint --strict`. На VM Compose plugin отсутствует; Compose-запуск не проверен.

После сборки свободно 380 MiB на корневом диске VM (96% занято). Для рабочих
сессий и дальнейших обновлений требуется дополнительное свободное место.
Автоматическая очистка чужих images, volumes или проектов не выполнялась.

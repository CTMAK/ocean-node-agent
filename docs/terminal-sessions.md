# Терминальные CLI-сессии MVP

Node поддерживает `terminal-v1` для Codex, Claude Code и OpenCode наряду с
прежним `ocean-test/test-v1`. Метаданные пользователя, проекта, UUID, темы и
каталога хранятся в Backend PostgreSQL. Node хранит только локальное runtime
состояние, grant binding и приватный CLI HOME.

## Запуск и отключение браузера

Backend создаёт grant с `agent_type` выбранного CLI и `harness_version=terminal-v1`,
дожидается старых file operations и переводит grant в agent phase до старта CLI.
`session.prepare.data` получает дополнительное поле `terminal_agent` со значением
`codex`, `claude` или `opencode`. Image, argv, host paths и network из API не принимаются.

Node подготавливает FUSE workspace с отображением UID/GID 1000 через существующий
`fuse_identity`. Конфигурация mount и mTLS keys остаются вне контейнера.
Отдельный приватный `native` каталог становится `/agent-state` и HOME CLI.
Tmux работает без своей status bar и prefix keys, чтобы клавиши попадали
в выбранный CLI. В контейнере CLI запускается под tmux; Node держит постоянный PTY с
`docker start --attach --interactive`. Браузерные соединения этим PTY не владеют.

Все файлы проекта читаются и записываются через тот же scoped FUSE. Ограничения
существующего файлового транспорта сохраняются: POSIX subset, лимит файла
16 MiB, отсутствие symlink/hardlink. Полная совместимость git/package managers
и произвольных dev tools этим протоколом не обещается.

Разрыв браузерного WebSocket не отправляет Node stop и не отзывает grant.
Backend продолжает renewal. Attach с тем же UUID/grant/epoch читает существующий
PTY и передаёт ввод в существующий CLI. После явной остановки процесс не
восстанавливается автоматически. Restart Node останавливает свои контейнеры
и оставляет незавершённые записи в RecoveryRequired, как прежний протокол.

## mTLS RPC терминала

Используется прежний envelope `/v1/rpc`, отдельный Controller CN и TLS ≥1.3.

| Операция | data | Результат |
|---|---|---|
| `terminal.read` | `offset` integer ≥0 | Base64 output, start/next offsets, truncated, alive |
| `terminal.input` | `content` Base64, 1..8192 decoded bytes | accepted=true |
| `terminal.resize` | `cols`, `rows`, integers 2..500 | resized=true |
| `session.terminal_stop` | `{}` | Stopped и writers_stopped=true |

Read не записывает вывод в durable journal и не создаёт успешный log event на
каждом polling tick. Сохраняется до 2 MiB вывода в RAM; ответ ограничен 32 KiB.
Input/resize проходят обычный fingerprint/operation ID journal. Повтор input
с тем же ID и payload не вводит данные второй раз. Неопределённый input нельзя
повторять с новым ID вслепую. Текст ввода/вывода не попадает в журналы.

Resize меняет размер Node PTY и вызывает узкий Docker Engine resize endpoint
через локальный Unix socket. Docker socket не монтируется в контейнер и не
предоставляется браузеру. Stop/remove сериализованы с watchdog через тот же
runtime control lock, чтобы удаление контейнера не гонялось со snapshot inventory.

CLI, завершившийся самостоятельно, получает Exited; финальный вывод можно
прочитать, а пользователь может явно завершить сессию и освободить scope.
Stopped не занимает Node capacity. Stop сохраняет HOME на Node и подтверждает
закрытие runtime/FUSE; Backend отдельно получает Storage fencing ACK, только
после этого освобождает lock и reservation.

Если prepare был отклонён до создания локальной session record, stop допускает
ACK `no_runtime_created=true` только при отсутствии staging каталога и любых
собственных ресурсов с этим session label, после успешной reconciliation.
Неизвестный staging/orphan не выдаётся за подтверждённое завершение.

`session.turn`, `quiesce` и checkpoint test-v1 не используются для terminal-v1.
Native state может включать OAuth/API credentials: его нельзя целиком передавать
в универсальный Storage checkpoint. У terminal-v1 native resume после stop
по-прежнему нет; для chat-v1 уже реализованы [same-node resume](native-resume.md)
и allowlist credential cache. Это разные режимы, а не универсальный экспорт CLI.

## Закреплённые образы и сеть

Администратор добавляет необязательные поля Node config:

```json
{
  "terminal_images": {
    "codex": {"image":"sha256:<64 lowercase hex digits>","version":"0.169.0"},
    "claude": {"image":"sha256:<64 lowercase hex digits>","version":"2.1.325"},
    "opencode": {"image":"sha256:<64 lowercase hex digits>","version":"1.19.5"}
  },
  "terminal_network":"bridge"
}
```

Используйте реальные image IDs из успешной сборки `containers/agents/manage.py`.
В конфигурацию не передаются mutable tags. Runtime проверяет наличие образов
и non-root default user. Terminal container ограничен UID/GID 1000, 1 CPU,
2 GiB RAM, 256 pids, read-only root и no-new-privileges, без capabilities.
Container `/tmp` — ограниченный tmpfs с exec: OpenTUI извлекает и загружает
свою нативную shared library оттуда. Это не host mount.

Default network для terminal — `none`; `bridge` явно включает администратор
для пользовательского входа в провайдера и model API. Host ports не публикуются.
Bridge не является production egress allowlist. Storage Node key, Controller key,
Backend token и Docker socket в CLI не передаются. Вход в аккаунт выполняет сам
пользователь через интерфейс агента. Тесты без credentials не доказывают вход
в подписку, успешный model inference или работоспособность всех tool/sandbox режимов.

Inventory публикует `terminal_agents` с версиями и `terminal_reconnect=true`.
Прежний `same_container_resume=false` описывает test-v1 checkpoint restore,
который создаёт новый контейнер; это не запрет browser attach к работающему CLI.

## Конфиг и авторизация пользователя (14.11.2026)

Новый prepare может включать пару `terminal_owner_id` (канонический UUID
пользователя Backend) и `agent_config` (строка или null). Они допустимы только
вместе с terminal_agent. Owner поступает от доверенного Backend, а не из
браузерного session input. Проверка TOML/JSON и лимита 64 KiB выполняется до
journal/mount. В registry записывается owner UUID, но не текст конфига или ключи.
Config остаётся в приватном native HOME, не в workspace/FUSE или mount.json.

На каждом новом prepare создаётся отдельный `native/home` и конфиг копируется
в `.codex/config.toml`, `.claude/settings.json` или
`.config/opencode/opencode.json`. Файлы получают UID/GID 1000 и mode 0600.
Backend сохраняет launch snapshot, так что изменение настроек влияет на
последующие сессии. Нативный CLI может дополнять свой файл при работе.

Авторизация между UUID сессий сохраняется в private Node cache
`<staging>/agent-credentials/<owner UUID>/<agent>`. Копируются только
`.codex/auth.json`, `.claude/.credentials.json`, `.claude.json` и
`.local/share/opencode/auth.json`, в соответствии с выбранным агентом.
Cache не монтируется в контейнер. При чтении native пути применяется openat с
O_NOFOLLOW к каждому компоненту; читаются только обычные JSON-объекты до 1 MiB.
Неверный/частичный файл не заменяет прежний cache. Перенос между Node и
распространение logout на ранее запущенные сессии пока не реализованы.

Codex: --no-daemon --dangerously-bypass-approvals-and-sandbox и file credential
store. Claude: --dangerously-skip-permissions и --settings с sandbox.enabled=false.
OpenCode: OPENCODE_CONFIG_CONTENT задаёт permission {"*":"allow"}. Внешняя
Docker изоляция сохраняется. tmux escape-time=0 исключает задержку отдельного Esc.
SQLite RPC, включая lookup для diagnostics, сериализованы общим Service RLock.

При обновлении Node работающие контейнеры останавливаются штатной reconciliation;
развёртывание требует свободного Node или согласованного завершения активных
сессий. Restart сам по себе не восстанавливает выполнявшуюся задачу.

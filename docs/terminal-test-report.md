# Терминальный MVP: проверка 14.11.2026

Исторический отчёт указанной даты. Актуальное состояние и новые проверки — [общий отчёт](test-report.md), [возобновление](native-resume.md).

Итоговый browser suite завершён в **15:04:03 UTC**. Все три CLI прошли
сценарий в настоящем Chromium 142 (Playwright Core 1.65.1), через Backend
`192.168.1.93`, Node `192.168.1.92` и Storage `192.168.1.90`.
[Машинный результат](test-results/terminal-browser-2026-11-14.json) содержит UUID,
container IDs, PID контейнера, каталоги и результаты проверок. Credentials и
сырые терминальные данные в отчёт не включены.

Для каждого CLI выполнено: Ocean login → проект → каталог → тема и агент →
запуск → WebSocket attach → resize → закрытие вкладки → новый login → возврат
через список сессий проекта → attach к тому же UUID/контейнеру/PID → запись
проверочного файла из контейнера и чтение через Backend API/FUSE/Storage →
явное завершение → подтверждённый Stopped/fencing. WebSocket error frames
и browser page errors в итоговом прогоне отсутствовали.

| CLI | Версия | UUID сессии | Итог |
|---|---|---|---|
| Codex | 0.169.0 | `8af3d5bd-00c5-4714-a035-2a0a05e7ab45` | PASS |
| Claude Code | 2.1.325 | `b9773073-c782-46e8-9680-031f05b946f9` | PASS |
| OpenCode | 1.19.5 | `42ac55af-9709-4cd6-9f16-3bd6f877f8ff` | PASS |

Fixture-проект `90e20634-e9fe-4b89-bf49-d60ed112730b` оставлен на Storage;
проекты и файлы теста не удалялись. Контейнеры завершены отдельным stop API,
а не закрытием браузера. Проверка файла использует `docker exec python3`
в non-root контейнере; это проверка доступа к файлам, не код, сгенерированный моделью.

Дополнительно прошли **55 unit tests Node** на Python 3.12.3. Они проверяют
прежний lifecycle, protocol validation, настоящий host PTY, bounded output,
input idempotency, освобождение capacity после Stopped, подтверждение отсутствия
runtime после отказа prepare, обработку Exited и сериализацию удаления с watchdog.
Unit tests с fake runtime не считаются испытанием Docker/FUSE.

Backend suite работает с PostgreSQL в отдельной тестовой БД и проверяет
ownership, тему/каталог/даты, stop при потерянном ACK, запрет renewal во время
stop, WebSocket auth/origin, disconnect/reconnect и отсутствие повторного start.
Его JUnit и итог описаны в соседнем Backend `docs/terminal-test-report.md`.

В ходе подготовки исправлены отсутствующий procps, требования OpenTUI к tmpfs,
resize через Docker Engine API, конфликт default tmux keys и гонка inventory
watchdog с удалением контейнера. После исправлений выполнен итоговый browser suite.
Вход в подписки провайдеров, OAuth/API credentials, model inference, native
checkpoint/resume после остановки или аварии не выполнялись. Public HTTPS/WSS
proxy не настраивался: browser suite использовал локальный SSH-туннель;
Backend ↔ Node ↔ Storage использовали существующие mTLS-интерфейсы.

## Дополнение: конфиги и сохранение авторизации

14.11.2026: **59 unit tests PASS** на Linux Node VM (Python 3.12.3, 4,336 с).
Новые тесты используют настоящие временные файлы: native config paths, перенос
credential JSON между сессиями одного owner, изоляция другого owner, partial
write, symlink/FIFO denial. Три настоящих CLI дополнительно запущены через новый
Runtime в отдельных временных Docker workspace: native config UID 1000 и
параметры без внутренней sandbox/approvals проверены. FUSE в этом дополнительном
прогоне не использовался, model inference не выполнялся.

Codex login status распознал старую авторизацию в readonly HOME при network=none.
Credential cache перенесён после сверки владельца каждого UUID с Backend DB.
Никаких токенов или содержимого auth.json в отчёте нет.

После согласованной остановки активной сессии Node release f45597c установлен
на основном worker; backup —
`/var/backups/ocean-node-agent/agent-settings-20261114T181712Z`.
На основном Backend 8080 browser suite 14.11.2026 в 18:33:11 UTC подтвердил
применение трёх native configs, owner binding, повторный attach к прежнему
container ID/PID, настоящую запись/чтение через FUSE/Storage и Stopped/fencing.
[JSON](test-results/agent-settings-live-2026-11-14.json). Ошибок JS/WS не было.
Чужой Codex login не попал в HOME тестового пользователя. Для владельца создана
новая рабочая сессия d948631f-fd69-4e01-a54a-09b4a393ec6f: auth.json восстановлен,
login status распознаёт вход, sandbox bypass присутствует в command. Сессия
оставлена работать, model inference в проверках не запускался.

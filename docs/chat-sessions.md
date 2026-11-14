# Чат с нативными агентами

Backend выбирает `chat-v1`, вызывает session.prepare с session_mode=chat,
terminal_agent, terminal_owner_id и приватным snapshot настроек. Файловый scope,
grant binding и внешние Docker ограничения сохраняются. Внутренняя sandbox CLI
выключена. Контейнер получает 1 GiB RAM, 1 CPU, 256 PID, отдельный HOME и RO
attachments. Порты native OpenCode сервера наружу не публикуются.

`chat_bridge.py` RO подключается из установленного пакета Node. Codex app-server
говорит JSON-RPC, Claude Code — persistent stream-json, OpenCode — REST/SSE.
Bridge переводит native события в ready/delta/message/tool/turn_completed/auth.
Пользовательские shell команды не исполняются host Node, только native CLI
внутри scoped контейнера.

Node RPC: chat.read/send/upload/control. RPC валидирует session/grant/epoch,
актуальный lease и режим; read архива после Stopped разрешён отдельно, без
возобновления Storage. UUID и fingerprint защищают доставку от повтора.
Неизвестный результат записи stdin повторно не отправляется.

События сохраняются в chat-spool/events.db вне mounts; прочитанный cursor
подтверждается следующим read после PostgreSQL commit. Spool до 16 MiB с
backpressure. После stop история остаётся в Backend. Миграция активного процесса
между Node и автоматическое восстановление native диалога не реализованы.

Кэш авторизации остаётся отдельным по user/agent. capabilities отдаёт только
owner UUID, тип агента и наличие credentials; содержимое токенов не передаётся.
Canonical config Backend применяется только к новым сессиям.

Проверки: 71 unit tests; tests.chat_native_vm запускает все три CLI с текстом,
изображением, настоящей shell tool и cancel против deterministic upstream.
Runner использует временный workspace без FUSE. Полный deployed Backend → Node
→ FUSE → Storage проверяется отдельно; отчёт находится в ocean-backend/docs/
chat-test-report.md.

## Модели и вопросы (15.11.2026)

chat.send принимает optional model ID. Codex turn/start, Claude control set_model,
OpenCode prompt_async.model меняют модель следующего сообщения в том же native
разговоре. models событие содержит безопасный каталог текущего провайдера;
model — подтверждённый native идентификатор для turn. Для OpenCode большой
bundled каталог читается с лимитом 32 MiB до connected-provider фильтра; сбой
каталога не завершает работающий чат.

question_answered/question_closed записываются в durable spool. Pending native
question удаляется после передачи ответа; finish закрывает оставшиеся вопросы.
Codex JSON-RPC, Claude AskUserQuestion и OpenCode question ответы сохраняют native
request binding. Каталоги и события не содержат provider API keys.

Проверено: 74 Node unit tests; все три CLI переключили модель в той же сессии
против локальной HTTP fixture. Claude и OpenCode запросили и получили реальные
native структурированные ответы. Codex question/reply проверен adapter unit test.
Документация Backend: docs/models-questions.md.

## Account login (15.11.2026)

Claude uses a separate `claude auth login --claudeai` PTY process in the same private
HOME. Only the authorization URL/status are emitted. A bounded printable one-time
code arrives via `chat.control/auth_code`; it is never emitted as an event or stored
as a command body. Echo is disabled. Success is checked with native auth status,
then the idle stream-json SDK restarts with the same conversation ID. Reader
process generations prevent the intentional old process exit from closing the bridge.
Cancel/timeout cleans up the login child and keeps the SDK running.

OpenCode's existing OpenAI device OAuth is now the default account option in Ocean.
After success its native connected-provider catalog supplies the account default
model; explicit per-message selections still override it. The account model is part
of durable native bridge state and is sent to Backend for future-session config.
Subscription access still depends on the account/provider. No real user's OAuth
callback is completed in automated tests.

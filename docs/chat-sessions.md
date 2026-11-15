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
между Node и аварийное восстановление потерянного native state не реализованы.
Штатный Stopped chat-v1 возобновляется на прежнем Node: [native resume](native-resume.md).

Кэш авторизации остаётся отдельным по user/agent. capabilities отдаёт только
owner UUID, тип агента и наличие credentials; содержимое токенов не передаётся.
Canonical config Backend применяется только к новым сессиям.

Проверки на 15.11.2026: 85 unit tests; tests.chat_native_vm запускает все три CLI с текстом,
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

## Вход по аккаунту (15.11.2026)

Claude запускает отдельный `claude auth login --claudeai` в PTY того же приватного
HOME. В события попадают только ссылка и статус. Одноразовый печатный код приходит
через `chat.control/auth_code`, не сохраняется телом команды и не транслируется
в события. Echo отключён. После успеха проверяется native auth status и idle SDK
перезапускается с тем же conversation ID. Generation reader не считает выход
старого процесса аварией нового bridge. Отмена и timeout убирают login process.

У OpenCode основным вариантом Ocean стал существующий ChatGPT Device OAuth.
Код берётся из native instructions; группы не обязаны иметь ровно четыре символа.
После успеха каталог подключённых native провайдеров задаёт модель OpenAI,
которая сохраняется в native state и личном конфиге Backend. Явный model следующего
сообщения имеет приоритет. Другие пользовательские провайдеры сохраняются.

Доступ через подписку зависит от аккаунта/провайдера. Реальная выдача URL и Device
Code проверена через установленный Backend → Node → native CLI; callback чужого
аккаунта автоматические тесты не завершают. Локальная fixture проверяет передачу
кода без публикации секрета и перезапуск SDK с прежним ID.

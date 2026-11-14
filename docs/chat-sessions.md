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

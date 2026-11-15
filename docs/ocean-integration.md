# Ocean: действующая интеграция Backend, Node и Storage

Сверено 15.11.2026 с тремя отдельными репозиториями. Предыдущий проект интеграции
сохранён в [истории от 05.11](history/ocean-integration-2026-11-05.md): его таблицы
«Планируется» описывают прежний этап. Этот документ задаёт актуальный статус.

## Участники и размещение

| Компонент | Адрес и роль |
|---|---|
| Backend | .93:8080, PostgreSQL; права, проекты, файлы, locks, slots, история и orchestration |
| Caddy | HTTPS/WSS ocean.rowolfs.ru → LAN Backend; браузер не обращается к Node напрямую |
| Storage | .90:8443, OpenZFS и SQLite metadata; grants, scoped файлы, snapshots, checkpoint/fencing |
| Node | .92:9443; Docker, FUSE, native HOME, PTY и адаптеры чата |
| Podman trial | .92:9444; отдельный исторический trial, не fallback и не дополнительный worker |

Каждый компонент имеет отдельный репозиторий. Дубли ocean-backend в Node/ZFS
удалены; административный Storage сертификат не передаётся на Node.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/ocean-integration.mmd]]

[Исходник](diagrams/ocean-integration.mmd).

## Данные и источники истины

- PostgreSQL Backend: users/local_credentials/auth_sessions; projects/sessions;
  operations/RPC steps; directory_locks/reservations; encrypted chat events/turns,
  attachment metadata и agent_connections. Бизнес-права определяет Backend.
- SQLite Storage: bindings, технические session/epoch/generation, scoped grants,
  журналы create/renew и snapshots. Storage не проверяет пользовательский пароль:
  он проверяет service identity, grant, scope, TTL и фазу записи.
- Registry Node: sessions/operations в SQLite и приватные локальные records.
  Chat spool отдельно содержит events/commands/metadata; тела команд не хранятся,
  используется fingerprint. Native SQLite/JSONL CLI — самостоятельный формат.
- Файлы проекта: ZFS на Storage → scoped HTTPS/FUSE на Node → /workspace.
  Браузер читает и меняет их через Backend File API с ревизиями.
- Канонические личные конфиги и chat attachments находятся на диске Backend.
  Native HOME и allowlist credentials кеша находятся на Node, вне workspace.
  Native resume на прежнем worker сохраняет прежний HOME и native thread.

Полные схемы Backend: соседний ocean-backend/docs/architecture.md и migrations.
Схема Storage: [архитектура](../../ocean-zfs/docs/architecture.md).

## Режимы сессий

| Режим | Исполнение | Остановка и продолжение |
|---|---|---|
| test-v1 | Детерминированный harness | Quiesce → checkpoint → finish → revoke; restore generation |
| terminal-v1 | Настоящий CLI в tmux/PTY | Disconnect сохраняет контейнер; stop явный; native resume не поддерживается |
| chat-v1 | Codex JSON-RPC, Claude stream-json, OpenCode REST/SSE | Disconnect сохраняет процесс; stop сохраняет native локально; resume на том же Node с новым epoch |

Один контейнер на активную сессию. Scope блокируется на lifetime, пересекающиеся
папки не могут одновременно принадлежать разным активным агентам. Возможны
независимые сессии в непересекающихся каталогах в пределах slots. На основном
стенде slots/max_sessions=3; это статическая capacity, не автоматическая оценка RAM.

## Управление, повторы и fencing

Backend допускает lifecycle operation и резервирует scope/slot транзакционно.
Storage назначает grant epoch. Worker сохраняет RPC envelope и intent до отправки;
grant.renew и Node lease_update имеют отдельные устойчивые IDs. Node проверяет
binding и прежний monotonic deadline по scoped grant.lease. Watchdog останавливает
writers при expiry; heartbeat сам по себе не освобождает lock.

Обычные файловые мутации идут Backend → Storage; агентские — через Node FUSE.
Test-v1 имеет browser/agent phase и checkpoint барьеры; chat/terminal переходят
в agent phase на запуске, browser mutations в занятом scope ограничены.
Для chat stop Node подтверждает остановку и flush, Storage — revoke/fence;
после обоих ACK Backend публикует Stopped и освобождает scope. Resume повторяет
admission, выдаёт новый grant/epoch, перемещает локальные native/spool в новый
epoch и подключается к прежнему native диалогу. Это не ZFS checkpoint real CLI.

Неизвестный исход не превращается в success и не повторяется с новым ID.
Staging и locks сохраняются для диагностики. Автоматического recovery-import,
снятия locks по timeout и live migration нет.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/ocean-integration-sequence.mmd]]

[Исходник](diagrams/ocean-integration-sequence.mmd).

## Авторизация и изоляция

Ocean использует локальный login/PostgreSQL и opaque Bearer. Вход агентов —
отдельный: Codex/OpenCode ChatGPT Device Code, Claude browser code либо API config.
Личные конфиги применяются новым сессиям; credentials кешируются по owner/agent.

CLI-контейнеры работают UID 1000, rootfs RO, cap-drop ALL и no-new-privileges.
Внутренняя CLI sandbox выключена по требованию проекта. Наружная изоляция остаётся:
workspace scoped FUSE, native HOME, RO attachments, лимиты cgroup и PID, без
Docker socket и инфраструктурных ключей. CLI имеют bridge-сеть для провайдеров;
фиксированный test-v1 сохраняет network=none. hide_host_metrics использует LXCFS,
OCI policy и запрет sysinfo. Ядро/uname/CPUID не полностью виртуализированы.
Root worker остаётся доверенным к активным данным; это не граница против него.

## Проверки и ограничения

На текущем этапе: Backend 50 PostgreSQL tests, Node 85 unit tests, Storage 33
unit tests. Unit/fake проверки не заменяют реальные Docker/FUSE/ZFS испытания.
Настоящие три CLI проверены с детерминированным upstream: текст, изображения,
shell tool, модели, cancel; вопросы Claude/OpenCode и native resume проверены
отдельно. Полный API/FUSE/browser resume и выдача OAuth ссылок проверены на стенде.
Реальный пользователь завершает вход в браузере; платная inference и качество
моделей не подтверждаются fixture-прогонами.

На 15.11 HTTPS /ready и WebSocket upgrade через Caddy проверены. Перенос между
Node, восстановление native после утраты диска, HA, независимые backup-площадки,
автоматический enrollment и ресурсный scheduler остаются Планируется.

[Контракт Node](backend-contract.md), [native resume](native-resume.md),
[изоляция ресурсов](resource-view.md), [эксплуатация](operations.md).

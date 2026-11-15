# Backend ↔ Node Agent v1

Реализован JSON RPC `POST /v1/rpc`, HTTPS/TLS ≥1.3, обязательный клиентский
сертификат отдельного Node API CA и точный CN `backend_cn`. `GET /v1/live`
проверяет процесс; `GET /v1/ready` — reconciliation, Docker/image и `/dev/fuse`.
Оба требуют ту же mTLS identity. Readiness не обещает доступность Storage.

## Формат запроса

Показанные поля обязательны; дополнительно допускается trace_id (UUID).
Остальные лишние поля отклоняются. Host paths, image, shell,
Docker options, mounts и networking не принимаются из API.

```json
{
  "version": 1,
  "operation_id": "250d46e8-324e-4de3-a648-086b60bc0f8f",
  "operation": "session.start",
  "node_id": "ocean-node-test",
  "session_id": "d5ebc8c7-d12e-40d1-94ab-fc213a7b4f13",
  "grant_id": "0123456789abcdef0123456789abcdef",
  "epoch": 1,
  "data": {}
}
```

`session_id` и `operation_id` — канонические UUID, grant ID — 32 lowercase hex.
Ответ: `{"result": {...}}` или `{"error":{"code":"..."}}`, без credentials.
Ошибки envelope/auth/not found используют HTTP 400/403/404; ошибки execution —
409, временная недоступность верхнего уровня — 503. Авторитетен `error.code`.
Body ≤64 KiB; chunked transfer не поддерживается. Контракт закрытого стенда,
не публичный интернет API. До 16 одновременно обслуживаемых соединений.

## Операции

| operation | Точное data | Предусловие и результат |
|---|---|---|
| session.prepare | grant, restore, native_session_id | Новая либо Finished сессия; Prepared |
| session.start | {} | Prepared; один Running контейнер |
| session.turn | text | Running; fixed test-v1 turn и Storage read-back |
| session.quiesce | {} | Running/Prepared/Quiesced; stop cgroup → Quiesced |
| session.checkpoint | {} | Quiesced/SaveFailed; immutable generation → Saved |
| session.finish | generation | Saved/Cleaning + durable ACK; cleanup → Finished |
| session.lease_update | {} | Prepared/Running/Quiesced, живой lease; scoped Storage confirmation |
| session.status | {} | Точное session/grant/epoch; текущий статус |

`prepare.grant` — **точный** ответ существующего Storage `grant.create`:
`grant_id`, `token`, `epoch`, `expires_at` (Unix seconds), `generation` (UUID/null).
`restore` — bool, обязан совпадать с наличием поколения. `native_session_id`
должен совпасть с созданным в Storage. `text` — UTF-8 строка 1..4096 байт.
Image и команда test-v1 закреплены администратором; registry хранит native ID.

Первоначальный prepare сохраняет доверие к mTLS контроллеру для содержимого
grant и проверяет scoped доступ. Для продления добавлен scoped grant.lease,
проверяющий session/epoch/expiry непосредственно на Storage. При restore
дополнительно проверяется manifest session/epoch/native/version.

## Порядок управления сессией

1. Backend проверяет пользовательские права и Directory Lock lifetime.
2. Административным Storage client создаёт grant выбранной папки, привязанный
   к Node CN. Для новой сессии `agent_type=ocean-test`, `harness_version=test-v1`.
3. Отправляет scoped grant в prepare; Node загружает pinned projection и native
   generation, монтирует существующий FUSE. Затем start.
4. Перед turn: freeze UI → save barrier → Storage `grant.phase=agent` → Node turn.
5. Получает реальный Node quiesce ACK: контейнер остановлен, fixed turns прошли
   fsync/read-back. Лишь затем Storage phase=browser и reload/revision barrier.
6. Checkpoint → durable ACK → finish. Отдельно получает Storage `grant.revoke`
   ACK, прежде чем освобождать lock/выдавать нового writer.

`workspace_durable=true` означает read-back записанного fixed turn файла после
fsync. Только `writers_stopped=true` после quiesce доказывает остановку всего
container cgroup по данным Docker. Событие окончания модели его не заменяет.

## Повторы и неизвестный исход

Registry SQLite WAL/FULL сохраняет hash envelope без диагностического trace_id до side effects.
Тот же operation ID и payload возвращают исходный сохранённый ответ; другой
payload с тем же ID → `OperationConflict`. Ответ повторной команды исторический;
текущий статус нужно читать через session.status с новым ID.

После crash незакрытая операция → `OutcomeUnknown`, без слепого replay. Клиент
сохраняет исходный envelope до отправки и не создаёт новый ID для повторного
turn после timeout. `session.status` — чистое чтение, не записывается в journal.
Новые IDs не обходят state machine: повтор start не создаст второй контейнер.

При `SaveFailed` можно отправить checkpoint **с новым operation ID**: Node
использует сохранённые generation/files и Storage CAS/idempotency. Локальный
checkpoint payload нельзя менять, пока исход старого upload не установлен.

Важные коды: `EpochConflict`, `InvalidState`, `LocalRecoveryRequired`,
`GrantExpired`, `OutcomeUnknown`, `DurableAckRequired`, `FuseLost`,
`CheckpointHashMismatch`, `IncompatibleManifest`, `OperationFailed`.
Последний скрывает сторонние exception messages, которые могли бы содержать
секреты; статус/сохранённые ресурсы подлежат административной диагностике.

## Отказы и повторная авторизация

Новый turn/start проверяет локальный TTL и scoped Storage RPC. Монотонный
локальный deadline не продлевается переводом часов назад. Есть отдельный TTL
watchdog, который не ждёт service lock/Storage RPC; Docker операции stop/start
сериализованы. Revoke/потерю Storage и ресурсов проверяет второй monitor.
Storage client имеет собственный timeout 180 секунд; мгновенный local stop при
сетевом разрыве не обещается. Server fence работает независимо от local monitor.

После restart Node останавливает собственные containers, сохраняет staging и
объявляет RecoveryRequired. Автоматическое восстановление непроверенного dirty
state и reauthorize in-place **Планируется**: API намеренно не разрешает перезаписать
такую сессию. Нужны операторская сверка и новый server-fenced grant; процедура
описана в [эксплуатации](operations.md). Нормальное restore Finished сессии под
новым epoch реализовано. Heartbeat не освобождает Directory Lock. Продление
lease реализовано через session.lease_update со scoped подтверждением Storage;
см. [подготовительный контракт](backend-preparation.md). TTL до 3600 секунд.


## Отдельный rootless trial

На 9444 доступен тот же контракт через отдельный Podman trial. Runtime нельзя
выбирать полем клиентского запроса; он закреплён точкой запуска службы. Основной
9443 остаётся Docker. Подробности и границы — [Podman trial](podman-trial.md).

## Дополнение 05.11.2026

Реализованы необязательный trace_id, session.lease_update и авторизованный
GET /v1/inventory. Поля, ошибки и recovery: [подготовительный контракт](backend-preparation.md).

## Терминальные CLI (14.11.2026)

Добавлены optional `prepare.terminal_agent`, terminal read/input/resize и
`session.terminal_stop`. Схема, режимы, безопасность и ограничения —
[терминальные сессии MVP](terminal-sessions.md). Test-v1 остаётся совместимым.

## Нативный чат и штатное возобновление (15.11.2026)

session.prepare принимает session_mode=chat, terminal_agent, terminal_owner_id,
приватный snapshot agent_config и при resume from_epoch. Для resume допустим
только Stopped chat record с тем же owner/agent/native ID и последовательным epoch. Точные поля
проверяет validation.py; runtime/image/host path не выбираются клиентом.

chat.read `{after,limit}` возвращает последовательные события/alive/has_more;
следующий after подтверждает предыдущий диапазон после PostgreSQL commit.
chat.send доставляет turn_id/text/attachments/model; chat.upload сохраняет байты
вложений; chat.control принимает action и data. Actions: cancel (turn_id),
auth_start, auth_cancel, auth_code (code, только Claude), answer (request_id/answers).
UUID/Fingerprint защищают ввод от повторов; код OAuth телом команды не журналируется.

После stop чтение архивного spool допускается с сохранённым binding без нового
grant. Resume выдаёт новый grant и переносит local native/spool в новый epoch;
это отдельный путь от test-v1 checkpoint и от terminal-v1, у которого resume нет.
[Чат](chat-sessions.md), [возобновление](native-resume.md),
[полная интеграция](ocean-integration.md).

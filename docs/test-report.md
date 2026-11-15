# Отчёт проверок — 04–05.11.2026

Текущая регрессия 15.11.2026: **85 unit tests PASS**, выполнена pre-push hook.
Настоящие CLI, resume, account login и resource-view проверены отдельно;
[текущая интеграция](ocean-integration.md), [чат](chat-sessions.md),
[resource-view](resource-view.md), [resume](native-resume.md).
Ниже сохранены датированные исторические прогоны и их собственные ограничения.

Разделы исходного отчёта ниже описывают Docker-испытания 04.11.2026. Отдельный
rootless trial 05.11.2026 описан в дополнении в конце и [подробном отчёте](podman-trial.md).

## Итог

**Служба установлена на worker, полный test-v1 lifecycle через её API проверен.**
`ocean-node-agent.service` active/enabled, Node API `192.168.1.92:9443`, TLS 1.3
с отдельным CA и точным controller CN. Административный клиент работает на
Storage VM; Node получает только scoped grant и Node Storage certificate.

Финальный positive fixture: project `node-test-29cf9ff7a0f7`, session
`cd3900ee-fb33-4ae5-b5a8-220750f17c88`. Прошли оба epochs: новый контейнер → turn →
quiesce → checkpoint → durable cleanup → server revoke, затем новый контейнер →
restore → продолжение. Это детерминированный test harness, не Codex/Claude/DeepSeek.

## Среда и установка

| Компонент | Фактическая проверка |
|---|---|
| Storage | SSH `deploy@192.168.1.90`, hostname Ocean-zfs, sudo без пароля; ocean-zfs и executor active |
| Worker | SSH `deploy@192.168.1.92`, hostname Ocean-agent-worker, sudo без пароля |
| Node installation | `/opt/ocean-node-agent`, `/etc/ocean-node-agent/agent.json`, systemd unit установлен; повторная установка успешна |
| Storage admin test client | `/opt/ocean-node-agent-admin`; Backend Storage credentials остались на Storage VM |
| API PKI | `/etc/ocean-node-api-pki` на Storage; на worker только ca.crt/server.crt/server.key |
| Image | python digest `sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30`, локально inspect и использован |
| systemd unit | `systemd-analyze verify` на worker: PASS |
| Native staging | root 0700, registry.db 0600; рабочая SQLite локальна |

Первоначальный запрет SSH socket относился к первой ограниченной среде.
После предоставления сетевого доступа соединения успешно перепроверены; это
больше не блокер. Storage authority code не менялся; на Storage добавлены только
административный runner/API PKI и новые тестовые projects/grants.

## Локальные и модульные проверки

**30 PASS**: `python3 -W error::ResourceWarning -m unittest discover -v`.
Выполнены локально на Python 3.13.9 и отдельно на worker Python 3.12.
Compileall исходников/deploy/tests: PASS.

Эти tests используют fake Docker/Storage и настоящие local JSONL/SQLite:
operation retries/conflicts/Pending, epochs, native Backup API с открытым WAL
connection, manifest/version/hash rejection, сохранение staging, моделируемые
сбои stop/Storage/FUSE/container, image/argv/path/certificate проверки.
Добавлены regression tests: EACCES/EPERM для скрытой области принимаются как
отказ доступа; видимый путь и неожиданный EIO не считаются успехом.
Они не заменяют реальные проверки ниже.

## Реальный жизненный цикл API: tests/smoke_vm.py

Финальный runner выполнен на Storage VM после повторной установки финального
кода. Оба прохода успешны; проверены:

- readiness через настоящий mTLS API;
- prepare/start и один временный контейнер;
- fixed turn с fsync/close workspace и Storage read-back;
- настоящая JSONL история и локальная SQLite transaction;
- RO config/utilities и отказ доступа к `.agents`/соседнему Frontend;
- идентичный retry turn без повторной записи;
- `OperationConflict` для изменённого payload того же ID и `EpochConflict`;
- stop/quiesce, checkpoint durable ACK, удаление собственного container/mount/staging;
- Storage server revoke ACK;
- restore под новым epoch в новом контейнере, продолжение JSONL/SQLite.

Первый прогон обнаружил ошибку **тестового probe**: Path.exists() распространял
PermissionError, когда Storage намеренно возвращал EACCES для `.agents`.
Harness исправлен, добавлены regression tests. Первый fixture server-fenced,
его native/intent/staging сохранены. Последующие positive прогоны успешны.

## Реальные отказные испытания: tests/faults_vm.py

| Инъекция на новой fixture | Результат |
|---|---|
| `docker kill` собственного container | RecoveryRequired, PID=0, новый turn запрещён, native сохранён |
| SIGKILL конкретного собственного FUSE PID | RecoveryRequired, container остановлен, native сохранён |
| Grant TTL 10 секунд | Expiry обнаружен, admission закрыт, container остановлен |
| Storage `grant.revoke` | Server fence ACK, Node RecoveryRequired, container остановлен |
| Worker firewall REJECT только Storage:8443 | Потеря Storage обнаружена, container остановлен, staging сохранён; правило снято finally |
| Revoke после quiesce, затем checkpoint | SaveFailed, finish без durable ACK отклонён, native сохранён |
| SIGKILL main Node process | systemd restart, собственные containers остановлены, RecoveryRequired без blind resume |

Во всех семи сценариях API status сверялся с настоящими Docker State.Running,
Restarting и PID=0; локальная SQLite integrity/одна сохранённая запись и JSONL
проверялись на worker. Server revoke выполнен отдельно от local stop.
Полного hard power-off гипервизора и произвольного dirty-write partition не было.

## Реальный отказ checkpoint по ZFS quota

`python3 -m tests.checkpoint_failure_vm`: PASS.
Project `node-fault-72478a699903`, session
`dfee7191-2bfa-4dc3-a5bd-80ab6b15f267`.

После quiesce SQLite test fixture расширена несжимаемым blob более 2 MiB.
State dataset quota/refquota=1 MiB; фактически `zfs get` показал used=1 MiB.
Checkpoint upload отклонён, статус SaveFailed; native, snapshot и immutable
checkpoint payload остались на worker. Retry того же operation ID вернул тот же
отказ, finish отклонён. После server revoke новый grant вернул generation=null:
неполный upload не опубликован как committed generation. Новый grant тоже отозван.
Исходная локальная SQLite сохранена, а test dataset с partial incoming не удалён.

## Фактическая изоляция и сервисная идентичность

`python3 -m tests.security_vm`: финальный прогон PASS.

Docker inspect подтвердил: NetworkMode none, нет privileged/host PID, CapDrop ALL,
no-new-privileges, rootfs RO, CPU 1, memory/swap 256 MiB, PID limit 64, tmpfs
64 MiB. Ровно пять разрешённых bind mounts, config/utilities/harness RO,
workspace/native RW, propagation rprivate. Node находится в host mount namespace —
сверены `/proc/<MainPID>/ns/mnt` и `/proc/1/ns/mnt`.

После quiesce Docker PID=0; после durable finish свой container и epoch staging
отсутствуют. Отдельный собственный test sentinel **без Ocean labels** пережил
reconciliation/restart и оставался Running; затем удалён самим тестом. Первый
security runner слишком рано прочитал readiness после Type=simple restart;
добавлено ожидание фактической готовности, повторный прогон PASS.

Отдельные настоящие security probes:

- Node Storage certificate получает `Forbidden` на `project.list`.
- Node API без клиентского сертификата отклоняется на TLS.
- Сертификат правильного API CA, но с неверным service CN → HTTP 403.
- TLS 1.2 отклоняется; успешный API client использует TLS ≥1.3.
- На worker `/etc/ocean-zfs/clients` содержит только node.json/node.crt/node.key;
  API PKI — только ca.crt/server.crt/server.key. Backend/CA/controller private keys
  туда не переносились. Это проверка известных credential locations, не полный
  forensic audit всего диска root worker.

## Финальное состояние и очистка

Служба active, unit enabled; обе Storage службы active. Повторная установка
финального кода успешна, после неё заново выполнен полный двухэтапный lifecycle.
Код установленного пакета сверялся по SHA-256. Работающих containers и session
FUSE mounts на worker нет, временного firewall rule нет.

Девять остановленных аварийных containers с PID=0 и recovery staging сохранены
для диагностики; это намеренное сохранение данных без durable checkpoint ACK.
Пользовательские projects и чужие ресурсы не удалялись. Два оставшихся собственных
recovery FUSE mounts сняты обычным unmount после сверки native/закрытых writers
и server fencing. Staging не удалялся. Тестовые Storage projects сохранены.
Диски не форматировались, Proxmox не менялся, commit/push не выполнялись.

## Ограничения

- Реальные Codex/Claude/DeepSeek, автоматический recovery-import/reauthorization
  из RecoveryRequired, ротация сертификатов и промышленная HA — Планируется.
  Согласованный grant renewal реализован позднее; см. дополнение подготовки Backend.
- FUSE v0.1 имеет 16 MiB/file/checkpoint и whole-file memory buffers, POSIX subset
  без links. Полного durable dirty-cache recovery нет; при SIGKILL FUSE могут
  теряться неподтверждённые bytes. Тесты выполнялись после завершённого turn,
  потеря процесса под незавершённой произвольной записью не проверена. Node
  сообщает RecoveryRequired и не удаляет последнюю локальную native копию.
- Root worker и Docker daemon входят в TCB. Контейнерный UID 0 без capabilities;
  host namespace не ограничивает root worker, userns/rootless/microVM не настроены.
- Нет hard realtime stop SLA, public HTTP/load audit, независимого backup,
  registry GC/staging disk quota. Две VM одного физического хоста.
- Потерянный durable ACK checkpoint проверен модульно; реальная потеря именно
  ответного пакета после server commit отдельно не инъецировалась.
- Mermaid rendering и отображение .mmd embeds в Obsidian не проверены. Git PNG
  теперь применим: checkout восстановлен, см. [Git-обзор](diagrams/git.md).

## Историческая публикация

Целевой путь `Projects/Linux/Ocean/ocean-node-agent/`: 13 документов/источников.
Перед продолжением успешно перечитан отчёт через Obsidian MCP. Обновлённые
материалы сверяются read-back; текстовое чтение не доказывает rendering.
Общая инфраструктурная заметка также актуализируется без публикации credentials.


## Дополнение 05.11.2026 — rootless Podman

На worker установлен Podman 4.9.3 и отдельная служба ocean-node-agent-podman-trial
на 9444. Root контейнера отображён в host UID 1001 (ocean-runtime), не UID 0.
Основной Docker Node PID=77489 запущен с 04.11.2026 17:53:50 UTC, не перезапускался.
Inspection Docker-сессии 05.11 завершились по своему TTL, не из-за миграции.

35 unit tests PASS локально и на worker; реальные прогоны отдельно от mocks:
два полных двухэтапных lifecycle через FUSE/Storage/ZFS, UID и secret isolation,
cgroup limits, SIGKILL trial Node/reconciliation, FUSE crash и expiry — PASS.
Повторная установка trial прошла. Rootful Podman service/socket выключены.

Сохранены четыре остановленных rootless containers и их native staging после fault
tests. Их grants отозваны, собственные mounts сняты после проверки native и
завершённого turn. Новых production harness, apt и durable dirty recovery нет.

Файлы и SHA-256 установленного trial, ссылки и публикация проверяются отдельно.
Git PNG по-прежнему неприменим: репозиторий Git отсутствует. Рендеринг Mermaid
и Obsidian embeds не проверен.

После SIGKILL FUSE обнаружен stale mount, который os.path.ismount() не
распознал. Runner исправлен на проверку /proc/self/mountinfo, свой mount снят
обычным unmount с сохранением native. RecoveryRequired не очищается автоматически.
Два старых Docker inspection mounts вне trial оставлены без изменений.

## Подготовка Backend — проверка 05.11.2026

Реализованы JSON diagnostics/trace, durable grant.create/result, идемпотентный
Storage renew, scoped grant.lease, Node session.lease_update и GET /v1/inventory.
Контракт: [backend-preparation.md](backend-preparation.md).

Локально: Storage 33 tests, Node 43 tests с -W error::ResourceWarning — PASS.
FakeControl/runtime проверки не являются испытаниями OpenZFS/Docker/FUSE.
Покрыты concurrency/retry/conflicting payload, потерянный/игнорируемый ответ,
отказ транзакции, реальный выход subprocess до/после SQLite COMMIT, restart
с fencing старого результата, expiry/revoke, задержанный lease response,
wall-clock rollback и monotonic expiry, Pending/OutcomeUnknown, сохранение
staging, отсутствие секретов в diagnostics и авторизация inventory handler.
Clock jumps и crash boundaries моделировались локально; часы VM не менялись.

На VM обновлены Storage API/executor и основной Docker Node 9443; код клиента
на worker и административный runner также обновлены. Предыдущий код сохранён
в /opt/*-before-backend-preparation-20261105. Конфиги/credentials не переносились.
Podman trial 9444 не обновлялся; его новые RPC этим отчётом не подтверждаются.

На настоящих mTLS/Docker/FUSE/ZFS выполнен tests.smoke_vm --backend-preparation:
два epoch, native JSONL/SQLite, grant retry/lookup, renew/update и повтор ACK,
inventory, turn/quiesce/checkpoint/durable ACK/finish/revoke и restore в новом
контейнере. Первый запуск сразу после start службы получил ConnectionRefused
до окончания reconciliation; повтор после готовности прошёл. Ошибка не трактовалась
как результат mutation и не создала fixture.

Отдельный tests.lease_vm: после согласованного renewal контейнер пережил исходный
TTL и штатно сохранился; Storage-only renew не обошёл исходный Node deadline;
revoke между renew/update привёл к RecoveryRequired и writers_stopped=true.
Все grants тестов отозваны. Новые и прежние проекты/аварийные staging сохранены.
Fixture коротких TTL: lease-test-8bd80f982784; recovery sessions:
13d7a3cd-4d96-4524-9510-8230b039be57 и 04a1a434-15f3-407b-9583-297f4672076f.
Примеры успешных lifecycle fixtures: node-test-f2eca4641d23,
node-test-314d62635a10. Повтор runner создаёт собственную новую fixture.

Не проверялись в этом этапе: SIGKILL служб на VM с активным новым grant,
реальное изменение часов VM, физическая потеря питания/диска, HA и load tests.
Исторические отказные испытания ниже/выше относятся к прежнему контракту и не
подменяют новые проверки. Потеря ответа моделируется retry после игнорирования
результата, а не перехватом и обрывом TCP ACK на стенде.

Same-container resume, реальные harness и интерактивный writer barrier,
recovery-import, production credential protection/retention, Backend DB/locks
и scheduler остаются открытыми. Commit/push не выполнялись.

## Актуализация архитектуры после публикации подготовительного этапа

Сверены текущие Python-типы, SQL DDL, API, deployment и новые grant/lease/inventory
механизмы. Архитектура отделяет уже реализованный прототип от Backend и целевых
изменений «Планируется». Исторические испытания не объявлены повторно выполненными.
В этом запуске документации службы и VM не изменялись, runtime не мигрировал.

Проверены локальные ссылки и единые источники диаграмм, соответствие полей ERD
реальным SQLite-таблицам и отсутствие вымышленных SQL FK. Русские подписи Git PNG
сохраняют исходные имена refs, авторов и сообщения коммитов. PNG сгенерированы,
имеют ненулевой размер и декодируются Pillow. Локальная среда не содержит
Mermaid CLI/парсера: автоматический разбор и рендеринг Mermaid не подтверждены.
Поддержка .mmd-встраиваний интерфейсом Obsidian не проверялась; формат сохранён.

Публикация документации выполняется через MCP в существующие
Projects/Linux/Ocean/ocean-zfs/ и Projects/Linux/Ocean/ocean-node-agent/.
Фактическая полнота подтверждается обратным чтением текста и PNG; локальная
точка синхронизации сохраняется только после проверки всего набора публикации.
Новые изменения документации в этом запуске не коммитятся автоматически.

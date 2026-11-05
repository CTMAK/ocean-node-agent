# Lifecycle и сохранение нативного состояния

Сериализатор Service владеет переходами, Registry — durable journal,
Runtime — Docker/process effects, Storage — scoped вызовами существующего Client,
native — только форматом test-v1. Постоянного Storage Backend certificate нет.

## Основной путь

`Preparing → Prepared → Starting → Running → Turning → Running → Quiesced →
Saving → Saved → Cleaning → Finished`.

Подкаталог `<state_root>/<session UUID>/<epoch>/` содержит workspace mount,
config/utilities projection, native, приватный mount.json, turn intent,
snapshot и checkpoint payload. Registry находится отдельно и остаётся после
cleanup, сохраняя epoch и operation outcomes. Prepare intent пишется раньше
mount/create, поэтому interrupted операции видны после restart.

Test-v1 turn не запускает пользовательскую команду. Фиксированный Python script
проверяет RO mounts, fsync/close workspace-файл, дописывает завершённую JSONL
запись и локальную SQLite транзакцию. Входной текст передаётся через stdin.
После завершения exec Node отдельно читает workspace файл через Storage API и
проверяет согласованность JSONL/DB. Неудача любого шага → RecoveryRequired,
stop writers; повтор turn не выполняется вслепую.

Между workspace, JSONL и SQLite **нет общей транзакции**. Частично выполненный
turn нельзя выдавать за сохранённый. Локальный intent помогает оператору сверить
пропущенную запись; он не восстанавливает произвольные потерянные FUSE buffers.

## Quiesce и checkpoint

Quiesce останавливает весь контейнер, затем сверяет Docker state. Container ID
не переиспользуется для следующего turn: после quiesce предусмотрены checkpoint
и finish; для продолжения — нормальный restore в новом контейнере/epoch.

`native.snapshot` проверяет JSONL record boundaries и соответствие DB turns,
SQLite integrity, metadata adapter/native/version. После прекращения writers
SQLite Backup API формирует standalone snapshot, включая committed WAL rows.
Сетевой filesystem не используется для открытой рабочей SQLite; `-wal/-shm`
не копируются как замена согласованному backup.

До upload атомарно/fsync сохраняются generation UUID и base64 files в private
checkpoint.json. Storage вызывается с прежним expected_generation и
consistency=quiesced. При durable ACK совпадающего generation registry становится
Saved. При ошибке — SaveFailed, staging/snapshot/payload сохраняются. Повтор
использует прежний generation ID даже при потерянном ACK.

Finish проверяет durable flag и generation, останавливает/удаляет только свой
контейнер, делает обычный unmount без lazy/force и только затем удаляет epoch
staging. Ошибка cleanup оставляет Cleaning: повтор новым ID продолжит его.
Directory Lock это не освобождает: server revoke ACK обязателен отдельно.

## Restore

Storage возвращает manifest/files. Проверяются session, generation, native ID,
agent/version, consistency, предыдущий epoch, точный набор трёх файлов и SHA-256.
Никакие архивы не распаковываются. Затем проверяются SQLite integrity и JSONL/DB
соответствие; несовместимое состояние остаётся для диагностики без start.

## Аварии

| Событие | Действие | Что сохраняется |
|---|---|---|
| Контейнер/FUSE потерян | RecoveryRequired; stop admission/writers | Native, intent, registry, доступные FUSE ресурсы |
| Expiry/revoke/Storage error | RecoveryRequired; server fence независимо | Staging, без утверждения полного workspace flush |
| Ошибка checkpoint | SaveFailed; разрешён retry immutable payload | Последняя локальная копия и generation |
| Restart службы | Stop собственных labelled containers; reauth required | Старые staging; grants не возобновляются |
| Pending operation после crash | OutcomeUnknown; не replay | Fingerprint, registry/session state |
| Неизвестный собственный container | Stop, без remove; readiness закрыта | Container и labels для оператора |

FUSE v0.1 хранит dirty bytes в памяти. При падении процесса они могут быть
утрачены; сохранение staging не решает этого. Node не расширяет транспорт и не
подтверждает cleanup/checkpoint после неопределённого turn. Для произвольных
harness надёжный durable dirty spool и reconciliation — **Планируется**. Этот риск
блокирует production использование, а не скрывается за успешными unit tests.

## Lease update и сверка после restart

session.lease_update допускается в Prepared/Running/Quiesced, пока прежний local
lease ещё жив. Storage.lease читает grant.lease с Node CN/token; новый deadline
ограничен остатком Storage и временем начала запроса. После сети и durable local
save проверяется прежний monotonic deadline. Ошибка ответа после начала update
приводит к RecoveryRequired с остановкой writers; staging сохраняется.

Registry.begin фиксирует Pending до исполнения; Registry.done сохраняет ответ
после обновления session. Crash между ними даёт OutcomeUnknown. После restart
исторический Done ACK остаётся историей и не возобновляет доступ. GET /v1/inventory
помогает сравнить собственные записи, но не подтверждает освобождение locks.
Поля, partial failures и безопасные retries — [контракт](../backend-preparation.md).

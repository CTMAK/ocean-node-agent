# Архитектура Ocean Node Agent v0.1

Реализован локальный executor для test-v1; служба установлена на worker VM,
полный test-v1 lifecycle и отдельные реальные отказные испытания подтверждены;
границы новых и исторических проверок разделены в отчёте. Ocean Backend **планируется**, его временно заменяет admin
runner. Storage authority остаётся в отдельном Ocean ZFS v0.1; добавленные
grant.create/result и lease RPC описаны в [контракте подготовки Backend](backend-preparation.md).

## 1. Обзор системы

Node API проверяет отдельную service identity, а Storage — собственную Node
identity и scoped grant. Docker container получает только разрешённый workspace,
pinned projection, локальный native staging и лимитированный tmp.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/overview.mmd]]

[Исходник Mermaid](diagrams/overview.mmd)

## 2. Диаграмма последовательности

Directory Lock/server fencing принадлежат Backend/Storage. Локальный stop ACK
и durable checkpoint ACK — отдельные барьеры, cleanup не заменяет revoke.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/sequence.mmd]]

[Исходник Mermaid](diagrams/sequence.mmd)

## 3. Диаграмма классов

Service агрегирует внедрённые Registry/Storage/Runtime; они живут столько же,
сколько служба. Конкретный внешний Storage Client создаётся на scoped вызовы.
Нативный state реализован функциями, не фиктивным универсальным harness классом.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/classes.mmd]]

[Исходник Mermaid](diagrams/classes.mmd)

## 4. Диаграмма сущностей и связей

Реальная локальная SQLite registry содержит sessions и operations. В sessions
поля session/epoch/grant/state сериализованы в record JSON. operations.session —
корреляционная ссылка без SQL FK: журнал записывается до создания session и
может содержать отклонённые запросы. Manifest/native state — отдельные файлы.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/erd.mmd]]

[Исходник Mermaid](diagrams/erd.mmd)

## Решения и границы

Ниже описан основной Docker runtime; отличия отдельного Podman trial — в конце.

- Сохранён `POST /v1/rpc` стиль Storage, отдельно версионирован Node envelope.
  Новый файловый транспорт и полноценный Backend не создавались.
- Один административно pinned образ и fixed test-v1 command. Сеть контейнера
  none, CPU 1, RAM/swap 256 MiB, PID 64, tmpfs 64 MiB noexec/nosuid/nodev,
  capabilities ALL dropped, no-new-privileges, rootfs RO, Docker socket отсутствует.
- Контейнер работает UID 0 без capabilities, чтобы читать root-owned FUSE и
  staging. Для основного Docker userns/rootless/microVM пока не включены.
  Отдельный rootless Podman trial проверен 05.11.2026, без миграции Docker.
- Workspace — bind существующего scoped FUSE. `.agents` недоступен через него;
  projection из `grant.config` распределяется между config и utilities RO mounts.
- FUSE находится в host mount namespace: Docker daemon должен видеть mount.
  Bind propagation rprivate ограничивает распространение mounts контейнера.
  Private host mount namespace в этой реализации отсутствует. Root worker
  потенциально видит выданные данные и credentials; контейнерная изоляция не
  защищает эти данные от root worker. Storage самостоятельно ограничивает scope.
- Native SQLite живёт локально; checkpoint после quiesce использует Backup API.
  Restore проверяет manifests, hashes, compatibility и JSONL/DB consistency.
- Ошибки сохраняют native/intent, запрещают clean success. Полного durable dirty
  cache recovery FUSE нет: это явное препятствие production и real harness.

Административный клиент доверенный: он утверждает session/grant/epoch binding
при первоначальном prepare. Для lease_update Node уже проверяет session/grant/epoch
и остаток TTL непосредственно через scoped grant.lease на Storage.
Реальные адаптеры Codex/Claude/DeepSeek, хранилище credentials и UI locks
**планируются**.

## Подготовительные возможности Backend

- grant.create/result на Storage решают потерянный ответ выдачи token;
  Backend остаётся **Планируется** и обязан хранить собственные intents/locks.
- session.lease_update проверяет прежний deadline до и после scoped grant.lease.
  Controller не назначает срок доступа сам; restart требует recovery.
- GET /v1/inventory требует Backend CN и возвращает только свои records,
  capabilities и административную capacity. Снимок не освобождает locks.
- Registry fingerprint исключает только диагностический trace_id. Исторический
  Done ACK не является повторной авторизацией после restart.
- diagnostics.py выдаёт безопасные JSON записи; monitor/watchdog события ограничены.

Эти возможности проверены на основном Docker 9443; установленный Podman trial
9444 в этом этапе не обновлялся. Это два экземпляра одного worker, без fallback.
Подробности и ошибки: [подготовительный контракт](backend-preparation.md).

## Эксплуатация и сопровождение

См. [lifecycle/recovery](mechanisms/lifecycle.md), [эксплуатацию](operations.md),
[Контракт Backend](backend-contract.md) и [отчёт проверок](test-report.md).
Исходники Mermaid — единые редактируемые источники. Рендеринг Mermaid и отображение
.mmd embeds в Obsidian в этой сессии не проверены; текстовое чтение этого не
доказывает. Переход к inline Mermaid blocks автоматически не выполняется.


## Отдельный rootless trial

[PodmanRuntime](podman-trial.md) использует тот же Service/API/Registry в отдельной
службе на 9444. Контейнеры запускаются от ocean-runtime, root контроллера и FUSE
сохранён. Registry экземпляров разделены; default server.py по-прежнему Docker.
Модель ER одинаковая, но физически это разные локальные базы.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/podman-trial.mmd]]

[Исходник Mermaid](diagrams/podman-trial.mmd). Это реализованный и проверенный
trial; миграция основного Docker runtime **планируется**.

# Архитектура Ocean Node Agent v0.1

Состояние на 15.11.2026: test-v1, PTY terminal-v1 и native chat-v1 установлены
на worker .92:9443; Backend с PostgreSQL работает отдельно на .93.
Полный test-v1 lifecycle и отдельные реальные отказные испытания подтверждены;
новые CLI/чат/resume сценарии описаны с отдельными границами в отчёте.
Storage authority остаётся в отдельном Ocean ZFS v0.1; добавленные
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
Для chat-v1 существует отдельная
spool SQLite: на диаграмме SPOOL_EVENTS/COMMANDS/METADATA соответствуют
физическим events/commands/metadata; SQL FK между registry и spool нет.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/erd.mmd]]

[Исходник Mermaid](diagrams/erd.mmd)

## Решения и границы

Ниже описан основной Docker runtime; отличия отдельного Podman trial — в конце.

- Сохранён `POST /v1/rpc` стиль Storage, отдельно версионирован Node envelope.
  Новый файловый транспорт не создавался; Backend находится в отдельном репозитории.
- Для test-v1 используется один административно pinned образ и fixed command;
  его сеть none, CPU 1, RAM/swap 256 MiB, PID 64, tmpfs 64 MiB noexec/nosuid/nodev,
  capabilities ALL dropped, no-new-privileges, rootfs RO, Docker socket отсутствует.
- Test-v1 контейнер работает UID 0 без capabilities, чтобы читать root-owned FUSE и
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
  cache recovery FUSE нет: это ограничение production, включая уже работающие real CLI.

Административный клиент доверенный: он утверждает session/grant/epoch binding
при первоначальном prepare. Для lease_update Node уже проверяет session/grant/epoch
и остаток TTL непосредственно через scoped grant.lease на Storage.
Реальные Codex/Claude Code/OpenCode уже подключены: [чат](chat-sessions.md),
[терминал](terminal-sessions.md). Они работают UID 1000 с bridge-сетью,
RO rootfs, cap-drop ALL, no-new-privileges, CPU 1, PID 256; память 1 GiB у чата
и 2 GiB у терминала. Native HOME и allowlist credential cache разделены по owner.
Внутренняя CLI sandbox выключена; [LXCFS/OCI/seccomp](resource-view.md) скрывают
ресурсную статистику хоста в пределах описанных ограничений. Stopped chat-v1
имеет [same-node native resume](native-resume.md), это не live/crash migration.
DeepSeek как отдельный CLI adapter не реализован.

## Подготовительные возможности Backend

- grant.create/result на Storage решают потерянный ответ выдачи token;
  Backend хранит собственные intents/locks в PostgreSQL, независимо от Node.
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
Основные таблицы registry одинаковые, физически это разные локальные базы.
Новые CLI/chat/resource-view сценарии проверены на основном Docker runtime.

![[Projects/Linux/Ocean/ocean-node-agent/docs/diagrams/podman-trial.mmd]]

[Исходник Mermaid](diagrams/podman-trial.mmd). Это реализованный и проверенный
trial; миграция основного Docker runtime **планируется**.

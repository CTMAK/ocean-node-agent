# Ocean — взаимодействие Backend, Storage и Node Agent

Каноническая заметка: `Projects/Linux/Ocean/Ocean_Storage_Node_Backend_Integration.md`.
Локальный источник: `docs/ocean-integration.md`; ссылки ниже рассчитаны на общую
папку Ocean в vault, а не на локальную папку docs.

Дата сверки: 05.11.2026. Документ объединяет фактический контракт прототипов и
целевую схему управления Ocean. **Backend и его БД ещё не реализованы**; все
предлагаемые ниже Backend endpoints, реестр серверов и scheduler помечены
**Планируется**. Реализованные RPC сверены с кодом Ocean ZFS и Ocean Node Agent.

## 1. Участники и фактический стенд

| Участник | Ответственность | Статус |
|---|---|---|
| Ocean Backend | Пользователи, права, каталог проектов/сессий, блокировки, реестр серверов, размещение и orchestration | Планируется |
| Ocean ZFS | Постоянные файлы, datasets, квоты, grants, writer phases, durable checkpoints и fencing | Реализован лабораторный v0.1 на .90 |
| Ocean Node Agent | Локальные mounts, контейнеры, остановка writers, native staging, checkpoint/restore и reconciliation | Реализован на .92 |
| Rootless Podman | Исполнение контейнера с UID 0 внутри и непривилегированным UID на worker | Выбран целевым движком; отдельный trial проверен, основной runtime ещё не мигрировал |
| Административный runner | Отправляет команды вместо отсутствующего Backend | Реализован; запускается на доверенной Storage/admin машине |
| Настоящие Codex/Claude/DeepSeek | Выполнение задач модели и сохранение их собственных native formats | Планируется; проверен только детерминированный test-v1 |

Адреса стенда, подтверждённые при испытаниях:

| Сервис | Адрес | Identity/особенность |
|---|---|---|
| Storage RPC | `https://192.168.1.90:8443/v1/rpc` | Backend CN ocean-backend; Node Storage CN ocean-node-test |
| Основной Node API | `https://192.168.1.92:9443` | Пока Docker, node_id=ocean-node-test |
| Отдельный rootless trial | `https://192.168.1.92:9444` | Podman; отдельная registry; прежний node_id и Node Storage CN |

Обе VM находятся на одном физическом компьютере. Это не независимые площадки.
IP — адрес доступа, а не доказательство identity. Проверяются TLS-сертификаты,
имя/IP сервера по сертификату и права сервисной роли.

![[Projects/Linux/Ocean/diagrams/ocean-integration.mmd]]

[Редактируемый источник схемы](diagrams/ocean-integration.mmd).

## 2. Как проходит работа с файлами

Управление и передача данных разделены:

```text
Управление, Планируется:
Пользователь → Backend → Storage grant/phase/revoke
                      → Node prepare/start/turn/quiesce/checkpoint/finish

Файлы агента, реализовано:
Контейнер /workspace → FUSE на worker → scoped HTTPS RPC → Storage → ZFS

Файлы браузера, будущий интерфейс Планируется:
Браузер → File API Backend → административный file.* RPC Storage
```

Backend не обязан передавать через себя каждый байт агентской записи. Он выдаёт
доступ и управляет барьерами. Сам FUSE работает **вне контейнера**, сейчас от root
на worker. Node запускает существующий клиент из ocean_zfs, нового транспорта нет.

Контейнер получает только выбранную папку и её потомков как `/workspace` RW,
отдельно `/agent-config` RO, `/utilities` RO, локальный `/agent-state` RW и
ограниченный `/tmp`. RW mount не означает безусловное право писать: Storage
проверяет writer phase при запросах и может вернуть Read-only file system.

Фактическая структура на Storage:

```text
ZFS dataset:
oceanpool/ocean/users/<owner-id>/projects/<project-id>
oceanpool/ocean/users/<owner-id>/session-state/<project-id>

Linux mountpoints:
/srv/ocean/projects/<project-id>/
    .agents/{codex,claude,deepseek,shared,utilities}/
    Backend/...
    Frontend/...
    docs/...
/srv/ocean/session-state/<project-id>/
    <session-uuid>/generations/<generation-uuid>/
        manifest.json
        native-state/...
```

В `/srv/ocean/projects` нет промежуточной папки пользователя. Владелец записан
в Storage metadata и имени dataset. `Backend/Frontend/docs` — начальные папки,
дальнейшее дерево создаёт пользователь. Project ID — стабильный идентификатор,
а не display name. Linux mountpoint не передаётся браузеру или в Node API.

## 3. Три metadata БД и нативное состояние

### 3.1. БД будущего Backend — Планируется

Источник бизнес-истины: пользователи и права, проекты, связь проекта со Storage,
каталог сессий, назначенный worker, Directory/Editor Locks, операции размещения.
Конкретная СУБД и окончательная схема ещё не выбраны.

Минимальные логические записи, **Планируется**, а не существующие таблицы:

| Запись | Основные поля и смысл |
|---|---|
| storage_servers | storage_id, base_url, server CA/credential refs, статус, административная ёмкость |
| worker_nodes | worker_id, node_id, активный API endpoint, engine/harness capabilities, совместимые storage_ids, capacity/health |
| projects | project_id, owner_id, storage_id, подтверждённый binding/ref, статус |
| sessions | session_id, project_id, directory_ref, worker_id, grant_id, epoch, native ID/version, последнее durable generation, статус |
| locks | project/directory scope, session owner, Directory Lock lifetime и Editor phase |
| operations | operation_id, устойчивый intent, этап, ожидаемый результат, ссылки на подтверждённые ACK |
| reservations | worker/session, зарезервированные CPU/RAM/PID/диск и состояние назначения |

Пароли, private keys и grant tokens не должны становиться обычными полями
публичного каталога или попадать в журналы. Для credentials нужны защищённые
ссылки/хранилище; окончательная реализация **планируется**. Полная native история
не заменяется таблицей messages Backend. Индекс событий UI возможен отдельно.

### 3.2. Постоянная metadata Storage — реализовано

Локальная SQLite на Storage VM: `/var/lib/ocean-zfs/metadata.sqlite3`, WAL и
synchronous FULL, одна authority на БД. Переживает restart; прежние grants после
restart Storage не возобновляются автоматически, а отзываются.

Фактические таблицы:

| Таблица | Реальные столбцы | Ответственность |
|---|---|---|
| projects | id, owner, status, binding, policy | Связь проекта с datasets и политикой |
| sessions | id, project, directory, native_id, agent, version, epoch, generation | Scope, поколение writer и ссылка на committed native state |
| grants | id, session, node, token_hash, expires, active, phase | Storage-side enforcement разрешений |
| generations | id, session, manifest | Опубликованные checkpoint generations |
| snapshots | id, project, refs | Учёт ZFS snapshots |

Сейчас owner/project/session сведения частично закрывают отсутствие Backend.
Это **не временная база в RAM** и не готовая полная Backend database.
После появления Backend бизнес-владение будет переноситься согласованной
миграцией (**Планируется**), а технические bindings, generations и fencing
останутся у Storage. Удалять SQLite Storage целиком нельзя.

### 3.3. Локальная registry Node — реализовано

Основной экземпляр: `/var/lib/ocean-node-agent/registry.db`.
Trial: `/var/lib/ocean-node-agent-podman-trial/registry.db`.
Это разные SQLite с WAL/FULL и локальным межпроцессным lock.

| Таблица | Реальные поля | Ответственность |
|---|---|---|
| sessions | id, record JSON | Session/grant/epoch, локальное состояние, expiry, generation, durable и writers_stopped |
| operations | id, fingerprint, session, state, response | Pending/Done и сохранённый результат для безопасного retry |

Registry не заменяет Backend DB. Она нужна, чтобы после падения Node знать о
своих ресурсах, сохранить staging и не повторить неизвестную mutation вслепую.

### 3.4. Native SQLite/JSONL harness — отдельные данные

Рабочая SQLite harness находится на локальном диске worker в native staging,
а не открывается через FUSE/ZFS по сети. Это четвёртый вид данных, не control DB
Backend/Storage/Node. Формат зависит от harness; test-v1 использует
adapter.json, history.jsonl, state.db. Перед checkpoint writers останавливаются,
SQLite сохраняется Backup API, JSONL проверяется на завершённые записи.

После durable Storage ACK Node может удалить локальную рабочую копию. При
SaveFailed/RecoveryRequired она сохраняется. Сохранение native не восстанавливает
автоматически потерянные неподтверждённые buffers FUSE.

## 4. Grant, epoch и две блокировки

`grant.create` вызывается только административной Backend identity на Storage.
Node не получает постоянный Backend Storage certificate.

Grant связан с project/directory, session UUID, Node certificate CN, epoch,
сроком и writer phase. Storage возвращает grant_id/token/epoch/expires_at/generation;
в БД token хранится как hash. Token передаётся только доверенному Node по mTLS,
в scoped RPC идёт как Bearer token. Контейнер его не получает.

Epoch назначает Storage: первый запуск 1, следующий grant той же сессии — +1.
Node сверяет session_id/grant_id/epoch во входящих командах. Storage в scoped RPC
получает grant_id/token, сам загружает epoch из БД и проверяет активность, TTL,
Node CN и pinned root. **Число epoch само по себе не останавливает старый writer:**
нужны Storage revoke/fencing и подтверждения остановки процессов.

| Механизм | Что защищает | Статус |
|---|---|---|
| Directory Lock | Пересекающиеся каталоги от разных активных агентских сессий на весь lifetime | Storage grant conflict реализован; бизнес-lock Backend Планируется |
| Editor Lock | Передачу права записи браузер ↔ агент на границе turn | Storage phase enforcement реализован; полный UI/barrier протокол Планируется |
| browser phase | Node читает, но не пишет workspace | Реализовано |
| agent phase | Node пишет; конфликтующие browser mutations ограничены | Реализовано |

Перезапуск Node не позволяет слепо оживить старый контейнер. Node находит свои
labelled ресурсы, останавливает writers и требует recovery/повторной авторизации.
Heartbeat служит наблюдению за доступностью, а не освобождению lock.

## 5. Как Backend знает адреса серверов — Планируется

Поддерживается предложенная схема: **все Storage и workers регистрируются в
Backend**, который ведёт каталог и распределяет новые назначения. Реализации
этого реестра сейчас нет; runner берёт адреса из приватных конфигураций.

### 5.1. Начать с административной регистрации

Для MVP достаточно административно заданных записей в конфигурации/БД Backend.
Пример логической конфигурации, **Планируется**, без секретов:

```yaml
storage_servers:
  - storage_id: storage-lab-01
    base_url: https://192.168.1.90:8443
    credential_ref: storage-controller-lab
worker_nodes:
  - worker_id: worker-lab-01
    node_id: ocean-node-test
    primary_api: https://192.168.1.92:9443
    candidate_api: https://192.168.1.92:9444
    current_engine: docker
    desired_engine: podman-rootless
    storage_ids: [storage-lab-01]
    credential_ref: node-controller-lab
```

storage_id/worker_id и названия полей примера — предлагаемая Backend модель,
не существующий Storage/Node API. node_id=ocean-node-test — текущий идентификатор
контракта Node. Реальные Client конфиги содержат **base URL без `/v1/rpc`**:
клиент сам добавляет endpoint. Нельзя дописывать `/v1/rpc` дважды.

Регистрация должна связывать адрес с одобренной identity и CA. Сервер не может
произвольно объявить себя доверенным, передав свой IP. Auto-enrollment, heartbeat,
DNS names и API регистрации **планируются**; bootstrap выполняет администратор.
При смене адреса обновляется endpoint и проверяется соответствие TLS certificate.
Frontend не передаёт произвольные URL, credential paths или host mounts.

Сейчас 9443 и 9444 — **два экземпляра на одном worker**, с одной Node Storage
identity и разными registries. Их нельзя учитывать как два независимых сервера
или направлять один grant в оба. Глобального singleton между ними нет.
Целевой движок выбран rootless Podman, но основной endpoint ещё не мигрировал.
Для production нужен один активный экземпляр либо отдельные identities и
согласованное fencing; автоматического fallback между 9443/9444 быть не должно.

### 5.2. Как находить проект

При создании проекта Backend выбирает Storage, вызывает project.create и после
ACK сохраняет `project_id → storage_id → подтверждённый binding`. Затем получает
адрес из реестра по storage_id. При запуске сессии не требуется опрашивать все
Storage или искать каталог по SSH.

Распределение проектов между Storage выполняется при создании. Перенос уже
существующего проекта на другой Storage — отдельная согласованная операция
переноса данных и смены binding (**Планируется**), а не повторный случайный
выбор Storage при очередном запуске контейнера.

Периодическая сверка **планируется**: project.list/get помогают сравнивать каталог
Backend с фактическим Storage. Найденный незнакомый проект нельзя автоматически
приписать первому пользователю или удалить. Восстановление потерянной Backend DB
требует отдельной процедуры сверки и восстановления прав/metadata.

### 5.3. Распределение нагрузки

Здесь scheduler означает модуль размещения Backend. Это не отдельный Ocean
Scheduler для расписаний пользовательских задач: тот по общему контексту отложен.

Размещение новых сессий, **Планируется**:

1. По project.storage_id найти Storage.
2. Оставить одобренные workers с подходящими identity, harness/image policy,
   доступом к этому Storage и состоянием ready.
3. Учитывать свободные CPU/RAM/PID/локальный диск и уже зарезервированные ресурсы.
4. Атомарно зарезервировать worker/session в Backend, затем выдать grant именно
   выбранному Node и отправить prepare/start.
5. При отказе разрешить неопределённый исход и fencing, затем корректировать
   резервирование. Не выдавать одновременно новое назначение тому же session.

Равномерность означает распределение по доступной ёмкости: десять лёгких и один
тяжёлый контейнер несопоставимы по простому счётчику. Формула весов, admission
limits и scheduler ещё не выбраны. Рекомендация для начала — сравнивать доли
зарезервированных CPU/RAM относительно capacity, учитывать лимит staging disk.

Node сейчас даёт status **известной сессии** и локальный ready. Общего inventory,
capacity API, heartbeat отправителя и агрегатного admission API пока нет.
Предлагаемые дополнения Node, **Планируется**: GET /v1/capabilities (engine/harness
и совместимые Storage), GET /v1/resources (capacity/usage/staging disk),
GET /v1/sessions (собственный inventory). Их имена и формат ещё не реализованы.
Backend получает эти сведения через сервисный API, без Docker/Podman socket.

### 5.4. Текущая совместимость Storage ↔ worker

У Node сегодня один фиксированный `config.storage` URL и набор сертификатов.
Prepare не принимает storage_id/URL. Поэтому реестр Backend должен выбирать
только совместимую пару worker/Storage. Произвольное размещение одного worker
между несколькими Storage потребует versioned изменения Node API и
административной allowlist bindings — **Планируется**, не готовая возможность.

Активные сессии не мигрируют ради выравнивания нагрузки. Перенос, **Планируется**,
допустим после остановки writers, durable checkpoint и server fencing. При
потере worker локальный хвост native state может быть недоступен: автоматическое
продолжение с последнего checkpoint не должно скрывать эту потерю.

## 6. Какие запросы Backend отправляет в Storage — реализованный контракт

Транспорт: `POST <storage base_url>/v1/rpc`, TLS 1.3 + Backend certificate.

```json
{"operation":"grant.phase","data":{"grant_id":"<grant-id>","phase":"agent"}}
```

Ответ result либо error.code/message. Body до 24 MiB, файл/checkpoint до 16 MiB.
Таблица ниже описывает существующие операции, не новые REST endpoints.

| operation | Основные data | Зачем Backend вызывает |
|---|---|---|
| live | {} | Проверка процесса; разрешён доверенному mTLS client |
| ready | {} | Storage readiness; административная операция |
| project.list | {} | Сверка каталога, не поиск проекта при каждом turn |
| project.get | project_id | Получить текущий status/binding |
| project.create | project_id, owner_id, quotas: live/total/state в байтах | Создать datasets и получить binding |
| file.list/read/stat | project_id, path | Реализовать File API Backend |
| file.write | project_id, path, content base64, expected_revision | CAS запись: null для нового файла, иначе SHA-256 текущего содержимого |
| file.mkdir/remove/rename/chmod/utimens | project_id, path и поля конкретной операции | Разрешённые файловые изменения с проверкой phase/topology/revision |
| grant.create | project_id, directory, session_id, node_cn; для новой session native_session_id, agent_type, harness_version; optional config_paths, ttl_seconds | Directory scope и доступ выбранному Node |
| grant.phase | grant_id, phase=browser/agent | Передать право записи после соответствующего barrier |
| grant.renew | grant_id, ttl_seconds | Продлить Storage TTL; одного этого вызова для продления Node недостаточно |
| grant.revoke | grant_id | Получить fenced=true от Storage |
| project.delete/undelete/purge | project_id; для purge confirmation=project_id | Отдельный административный lifecycle проекта |
| snapshot.create/clone/delete | project_id, snapshot_id и поля операции | Снимки и recovery clone, не обычный checkpoint harness |
| backup.prepare | backup_id | Административный backup при отсутствии active grants |

`config_paths` — explicit allowlist файлов .agents, не разрешение на всё дерево.
По умолчанию TTL=300 секунд, допустим 1..3600. Для текущего test-v1 новая session
создаётся с agent_type=ocean-test, harness_version=test-v1.

**Backend не выполняет вместо Node** workspace.*, grant.config и checkpoint.*:
это scoped Node операции с Node certificate и token. Node отправляет
checkpoint.commit с grant_id, generation_id, expected_generation,
consistency=quiesced и files; checkpoint.restore проверяет/возвращает поколение.
Storage проверяет bytes/hashes и публикацию, но не может самостоятельно доказать,
что Node действительно остановил всех writers.

## 7. Какие запросы Backend отправляет Node — реализованный контракт

Транспорт: `POST <node base_url>/v1/rpc`, mTLS; CN вызывающего сервиса должен
совпасть с backend_cn, сейчас ocean-node-controller. Storage Backend certificate
и Node API controller certificate — разные роли и комплекты credentials.
`GET /v1/live` и `GET /v1/ready` также требуют Node API mTLS identity.

В каждом mutation/read request обязательны все поля:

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

Host paths, engine/image, Docker/Podman flags и произвольные shell-команды из
этого интерфейса не принимаются. Ответ result либо error.code.

| operation | Точное data | Когда допустимо |
|---|---|---|
| session.prepare | grant, restore, native_session_id | Новая либо Finished local session; новый epoch при повторном запуске |
| session.start | {} | Только Prepared |
| session.status | {} | Совпадают session/grant/epoch; возвращается текущая запись |
| session.turn | text | Только Running, сейчас fixed test-v1, текст 1..4096 UTF-8 байт |
| session.quiesce | {} | Running/Prepared/Quiesced; остановить весь контейнер и проверить writers |
| session.checkpoint | {} | Quiesced/SaveFailed; вернуть Saved, generation, durable=true после ACK |
| session.finish | generation | Saved/Cleaning и подтверждённый durable generation; удалить свои runtime resources |

В prepare.grant ровно поля ответа Storage: grant_id/token/epoch/expires_at/generation.
restore=true тогда и только тогда, когда generation не null. Native ID должен
совпадать с созданным на Storage; при restore проверяется manifest/version/hash.

**Текущая граница:** quiesce останавливает контейнер. После этого start/turn не
возобновляют его: start требует Prepared, turn — Running. Поддерживаемый
проверенный путь — quiesce → checkpoint → finish → revoke → новый grant/epoch →
prepare restore → новый контейнер. Многократные fixed turns до quiesce возможны,
но полноценный UI цикл browser/agent с возобновлением того же контейнера ещё
**планируется**. Backend не должен выдумывать session.resume_writers как уже
существующую команду.

## 8. Endpoints самого Backend для Frontend — Планируется

Ниже предлагаемые имена; Backend пока отсутствует. Это не endpoints уже
установленных Storage/Node. Пользовательские права проверяет Backend до RPC.

| Endpoint, Планируется | Смысл и внутренние команды |
|---|---|
| POST /api/v1/projects | Выбрать Storage, записать intent, project.create, сохранить binding после ACK |
| GET /api/v1/projects/{project_id} | Авторизованный каталог/статус Backend и storage binding |
| GET /api/v1/projects/{project_id}/files?path=... | Проверка доступа, затем Storage file.list |
| GET /api/v1/projects/{project_id}/files/content?path=... | Storage file.read |
| GET /api/v1/projects/{project_id}/files/stat?path=... | Storage file.stat |
| PUT /api/v1/projects/{project_id}/files/content?path=... | Проверка Editor phase и revision; Storage file.write |
| POST /api/v1/projects/{project_id}/sessions | Проверить directory lock, зарезервировать worker, grant.create, Node prepare/start |
| POST /api/v1/sessions/{session_id}/turns | Save barrier, grant.phase=agent, Node turn; обработка structured events Планируется |
| POST /api/v1/sessions/{session_id}/stop | Node quiesce; lock не освобождать только из-за stop |
| POST /api/v1/sessions/{session_id}/save | Quiesce, checkpoint, finish, revoke; Saved только после нужных ACK |
| POST /api/v1/sessions/{session_id}/resume | Проверка прав/locks, новый grant/epoch, prepare restore, start |
| GET /api/v1/sessions/{session_id} | Каталог Backend и подтверждённый Node status, без tokens/private paths |
| GET /api/v1/operations/{operation_id} | Длительная операция Backend и последний достоверный этап |

Предлагается возвращать operation_id для длительных операций и не блокировать
весь UI до завершения RPC. Асинхронный 202/operation polling — **Планируется**,
не установленный сейчас протокол. Окончательные имена File API нужно согласовать
при реализации Backend; предлагаемые маршруты различают list/read/stat явно.

Административные endpoints, **Планируется**:

- POST /internal/v1/storage-servers — одобренная регистрация Storage;
- POST /internal/v1/worker-nodes — одобренная регистрация worker;
- PATCH /internal/v1/worker-nodes/{worker_id} — drain, capacity и выбранный endpoint;
- POST /internal/v1/worker-nodes/{worker_id}/heartbeat — будущая телеметрия после
  enrollment, без самостоятельного присвоения identity и прав. Для исходящих
  Node→Backend обращений нужна собственная одобренная сервисная identity,
  а не передача Node приватного controller certificate Backend.

Первый вариант может использовать только административную конфигурацию вместо
этих API. Автоматического сканирования сети, SSH к worker и прямого управления
Podman из Backend не предполагается.

## 9. Порядок операций новой и восстановленной сессии

![[Projects/Linux/Ocean/diagrams/ocean-integration-sequence.mmd]]

[Редактируемый источник последовательности](diagrams/ocean-integration-sequence.mmd).
Backend-участник на схеме **Планируется**; runner уже выполнил соответствующие
Storage/Node RPC на настоящем стенде.

1. Backend авторизует пользователя, определяет project/storage binding и scope.
2. Атомарно резервирует Directory Lock/session/worker в своей БД (**Планируется**).
3. Storage grant.create проверяет независимый конфликт, выдаёт новый epoch/token.
4. Backend фиксирует полученный grant и передаёт его выбранному Node prepare.
5. Node получает pinned configuration и checkpoint.restore, проверяет данные,
   готовит локальный native и FUSE; start создаёт один временный контейнер.
6. Для turn будущий Backend закрывает ввод редактора, завершает pending saves
   через Storage CAS и только после ACK переводит grant в agent phase.
7. Node turn подтверждает fixed workspace write через fsync и отдельный read-back.
   Само событие модели «ответ закончен» не является остановкой всех writers.
8. Node quiesce останавливает весь контейнер. После подтверждения возможно
   grant.phase=browser и reload/revision barrier; дальнейший same-container
   interactive resume пока не реализован, см. раздел 7.
9. Node checkpoint формирует согласованный snapshot и CAS immutable generation.
10. После durable ACK Backend вызывает finish. Только после cleanup ACK и
    Storage revoke ACK освобождает lifetime lock и подтверждает нормальный Saved.
11. Продолжение: новый grant/epoch, новый контейнер и restore того же session UUID.

Если любой шаг checkpoint/cleanup/revoke не подтверждён, Backend показывает
состояние конкретного этапа и сохраняет lock/recovery intent. SaveFailed нельзя
превратить в Saved на основании того, что Docker-контейнер уже не работает.

## 10. Повторы, отказы и неизвестный исход

| Ситуация | Правильная реакция Backend |
|---|---|
| Timeout Node mutation | Повторить тот же operation_id и payload, затем запросить актуальный status |
| OperationConflict | Ошибка повторного использования ID; не менять payload под прежним ID |
| OutcomeUnknown после crash | Сверка состояния и recovery; не повторять turn новым ID вслепую |
| SaveFailed | Сохранить staging; новый checkpoint operation ID использует прежний immutable generation/files |
| Нет heartbeat/Node недоступен | Отметить недоступность, закрыть новые назначения; не освобождать Directory Lock автоматически |
| Grant expired/revoked | Остановить admission, сохранить локальный state; не считать неподтверждённые данные сохранёнными |
| Storage restart | Старые grants отозваны; требуется согласованная reauthorization/recovery |
| Worker потерян | Сначала fence старого writer, затем оценить доступность native/последнего checkpoint; не скрывать потерю хвоста |

Node journal хранит fingerprint полного envelope и Pending/Done. Идентичный
повтор возвращает **исторический ответ** операции: актуальность текущей сессии
проверяется status. status не журналируется как mutation.

У Storage нет общего operation_id journal для всех RPC. project.create имеет
свою идемпотентность по ID/параметрам; checkpoint.commit — generation/CAS.
**grant.create нельзя автоматически повторять как идемпотентную команду:** при
потерянном ответе первый grant мог быть выдан, а token не получен клиентом.
Сейчас нет полноценного административного operation-status/grant lookup API
для такого исхода. Backend должен удержать reservation/lock и перейти в recovery;
добавление lookup/idempotency — **Планируется**, а не причина перезапускать весь
Storage и отзывать чужие grants.

grant.renew на Storage обновляет Storage TTL. **Node об этом не узнает:** его
локальный monotonic deadline задаётся в prepare, lease-update API нет. Поэтому
бесконечная сессия через один grant.renew сейчас не поддерживается. До добавления
согласованного lease update (**Планируется**) нужны ограниченные сессии и
нормальный save/finish/revoke/regrant до исходного срока. Heartbeat не равен renew.

## 11. Что ещё требуется до полноценного Backend

1. **Планируется:** Backend DB, права, locks, устойчивые operation intents,
   реестр серверов и атомарные worker reservations.
2. **Планируется:** авторизованный inventory/capacity/heartbeat Node API вместо
   предположения о нагрузке по одному ready или прямого чтения Docker.
3. **Планируется:** операция согласованного lease renewal Node+Storage и lookup
   неизвестных grant.create исходов/Storage operation IDs.
4. **Планируется:** настоящий harness adapter с проверенным writer barrier и
   supported resume после quiesce либо явными короткими execution epochs.
5. **Планируется:** перевод основного runtime на rootless Podman, одна активная
   authority/отдельные identities для runtime и надёжная процедура recovery-import.
6. **Планируется:** многосерверная Storage routing policy в Node, если одного
   configured Storage на worker станет недостаточно.
7. **Планируется:** безопасные structured logs и аудит без secrets/file contents.

Установленные ограничения не скрываются будущей архитектурой: FUSE whole-file
buffers, 16 MiB/file/checkpoint, POSIX subset без links, неполный dirty-cache
recovery; worker root доверенный; rootless runtime user общий для trial-сессий;
микроVM/production HA/независимый backup и реальные LLM harness не проверены.
APT с постоянным набором инструментов проекта отдельно обсуждён, но не реализован.

## 12. Источники и границы проверки

- [Общий контекст Ocean](Ocean_Architecture_Context.md).
- [Адреса и история стенда](Ocean_Infrastructure.md).
- [Реализованный Storage контракт](ocean-zfs/docs/implementation.md).
- [План разделения Storage/Backend metadata](ocean-zfs/docs/backend-refactoring-plan.md).
- [Node API](ocean-node-agent/docs/backend-contract.md).
- [Node lifecycle](ocean-node-agent/docs/mechanisms/lifecycle.md).
- [Rootless Podman trial](ocean-node-agent/docs/podman-trial.md).
- [Фактические проверки Node](ocean-node-agent/docs/test-report.md).

Контракты сверены с ocean_zfs/service.py и ocean_node_agent/validation.py,
service.py, registry.py, storage.py, server.py. Внешние API и БД Backend здесь
проектируются, а не объявляются установленными. Классы Node описаны в его
собственной [архитектуре](ocean-node-agent/docs/architecture.md); фиктивных классов
ещё не написанного Backend в документ не добавлено. Таблицы metadata выше
описывают реальный storage/control формат и отдельно предлагаемую бизнес-модель.

Проверка текста, операций, ссылок и read-back Obsidian проводится отдельно от
рендеринга Mermaid. Рендеринг и поддержка .mmd embeds в Obsidian не подтверждены.
Git PNG неприменим: текущая рабочая папка Node не является Git-репозиторием.

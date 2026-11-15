# Установка и эксплуатация

Служба установлена на `Ocean-agent-worker` (`192.168.1.92:9443`) и проверена
04.11.2026. SSH/sudo перепроверены на обеих VM. На доверенном `Ocean-zfs`
административные исходники находятся в `/opt/ocean-node-agent-admin`, API CA
в `/etc/ocean-node-api-pki`, controller config в `/etc/ocean-node-controller`.
Позднее Storage получил подготовительные create/result и lease RPC;
его административная authority на worker не переносилась.

## Разделение секретов

Storage Backend cert/key остаётся на Storage/admin host в защищённом каталоге.
Worker получает только Node Storage cert/key/CA и собственные API server cert/key.
Отдельный Node API controller cert/key и CA private key остаются у администратора.
Grant token доставляется в prepare по mTLS и хранится в root-only staging.
Никакой cert/key/token не монтируется в agent container.

Примерные paths в examples/agent.json обязательно сверить с фактическими
именами файлов на worker. Содержимое приватных configs не печатать в терминал,
не отправлять в Git/Obsidian. Для private commands использовать `umask 077`.

## Подготовка

На доверенном admin host, из копии проекта:

```bash
umask 077
python3 deploy/provision_api_pki.py --out /etc/ocean-node-api-pki
```

Это отдельный лабораторный CA на 30 дней; скрипт откажется перезаписать каталог.
На worker безопасным административным каналом перенести **только** `ca.crt`,
`server.crt`, `server.key` в `/etc/ocean-node-agent/pki/` (каталог 0700,
ключ 0600). На admin host создать `/etc/ocean-node-controller/controller.json`
по examples/controller.json с действительными paths к controller cert/key/CA.
Приватный controller key на worker не нужен. Автоматической ротации пока нет.

На worker проверить:

```bash
hostname
sudo -n true
sudo systemctl is-active docker
sudo docker images --digests
sudo test -c /dev/fuse
sudo find /etc/ocean-zfs/clients -maxdepth 1 -type f -printf '%f\n'
```

Последняя команда показывает только имена. Временных backend.json/crt/key на
worker быть не должно; installer проверяет эти имена рядом с Node cert.
Это не полный security audit root host: credentials с другими именами нужно
проверять отдельно, без публикации содержимого.

Ubuntu worker dependencies (установка пакетов нужна лишь при их отсутствии):

```bash
sudo apt-get install docker.io fuse3 python3-fusepy
```

Storage client должен находиться в `/opt/ocean-zfs` и быть совместим с изученным
v0.1. Installer его не заменяет, Storage VM не изменяет. Проверить Node certificate
CN: он должен совпасть с config node_id (обычно `ocean-node-test`).

Image в конфиге — административная allowlist из одного digest. Заранее
предоставить этот image на worker и проверить `docker image inspect <digest-ref>`.
Node использует `--pull never`. Прежний Storage report фиксировал python:3.12-slim
с указанным digest; совместимость текущего worker/image нужно проверить реально.

## Установка

Копировать исходники Node в отдельный каталог worker, затем настроить приватный
`/etc/ocean-node-agent/agent.json` по [примеру](../examples/agent.json).

```bash
sudo python3 deploy/install.py --source "$PWD" \
  --config /etc/ocean-node-agent/agent.json
sudo systemctl status ocean-node-agent --no-pager
sudo journalctl -u ocean-node-agent -n 50 --no-pager
```

Installer проверяет root, конфиг/Node cert, Docker/image/FUSE и известные
административные filenames, останавливает прежнюю службу при повторной установке,
копирует код в `/opt/ocean-node-agent`, устанавливает unit и запускает службу.
Зависимости не скачивает. После остановки активная сессия требует recovery;
обновлять службу следует после нормального finish/revoke всех сессий.

Служба работает root для Docker/FUSE, state root `/var/lib/ocean-node-agent`,
UMask 0077, memory 768 MiB, CPU 200%, TasksMax 256. Docker container имеет
отдельные ограничения. Контейнеры находятся вне cgroup службы; startup/shutdown
явно останавливает их по устойчивым labels. При SIGKILL service cgroup останавливает
FUSE, а Docker containers остановит reconciliation следующего запуска; в этом
окне они могут оставаться idle/работать до следующей ошибки доступа. Server
revoke/TTL остаётся независимым обязательным fencing.

Host mount namespace выбран намеренно: host Docker daemon должен видеть FUSE.
PrivateMounts/ProtectSystem/PrivateTmp не включать без изменения схемы передачи
mount Docker. Контейнерные bind mounts имеют rprivate propagation. Root worker
видит активные mounts и state; эта схема не ограничивает самого root worker.

## Реальный тест жизненного цикла

На Storage/admin host разместить код Node (нужны client и tests runner) рядом с
доступным `/opt/ocean-zfs`. Node/controller config остаётся приватным.

```bash
PYTHONPATH="$PWD:/opt/ocean-zfs" python3 -m tests.smoke_vm \
  --storage-config /etc/ocean-zfs/clients/backend.json \
  --controller-config /etc/ocean-node-controller/controller.json
```

Runner создаёт отдельный `node-test-*` проект и проходит две сессии одного UUID
под разными epochs; start/turn/stop/checkpoint/finish выполняет только Node API.
Grant creation/phase/revoke — Storage admin client на доверенном host. Тестовые
проекты сохраняются; никакие существующие проекты не удаляются. При ошибке runner
получает server revoke, оставляя worker staging для восстановления. Read-back и
native consistency не заменяют отдельной проверки фактических mounts/resources.

После PASS отдельно осмотреть worker: `docker ps -a --filter
label=io.ocean.owner=ocean-node-agent-v1`, mount inventory, отсутствие активных
writers и приватных Backend файлов. Не удалять чужие контейнеры/mounts.

## SaveFailed и RecoveryRequired

При SaveFailed не удалять epoch staging и checkpoint.json. Исправить Storage
доступ до expiry и повторить checkpoint с новым operation ID: generation/files
остаются прежними. Finish принимать только с подтверждённым generation.

RecoveryRequired не имеет автоматического resume endpoint. Оператор должен:

1. Закрыть admission и получить Storage server revoke ACK. Не освобождать lock
   только по heartbeat или локальному umount.
2. Проверить остановку всего собственного container cgroup/labels. Если stop
   не подтверждён, показывать writers_stopped=false и не выдавать новый writer.
3. Сохранить native, snapshot, checkpoint, intent, registry и доступные dirty
   FUSE resources в защищённом месте; не убивать ещё живой FUSE до выяснения
   ошибок flush. Не копировать открытую WAL DB одним файлом.
4. Сверить Storage committed generation, JSONL/SQLite и workspace turn file.
   Потерянные FUSE buffers нельзя считать восстановленными по native state.
5. Выбрать восстановление подтверждённого поколения либо ручное восстановление
   локальной истории. API reauthorization/recovery-import — **Планируется**; не
   редактировать registry SQL и не стирать staging ради обхода проверки.

Для принятия нового production harness нужен отдельный поддерживаемый recovery
workflow. Сейчас достаточно нормального test-v1 lifecycle, его VM-проверка
выполнена. Отказы контейнера/FUSE/сети/revoke/restart на реальном стенде
нужно выполнять только на новой fixture и фиксировать отдельно от unit tests.


## Повтор реальных отказных проверок

На Storage VM должен быть актуальный код клиента/runner/bridge в
`/opt/ocean-node-agent-admin` и уже настроенный controller config. На доверенной
машине с ключом `~/.ssh/id_ed25519`, SSH deploy и sudo к обеим VM:

```bash
python3 -m tests.faults_vm
python3 -m tests.security_vm
python3 -m tests.checkpoint_failure_vm
```

Fault runner использует bridge `python3 -m tests.rpc_bridge` только через SSH на
Storage VM. Это одноразовый административный клиент, не новый RPC daemon или
полноценный Backend. Grant responses поглощаются процессом без вывода в журнал.
Firewall rule worker→Storage:8443 снимается finally; не прерывать runner между
его установкой и снятием. После аварии проверить отсутствие правила по comment
`ocean-node-fault-test`. Этот тест не останавливает общий Storage service.

`tests.tls_vm` запускается root на Storage VM: создаёт временный wrong-CN cert
от отдельного API CA и удаляет его после теста. Проверяет HTTP 403 при правильном
CA/неправильном CN и отказ TLS 1.2. Backend Storage credentials не используются.

Аварийные fixtures оставлены с native/registry/остановленными containers.
После сверки successful turn fsync/read-back, native SQLite и server fence
выполнен обычный unmount только собственных двух оставшихся recovery mounts;
staging не удалялся. На финальной проверке FUSE mounts и работающих containers
нет. Последующий автоматический recovery-import по-прежнему Планируется.


## Изолированный rootless Podman trial

Установка, ACL, UID mapping и команды отдельного runtime на 9444 описаны
в [Podman trial](podman-trial.md). Основной Docker unit не менялся. Rootful
Podman API service/socket не используются. Перед повторной установкой trial
нужно завершить его активные сессии; installer откажется при работающих containers.

## Подготовительный контракт Backend — 05.11.2026

Новые операции и условия совместимости: [backend-preparation.md](backend-preparation.md).
Основной Node — Docker 9443; установленный Podman trial 9444 в этом этапе не
обновлялся. Перед обновлением служб нужны отсутствие активных grants и нормальное
завершение рабочих сессий; диагностические staging и retained containers не удалять.

JSON-диагностика: journalctl -u ocean-zfs -o cat либо
journalctl -u ocean-node-agent -o cat. Логи не содержат tokens/payload и не заменяют
журналы операций. При неизвестном исходе записи сохранить staging, сверить ACK и
текущее состояние; timeout не доказывает неуспех и не разрешает снять lock.

## Текущий стенд и новые режимы (15.11.2026)

Основной Node — .92:9443 Docker, max_sessions=3; Backend — отдельная VM .93,
Storage — .90:8443. Дубликата исходников Backend внутри Node больше нет.
CLI-контейнеры и pinned версии: [сборка](../containers/agents/README.md).
[Чат](chat-sessions.md), [PTY](terminal-sessions.md),
[штатное возобновление](native-resume.md), [LXCFS и OCI](resource-view.md).

При обновлении Node сохранить registry, native HOME, credential cache и spool.
Не перезапускать службу поверх активной работы: штатно остановить согласованные
сессии, обновить Node, дождаться готовности mTLS API и затем запускать Backend
reconciliation. Ранний старт Backend при ещё недоступном Node оставляет
NodeUnavailable; ошибку readiness нельзя игнорировать. Возобновление сохранённых
chat-вкладок выполняет Backend с теми же UUID и новым epoch; пользовательские
сессии, остановленные самим пользователем, автоматически не включать.

Для backup chat-v1 нужны локальные native/spool/credential cache Node и данные
Backend; ZFS project snapshot не заменяет native HOME. Потеря диска Node не
покрывается штатным same-node resume. Аварийный recovery-import остаётся Планируется.

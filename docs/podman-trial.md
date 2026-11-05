# Пробный rootless Podman runtime

05.11.2026 выполнен изолированный trial на Ocean-agent-worker. Основная
Docker-служба на 9443 не заменялась и не перезапускалась. Подключение реальных
Codex/Claude/DeepSeek и перевод основного runtime на Podman **планируются**.

## Что установлено

| Объект | Фактическое значение |
|---|---|
| Движок | Podman 4.9.3, rootless, cgroup v2, менеджер systemd |
| Пользователь | ocean-runtime, UID/GID 1001, без sudo и группы docker |
| Подчинённые UID/GID | 165536:65536; не пересекаются с диапазоном deploy |
| Служба контроллера | ocean-node-agent-podman-trial.service |
| API | https://192.168.1.92:9444, прежний контракт mTLS v1 |
| Код | /opt/ocean-node-agent-podman-trial |
| Конфигурация | /etc/ocean-node-agent-podman-trial/agent.json, root-only |
| Registry/staging | /var/lib/ocean-node-agent-podman-trial |
| Rootless images | /var/lib/ocean-runtime/.local/share/containers/storage |
| Административный клиент | /etc/ocean-node-controller/podman-trial.json на Storage VM |

Rootful Podman API service/socket выключены; trial использует CLI от отдельного
пользователя, API socket в контейнер не передаётся. Docker продолжает использовать
свои отдельные containers, images и registry Node Agent.

## UID и границы доверия

Внутри контейнера `id` показывает root, а `/proc/<container PID>/uid_map` и
владелец процесса на worker подтверждают отображение UID 0 → host UID 1001.
Host UID 0 не входит в отображение. CapEff/CapBnd остаются нулевыми,
NoNewPrivs=1 и Seccomp=2 проверены внутри реального контейнера.

Это rootless **контейнер**, но контроллер Node и FUSE по-прежнему root.
Контроллер должен читать Storage credentials и останавливать собственные
ресурсы. Сам пользователь runtime не получает эти секреты. Общее ядро worker
остаётся границей доверия, это не microVM и не гарантия защиты от kernel exploits.

Один ocean-runtime обслуживает все trial-сессии. Отдельного UID-диапазона на
каждую сессию пока нет: при компрометации самого host runtime account могут быть
доступны другие его контейнеры/native state. Это ограничение текущего trial.

## Разделение private и public ресурсов

`PodmanRuntime.prepare_access` выдаёт runtime UID только ACL `--x` для прохода
через state root и каталоги session/epoch. Листинг этих каталогов не разрешён.

- native принадлежит runtime UID и подключается RW в `/agent-state`;
- config/utilities доступны runtime UID по ACL на чтение и подключаются RO;
- mount.json, registry, turn-intent, checkpoint payload и TLS private keys
  остаются root-only;
- рекурсивного chown всего staging нет;
- небезопасные links в native/projection отклоняются при подготовке.

На VM проверен отказ чтения grant config, registry, turn intent, Node Storage
private key, API server private key и trial config от ocean-runtime. В контейнер
не монтируются Docker socket и системный D-Bus.

## Существующий FUSE

Процесс `ocean_node_agent.fuse_identity` запускается от root и использует
существующий `ocean_zfs.mount.Workspace`. Узкий адаптер меняет только st_uid/st_gid
на UID/GID runtime. Modes, paths, RPC, writer phases, buffers и Storage authority
не меняются. Фактическое владение ZFS-файлами на Storage не изменяется.

Это позволяет rootless UID читать/писать через default_permissions, сохраняя
сертификаты и token вне доступа контейнеров. Нового файлового транспорта нет.
Адаптер привязан к текущему интерфейсу клиента v0.1; полноценного dirty-cache
recovery не добавлено.

## Особенность запуска rootless CLI

Trial-контроллер вызывает фиксированный runuser/env/Podman argv от ocean-runtime
с очищенным окружением. Пользователь и аргументы launcher не задаются в API.

В unit trial-контроллера NoNewPrivileges=no: setuid helpers newuidmap/newgidmap
нужны для subordinate UID/GID mapping. Внутри каждого контейнера обязательный
`--security-opt no-new-privileges:true` сохранён и проверен. Это различие между
root launcher и sandbox контейнера, не выдача новых capabilities агенту.
User manager имеет delegation cpu/cpuset/io/memory/pids только для UID runtime.
Контроллер остаётся привилегированным доверенным компонентом.

## Повторяемая подготовка

На worker зависимости устанавливались без удаления пакетов и перезапуска Docker:

```bash
sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
  apt-get install -y --no-remove podman uidmap slirp4netns \
  fuse-overlayfs dbus-user-session acl
```

Из подготовленной копии проекта на worker:

```bash
sudo python3 deploy/install_podman_trial.py --source "$PWD"
```

Installer создаёт account/ranges, включает linger/user manager/delegation,
устанавливает отдельный unit/config, сохраняет существующий staging. Он
отказывается от установки при активных rootless containers. Rootful Podman
service/socket для этой схемы не нужны. На стенде они выключены:

```bash
sudo systemctl disable --now podman.socket podman.service
```

Перед readiness образ должен быть загружен именно в хранилище ocean-runtime:

```bash
cd /
runtime_uid=$(id -u ocean-runtime)
sudo runuser -u ocean-runtime -- env \
  HOME=/var/lib/ocean-runtime XDG_RUNTIME_DIR=/run/user/$runtime_uid \
  podman pull docker.io/library/python@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30
```

На Storage создать приватную копию controller config с теми же сертификатами,
но URL `https://192.168.1.92:9444`, по пути
`/etc/ocean-node-controller/podman-trial.json`. Ключи на worker не переносятся.
Для SSH runner на Storage требуется актуальный tests/rpc_bridge.py, понимающий
фиксированную цель node-trial. Это административный stdio client, не служба.

## Что запускать

Полный lifecycle на Storage VM:

```bash
cd /opt/ocean-node-agent-admin
sudo env PYTHONPATH=/opt/ocean-node-agent-admin:/opt/ocean-zfs \
  python3 -m tests.smoke_vm \
  --storage-config /etc/ocean-zfs/clients/backend.json \
  --controller-config /etc/ocean-node-controller/podman-trial.json
```

UID/secrets/cgroup и реальные fault tests с доверенной машины с SSH к обеим VM:

```bash
python3 -m tests.podman_vm
```

Rootless-контейнеры видны своему пользователю, а не обычному `sudo podman ps`:

```bash
cd /
runtime_uid=$(id -u ocean-runtime)
sudo runuser -u ocean-runtime -- env \
  HOME=/var/lib/ocean-runtime XDG_RUNTIME_DIR=/run/user/$runtime_uid \
  podman ps -a
sudo journalctl -u ocean-node-agent-podman-trial -n 50 --no-pager
```

FUSE stdout/stderr: `<trial state root>/<session UUID>/<epoch>/fuse.log`.
Подробный безопасный lifecycle/RPC audit log ещё не добавлен; journal содержит
также PAM-события runuser. mount.json не печатать: там grant token.

## Фактические результаты

- 35 unit tests PASS локально и на worker; Docker/Storage там fake.
- Два настоящих двухэтапных lifecycle прогона через trial API PASS, включая
  запись в ZFS через FUSE, JSONL/SQLite, durable checkpoint, cleanup и restore.
- UID mapping, отказ чтения secrets и actual cpu.max/memory.max/pids.max PASS.
- SIGKILL trial Node → restart/reconciliation → rootless container PID=0 PASS.
- SIGKILL FUSE → RecoveryRequired, native сохранён, container остановлен PASS.
- Expiry → writers остановлены, native сохранён, новый turn запрещён PASS.
- Повторная установка отдельного trial прошла; основной Docker Node PID не менялся.

Положительный fixture после повторной установки: project node-test-e6fc06edc7cc,
session aab34298-2508-4d6e-81be-4a0332af4c54. Четыре аварийные native копии и
остановленные rootless containers сохранены; их grants отозваны. Собственные
recovery mounts сняты без удаления staging после проверки завершённого turn.
Испытаний аварии посреди произвольной dirty-записи, production load и apt не было.
Ограничения FUSE 16 MiB/POSIX subset сохраняются.

После SIGKILL FUSE обнаружен stale mount, который os.path.ismount() не
распознал. Runner исправлен на проверку /proc/self/mountinfo, свой mount снят
обычным unmount с сохранением native. RecoveryRequired не очищается автоматически.
Два старых Docker inspection mounts вне trial оставлены без изменений.

Trial использует прежнюю Node identity ocean-node-test и отдельную registry.
Проверки выполнялись только с новыми session UUID/grants. Передавать один grant
одновременно API 9443 и 9444 нельзя: глобального singleton между двумя разными
экземплярами служб пока нет. При переводе в основной runtime потребуется одна
активная authority либо отдельные Node identities и согласованное fencing.
